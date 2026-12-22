"""Descarga de directos, VODs y clips con yt-dlp.

Todo se ejecuta en un proceso aparte para poder cancelarlo y, sobre todo, para
no quedarse colgado: si yt-dlp deja de avanzar durante 45 s se mata el proceso
y se reintenta. Los VOD se tratan como en Clipsito: primero se baja solo el
audio (rapido) y despues cada momento se descarga por separado.
"""
from __future__ import annotations

import os
import queue
import re
import subprocess
import sys
import threading
import time
from pathlib import Path

from . import media

NO_WINDOW = 0x08000000 if os.name == "nt" else 0
STALL = 45.0
INTENTOS = 4


def is_url(value: str) -> bool:
    return bool(re.match(r"^https?://", value.strip(), re.IGNORECASE))


class _Cancelado(RuntimeError):
    pass


class _Atasco(RuntimeError):
    pass


class _Verificacion(RuntimeError):
    """YouTube pidio iniciar sesion / confirmar que no es un bot."""


MENSAJE_VERIFICACION = (
    "YouTube ha pedido verificación para este equipo. No es un fallo de la app: "
    "suele pasar tras muchas descargas seguidas. Espera unos minutos y pulsa "
    "«Reintentar». Si sigue igual, abre YouTube en el navegador de la app e "
    "inicia sesión, o guarda tus cookies en datos\\cookies.txt."
)


def _es_verificacion(lineas: list[str]) -> bool:
    texto = " ".join(lineas).lower()
    return (
        "sign in to confirm" in texto
        or "not a bot" in texto
        or "confirm you" in texto
    )


def _cookies() -> Path | None:
    """Cookies opcionales de YouTube (datos\\cookies.txt o CLIPSITORD_COOKIES)."""
    candidatos: list[Path] = []
    env = os.environ.get("CLIPSITORD_COOKIES") or os.environ.get("NOXEN_COOKIES")
    if env:
        candidatos.append(Path(env))
    local = os.environ.get("LOCALAPPDATA")
    if local:
        candidatos.append(Path(local) / "clipsitord" / "datos" / "cookies.txt")
    candidatos.append(media_workdir() / "cookies.txt")
    for ruta in candidatos:
        try:
            if ruta.is_file() and ruta.stat().st_size > 100:
                return ruta
        except OSError:
            continue
    return None


def _kill(proc: subprocess.Popen) -> None:
    if proc.poll() is not None:
        return
    try:
        if os.name == "nt":
            subprocess.run(
                ["taskkill", "/F", "/T", "/PID", str(proc.pid)],
                capture_output=True,
                creationflags=NO_WINDOW,
                timeout=10,
            )
        else:
            proc.kill()
    except Exception:  # noqa: BLE001
        try:
            proc.kill()
        except Exception:  # noqa: BLE001
            pass
    try:
        proc.wait(timeout=8)
    except Exception:  # noqa: BLE001
        pass


def _run(
    args: list[str],
    *,
    progress=None,
    log=None,
    cancel=None,
    stall: float = STALL,
    watch=None,
) -> list[str]:
    """Ejecuta yt-dlp vigilando que siga avanzando. Devuelve sus lineas."""
    proc = subprocess.Popen(
        args,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        cwd=str(media_workdir()),
        text=True,
        encoding="utf-8",
        errors="replace",
        bufsize=1,
        creationflags=NO_WINDOW,
    )
    cola: queue.Queue = queue.Queue()
    lineas: list[str] = []

    def leer() -> None:
        try:
            assert proc.stdout is not None
            for linea in proc.stdout:
                cola.put(linea)
        finally:
            cola.put(None)

    threading.Thread(target=leer, daemon=True, name="leer-ytdlp").start()

    ultimo = time.monotonic()
    tamano = -1
    while True:
        try:
            linea = cola.get(timeout=0.5)
        except queue.Empty:
            linea = ""
        if linea is None:
            break
        if linea:
            texto = linea.rstrip()
            lineas.append(texto)
            if log and ("ERROR" in texto or "WARNING" in texto):
                log(texto[:300])
            encontrado = re.search(r"(\d{1,3}(?:[.,]\d+)?)\s*%", texto)
            if encontrado:
                pct = max(0, min(99, int(float(encontrado.group(1).replace(",", ".")))))
                if progress:
                    progress(pct, f"Descargando… {pct}%")
                ultimo = time.monotonic()
            elif texto.strip() and not texto.startswith("["):
                ultimo = time.monotonic()
        ahora = time.monotonic()
        if cancel and cancel():
            _kill(proc)
            raise _Cancelado("Descarga cancelada")
        if watch is not None:
            try:
                actual = int(watch())
            except OSError:
                actual = tamano
            if actual != tamano:
                tamano = actual
                ultimo = ahora
        if ahora - ultimo > stall:
            _kill(proc)
            raise _Atasco("La descarga se ha quedado parada")
    codigo = proc.wait()
    if codigo != 0:
        cola_err = [x for x in lineas if x.strip()][-6:]
        if _es_verificacion(lineas):
            raise _Verificacion(MENSAJE_VERIFICACION)
        errores = [x for x in lineas if "ERROR:" in x]
        base = errores[0] if errores else (cola_err[-1] if cola_err else "")
        detalle = base.replace("ERROR: ", "", 1).strip()[:400]
        raise RuntimeError(detalle or f"yt-dlp termino con codigo {codigo}")
    return lineas


