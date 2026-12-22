r"""Benchmark de rendimiento de Clipsito.

Uso:
    .venv\Scripts\python.exe scripts\bench.py antes
    .venv\Scripts\python.exe scripts\bench.py despues

Escribe scripts/bench_<modo>.json con el tiempo de cada fase.
"""
from __future__ import annotations

import json
import os
import sys
import time
from pathlib import Path

BASE = Path(__file__).resolve().parent.parent
SCRIPTS = Path(__file__).resolve().parent
sys.path.insert(0, str(BASE))
os.environ["CLIPSITORD_DATA"] = str(SCRIPTS / "bench_datos")
os.environ["PYTHONUTF8"] = "1"

from app import media, moments, transcribe          # noqa: E402
from servidor import config, video                  # noqa: E402
from servidor.contexto import ctx, iniciar          # noqa: E402

SAMPLE = Path(os.environ.get("CLIPSITORD_SAMPLE", str(BASE / "samples" / "sample.mp4")))
MODO = sys.argv[1] if len(sys.argv) > 1 else "antes"


def timed(nombre: str, fn, resultados: dict):
    t = time.perf_counter()
    try:
        valor = fn()
        resultados[nombre] = round(time.perf_counter() - t, 3)
        return valor
    except Exception as exc:                         # noqa: BLE001
        resultados[nombre] = "ERROR: " + str(exc)[:300]
        return None


def encoder_real() -> str:
    """El mismo encoder que usará video.render_clip (el sondeo de trabajos
    es asíncrono y al arrancar el benchmark todavía no ha terminado)."""
    try:
        return media.pick_encoder(ctx.almacen.ajustes.get("encoder") or "auto")
    except Exception:  # noqa: BLE001
        return ctx.trabajos.estado_encoder().get("active") or "desconocido"


def main() -> None:
    iniciar()
    r = {
        "modo": MODO,
        "sample": str(SAMPLE),
        "cpu_logicas": os.cpu_count(),
        "encoder_activo": encoder_real(),
    }

    pcm = timed("extract_pcm_s", lambda: media.extract_pcm(SAMPLE, 0.0, 11.0), r)
    transcript = {"language": "en", "segments": []}
    if pcm is not None and not isinstance(pcm, str):
        timed("detect_moments_s", lambda: moments.detect_moments(
            pcm, 16000, transcript, count=2, min_len=8, max_len=30,
            total_duration=11.0,
        ), r)

    modelo = "small"
    try:
        ruta_modelo = str(config.whisper_dir(modelo))
        # Primera llamada: incluye cargar el modelo. Segunda: modelo ya en
        # memoria. La diferencia dice si el cuello es la carga o la inferencia.
        timed("transcribe_s", lambda: transcribe.transcribe(
            SAMPLE, ruta_modelo, "auto", pcm=pcm,
        ), r)
        r["whisper_1a"] = transcribe.estado()
        timed("transcribe_caliente_s", lambda: transcribe.transcribe(
            SAMPLE, ruta_modelo, "auto", pcm=pcm,
        ), r)
        r["whisper_2a"] = transcribe.estado()
        r["whisper_hilos"] = transcribe.hilos()
    except Exception as exc:                         # noqa: BLE001
        r["transcribe_s"] = "ERROR: " + str(exc)[:300]

    tpl = ctx.almacen.plantilla(None)
    salida = SCRIPTS / "bench_datos"
    salida.mkdir(parents=True, exist_ok=True)

    def render_final():
        return video.render_clip(
            SAMPLE, 0.0, 8.0, salida / "bench_1080.mp4", tpl, [],
            title="", hook="", channel="", quality=23,
        )

    def render_draft():
        return video.render_clip(
            SAMPLE, 0.0, 8.0, salida / "bench_draft.mp4", tpl, [],
            title="", hook="", channel="", quality=32, draft=True,
        )

    orig_final = timed("render_1080p_s", render_final, r)
    timed("render_draft_s", render_draft, r)

    if orig_final is not None:
        sesion = ctx.gestor.crear(file=str(SAMPLE))
        clip = sesion.nuevo_clip(0.0, 8.0)
        clip["file"] = Path(orig_final).name

        def exportar():
            return ctx.almacen.exportar_clip(
                sesion, clip, Path(orig_final), forzar=True,
            )

        timed("exportar_clip_s", exportar, r)

    destino = SCRIPTS / f"bench_{MODO}.json"
    destino.write_text(json.dumps(r, indent=2, ensure_ascii=False), encoding="utf-8")
    print(json.dumps(r, indent=2, ensure_ascii=False))
    print("->", destino)


if __name__ == "__main__":
    main()
