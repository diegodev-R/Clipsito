"""Sesiones de directos: favoritos, deteccion de "en vivo" y grabacion automatica.

Flujo:
  1. El monitor comprueba cada `watch_interval` s si un canal favorito esta en vivo.
  2. Si lo esta y `auto_record` esta activo, arranca yt-dlp escribiendo un .ts
     (formato legible mientras se graba).
  3. Si el directo termina, se avisa para analizar y cortar los clips (auto_clip).
"""
from __future__ import annotations

import datetime as dt
import json
import os
import re
import subprocess
import sys
import threading
import time
from pathlib import Path

from . import media
from . import settings as settings_mod

NO_WINDOW = 0x08000000 if os.name == "nt" else 0
FAVORITES_PATH = settings_mod.APP_DIR / "favoritos.json"
PIDS_PATH = settings_mod.APP_DIR / "grabaciones.json"


# ---------------------------------------------------- procesos huerfanos
# Si la app se cierra a la fuerza, ffmpeg podria seguir grabando. Se anota su
# PID y en el siguiente arranque se cierra antes de volver a grabar.

def _remember(pid: int, path: str) -> None:
    data = _read_pids()
    data[str(pid)] = path
    try:
        PIDS_PATH.write_text(json.dumps(data, indent=2, ensure_ascii=False), encoding="utf-8")
    except OSError:
        pass


def _forget(pid: int | None) -> None:
    if not pid:
        return
    data = _read_pids()
    if data.pop(str(pid), None) is not None:
        try:
            PIDS_PATH.write_text(json.dumps(data, indent=2), encoding="utf-8")
        except OSError:
            pass


def _read_pids() -> dict:
    try:
        raw = json.loads(PIDS_PATH.read_text(encoding="utf-8"))
        return raw if isinstance(raw, dict) else {}
    except Exception:
        return {}


def _win_handle(pid: int, access: int = 0x1000):
    """Abre el proceso para consultarlo; devuelve None si ya no existe."""
    if os.name != "nt":
        return None
    try:
        import ctypes
        from ctypes import wintypes

        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel32.OpenProcess.restype = wintypes.HANDLE
        kernel32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
        handle = kernel32.OpenProcess(access, False, pid)
        return (kernel32, handle) if handle else None
    except Exception:
        return None


def _is_ffmpeg(pid: int) -> bool:
    opened = _win_handle(pid)
    if not opened:
        return False
    kernel32, handle = opened
    try:
        import ctypes
        from ctypes import wintypes

        buf = ctypes.create_unicode_buffer(1024)
        size = wintypes.DWORD(len(buf))
        if not kernel32.QueryFullProcessImageNameW(handle, 0, buf, ctypes.byref(size)):
            return False
        return Path(buf.value).name.lower().startswith("ffmpeg")
    finally:
        kernel32.CloseHandle(handle)


def _terminate(pid: int) -> bool:
    if os.name != "nt":
        return False
    opened = _win_handle(pid, 0x0001)  # PROCESS_TERMINATE
    if not opened:
        return False
    kernel32, handle = opened
    try:
        if kernel32.TerminateProcess(handle, 1):
            return True
        try:
            os.kill(pid, 9)
            return True
        except OSError:
            return False
    finally:
        kernel32.CloseHandle(handle)


def cleanup_orphans() -> list[str]:
    """Cierra grabadores que quedaron vivos de una sesion anterior."""
    if os.name != "nt":
        return []
    stale = []
    for pid_text, path in list(_read_pids().items()):
        try:
            pid = int(pid_text)
        except ValueError:
            continue
        if _is_ffmpeg(pid):
            _terminate(pid)
            stale.append(str(path))
        _forget(pid)
    return stale



# --------------------------------------------------------------- favoritos

