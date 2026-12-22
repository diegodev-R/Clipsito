"""Reencuadre vertical: deteccion de caras con UltraFace (ONNX) + ruta de recorte."""
from __future__ import annotations

import threading

import numpy as np


class FaceDetector:
    """Detector UltraFace (version-RFB-320) sobre onnxruntime."""

    def __init__(self, model_path: str, threshold: float = 0.65):
        import onnxruntime as ort

        so = ort.SessionOptions()
        so.log_severity_level = 3
        so.intra_op_num_threads = 2
        self.session = ort.InferenceSession(model_path, so, providers=["CPUExecutionProvider"])
        inp = self.session.get_inputs()[0]
        self.input_name = inp.name
        shape = list(inp.shape)
        self.h = shape[2] if isinstance(shape[2], int) else 240
        self.w = shape[3] if isinstance(shape[3], int) else 320
        self.threshold = threshold

    def _resize(self, img: np.ndarray) -> np.ndarray:
        ih, iw = img.shape[:2]
        yi = (np.arange(self.h) * ih / self.h).astype(np.int32).clip(0, ih - 1)
        xi = (np.arange(self.w) * iw / self.w).astype(np.int32).clip(0, iw - 1)
        return img[yi][:, xi]

    def detect(self, rgb: np.ndarray) -> list[tuple[float, float, float]]:
        """Devuelve [(cx_normalizado, cy_normalizado, area_relativa)]."""
        small = self._resize(rgb).astype(np.float32)
        blob = ((small - 127.0) / 128.0).transpose(2, 0, 1)[None, ...]
        outputs = self.session.run(None, {self.input_name: blob})

        scores = boxes = None
        for arr in outputs:
            a = np.asarray(arr)
            if a.ndim == 3 and a.shape[-1] == 2:
                scores = a[0]
            elif a.ndim == 3 and a.shape[-1] == 4:
                boxes = a[0]
        if scores is None or boxes is None:
            return []

        conf = scores[:, 1] if scores.shape[1] > 1 else scores[:, 0]
        keep = conf >= self.threshold
        if not np.any(keep):
            return []

        boxes = boxes[keep]
        conf = conf[keep]
        scale = 1.0 if float(np.max(boxes)) <= 1.5 else float(max(self.w, self.h))
        faces = []
        for box, _score in zip(boxes, conf):
            x1, y1, x2, y2 = (box / scale).tolist()
            x1, x2 = sorted((max(0.0, x1), min(1.0, x2)))
            y1, y2 = sorted((max(0.0, y1), min(1.0, y2)))
            w, h = x2 - x1, y2 - y1
            if w <= 0.01 or h <= 0.01:
                continue
            faces.append(((x1 + x2) / 2.0, (y1 + y2) / 2.0, w * h))
        return faces


_DETECTORS: dict[str, FaceDetector] = {}
_DETECTORS_LOCK = threading.Lock()


def _detector(model_path: str) -> FaceDetector:
    """Reutiliza el detector entre cortes (crear la sesion ONNX tarda)."""
    with _DETECTORS_LOCK:
        found = _DETECTORS.get(model_path)
        if found is None:
            found = FaceDetector(model_path)
            _DETECTORS[model_path] = found
        return found


def crop_position(
    path: str,
    start: float,
    duration: float,
    model_path: str = "",
    fallback: float = 0.5,
    sample_fps: float = 2.0,
) -> tuple[float, int]:
    """Posicion horizontal 0..1 del recorte y numero de caras vistas."""
    if not model_path:
        return fallback, 0

    from . import media

    try:
        detector = _detector(model_path)
        frames = media.extract_rgb_frames(path, start, duration, width=320, fps=sample_fps)
    except Exception:
        return fallback, 0

    if frames.size == 0:
        return fallback, 0

    centers: list[tuple[float, float]] = []
    seen = 0
    for frame in frames:
        for cx, _cy, area in detector.detect(frame):
            seen += 1
            centers.append((cx, area))

    if not centers:
        return fallback, 0

    # mediana ponderada por area: estable frente a caras fugaces
    centers.sort(key=lambda c: c[0])
    total = sum(a for _, a in centers) or 1.0
    acc = 0.0
    median = centers[len(centers) // 2][0]
    for cx, area in centers:
        acc += area
        if acc >= total / 2:
            median = cx
            break
    return max(0.0, min(1.0, median)), seen
