"""Render de clips verticales 1080x1920 con subtitulos, plantillas y logo.

El pipeline replica el de Clipsito:
  fps=30,scale=1080:1920:force_original_aspect_ratio=increase,crop=1080:1920
o, en modo encaje, fondo desenfocado:
  scale=270:480:...:crop=270:480,boxblur=6:2,eq=brightness=-0.08,scale=1080:1920
con -maxrate/-bufsize para que los MP4 no se disparen de peso.
"""
from __future__ import annotations

import copy
import subprocess
import tempfile
from pathlib import Path

from . import media, subs as subs_mod


def _write_textfile(text: str, name: str = "hook") -> Path:
    f = Path(tempfile.gettempdir()) / f"clipsitord_{name}.txt"
    f.write_text(text, encoding="utf-8")
    return f


def _ff_color(hex_color: str) -> str:
    value = (hex_color or "").strip().lstrip("#")
    if len(value) != 6:
        value = "000000"
    return f"0x{value.upper()}"


def _crop_chain(st) -> str:
    """Recorte 9:16 del video original, con ancho/alto pares y zoom."""
    vw, vh = st.v_width, st.v_height
    zoom = max(1.0, min(2.0, float(getattr(st, "zoom", 1.0) or 1.0)))
    cw = f"trunc(min(iw,ih*{vw}/{vh})/{zoom:.4f}/2)*2"
    ch = f"trunc(min(ih,iw*{vh}/{vw})/{zoom:.4f}/2)*2"
    x = f"(iw-{cw})*{st.crop_t:.4f}"
    return f"crop=w='{cw}':h='{ch}':x='{x}':y='(ih-oh)/2'"