def media_workdir() -> Path:
    try:
        from . import settings

        return settings.APP_DIR
    except Exception:  # noqa: BLE001
        return Path.cwd()


def _base() -> list[str]:
    args = [
        sys.executable, "-m", "yt_dlp",
        "--no-playlist",
        "--no-warnings",
        "--newline",
        "--no-simulate",
        "--progress",
        "--no-mtime",
        "--socket-timeout", "20",
        "--retries", "10",
        "--fragment-retries", "10",
        "--concurrent-fragments", "8",
        # yt-dlp no esta en el PATH: le damos la ffmpeg exacta de la app.
        # Sin esto fallan los cortes por tramos ("ffmpeg is not installed").
        "--ffmpeg-location", str(media.FFMPEG),
    ]
    cookies = _cookies()
    if cookies is not None:
        args += ["--cookies", str(cookies)]
    return args


def _reintentar(fn, *, log=None, cancel=None):
    error: Exception | None = None
    for intento in range(INTENTOS):
        if cancel and cancel():
            raise RuntimeError("Descarga cancelada")
        try:
            return fn(intento)
        except _Cancelado as exc:
            raise RuntimeError(str(exc)) from exc
        except _Verificacion as exc:
            # Reintentar empeora el bloqueo de YouTube: se avisa al momento.
            raise RuntimeError(str(exc)) from exc
        except Exception as exc:  # noqa: BLE001
            error = exc
            if cancel and cancel():
                raise RuntimeError("Descarga cancelada") from exc
            if log:
                log(f"Reintento {intento + 1}/{INTENTOS}: {str(exc)[:200]}")
            time.sleep(min(4.0, 1.0 + intento * 1.5))
    raise RuntimeError(str(error or "No se pudo descargar")[:400])


def _ruta_salida(out_dir: Path, nombre: str, patron: str | None = None) -> Path | None:
    candidatos = [
        p for p in out_dir.glob(patron or (nombre + ".*"))
        if p.is_file() and p.suffix.lower() not in (".part", ".ytdl", ".temp")
        and p.stat().st_size > 1024
    ]
    return max(candidatos, key=lambda p: p.stat().st_size) if candidatos else None


def _bajar(
    url: str,
    out_dir: Path,
    nombre: str,
    extra: list[str],
    *,
    progress=None,
    log=None,
    cancel=None,
) -> Path:
    out_dir.mkdir(parents=True, exist_ok=True)

    def intento(_n: int) -> Path:
        args = _base() + extra + [
            "-o", str(out_dir / (nombre + ".%(ext)s")),
            "--print", "after_move:filepath",
            url,
        ]
        lineas = _run(
            args,
            progress=progress,
            log=log,
            cancel=cancel,
            watch=lambda: sum(
                p.stat().st_size for p in out_dir.glob(nombre + ".*") if p.exists()
            ),
        )
        for linea in reversed(lineas):
            posible = Path(linea.strip().strip('"'))
            if posible.exists() and posible.is_file() and posible.stat().st_size > 1024:
                return posible
        ruta = _ruta_salida(out_dir, nombre)
        if ruta is None:
            raise RuntimeError("yt-dlp no dejo ningun archivo descargado")
        return ruta

    return _reintentar(intento, log=log, cancel=cancel)


