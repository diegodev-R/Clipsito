"""Deteccion de sonidos con YAMNet (el mismo modelo de IA que usa Clipsito).

YAMNet es un clasificador de 521 sonidos de AudioSet entrenado por Google.
Clipsito lo usa para puntuar los momentos (gritos, risas, aplausos, musica epica...).
Aqui se replica su preprocesado exacto:

  audio 16 kHz -> STFT (ventana 400, salto 160, fft 512, Hann periodica)
               -> 64 bandas mel HTK entre 125 y 7500 Hz
               -> log(mel + 0.001)
               -> parches de 96x64 con salto de 48 tramas (0.48 s)
               -> yamnet.onnx -> 521 probabilidades

El modelo ONNX (Qualcomm AI Hub, float) vive junto a `yamnet.data`.
"""
from __future__ import annotations

import threading
from pathlib import Path

import numpy as np

SR = 16000
FRAME = 400
HOP = 160
N_FFT = 512
N_MELS = 64
FMIN = 125.0
FMAX = 7500.0
LOG_OFFSET = 0.001
PATCH_FRAMES = 96
PATCH_HOP = 48          # tramas de espectrograma = 0.48 s
PATCH_SECONDS = 0.96

# clases de AudioSet que indican un momento "fuerte" (indice: peso)
EXCITING = {
    6: 1.00,    # Shout
    7: 0.90,    # Bellow
    8: 0.90,    # Whoop
    9: 1.00,    # Yell
    10: 0.90,   # Children shouting
    11: 1.00,   # Screaming
    13: 0.85,   # Laughter
    14: 0.60,   # Baby laughter
    15: 0.70,   # Giggle
    17: 0.90,   # Belly laugh
    58: 0.60,   # Clapping
    61: 0.90,   # Cheering
    62: 0.80,   # Applause
    64: 0.70,   # Crowd
    65: 0.50,   # Hubbub, speech noise
    105: 0.70,  # Roar
    274: 0.80,  # Exciting music
}

MUSIC = (132, 133, 209, 211, 212, 214, 222, 225, 228, 232, 234, 235, 238, 239,
         240, 241, 242, 243, 244, 247, 248, 249, 251, 253, 254, 255, 256, 257,
         259, 260, 262, 263, 264, 265, 267, 268, 269, 270, 271, 272, 273, 274,
         275, 276)


def find_model() -> tuple[str, str]:
    """Ruta del .onnx y su .data, dentro de la propia app (``assets/sonidos``)."""
    folder = Path(__file__).resolve().parent.parent / "assets" / "sonidos"
    onnx = folder / "yamnet.onnx"
    if onnx.exists():
        data = folder / "yamnet.data"
        return str(onnx), (str(data) if data.exists() else "")
    return "", ""


def _hz_to_mel(f):
    return 2595.0 * np.log10(1.0 + np.asarray(f, dtype=np.float64) / 700.0)


def _mel_to_hz(m):
    return 700.0 * (10.0 ** (np.asarray(m, dtype=np.float64) / 2595.0) - 1.0)


_MEL_CACHE: np.ndarray | None = None


