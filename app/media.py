"""Helpers de ffmpeg / av: probe, audio, miniaturas y encoders."""
from __future__ import annotations

import hashlib
import os
import subprocess
import threading
from pathlib import Path

import numpy as np

NO_WINDOW = 0x08000000 if os.name == "nt" else 0


def _resolve_ffmpeg() -> str:
    local = Path(__file__).resolve().parent.parent / "bin" / "ffmpeg.exe"
    if local.exists():
        return str(local)
    from imageio_ffmpeg import get_ffmpeg_exe

    return get_ffmpeg_exe()


FFMPEG = _resolve_ffmpeg()


def run(args, timeout=None) -> bytes:
    """Ejecuta ffmpeg y devuelve stdout. Lanza RuntimeError con el stderr real."""
    proc = subprocess.run(
        [FFMPEG, "-hide_banner", "-loglevel", "error", *args],
        capture_output=True,
        creationflags=NO_WINDOW,
        timeout=timeout,
    )
    if proc.returncode != 0:
        err = proc.stderr.decode("utf-8", "ignore").strip()
        raise RuntimeError(err[-3000:] or f"ffmpeg termino con codigo {proc.returncode}")
    return proc.stdout


_PROBE_CACHE: dict[tuple, dict] = {}
_PROBE_ORDER: list[tuple] = []
_PROBE_MAX = 64


def _probe_key(path) -> tuple:
    target = Path(path)
    try:
        info = target.stat()
        return (str(target.resolve()), int(info.st_size), int(info.st_mtime_ns))
    except OSError:
        return (str(target), 0, 0)


def probe_any(path) -> dict:
    """Metadatos de cualquier archivo con audio o video (sirve para VOD).

    El resultado se guarda en memoria: un mismo archivo se sondea varias
    veces (render, miniaturas, encuadre) y abrir el contenedor cada vez
    cuesta decenas de milisegundos en un equipo lento.
    """
    key = _probe_key(path)
    cached = _PROBE_CACHE.get(key)
    if cached is not None:
        return dict(cached)

    import av

    with av.open(str(path)) as container:
        video = next((s for s in container.streams if s.type == "video"), None)
        audio = next((s for s in container.streams if s.type == "audio"), None)
        duration = float(container.duration / 1_000_000) if container.duration else 0.0
        if duration <= 0:
            for stream in (video, audio):
                if stream is not None and stream.duration and stream.time_base:
                    duration = max(duration, float(stream.duration * stream.time_base))
        info = {
            "duration": duration,
            "width": video.codec_context.width if video is not None else 0,
            "height": video.codec_context.height if video is not None else 0,
            "fps": float(video.average_rate) if video is not None and video.average_rate else 30.0,
            "has_video": video is not None,
            "has_audio": audio is not None,
            "codec": video.codec_context.name if video is not None else (audio.codec_context.name if audio else ""),
        }
    if len(_PROBE_ORDER) >= _PROBE_MAX:
        _PROBE_CACHE.pop(_PROBE_ORDER.pop(0), None)
    _PROBE_CACHE[key] = info
    _PROBE_ORDER.append(key)
    return dict(info)


def probe(path) -> dict:
    info = probe_any(path)
    if not info.get("has_video"):
        raise RuntimeError("El archivo no tiene pista de video")
    return info


def _datos_dir() -> Path:
    """Carpeta de datos sin importar ``servidor`` (evita ciclos de import)."""
    raw = os.environ.get("CLIPSITORD_DATA")
    if raw:
        return Path(raw).expanduser()
    return Path(os.environ.get("LOCALAPPDATA", str(Path.home()))) / "clipsitord" / "datos"


# Caché de audio decodificado. Analizar y volver a pedir el mismo tramo
# decodificaba otra vez el archivo entero (21 min = ~20 s de ffmpeg y 80 MB
# de memoria cada vez). Ahora se guarda en disco y se reutiliza.
_PCM_DIR = _datos_dir() / "cache" / "audio"
_PCM_LOCK = threading.Lock()
_PCM_MAX_BYTES = 1200 * 1024 * 1024
_PCM_MAX_SECS = 3 * 3600


def _pcm_path(path, start: float, duration: float | None, sr: int) -> Path | None:
    try:
        info = Path(path).stat()
    except OSError:
        return None
    if duration and duration > _PCM_MAX_SECS:
        return None
    clave = "|".join(
        [
            str(Path(path).resolve()),
            str(int(info.st_size)),
            str(int(info.st_mtime_ns)),
            f"{max(0.0, float(start)):.1f}",
            f"{float(duration or 0):.1f}",
            str(int(sr)),
        ]
    )
    nombre = hashlib.sha1(clave.encode("utf-8", "ignore")).hexdigest()[:24]
    return _PCM_DIR / f"{nombre}.f32"