def load_favorites() -> list[dict]:
    if FAVORITES_PATH.exists():
        try:
            raw = json.loads(FAVORITES_PATH.read_text(encoding="utf-8"))
            if isinstance(raw, list):
                return [
                    {"url": str(item.get("url", "")).strip(),
                     "name": str(item.get("name", "")).strip(),
                     "auto": bool(item.get("auto", True))}
                    for item in raw
                    if str(item.get("url", "")).strip()
                ]
        except Exception:
            pass
    return []


def save_favorites(items: list[dict]) -> None:
    FAVORITES_PATH.parent.mkdir(parents=True, exist_ok=True)
    FAVORITES_PATH.write_text(
        json.dumps(items, indent=2, ensure_ascii=False), encoding="utf-8"
    )


def channel_name(url: str) -> str:
    """Nombre legible a partir de la URL (twitch.tv/canal, kick.com/canal...)."""
    url = url.strip().rstrip("/")
    match = re.search(r"(?:twitch\.tv|kick\.com|youtube\.com|youtu\.be)/(?:@|c/|user/)?([^/?#]+)",
                      url, re.IGNORECASE)
    return match.group(1) if match else url.rsplit("/", 1)[-1] or "canal"


def is_url(value: str) -> bool:
    return bool(re.match(r"^https?://", value.strip(), re.IGNORECASE))


# --------------------------------------------------------------- vivo o no

def live_info(url: str) -> dict:
    """Metadatos ligeros del canal: si esta en vivo, titulo y autor.

    Solo se considera directo cuando YouTube dice ``is_live``: un VOD normal
    (o un directo ya terminado) tiene ``live_status = not_live/was_live`` y se
    procesa como video, no como grabacion en curso.
    """
    from yt_dlp import YoutubeDL

    opts = {
        "quiet": True,
        "no_warnings": True,
        "skip_download": True,
        "noplaylist": True,
        "extract_flat": False,
        "socket_timeout": 20,
    }
    with YoutubeDL(opts) as ydl:
        info = ydl.extract_info(url, download=False)
    if info.get("_type") == "playlist":
        entries = info.get("entries") or []
        info = entries[0] if entries else {}
    estado = str(info.get("live_status") or "")
    en_vivo = bool(info.get("is_live")) and estado not in ("was_live", "post_live", "not_live")
    return {
        "live": en_vivo,
        "upcoming": bool(info.get("is_upcoming")) or estado == "is_upcoming",
        "was_live": bool(info.get("was_live")) or estado in ("was_live", "post_live"),
        "live_status": estado,
        "title": info.get("title") or "",
        "uploader": info.get("uploader") or info.get("channel") or "",
        "id": info.get("id") or "",
        "duration": float(info.get("duration") or 0.0),
    }


# --------------------------------------------------------------- grabador

def _resolve_stream(url: str, height: int) -> tuple[list[str], dict]:
    """Pide a yt-dlp la URL directa del directo (m3u8/mp4) y sus cabeceras."""
    fmt = f"bv*[height<={height}]+ba/b[height<={height}]/b"
    cmd = [
        sys.executable, "-m", "yt_dlp",
        "-j", "--no-warnings", "--no-playlist",
        "-f", fmt, url,
    ]
    proc = subprocess.run(
        cmd, capture_output=True, creationflags=NO_WINDOW, timeout=90,
        cwd=str(settings_mod.APP_DIR),
    )
    text = proc.stdout.decode("utf-8", "ignore").strip()
    if not text:
        detail = proc.stderr.decode("utf-8", "ignore").strip().splitlines()
        raise RuntimeError(detail[-1][:300] if detail else "yt-dlp no devolvió nada")
    info = json.loads(text.splitlines()[-1])
    formats = info.get("requested_formats") or [info]
    urls = [f.get("url") for f in formats if f.get("url")]
    headers = (formats[0].get("http_headers") or {}) if formats else {}
    if not urls:
        raise RuntimeError("El directo no tiene ninguna pista descargable")
    return urls, headers


