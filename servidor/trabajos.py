"""Trabajos en segundo plano: analizar, descargar, grabar, cortar y resumir.

Todas las tareas pesadas (ffmpeg, Whisper, yt-dlp) se hacen fuera del hilo de
Flask. El estado se guarda en ``state.json`` para que la interfaz pueda
cerrarse y volver a abrirse sin perder nada.
"""
from __future__ import annotations

import copy
import datetime as dt
import json
import math
import os
import queue
import re
import shutil
import threading
import time
import traceback
import unicodedata
from pathlib import Path

import numpy as np

from app import media, moments, stream, transcribe
from app import sessions as sessions_mod

from . import config, video
from .modelo import Sesion

MODELOS = {
    "base": {"repo": "Systran/faster-whisper-base", "mb": 145, "big": False,
             "label": "Rápidos (ordenadores lentos)"},
    "small": {"repo": "Systran/faster-whisper-small", "mb": 484, "big": False,
              "label": "Precisos (recomendado)"},
    "turbo": {"repo": "Systran/faster-whisper-large-v3-turbo", "mb": 1622, "big": True,
              "label": "Muy precisos (ordenadores potentes)"},
}

ETIQUETAS_CODEC = {
    "libx264": "Procesador (x264)",
    "h264_nvenc": "NVIDIA (NVENC)",
    "h264_qsv": "Intel (Quick Sync)",
    "h264_amf": "AMD (AMF)",
}


def _sin_acentos(texto: str) -> str:
    normal = unicodedata.normalize("NFKD", str(texto or "").lower())
    return "".join(c for c in normal if not unicodedata.combining(c))