def mel_matrix() -> np.ndarray:
    """Matriz (257, 64) con la escala mel HTK de YAMNet."""
    global _MEL_CACHE
    if _MEL_CACHE is not None:
        return _MEL_CACHE
    edges = _mel_to_hz(np.linspace(_hz_to_mel(FMIN), _hz_to_mel(FMAX), N_MELS + 2))
    edges = edges * (N_FFT + 1) / SR
    bins = np.arange(N_FFT // 2 + 1, dtype=np.float64)
    matrix = np.zeros((N_FFT // 2 + 1, N_MELS), dtype=np.float32)
    for i in range(N_MELS):
        lower, centre, upper = edges[i], edges[i + 1], edges[i + 2]
        down = (bins - lower) / max(1e-9, centre - lower)
        up = (upper - bins) / max(1e-9, upper - centre)
        matrix[:, i] = np.maximum(0.0, np.minimum(down, up))
    _MEL_CACHE = matrix
    return matrix


def log_mel(pcm: np.ndarray) -> np.ndarray:
    """Espectrograma log-mel (tramas x 64) de una senal mono a 16 kHz.

    Se calcula por bloques: en una grabacion de varias horas, construir de
    golpe la matriz de tramas usaba mas de 1 GB y ralentizaba el equipo.
    """
    x = np.asarray(pcm, dtype=np.float32).ravel()
    if len(x) < FRAME:
        x = np.pad(x, (0, FRAME - len(x)))
    # pad_end=True como hace YAMNet en su ventana de parche
    pad = (HOP - ((len(x) - FRAME) % HOP)) % HOP
    x = np.pad(x, (0, pad))
    n_frames = 1 + (len(x) - FRAME) // HOP
    window = np.hanning(FRAME + 1)[:-1].astype(np.float32)  # Hann periodica
    mel = mel_matrix()

    out = np.empty((n_frames, N_MELS), dtype=np.float32)
    block = max(256, int(1_600_000 / FRAME))  # ~4000 tramas por bloque
    for first in range(0, n_frames, block):
        last = min(n_frames, first + block)
        base = HOP * first
        span = (last - first - 1) * HOP + FRAME
        frames = np.lib.stride_tricks.sliding_window_view(
            x[base : base + span], FRAME
        )[::HOP] * window
        spectrum = np.abs(np.fft.rfft(frames, n=N_FFT, axis=1)).astype(np.float32)
        out[first:last] = np.log(spectrum @ mel + LOG_OFFSET)
    return out


def _patch_starts(frames: int, stride: int = 1) -> list[int]:
    step = PATCH_HOP * max(1, int(stride))
    starts = list(range(0, max(1, frames - PATCH_FRAMES + 1), step))
    if starts[-1] + PATCH_FRAMES < frames:
        starts.append(frames - PATCH_FRAMES)
    return starts


def patches(logmel: np.ndarray, stride: int = 1) -> tuple[np.ndarray, list[int]]:
    """(n, 96, 64) parches listos para el modelo y su trama inicial."""
    frames = logmel.shape[0]
    starts = _patch_starts(frames, stride)
    if frames < PATCH_FRAMES:
        logmel = np.pad(logmel, ((0, PATCH_FRAMES - frames), (0, 0)))
    return np.stack([logmel[s : s + PATCH_FRAMES] for s in starts]), starts


def _sigmoid(x: np.ndarray) -> np.ndarray:
    return (1.0 / (1.0 + np.exp(-np.clip(x, -30.0, 30.0)))).astype(np.float32)


class SoundDetector:
    """YAMNet en onnxruntime."""

    def __init__(self, onnx_path: str, threads: int = 2):
        import onnxruntime as ort

        options = ort.SessionOptions()
        options.log_severity_level = 3
        options.intra_op_num_threads = max(1, threads)
        options.inter_op_num_threads = 1
        self.session = ort.InferenceSession(
            onnx_path, options, providers=["CPUExecutionProvider"]
        )
        self.input_name = self.session.get_inputs()[0].name

    def scores(self, batch: np.ndarray) -> np.ndarray:
        """(n, 521) probabilidades (el ONNX devuelve logits)."""
        out = []
        for patch in batch:
            blob = patch[None, None, :, :].astype(np.float32)
            out.append(self.session.run(None, {self.input_name: blob})[0][0])
        return _sigmoid(np.asarray(out, dtype=np.float32))


_DETECTOR: SoundDetector | None = None
_DETECTOR_PATH = ""
_DETECTOR_LOCK = threading.Lock()


def detector_for(onnx_path: str) -> SoundDetector:
    """Reutiliza la sesion de ONNX: crearla cuesta ~0,3 s por corte."""
    global _DETECTOR, _DETECTOR_PATH
    with _DETECTOR_LOCK:
        if _DETECTOR is None or _DETECTOR_PATH != onnx_path:
            _DETECTOR = SoundDetector(onnx_path)
            _DETECTOR_PATH = onnx_path
        return _DETECTOR


def score_windows(
    pcm: np.ndarray,
    model_path: str,
    window: float = 0.5,
    progress=None,
    cancel=None,
    max_patches: int = 3000,
) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """Devuelve (excitacion, musica, habla) por ventana de `window` segundos.

    Las tres series estan en 0..1 y alineadas con la rejilla de `window`.
    En audios muy largos se analiza uno de cada N parches (2-3 s de
    resolucion) y se interpola: suficiente para elegir momentos y mucho mas
    rapido en un portatil.
    """
    step = max(1, int(SR * window))
    n_windows = max(1, int(np.ceil(len(pcm) / step)))
    excitement = np.zeros(n_windows, dtype=np.float32)
    music = np.zeros(n_windows, dtype=np.float32)
    speech = np.zeros(n_windows, dtype=np.float32)

    if not model_path or not Path(model_path).exists():
        return excitement, music, speech

    logmel = log_mel(pcm)
    base_starts = _patch_starts(logmel.shape[0])
    stride = 1
    if max_patches and len(base_starts) > max_patches:
        stride = max(1, int(np.ceil(len(base_starts) / float(max_patches))))
    batch, starts = patches(logmel, stride)
    detector = detector_for(model_path)
    ids = np.array(sorted(EXCITING), dtype=np.int32)
    weights = np.array([EXCITING[i] for i in ids], dtype=np.float32)
    music_ids = np.array(MUSIC, dtype=np.int32)

    centers: list[float] = []
    ex_values: list[float] = []
    mu_values: list[float] = []
    sp_values: list[float] = []
    total = len(batch)
    for index, (start, patch) in enumerate(zip(starts, batch)):
        if cancel and cancel():
            break
        logits = detector.session.run(None, {detector.input_name: patch[None, None]})[0][0]
        probs = _sigmoid(logits)
        center = (start + PATCH_FRAMES / 2) * HOP / SR
        centers.append(center)
        ex = float(np.max(probs[ids] * weights))
        mu = float(np.sum(probs[music_ids]))
        sp = float(probs[0])
        ex_values.append(ex)
        mu_values.append(mu)
        sp_values.append(sp)
        slot = int(center / window)
        if 0 <= slot < n_windows:
            excitement[slot] = max(excitement[slot], ex)
            music[slot] = max(music[slot], mu)
            speech[slot] = max(speech[slot], sp)
        if progress and total and index % 25 == 0:
            pct = int(index / total * 100)
            progress(pct, f"Analizando sonidos… {pct}%")

    if stride > 1 and len(centers) >= 2:
        grid = (np.arange(n_windows) + 0.5) * window
        excitement = np.interp(grid, centers, ex_values).astype(np.float32)
        music = np.interp(grid, centers, mu_values).astype(np.float32)
        speech = np.interp(grid, centers, sp_values).astype(np.float32)

    return excitement, music, speech