class Recorder:
    """Graba un directo con ffmpeg en un .ts que se puede leer mientras crece."""

    def __init__(self, url: str, out_dir, name: str = "", height: int = 1080):
        self.url = url
        self.name = name or channel_name(url)
        safe = re.sub(r"[^\w\-]+", "_", self.name)[:48].strip("_") or "directo"
        stamp = dt.datetime.now().strftime("%Y%m%d_%H%M%S")
        out_dir = Path(out_dir)
        out_dir.mkdir(parents=True, exist_ok=True)
        self.path = out_dir / f"{safe}_{stamp}.ts"
        self.height = int(height)
        self.proc: subprocess.Popen | None = None
        self.started_at = 0.0
        self.error = ""
        self._stderr: list[str] = []

    # ------------------------------------------------------------ control
    def start(self) -> Path:
        try:
            urls, headers = _resolve_stream(self.url, self.height)
        except Exception as exc:
            self.error = str(exc)[:300]
            return self.path

        cmd = [
            media.FFMPEG, "-hide_banner", "-loglevel", "warning",
            "-nostats", "-nostdin",
            "-reconnect", "1", "-reconnect_streamed", "1",
            "-reconnect_delay_max", "5",
        ]
        for url in urls:
            if headers:
                head = "".join(f"{k}: {v}\r\n" for k, v in headers.items())
                cmd += ["-headers", head]
            cmd += ["-i", url]
        # El audio casi siempre viene en la misma URL que el vídeo (Kick, por
        # ejemplo). Antes solo se mapeaba cuando había dos URLs distintas, así
        # que las grabaciones se guardaban sin sonido y los cortes salían mudos.
        cmd += ["-map", "0:v:0", "-map", "0:a:0?"]
        if len(urls) > 1:
            cmd += ["-map", "1:a:0?"]
        cmd += ["-c", "copy", "-f", "mpegts", "-y", str(self.path)]

        self.proc = subprocess.Popen(
            cmd,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.PIPE,
            cwd=str(settings_mod.APP_DIR),
            creationflags=NO_WINDOW,
        )
        self.started_at = time.time()
        _remember(self.proc.pid, str(self.path))
        threading.Thread(target=self._drain, daemon=True).start()
        return self.path

    def _drain(self):
        assert self.proc is not None
        stream = self.proc.stderr
        if stream is None:
            return
        for raw in stream:
            line = raw.decode("utf-8", "ignore").strip()
            if not line:
                continue
            self._stderr.append(line)
            if len(self._stderr) > 40:
                self._stderr.pop(0)
            if ("error" in line.lower() or "failed" in line.lower()) and not self.error:
                self.error = line[:300]
        # el proceso ya termino: no hay nada que limpiar en el proximo arranque
        _forget(self.proc.pid if self.proc else None)

    def alive(self) -> bool:
        return self.proc is not None and self.proc.poll() is None

    def stop(self, timeout: float = 12.0) -> None:
        if self.proc is None:
            return
        if self.proc.poll() is None:
            self.proc.terminate()
            try:
                self.proc.wait(timeout)
            except subprocess.TimeoutExpired:
                self.proc.kill()
                try:
                    self.proc.wait(5)
                except subprocess.TimeoutExpired:
                    pass
        _forget(self.proc.pid)

    # ------------------------------------------------------------ estado
    def size_mb(self) -> float:
        try:
            return self.path.stat().st_size / 1_048_576
        except OSError:
            return 0.0

    def elapsed(self) -> float:
        return max(0.0, time.time() - self.started_at) if self.started_at else 0.0

    def describe(self) -> str:
        mins = int(self.elapsed() // 60)
        secs = int(self.elapsed() % 60)
        return f"{self.name}: grabando {mins:02d}:{secs:02d} · {self.size_mb():.1f} MB"

    def last_error(self) -> str:
        return self.error or (self._stderr[-1] if self._stderr else "")


# --------------------------------------------------------------- monitor

def _sleep(cancel, seconds: float) -> None:
    deadline = time.time() + seconds
    while time.time() < deadline:
        if cancel():
            return
        time.sleep(0.25)


def monitor_loop(favorites, st, emit, cancel) -> None:
    """Bucle de vigilancia. `emit(evento, datos)` informa a la ventana.

    Eventos: status (texto), log (texto), started (dict), finished (dict),
    progress (dict).
    """
    if not favorites:
        emit("status", "No hay canales favoritos")
        return

    active: dict[str, Recorder] = {}
    live_state: dict[str, bool] = {}
    next_check = 0.0

    emit("status", "Vigilando: " + ", ".join(f.get("name") or channel_name(f["url"])
                                             for f in favorites))
    try:
        while not cancel():
            now = time.time()

            # 1) comprobar "en vivo" cada watch_interval
            if now >= next_check:
                for fav in favorites:
                    if cancel():
                        break
                    url = fav["url"]
                    label = fav.get("name") or channel_name(url)
                    if not fav.get("auto", True):
                        continue
                    try:
                        info = live_info(url)
                    except Exception as exc:  # red, geobloqueo, canal inexistente...
                        emit("log", f"{label}: no se pudo comprobar ({str(exc)[:120]})")
                        continue

                    live_state[url] = info["live"]
                    rec = active.get(url)

                    if info["live"] and rec is None and st.auto_record:
                        recorder = Recorder(url, _record_dir(st), label, st.record_height)
                        emit("status", f"{label}: preparando grabación…")
                        recorder.start()
                        active[url] = recorder
                        if recorder.error:
                            emit("log", f"{label}: no se pudo grabar ({recorder.error})")
                        else:
                            emit("started", {
                                "name": label, "url": url, "path": str(recorder.path),
                                "title": info.get("title", ""),
                            })
                            emit("log", f"{label} está en directo: grabando en {recorder.path.name}")

                    elif not info["live"] and rec is not None:
                        rec.stop()
                        active.pop(url, None)
                        emit("finished", {"name": label, "url": url, "path": str(rec.path)})
                        emit("log", f"{label}: directo terminado · {rec.path.name}")

                next_check = now + max(20, int(st.watch_interval))

            # 2) vigilar grabaciones en curso
            for url, rec in list(active.items()):
                if not rec.alive():
                    active.pop(url, None)
                    if rec.path.exists() and rec.size_mb() > 0.2:
                        emit("finished", {"name": rec.name, "url": url, "path": str(rec.path)})
                        emit("log", f"{rec.name}: grabación cerrada")
                    else:
                        emit("log", f"{rec.name}: no se pudo grabar ({rec.last_error()[:160]})")
                    continue
                emit("progress", {
                    "name": rec.name, "url": url, "path": str(rec.path),
                    "size_mb": rec.size_mb(), "elapsed": rec.elapsed(),
                })
                if rec.error:
                    emit("log", f"{rec.name}: {rec.error}")

            emit("status", _status_text(active, live_state, st))
            _sleep(cancel, 5)
    finally:
        # al detener la vigilancia se cierran las grabaciones en curso
        for url, rec in list(active.items()):
            rec.stop()
            if rec.path.exists() and rec.size_mb() > 0.2:
                emit("finished", {"name": rec.name, "url": url, "path": str(rec.path)})
                emit("log", f"{rec.name}: grabación cerrada · {rec.path.name}")
            active.pop(url, None)
        emit("status", "Sin vigilancia activa")


def _status_text(active: dict, live_state: dict, st) -> str:
    if active:
        return " · ".join(rec.describe() for rec in active.values())
    if not live_state:
        return "Comprobando canales…"
    en_vivo = [u for u, v in live_state.items() if v]
    if en_vivo:
        return f"En directo: {len(en_vivo)} canal(es)"
    return "Ningún canal en directo ahora mismo"


def _record_dir(st) -> Path:
    return Path(st.record_dir) if getattr(st, "record_dir", "") else Path(st.output_dir) / "directos"
