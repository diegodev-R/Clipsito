"""Sesiones (directos, VODs y vídeos del ordenador) y sus cortes."""
from __future__ import annotations

import copy
import datetime as dt
import json
import logging
import random
import re
import shutil
import threading
import time
from pathlib import Path

from . import config

CLIP_DEFECTO = {
    "id": "",
    "a": 0.0,
    "b": 0.0,
    "at": 0.0,
    "dur": 0.0,
    "peak": 0.0,
    "source": "auto",
    "reason": "",
    "state": "esperando",
    "created": 0.0,
    "file": None,
    "thumb": None,
    "error": "",
    "name": "",
    "tpl": None,
    "title": "",
    "score": 0.0,
    "sig": "audio",
    "mult": None,
    "db": None,
    "vod_t": 0.0,
    "tail": 10,
    "rev": 0,
    "step": "",
    "subs_got": None,
    "subs_n": 0,
    "subs_tr_got": None,
    "no_audio": False,
    "subs_error": "",
    "encoder": "",
    "render_s": 0.0,
    "viral": {"judge": False, "label": "Normal", "score": 0, "why": []},
    "judge_wait": False,
    "top": False,
    "trial": False,
    "tt": None,
    "yt": None,
    "tt_stats": None,
    "proj": None,
    "copy": None,
    "copy_wait": False,
    "hook": "",
    "hook_tr": None,
    "subs_lang": "auto",
    "subs_tr": "",
}

SETTINGS_DEFECTO = {
    "auto": True,
    "buffer_min": 150,
    "detect": "mix",
    "max_len": 60,
    "post": 15,
    "pre": 45,
    "sensitivity": "media",
    "smart_len": True,
    "subs": "auto",
    "subs_tr": "",
    "template": "desenfocado",
    "keywords": [],
}

ESTADO_DEFECTO = {
    "id": "",
    "url": "",
    "title": "",
    "video_id": "",
    "channel": "",
    "channel_url": "",
    "created": 0.0,
    "platform": "youtube",
    "login": "",
    "category": "",
    "local": False,
    "auth": False,
    "bcast": False,
    "want_rec": False,
    "fav": "",
    "fav_id": None,
    "user_stop": False,
    "running": False,
    "status": "terminado",
    "error": "",
    "settings": {},
    "clips": [],
    "vod": None,
    "src_file": "",
    "rec_file": "",
    "audio_file": "",
    "vod_segs": [],
    "duration": 0.0,
    "transcript": False,
    "recorded": 0.0,
    "buffer": 0.0,
    "quality": 1080,
    "rec_from": 0.0,
    "rec_to": 0.0,
    "log": [],
    "mark_start": None,
    "peaks": [],
    "chart": [],
    "chart_end": 0.0,
    "audio_chart": [],
    "audio_ok": False,
    "chat_ok": False,
    "chat_lag": 8.0,
    "hype": None,
    "msgs_min": 0,
    "window": 10,
    "views": None,
    "vocab": {"fixes": [], "names": [], "jerga": True},
    "learn": {},
    "learn_min": 5,
    "analysis": {"state": "idle", "pct": 0, "step": "", "error": ""},
    "updated": 0.0,
}


def ahora() -> float:
    return time.time()


def id_corto() -> str:
    return "".join(random.choice("0123456789abcdef") for _ in range(6))


def siglas(channel: str) -> str:
    parts = [p for p in re.split(r"[^\w]+", channel or "", flags=re.UNICODE) if p]
    letters = "".join(p[0] for p in parts[:3]).upper()
    return (letters or "CL")[:3]


def plataforma(url: str, local: bool = False) -> str:
    if local:
        return "local"
    low = (url or "").lower()
    if "twitch.tv" in low:
        return "twitch"
    if "kick.com" in low:
        return "kick"
    return "youtube"


def video_id(url: str) -> str:
    match = re.search(r"(?:v=|youtu\.be/|/shorts/|/live/)([A-Za-z0-9_-]{8,})", url or "")
    return match.group(1) if match else ""