# --------------------------------------------------------------------------- #
# Descargas de la app web (VOD y momentos)
# --------------------------------------------------------------------------- #
def download_audio(url: str, out_dir, *, progress=None, log=None, cancel=None,
                   name: str = "audio", start: float = 0.0, end: float | None = None) -> Path:
    """Baja el audio del vídeo, o solo el tramo [start, end].

    En YouTube hay pistas solo de audio; en Kick no, así que se usa la
    calidad más baja (con audio) en lugar de ``b``, que bajaba el vídeo
    completo de 49 GiB para escuchar 12 horas.
    """
    out_dir = Path(out_dir)
    previo = _ruta_salida(out_dir, name)
    if previo is not None:
        try:
            info = media.probe_any(previo)
            if float(info.get("duration") or 0) > 1:
                return previo
        except Exception:  # noqa: BLE001
            pass
    extra = ["-f", "ba[ext=m4a]/ba/worst[acodec!=none]/worst"]
    if end is not None and float(end) > float(start):
        extra += ["--download-sections", f"*{max(0.0, float(start)):.3f}-{float(end):.3f}"]
    if log:
        if end is not None and float(end) > float(start):
            log(f"Descargando solo el tramo {int(start // 60)}:{int(start % 60):02d}-"
                f"{int(end // 60)}:{int(end % 60):02d}…")
        else:
            log("Descargando el audio del vídeo…")
    return _bajar(
        url, out_dir, name, extra,
        progress=progress, log=log, cancel=cancel,
    )


def download_section(url: str, out_dir, start: float, end: float, *,
                     progress=None, log=None, cancel=None,
                     name: str | None = None, height: int = 1080) -> Path:
    """Baja solo un tramo [start, end] del video (video + audio)."""
    out_dir = Path(out_dir)
    start = max(0.0, float(start))
    end = max(start + 1.0, float(end))
    base = name or f"tramo_{int(round(start))}_{int(round(end))}_{int(time.time() * 1000) % 100000}"
    # H.264 primero: se decodifica mucho mas rapido que el AV1/VP9 de YouTube
    # y el corte tarda la mitad en montarse. Si no hay, se usa lo que haya.
    fmt = (
        f"bv*[height<={int(height)}][vcodec^=avc1]+ba[ext=m4a]/"
        f"bv*[height<={int(height)}][ext=mp4]+ba[ext=m4a]/"
        f"bv*[height<={int(height)}]+ba/b[height<={int(height)}]/b"
    )
    extra = [
        "-f", fmt,
        "--merge-output-format", "mp4",
        "--download-sections", f"*{start:.3f}-{end:.3f}",
    ]
    if log:
        log(f"Descargando el momento {int(start // 60)}:{int(start % 60):02d}…")
    return _bajar(
        url, out_dir, base, extra,
        progress=progress, log=log, cancel=cancel,
    )


# --------------------------------------------------------------------------- #
# Descarga completa (ventana Qt)
# --------------------------------------------------------------------------- #
def download(url: str, out_dir, progress=None, log=None, cancel=None) -> Path:
    """Descarga completa en 1080p (se usa desde la ventana de escritorio)."""
    out_dir = Path(out_dir)
    nombre = "video_%(id)s"

    def aviso(pct: int, texto: str) -> None:
        if progress:
            progress(pct, texto)

    def intento(_n: int) -> Path:
        args = _base() + [
            "-f", "bv*[height<=1080][vcodec^=avc1]+ba[ext=m4a]/"
                  "bv*[height<=1080][ext=mp4]+ba[ext=m4a]/"
                  "bv*[height<=1080]+ba/b[height<=1080]/b",
            "--merge-output-format", "mp4",
            "-o", str(out_dir / (nombre + ".%(ext)s")),
            "--print", "after_move:filepath",
            url,
        ]
        lineas = _run(
            args, progress=aviso, log=log, cancel=cancel,
            watch=lambda: sum(
                p.stat().st_size for p in out_dir.glob("video_*") if p.exists()
            ),
        )
        for linea in reversed(lineas):
            posible = Path(linea.strip().strip('"'))
            if posible.exists() and posible.is_file() and posible.stat().st_size > 1024:
                return posible
        ruta = _ruta_salida(out_dir, "video_", "video_*")
        if ruta is None:
            raise RuntimeError("yt-dlp no dejo ningun archivo descargado")
        return ruta

    if log:
        log(f"Descargando: {url}")
    ruta = _reintentar(intento, log=log, cancel=cancel)
    if progress:
        progress(100, "Descarga lista")
    if log:
        log(f"Guardado en: {ruta}")
    return ruta


def channel_info(url: str) -> dict:
    """Metadatos ligeros (titulo, duracion, si es directo)."""
    from yt_dlp import YoutubeDL

    with YoutubeDL({"quiet": True, "no_warnings": True, "skip_download": True}) as ydl:
        info = ydl.extract_info(url, download=False)
    return {
        "title": info.get("title") or "",
        "duration": info.get("duration") or 0,
        "is_live": bool(info.get("is_live")),
        "uploader": info.get("uploader") or "",
    }
