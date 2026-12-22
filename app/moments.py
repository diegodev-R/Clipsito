"""Deteccion de momentos destacados: energia de audio + densidad de voz.

Sin dependencias externas: usa la PCM ya decodificada con ffmpeg y la
transcripcion para puntuar ventanas y elegir cortes no solapados.
"""
from __future__ import annotations

import numpy as np

WINDOW = 0.5          # segundos por ventana de analisis
SMOOTH = 6            # suavizado (~3 s)


def _rms_db(pcm: np.ndarray, sr: int) -> np.ndarray:
    step = max(1, int(sr * WINDOW))
    n = len(pcm) // step
    if n == 0:
        return np.zeros(1, dtype=np.float32)
    pcm = np.asarray(pcm, dtype=np.float32)
    frames = pcm[: n * step].reshape(n, step)
    # einsum evita copiar todo el PCM a float32 solo para elevar al cuadrado.
    rms = np.sqrt(np.einsum("ij,ij->i", frames, frames) / step + 1e-12)
    return (20.0 * np.log10(rms + 1e-9)).astype(np.float32)


def _smooth(x: np.ndarray, size: int) -> np.ndarray:
    if size <= 1 or len(x) < size:
        return x
    kernel = np.ones(size, dtype=np.float32) / size
    return np.convolve(x, kernel, mode="same")


def _zscore(x: np.ndarray) -> np.ndarray:
    std = float(np.std(x)) or 1.0
    return (x - float(np.mean(x))) / std


def _fit(series: np.ndarray, n: int) -> np.ndarray:
    """Estira/recorta una serie para que tenga exactamente `n` ventanas."""
    series = np.asarray(series, dtype=np.float32).ravel()
    if len(series) == n:
        return series
    if len(series) == 0:
        return np.zeros(n, dtype=np.float32)
    if len(series) < n:
        reps = int(np.ceil(n / len(series)))
        return np.tile(series, reps)[:n]
    return np.interp(
        np.linspace(0, len(series) - 1, n), np.arange(len(series)), series
    ).astype(np.float32)


def _speech_density(transcript: dict, n: int) -> np.ndarray:
    """Cuenta palabras por ventana en una sola pasada (sin bucles Python)."""
    if n <= 0:
        return np.zeros(0, dtype=np.float32)
    inicios: list[int] = []
    fines: list[int] = []
    for seg in transcript.get("segments", []):
        for w in seg.get("words", []):
            a = int(w["start"] / WINDOW)
            if a >= n:
                continue
            b = int(w["end"] / WINDOW)
            inicios.append(max(0, a))
            fines.append(min(n - 1, b))
    if not inicios:
        return np.zeros(n, dtype=np.float32)
    a_arr = np.asarray(inicios, dtype=np.int64)
    b_arr = np.asarray(fines, dtype=np.int64)
    # Técnica de diferencias: +1 al empezar la palabra, -1 al acabar.
    diff = np.zeros(n + 1, dtype=np.float32)
    np.add.at(diff, a_arr, 1.0)
    np.add.at(diff, b_arr + 1, -1.0)
    return np.clip(np.cumsum(diff)[:n], 0.0, 1.0)


def detect_moments(
    pcm: np.ndarray,
    sr: int,
    transcript: dict,
    count: int = 5,
    min_len: int = 15,
    max_len: int = 45,
    aggressiveness: int = 3,
    total_duration: float | None = None,
    events: tuple[np.ndarray, np.ndarray, np.ndarray] | None = None,
) -> list[dict]:
    db = _rms_db(pcm, sr)
    n = len(db)
    if n < 4:
        return []

    # energia relativa y variacion (una subida brusca puntua mas que un nivel alto)
    energy = _zscore(_smooth(db, SMOOTH))
    delta = _zscore(np.abs(np.diff(np.append(db, db[-1]))))
    speech = _zscore(_speech_density(transcript, n))

    if events is not None:
        # YAMNet: gritos, risas, aplausos, musica epica... (el modelo de Clipsito)
        excitement = _fit(events[0], n)
        music = _fit(events[1], n)
        speech_ai = _fit(events[2], n)
        ai = _zscore(0.7 * excitement + 0.3 * speech_ai)
        score = (
            0.30 * energy
            + 0.18 * delta
            + 0.12 * speech
            + 0.34 * ai
            + 0.06 * _zscore(music)
        )
    else:
        score = 0.45 * energy + 0.35 * delta + 0.20 * speech

    score = _smooth(score.astype(np.float32), 3)

    # duracion objetivo: agresividad 1 -> corto, 6 -> largo
    t = (max(1, min(6, aggressiveness)) - 1) / 5.0
    target = int(round(min_len + (max_len - min_len) * t))
    length_windows = max(2, int(round(target / WINDOW)))

    total_windows = n
    if total_duration:
        total_windows = min(n, int(total_duration / WINDOW))

    ranked = np.argsort(score)[::-1]
    chosen: list[tuple[int, int]] = []
    for idx in ranked:
        if len(chosen) >= count:
            break
        start_w = int(idx - length_windows / 2)
        start_w = max(0, min(start_w, total_windows - length_windows))
        end_w = start_w + length_windows
        if any(not (end_w <= s or start_w >= e) for s, e in chosen):
            continue
        if float(score[idx]) <= 0:
            continue
        chosen.append((start_w, end_w))

    moments = []
    for start_w, end_w in sorted(chosen):
        start = start_w * WINDOW
        end = min(end_w * WINDOW, total_duration or (n * WINDOW))
        if end - start < 5:
            continue
        moments.append(
            {
                "start": round(start, 2),
                "end": round(end, 2),
                "duration": round(end - start, 2),
                "score": round(float(score[min(len(score) - 1, (start_w + end_w) // 2)]), 2),
            }
        )
    return moments


def waveform(pcm: np.ndarray, sr: int, buckets: int = 600) -> list[float]:
    """Envolvente normalizada 0..1 para dibujar la onda en la UI."""
    if buckets <= 0:
        return []
    if len(pcm) == 0:
        return [0.0] * buckets
    step = max(1, len(pcm) // buckets)
    n = min(buckets, len(pcm) // step)
    if n <= 0:
        return [0.0] * buckets
    pcm = np.asarray(pcm, dtype=np.float32)
    frames = pcm[: n * step].reshape(n, step)
    rms = np.sqrt(np.einsum("ij,ij->i", frames, frames) / step)
    out = np.zeros(buckets, dtype=np.float32)
    out[:n] = rms
    peak = float(out.max()) or 1.0
    return [round(float(v), 4) for v in np.clip(out / peak, 0.0, 1.0)]