def _limpiar_pcm() -> None:
    """Borra las cachés más antiguas si ocupan demasiado."""
    try:
        archivos = sorted(
            (p for p in _PCM_DIR.glob("*.f32") if p.is_file()),
            key=lambda p: p.stat().st_mtime,
        )
    except OSError:
        return
    total = sum(p.stat().st_size for p in archivos)
    for viejo in archivos:
        if total <= _PCM_MAX_BYTES:
            break
        try:
            total -= viejo.stat().st_size
            viejo.unlink()
        except OSError:
            pass


def extract_pcm(path, start: float = 0.0, duration: float | None = None, sr: int = 16000) -> np.ndarray:
    """Decodifica audio mono float32 a `sr` Hz (con caché en disco)."""
    cache = _pcm_path(path, start, duration, sr)
    if cache is not None and cache.is_file():
        try:
            return np.fromfile(str(cache), dtype=np.float32)
        except OSError:
            pass

    args = ["-ss", f"{max(0.0, start):.3f}"]
    if duration:
        args += ["-t", f"{duration:.3f}"]
    args += ["-i", str(path), "-vn", "-ac", "1", "-ar", str(sr), "-f", "f32le", "-"]
    data = run(args)
    pcm = np.frombuffer(data, dtype=np.float32)

    if cache is not None and len(pcm):
        try:
            with _PCM_LOCK:
                cache.parent.mkdir(parents=True, exist_ok=True)
                tmp = cache.with_suffix(f".{os.getpid()}_{threading.get_ident()}.part")
                pcm.tofile(str(tmp))
                os.replace(tmp, cache)
                _limpiar_pcm()
        except OSError:
            # Sin caché se sigue funcionando; solo se pierde la ventaja.
            pass
    return pcm


def pcm_cache_bytes() -> int:
    try:
        return sum(p.stat().st_size for p in _PCM_DIR.glob("*.f32"))
    except OSError:
        return 0


def extract_rgb_frames(path, start: float, duration: float, width: int = 320, fps: float = 2.0):
    """Genera (n, h, w, 3) uint8 muestreando frames a `fps`."""
    args = [
        "-ss", f"{max(0.0, start):.3f}",
        "-t", f"{max(0.001, duration):.3f}",
        "-i", str(path),
        "-vf", f"fps={fps},scale={width}:-2",
        "-f", "rawvideo", "-pix_fmt", "rgb24", "-",
    ]
    raw = run(args)
    if not raw:
        return np.zeros((0, 0, 0, 3), dtype=np.uint8)
    probe_info = probe(path)
    height = int(round(width * probe_info["height"] / max(1, probe_info["width"])))
    height -= height % 2
    frame_bytes = width * height * 3
    count = len(raw) // frame_bytes
    if count == 0:
        return np.zeros((0, 0, 0, 3), dtype=np.uint8)
    return np.frombuffer(raw[: count * frame_bytes], dtype=np.uint8).reshape(count, height, width, 3)


def frame_jpeg(path, t: float, width: int = 480) -> bytes:
    args = [
        "-ss", f"{max(0.0, t):.3f}",
        # Las grabaciones en curso tienen paquetes rotos al principio: se
        # ignoran en vez de abortar la miniatura.
        "-fflags", "+discardcorrupt", "-err_detect", "ignore_err",
        "-i", str(path),
        "-frames:v", "1",
        # yuvj420p es el formato que espera el codificador mjpeg; sin él
        # ffmpeg a veces devolvía «Error while opening encoder».
        "-vf", f"scale={width}:-2:flags=fast_bilinear,format=yuvj420p",
        "-strict", "unofficial",
        "-f", "image2pipe", "-vcodec", "mjpeg", "-",
    ]
    return run(args)


_encoders_cache: set[str] | None = None
_works_cache: dict[str, bool] = {}


def available_encoders() -> set[str]:
    global _encoders_cache
    if _encoders_cache is not None:
        return _encoders_cache
    out = subprocess.run(
        [FFMPEG, "-hide_banner", "-encoders"],
        capture_output=True,
        creationflags=NO_WINDOW,
    ).stdout.decode("utf-8", "ignore")
    found = set()
    for name in ("h264_qsv", "h264_nvenc", "h264_amf", "libx264"):
        if f" {name} " in out:
            found.add(name)
    _encoders_cache = found
    return found


