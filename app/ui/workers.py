"""Tareas en segundo plano de clipsitord.

Todo lo que puede tardar (descargar, transcribir, renderizar, subir, vigilar
directos) vive aqui para que la ventana nunca se congele.
"""
from __future__ import annotations

import threading
import traceback
from pathlib import Path

from PySide6.QtCore import QThread, Signal

from ..settings import Settings


class Worker(QThread):
    progress = Signal(int, str)
    log = Signal(str)
    done = Signal(object)
    failed = Signal(str)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.cancelled = threading.Event()

    def cancel(self):
        self.cancelled.set()


class LoadWorker(Worker):
    def __init__(self, url: str, out_dir: str):
        super().__init__()
        self.url = url
        self.out_dir = out_dir

    def run(self):
        try:
            from .. import stream

            path = stream.download(
                self.url,
                self.out_dir,
                progress=lambda p, m: self.progress.emit(p, m),
                log=self.log.emit,
                cancel=self.cancelled.is_set,
            )
            self.done.emit(str(path))
        except Exception as exc:  # noqa: BLE001 - se muestra en la UI
            self.failed.emit(str(exc))


class AnalyzeWorker(Worker):
    def __init__(self, path: str, st: Settings):
        super().__init__()
        self.path = path
        self.st = st

    def run(self):
        try:
            from .. import pipeline

            self.done.emit(
                pipeline.analyze(
                    self.path,
                    self.st,
                    progress=lambda p, m: self.progress.emit(p, m),
                    log=self.log.emit,
                    cancel=self.cancelled.is_set,
                )
            )
        except Exception as exc:  # noqa: BLE001
            self.failed.emit(f"{exc}\n{traceback.format_exc(limit=4)}")


class ExportWorker(Worker):
    def __init__(self, src: str, moments: list[dict], st: Settings, transcript: dict):
        super().__init__()
        self.src = src
        self.moments = moments
        self.st = st
        self.transcript = transcript

    def run(self):
        try:
            from .. import pipeline

            self.done.emit(
                pipeline.export_clips(
                    self.src,
                    self.st,
                    self.transcript,
                    self.moments,
                    progress=lambda p, m: self.progress.emit(p, m),
                    log=self.log.emit,
                    cancel=self.cancelled.is_set,
                )
            )
        except Exception as exc:  # noqa: BLE001
            self.failed.emit(f"{exc}\n{traceback.format_exc(limit=4)}")


class PreviewWorker(Worker):
    """Renderiza un clip corto con los ajustes actuales para verlos de verdad."""

    def __init__(self, src: str, start: float, duration: float, out_path: str, st: Settings, words: list[dict]):
        super().__init__()
        self.src = src
        self.start_time = start
        self.duration = duration
        self.out_path = out_path
        self.st = st
        self.words = words

    def run(self):
        try:
            from .. import render

            path = render.render_clip(
                self.src,
                self.start_time,
                self.duration,
                self.out_path,
                self.st,
                self.words,
                crop_t=self.st.manual_x if self.st.reframe == "manual" else 0.5,
                progress=lambda p, m: self.progress.emit(p, m),
                log=self.log.emit,
            )
            self.done.emit(str(path))
        except Exception as exc:  # noqa: BLE001
            self.failed.emit(str(exc)[-3000:])


class PublishWorker(Worker):
    def __init__(self, path: str, target: str, title: str, st: Settings, description: str = ""):
        super().__init__()
        self.path = path
        self.target = target
        self.title = title
        self.st = st
        self.description = description

    def run(self):
        try:
            from .. import publish

            if self.target == "youtube":
                vid = publish.youtube_upload(
                    self.path,
                    self.title,
                    self.description or f"{self.title}\n\n#shorts",
                    self.st,
                    privacy=getattr(self.st, "yt_privacy", "private"),
                    progress=lambda p, m: self.progress.emit(p, m),
                    log=self.log.emit,
                )
                self.done.emit({"id": vid, "target": "youtube"})
            else:
                pid = publish.tiktok_upload(
                    self.path,
                    self.title,
                    self.st,
                    progress=lambda p, m: self.progress.emit(p, m),
                    log=self.log.emit,
                )
                self.done.emit({"id": pid, "target": "tiktok"})
        except Exception as exc:  # noqa: BLE001
            self.failed.emit(str(exc))


class SessionWorker(Worker):
    """Vigila los canales favoritos y graba los directos automaticamente."""

    event = Signal(str, object)

    def __init__(self, favorites: list[dict], st: Settings):
        super().__init__()
        self.favorites = [dict(f) for f in favorites]
        self.st = st

    def run(self):
        try:
            from .. import sessions

            sessions.monitor_loop(
                self.favorites,
                self.st,
                lambda kind, data: self.event.emit(kind, data),
                self.cancelled.is_set,
            )
            self.done.emit({"monitor": "detenido"})
        except Exception as exc:  # noqa: BLE001
            self.failed.emit(f"{exc}\n{traceback.format_exc(limit=4)}")


class AutoClipWorker(Worker):
    """Analiza un directo grabado y exporta sus clips (sin bloquear el monitor)."""

    def __init__(self, path: str, st: Settings, label: str = ""):
        super().__init__()
        self.path = path
        self.st = st
        self.label = label or Path(path).name

    def run(self):
        try:
            from .. import pipeline

            self.log.emit(f"Auto-corte: analizando {self.label}")
            result = pipeline.analyze_and_export(
                self.path,
                self.st,
                progress=lambda p, m: self.progress.emit(p, f"{self.label}: {m}"),
                log=self.log.emit,
                cancel=self.cancelled.is_set,
            )
            self.done.emit(result)
        except Exception as exc:  # noqa: BLE001
            self.failed.emit(f"{self.label}: {exc}")
