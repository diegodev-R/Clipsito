"""Transcripcion con faster-whisper (modelo local, CPU int8)."""
from __future__ import annotations

import os
import threading
import time

import numpy as np

_MODELOS: dict[str, object] = {}
_MODELOS_LOCK = threading.Lock()
_CARGA_S: dict[str, float] = {}
_ULTIMO: dict = {}
_ULTIMO_LOCK = threading.Lock()


def hilos() -> int:
    """Hilos de CTranslate2. Configurable con CLIPSITORD_WHISPER_THREADS."""
    raw = os.environ.get("CLIPSITORD_WHISPER_THREADS", "").strip()
    if raw:
        try:
            return max(1, min(16, int(raw)))
        except ValueError:
            pass
    # Medido en un i3-4005U (2 núcleos / 4 hilos): con 4 hilos la inferencia
    # tardó 25 s y con 2 hilos 17 s. Los hilos extra (hyperthreading) compiten
    # por las mismas unidades de cálculo. Se usan los núcleos FÍSICOS.
    fisicos = None
    try:
        import psutil

        fisicos = psutil.cpu_count(logical=False)
    except Exception:
        fisicos = None
    if not fisicos:
        fisicos = max(1, (os.cpu_count() or 4) // 2)
    return max(1, min(4, int(fisicos)))


def _modelo(model_path: str):
    """Reutiliza el modelo entre cortes: cargarlo cada vez cuesta segundos."""
    from faster_whisper import WhisperModel

    with _MODELOS_LOCK:
        model = _MODELOS.get(model_path)
        if model is None:
            t0 = time.monotonic()
            model = WhisperModel(
                model_path,
                device="cpu",
                compute_type="int8",
                cpu_threads=hilos(),
                num_workers=1,
            )
            _CARGA_S[model_path] = round(time.monotonic() - t0, 2)
            _MODELOS[model_path] = model
        return model


def estado() -> dict:
    """Ultima transcripcion: tiempos y factor de tiempo real (para Ajustes)."""
    with _ULTIMO_LOCK:
        return dict(_ULTIMO)


def _guardar_estado(datos: dict) -> None:
    with _ULTIMO_LOCK:
        _ULTIMO.clear()
        _ULTIMO.update(datos)


def transcribe(
    path,
    model_path: str,
    language: str = "auto",
    progress=None,
    cancel=None,
    pcm: np.ndarray | None = None,
) -> dict:
    """Devuelve {"language", "duration", "segments":[{"start","end","text","words":[...]}]}.

    El audio se decodifica con ffmpeg (media.extract_pcm) y se pasa como ndarray:
    asi no se usa el decodificador de faster-whisper, que en esta version no
    entiende la API de `av` instalada.
    """
    if progress:
        progress(2, "Cargando modelo de voz…")

    if pcm is None:
        from . import media

        pcm = media.extract_pcm(path, sr=16000)
    if pcm is None or len(pcm) == 0:
        raise RuntimeError("El archivo no tiene audio que transcribir")

    pcm = np.ascontiguousarray(pcm, dtype=np.float32)

    t_inicio = time.monotonic()
    model = _modelo(model_path)
    t_modelo = time.monotonic()

    lang = None if language in ("auto", "", None) else language
    segments, info = model.transcribe(
        pcm,
        language=lang,
        beam_size=1,
        vad_filter=True,
        vad_parameters={
            "min_silence_duration_ms": 500,
            "speech_pad_ms": 200,
        },
        word_timestamps=True,
        condition_on_previous_text=False,
    )

    total = float(getattr(info, "duration", 0.0) or 0.0)
    out = []
    palabras = 0
    for seg in segments:
        if cancel and cancel():
            break
        words = []
        for w in (seg.words or []):
            token = (w.word or "").strip()
            if not token:
                continue
            words.append({"start": float(w.start), "end": float(w.end), "word": token})
        palabras += len(words)
        out.append(
            {
                "start": float(seg.start),
                "end": float(seg.end),
                "text": (seg.text or "").strip(),
                "words": words,
            }
        )
        if progress and total > 0:
            pct = min(99, int(seg.end / total * 100))
            progress(pct, f"Transcribiendo… {pct}%")

    t_fin = time.monotonic()
    transcurrido = t_fin - t_modelo
    if not total:
        total = len(pcm) / 16000.0
    _guardar_estado(
        {
            "model": os.path.basename(str(model_path).rstrip("\\/")) or str(model_path),
            "threads": hilos(),
            "load_s": _CARGA_S.get(model_path, round(t_modelo - t_inicio, 2)),
            "transcribe_s": round(transcurrido, 1),
            "audio_s": round(total, 1),
            "rtf": round(transcurrido / total, 3) if total > 0 else 0.0,
            "words": palabras,
            "segments": len(out),
        }
    )
    if progress:
        progress(100, "Transcripcion lista")
    return {
        "language": getattr(info, "language", lang or "?"),
        "duration": total,
        "segments": out,
        "stats": estado(),
    }


def words_between(transcript: dict, start: float, end: float) -> list[dict]:
    result = []
    for seg in transcript.get("segments", []):
        for w in seg.get("words", []):
            if w["end"] > start and w["start"] < end:
                result.append(w)
    result.sort(key=lambda w: w["start"])
    return result


def plain_text(transcript: dict, start: float, end: float) -> str:
    return " ".join(w["word"] for w in words_between(transcript, start, end)).strip()
