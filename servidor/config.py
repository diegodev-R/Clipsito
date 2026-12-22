"""Rutas, valores por defecto y utilidades de configuracion de Clipsito.

Todo lo que la app guarda vive bajo ``DATOS`` (por defecto
``%LOCALAPPDATA%\\clipsitord\\datos``) y se puede cambiar con la variable de
entorno ``CLIPSITORD_DATA``. La carpeta de cortes y grabaciones se puede mover
a otro disco desde la propia interfaz; su ruta se guarda en ``ajustes.json``.
"""
from __future__ import annotations

import json
import os
import threading
from pathlib import Path

BASE = Path(__file__).resolve().parent.parent
WEB = BASE / "web"
ASSETS = BASE / "assets"

VERSION = "1.10.0"
APP_NAME = "Clipsito"
# Sin plan de pago ni marca de agua.
LIBRE = True

_DEFAULT_DATA = Path(os.environ.get("LOCALAPPDATA", str(Path.home()))) / "clipsitord" / "datos"
DATOS = Path(os.environ.get("CLIPSITORD_DATA", str(_DEFAULT_DATA))).expanduser()
if not DATOS.is_absolute():
    DATOS = (BASE / DATOS).resolve()

SESIONES = DATOS / "sesiones"
MARCA = DATOS / "marca"
REPORTES = DATOS / "reportes"
CACHE = DATOS / "cache"

# Carpeta visible para el usuario: los cortes terminados se copian aquí,
# dentro de una subcarpeta con el título del canal.
VIDEOS = Path(os.environ.get("CLIPSITORD_VIDEOS", str(Path.home() / "Videos" / "clipsitord"))).expanduser()
DESCARGAS = Path(os.environ.get("CLIPSITORD_DESCARGAS", str(VIDEOS / "descargas"))).expanduser()
if not DESCARGAS.is_absolute():
    DESCARGAS = (BASE / DESCARGAS).resolve()

LOCK = threading.RLock()

FONTS = ["Impact", "Arial Black", "Arial", "Verdana", "Georgia", "Trebuchet", "Poppins Medium", "Poppins SemiBold"]

_FONT_FILES = {
    "Impact": ["impact.ttf"],
    "Arial Black": ["ariblk.ttf"],
    "Arial": ["arial.ttf", "arialbd.ttf"],
    "Verdana": ["verdana.ttf"],
    "Georgia": ["georgia.ttf"],
    "Trebuchet": ["trebuc.ttf"],
    "Poppins Medium": ["Poppins-Medium.ttf"],
    "Poppins SemiBold": ["Poppins-SemiBold.ttf"],
}


def font_ok(name: str) -> bool:
    return bool(font_file(name))


def font_file(name: str) -> str:
    """Ruta real del TTF, buscando en la app y en las fuentes de Windows."""
    for candidate in _FONT_FILES.get(name, []):
        for folder in (WEB / "static" / "fonts", ASSETS / "fonts", Path(os.environ.get("WINDIR", r"C:\Windows")) / "Fonts"):
            path = folder / candidate
            if path.exists():
                return str(path)
    return ""


def fonts_dir() -> str:
    """Carpeta que se pasa a libass para que encuentre Poppins y compañía."""
    return str(WEB / "static" / "fonts")


def model_dirs() -> list[Path]:
    return [DATOS / "modelos", BASE / "modelos"]


def whisper_dir(name: str) -> Path:
    """Carpeta de un modelo de faster-whisper, o la ruta ``name`` si ya lo es."""
    raw = Path(str(name)).expanduser()
    if raw.is_absolute() and raw.exists():
        return raw
    for folder in model_dirs():
        candidate = folder / f"whisper-{name}"
        if candidate.exists():
            return candidate
        candidate = folder / name
        if candidate.exists():
            return candidate
    return model_dirs()[0] / f"whisper-{name}"


def whisper_ready(name: str) -> bool:
    folder = whisper_dir(name)
    return (folder / "model.bin").exists() or (folder / "model.safetensors").exists()


def sound_model() -> str:
    from app import audio_events

    onnx, _ = audio_events.find_model()
    return onnx


def face_model() -> str:
    for path in (
        WEB / "static" / "models" / "ultraface-320.onnx",
        ASSETS / "ultraface-320.onnx",
    ):
        if path.exists():
            return str(path)
    return ""


