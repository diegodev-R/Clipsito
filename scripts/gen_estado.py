"""Crea una sesión reciente con un render real para entregar su state.json."""
from __future__ import annotations

import json
import os
import shutil
import sys
from pathlib import Path

SCRIPTS = Path(__file__).resolve().parent
BASE = SCRIPTS.parent
sys.path.insert(0, str(BASE))
os.environ["CLIPSITORD_DATA"] = str(SCRIPTS / "bench_datos")
os.environ["PYTHONUTF8"] = "1"

from servidor.contexto import ctx, iniciar  # noqa: E402

SAMPLE = Path(os.environ.get("CLIPSITORD_SAMPLE", str(BASE / "samples" / "sample.mp4")))


def main() -> None:
    iniciar()
    sesion = ctx.gestor.crear(file=str(SAMPLE))
    fuente = sesion.dir / "fuente.mp4"
    if not fuente.exists() or fuente.stat().st_size != SAMPLE.stat().st_size:
        shutil.copy2(SAMPLE, fuente)
    sesion.datos.update({
        "src_file": fuente.name,
        "local": True,
        "duration": 11.0,
        "quality": 1080,
        "title": SAMPLE.name,
        "channel": "Vídeo del ordenador",
    })
    sesion.guardar()
    clip = sesion.nuevo_clip(0.0, 8.0)
    ctx.trabajos._render_one(sesion, clip["id"])
    sesion = ctx.gestor.obtener(sesion.id)
    clip = sesion.buscar_clip(clip["id"])
    estado = ctx.trabajos.estado_encoder()
    ruta = SCRIPTS / "bench_datos" / "sesiones" / sesion.id / "state.json"
    print(json.dumps({
        "sesion": sesion.id,
        "clip": clip["id"],
        "estado": clip.get("state"),
        "encoder": clip.get("encoder"),
        "render_s": clip.get("render_s"),
        "archivo": clip.get("file"),
        "subs_n": clip.get("subs_n"),
        "subs_got": clip.get("subs_got"),
        "encoder_activo": estado.get("active"),
        "state": str(ruta),
    }, indent=2, ensure_ascii=False))


if __name__ == "__main__":
    main()
