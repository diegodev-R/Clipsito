r"""Comprueba si Whisper da el MISMO texto con 2 y con 4 hilos (y con otro modelo).

En tu último bench_whisper, el audio de 54 s dio 1 palabra con 2 hilos y 76 con
4 hilos. Los subtítulos tienen que ser exactos: antes de adoptar 2 hilos hay
que saber si eso es ruido del audio sintético o un problema real.

Uso (desde la carpeta del proyecto), UN proceso por combinación:
    .venv\\Scripts\\python.exe scripts\\comparar_transcripcion.py run "C:\\ruta\\audio.wav" 2
    .venv\\Scripts\\python.exe scripts\\comparar_transcripcion.py run "C:\\ruta\\audio.wav" 4
    .venv\\Scripts\\python.exe scripts\\comparar_transcripcion.py diff scripts\\comp_small_h2.json scripts\\comp_small_h4.json

Opcional, para decidir sobre el modelo más pequeño (si tienes whisper-base en
datos\\modelos\\whisper-base):
    ... run "C:\\ruta\\audio.wav" 2 base
    ... diff scripts\\comp_small_h2.json scripts\\comp_base_h2.json

"run" transcribe 54 s DOS veces seguidas (para ver si es determinista) y guarda
palabras y tiempos. Cierra la aplicación antes de medir.
"""
from __future__ import annotations

import difflib
import json
import os
import sys
import time
from pathlib import Path

BASE = Path(__file__).resolve().parent.parent
SCRIPTS = Path(__file__).resolve().parent
sys.path.insert(0, str(BASE))
os.environ["PYTHONUTF8"] = "1"
SEGUNDOS = 54


def palabras(res: dict) -> list[str]:
    return [w["word"].strip().lower().strip(".,!?¿¡;:") for s in res["segments"] for w in s["words"]]


def run(audio: str, hilos: str, modelo: str) -> None:
    os.environ["CLIPSITORD_WHISPER_THREADS"] = hilos
    from app import media, transcribe
    from servidor import config

    pcm = media.extract_pcm(Path(audio), 0.0, float(SEGUNDOS))
    ruta = str(config.whisper_dir(modelo))
    if not config.whisper_ready(modelo):
        sys.exit(f"No encuentro el modelo '{modelo}' en {ruta}")
    salida = {"audio": audio, "modelo": modelo, "hilos": transcribe.hilos(),
              "audio_s": round(len(pcm) / 16000, 1), "pasadas": []}
    for n in (1, 2):
        t = time.perf_counter()
        res = transcribe.transcribe(Path(audio), ruta, "auto", pcm=pcm)
        seg = round(time.perf_counter() - t, 1)
        pal = palabras(res)
        salida["pasadas"].append({"n": n, "total_s": seg, "palabras": len(pal),
                                  "texto": " ".join(pal)})
        print(f"pasada {n}: {seg} s, {len(pal)} palabras")
    destino = SCRIPTS / f"comp_{modelo}_h{salida['hilos']}.json"
    destino.write_text(json.dumps(salida, indent=2, ensure_ascii=False), encoding="utf-8")
    p1, p2 = (x["texto"] for x in salida["pasadas"])
    print("misma salida en las dos pasadas:", p1 == p2)
    print("->", destino)


def diff(a: str, b: str) -> None:
    A = json.loads(Path(a).read_text(encoding="utf-8"))
    B = json.loads(Path(b).read_text(encoding="utf-8"))
    ta, tb = A["pasadas"][0]["texto"].split(), B["pasadas"][0]["texto"].split()
    ratio = difflib.SequenceMatcher(None, ta, tb).ratio()
    print(f"A: {A['modelo']} {A['hilos']} hilos -> {len(ta)} palabras, {A['pasadas'][0]['total_s']} s")
    print(f"B: {B['modelo']} {B['hilos']} hilos -> {len(tb)} palabras, {B['pasadas'][0]['total_s']} s")
    print(f"Parecido palabra a palabra: {ratio:.1%}")
    for op, i1, i2, j1, j2 in difflib.SequenceMatcher(None, ta, tb).get_opcodes()[:15]:
        if op != "equal":
            print(f"  {op}: A='{' '.join(ta[i1:i2])[:60]}'  B='{' '.join(tb[j1:j2])[:60]}'")


if __name__ == "__main__":
    modo = sys.argv[1] if len(sys.argv) > 1 else ""
    if modo == "run" and len(sys.argv) >= 4:
        run(sys.argv[2], sys.argv[3], sys.argv[4] if len(sys.argv) > 4 else "small")
    elif modo == "diff" and len(sys.argv) == 4:
        diff(sys.argv[2], sys.argv[3])
    else:
        print(__doc__)