def build_filter(st, ass_file: Path | None, logo: Path | None = None) -> str:
    """Devuelve un filter_complex completo que produce [vout]."""
    parts: list[str] = []
    vw, vh = st.v_width, st.v_height
    zoom = max(1.0, min(2.0, float(getattr(st, "zoom", 1.0) or 1.0)))

    if st.reframe == "fit":
        fw, fh = int(vw * zoom), int(vh * zoom)
        # el fondo de color es una fuente infinita: el overlay debe cortar en
        # cuanto termina el video (shortest=1) o el render no acaba nunca.
        if getattr(st, "bg_mode", "blur") == "color":
            parts.append(
                f"color=c={_ff_color(getattr(st, 'bg_color', '#0b0b0e'))}:"
                f"s={vw}x{vh}:r={st.fps}[bgb]"
            )
            parts.append(
                f"[0:v]fps={st.fps},setpts=PTS-STARTPTS,"
                f"scale={fw}:{fh}:force_original_aspect_ratio=decrease,"
                f"pad={fw}:{fh}:(ow-iw)/2:(oh-ih)/2,"
                f"crop={vw}:{vh}:{(fw - vw) // 2}:{(fh - vh) // 2}[fgs]"
            )
        else:
            bw, bh = vw // 4, vh // 4
            parts.append(f"[0:v]fps={st.fps},setpts=PTS-STARTPTS,split=2[bg0][fg0]")
            parts.append(
                f"[bg0]scale={bw}:{bh}:force_original_aspect_ratio=increase,crop={bw}:{bh},"
                f"boxblur=6:2,eq=brightness=-0.08,scale={vw}:{vh},setsar=1[bgb]"
            )
            parts.append(
                f"[fg0]scale={fw}:{fh}:force_original_aspect_ratio=decrease,"
                f"pad={fw}:{fh}:(ow-iw)/2:(oh-ih)/2,"
                f"crop={vw}:{vh}:{(fw - vw) // 2}:{(fh - vh) // 2}[fgs]"
            )
        parts.append("[bgb][fgs]overlay=(W-w)/2:(H-h)/2:shortest=1[v0]")
    else:
        parts.append(
            f"[0:v]fps={st.fps},setpts=PTS-STARTPTS,{_crop_chain(st)},"
            f"scale={vw}:{vh}:flags=bicubic,"
            f"setsar=1[v0]"
        )

    effects: list[str] = [f"setsar=1,fps={st.fps}"] if st.reframe == "fit" else []

    if st.template == "scoreboard":
        bx = int(vw * 0.06)
        by = int(vh * 0.05)
        bw = int(vw * 0.88)
        bh = int(vh * 0.09)
        effects.append(
            f"drawbox=x={bx}:y={by}:w={bw}:h={bh}:color=black@0.35:t=fill"
        )
        effects.append(
            f"drawbox=x={bx}:y={by}:w={bw}:h={bh}:color=white@0.85:t=5"
        )

    if st.subtitles and ass_file is not None:
        effects.append(f"ass=filename='{media.ff_path(ass_file)}'")

    if st.template == "hook" and st.hook_text.strip():
        tf = _write_textfile(st.hook_text.strip())
        y = int(vh * 0.085) if st.hook_position == "top" else int(vh * 0.845)
        size = max(20, int(vh * float(getattr(st, "hook_size_pct", 5.8)) / 100))
        box = ""
        if getattr(st, "hook_box", True):
            box = f"box=1:boxcolor={_ff_color(getattr(st, 'hook_bg', '#000000'))}@0.55:boxborderw={max(10, size // 3)}:"
        effects.append(
            "drawtext=textfile='{}':font='{}':fontcolor={}:fontsize={}:"
            "borderw={}:bordercolor=black@0.9:{}"
            "x=(w-text_w)/2:y={}".format(
                media.ff_path(tf),
                st.sub_font,
                _ff_color(getattr(st, "hook_color", "#FFFFFF")),
                size,
                max(2, size // 12),
                box,
                y,
            )
        )

    current = "v0"
    for index, effect in enumerate(effects, start=1):
        nxt = f"v{index}"
        parts.append(f"[{current}]{effect}[{nxt}]")
        current = nxt

    if logo is not None and Path(logo).exists():
        logo_h = max(20, int(vh * float(getattr(st, "logo_size_pct", 10.0)) / 100))
        opacity = max(0.05, min(1.0, float(getattr(st, "logo_opacity", 1.0))))
        margin = int(vw * 0.033)
        parts.append(
            f"[1:v]scale=-1:{logo_h},format=rgba,colorchannelmixer=aa={opacity:.2f}[lg]"
        )
        parts.append(f"[{current}][lg]overlay=W-w-{margin}:{margin}[vout]")
    else:
        parts.append(f"[{current}]null[vout]")

    return ";".join(parts)


def render_clip(
    src,
    start: float,
    duration: float,
    out_path,
    st,
    words: list[dict],
    crop_t: float | None = None,
    progress=None,
    log=None,
) -> Path:
    out_path = Path(out_path)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    duration = max(0.1, float(duration))

    st = _with_crop(st, crop_t)

    ass_file = None
    if st.subtitles and words:
        ass_file = subs_mod.build_ass(words, start, st, out_path.with_suffix(".ass"))

    encoder = media.pick_encoder(st.encoder)
    logo = Path(st.brand_logo) if getattr(st, "brand_logo", "") else None
    has_logo = logo is not None and logo.exists()
    chain = build_filter(st, ass_file, logo if has_logo else None)

    inputs = ["-ss", f"{max(0.0, start):.3f}", "-t", f"{duration:.3f}", "-i", str(src)]
    if has_logo:
        inputs += ["-i", str(logo)]

    has_audio = True
    try:
        has_audio = bool(media.probe(src).get("has_audio"))
    except Exception:
        pass

    silence_index = None
    if not has_audio:
        silence_index = 1 + (1 if has_logo else 0)
        inputs += [
            "-f", "lavfi", "-t", f"{duration:.3f}", "-i", "anullsrc=r=48000:cl=stereo",
        ]

    cmd = [
        media.FFMPEG, "-hide_banner", "-loglevel", "error", "-nostats",
        *inputs,
        "-filter_complex", chain,
        "-map", "[vout]",
        # tope de duracion en la salida: ninguna fuente infinita puede colarse
        "-t", f"{duration:.3f}",
    ]

    if has_audio:
        cmd += ["-map", "0:a:0?", "-af", audio_filter(st), "-shortest", "-c:a", "aac",
                "-b:a", "192k", "-ar", "48000"]
    else:
        cmd += ["-map", f"{silence_index}:a:0", "-shortest", "-c:a", "aac",
                "-b:a", "128k", "-ar", "48000"]

    cmd += [
        *media.encoder_args(encoder, st.quality, st.fps),
        "-pix_fmt", "yuv420p",
        "-profile:v", "high",
        "-movflags", "+faststart",
        "-progress", "pipe:1",
        "-y", str(out_path),
    ]

    if log:
        log(f"[{out_path.name}] encoder={encoder} encuadre={st.reframe}")

    errfile = tempfile.TemporaryFile()
    proc = subprocess.Popen(
        cmd,
        stdout=subprocess.PIPE,
        stderr=errfile,
        creationflags=media.NO_WINDOW,
    )
    assert proc.stdout is not None
    total_us = max(1.0, duration * 1_000_000)
    for raw in proc.stdout:
        line = raw.decode("utf-8", "ignore").strip()
        if line.startswith("out_time_us=") and progress:
            try:
                done = float(line.split("=", 1)[1])
            except ValueError:
                continue
            progress(min(99, int(done / total_us * 100)), f"Renderizando {out_path.name}")
    proc.wait()
    if proc.returncode != 0:
        errfile.seek(0)
        detail = errfile.read().decode("utf-8", "ignore").strip()
        raise RuntimeError(detail[-3000:] or f"ffmpeg fallo ({proc.returncode})")
    errfile.close()

    # si sobra el .ass de trabajo no se borra: sirve para revisarlo/subirlo aparte
    if progress:
        progress(100, f"Listo: {out_path.name}")
    return out_path


def audio_filter(st) -> str:
    """Cadena de audio de salida (voz clara + loudnorm)."""
    chain = ["asetpts=PTS-STARTPTS"]
    if getattr(st, "voice_clear", True):
        chain.append("highpass=f=150")
        chain.append("lowpass=f=5000")
    chain.append("loudnorm=I=-16:TP=-1.5:LRA=11")
    return ",".join(chain)


def _with_crop(st, crop_t):
    """Copia ligera de los ajustes con la posicion de recorte resuelta."""
    if crop_t is None:
        return st
    clone = copy.copy(st)
    clone.crop_t = max(0.0, min(1.0, float(crop_t)))
    return clone
