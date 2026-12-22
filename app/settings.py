"""Configuracion persistente de clipsitord."""
from __future__ import annotations

import json
import os
from dataclasses import asdict, dataclass, field
from pathlib import Path

APP_DIR = Path(__file__).resolve().parent.parent
CONFIG_PATH = APP_DIR / "clipsitord.json"
ASSETS_DIR = APP_DIR / "assets"
CACHE_DIR = APP_DIR / ".cache"
MODELOS_DIR = APP_DIR / "modelos"


def _default_model() -> str:
    local = MODELOS_DIR / "whisper-small"
    if (local / "model.bin").exists() or (local / "model.safetensors").exists():
        return str(local)
    return "small"


def _default_face_model() -> str:
    for path in (
        APP_DIR / "web" / "static" / "models" / "ultraface-320.onnx",
        ASSETS_DIR / "ultraface-320.onnx",
    ):
        if path.exists():
            return str(path)
    return ""


def _default_sound_model() -> str:
    from . import audio_events

    onnx, _data = audio_events.find_model()
    return onnx


def _modelo_local(valor: str, defecto: str) -> str:
    """Los ajustes antiguos apuntaban a Clipsito: se pasan a la copia local."""
    texto = str(valor or "")
    if "NOXEN Clips" in texto:
        return defecto
    if texto and Path(texto).is_absolute() and not Path(texto).exists():
        return defecto
    return texto


@dataclass
class Settings:
    # salida
    output_dir: str = str(Path.home() / "Videos" / "clipsitord")
    # transcripcion
    whisper_model: str = field(default_factory=_default_model)
    language: str = "auto"
    # deteccion de momentos
    clip_min: int = 15
    clip_max: int = 45
    clips_per_video: int = 5
    aggressiveness: int = 3          # 1 (muy dinamico) .. 6 (frase completa)
    # video vertical
    v_width: int = 1080
    v_height: int = 1920
    fps: int = 30
    encoder: str = "auto"            # auto | qsv | nvenc | amf | x264
    quality: int = 24                # crf / global_quality (menor = mejor)
    reframe: str = "faces"           # faces | center | manual | fit
    manual_x: float = 0.5
    crop_t: float = 0.5              # posicion resuelta del recorte (uso interno)
    zoom: float = 1.0                # 1.0 = 9:16 justo; 1.6 = mas cerca
    bg_mode: str = "blur"            # blur | color (solo modo encaje)
    bg_color: str = "#0b0b0e"
    voice_clear: bool = True         # highpass 150 + lowpass 5000 antes de loudnorm
    face_model: str = field(default_factory=_default_face_model)
    # IA de sonidos (YAMNet, el mismo modelo que Clipsito)
    use_sound_ai: bool = True
    sound_model: str = field(default_factory=_default_sound_model)
    # directos
    auto_record: bool = True
    auto_clip: bool = True
    watch_interval: int = 60         # segundos entre comprobaciones de "en directo"
    record_height: int = 1080
    record_dir: str = ""             # vacio = <salida>/directos
    # subtitulos
    subtitles: bool = True
    sub_font: str = "Segoe UI"
    sub_size_pct: float = 5.0
    sub_color: str = "#FFFFFF"
    sub_hl: str = "#FFD400"
    sub_outline: int = 3
    sub_position: str = "bottom"     # bottom | center | top
    sub_max_words: int = 4
    sub_uppercase: bool = False
    sub_anim: str = "pop"            # none | pop | bounce
    sub_box: bool = False
    # plantilla
    template: str = "none"           # none | hook | scoreboard
    hook_text: str = "MIRA ESTO"
    hook_position: str = "top"
    hook_size_pct: float = 5.8
    hook_color: str = "#FFFFFF"
    hook_box: bool = True
    hook_bg: str = "#000000"
    brand_logo: str = ""
    logo_size_pct: float = 10.0
    logo_opacity: float = 1.0
    # publicacion
    yt_client_id: str = ""
    yt_client_secret: str = ""
    yt_refresh_token: str = ""
    yt_privacy: str = "private"
    tiktok_client_key: str = ""
    tiktok_access_token: str = ""

    @classmethod
    def load(cls) -> "Settings":
        raw: dict = {}
        if CONFIG_PATH.exists():
            try:
                raw = json.loads(CONFIG_PATH.read_text(encoding="utf-8"))
            except Exception:
                raw = {}
        known = {name for name in cls.__dataclass_fields__}
        try:
            st = cls(**{k: v for k, v in raw.items() if k in known})
        except Exception:
            st = cls()
        # rutas de modelos guardadas por versiones antiguas que usaban Clipsito
        st.whisper_model = _modelo_local(st.whisper_model, _default_model())
        st.face_model = _modelo_local(st.face_model, _default_face_model())
        st.sound_model = _modelo_local(st.sound_model, _default_sound_model())
        # la carpeta de salida siempre absoluta: si alguien guardo una ruta
        # relativa, se resuelve junto a la app y no contra el directorio actual
        out = Path(str(st.output_dir or "").strip()).expanduser()
        if not str(out) or str(out) == ".":
            out = Path.home() / "Videos" / "clipsitord"
        if not out.is_absolute():
            out = APP_DIR / out
        st.output_dir = str(out)
        return st

    def save(self) -> None:
        CONFIG_PATH.parent.mkdir(parents=True, exist_ok=True)
        CONFIG_PATH.write_text(json.dumps(asdict(self), indent=2, ensure_ascii=False), encoding="utf-8")
