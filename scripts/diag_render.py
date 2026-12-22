r"""Dónde se va el tiempo de un render: decodificar, filtros o codificar.

Uso (desde la carpeta del proyecto):
    .venv\Scripts\python.exe scripts\diag_render.py
    .venv\Scripts\python.exe scripts\diag_render.py draft

Captura el comando real de ffmpeg que arma video.render_clip (sin ejecutarlo)
y lo corre en variantes sobre el mismo vídeo de prueba:
  0. el comando completo (decodificar + filtros + codificar)
  1. solo decodificar la fuente
  2. decodificar + filtros (fondo, encaje, título), sin codificar
  4. solo decodificar con QSV (si el encoder activo es QSV)
Cada variante se repite 3 veces y se guarda mediana, mínimo y máximo: en tu
equipo una misma medición oscila ±30 %, así que un único valor no sirve.
Todas las variantes usan el mismo ejecutor (subprocess), para que se puedan
restar entre sí. CIERRA la aplicación y deja el portátil enchufado antes.
Escribe scripts/diag_render_<modo>.json.
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import time
from pathlib import Path

BASE = Path(__file__).resolve().parent.parent
SCRIPTS = Path(__file__).resolve().parent
sys.path.insert(0, str(BASE))
os.environ["CLIPSITORD_DATA"] = str(SCRIPTS / "bench_datos")
os.environ["PYTHONUTF8"] = "1"

SAMPLE = Path(os.environ.get("CLIPSITORD_SAMPLE", str(BASE / "samples" / "sample.mp4")))
MODO = sys.argv[1] if len(sys.argv) > 1 else "final"
DUR = 8.0
NO_WINDOW = 0x08000000 if os.name == "nt" else 0


def variantes(cmd: list[str], src: str, dur: float) -> dict[str, list[str]]:
    """Deriva comandos de diagnóstico a partir del comando real."""
    i = cmd.index("-filter_complex")
    entradas = cmd[1:i]                       # -hide_banner ... -i fuente ...
    grafo = cmd[i + 1]
    ffmpeg = cmd[0]
    solo_decodificar = [
        ffmpeg, "-hide_banner", "-loglevel", "error", "-nostats",
        "-ss", entradas[entradas.index("-ss") + 1], "-t", f"{dur:.3f}",
        "-i", src, "-an", "-f", "null", "-",
    ]
    sin_codificar = [
        ffmpeg, *entradas, "-filter_complex", grafo, "-map", "[vout]",
        "-t", f"{dur:.3f}", "-an", "-c:v", "rawvideo", "-f", "null", "-",
    ]
    qsv = list(solo_decodificar)
    qsv[qsv.index("-i"):qsv.index("-i")] = ["-hwaccel", "qsv"]
    return {
        "0_completo": cmd,
        "1_decodificar": solo_decodificar,
        "2_decodificar_y_filtros": sin_codificar,
        "4_decodificar_qsv": qsv,
    }


def cronometrar(cmd: list[str], veces: int = 3) -> dict | str:
    tiempos = []
    for _ in range(veces):
        t = time.perf_counter()
        p = subprocess.run(cmd, capture_output=True, creationflags=NO_WINDOW)
        if p.returncode != 0:
            return "ERROR: " + p.stderr.decode("utf-8", "ignore")[-300:]
        tiempos.append(time.perf_counter() - t)
    tiempos.sort()
    return {"mediana_s": round(tiempos[len(tiempos) // 2], 2),
            "min_s": round(tiempos[0], 2), "max_s": round(tiempos[-1], 2)}


def main() -> None:
    from servidor import video
    from servidor.contexto import ctx, iniciar

    iniciar()
    tpl = ctx.almacen.plantilla(None)
    draft = MODO == "draft"
    capturado: dict = {}

    original = video._run_ffmpeg

    def capturar(cmd, total, progress=None):
        capturado.setdefault("cmd", list(cmd))
        return original(cmd, total, progress)

    video._run_ffmpeg = capturar
    salida = SCRIPTS / "bench_datos" / "diag.mp4"
    salida.parent.mkdir(parents=True, exist_ok=True)
    info: dict = {}
    t = time.perf_counter()
    kw = {"info": info} if "info" in video.render_clip.__code__.co_varnames else {}
    video.render_clip(SAMPLE, 0.0, DUR, salida, tpl, [], title="", hook="", channel="",
                      quality=32 if draft else 23, draft=draft, **kw)
    calentamiento = round(time.perf_counter() - t, 2)   # no se usa: arranque en frío

    r = {"modo": MODO, "duracion_clip_s": DUR, "render_clip_primera_vez_s": calentamiento,
         "encoder_usado": info.get("encoder", "(V1 no aplicado: no informa)")}
    for nombre, cmd in variantes(capturado["cmd"], str(SAMPLE), DUR).items():
        if nombre == "4_decodificar_qsv" and r["encoder_usado"] != "h264_qsv":
            continue
        r[nombre] = cronometrar(cmd)
    try:
        r["codificar_aprox_s"] = round(
            r["0_completo"]["mediana_s"] - r["2_decodificar_y_filtros"]["mediana_s"], 2)
    except (KeyError, TypeError):
        pass

    destino = SCRIPTS / f"diag_render_{MODO}.json"
    destino.write_text(json.dumps(r, indent=2, ensure_ascii=False), encoding="utf-8")
    print(json.dumps(r, indent=2, ensure_ascii=False))
    print("->", destino)


if __name__ == "__main__":
    main()
