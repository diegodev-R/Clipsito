r"""Cuánto tarda Whisper según la duración del audio.

Uso (desde la carpeta del proyecto):
    .venv\Scripts\python.exe scripts\bench_whisper.py "C:\ruta\video_largo.mp4" 2
    .venv\Scripts\python.exe scripts\bench_whisper.py "C:\ruta\video_largo.mp4" 4

El vídeo debe durar al menos 60 s y tener voz. El segundo argumento son los
hilos de Whisper (opcional). Escribe scripts/bench_whisper_hilosN.json.

Qué se quiere saber: Whisper procesa el audio en ventanas de 30 s. Si el coste
es sobre todo "por ventana", un corte de 54 s NO tarda 6 veces más que uno de
9 s, y el RTF de 9,5 s exagera el problema real.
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
os.environ["PYTHONUTF8"] = "1"
VIDEO = Path(sys.argv[1])
if len(sys.argv) > 2:
    os.environ["CLIPSITORD_WHISPER_THREADS"] = sys.argv[2]

from app import media, transcribe  # noqa: E402
from servidor import config        # noqa: E402

ruta = str(config.whisper_dir("small"))
res = {"video": str(VIDEO), "hilos": transcribe.hilos(), "pruebas": []}
pcm_total = media.extract_pcm(VIDEO, 0.0, 70.0)
res["audio_disponible_s"] = round(len(pcm_total) / 16000, 1)

for dur in (10, 30, 54):
    pcm = pcm_total[: int(dur * 16000)]
    if len(pcm) < dur * 16000 * 0.9:
        continue
    t = time.perf_counter()
    out = transcribe.transcribe(VIDEO, ruta, "auto", pcm=pcm)
    total = time.perf_counter() - t
    st = transcribe.estado()
    res["pruebas"].append({
        "audio_s": dur, "total_s": round(total, 1),
        "inferencia_s": st.get("transcribe_s"), "carga_s": st.get("load_s"),
        "rtf": st.get("rtf"), "palabras": st.get("words"),
    })
    print(res["pruebas"][-1])

destino = SCRIPTS / f"bench_whisper_hilos{res['hilos']}.json"
destino.write_text(json.dumps(res, indent=2, ensure_ascii=False), encoding="utf-8")
print("->", destino)