# --------------------------------------------------------------------------- #
# Plantillas de fabrica (sin marca de agua)
# --------------------------------------------------------------------------- #
def _tpl_base(tid: str, name: str, layout: str, title_pos: str, title_on: bool, zoom: float) -> dict:
    return {
        "id": tid,
        "name": name,
        "layout": layout,
        "crop_x": 0.5,
        "zoom": zoom,
        "cam_h": 0.4,
        "cam_pos": "top",
        "score_w": 0.85,
        "cam_auto": True,
        "follow": True,
        "cam": {"x": 0.72, "y": 0.04, "w": 0.26, "h": 0.3},
        "score": {"x": 0.02, "y": 0.03, "w": 0.3, "h": 0.1},
        "bg": {"kind": "blur", "color": "#111111", "image": "", "frame": ""},
        "title": {
            "enabled": title_on,
            "text": "{canal}",
            "font": "Impact",
            "pos": title_pos,
            "size": 78,
            "color": "#FFFFFF",
            "bg": "#FF3B47",
        },
        "subs": {
            "font": "Arial Black",
            "words": 3,
            "size": 84,
            "y": 0.7,
            "color": "#FFFFFF",
            "hl": "#FFE14D",
            "oc": "#000000",
            "bg": "",
            "upper": True,
            "anim": "pop",
            "intro": "pop",
        },
        "fx": {"hook": True, "hook_secs": 3.0, "hook_bg": "#FF3B47", "hook_color": "#FFFFFF", "punch": True},
        "mark": {
            "enabled": False,
            "kind": "text",
            "text": "CLIPSITO FILMS",
            "logo": "",
            "pos": "br",
            "size": 0.035,
            "opacity": 0.7,
            "mode": "fixed",
            "count": 6,
            "every": 4,
            "x": None,
            "y": None,
        },
    }


def plantillas_fabrica() -> dict:
    return {
        "default": "desenfocado",
        "templates": [
            _tpl_base("desenfocado", "Fondo desenfocado", "blur", "top", True, 1.0),
            _tpl_base("recorte", "Recorte centrado", "crop", "top", False, 1.0),
            _tpl_base("gaming", "Gaming (cámara + juego)", "gaming", "center", True, 1.0),
            _tpl_base("deportes", "Deportes (marcador fijo)", "sports", "top", True, 1.35),
        ],
    }


def ajustes_fabrica() -> dict:
    return {
        "ui_pick": "auto",
        "storage": {"keep_days": 3, "auto_free": True, "max_gb": 0},
        "encoder": "auto",
        "subs": {"model": "small", "jerga": True},
        "judge": {"on": False},
        "media_dir": "",
        "onboarding": False,
        "error_reports": False,
        "notify": {"on": False, "clips": True, "topic": "", "server": "ntfy.sh"},
        "mobile": {"on": False, "remote": {"on": False}},
        "tiktok": {"client_key": "", "client_secret": "", "token": "", "name": "", "stats": False},
        "youtube": {"client_id": "", "client_secret": "", "refresh_token": "", "name": "", "privacy": "public"},
    }


def ensure_dirs() -> None:
    for path in (DATOS, SESIONES, MARCA, REPORTES, CACHE):
        path.mkdir(parents=True, exist_ok=True)


# --------------------------------------------------------------------------- #
# Lectura/escritura atomica de JSON
# --------------------------------------------------------------------------- #
def leer_json(path: Path, default):
    try:
        with LOCK:
            # utf-8-sig tolera el BOM que añaden algunos editores de Windows;
            # si no, json.loads falla y la sesión queda invisible en la lista.
            return json.loads(Path(path).read_text(encoding="utf-8-sig"))
    except Exception:
        return default


def escribir_json(path: Path, data) -> None:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    payload = json.dumps(data, indent=1, ensure_ascii=False)
    with LOCK:
        tmp.write_text(payload, encoding="utf-8")
        os.replace(tmp, path)


def bytes_libres(path: Path) -> int:
    import shutil

    try:
        return int(shutil.disk_usage(str(path)).free)
    except Exception:
        return 0


def tamano(path: Path) -> int:
    total = 0
    try:
        if path.is_file():
            return path.stat().st_size
        for item in path.rglob("*"):
            if item.is_file():
                total += item.stat().st_size
    except OSError:
        pass
    return total


def ui_langs() -> dict:
    langs = {"en": "English"}
    folder = WEB / "static" / "i18n"
    if folder.exists():
        for item in folder.glob("*.json"):
            code = item.stem
            if code == "en":
                continue
            langs[code] = {"es": "Español", "pt": "Português", "fr": "Français", "de": "Deutsch", "it": "Italiano"}.get(code, code.upper())
    return langs