def _test_args(name: str, quality: int = 23) -> list[str]:
    if name == "h264_qsv":
        return ["-c:v", "h264_qsv", "-preset", "veryfast", "-global_quality", str(quality)]
    if name == "h264_nvenc":
        return ["-c:v", "h264_nvenc", "-preset", "p4", "-cq", str(quality)]
    if name == "h264_amf":
        return ["-c:v", "h264_amf", "-rc", "cqp", "-qp_i", str(quality), "-qp_p", str(quality)]
    return ["-c:v", "libx264", "-preset", "ultrafast", "-crf", str(quality)]


def encoder_works(name: str, timeout: float = 12.0) -> bool:
    """Comprueba de verdad que el codificador arranca en este equipo.

    ffmpeg lista h264_nvenc/h264_qsv aunque no haya tarjeta compatible; si se
    elige uno que no funciona, cada corte falla. Se prueba una codificación
    minima y se recuerda el resultado.
    """
    if name in _works_cache:
        return _works_cache[name]
    if name not in available_encoders():
        _works_cache[name] = False
        return False
    cmd = [
        FFMPEG, "-hide_banner", "-loglevel", "error",
        "-f", "lavfi", "-i", "color=c=black:s=320x240:r=30",
        "-t", "0.3", *_test_args(name), "-f", "null", "-",
    ]
    try:
        proc = subprocess.run(
            cmd, capture_output=True, timeout=timeout,
            creationflags=NO_WINDOW,
        )
        ok = proc.returncode == 0
    except Exception:
        ok = False
    _works_cache[name] = ok
    return ok


def pick_encoder(preference: str) -> str:
    have = available_encoders()
    order = {
        "auto": ["h264_qsv", "h264_nvenc", "h264_amf", "libx264"],
        "qsv": ["h264_qsv", "libx264"],
        "nvenc": ["h264_nvenc", "libx264"],
        "amf": ["h264_amf", "libx264"],
        "x264": ["libx264"],
    }.get(preference, ["libx264"])
    for name in order:
        if name in have and (name == "libx264" or encoder_works(name)):
            return name
    return "libx264"


def _nucleos() -> int:
    try:
        return max(1, min(16, os.cpu_count() or 4))
    except Exception:
        return 4


def encoder_args(encoder: str, quality: int, fps: int = 30) -> list[str]:
    """Argumentos de video adaptados al equipo (preset y tope de bitrate).

    En un portátil de 2 núcleos no interesa gastar 10 Mbit/s: el archivo se
    hace enorme y el render tarda más. Con GPU se puede subir el tope porque
    el codificador no compite con la CPU.
    """
    gop = str(max(30, int(fps * 2)))
    nucleos = _nucleos()
    if encoder == "h264_qsv":
        # Sin look-ahead: en portátiles lentos duplica el peso del archivo y
        # alarga el render sin mejorar nada visible.
        return [
            "-c:v", "h264_qsv", "-preset", "veryfast",
            "-global_quality", str(quality),
            "-g", gop, "-maxrate", "8M", "-bufsize", "16M",
        ]
    if encoder == "h264_nvenc":
        return [
            "-c:v", "h264_nvenc", "-preset", "p4", "-rc", "vbr",
            "-cq", str(quality), "-b:v", "0", "-g", gop,
            "-maxrate", "10M", "-bufsize", "20M",
        ]
    if encoder == "h264_amf":
        return [
            "-c:v", "h264_amf", "-rc", "cqp",
            "-qp_i", str(quality), "-qp_p", str(quality), "-g", gop,
            "-maxrate", "10M", "-bufsize", "20M",
        ]
    # x264 en CPU: en 2-4 hilos "superfast" recorta ~30 % el tiempo de render
    # y la diferencia de calidad a 1080x1920 es pequeña. Con más núcleos se
    # puede usar "veryfast" sin que duela.
    preset = "superfast" if nucleos <= 4 else "veryfast"
    cap = ["-maxrate", "6M", "-bufsize", "12M"] if nucleos <= 4 else ["-maxrate", "8M", "-bufsize", "16M"]
    return ["-c:v", "libx264", "-preset", preset, "-crf", str(quality), "-g", gop, *cap]


def ff_path(path) -> str:
    """Ruta segura para filtros de ffmpeg (ass/drawtext)."""
    p = str(path).replace("\\", "/")
    p = p.replace(":", "\\:")
    return p.replace("'", "\\'")
