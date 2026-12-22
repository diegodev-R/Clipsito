r"""Trazador de rendimiento sin tocar el codigo de produccion.

Parchea (monkeypatch) las funciones calientes y guarda un JSON con el tiempo
de cada llamada. Uso:
    .venv\Scripts\python.exe scripts\perf_trace.py draft
    .venv\Scripts\python.exe scripts\perf_trace.py final
    .venv\Scripts\python.exe scripts\perf_trace.py analisis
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
os.environ["CLIPSITORD_DATA"] = str(SCRIPTS / "trace_datos")
os.environ["PYTHONUTF8"] = "1"

from app import media, moments, transcribe          # noqa: E402
from servidor import video                         # noqa: E402
from servidor.almacen import Almacen                # noqa: E402

TRACE: list[dict] = []
MODO = sys.argv[1] if len(sys.argv) > 1 else "draft"
SAMPLE = Path(os.environ.get("CLIPSITORD_SAMPLE", str(BASE / "samples" / "sample.mp4")))


def parchear(mod, nombre: str) -> None:
    original = getattr(mod, nombre)

    def envoltorio(*args, **kwargs):
        t = time.perf_counter()
        try:
            return original(*args, **kwargs)
        except Exception as exc:                     # noqa: BLE001
            TRACE.append({"fn": f"{mod.__name__}.{nombre}", "s": None,
                          "error": str(exc)[:200]})
            raise
        finally:
            if not TRACE or TRACE[-1].get("fn") != f"{mod.__name__}.{nombre}":
                TRACE.append({"fn": f"{mod.__name__}.{nombre}",
                              "s": round(time.perf_counter() - t, 3),
                              "args": str(args)[:200]})

    setattr(mod, nombre, envoltorio)


for _mod, _nombre in (
    (media, "extract_pcm"),
    (moments, "detect_moments"),
    (transcribe, "transcribe"),
    (video, "render_clip"),
    (video, "build_graph"),
    (Almacen, "exportar_clip"),
):
    parchear(_mod, _nombre)


def main() -> None:
    from servidor.contexto import ctx, iniciar

    iniciar()
    datos = SCRIPTS / "trace_datos"
    datos.mkdir(parents=True, exist_ok=True)
    tpl = ctx.almacen.plantilla(None)

    if MODO == "analisis":
        pcm = media.extract_pcm(SAMPLE, 0.0, 11.0)
        moments.detect_moments(
            pcm, 16000, {"language": "en", "segments": []},
            count=2, min_len=8, max_len=30, total_duration=11.0,
        )
    else:
        es_draft = MODO == "draft"
        video.render_clip(
            SAMPLE, 0.0, 8.0,
            datos / ("traza_draft.mp4" if es_draft else "traza_final.mp4"),
            tpl, [], title="", hook="", channel="",
            quality=32 if es_draft else 23, draft=es_draft,
        )

    destino = SCRIPTS / f"trace_{MODO}.json"
    destino.write_text(json.dumps(TRACE, indent=2, ensure_ascii=False), encoding="utf-8")
    for fila in TRACE:
        print(f"{fila['s']!s:>8}  {fila['fn']}")
    print("->", destino)


if __name__ == "__main__":
    main()
