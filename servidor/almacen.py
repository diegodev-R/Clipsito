"""Persistencia: ajustes, plantillas, favoritos y carpetas de sesiones."""
from __future__ import annotations

import copy
import os
import random
import re
import shutil
import string
import threading
from pathlib import Path

from . import config

_RESERVADOS = {
    "CON", "PRN", "AUX", "NUL",
    *(f"COM{i}" for i in range(1, 10)),
    *(f"LPT{i}" for i in range(1, 10)),
}


def _limpio(texto: str, limite: int = 80) -> str:
    """Nombre válido para una carpeta o archivo en Windows."""
    valor = re.sub(r'[<>:"/\\|?*\x00-\x1f]+', " ", str(texto or ""))
    valor = re.sub(r"\s+", " ", valor).strip(" .")
    if len(valor) > limite:
        valor = valor[:limite].rstrip(" .")
    if valor.upper() in _RESERVADOS:
        valor = f"_{valor}"
    return valor


def _nombre_exportado(sesion, clip: dict, origen: Path) -> str:
    """Nombre estable del corte dentro de la carpeta del canal."""
    base = _limpio(origen.stem, 30) or "corte"
    titulo = _limpio((getattr(sesion, "datos", {}) or {}).get("title") or "", 45)
    if titulo and titulo.lower() not in base.lower():
        return f"{base} - {titulo}{origen.suffix}"
    return f"{base}{origen.suffix}"