def login_canal(url: str) -> str:
    match = re.search(r"(?:twitch\.tv|kick\.com|youtube\.com)/(?:@|c/|user/)?([^/?#]+)", url or "", re.IGNORECASE)
    return match.group(1).lstrip("@") if match else ""


def canal(url: str, local: bool = False, titulo: str = "") -> str:
    if local:
        return "Vídeo del ordenador"
    low = (url or "").lower()
    if "youtube.com" in low or "youtu.be" in low:
        return "YouTube"
    return login_canal(url) or "Directo"


class Sesion:
    """Una carpeta de sesión con su ``state.json``."""

    def __init__(self, carpeta: Path, datos: dict):
        self.dir = Path(carpeta)
        self._lock = threading.RLock()
        self.datos = datos
        base = copy.deepcopy(ESTADO_DEFECTO)
        base.update(datos or {})
        base["settings"] = {**SETTINGS_DEFECTO, **(datos or {}).get("settings", {})}
        base["vocab"] = {"fixes": [], "names": [], "jerga": True, **((datos or {}).get("vocab") or {})}
        base["analysis"] = {"state": "idle", "pct": 0, "step": "", "error": "", **((datos or {}).get("analysis") or {})}
        clips = []
        for raw in base.get("clips") or []:
            clip = copy.deepcopy(CLIP_DEFECTO)
            clip.update(raw or {})
            clips.append(clip)
        base["clips"] = clips
        self.datos = base

    # ------------------------------------------------------------------ estado
    @property
    def id(self) -> str:
        return self.datos["id"]

    @property
    def settings(self) -> dict:
        return self.datos["settings"]

    @property
    def clips(self) -> list[dict]:
        return self.datos["clips"]

    def guardar(self) -> None:
        with self._lock:
            self.datos["updated"] = ahora()
            config.escribir_json(self.dir / "state.json", self.datos)

    def log(self, linea: str) -> None:
        with self._lock:
            self.datos.setdefault("log", []).append(time.strftime("%H:%M:%S ") + str(linea)[:500])
            if len(self.datos["log"]) > 400:
                del self.datos["log"][:-400]

    # ------------------------------------------------------------------ rutas
    def src_path(self) -> Path | None:
        for key in ("src_file", "rec_file"):
            name = self.datos.get(key) or ""
            if name:
                path = self.dir / name
                if path.exists() and path.stat().st_size > 0:
                    return path
        return None

    def audio_path(self) -> Path | None:
        name = self.datos.get("audio_file") or ""
        if not name:
            return None
        path = self.dir / name
        if path.exists() and path.stat().st_size > 0:
            return path
        return None

    def tiene_medio(self) -> bool:
        """Hay algo que se puede analizar o cortar (grabacion o audio del VOD)."""
        return self.src_path() is not None or self.audio_path() is not None

    def clip_source(self, clip: dict) -> Path | None:
        """Archivo del que se cortó este clip, si sigue en el disco.

        Cada corte recuerda la grabación de la que salió: si el directo se
        vuelve a grabar, los cortes viejos no se cortan del archivo nuevo.
        """
        meta = clip.get("src")
        if isinstance(meta, dict):
            name = str(meta.get("name") or "")
        else:
            name = str(meta or "")
        if not name:
            return None
        path = self.dir / name
        try:
            if path.exists() and path.stat().st_size > 0:
                return path
        except OSError:
            pass
        return None

    def clip_path(self, clip: dict) -> Path | None:
        name = clip.get("file") or ""
        if not name:
            return None
        path = self.dir / name
        return path if path.exists() else None

    def thumb_path(self, clip: dict) -> Path | None:
        name = clip.get("thumb") or ""
        if not name:
            return None
        path = self.dir / name
        return path if path.exists() else None

    def ruta_transcripcion(self) -> Path:
        return self.dir / "transcripcion.json"

    @staticmethod
    def _firma_medio(path: Path | None) -> dict:
        """Identidad del archivo (nombre, tamaño y fecha) para atar la transcripción."""
        if path is None:
            return {}
        try:
            info = Path(path).stat()
        except OSError:
            return {}
        if info.st_size <= 0:
            return {}
        return {
            "name": Path(path).name,
            "size": int(info.st_size),
            "mtime": int(info.st_mtime_ns),
        }

    def medio_transcripcion(self) -> Path | None:
        """Archivo del que deben salir los subtítulos ahora mismo."""
        return self.src_path() or self.audio_path()

    def transcripcion(self, fuente: Path | None = None) -> dict | None:
        """Transcripción, solo si pertenece al audio/vídeo que se va a cortar.

        Si la grabación se reinició (o se reemplazó el archivo) la transcripción
        vieja se descarta: antes se reutilizaba y los subtítulos salían de otro
        momento del directo.
        """
        data = config.leer_json(self.ruta_transcripcion(), None)
        if not isinstance(data, dict):
            return None
        actual = self._firma_medio(fuente if fuente is not None else self.medio_transcripcion())
        if not actual:
            return None
        guardada = data.get("fuente")
        if not isinstance(guardada, dict) or not guardada.get("name"):
            return None
        if str(guardada.get("name")) != actual["name"]:
            return None
        if int(guardada.get("size") or -1) != actual["size"]:
            return None
        return data

    @staticmethod
    def firma_de(transcript: dict | None) -> dict:
        """Huella de una transcripción (para invalidar cachés de palabras)."""
        if not isinstance(transcript, dict):
            return {}
        fuente = transcript.get("fuente") or {}
        if not isinstance(fuente, dict) or not fuente.get("name"):
            return {}
        return {"name": str(fuente.get("name") or ""), "size": int(fuente.get("size") or 0)}

    def firma_transcripcion(self, fuente: Path | None = None) -> dict:
        return self.firma_de(self.transcripcion(fuente))

    def guardar_transcripcion(self, data: dict, fuente: Path | None = None) -> None:
        data = dict(data or {})
        firma = self._firma_medio(fuente if fuente is not None else self.medio_transcripcion())
        if firma:
            data["fuente"] = firma
        else:
            data.pop("fuente", None)
        config.escribir_json(self.ruta_transcripcion(), data)
        self.datos["transcript"] = True
        self.guardar()

    def borrar_transcripcion(self) -> None:
        try:
            self.ruta_transcripcion().unlink(missing_ok=True)
        except OSError:
            pass
        self.datos["transcript"] = False

    # ------------------------------------------------------------------ clips
    def buscar_clip(self, cid: str) -> dict | None:
        for clip in self.clips:
            if clip.get("id") == cid:
                return clip
        return None

    def borrar_clip(self, cid: str) -> bool:
        with self._lock:
            for index, clip in enumerate(self.clips):
                if clip.get("id") == cid:
                    for key in ("file", "thumb"):
                        name = clip.get(key)
                        if name:
                            try:
                                (self.dir / name).unlink(missing_ok=True)
                            except OSError:
                                pass
                    try:
                        (self.dir / f"{cid}.ass").unlink(missing_ok=True)
                    except OSError:
                        pass
                    del self.clips[index]
                    self.guardar()
                    return True
        return False

    def siguiente_nombre(self) -> str:
        prefix = siglas(self.datos.get("channel") or self.datos.get("title") or "")
        used = set()
        for clip in self.clips:
            match = re.match(rf"^{re.escape(prefix)}_(\d+)$", clip.get("name") or "")
            if match:
                used.add(int(match.group(1)))
        number = 1
        while number in used:
            number += 1
        return f"{prefix}_{number:03d}"

    def nuevo_clip(self, a: float, b: float, **extra) -> dict:
        with self._lock:
            clip = copy.deepcopy(CLIP_DEFECTO)
            clip.update(
                {
                    "id": id_corto(),
                    "a": round(float(a), 3),
                    "b": round(float(b), 3),
                    "at": round(float(a), 3),
                    "dur": round(max(0.2, float(b) - float(a)), 3),
                    "created": ahora(),
                    "name": self.siguiente_nombre(),
                    "title": self.datos.get("channel") or self.datos.get("title") or "",
                }
            )
            clip["peak"] = clip["a"] + clip["dur"] / 2
            clip["vod_t"] = clip["a"]
            # Se recuerda de qué archivo sale el corte para que subtítulos y
            # vídeo vengan siempre del mismo sitio.
            fuente = self.src_path()
            if fuente is not None:
                clip["src"] = fuente.name
            clip.update(extra or {})
            clip["tpl"] = (
                extra.get("tpl")
                or self.datos.get("tpl_default")
                or self.settings.get("template")
                or "desenfocado"
            )
            self.clips.append(clip)
            self.guardar()
            return clip

    # ------------------------------------------------------------------ vistas
    def resumen(self) -> dict:
        d = self.datos
        return {
            "id": d["id"],
            "url": d.get("url", ""),
            "title": d.get("title", ""),
            "video_id": d.get("video_id", ""),
            "channel": d.get("channel", ""),
            "created": d.get("created", 0),
            "platform": d.get("platform", "youtube"),
            "login": d.get("login", ""),
            "local": bool(d.get("local")),
            "running": bool(d.get("running")),
            "status": d.get("status", "terminado"),
            "error": d.get("error", ""),
            "fav": d.get("fav", ""),
            "fav_id": d.get("fav_id"),
            "has_recording": self.tiene_medio(),
            "clips_count": len(self.clips),
            "clips": self.clips,
            "vod": d.get("vod"),
        }

    def detalle(self) -> dict:
        d = copy.deepcopy(self.datos)
        d["has_recording"] = self.tiene_medio()
        d["clips"] = copy.deepcopy(self.clips)
        if d.get("vod"):
            d["vod"] = dict(d["vod"])
            auto = [c for c in self.clips if c.get("source") == "auto"]
            d["vod"]["done"] = len([c for c in auto if c.get("state") == "listo"])
            d["vod"]["picks"] = max(int(d["vod"].get("picks") or 0), len(auto))
        return d