class Trabajos:
    def __init__(self, almacen, gestor):
        self.almacen = almacen
        self.gestor = gestor
        self._ligeros: queue.Queue = queue.Queue()
        self._pesados: queue.Queue = queue.Queue()
        self._cancelar: set[str] = set()
        self._analisis_lock = threading.Lock()
        self._analizando: set[str] = set()
        # Un solo trabajo realmente pesado a la vez (Whisper o ffmpeg). En un
        # portátil de 2 núcleos dos renders a la vez tardan más que hacerlos
        # seguidos: se estorban y multiplican el tiempo por tres o más.
        self._cpu = threading.Semaphore(1)
        self._en_render: set[tuple[str, str]] = set()
        self._en_render_lock = threading.Lock()
        self._limite_lock = threading.Lock()
        # Sesiones que acaban de parar y están a punto de analizarse: no se
        # les borra la grabación hasta que pase un rato (evita que el límite
        # de espacio se lleve por delante el vídeo recién grabado).
        self._protegidas: dict[str, float] = {}
        self._grabadoras: dict[str, sessions_mod.Recorder] = {}
        self._busquedas: dict[str, dict] = {}
        self._modelos: dict[str, dict] = {k: {"running": False, "paused": False, "pct": 0, "error": ""} for k in MODELOS}
        self._juez = {"downloading": False, "paused": False, "pct": 0, "error": ""}
        self._encoder = {
            "probed": False, "active": "libx264", "mode": self.almacen.ajustes.get("encoder", "auto"),
            "label": ETIQUETAS_CODEC["libx264"], "hw": None, "gpus": [], "disabled": False,
            "hint": "", "hwdec": False,
        }
        self._resumen = {"state": "idle", "step": "", "pct": 0, "error": "", "out": "", "chapters": ""}
        self._upd = {
            "state": "idle", "current": config.VERSION, "latest": config.VERSION, "progress": 0.0,
            "error": "", "notes": [], "date": "", "size": 0, "checked": 0, "configured": False,
        }
        # Si la app se cerró a mitad de un trabajo, nadie lo va a retomar:
        # se marca como error para que la web ofrezca «Reintentar».
        self._recuperar()
        for _ in range(3):
            threading.Thread(target=self._obrero, args=(self._ligeros,), daemon=True, name="trabajo-ligero").start()
        # Dos hilos para que una descarga o una preparación no bloqueen un
        # corte pedido a mano, pero el trabajo de CPU real (Whisper y ffmpeg)
        # pasa de uno en uno por self._cpu: en un i3 dos renders a la vez
        # tardan mucho más que hacerlos seguidos.
        for _ in range(2):
            threading.Thread(target=self._obrero, args=(self._pesados,), daemon=True, name="trabajo-pesado").start()
        threading.Thread(target=self.probar_encoder, daemon=True, name="probar-encoder").start()
        threading.Thread(target=self._precargar_whisper, daemon=True, name="precargar-whisper").start()
        # Copia en segundo plano los cortes ya terminados a su carpeta visible
        # (los que se terminen ahora se copian al momento).
        threading.Thread(target=self._exportar_pendientes, daemon=True, name="exportar-cortes").start()

    def _precargar_whisper(self) -> None:
        """Carga el modelo de voz en segundo plano al arrancar.

        Sin esto el primer corte con subtítulos paga la carga del modelo
        (cientos de MB desde el disco). Se puede desactivar con
        CLIPSITORD_PRECARGA=0 si se prefiere no tener el modelo en memoria.
        """
        if os.environ.get("CLIPSITORD_PRECARGA", "1") == "0":
            return
        try:
            modelo = (self.almacen.ajustes.get("subs") or {}).get("model", "small")
            if config.whisper_ready(modelo):
                transcribe._modelo(str(config.whisper_dir(modelo)))
        except Exception:  # noqa: BLE001
            pass

    def _exportar_pendientes(self) -> None:
        try:
            resumenes = self.gestor.listar()
        except Exception:  # noqa: BLE001
            return
        for resumen in resumenes:
            try:
                sesion = self.gestor.obtener(resumen.get("id") or "")
                if sesion is None:
                    continue
                for clip in sesion.clips:
                    if clip.get("state") != "listo":
                        continue
                    ruta = sesion.clip_path(clip)
                    if ruta is not None:
                        self.almacen.exportar_clip(sesion, clip, ruta)
            except Exception:  # noqa: BLE001
                continue

    def _recuperar(self) -> None:
        """Marca como fallidos los trabajos que quedaron a medias al cerrar."""
        try:
            resumenes = self.gestor.listar()
        except Exception:  # noqa: BLE001
            return
        for resumen in resumenes:
            try:
                sesion = self.gestor.obtener(resumen.get("id") or "")
                if sesion is None:
                    continue
                datos = sesion.datos
                cambio = False
                if datos.get("status") == "grabando":
                    datos["running"] = False
                    datos["status"] = "terminado"
                    datos["error"] = "La grabación se cortó al cerrar la aplicación."
                    sesion.log("La grabación se cortó al cerrar la aplicación.")
                    cambio = True

                # Una grabación que sigue en el disco pero perdió su referencia
                # (por ejemplo si «liberar» no pudo borrarla por estar en uso).
                if not datos.get("running") and self._adoptar_medio(sesion):
                    nombre = (
                        datos.get("rec_file") or datos.get("src_file")
                        or datos.get("audio_file") or ""
                    )
                    sesion.log("Archivo recuperado del disco: " + str(nombre))
                    cambio = True

                # Transcripciones de una grabación que ya no está: se tiran para
                # que ningún corte vuelva a poner subtítulos de otro momento.
                if datos.get("transcript") and sesion.ruta_transcripcion().exists():
                    if sesion.transcripcion() is None:
                        sesion.borrar_transcripcion()
                        sesion.log("Transcripción descartada: no era del vídeo actual.")
                        cambio = True

                # Cortes que quedaron a medias: si el vídeo ya está en el
                # disco (se estaba rehaciendo otro), se da por bueno; si no,
                # se marca en rojo para poder reintentarlo.
                for clip in sesion.clips:
                    if clip.get("state") not in ("esperando", "procesando", "error"):
                        continue
                    ruta = self._clip_en_disco(sesion, clip)
                    if ruta is None:
                        # Un error real (YouTube, plantilla…) se respeta.
                        if clip.get("state") == "error" and (clip.get("error") or "").strip():
                            continue
                        clip.update({
                            "state": "error", "step": "",
                            "error": "La aplicación se cerró antes de terminar este corte.",
                        })
                        cambio = True
                        continue
                    miniatura = sesion.thumb_path(clip)
                    if miniatura is None:
                        miniatura = sesion.dir / f"thumb_{clip.get('id')}.jpg"
                        try:
                            video.make_thumb(ruta, miniatura)
                        except Exception:  # noqa: BLE001
                            miniatura = None
                    clip.update({
                        "file": ruta.name,
                        "thumb": miniatura.name if miniatura is not None else "",
                        "state": "listo", "step": "", "error": "",
                    })
                    if not float(clip.get("render_s") or 0):
                        clip["render_s"] = round(
                            max(0.0, ruta.stat().st_mtime - float(clip.get("created") or 0)), 1
                        )
                    sesion.log(f"Corte {clip.get('name', '')} recuperado del disco")
                    self.almacen.exportar_clip(sesion, clip, ruta)
                    cambio = True

                # Cortes dados por buenos con un MP4 que en realidad no se
                # puede abrir (ffmpeg murió al final y aun así se marcó listo).
                for clip in sesion.clips:
                    if clip.get("state") != "listo":
                        continue
                    ruta = sesion.clip_path(clip)
                    sano = False
                    if ruta is not None and ruta.is_file() and ruta.stat().st_size >= 100_000:
                        try:
                            info = media.probe_any(ruta)
                            sano = bool(info.get("has_video")) and float(info.get("duration") or 0) > 0.5
                        except Exception:  # noqa: BLE001
                            sano = False
                    if sano:
                        continue
                    clip.update({
                        "state": "error", "step": "", "file": None, "thumb": None,
                        "error": "El archivo de este corte estaba dañado y se descartó. "
                                 "Pulsa «Reintentar» para crearlo otra vez.",
                    })
                    sesion.log(f"El corte {clip.get('name', '')} estaba dañado: hay que crearlo otra vez")
                    cambio = True

                pendientes = [
                    c for c in sesion.clips if c.get("state") in ("esperando", "procesando")
                ]
                vod = datos.get("vod") or {}
                if datos.get("status") in ("preparando", "analizando"):
                    if vod.get("range") and not pendientes:
                        # El análisis sí terminó: solo quedó el estado a medias.
                        datos["status"] = "terminado"
                    else:
                        datos["status"] = "error"
                        datos["error"] = "La aplicación se cerró antes de terminar. Pulsa «Reintentar»."
                    cambio = True
                analisis = datos.get("analysis") or {}
                if analisis.get("state") == "running":
                    if vod.get("range") and not pendientes:
                        datos["analysis"] = {"state": "done", "pct": 100, "step": "", "error": ""}
                    else:
                        datos["analysis"] = {
                            "state": "error", "pct": 0, "step": "",
                            "error": "El análisis se cortó al cerrar la aplicación.",
                        }
                    cambio = True
                if datos.get("vod") and datos["vod"].get("step"):
                    datos["vod"]["step"] = ""
                    cambio = True
                if cambio:
                    sesion.guardar()
                if datos.get("vod"):
                    self._quizas_terminar_vod(sesion)
            except Exception:  # noqa: BLE001
                continue

    @staticmethod
    def _adoptar_medio(sesion) -> bool:
        """Vuelve a enlazar una grabación/audio que quedó huérfano en la carpeta.

        Si el ``state.json`` perdió la referencia al archivo (fallo al liberar
        espacio, copia manual…) los cortes no se podían rehacer. Se adopta el
        archivo multimedia más grande que no sea un corte ya exportado.
        """
        if sesion.tiene_medio():
            return False
        datos = sesion.datos
        if datos.get("vod"):
            # De un VOD solo se guarda el audio: los trozos de vídeo son caché.
            extensiones = (".m4a", ".mp3", ".opus", ".aac", ".wav", ".flac", ".ogg")
            clave = "audio_file"
        else:
            extensiones = (".ts", ".mkv", ".mp4", ".webm", ".mov", ".flv")
            clave = "src_file" if datos.get("local") else "rec_file"
        usados = {str(c.get("file") or "") for c in sesion.clips}
        candidatos = []
        try:
            entradas = list(sesion.dir.iterdir())
        except OSError:
            return False
        for ruta in entradas:
            try:
                nombre = ruta.name
                if not ruta.is_file() or nombre in usados:
                    continue
                if nombre.startswith(("thumb_", "tramo_", "trim_", ".")):
                    continue
                if ruta.suffix.lower() not in extensiones:
                    continue
                if ruta.stat().st_size < 1_000_000:
                    continue
            except OSError:
                continue
            candidatos.append(ruta)
        if not candidatos:
            return False
        elegido = max(candidatos, key=lambda p: p.stat().st_size)
        datos[clave] = elegido.name
        if clave != "audio_file":
            datos["has_recording"] = True
        return True

    @staticmethod
    def _clip_en_disco(sesion, clip: dict) -> Path | None:
        """Busca un corte ya renderizado, aunque el estado lo haya perdido.

        Reintentar la app antigua borraba ``file``/``thumb`` del clip antes de
        volver a renderizarlo; el MP4 seguía en la carpeta con el nombre del
        corte (``T_001.mp4``).
        """
        candidatos: list[Path] = []
        ruta = sesion.clip_path(clip)
        if ruta is not None:
            candidatos.append(ruta)
        nombre = str(clip.get("name") or "")
        if re.fullmatch(r"T_\d+", nombre):
            candidatos.append(sesion.dir / f"{nombre}.mp4")
        for ruta in candidatos:
            try:
                if not ruta.is_file() or ruta.stat().st_size < 100_000:
                    continue
                if float(media.probe_any(ruta).get("duration") or 0) > 1.0:
                    return ruta
            except Exception:  # noqa: BLE001
                continue
        return None

    # ------------------------------------------------------------------ colas
    def _obrero(self, cola: queue.Queue) -> None:
        while True:
            tarea, args, kwargs = cola.get()
            self.almacen.ocupado(1)
            try:
                tarea(*args, **kwargs)
            except Exception as exc:  # noqa: BLE001
                self._registrar_fallo(exc, args)
            finally:
                self.almacen.ocupado(-1)
                self.almacen.en_cola(-1)
                cola.task_done()

    def _registrar_fallo(self, exc: Exception, args) -> None:
        try:
            sesion = args[0] if args and hasattr(args[0], "datos") else None
            if sesion is not None:
                sesion.log("ERROR: " + str(exc)[:400])
                estado = sesion.datos.get("analysis") or {}
                if estado.get("state") == "running":
                    sesion.datos["analysis"] = {
                        "state": "error", "pct": 0, "step": "", "error": str(exc)[:400],
                    }
                if sesion.datos.get("status") in ("analizando", "preparando"):
                    ya_en_corte = any(
                        c.get("state") == "error"
                        and (c.get("error") or "")[:60] == str(exc)[:60]
                        for c in sesion.clips
                    )
                    if not ya_en_corte:
                        sesion.datos["status"] = "error"
                        sesion.datos["error"] = str(exc)[:400]
                if sesion.datos.get("vod"):
                    # que la web no se quede mostrando «Descargando…» para siempre
                    sesion.datos["vod"]["step"] = ""
                sesion.guardar()
        except Exception:
            pass
        try:
            config.CACHE.mkdir(parents=True, exist_ok=True)
            with (config.CACHE / "errores.log").open("a", encoding="utf-8") as fh:
                fh.write(f"\n[{time.strftime('%Y-%m-%d %H:%M:%S')}]\n")
                fh.write(traceback.format_exc()[:6000])
        except Exception:
            pass

    def _lanzar(self, tarea, *args, **kwargs) -> None:
        cola = self._pesados if kwargs.pop("pesado", False) else self._ligeros
        self.almacen.en_cola(1)
        cola.put((tarea, args, kwargs))

    # ------------------------------------------------------------------ estado
    def estado_encoder(self) -> dict:
        datos = dict(self._encoder)
        tiempos: list[float] = []
        try:
            for resumen in self.gestor.listar():
                for clip in resumen.get("clips") or []:
                    valor = float(clip.get("render_s") or 0)
                    if clip.get("state") == "listo" and valor > 0:
                        tiempos.append(valor)
        except Exception:  # noqa: BLE001
            tiempos = []
        datos["render_n"] = len(tiempos)
        datos["render_avg_s"] = round(sum(tiempos) / len(tiempos), 1) if tiempos else 0.0
        datos["whisper"] = transcribe.estado()
        return datos

    def probar_encoder(self) -> None:
        gpus: list[str] = []
        try:
            import subprocess

            salida = subprocess.run(
                ["powershell", "-NoProfile", "-Command",
                 "(Get-CimInstance Win32_VideoController).Name"],
                capture_output=True, timeout=25,
                creationflags=getattr(media, "NO_WINDOW", 0),
            ).stdout.decode("utf-8", "ignore")
            gpus = [ln.strip() for ln in salida.splitlines() if ln.strip()][:4]
        except Exception:
            gpus = []
        disponibles = media.available_encoders()
        elegido = media.pick_encoder(self._encoder.get("mode") or "auto")
        self._encoder.update(
            {
                "probed": True,
                "gpus": gpus,
                "active": elegido,
                "label": ETIQUETAS_CODEC.get(elegido, elegido),
                "hw": elegido if elegido != "libx264" else None,
                "hwdec": elegido != "libx264",
                "disabled": elegido == "libx264" and bool(disponibles - {"libx264"}),
                "hint": "" if elegido != "libx264" else (
                    "No se encontró una tarjeta gráfica compatible: se exporta con el procesador."
                    if not gpus else "Se exporta con el procesador (más compatible)."
                ),
            }
        )

    def set_encoder(self, modo: str) -> dict:
        self._encoder["mode"] = modo or "auto"
        self.almacen.set(encoder=self._encoder["mode"])
        self.probar_encoder()
        return self.estado_encoder()

    def estado_subs(self) -> dict:
        modelos = {}
        for nombre, meta in MODELOS.items():
            modelos[nombre] = {
                "label": meta["label"], "mb": meta["mb"], "big": meta["big"],
                "ready": config.whisper_ready(nombre),
            }
        return {
            "model": self.almacen.ajustes["subs"].get("model", "small"),
            "using": self.almacen.ajustes["subs"].get("model", "small"),
            "jerga": bool(self.almacen.ajustes["subs"].get("jerga", True)),
            "models": modelos,
            "download": dict(self._modelos.get(self.almacen.ajustes["subs"].get("model", "small"), {})),
        }

    def set_subs(self, body: dict) -> dict:
        """Guarda el modelo de voz elegido y el corrector de jerga."""
        subs = dict(self.almacen.ajustes.get("subs") or {})
        cambiar = False
        modelo = str((body or {}).get("model") or "").strip()
        if modelo in MODELOS:
            subs["model"] = modelo
            cambiar = True
        if "jerga" in (body or {}):
            subs["jerga"] = bool(body.get("jerga"))
            cambiar = True
        if cambiar:
            self.almacen.set(subs=subs)
        modelo = subs.get("model", "small")
        if cambiar and modelo in MODELOS and not config.whisper_ready(modelo):
            return self.descargar_modelo(modelo)
        return self.estado_subs()

    def estado_juez(self) -> dict:
        return {
            "on": bool(self.almacen.ajustes["judge"].get("on")),
            "available": False,
            "ready": False,
            "downloading": self._juez["downloading"],
            "paused": self._juez["paused"],
            "pct": self._juez["pct"],
            "error": self._juez["error"] or "El juez de momentos no está disponible en esta versión.",
            "mb": 1306,
        }

    def estado_resumen(self) -> dict:
        return dict(self._resumen)

    def estado_update(self) -> dict:
        return dict(self._upd)

    # --------------------------------------------------------------- modelos
    def descargar_modelo(self, nombre: str) -> dict:
        nombre = nombre if nombre in MODELOS else "small"
        actual = self._modelos[nombre]
        if actual["running"] or config.whisper_ready(nombre):
            return self.estado_subs()
        actual.update({"running": True, "paused": False, "pct": 0, "error": ""})

        def tarea():
            destino = config.whisper_dir(nombre)
            destino.mkdir(parents=True, exist_ok=True)
            try:
                from huggingface_hub import snapshot_download

                snapshot_download(
                    repo_id=MODELOS[nombre]["repo"],
                    local_dir=str(destino),
                    allow_patterns=["config.json", "model.bin", "tokenizer.json", "vocabulary.txt"],
                )
                (destino / ".completo").write_text("ok", encoding="utf-8")
                actual["pct"] = 100
            except Exception as exc:  # noqa: BLE001
                actual["error"] = (
                    "No se pudo descargar el modelo. Comprueba tu conexión a internet. "
                    f"({str(exc)[:160]})"
                )
            finally:
                actual["running"] = False

        self._lanzar(tarea)
        return self.estado_subs()

    def descargar_juez(self) -> dict:
        self._juez["error"] = "El juez de momentos no está incluido en esta versión libre."
        return self.estado_juez()

    # --------------------------------------------------------------- sesiones
    def preparar_local(self, sesion, origen: str) -> None:
        self._cancelar.discard(sesion.id)
        sesion.datos.update({"status": "preparando", "running": False, "local": True})
        sesion.datos["analysis"] = {"state": "running", "pct": 1, "step": "Copiando el vídeo…", "error": ""}
        sesion.guardar()
        self._lanzar(self._preparar_local, sesion, origen, pesado=True)

    def _preparar_local(self, sesion, origen: str) -> None:
        fuente = Path(origen)
        if not fuente.exists():
            raise RuntimeError("No se encuentra el archivo de vídeo")
        destino = sesion.dir / ("fuente" + fuente.suffix.lower())
        if not destino.exists() or destino.stat().st_size != fuente.stat().st_size:
            shutil.copy2(fuente, destino)
        info = media.probe(destino)
        sesion.datos.update(
            {
                "src_file": destino.name,
                "title": sesion.datos.get("title") or fuente.name,
                "channel": sesion.datos.get("channel") or "Vídeo del ordenador",
                "duration": round(float(info.get("duration") or 0.0), 2),
                "quality": int(info.get("height") or 0),
                "has_recording": True,
                "local": True,
            }
        )
        sesion.log(f"Vídeo copiado ({destino.name})")
        sesion.guardar()
        self._analizar(sesion, destino, directo=False)

    def preparar_enlace(self, sesion) -> None:
        self._cancelar.discard(sesion.id)
        sesion.datos.update({"status": "preparando", "running": False})
        sesion.datos["analysis"] = {"state": "running", "pct": 1, "step": "Conectando…", "error": ""}
        sesion.guardar()
        self._lanzar(self._preparar_enlace, sesion, pesado=True)

    def _preparar_enlace(self, sesion) -> None:
        url = sesion.datos.get("url") or ""
        if not stream.is_url(url):
            raise RuntimeError("El enlace no es válido")
        info = {}
        try:
            info = sessions_mod.live_info(url)
        except Exception as exc:  # noqa: BLE001
            sesion.log("No se pudo leer la información del enlace: " + str(exc)[:200])
        if info.get("title"):
            sesion.datos["title"] = info["title"]
        if info.get("uploader"):
            sesion.datos["channel"] = info["uploader"]
            sesion.datos["login"] = sesion.datos.get("login") or info["uploader"]
        if info.get("id"):
            sesion.datos["video_id"] = info["id"]
        if float(info.get("duration") or 0) > 0:
            sesion.datos["duration"] = round(float(info["duration"]), 2)
        sesion.datos["bcast"] = bool(info.get("live"))
        sesion.guardar()
        if info.get("upcoming"):
            raise RuntimeError("Ese directo todavía no ha empezado. Prueba cuando esté en vivo.")
        if info.get("live"):
            self._arrancar_grabadora(sesion)
            return

        total_vod = float(sesion.datos.get("duration") or 0.0)
        ajustes = sesion.settings
        ini = max(0.0, float(ajustes.get("vod_from") or 0.0))
        fin = float(ajustes.get("vod_to") or 0.0)
        if total_vod > 0:
            ini = min(ini, max(0.0, total_vod - 6.0))
            fin = max(ini + 5.0, min(fin or total_vod, total_vod))

        # Un VOD de muchas horas no se puede bajar ni analizar entero en un
        # PC pequeño. Por defecto se estudian los primeros 30 minutos; el
        # usuario puede elegir otro tramo con «Desde» y «Hasta».
        LIMITE_VOD = 1800.0
        if total_vod > LIMITE_VOD and fin - ini > LIMITE_VOD:
            fin = min(total_vod, ini + LIMITE_VOD)
            ajustes["vod_from"] = ini
            ajustes["vod_to"] = fin
            sesion.log(
                f"VOD de {total_vod / 3600:.1f} h: se analizan los primeros "
                f"{int(fin // 60)} min. Cambia «Desde» y «Hasta» para elegir otro tramo."
            )
        con_tramo = total_vod > 0 and fin - ini < total_vod - 1.0

        # Video normal o directo ya terminado: como Clipsito, se baja solo
        # el audio (unos segundos) y se buscan los momentos sin esperar al
        # video entero. Cada momento se descarga después, por separado.
        sesion.datos["vod"] = {
            "done": 0,
            "dur": round(total_vod, 1),
            "picks": 0,
            "range": None,
            "step": ("Descargando el audio del tramo elegido…" if con_tramo
                     else "Descargando el audio del vídeo…"),
        }
        sesion.datos["status"] = "preparando"
        sesion.datos["running"] = False
        sesion.guardar()

        def progreso(pct, texto):
            sesion.datos["analysis"] = {
                "state": "running", "pct": max(1, int(pct * 0.25)),
                "step": texto, "error": "",
            }
            if int(pct) % 10 == 0:
                sesion.guardar()

        nombre_audio = f"audio_{int(ini)}_{int(fin)}" if con_tramo else "audio"
        audio = stream.download_audio(
            url, sesion.dir, name=nombre_audio,
            start=ini, end=fin if con_tramo else None,
            progress=progreso, log=sesion.log,
            cancel=lambda: sesion.id in self._cancelar,
        )
        info_audio = media.probe_any(audio)
        dur_audio = float(info_audio.get("duration") or 0.0)
        sesion.datos.update(
            {
                "audio_file": audio.name,
                # La duración del VOD es la del vídeo completo, no la del
                # tramo de audio que acabamos de bajar.
                "duration": round(total_vod or dur_audio, 2),
                "has_recording": True,
            }
        )
        if con_tramo:
            sesion.datos["vod"]["audio_start"] = round(ini, 2)
        sesion.datos["vod"]["dur"] = round(total_vod or dur_audio, 1)
        sesion.datos["vod"]["step"] = "Buscando los mejores momentos…"
        sesion.log("Audio listo: se analizan los momentos y solo se descargan esos trozos.")
        sesion.guardar()
        self._analizar(sesion, audio, directo=False)

    # --------------------------------------------------------------- grabación
    def _arrancar_grabadora(self, sesion) -> None:
        sid = sesion.id
        if sid in self._grabadoras:
            return
        grabadora = sessions_mod.Recorder(
            sesion.datos.get("url") or "",
            sesion.dir,
            name=sesion.datos.get("channel") or sesion.datos.get("title") or "directo",
            height=int(sesion.datos.get("quality") or 1080),
        )
        try:
            grabadora.start()
            if grabadora.error and not grabadora.alive():
                raise RuntimeError(grabadora.error)
        except Exception as exc:  # noqa: BLE001
            sesion.datos.update({"status": "error", "running": False, "error": str(exc)[:400]})
            sesion.log("No se pudo grabar: " + str(exc)[:300])
            sesion.guardar()
            raise
        self._grabadoras[sid] = grabadora
        # Grabación nueva = otro archivo de audio: la transcripción anterior
        # tenía los tiempos de la grabación vieja y los subtítulos salían
        # cruzados en los cortes nuevos.
        sesion.borrar_transcripcion()
        sesion.datos.update(
            {
                "rec_file": grabadora.path.name,
                "status": "grabando",
                "running": True,
                "user_stop": False,
                "buffer": 0,
                "rec_from": 0.0,
                "rec_to": 0.0,
                "has_recording": True,
            }
        )
        sesion.log("Grabando el directo…")
        sesion.guardar()
        threading.Thread(target=self._vigilar_grabadora, args=(sesion, grabadora),
                         daemon=True, name="vigilar-directo").start()

    def _vigilar_grabadora(self, sesion, grabadora) -> None:
        inicio = grabadora.started_at or time.time()
        while grabadora.proc is not None and grabadora.proc.poll() is None:
            if sesion.id in self._cancelar:
                grabadora.stop()
                break
            time.sleep(2)
            sesion.datos["recorded"] = round(time.time() - inicio, 1)
            sesion.datos["rec_to"] = sesion.datos["recorded"]
            if int(time.time() - inicio) % 30 < 3:
                sesion.guardar()
        self._grabadoras.pop(sesion.id, None)
        self._protegidas[sesion.id] = time.time()
        if grabadora.error:
            sesion.datos["error"] = grabadora.error
            sesion.log("La grabación terminó con error: " + grabadora.error[:250])
        sesion.datos.update({"running": False, "status": "terminado"})
        sesion.datos["recorded"] = round(time.time() - inicio, 1)
        sesion.datos["has_recording"] = sesion.src_path() is not None
        sesion.guardar()
        if grabadora.error and not grabadora.path.exists():
            return
        if sesion.datos.get("settings", {}).get("auto", True):
            try:
                self._analizar(sesion, grabadora.path, directo=True)
            except Exception as exc:  # noqa: BLE001
                self._registrar_fallo(exc, (sesion,))

    def detener(self, sesion) -> dict:
        grabadora = self._grabadoras.get(sesion.id)
        if grabadora is not None:
            grabadora.stop()
            self._protegidas[sesion.id] = time.time()
        if grabadora is None and sesion.datos.get("vod"):
            self._cancelar.add(sesion.id)
        sesion.datos.update({"running": False, "status": "terminado", "user_stop": True})
        if grabadora is not None:
            sesion.datos["recorded"] = round(
                max(0.0, time.time() - (grabadora.started_at or time.time())), 1
            )
        sesion.guardar()
        return sesion.resumen()

    def reanudar(self, sesion) -> dict:
        if sesion.datos.get("local"):
            # volver a analizar el vídeo del ordenador
            src = sesion.src_path()
            if src is None:
                raise RuntimeError("El vídeo de esta sesión ya no está en el disco")
            if sesion.datos.get("status") in ("preparando", "analizando"):
                return sesion.resumen()
            sesion.datos.update({"status": "analizando", "running": False, "user_stop": False})
            sesion.guardar()
            self._lanzar(self._analizar, sesion, src, False, pesado=True)
            return sesion.resumen()
        if sesion.datos.get("vod"):
            vod = sesion.datos.get("vod") or {}
            # Si ya hay cortes en marcha no se duplica el trabajo: pulsar
            # «reanudar» varias veces solo encolaba análisis completos.
            if any(c.get("state") in ("esperando", "procesando") for c in sesion.clips):
                return sesion.resumen()
            # Mientras se prepara o analiza, los clics no encolan más trabajo.
            if sesion.datos.get("status") in ("preparando", "analizando"):
                return sesion.resumen()
            self._cancelar.discard(sesion.id)
            sesion.datos.update({"running": False, "user_stop": False})
            audio = sesion.audio_path()
            if not vod.get("range") and audio is not None:
                sesion.datos["status"] = "analizando"
                sesion.guardar()
                self._programar_analisis(sesion, audio)
                return sesion.resumen()
            # ya está analizado: recuperar solo los cortes a medias
            pendientes = [
                c for c in sesion.clips
                if c.get("source") == "auto" and c.get("state") in ("esperando", "procesando", "error")
            ]
            if pendientes:
                for clip in pendientes:
                    clip.update({"state": "esperando", "step": "En cola…", "error": ""})
                sesion.datos["error"] = ""
                sesion.datos["status"] = "analizando"
                sesion.guardar()
                for clip in pendientes:
                    self._lanzar(self._render, sesion, clip["id"], pesado=True)
                return sesion.resumen()
            if audio is None:
                self._lanzar(self._preparar_enlace, sesion, pesado=True)
                return sesion.resumen()
            # Nada que reintentar: se deja el estado limpio y se responde al
            # momento, sin volver a analizar el vídeo entero.
            sesion.datos["status"] = "terminado"
            sesion.datos["error"] = ""
            if (sesion.datos.get("analysis") or {}).get("state") != "done":
                sesion.datos["analysis"] = {
                    "state": "done", "pct": 100, "step": "Análisis ya hecho", "error": "",
                }
            sesion.guardar()
            return sesion.resumen()
        # Directo guardado: si el análisis quedó a medias (se cerró la app, se
        # reinició el equipo, falló ffmpeg…) «Reintentar» debe escuchar la
        # grabación que YA está en el disco. Antes solo existía «volver a
        # grabar»: el archivo se salvaba pero sus cortes se perdían para
        # siempre, que es justo lo que le pasaba al usuario.
        # Un análisis en marcha no se interrumpe con otra grabación.
        if sesion.datos.get("status") in ("preparando", "analizando") or (
            sesion.datos.get("analysis") or {}
        ).get("state") == "running":
            return sesion.resumen()
        if self._puede_reanalizar(sesion):
            return self.reanalizar(sesion)
        # Cortes de un directo que quedaron a medias (se cerró la app mientras
        # se creaban, falló el codificador…). Se reintentan antes de grabar
        # nada nuevo: antes el botón empezaba otra grabación y esos cortes se
        # quedaban en «error» para siempre.
        if not sesion.datos.get("running") and sesion.src_path() is not None:
            atascados = [
                c for c in sesion.clips
                if c.get("source") == "auto" and c.get("state") == "error"
            ]
            if atascados:
                for clip in atascados:
                    clip.update({"state": "esperando", "step": "En cola…", "error": ""})
                sesion.datos.update({"status": "analizando", "error": ""})
                sesion.guardar()
                for clip in atascados:
                    self._lanzar(self._render, sesion, clip["id"], pesado=True)
                return sesion.resumen()
        self._arrancar_grabadora(sesion)
        return sesion.resumen()

    def seguir_tramo(self, sesion, minutos: float | None = None) -> dict:
        """Analiza el tramo siguiente de un VOD largo, conservando los clips."""
        if sesion.datos.get("local") or not sesion.datos.get("vod"):
            raise RuntimeError("Esto solo sirve para vídeos largos guardados.")
        if sesion.datos.get("status") in ("preparando", "analizando") or (
            (sesion.datos.get("analysis") or {}).get("state") == "running"
        ):
            raise RuntimeError("Ya se está analizando este vídeo. Espera a que termine.")
        vod = sesion.datos["vod"]
        total = float(sesion.datos.get("duration") or vod.get("dur") or 0)
        anterior = list(vod.get("range") or [])
        ini = round(float(anterior[1]) if len(anterior) == 2 else 0.0, 2)
        if total > 0 and ini >= total - 5:
            raise RuntimeError("Ya se analizó el vídeo completo.")
        largo = max(60.0, min(1800.0, float(minutos or 30) * 60.0))
        fin = round(min(total, ini + largo) if total > 0 else ini + largo, 2)
        self._cancelar.discard(sesion.id)
        sesion.datos.update({
            "running": False, "user_stop": False, "status": "preparando", "error": "",
        })
        vod.update({
            "audio_start": round(ini, 2),
            "dur": round(total, 1),
            "step": (f"Descargando el tramo {int(ini // 60)}:{int(ini % 60):02d}-"
                     f"{int(fin // 60)}:{int(fin % 60):02d}…"),
        })
        sesion.log(f"Analizando también el tramo {int(ini // 60)}:{int(ini % 60):02d}-"
                   f"{int(fin // 60)}:{int(fin % 60):02d} del vídeo.")
        sesion.guardar()
        self._lanzar(self._seguir_tramo_job, sesion, ini, fin, pesado=True)
        return sesion.resumen()

    def _seguir_tramo_job(self, sesion, ini: float, fin: float) -> None:
        url = sesion.datos.get("url") or ""
        try:
            def progreso(pct, texto):
                sesion.datos["analysis"] = {
                    "state": "running", "pct": max(1, int(pct * 0.25)),
                    "step": texto, "error": "",
                }
                if int(pct) % 10 == 0:
                    sesion.guardar()

            audio = stream.download_audio(
                url, sesion.dir, name=f"audio_{int(ini)}_{int(fin)}",
                start=ini, end=fin,
                progress=progreso, log=sesion.log,
                cancel=lambda: sesion.id in self._cancelar,
            )
            vod = sesion.datos["vod"]
            sesion.datos["audio_file"] = audio.name
            sesion.datos["has_recording"] = True
            vod["audio_start"] = round(ini, 2)
            vod["step"] = "Buscando los mejores momentos…"
            sesion.log("Audio listo: analizando el nuevo tramo.")
            sesion.guardar()
            self._programar_analisis(sesion, audio, directo=False, forzar=True)
        except Exception as exc:  # noqa: BLE001
            sesion.datos.update({"status": "error", "error": str(exc)[:400]})
            sesion.datos["vod"]["step"] = ""
            sesion.log("No se pudo analizar el tramo: " + str(exc)[:200])
            sesion.guardar()
            self._registrar_fallo(exc, (sesion,))

    def _puede_reanalizar(self, sesion) -> bool:
        if sesion.datos.get("local") or sesion.datos.get("vod"):
            return False
        if not sesion.datos.get("has_recording") or sesion.datos.get("running"):
            return False
        if sesion.src_path() is None:
            return False
        if (sesion.datos.get("analysis") or {}).get("state") == "done":
            return False
        # Solo cuando algo falló de verdad: así «Reanudar grabación» en un
        # directo que terminó bien sigue grabando, como siempre.
        if sesion.datos.get("status") != "error" and (
            sesion.datos.get("analysis") or {}
        ).get("state") != "error":
            return False
        # Ya hay cortes de este directo: no se repite el análisis entero.
        if any(c.get("source") == "auto" for c in sesion.clips):
            return False
        # Un análisis en marcha no se duplica.
        return not any(c.get("state") in ("esperando", "procesando") for c in sesion.clips)

    def reanalizar(self, sesion) -> dict:
        """Vuelve a analizar la grabación de un directo que ya está en disco."""
        src = sesion.src_path()
        if src is None:
            raise RuntimeError("La grabación de este directo ya no está en el disco")
        with self._analisis_lock:
            if sesion.id in self._analizando:
                return sesion.resumen()
        self._cancelar.discard(sesion.id)
        sesion.datos.update({
            "status": "analizando", "running": False, "user_stop": False, "error": "",
        })
        sesion.log("Analizando la grabación guardada…")
        sesion.guardar()
        # ``forzar``: aunque haya quedado un rango de análisis a medias, se
        # vuelve a escuchar el audio completo de la grabación.
        self._lanzar(self._analizar, sesion, src, True, True, pesado=True)
        return sesion.resumen()

    @staticmethod
    def _archivos_grabacion(sesion) -> list[Path]:
        """Grabaciones de la sesión que siguen en el disco.

        Un mismo directo puede tener varios archivos (uno por cada vez que se
        reanudó la grabación). Se cuentan todos para que el límite de espacio
        y «liberar» no dejen archivos viejos ocupando disco.
        """
        fijos: list[Path] = []
        vistos: set[str] = set()
        for clave in ("src_file", "rec_file", "audio_file"):
            nombre = str(sesion.datos.get(clave) or "")
            if not nombre or nombre in vistos:
                continue
            vistos.add(nombre)
            ruta = sesion.dir / nombre
            try:
                if ruta.is_file():
                    fijos.append(ruta)
            except OSError:
                pass
        protegidos = {str(c.get("file") or "") for c in sesion.clips}
        try:
            entradas = list(sesion.dir.iterdir())
        except OSError:
            return fijos
        for ruta in entradas:
            if ruta in fijos or ruta.name in protegidos:
                continue
            try:
                if not ruta.is_file():
                    continue
            except OSError:
                continue
            # Las grabaciones llevan la fecha y la hora en el nombre.
            if re.search(r"_\d{8}_\d{6}\.[a-z0-9]+$", ruta.name):
                fijos.append(ruta)
        return fijos

    def liberar(self, sesion) -> dict:
        if self._grabadoras.get(sesion.id) is not None:
            raise RuntimeError("Detén la grabación antes de liberar espacio")
        liberado = 0
        borrados: set[str] = set()
        for path in self._archivos_grabacion(sesion):
            try:
                tamano = path.stat().st_size
                path.unlink()
            except OSError:
                # El archivo está en uso (por ejemplo lo tiene abierto ffmpeg):
                # se conserva la referencia para poder liberarlo más tarde.
                continue
            liberado += tamano
            borrados.add(path.name)
        for key in ("src_file", "rec_file", "audio_file"):
            nombre = str(sesion.datos.get(key) or "")
            if nombre and nombre in borrados:
                sesion.datos[key] = ""
        for path in sesion.dir.glob("tramo_*"):
            try:
                if path.is_file():
                    liberado += path.stat().st_size
                    path.unlink()
            except OSError:
                pass
        for path in sesion.dir.glob("trim_*.mp4"):
            try:
                if path.is_file():
                    liberado += path.stat().st_size
                    path.unlink()
            except OSError:
                pass
        siguen = []
        for seg in sesion.datos.get("vod_segs") or []:
            ruta = sesion.dir / (seg.get("file") or "")
            if seg.get("file") and ruta.exists():
                siguen.append(seg)
        sesion.datos["vod_segs"] = siguen
        sesion.datos["has_recording"] = sesion.src_path() is not None
        if sesion.medio_transcripcion() is None:
            sesion.borrar_transcripcion()
        sesion.guardar()
        return {"freed": liberado}

    # ---------------------------------------------------------------- analizar
    def _estado(self, sesion: Sesion, pct: int, texto: str, guardar: bool = False) -> None:
        sesion.datos["analysis"] = {
            "state": "running", "pct": max(0, min(100, int(pct))), "step": texto, "error": "",
        }
        if guardar:
            sesion.guardar()

    def _programar_analisis(self, sesion, src: Path, directo: bool = False,
                            forzar: bool = False) -> None:
        """Encola un análisis; ``_analizar`` evita duplicados si ya hay uno."""
        self._lanzar(self._analizar, sesion, src, directo, forzar, pesado=True)

    @staticmethod
    def _ya_analizado(sesion) -> bool:
        vod = sesion.datos.get("vod") or {}
        return bool(vod.get("range")) and int(vod.get("picks") or 0) > 0

    def _analizar(self, sesion, src: Path, directo: bool = False,
                  forzar: bool = False) -> None:
        # Un solo análisis a la vez por sesión: si llegan varios (botones,
        # reintentos, tareas repetidas) solo se hace el primero. Y si el vídeo
        # ya está analizado, un reintento no vuelve a escuchar la hora entera.
        with self._analisis_lock:
            if sesion.id in self._analizando:
                return
            self._analizando.add(sesion.id)
        try:
            if not forzar and self._ya_analizado(sesion):
                # Ya estaba analizado: el reintento solo debe recuperar los
                # cortes que falten, no volver a escuchar todo el vídeo.
                cambios = False
                if (sesion.datos.get("analysis") or {}).get("state") != "done":
                    sesion.datos["analysis"] = {
                        "state": "done", "pct": 100, "step": "Análisis ya hecho", "error": "",
                    }
                    cambios = True
                en_curso = any(
                    c.get("state") in ("esperando", "procesando") for c in sesion.clips
                )
                if not en_curso and sesion.datos.get("status") in ("analizando", "preparando"):
                    sesion.datos["status"] = "terminado"
                    sesion.datos["error"] = ""
                    cambios = True
                if sesion.datos.get("vod") and sesion.datos["vod"].get("step"):
                    sesion.datos["vod"]["step"] = ""
                    cambios = True
                if cambios:
                    sesion.guardar()
                return
            self._analizar_base(sesion, src, directo)
        finally:
            with self._analisis_lock:
                self._analizando.discard(sesion.id)

    def _analizar_base(self, sesion, src: Path, directo: bool = False) -> None:
        # El análisis (Whisper + YAMNet) ocupa la CPU entera en un equipo
        # pequeño. Si se cruza con un render, los dos tardan muchísimo más.
        with self._cpu:
            self._analizar_base_cpu(sesion, src, directo)

    def _analizar_base_cpu(self, sesion, src: Path, directo: bool = False) -> None:
        from app import audio_events

        sid = sesion.id
        es_vod = bool(sesion.datos.get("vod")) and not bool(sesion.datos.get("local"))
        sesion.datos["status"] = "analizando"
        self._estado(sesion, 1, "Leyendo el audio…", guardar=True)
        info = media.probe_any(src)
        if not info.get("has_audio", True):
            if directo:
                raise RuntimeError(
                    "La grabación se guardó sin audio, así que no se pueden buscar los "
                    "mejores momentos. Vuelve a grabar el directo con esta versión: "
                    "ahora el sonido se guarda siempre."
                )
            raise RuntimeError(
                "Este vídeo no tiene pista de audio: no se pueden buscar los mejores "
                "momentos."
            )
        duracion = float(info.get("duration") or 0.0)
        dur_vod = float(sesion.datos.get("duration") or duracion)
        vod = sesion.datos.get("vod") or {}
        offset_vod = float(vod.get("audio_start") or 0.0) if es_vod else 0.0
        sesion.datos.update(
            {"duration": round(dur_vod if es_vod else duracion, 2),
             "quality": int(info.get("height") or sesion.datos.get("quality") or 0),
             "has_recording": True}
        )

        ajustes = sesion.settings
        inicio, fin = 0.0, duracion
        if es_vod and duracion > 0 and "audio_start" not in vod:
            # Se bajó el audio completo: el tramo elegido se recorta aquí.
            ini = float(ajustes.get("vod_from") or 0.0)
            hasta = float(ajustes.get("vod_to") or 0.0) or duracion
            ini = max(0.0, min(ini, max(0.0, duracion - 6.0)))
            inicio = ini
            fin = max(ini + 5.0, min(hasta, duracion))
        tramo = max(0.5, fin - inicio)
        pcm = media.extract_pcm(src, inicio, tramo)
        if pcm is None or len(pcm) == 0:
            raise RuntimeError("El archivo no tiene audio: no se pueden buscar los mejores momentos")

        modelo = self.almacen.ajustes["subs"].get("model", "small")
        idioma = sesion.settings.get("subs") or "auto"
        if idioma in ("off", ""):
            idioma = "auto"

        transcript: dict = {}
        eventos = None
        if es_vod:
            # Un VOD se analiza ya con el audio descargado: no se espera a
            # transcribir la hora entera. Cada corte transcribe su trozo.
            self._estado(sesion, 24, "Buscando los mejores momentos…", guardar=True)
            sesion.log("Analizando el audio del vídeo…")
        else:
            if not config.whisper_ready(modelo):
                raise RuntimeError(
                    "Falta el modelo de voz para los subtítulos. "
                    "Abre «Espacio y exportación» y descarga el modelo «Precisos»."
                )
            self._estado(sesion, 4, "Escuchando lo que se dice…", guardar=True)

            def progreso(pct, texto):
                self._estado(sesion, 4 + int(pct * 0.66), texto)
                if int(pct) in (0, 25, 50, 75, 100):
                    sesion.guardar()

            transcript = transcribe.transcribe(
                src, str(config.whisper_dir(modelo)), idioma,
                progress=progreso, cancel=lambda: sid in self._cancelar, pcm=pcm,
            )
            sesion.guardar_transcripcion(transcript, src)
            sesion.datos["language"] = transcript.get("language") or ""

            onnx = config.sound_model()
            if onnx and Path(onnx).exists():
                self._estado(sesion, 72, "Reconociendo gritos, risas y aplausos…", guardar=True)
                try:
                    eventos = audio_events.score_windows(
                        pcm, onnx, window=moments.WINDOW,
                        progress=lambda p, m: self._estado(sesion, 72 + int(p * 0.18), m),
                        cancel=lambda: sid in self._cancelar,
                    )
                except Exception as exc:  # noqa: BLE001
                    sesion.log("No se pudo usar el detector de sonidos: " + str(exc)[:200])

        self._estado(sesion, 92, "Buscando los mejores momentos…", guardar=True)
        sens = str(ajustes.get("sensitivity") or "media")
        agresividad = {"alta": 1, "media": 3, "baja": 5}.get(sens, 3)
        max_len = max(10, int(ajustes.get("max_len") or 60))
        min_len = max(8, min(max_len - 2, int(max_len * 0.42)))
        detectar = str(ajustes.get("detect") or "mix")
        if detectar == "chat":
            eventos = None
        cantidad = max(1, min(15, int(round(max(1.0, duracion) / 120.0)) or 1))
        pedidos = int(ajustes.get("vod_n") or 0)
        if es_vod:
            cantidad = max(1, min(30, pedidos or 8))
        encontrados = moments.detect_moments(
            pcm, 16000, transcript, count=cantidad, min_len=min_len, max_len=max_len,
            aggressiveness=agresividad, total_duration=tramo, events=eventos,
        )
        if es_vod and encontrados:
            for m in encontrados:
                m["start"] = round(float(m.get("start") or 0.0) + inicio + offset_vod, 2)
                m["end"] = round(float(m.get("end") or 0.0) + inicio + offset_vod, 2)
        if not encontrados and tramo > 1:
            largo = min(tramo, max_len)
            encontrados = [{
                "start": round(inicio + offset_vod, 2), "end": round(inicio + offset_vod + largo, 2),
                "duration": round(largo, 2), "score": 0.0,
            }]

        # datos para el gráfico de actividad (PCM entero vectorizado)
        paso = max(1, int(16000 * 5))
        pcm32 = np.asarray(pcm, dtype=np.float32)
        n_bloques = len(pcm32) // paso
        medias = []
        if n_bloques:
            bloques = pcm32[: n_bloques * paso].reshape(n_bloques, paso)
            medias.append(np.einsum("ij,ij->i", bloques, bloques) / paso)
        resto = pcm32[n_bloques * paso:]
        if len(resto):
            medias.append(np.asarray([float(np.mean(resto * resto))], dtype=np.float32))
        if medias:
            rms = np.sqrt(np.concatenate(medias)) + 1e-9
            niveles = np.clip(20.0 * np.log10(rms) + 55.0, 0.0, 60.0)
            onda = [round(float(v), 1) for v in niveles]
        else:
            onda = []
        fin_abs = fin + offset_vod
        if inicio + offset_vod > 0:
            onda = [0.0] * int((inicio + offset_vod) / 5.0) + onda
        sesion.datos.update(
            {
                "audio_chart": onda,
                "audio_ok": True,
                "chart": [],
                "chart_end": round(fin_abs if es_vod else duracion, 1),
                "chat_ok": False,
                "recorded": round(fin_abs if es_vod else duracion, 1),
                "peaks": [],
                "views": None,
            }
        )
        if secciones_chat := self._pseudo_chat(onda):
            sesion.datos["chart"] = secciones_chat
            sesion.datos["chat_ok"] = False

        existentes = {round(float(c.get("a") or 0), 1) for c in sesion.clips}
        nuevos = 0
        creados = []
        # Los momentos están en segundos absolutos del VOD; el audio bajado
        # puede empezar más adelante (audio_start), así que el límite de la
        # ventana también es absoluto.
        tope_ventana = (fin + offset_vod) if es_vod else duracion
        for m in encontrados:
            a, b = self._ventana(m, tope_ventana, ajustes)
            if a is None:
                continue
            if any(abs(a - x) < 2.0 for x in existentes):
                continue
            words = transcribe.words_between(
                transcript, a - offset_vod, b - offset_vod
            )
            texto = " ".join(w["word"] for w in words).strip()
            motivo = {
                "chat": "Pico de chat",
                "audio": "Pico de audio",
                "mix": "Chat y voz",
            }.get(detectar, "Momento destacado")
            if texto:
                motivo += " · " + " ".join(texto.split()[:8])
            sesion.log(f"Momento en {int(a // 60)}:{int(a % 60):02d} · {b - a:.0f} s")
            clip = sesion.nuevo_clip(
                a, b, source="auto", reason=motivo, sig=detectar,
                score=float(m.get("score") or 0), tpl=self._tpl_id(sesion),
            )
            if texto:
                clip["title"] = self._titulo(texto, sesion)
                clip["hook"] = " ".join(texto.split()[:7]).upper()
                clip["hook_src"] = clip["hook"]
            # Los cortes se crean «pendientes»: no se renderizan los 11 de
            # golpe (en un portátil eso son casi dos horas de cola). Se crea
            # solo el mejor y el resto se pide desde su tarjeta o con
            # «Crear los pendientes».
            clip["state"] = "pendiente"
            clip["step"] = "Pendiente de crear"
            sesion.datos["peaks"].append(round((a + b) / 2, 2))
            sesion.guardar()
            creados.append(clip)
            nuevos += 1

        if creados:
            mejor = max(creados, key=lambda c: float(c.get("score") or 0))
            mejor.update({"state": "esperando", "step": "Preparando el corte…"})
            sesion.guardar()
            self._lanzar(self._render, sesion, mejor["id"], pesado=True)

        if not sesion.clips:
            raise RuntimeError("No se encontró ningún momento con voz en este vídeo")

        sesion.datos["analysis"] = {
            "state": "done", "pct": 100,
            "step": f"{nuevos} cortes nuevos" if nuevos else "Sin momentos nuevos",
            "error": "",
        }
        sesion.datos["status"] = "terminado"
        if sesion.datos.get("vod"):
            # Rango en segundos absolutos del VOD y unión de los tramos ya
            # analizados (el botón «siguiente tramo» puede llamar varias veces).
            rango = [round(inicio + offset_vod, 1), round(fin_abs, 1)]
            anterior = list(vod.get("range") or [])
            if len(anterior) == 2:
                rango = [min(rango[0], float(anterior[0])),
                         max(rango[1], float(anterior[1]))]
            sesion.datos["vod"]["range"] = rango
            # «dur» es la duración total del VOD, no la del tramo analizado.
            sesion.datos["vod"]["dur"] = round(max(float(vod.get("dur") or 0), tramo), 1)
            sesion.datos["vod"]["picks"] = max(int(vod.get("picks") or 0), len(encontrados))
            sesion.datos["vod"]["step"] = ""
            sesion.datos["vod"]["done"] = len(
                [c for c in sesion.clips if c.get("source") == "auto" and c.get("state") == "listo"]
            )
        sesion.log(f"Análisis terminado: {nuevos} cortes nuevos")
        sesion.guardar()

    def _pseudo_chat(self, onda: list[float]) -> list[int]:
        """Sin chat real, la actividad del chat se estima con los picos de voz."""
        if not onda:
            return []
        return [max(0, int(round(v / 6.0))) for v in onda]

    def _ventana(self, momento: dict, duracion: float, ajustes: dict):
        inicio = float(momento.get("start") or 0.0)
        fin = float(momento.get("end") or 0.0)
        tope = max(10, int(ajustes.get("max_len") or 60))
        pre = max(0, float(ajustes.get("pre") or 45))
        post = max(0, float(ajustes.get("post") or 15))
        centro = (inicio + fin) / 2
        a = max(0.0, inicio - min(12.0, pre * 0.25))
        b = min(duracion or fin, fin + min(8.0, post * 0.25))
        if b - a > tope:
            a = max(0.0, centro - tope / 2)
            b = a + tope
        if b > (duracion or b):
            b = duracion or b
            a = max(0.0, b - tope)
        if b - a < 4.0:
            return None, None
        return round(a, 2), round(b, 2)

    def _tpl_id(self, sesion) -> str:
        tpl = sesion.settings.get("template") or self.almacen.plantillas.get("default")
        return self.almacen.plantilla(tpl).get("id") or "desenfocado"

    @staticmethod
    def _titulo(texto: str, sesion) -> str:
        limpio = " ".join(str(texto).split())
        if len(limpio) > 58:
            limpio = limpio[:55].rsplit(" ", 1)[0] + "…"
        return limpio[:1].upper() + limpio[1:] if limpio else (sesion.datos.get("channel") or "")

    # ----------------------------------------------------------------- render
    def renderizar(self, sesion, clip: dict) -> None:
        clip.update({"state": "esperando", "step": "En cola…", "error": ""})
        sesion.guardar()
        self._lanzar(self._render, sesion, clip["id"], pesado=True)

    def renderizar_draft(self, sesion, clip: dict) -> dict:
        """Vista rápida a 360p para decidir antes de renderizar a 1080p."""
        clip.update({"state": "esperando", "step": "Creando vista rápida…", "error": ""})
        sesion.guardar()
        self._lanzar(self._render, sesion, clip["id"], {"draft": True}, pesado=True)
        return {"ok": True}

    def renderizar_pendientes(self, sesion, draft: bool = False) -> dict:
        """Crea los cortes que quedaron «pendientes» a petición del usuario."""
        pendientes = [c for c in sesion.clips if c.get("state") == "pendiente"]
        if not pendientes:
            return {"ok": True, "queued": 0}
        for clip in pendientes:
            clip.update({"state": "esperando", "step": "En cola…", "error": ""})
        sesion.datos["error"] = ""
        sesion.log(f"Creando {len(pendientes)} "
                   f"{'vistas rápidas' if draft else 'cortes'} pendientes…")
        sesion.guardar()
        for clip in pendientes:
            self._lanzar(
                self._render, sesion, clip["id"],
                {"draft": True} if draft else None, pesado=True,
            )
        return {"ok": True, "queued": len(pendientes)}

    def _render(self, sesion, cid: str, body: dict | None = None) -> None:
        # Pulsar «Reexportar» dos veces encolaba dos renders del mismo corte.
        # Los dos escribían en el mismo MP4: el archivo quedaba roto y la app
        # lo marcaba como «listo» igualmente. Ahora el segundo se ignora.
        clave = (sesion.id, cid)
        with self._en_render_lock:
            if clave in self._en_render:
                sesion.log("Ese corte ya se está creando: se ignora la petición repetida.")
                return
            self._en_render.add(clave)
        try:
            self._render_one(sesion, cid, body)
        except Exception as exc:  # noqa: BLE001
            clip = sesion.buscar_clip(cid)
            if clip is not None:
                clip["state"] = "error"
                clip["step"] = ""
                clip["error"] = str(exc)[:400]
                sesion.log("ERROR en el corte: " + str(exc)[:300])
                sesion.guardar()
                self._quizas_terminar_vod(sesion)
            raise
        finally:
            with self._en_render_lock:
                self._en_render.discard(clave)

    def _render_one(self, sesion, cid: str, body: dict | None = None) -> None:
        clip = sesion.buscar_clip(cid)
        if clip is None:
            return
        src = sesion.src_path()
        audio = sesion.audio_path()
        # El corte se hace del archivo del que salió, no del que haya ahora en
        # la carpeta: si el directo se volvió a grabar, el archivo nuevo tiene
        # otro audio y los subtítulos no coincidirían con el vídeo.
        propio = sesion.clip_source(clip)
        if propio is not None:
            src = propio
        elif clip.get("src"):
            raise RuntimeError(
                "La grabación de la que salió este corte ya no está en el disco. "
                "Marca el momento otra vez en el directo actual."
            )
        if src is not None and not sesion.datos.get("local") and not sesion.datos.get("vod"):
            # Cortes creados antes de que existiera este archivo: su grabación
            # era otra (ya borrada) y cortarlos de aquí daría otro momento.
            try:
                nacio = src.stat().st_ctime
            except OSError:
                nacio = 0.0
            if nacio and float(clip.get("created") or 0) < nacio - 30:
                raise RuntimeError(
                    "Este corte salió de una grabación anterior que ya no está en "
                    "el disco. Marca el momento otra vez en el directo actual."
                )
        if src is None and audio is None:
            raise RuntimeError("El vídeo de esta sesión ya no está en el disco")
        if propio is None and src is not None and not sesion.datos.get("local") and not sesion.datos.get("vod"):
            # Los cortes antiguos no guardaban su archivo: se queda atado al
            # actual para que un re-render no coja una grabación posterior.
            clip["src"] = src.name
        # La transcripción solo vale si es del mismo archivo que se va a cortar.
        media_tr = audio or src
        if sesion.datos.get("rec_file") and src is not None:
            # Si hay grabación, manda la grabación: un audio de VOD que quedara
            # de antes tiene otra línea de tiempo.
            media_tr = src
        transcript = sesion.transcripcion(media_tr)
        sesion.datos["status"] = sesion.datos.get("status") or "terminado"
        clip["state"] = "procesando"
        clip["step"] = "Escribiendo los subtítulos…"
        clip["error"] = ""
        sesion.guardar()

        body = body or {}
        draft = bool(body.get("draft"))
        clip["draft"] = draft
        tpl_id = body.get("template") or self._tpl_id(sesion)
        if isinstance(clip.get("tpl"), dict):
            tpl_id = body.get("template") or clip["tpl"].get("id") or tpl_id
        elif isinstance(clip.get("tpl"), str):
            tpl_id = body.get("template") or clip["tpl"] or tpl_id

        tpl = copy.deepcopy(self.almacen.plantilla(tpl_id))
        subs_lang = body.get("subs_lang") or clip.get("subs_lang") or sesion.settings.get("subs") or "auto"
        subs_tr = body.get("subs_tr") if "subs_tr" in body else clip.get("subs_tr", sesion.settings.get("subs_tr") or "")
        a = float(body.get("from", clip.get("a") or 0))
        b = float(body.get("to", clip.get("b") or 0))
        if b <= a:
            raise RuntimeError("El corte no tiene duración")
        clip["a"], clip["b"] = round(a, 2), round(b, 2)
        clip["dur"] = round(b - a, 2)
        clip["at"] = round(a, 2)
        clip["vod_t"] = round(a, 2)
        clip["tpl"] = {"id": tpl.get("id"), "name": tpl.get("name")}
        clip["subs_lang"] = subs_lang

        titulo = body.get("title", clip.get("title") or "")
        clip["title"] = titulo
        hook = body.get("hook", clip.get("hook") or "")
        if not hook and clip.get("hook_src"):
            hook = clip["hook_src"]
        if "hook" in body:
            clip["hook"] = hook

        texto_editado = body.get("subs_text")
        fuente = src
        base = 0.0
        if fuente is None:
            clip["step"] = "Descargando el momento…"
            sesion.guardar()
            fuente, base = self._tramo_vod(
                sesion, a, b, pad=4.0,
                report=lambda pct, texto: self._paso_clip(sesion, clip, pct, texto),
            )
            clip["step"] = "Escribiendo los subtítulos…"
            sesion.guardar()
        firma_palabras = [
            round(a, 2), round(b, 2), str(subs_lang),
            [str(x) for x in (texto_editado or [])],
            sesion.firma_de(transcript),
            str((self.almacen.ajustes.get("subs") or {}).get("model", "small")),
        ]
        cache_palabras = clip.get("words_raw")
        if (
            isinstance(cache_palabras, dict)
            and cache_palabras.get("firma") == firma_palabras
            and isinstance(cache_palabras.get("words"), list)
        ):
            # Reexportar con otra plantilla no obliga a volver a pasar Whisper
            # por el mismo trozo: se guardan las palabras y sus tiempos.
            palabras = cache_palabras["words"]
        else:
            # Si el audio bajado es solo un tramo del VOD, su transcripción está
            # en tiempo relativo mientras que a,b son segundos absolutos.
            vod0 = float((sesion.datos.get("vod") or {}).get("audio_start") or 0.0)
            palabras = self._palabras(
                sesion, media_tr, a - vod0, b - vod0,
                subs_lang, texto_editado, transcript or {},
            )
            if vod0 and palabras:
                palabras = [
                    {**w, "start": float(w["start"]) + vod0, "end": float(w["end"]) + vod0}
                    for w in palabras
                ]
            if palabras and not texto_editado:
                clip["words_raw"] = {"firma": firma_palabras, "words": palabras}

        if palabras:
            texto_clip = " ".join(w["word"] for w in palabras).strip()
            if texto_clip:
                clip["text"] = texto_clip
                clip["lines"] = self._lineas(texto_clip)
                if not titulo:
                    titulo = self._titulo(texto_clip, sesion)
                    clip["title"] = titulo
                if not hook:
                    hook = " ".join(texto_clip.split()[:7]).upper()
                    clip["hook"] = hook
        traduccion = ""
        if subs_tr and subs_lang not in ("off", "") and subs_tr != (sesion.datos.get("language") or ""):
            palabras, traduccion = self._traducir(palabras, subs_tr)

        if subs_lang == "off" or not palabras:
            tpl["subs"] = {}

        if base:
            palabras = [
                {**w, "start": float(w["start"]) - base, "end": float(w["end"]) - base}
                for w in palabras
            ]

        base_name = clip.get("name") or ("corte_" + cid)
        destino = sesion.dir / (f"vista_{base_name}.mp4" if draft else f"{base_name}.mp4")
        # Se renderiza a un archivo temporal y solo se reemplaza cuando el MP4
        # está completo y se puede abrir. Antes, si ffmpeg moría a mitad, el
        # corte se marcaba «listo» y el reproductor se cerraba al abrirlo.
        parcial = sesion.dir / f".{cid}.render.mp4"
        try:
            parcial.unlink(missing_ok=True)
        except OSError:
            pass
        ass_path = sesion.dir / f"{cid}.ass"
        inicio = time.time()
        try:
            clip["no_audio"] = not bool(media.probe_any(fuente).get("has_audio", True))
        except Exception:  # noqa: BLE001
            clip["no_audio"] = False
        clip["step"] = "Creando la vista rápida (360p)…" if draft else "Creando el vídeo 9:16…"
        sesion.guardar()
        usado: dict = {}
        try:
            with self._cpu:
                video.render_clip(
                    fuente, a - base, b - a, parcial, tpl, palabras,
                    title=titulo or "", hook=hook or "",
                    channel=sesion.datos.get("channel") or "",
                    quality=32 if draft else 23,
                    ass_path=ass_path, draft=draft, info=usado,
                )
            valida = media.probe_any(parcial)
            if (
                not valida.get("has_video")
                or float(valida.get("duration") or 0) < max(1.0, (b - a) * 0.5)
                or parcial.stat().st_size < (20_000 if draft else 100_000)
            ):
                raise RuntimeError(
                    "El vídeo salió incompleto (el codificador se cortó antes de "
                    "terminar). Se ha descartado para no dejar un corte roto: "
                    "pulsa «Reintentar»."
                )
            os.replace(parcial, destino)
        except Exception:
            parcial.unlink(missing_ok=True)
            raise

        clip["file"] = destino.name
        thumb = sesion.dir / f"thumb_{cid}.jpg"
        try:
            video.make_thumb(destino, thumb, at=min(0.7, max(0.05, (b - a) / 3)))
            clip["thumb"] = thumb.name
        except Exception:
            clip["thumb"] = None
        if not draft:
            # La vista rápida no se copia a la carpeta «Cortes»: aún no es un
            # clip publicable, solo una muestra para elegir.
            self.almacen.exportar_clip(sesion, clip, destino, forzar=True)
        clip["rev"] = int(clip.get("rev") or 0) + 1
        clip["render_s"] = round(time.time() - inicio, 1)
        clip["encoder"] = usado.get("encoder") or self._encoder.get("active") or "libx264"
        clip["hwdec"] = bool(usado.get("hwdec"))
        if usado.get("fallback"):
            sesion.log("El codificador por hardware falló y se usó el procesador: "
                       + str(usado.get("error_hw", ""))[-250:])
        clip["state"] = "listo"
        clip["step"] = ""
        clip["error"] = ""
        clip["subs_got"] = (sesion.datos.get("language") or "").upper() or None
        clip["subs_tr_got"] = traduccion.upper() or None
        clip["subs_n"] = len(palabras)
        clip["hook"] = clip.get("hook") or ""
        sesion.log(f"{'Vista rápida' if draft else 'Corte'} {clip.get('name')} "
                   f"lista en {clip['render_s']} s")
        if not clip.get("viral"):
            clip["viral"] = self._viral(clip)
        sesion.guardar()
        self._quizas_proyecto(sesion, clip)
        self._quizas_terminar_vod(sesion)

    def _palabras(self, sesion, src: Path, a: float, b: float, idioma: str,
                  texto_editado=None, transcript: dict | None = None) -> list[dict]:
        if transcript is None:
            transcript = sesion.transcripcion(src)
        transcript = transcript or {}
        idioma = (idioma or "auto").lower()
        if texto_editado:
            # una línea por frase, repartidas en el tiempo del corte
            lineas = [ln.strip() for ln in texto_editado if str(ln).strip()]
            if lineas:
                total = max(0.5, b - a)
                paso = total / len(lineas)
                salida = []
                for i, linea in enumerate(lineas):
                    inicio = a + i * paso
                    partes = (linea or "").split()
                    if not partes:
                        continue
                    sub = paso / len(partes)
                    for j, token in enumerate(partes):
                        salida.append({
                            "start": inicio + j * sub,
                            "end": inicio + (j + 1) * sub,
                            "word": token,
                        })
                return salida
        if idioma not in ("auto", "", "off") and (transcript.get("language") or "") != idioma:
            try:
                modelo = self.almacen.ajustes["subs"].get("model", "small")
                with self._cpu:
                    nuevo = transcribe.transcribe(
                        src, str(config.whisper_dir(modelo)), idioma,
                        pcm=media.extract_pcm(src, a, max(0.5, b - a)),
                    )
                for seg in nuevo.get("segments", []):
                    for w in seg.get("words", []):
                        w["start"] += a
                        w["end"] += a
                return transcribe.words_between(nuevo, a, b)
            except Exception as exc:  # noqa: BLE001
                sesion.log("No se pudo escribir en ese idioma: " + str(exc)[:180])
        palabras = transcribe.words_between(transcript, a, b)
        if palabras or transcript or idioma == "off":
            return palabras
        # VOD analizado sin transcribir la hora entera: se escucha solo este
        # corte (unos segundos) para ponerle subtítulos y título.
        try:
            modelo = self.almacen.ajustes["subs"].get("model", "small")
            if not config.whisper_ready(modelo):
                return palabras
            pcm = media.extract_pcm(src, a, max(0.5, b - a))
            if pcm is None or len(pcm) == 0:
                return palabras
            with self._cpu:
                nuevo = transcribe.transcribe(
                    src, str(config.whisper_dir(modelo)), idioma, pcm=pcm,
                )
            for seg in nuevo.get("segments", []):
                for w in seg.get("words", []):
                    w["start"] += a
                    w["end"] += a
            return transcribe.words_between(nuevo, a, b)
        except Exception as exc:  # noqa: BLE001
            sesion.log("No se pudo transcribir el corte: " + str(exc)[:180])
            return palabras

    def _traducir(self, palabras: list[dict], idioma: str) -> tuple[list[dict], str]:
        """Traduce con el servicio público de Google (sin clave ni cuenta)."""
        if not palabras:
            return palabras, ""
        import urllib.parse
        import urllib.request

        grupos: list[list[dict]] = []
        actual: list[dict] = []
        largo = 0
        for w in palabras:
            if actual and largo + len(w["word"]) > 1200:
                grupos.append(actual)
                actual, largo = [], 0
            actual.append(w)
            largo += len(w["word"]) + 1
        if actual:
            grupos.append(actual)

        salida: list[dict] = []
        try:
            for grupo in grupos:
                texto = " ".join(w["word"] for w in grupo)
                url = (
                    "https://translate.googleapis.com/translate_a/single?client=gtx"
                    f"&sl=auto&tl={urllib.parse.quote(idioma)}&dt=t&q={urllib.parse.quote(texto)}"
                )
                with urllib.request.urlopen(url, timeout=15) as resp:
                    data = json.loads(resp.read().decode("utf-8", "ignore"))
                traducido = " ".join(
                    parte[0] for parte in (data[0] or []) if parte and parte[0]
                ).strip()
                tokens = traducido.split()
                if len(tokens) != len(grupo):
                    # reparto proporcional para no romper el karaoke
                    for i, w in enumerate(grupo):
                        ini = int(i * len(tokens) / max(1, len(grupo)))
                        fin = max(ini + 1, int((i + 1) * len(tokens) / max(1, len(grupo))))
                        salida.append({**w, "word": " ".join(tokens[ini:fin]) or w["word"]})
                else:
                    for w, token in zip(grupo, tokens):
                        salida.append({**w, "word": token})
        except Exception:
            return palabras, ""
        return salida, idioma

    def _viral(self, clip: dict) -> dict:
        nota = int(max(0, min(100, 55 + (clip.get("score") or 0) * 12)))
        if nota >= 85:
            etiqueta = "Muy fuerte"
        elif nota >= 70:
            etiqueta = "Fuerte"
        elif nota >= 50:
            etiqueta = "Normal"
        else:
            etiqueta = "Tranquilo"
        razones = []
        if clip.get("score"):
            razones.append("subida de voz")
        if clip.get("hook"):
            razones.append("frase con gancho")
        return {"judge": False, "label": etiqueta, "score": nota, "why": razones[:3]}

    def _quizas_proyecto(self, sesion, clip: dict) -> None:
        # El proyecto se crea solo al pulsar «Proyecto para editar».
        return

    # ------------------------------------------------------------ trozos de VOD
    @staticmethod
    def _lineas(texto: str, max_palabras: int = 8) -> list[str]:
        lineas: list[str] = []
        actual: list[str] = []
        for token in str(texto or "").split():
            actual.append(token)
            if len(actual) >= max_palabras or token.endswith((".", "!", "?", "…")):
                lineas.append(" ".join(actual))
                actual = []
        if actual:
            lineas.append(" ".join(actual))
        return lineas

    def _paso_clip(self, sesion, clip: dict, pct: int, texto: str) -> None:
        pct = max(0, min(99, int(pct)))
        clip["step"] = f"{texto} {pct}%" if pct else texto
        if pct % 10 == 0:
            sesion.guardar()

    def _tramo_vod(self, sesion, a: float, b: float, pad: float = 4.0,
                   report=None) -> tuple[Path, float]:
        """Descarga (o reutiliza) el trozo de vídeo que contiene [a, b].

        Devuelve la ruta y el segundo del vídeo original en el que empieza el
        archivo, para poder pasar los tiempos relativos a ffmpeg.
        """
        url = sesion.datos.get("url") or ""
        if not stream.is_url(url):
            raise RuntimeError("Este vídeo no tiene un enlace del que descargar el momento")
        dur = float(sesion.datos.get("duration") or 0.0)
        if dur <= 0:
            dur = max(b + pad, 1.0)
        ini = max(0.0, min(a - pad, max(0.0, dur - 1.0)))
        fin = min(dur, max(b + pad, ini + 1.0))
        for seg in sesion.datos.get("vod_segs") or []:
            ruta = sesion.dir / (seg.get("file") or "")
            if not ruta.exists() or ruta.stat().st_size <= 0:
                continue
            if float(seg.get("start") or 0) <= a + 0.2 and float(seg.get("end") or 0) >= b - 0.2:
                return ruta, float(seg.get("start") or 0)
        nombre = f"tramo_{int(round(ini))}_{int(round(fin))}_{int(time.time() * 1000) % 100000}"
        ruta = stream.download_section(
            url, sesion.dir, ini, fin,
            progress=report, log=sesion.log,
            cancel=lambda: sesion.id in self._cancelar,
            name=nombre,
        )
        try:
            real = float(media.probe_any(ruta).get("duration") or (fin - ini))
        except Exception:  # noqa: BLE001
            real = fin - ini
        seg = {"file": ruta.name, "start": round(ini, 3), "end": round(ini + real, 3)}
        sesion.datos.setdefault("vod_segs", []).append(seg)
        sesion.guardar()
        return ruta, ini

    def fuente_tramo(self, sesion, a: float, b: float, pad: float = 20.0) -> tuple[Path, float]:
        """Tramo para el editor de recorte (la web lo pide al abrir «Ajustar»)."""
        return self._tramo_vod(sesion, a, b, pad=pad)

    def _quizas_terminar_vod(self, sesion) -> None:
        vod = sesion.datos.get("vod")
        if not vod:
            return
        auto = [c for c in sesion.clips if c.get("source") == "auto"]
        vod["done"] = len([c for c in auto if c.get("state") == "listo"])
        vod["pending"] = len([c for c in auto if c.get("state") == "pendiente"])
        # «pendiente» también cuenta como estado final: el usuario decidirá
        # cuándo crear el resto. Si no, el análisis nunca se daría por acabado.
        if auto and all(c.get("state") in ("listo", "error", "pendiente") for c in auto):
            vod["step"] = ""
            sesion.datos["status"] = "terminado"
            # Los fallos de cortes ya se ven en su tarjeta: el aviso rojo de
            # cabecera solo debe quedar para fallos de la sesión entera.
            if any(c.get("state") == "error" for c in auto):
                sesion.datos["error"] = ""
        sesion.guardar()

    # --------------------------------------------------------------- reexport
    def reexportar(self, sesion, clip: dict, body: dict) -> dict:
        body = body or {}
        if body.get("template"):
            tpl = self.almacen.plantilla(body["template"])
            clip["tpl"] = {"id": tpl.get("id"), "name": tpl.get("name")}
        if body.get("title") is not None:
            clip["title"] = str(body.get("title") or "")
        if body.get("hook") is not None:
            clip["hook"] = str(body.get("hook") or "")
        if body.get("subs_lang"):
            clip["subs_lang"] = body["subs_lang"]
        if "subs_tr" in body:
            clip["subs_tr"] = body["subs_tr"]
        if body.get("from") is not None and body.get("to") is not None:
            clip["a"] = round(float(body["from"]), 2)
            clip["b"] = round(float(body["to"]), 2)
            clip["dur"] = round(clip["b"] - clip["a"], 2)
            clip["at"] = clip["a"]
        clip["state"] = "esperando"
        clip["step"] = "En cola…"
        clip["error"] = ""
        sesion.guardar()
        self._lanzar(self._render, sesion, clip["id"], body, pesado=True)
        return {"ok": True}

    def reintentar(self, sesion, clip: dict) -> dict:
        return self.reexportar(sesion, clip, {})

    def proyecto(self, sesion, clip: dict) -> dict:
        clip["proj"] = {"state": "creando", "step": "Preparando el proyecto…", "rev": clip.get("rev", 0), "error": ""}
        sesion.guardar()
        self._lanzar(self._crear_proyecto, sesion, clip["id"])
        return {"state": "creando"}

    def _crear_proyecto(self, sesion, cid: str) -> None:
        clip = sesion.buscar_clip(cid)
        if clip is None:
            return
        try:
            src = sesion.clip_source(clip) or sesion.src_path() or sesion.audio_path()
            if src is None:
                raise RuntimeError("El vídeo de esta sesión ya no está en el disco")
            tpl = copy.deepcopy(self.almacen.plantilla((clip.get("tpl") or {}).get("id")))
            ruta = video.project_zip(sesion, clip, src, tpl)
            clip["proj"] = {
                "state": "listo", "step": "", "rev": clip.get("rev", 0), "error": "",
                "zip": Path(ruta).name,
            }
        except Exception as exc:  # noqa: BLE001
            clip["proj"] = {"state": "error", "step": "", "rev": clip.get("rev", 0), "error": str(exc)[:300]}
        sesion.guardar()

    # ------------------------------------------------------------------ buscar
    def buscar(self, sesion, consulta: str) -> dict:
        consulta = str(consulta or "").strip()
        sid = sesion.id
        actual = self._busquedas.get(sid) or {}
        if actual.get("q") == consulta and actual.get("done"):
            return actual
        inicio = time.time()
        estado = {
            "q": consulta, "done": False, "pct": 0, "step": "Leyendo lo que se dijo…",
            "results": [], "maybe": [], "error": "", "cover": [0, sesion.datos.get("duration") or 0],
            "secs": 0, "smart": False,
        }
        self._busquedas[sid] = estado
        src = sesion.src_path() or sesion.audio_path()
        transcript = sesion.transcripcion(src)
        if not transcript:
            if src is None:
                estado.update({"done": True, "error": "No hay ningún vídeo que buscar en esta sesión."})
                return estado
            modelo = self.almacen.ajustes["subs"].get("model", "small")
            if not config.whisper_ready(modelo):
                estado.update({
                    "done": True,
                    "error": "Falta el modelo de voz. Descárgalo en «Espacio y exportación».",
                })
                return estado
            try:
                transcript = transcribe.transcribe(
                    src, str(config.whisper_dir(modelo)), "auto",
                    progress=lambda p, m: estado.update({"pct": p, "step": m}),
                )
                sesion.guardar_transcripcion(transcript, src)
            except Exception as exc:  # noqa: BLE001
                estado.update({"done": True, "error": "No se pudo escuchar la grabación: " + str(exc)[:250]})
                return estado

        palabras: list[dict] = []
        for seg in transcript.get("segments", []):
            for w in seg.get("words", []):
                palabras.append(w)
        if not palabras:
            palabras = [
                {"start": seg.get("start", 0), "end": seg.get("end", 0), "word": tok}
                for seg in transcript.get("segments", [])
                for tok in str(seg.get("text") or "").split()
            ]
        buscadas = [t for t in _sin_acentos(consulta).split() if len(t) > 1]
        marca = [_sin_acentos(w.get("word") or "").strip(".,!?¡¿\"'") for w in palabras]
        encontrados: list[int] = []
        for i in range(len(marca)):
            if not buscadas:
                break
            if marca[i] == buscadas[0]:
                encontrados.append(i)

        resultados = []
        for i in encontrados[:40]:
            ini = max(0, i - 6)
            fin = min(len(palabras), i + 18)
            fragmento = palabras[ini:fin]
            aciertos = sum(1 for w in fragmento if _sin_acentos(w.get("word") or "").strip(".,!?¡¿\"'") in buscadas)
            if aciertos < 1:
                continue
            desde = max(0.0, float(fragmento[0]["start"]) - 1.5)
            hasta = min(float(sesion.datos.get("duration") or fragmento[-1]["end"]),
                        float(fragmento[-1]["end"]) + 1.5)
            if hasta - desde < 3:
                hasta = desde + 4
            resultados.append({
                "from": round(desde, 2), "to": round(hasta, 2), "at": round(desde, 2),
                "ago": round(max(0.0, float(sesion.datos.get("duration") or 0) - hasta), 1),
                "rel": round(4.0 + min(4.0, aciertos * 1.2), 1),
                "words": [
                    {"t": w.get("word"), "h": _sin_acentos(w.get("word") or "").strip(".,!?¡¿\"'") in buscadas}
                    for w in fragmento
                ],
            })
        estado.update({
            "done": True, "pct": 100, "step": "", "results": resultados[:12],
            "maybe": [], "secs": round(time.time() - inicio, 2),
            "cover": [0, round(float(sesion.datos.get("duration") or 0), 1)],
        })
        return estado

    def busqueda(self, sesion) -> dict:
        estado = self._busquedas.get(sesion.id)
        if estado:
            return estado
        return {
            "q": "", "done": True, "pct": 0, "step": "", "results": [],
            "maybe": [], "error": "", "cover": [0, sesion.datos.get("duration") or 0],
            "secs": 0, "smart": False,
        }

    def cancelar_busqueda(self, sesion) -> None:
        estado = self._busquedas.get(sesion.id)
        if estado:
            estado.update({"done": True, "step": "", "error": "Búsqueda cancelada"})

    # ------------------------------------------------------------------ ideas
    def ideas(self, sesion, clip: dict, n: int = 0) -> dict:
        texto = ""
        try:
            texto = transcribe.plain_text(sesion.transcripcion() or {}, clip.get("a", 0), clip.get("b", 0))
        except Exception:
            texto = ""
        if not texto:
            texto = str(clip.get("text") or "")
        canal = sesion.datos.get("channel") or sesion.datos.get("title") or "el canal"
        quote = " ".join(texto.split()[:14]).strip(" ,.")
        if not texto:
            quote = ""
        base = quote or (clip.get("reason") or "").split(" · ")[-1] or canal
        titulos = [
            f"{base[:70]}" if base else f"El momento más loco de {canal}",
            f"No te lo vas a creer: {base[:58]}" if base else f"{canal} se queda sin palabras",
            f"Esto se le fue de las manos a {canal}",
            f"El chat explotó con esto de {canal}",
            f"Tienes que ver hasta el final",
        ]
        inicio = max(0, min(n, max(0, len(titulos) - 3)))
        elegidos = titulos[inicio:inicio + 3]
        while len(elegidos) < 3:
            elegidos.append(titulos[len(elegidos) % len(titulos)])
        tags = ["#shorts", "#clips", "#viral", "#momento"]
        for palabra in re.findall(r"#?\w{4,}", canal)[:2]:
            tags.append("#" + palabra.lower())
        descripcion = (
            (quote + "\n\n" if quote else "")
            + f"Clip de {canal}. Mira el momento completo en el vídeo. "
            + " ".join(tags)
        )
        datos = {
            "titles": elegidos, "desc": descripcion, "tags": tags,
            "lang": sesion.datos.get("language") or "es",
            "n": n, "quote": quote,
            "reaction": "epico" if (clip.get("viral") or {}).get("score", 0) > 70 else "",
            "ai": False,
        }
        clip["copy"] = {"title": elegidos[0], "desc": descripcion, "tags": tags}
        sesion.guardar()
        return datos

    # --------------------------------------------------------------- subtítulos
    def subs_clip(self, sesion, clip: dict) -> dict:
        transcript = sesion.transcripcion() or {}
        lineas = []
        for seg in transcript.get("segments", []):
            if seg.get("end", 0) <= clip.get("a", 0):
                continue
            if seg.get("start", 0) >= clip.get("b", 0):
                break
            texto = str(seg.get("text") or "").strip()
            if texto:
                lineas.append(texto)
        if not lineas:
            lineas = list(clip.get("lines") or [])
        return {
            "lines": lineas,
            "lang": (transcript.get("language") or sesion.datos.get("language") or "").lower(),
        }

    def aprender_vocab(self, sesion, body: dict) -> dict:
        vocab = sesion.datos.setdefault("vocab", {"fixes": [], "names": [], "jerga": True})
        if "names" in body:
            nombres = [n.strip() for n in str(body.get("names") or "").split(",") if n.strip()]
            vocab["names"] = nombres[:60]
        quitar = body.get("remove_fix")
        if quitar:
            vocab["fixes"] = [f for f in vocab.get("fixes", []) if f.get("wrong") != quitar]
        sesion.guardar()
        return vocab

    # --------------------------------------------------------------- grabación
    def grabar_ahora(self, sesion, segundos: int = 30) -> dict:
        """Corte manual de los últimos segundos de un directo."""
        grabadora = self._grabadoras.get(sesion.id)
        if grabadora is None:
            raise RuntimeError("La sesión no está grabando ahora mismo")
        fin = max(0.0, time.time() - (grabadora.started_at or time.time()))
        largo = max(3, min(int(segundos or 30), 600))
        a = max(0.0, fin - largo)
        return self._corte_manual(sesion, a, fin, reason=f"Corte manual de {largo} s")

    def marca(self, sesion, cual: str) -> dict:
        if cual == "start":
            grabadora = self._grabadoras.get(sesion.id)
            ahora = 0.0
            if grabadora is not None:
                ahora = max(0.0, time.time() - (grabadora.started_at or time.time()))
            sesion.datos["mark_start"] = round(ahora, 2)
            sesion.guardar()
            return {"mark_start": sesion.datos["mark_start"]}
        inicio = sesion.datos.get("mark_start")
        if inicio is None:
            raise RuntimeError("Primero marca el inicio del momento")
        grabadora = self._grabadoras.get(sesion.id)
        ahora = 0.0
        if grabadora is not None:
            ahora = max(0.0, time.time() - (grabadora.started_at or time.time()))
        sesion.datos["mark_start"] = None
        return self._corte_manual(sesion, float(inicio), ahora, reason="Momento marcado a mano")

    def _corte_manual(self, sesion, a: float, b: float, reason: str = "Corte manual") -> dict:
        if b - a < 2:
            raise RuntimeError("El corte es demasiado corto")
        clip = sesion.nuevo_clip(a, b, source="manual", reason=reason, sig="manual")
        clip["state"] = "esperando"
        clip["step"] = "En cola…"
        sesion.guardar()
        self._lanzar(self._render, sesion, clip["id"], pesado=True)
        return {"clip": clip["id"], "pending": True}

    # ---------------------------------------------------------------- almacén
    def _puede_liberar(self, sesion) -> bool:
        """True si la grabación se puede borrar sin romper nada en marcha."""
        if sesion is None or sesion.datos.get("running"):
            return False
        if self._grabadoras.get(sesion.id) is not None:
            return False
        if time.time() - self._protegidas.get(sesion.id, 0.0) < 120:
            return False
        if sesion.datos.get("status") in ("preparando", "analizando", "grabando"):
            return False
        if (sesion.datos.get("analysis") or {}).get("state") == "running":
            return False
        with self._analisis_lock:
            if sesion.id in self._analizando:
                return False
        with self._en_render_lock:
            if any(sid == sesion.id for sid, _ in self._en_render):
                return False
        if any(c.get("state") in ("esperando", "procesando", "pendiente") for c in sesion.clips):
            return False
        return True

    def _aplicar_limite(self) -> int:
        """Borra las grabaciones paradas más antiguas hasta caber en max_gb."""
        try:
            max_gb = float((self.almacen.ajustes.get("storage") or {}).get("max_gb") or 0)
        except (TypeError, ValueError):
            max_gb = 0.0
        if max_gb <= 0:
            return 0
        limite = int(max_gb * 1_000_000_000)
        candidatos: list[tuple[float, object, int]] = []
        total = 0
        for resumen in self.gestor.listar():
            sesion = self.gestor.obtener(resumen["id"])
            if sesion is None:
                continue
            archivos = self._archivos_grabacion(sesion)
            if not archivos:
                continue
            tam = sum(self._tamano(p) for p in archivos)
            if tam <= 0:
                continue
            total += tam
            if self._puede_liberar(sesion):
                candidatos.append((float(sesion.datos.get("created") or 0), sesion, tam))
        if total <= limite:
            return 0
        liberado = 0
        for _, sesion, tam in sorted(candidatos, key=lambda x: x[0]):
            if total <= limite:
                break
            try:
                hechos = int((self.liberar(sesion) or {}).get("freed") or 0)
            except Exception:  # noqa: BLE001
                continue
            # Solo se descuenta lo que de verdad se borró: si Windows tiene el
            # archivo en uso (ffmpeg grabando), el límite no puede darse por
            # cumplido ni anunciar espacio liberado que sigue ocupado.
            hechos = max(0, min(hechos, tam))
            total -= hechos
            liberado += hechos
        return liberado

    def storage(self) -> dict:
        with self._limite_lock:
            try:
                auto_freed = self._aplicar_limite()
            except Exception:  # noqa: BLE001
                auto_freed = 0
        grabaciones = 0
        cortes = 0
        recuperables = 0
        n_recuperables = 0
        storage_cfg = dict(self.almacen.ajustes.get("storage") or {})
        keep_days = int(storage_cfg.get("keep_days", 3))
        try:
            max_gb = float(storage_cfg.get("max_gb") or 0)
        except (TypeError, ValueError):
            max_gb = 0.0
        limite = time.time() - keep_days * 86400
        for resumen in self.gestor.listar():
            sesion = self.gestor.obtener(resumen["id"])
            if sesion is None:
                continue
            varios = self._archivos_grabacion(sesion)
            tam = sum(self._tamano(p) for p in varios)
            if tam > 0:
                grabaciones += tam
                if not sesion.datos.get("running"):
                    creado = float(sesion.datos.get("created") or 0)
                    if creado < limite or keep_days <= 0:
                        recuperables += tam
                        n_recuperables += 1
            for clip in sesion.clips:
                archivo = sesion.clip_path(clip)
                if archivo is not None:
                    cortes += archivo.stat().st_size
        libre = config.bytes_libres(self.almacen.raiz_medios())
        return {
            "recordings": grabaciones,
            "clips": cortes,
            "free": libre,
            "reclaim_n": n_recuperables,
            "reclaimable": recuperables,
            "keep_days": keep_days,
            "keep_choices": [1, 3, 7, 14, 30],
            "auto_free": bool(storage_cfg.get("auto_free", True)),
            "max_gb": max_gb,
            "max_choices": [0, 5, 10, 20, 50, 100],
            "auto_freed": auto_freed,
            "warn": 10_000_000_000,
            "stop": 3_000_000_000,
            "fav_min": 8_000_000_000,
        }

    def _hay_trabajo(self) -> bool:
        """True si hay algo grabando, analizando o renderizando."""
        if self._grabadoras:
            return True
        with self._analisis_lock:
            if self._analizando:
                return True
        with self._en_render_lock:
            if self._en_render:
                return True
        if self._resumen.get("state") == "running":
            return True
        for resumen in self.gestor.listar():
            sesion = self.gestor.obtener(resumen["id"])
            if sesion is None:
                continue
            if sesion.datos.get("running"):
                return True
            if sesion.datos.get("status") in ("preparando", "analizando", "grabando"):
                return True
            if (sesion.datos.get("analysis") or {}).get("state") == "running":
                return True
            if any(c.get("state") in ("esperando", "procesando") for c in sesion.clips):
                return True
        return False

    @staticmethod
    def _tamano(path: Path) -> int:
        try:
            if path.is_file():
                return path.stat().st_size
        except OSError:
            return 0
        total = 0
        for root, _dirs, archivos in os.walk(path):
            for nombre in archivos:
                try:
                    total += (Path(root) / nombre).stat().st_size
                except OSError:
                    pass
        return total

    def borrar_todo(self) -> dict:
        """Borra caché, grabaciones, cortes y miniaturas; conserva los ajustes.

        No toca ``ajustes.json``, ``favoritos.json``, ``marca``, ``modelos`` ni
        ``reportes``. Si hay algo grabando, analizando o renderizando se niega.
        """
        if self._hay_trabajo():
            raise RuntimeError(
                "Espera a que termine la grabación, el análisis o el corte en curso."
            )
        liberado = 0
        borrados = 0
        vistos: set[Path] = set()

        def limpiar(path: Path) -> None:
            nonlocal liberado, borrados
            try:
                if not path.exists():
                    return
                clave = path.resolve()
            except OSError:
                return
            if clave in vistos:
                return
            vistos.add(clave)
            try:
                hijos = list(path.iterdir()) if path.is_dir() else [path]
            except OSError:
                return
            for hijo in hijos:
                tam = self._tamano(hijo)
                try:
                    if hijo.is_dir():
                        shutil.rmtree(hijo, ignore_errors=False)
                    else:
                        hijo.unlink(missing_ok=True)
                except OSError:
                    continue
                liberado += tam
                borrados += 1

        for root in self.almacen.todas_las_carpetas():
            limpiar(root)
        for extra in (config.DESCARGAS, config.CACHE, config.DATOS / "resumenes"):
            limpiar(extra)
        self._protegidas.clear()
        self.gestor.recargar()
        return {"freed": liberado, "deleted": borrados}

    def liberar_todo(self) -> dict:
        liberado = 0
        for resumen in self.gestor.listar():
            sesion = self.gestor.obtener(resumen["id"])
            if sesion is None or sesion.datos.get("running"):
                continue
            liberado += int(self.liberar(sesion).get("freed") or 0)
        return {"freed": liberado}

    # ---------------------------------------------------------------- resumen
    def canales_resumen(self, dias: int = 7) -> list[dict]:
        limite = time.time() - max(1, int(dias or 7)) * 86400
        grupos: dict[str, dict] = {}
        for resumen in self.gestor.listar():
            if float(resumen.get("created") or 0) < limite:
                continue
            sesion = self.gestor.obtener(resumen["id"])
            if sesion is None:
                continue
            clave = sesion.datos.get("login") or sesion.datos.get("channel") or sesion.id
            grupo = grupos.setdefault(clave, {
                "key": clave,
                "name": sesion.datos.get("channel") or sesion.datos.get("title") or clave,
                "clips": 0,
            })
            grupo["clips"] += len([c for c in sesion.clips if c.get("state") == "listo"])
        return [g for g in grupos.values() if g["clips"] > 0]

    def iniciar_resumen(self, body: dict) -> dict:
        if self._resumen.get("state") == "running":
            return dict(self._resumen)
        dias = int(body.get("days") or 7)
        clave = str(body.get("key") or "")
        cantidad = max(1, min(30, int(body.get("count") or 5)))
        formato = str(body.get("format") or "vertical")
        orden = str(body.get("order") or "viral")
        self._resumen = {
            "state": "running", "step": "Buscando los mejores cortes…", "pct": 2,
            "error": "", "out": "", "chapters": "",
        }
        self._lanzar(self._crear_resumen, dias, clave, cantidad, formato, orden, pesado=True)
        return dict(self._resumen)

    def _crear_resumen(self, dias: int, clave: str, cantidad: int,
                       formato: str, orden: str) -> None:
        try:
            limite = time.time() - dias * 86400
            elegidos: list[tuple[Path, str]] = []
            for resumen in self.gestor.listar():
                if float(resumen.get("created") or 0) < limite:
                    continue
                sesion = self.gestor.obtener(resumen["id"])
                if sesion is None:
                    continue
                suyo = sesion.datos.get("login") or sesion.datos.get("channel") or sesion.id
                if clave and suyo != clave:
                    continue
                for clip in sesion.clips:
                    if clip.get("state") != "listo":
                        continue
                    archivo = sesion.clip_path(clip)
                    if archivo is not None:
                        nota = (clip.get("viral") or {}).get("score") or 0
                        elegidos.append((archivo, clip.get("name") or archivo.stem, nota))
            if not elegidos:
                raise RuntimeError("No hay cortes exportados en esos días")
            if orden == "viral":
                elegidos.sort(key=lambda x: x[2], reverse=True)
            else:
                elegidos.sort(key=lambda x: x[0].stat().st_mtime, reverse=True)
            elegidos = elegidos[:cantidad]

            carpeta = config.DATOS / "resumenes"
            carpeta.mkdir(parents=True, exist_ok=True)
            salida = carpeta / f"resumen_{int(time.time())}.mp4"
            lista = carpeta / "lista.txt"
            lista.write_text(
                "".join(f"file '{str(p).replace(chr(39), chr(39) + chr(92) + chr(39) + chr(39))}'\n"
                        for p, _n, _s in elegidos),
                encoding="utf-8",
            )
            self._resumen.update({"pct": 15, "step": "Uniendo los cortes…"})
            if formato == "horizontal":
                filtro = "scale=1920:1080:force_original_aspect_ratio=decrease,pad=1920:1080:(ow-iw)/2:(oh-ih)/2,setsar=1"
            else:
                filtro = "scale=1080:1920:force_original_aspect_ratio=decrease,pad=1080:1920:(ow-iw)/2:(oh-ih)/2,setsar=1"
            cmd = [
                "-hide_banner", "-loglevel", "error", "-nostats",
                "-f", "concat", "-safe", "0", "-i", str(lista),
                "-vf", filtro, "-c:v", "libx264", "-preset", "veryfast", "-crf", "22",
                "-c:a", "aac", "-b:a", "160k", "-movflags", "+faststart", "-y", str(salida),
            ]
            media.run(cmd)
            if not salida.exists() or salida.stat().st_size == 0:
                raise RuntimeError("ffmpeg no pudo crear el resumen")
            marcas = []
            reloj = 0.0
            for p, nombre, _s in elegidos:
                try:
                    reloj += float(media.probe(p).get("duration") or 0)
                except Exception:
                    pass
                marcas.append(f"{int(reloj // 60):02d}:{int(reloj % 60):02d} {nombre}")
            self._resumen.update({
                "state": "done", "pct": 100, "step": "", "out": str(salida),
                "chapters": " · ".join(marcas),
            })
        except Exception as exc:  # noqa: BLE001
            self._resumen.update({"state": "error", "error": str(exc)[:400], "step": "", "pct": 0})

    # ------------------------------------------------------------ actualización
    def comprobar_update(self) -> dict:
        self._upd.update({
            "checked": time.time(), "current": config.VERSION, "latest": config.VERSION,
            "state": "idle", "error": "", "progress": 0.0,
            "notes": ["Esta es la versión libre: sin pagos y sin marca de agua."],
            "date": dt.date.today().isoformat(), "size": 0,
        })
        return dict(self._upd)

    def descargar_update(self) -> dict:
        self._upd.update({"state": "idle", "error": "Ya tienes la última versión instalada."})
        return dict(self._upd)

    # ------------------------------------------------------------ utilidades
    def abrir_carpeta(self, path: Path) -> None:
        path = Path(path)
        path.mkdir(parents=True, exist_ok=True)
        if os.name == "nt":
            os.startfile(str(path))  # noqa: S606
        else:
            import subprocess

            subprocess.Popen(["xdg-open", str(path)])

    def elegir_carpeta(self) -> str:
        import tkinter as tk
        from tkinter import filedialog

        root = tk.Tk()
        root.withdraw()
        root.attributes("-topmost", True)
        try:
            return str(filedialog.askdirectory(title="Elige la carpeta para los cortes y las grabaciones") or "")
        finally:
            root.destroy()

    def elegir_archivo(self) -> str:
        import tkinter as tk
        from tkinter import filedialog

        root = tk.Tk()
        root.withdraw()
        root.attributes("-topmost", True)
        try:
            return str(filedialog.askopenfilename(
                title="Elige un vídeo",
                filetypes=[("Vídeos", "*.mp4 *.mov *.mkv *.webm *.avi *.m4v *.ts"),
                           ("Todos los archivos", "*.*")],
            ) or "")
        finally:
            root.destroy()