class Almacen:
    """Estado global de la app (todo JSON, editable a mano)."""

    def __init__(self) -> None:
        config.ensure_dirs()
        self._lock = threading.RLock()
        self.ajustes = self._cargar_ajustes()
        self.plantillas = self._cargar_plantillas()
        self.favoritos = config.leer_json(config.DATOS / "favoritos.json", [])
        if not isinstance(self.favoritos, list):
            self.favoritos = []
        self._mover: dict = {"state": "idle", "step": "", "pct": 0, "done": "", "error": ""}
        self._actividad = {"busy": 0, "queue": 0}

    # ---------------------------------------------------------------- ajustes
    def _cargar_ajustes(self) -> dict:
        base = config.ajustes_fabrica()
        raw = config.leer_json(config.DATOS / "ajustes.json", {})
        if isinstance(raw, dict):
            _fusionar(base, raw)
        if not base.get("notify", {}).get("topic"):
            base["notify"]["topic"] = nuevo_tema()
        return base

    def guardar_ajustes(self) -> None:
        with self._lock:
            config.escribir_json(config.DATOS / "ajustes.json", self.ajustes)

    def set(self, **cambios) -> dict:
        with self._lock:
            _fusionar(self.ajustes, cambios)
            self.guardar_ajustes()
            return self.ajustes

    # -------------------------------------------------------------- plantillas
    def _cargar_plantillas(self) -> dict:
        raw = config.leer_json(config.DATOS / "plantillas.json", None)
        if not isinstance(raw, dict) or not isinstance(raw.get("templates"), list) or not raw["templates"]:
            data = config.plantillas_fabrica()
            config.escribir_json(config.DATOS / "plantillas.json", data)
            return data
        fabrica = {t["id"]: t for t in config.plantillas_fabrica()["templates"]}
        for tpl in raw["templates"]:
            base = copy.deepcopy(fabrica.get(tpl.get("id"), fabrica["desenfocado"]))
            _fusionar(base, tpl)
            tpl.clear()
            tpl.update(base)
        if not any(t["id"] == raw.get("default") for t in raw["templates"]):
            raw["default"] = raw["templates"][0]["id"]
        return raw

    def guardar_plantillas(self) -> None:
        with self._lock:
            config.escribir_json(config.DATOS / "plantillas.json", self.plantillas)

    def reiniciar_plantillas(self) -> dict:
        with self._lock:
            self.plantillas = config.plantillas_fabrica()
            self.guardar_plantillas()
            return self.plantillas

    def plantilla(self, tid: str | None) -> dict:
        with self._lock:
            for tpl in self.plantillas["templates"]:
                if tpl["id"] == tid:
                    return copy.deepcopy(tpl)
            for tpl in self.plantillas["templates"]:
                if tpl["id"] == self.plantillas["default"]:
                    return copy.deepcopy(tpl)
            return copy.deepcopy(self.plantillas["templates"][0])

    # --------------------------------------------------------------- favoritos
    def guardar_favoritos(self) -> None:
        with self._lock:
            config.escribir_json(config.DATOS / "favoritos.json", self.favoritos)

    # ------------------------------------------------------------------ carpetas
    def raiz_medios(self) -> Path:
        raw = str(self.ajustes.get("media_dir") or "").strip()
        if raw:
            path = Path(raw).expanduser()
            if path.exists():
                return path
        return config.DATOS

    def dir_sesiones(self) -> Path:
        path = self.raiz_medios() / "sesiones"
        path.mkdir(parents=True, exist_ok=True)
        return path

    def todas_las_carpetas(self) -> list[Path]:
        vistos: list[Path] = []
        for root in (self.dir_sesiones(), config.SESIONES):
            if root.exists() and root not in vistos:
                vistos.append(root)
        return vistos

    # ---------------------------------------------------------------- descargas
    def carpeta_descargas(self, sesion=None) -> Path:
        """``...\\Videos\\clipsitord\\descargas\\<título del canal>``."""
        datos = getattr(sesion, "datos", None) or {}
        nombre = _limpio(
            datos.get("channel") or datos.get("title") or datos.get("id") or "Sin canal",
            50,
        )
        carpeta = config.DESCARGAS / (nombre or "Sin canal")
        carpeta.mkdir(parents=True, exist_ok=True)
        return carpeta

    def ruta_exportada(self, sesion, clip: dict) -> Path | None:
        origen = getattr(sesion, "clip_path", lambda c: None)(clip)
        if origen is None:
            return None
        try:
            return self.carpeta_descargas(sesion) / _nombre_exportado(sesion, clip, origen)
        except OSError:
            return None

    def exportar_clip(self, sesion, clip: dict, origen: Path | None = None,
                      forzar: bool = False) -> Path | None:
        """Copia el corte terminado (y su miniatura) a la carpeta del canal.

        La sesión conserva su propia copia para reproducir, recortar y volver a
        exportar. Si el archivo ya está allí con el mismo tamaño no se repite
        (salvo que ``forzar`` sea True, tras volver a renderizar el corte).
        """
        origen = origen if origen is not None else getattr(sesion, "clip_path", lambda c: None)(clip)
        if origen is None:
            return None
        origen = Path(origen)
        if not origen.is_file() or origen.stat().st_size <= 0:
            return None
        try:
            carpeta = self.carpeta_descargas(sesion)
            destino = carpeta / _nombre_exportado(sesion, clip, origen)
            if forzar or not (destino.exists() and destino.stat().st_size == origen.stat().st_size):
                temp = destino.with_name(destino.name + ".part")
                try:
                    temp.unlink(missing_ok=True)
                    try:
                        # Mismo disco: enlace duro, el archivo no se copia.
                        os.link(origen, temp)
                    except OSError:
                        shutil.copyfile(origen, temp)
                    os.replace(temp, destino)
                finally:
                    if temp.exists():
                        temp.unlink(missing_ok=True)
            thumb = getattr(sesion, "thumb_path", lambda c: None)(clip)
            if thumb is not None and Path(thumb).is_file():
                shutil.copy2(thumb, carpeta / Path(thumb).name)
            return destino
        except OSError:
            return None

    # ------------------------------------------------------------------- mover
    @property
    def mover(self) -> dict:
        return dict(self._mover)

    @property
    def actividad(self) -> dict:
        return dict(self._actividad)

    def ocupado(self, delta: int) -> None:
        with self._lock:
            self._actividad["busy"] = max(0, self._actividad["busy"] + delta)

    def en_cola(self, delta: int) -> None:
        with self._lock:
            self._actividad["queue"] = max(0, self._actividad["queue"] + delta)

    def media_estado(self) -> dict:
        actual = self.raiz_medios()
        elegida = str(self.ajustes.get("media_dir") or "")
        missing = ""
        if elegida:
            path = Path(elegida)
            if not path.exists():
                missing = elegida
        return {
            "path": str(actual),
            "default": str(config.DATOS),
            "is_default": not elegida,
            "missing": missing,
            "free": config.bytes_libres(actual),
            "state": self._mover["state"],
            "step": self._mover["step"],
            "pct": self._mover["pct"],
            "done": self._mover["done"],
            "error": self._mover["error"],
        }

    def mover_medios(self, destino: str | None, por_defecto: bool = False) -> dict:
        if self._mover["state"] == "moving":
            return self.media_estado()
        origen = self.dir_sesiones()
        destino_root = config.DATOS if por_defecto or not destino else Path(destino).expanduser()
        destino_dir = destino_root / "sesiones"
        if destino_dir.resolve() == origen.resolve():
            self.ajustes["media_dir"] = "" if por_defecto else str(destino_root)
            self.guardar_ajustes()
            return self.media_estado()
        try:
            destino_dir.mkdir(parents=True, exist_ok=True)
            if not os.access(destino_dir, os.W_OK):
                raise RuntimeError("No se puede escribir en esa carpeta")
        except Exception as exc:
            self._mover = {"state": "error", "step": "", "pct": 0, "done": "", "error": str(exc)}
            return self.media_estado()

        self._mover = {"state": "moving", "step": "Moviendo los cortes y las grabaciones…", "pct": 0, "done": "", "error": ""}

        def trabajo():
            import shutil

            try:
                items = [p for p in origen.iterdir() if p.is_dir()] if origen.exists() else []
                total = max(1, len(items))
                for i, item in enumerate(items):
                    target = destino_dir / item.name
                    if target.exists():
                        shutil.rmtree(target, ignore_errors=True)
                    shutil.move(str(item), str(target))
                    self._mover["pct"] = int((i + 1) / total * 100)
                self.ajustes["media_dir"] = "" if por_defecto else str(destino_root)
                self.guardar_ajustes()
                self._mover.update({"state": "idle", "pct": 100, "step": "", "done": str(destino_root)})
            except Exception as exc:
                self._mover.update({"state": "error", "error": str(exc), "step": "", "pct": 0})

        threading.Thread(target=trabajo, daemon=True, name="mover-medios").start()
        return self.media_estado()


def _fusionar(base: dict, extra: dict) -> dict:
    for key, value in (extra or {}).items():
        if isinstance(value, dict) and isinstance(base.get(key), dict):
            _fusionar(base[key], value)
        else:
            base[key] = value
    return base


def nuevo_tema() -> str:
    alphabet = string.ascii_lowercase + string.digits
    return "clipsito-" + "".join(random.choice(alphabet) for _ in range(18))


def limpiar_id(value: str) -> str:
    value = re.sub(r"[^A-Za-z0-9_.-]+", "-", str(value or "")).strip("-.")
    return value or "sin-nombre"