class Gestor:
    def __init__(self, almacen):
        self.almacen = almacen
        self._cache: dict[str, Sesion] = {}
        self._lock = threading.RLock()

    # ------------------------------------------------------------------ busqueda
    def _carpetas(self):
        for root in self.almacen.todas_las_carpetas():
            if not root.exists():
                continue
            for item in root.iterdir():
                if item.is_dir() and (item / "state.json").exists():
                    yield item

    def recargar(self) -> None:
        with self._lock:
            self._cache.clear()

    def _limpiar_huerfanas(self) -> None:
        """Borra sesiones de VOD terminadas sin clips (descargas que fallaron)."""
        ahora = time.time()
        if ahora - getattr(self, "_ultima_limpieza", 0.0) < 3600:
            return
        self._ultima_limpieza = ahora
        for carpeta in self._carpetas():
            try:
                raw = config.leer_json(carpeta / "state.json", {})
                if not isinstance(raw, dict) or not raw.get("vod") or raw.get("local"):
                    continue
                if raw.get("clips") or raw.get("status") not in ("terminado", "error"):
                    continue
                creado = float(raw.get("created") or 0) or carpeta.stat().st_mtime
                if ahora - creado < 3600:  # tiempo para reintentar a mano
                    continue
                sid = str(raw.get("id") or carpeta.name)
                logging.getLogger(__name__).info("Borrando sesión VOD sin clips: %s", sid)
                shutil.rmtree(carpeta, ignore_errors=True)
                with self._lock:
                    self._cache.pop(sid, None)
            except Exception:
                continue

    def listar(self) -> list[dict]:
        self._limpiar_huerfanas()
        items = []
        vistos = set()
        # Carpeta -> sesión ya en memoria. Para esas sesiones no hace falta
        # leer y parsear su state.json (que crece con el log y las palabras):
        # la copia en memoria es la verdadera. Solo se lee del disco lo nuevo.
        with self._lock:
            en_memoria = {}
            for cached in self._cache.values():
                if cached.datos.get("id"):
                    en_memoria[str(cached.dir)] = cached
        for carpeta in self._carpetas():
            try:
                rapida = en_memoria.get(str(carpeta))
                if rapida is not None:
                    if rapida.id not in vistos:
                        vistos.add(rapida.id)
                        items.append(rapida.resumen())
                    continue
                raw = config.leer_json(carpeta / "state.json", {})
                if not isinstance(raw, dict) or not raw.get("id"):
                    logging.getLogger(__name__).warning("Sesión ilegible: %s", carpeta)
                    continue
                sid = str(raw["id"])
                # Se reutiliza la sesión que ya está en memoria: así el hilo
                # que renderiza, la API y la caché ven SIEMPRE el mismo objeto
                # y nadie pisa los cambios del otro al guardar state.json.
                with self._lock:
                    sesion = self._cache.get(sid)
                    if sesion is not None and (
                        Path(sesion.dir) != carpeta or not sesion.datos.get("id")
                    ):
                        # Un fallo anterior dejó una Sesión vacía en la caché.
                        self._cache.pop(sid, None)
                        sesion = None
                    if sesion is None:
                        for clave, cached in list(self._cache.items()):
                            if Path(cached.dir) == carpeta:
                                if cached.datos.get("id"):
                                    sesion = cached
                                    sid = clave
                                else:
                                    self._cache.pop(clave, None)
                                break
                    if sesion is None:
                        sesion = Sesion(carpeta, raw)
                        self._cache[sid] = sesion
                if sesion.id in vistos:
                    continue
                vistos.add(sesion.id)
                items.append(sesion.resumen())
            except Exception:
                logging.getLogger(__name__).exception("No se pudo cargar %s", carpeta)
                continue
        items.sort(key=lambda s: s.get("created") or 0, reverse=True)
        return items

    def obtener(self, sid: str) -> Sesion | None:
        with self._lock:
            if sid in self._cache:
                sesion = self._cache[sid]
                # La carpeta de medios puede haberse movido a otro disco.
                if sesion.datos.get("id") and (sesion.dir / "state.json").exists():
                    return sesion
                self._cache.pop(sid, None)
        raw = None
        carpeta = None
        for root in self.almacen.todas_las_carpetas():
            candidate = root / sid
            if (candidate / "state.json").exists():
                raw = config.leer_json(candidate / "state.json", None)
                carpeta = candidate
                break
        if not isinstance(raw, dict) or not raw.get("id") or carpeta is None:
            return None
        sesion = Sesion(carpeta, raw)
        with self._lock:
            self._cache[sid] = sesion
        return sesion

    def crear(self, *, url: str = "", file: str = "", settings: dict | None = None) -> Sesion:
        local = bool(file)
        platform = plataforma(url, local)
        sid = id_corto()
        # garantiza id unico
        while self.obtener(sid) is not None:
            sid = id_corto()
        carpeta = self.almacen.dir_sesiones() / sid
        carpeta.mkdir(parents=True, exist_ok=True)
        titulo = Path(file).name if local else ""
        datos = copy.deepcopy(ESTADO_DEFECTO)
        datos.update(
            {
                "id": sid,
                "url": "" if local else url,
                "title": titulo,
                "channel": "" if local else canal(url),
                "channel_url": url,
                "login": "" if local else login_canal(url),
                "video_id": "" if local else video_id(url),
                "created": ahora(),
                "platform": platform,
                "local": local,
                "auth": False,
                "status": "analizando" if local else "preparando",
                "settings": {**SETTINGS_DEFECTO, **(settings or {})},
                "running": False,
                "log": [],
            }
        )
        sesion = Sesion(carpeta, datos)
        sesion.log("Sesión creada" + (f" desde {file}" if local else f" para {url}"))
        sesion.guardar()
        with self._lock:
            self._cache[sid] = sesion
        return sesion

    def borrar(self, sid: str) -> bool:
        sesion = self.obtener(sid)
        if sesion is None:
            return False
        import shutil

        try:
            shutil.rmtree(sesion.dir, ignore_errors=True)
        except Exception:
            return False
        with self._lock:
            self._cache.pop(sid, None)
        return True


def carpeta_libre(root: Path, nombre: str) -> Path:
    """Crea una carpeta sin pisar otra."""
    target = root / nombre
    root.mkdir(parents=True, exist_ok=True)
    return target
