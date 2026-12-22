"""Render de cortes verticales con las plantillas de Clipsito.

Aquí vive todo lo que toca ffmpeg: los cuatro diseños (fondo desenfocado,
recorte, gaming y deportes), los subtítulos ASS con karaoke, el título, el
gancho, la marca opcional, las miniaturas, el recorte previo del editor y los
proyectos para editar en otro programa.
"""
from __future__ import annotations

import json
import math
import os
import re
import shutil
import subprocess
import tempfile
import threading
import time
import zipfile
from pathlib import Path

from app import media

from . import config

OUT_W, OUT_H = 1080, 1920


# --------------------------------------------------------------------------- #
# Utilidades
# --------------------------------------------------------------------------- #
def _color(value: str, alpha: float | None = None) -> str:
    """#RRGGBB -> 0xRRGGBB (con alfa opcional para ffmpeg)."""
    raw = str(value or "").strip().lstrip("#")
    if len(raw) == 3:
        raw = "".join(c * 2 for c in raw)
    if len(raw) != 6 or not re.fullmatch(r"[0-9a-fA-F]{6}", raw):
        raw = "000000"
    out = f"0x{raw.upper()}"
    if alpha is not None:
        out += f"@{max(0.0, min(1.0, float(alpha))):.3f}"
    return out


def _ass_color(value: str, alpha: int = 0) -> str:
    raw = str(value or "").strip().lstrip("#")
    if len(raw) != 6:
        raw = "FFFFFF"
    r, g, b = raw[0:2], raw[2:4], raw[4:6]
    return f"&H{max(0, min(255, int(alpha))):02X}{b}{g}{r}".upper()


def _ass_time(seconds: float) -> str:
    seconds = max(0.0, float(seconds))
    h = int(seconds // 3600)
    m = int((seconds % 3600) // 60)
    s = seconds % 60
    return f"{h}:{m:02d}:{s:05.2f}"


def _text_file(text: str, name: str) -> Path:
    folder = config.CACHE
    folder.mkdir(parents=True, exist_ok=True)
    # nombre unico por hilo/proceso: dos cortes a la vez no se pisan el texto
    import threading

    unique = f"{os.getpid()}_{threading.get_ident()}"
    path = folder / f"txt_{name}_{unique}.txt"
    path.write_text(str(text or ""), encoding="utf-8")
    return path


def _font(tpl_font: str) -> str:
    return config.font_file(tpl_font) or config.font_file("Arial") or ""


def _num(value, default: float) -> float:
    try:
        return float(value)
    except (TypeError, ValueError):
        return default


def _clamp(value: float, low: float, high: float) -> float:
    return max(low, min(high, value))


def _crop_chain(zoom: float, crop_x: float, w: int, h: int) -> str:
    zoom = _clamp(zoom, 1.0, 3.0)
    crop_x = _clamp(crop_x, 0.0, 1.0)
    cw = f"trunc(min(iw,ih*{w}/{h})/{zoom:.4f}/2)*2"
    ch = f"trunc(min(ih,iw*{h}/{w})/{zoom:.4f}/2)*2"
    x = f"(iw-{cw})*{crop_x:.4f}"
    return (
        f"crop=w='{cw}':h='{ch}':x='{x}':y='(ih-oh)/2',"
        f"scale={w}:{h}:flags=bicubic,setsar=1"
    )


# --------------------------------------------------------------------------- #
# Subtítulos ASS
# --------------------------------------------------------------------------- #
def _group(words: list[dict], max_words: int) -> list[list[dict]]:
    lines: list[list[dict]] = []
    current: list[dict] = []
    for word in words:
        if current:
            gap = word["start"] - current[-1]["end"]
            span = word["end"] - current[0]["start"]
            if len(current) >= max_words or gap > 0.65 or span > 3.4:
                lines.append(current)
                current = []
        current.append(word)
    if current:
        lines.append(current)
    return lines


def build_ass(
    words: list[dict],
    clip_start: float,
    subs: dict,
    out_path: Path,
    width: int = OUT_W,
    height: int = OUT_H,
) -> Path | None:
    """ASS con karaoke por palabra y el estilo de la plantilla."""
    words = [w for w in words if w.get("word")]
    if not words:
        return None

    font = subs.get("font") or "Arial Black"
    size = max(18, int(_num(subs.get("size"), 84) * width / OUT_W))
    color = subs.get("color") or "#FFFFFF"
    hl = subs.get("hl") or "#FFE14D"
    oc = subs.get("oc") or "#000000"
    box = str(subs.get("bg") or "").strip()
    upper = bool(subs.get("upper", True))
    anim = (subs.get("anim") or "pop").lower()
    intro = (subs.get("intro") or "").lower()
    max_words = max(1, int(_num(subs.get("words"), 3)))
    y = _clamp(_num(subs.get("y"), 0.7), 0.05, 0.95)
    x = width // 2
    pos_y = int(height * y)
    anchor = 2  # abajo-centro

    border = 3 if box else 1
    outline = 10 if box else max(2, int(round(size / 12)))
    back = _ass_color(box, 0) if box else "&H96000000"
    primary = _ass_color(hl, 0)
    secondary = _ass_color(color, 0)

    header = f"""[Script Info]
ScriptType: v4.00+
PlayResX: {width}
PlayResY: {height}
WrapStyle: 2
ScaledBorderAndShadow: yes
YCbCr Matrix: TV.709

[V4+ Styles]
Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding
Style: Cap,{font},{size},{primary},{secondary},{_ass_color(oc, 0)},{back},-1,0,0,0,100,100,0,0,{border},{outline},1,{anchor},40,40,40,1

[Events]
Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text
"""

    events = []
    clip_end = clip_start
    windows = []
    for line in _group(words, max_words):
        start = line[0]["start"] - clip_start
        end = line[-1]["end"] - clip_start + 0.18
        if end <= 0:
            continue
        clip_end = max(clip_end, line[-1]["end"])
        windows.append([max(0.0, start), end, line])

    for index in range(len(windows) - 1):
        current, following = windows[index], windows[index + 1]
        current[1] = min(current[1], max(current[0] + 0.06, following[0]))

    for start, end, line in windows:
        parts: list[str] = []
        cursor = start
        for word in line:
            w_start = max(start, word["start"] - clip_start)
            gap = max(0.0, w_start - cursor)
            if gap > 0.02:
                parts.append(f"{{\\kf{int(round(gap * 100))}}}")
            dur = max(1, int(round((word["end"] - word["start"]) * 100)))
            text = (word["word"] or "").strip()
            if upper:
                text = text.upper()
            parts.append(f"{{\\kf{dur}}}{text} ")
            cursor = max(cursor, word["end"] - clip_start)
        body = "".join(parts).strip()

        tags = [f"\\an{anchor}", f"\\pos({x},{pos_y})"]
        if anim in ("pop", "bounce", "box"):
            tags.append(r"\fscx82\fscy82\t(0,110,\fscx100\fscy100)")
            if anim == "bounce":
                tags.append(r"\t(110,200,\fscx106\fscy106)\t(200,300,\fscx100\fscy100)")
        elif anim == "glow":
            tags.append(r"\blur6")
        if anim == "karaoke" and line:
            tags.append(r"\kf" + str(int(round((line[-1]["end"] - line[0]["start"]) * 100))))

        if intro == "pop":
            tags.insert(0, r"\fscx70\fscy70\t(0,120,\fscx100\fscy100)")
        elif intro == "zoom":
            tags.insert(0, r"\fscx145\fscy145\t(0,160,\fscx100\fscy100)")
        elif intro == "blur":
            tags.insert(0, r"\blur9\t(0,180,\blur0)")
        elif intro == "fade":
            tags.insert(0, r"\alpha&HFF&\t(0,160,\alpha&H00&)")
        elif intro == "slide":
            tags.insert(0, f"\\move({x},{pos_y + int(height * 0.08)},{x},{pos_y},0,170)")
        elif intro == "typewriter":
            tags.insert(0, r"\fad(90,60)")

        events.append(
            f"Dialogue: 0,{_ass_time(start)},{_ass_time(end)},Cap,,0,0,0,,"
            f"{{{''.join(tags)}}}{body}"
        )

    out_path = Path(out_path)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(header + "\n".join(events) + "\n", encoding="utf-8-sig")
    return out_path


# --------------------------------------------------------------------------- #
# Filtros de imagen
# --------------------------------------------------------------------------- #
class _Graph:
    def __init__(self) -> None:
        self.parts: list[str] = []
        self.inputs: list[str] = []
        self._images: list[Path] = []

    def add_image(self, path: Path) -> int:
        self.inputs += ["-loop", "1", "-framerate", "30", "-i", str(path)]
        self._images.append(path)
        return len(self._images)  # 0 es el vídeo; las imágenes empiezan en 1

    def add(self, text: str) -> None:
        self.parts.append(text)


def _base_fit(g: _Graph, tpl: dict, w: int, h: int, zoom: float) -> None:
    """Fondo (desenfocado, color o imagen) + vídeo encajado encima."""
    bg = tpl.get("bg") or {}
    kind = str(bg.get("kind") or "blur").lower()
    imagen = config.MARCA / str(bg.get("image")) if bg.get("image") else None
    if kind == "image" and imagen is not None and imagen.exists():
        g.add("[0:v]fps=30,setpts=PTS-STARTPTS[fg0]")
        index = g.add_image(imagen)
        g.add(
            f"[{index}:v]scale={w}:{h}:force_original_aspect_ratio=increase,"
            f"crop={w}:{h},boxblur=10:2,setsar=1,loop=loop=-1:size=1:start=0[bgb]"
        )
    elif kind == "color" or kind == "image":
        g.add("[0:v]fps=30,setpts=PTS-STARTPTS[fg0]")
        g.add(f"color=c={_color(bg.get('color') or '#111111')}:s={w}x{h}:r=30[bgb]")
    else:
        g.add("[0:v]fps=30,setpts=PTS-STARTPTS,split=2[bg0][fg0]")
        bw, bh = max(2, w // 4), max(2, h // 4)
        g.add(
            f"[bg0]scale={bw}:{bh}:force_original_aspect_ratio=increase,crop={bw}:{bh},"
            f"boxblur=6:2,eq=brightness=-0.08,scale={w}:{h},setsar=1[bgb]"
        )
    zoom = _clamp(zoom, 1.0, 3.0)
    zoom_fit = f",scale=iw*{zoom:.4f}:ih*{zoom:.4f}" if zoom > 1.0001 else ""
    g.add(
        f"[fg0]scale={w}:{h}:force_original_aspect_ratio=decrease"
        f"{zoom_fit},setsar=1[fgz]"
    )
    g.add(f"[bgb][fgz]overlay=(W-w)/2:(H-h)/2:shortest=1[base]")


def _base_crop(g: _Graph, tpl: dict, w: int, h: int, zoom: float) -> None:
    crop_x = _clamp(_num(tpl.get("crop_x"), 0.5), 0.0, 1.0)
    g.add(
        f"[0:v]fps=30,setpts=PTS-STARTPTS,{_crop_chain(zoom, crop_x, w, h)}[base]"
    )


def _base_gaming(g: _Graph, tpl: dict, w: int, h: int, zoom: float) -> None:
    crop_x = _clamp(_num(tpl.get("crop_x"), 0.5), 0.0, 1.0)
    cam = tpl.get("cam") or {}
    cx = _clamp(_num(cam.get("x"), 0.72), 0.0, 1.0)
    cy = _clamp(_num(cam.get("y"), 0.04), 0.0, 1.0)
    cw = _clamp(_num(cam.get("w"), 0.26), 0.05, 1.0)
    ch = _clamp(_num(cam.get("h"), 0.3), 0.05, 1.0)
    cam_h = int(h * _clamp(_num(tpl.get("cam_h"), 0.4), 0.15, 0.7))
    cam_h -= cam_h % 2
    cam_pos = str(tpl.get("cam_pos") or "top").strip().lower()
    cam_y = "H-h" if cam_pos in ("bottom", "abajo", "inferior", "down") else "0"
    g.add(f"[0:v]fps=30,setpts=PTS-STARTPTS,split=2[g0][g1]")
    g.add(f"[g0]{_crop_chain(zoom, crop_x, w, h)}[base0]")
    g.add(
        f"[g1]crop=w='iw*{cw:.4f}':h='ih*{ch:.4f}':x='iw*{cx:.4f}':y='ih*{cy:.4f}',"
        f"scale={w}:{cam_h}:force_original_aspect_ratio=increase,crop={w}:{cam_h},"
        f"drawbox=x=4:y=4:w=iw-8:h=ih-8:color=white@0.9:t=4,setsar=1[cam]"
    )
    g.add(f"[base0][cam]overlay=(W-w)/2:{cam_y}[base]")


def _base_sports(g: _Graph, tpl: dict, w: int, h: int, zoom: float) -> None:
    _base_fit(g, tpl, w, h, zoom)  # produce [base]
    score = tpl.get("score") or {}
    sx = _clamp(_num(score.get("x"), 0.02), 0.0, 1.0)
    sy = _clamp(_num(score.get("y"), 0.03), 0.0, 1.0)
    sw = _clamp(_num(score.get("w"), 0.3), 0.05, 1.0)
    sh = _clamp(_num(score.get("h"), 0.1), 0.03, 1.0)
    wide = int(w * _clamp(_num(tpl.get("score_w"), 0.85), 0.2, 1.0))
    wide -= wide % 2
    target_h = max(2, int(wide * (sh * 1920) / max(1.0, sw * 1080)))
    g.add(f"[base]split=2[s0][s1]")
    g.add(f"[s1]crop=w='iw*{sw:.4f}':h='ih*{sh:.4f}':x='iw*{sx:.4f}':y='ih*{sy:.4f}',"
          f"scale={wide}:{target_h},"
          f"drawbox=x=3:y=3:w=iw-6:h=ih-6:color=white@0.85:t=3,setsar=1[score]")
    g.add("[s0][score]overlay=(W-w)/2:H*0.03[base2]")


def _add_text(
    g: _Graph,
    current: str,
    text: str,
    font: str,
    size: int,
    color: str,
    x: str,
    y: str,
    *,
    box: str = "",
    border: int = 2,
    enable: str = "",
    tag: str = "t0",
) -> str:
    if not str(text or "").strip():
        return current
    path = _text_file(text, tag)
    fontfile = _font(font)
    args = [
        f"textfile='{media.ff_path(path)}'",
        f"fontsize={max(10, int(size))}",
        f"fontcolor={_color(color)}",
        f"borderw={max(0, int(border))}",
        "bordercolor=black@0.9",
        f"x={x}",
        f"y={y}",
    ]
    if fontfile:
        args.insert(1, f"fontfile='{media.ff_path(fontfile)}'")
    if box:
        args.append(f"box=1:boxcolor={_color(box)}@0.92:boxborderw={max(6, size // 3)}")
    if enable:
        args.append(f"enable='{enable}'")
    g.add(f"[{current}]drawtext={':'.join(args)}[dt_{tag}]")
    return f"dt_{tag}"


def _forbidden(path: Path) -> str:
    """Ruta relativa al proyecto con barras normales."""
    try:
        return str(path.relative_to(config.BASE)).replace("\\", "/")
    except ValueError:
        return str(path)


def build_graph(
    tpl: dict,
    words: list[dict],
    start: float,
    ass_file: Path | None,
    *,
    title: str = "",
    hook: str = "",
    channel: str = "",
    crop_t: float | None = None,
    w: int = OUT_W,
    h: int = OUT_H,
    sample: bool = False,
) -> tuple[list[str], str]:
    """Devuelve (argumentos de entrada, filter_complex) que produce [vout]."""
    g = _Graph()
    g.inputs += ["-i", "{SRC}"]  # el llamador sustituye la ruta; ver render()
    layout = str(tpl.get("layout") or "blur").lower()
    zoom = _clamp(_num(tpl.get("zoom"), 1.0), 1.0, 3.0)
    if crop_t is not None:
        tpl = dict(tpl)
        tpl["crop_x"] = _clamp(float(crop_t), 0.0, 1.0)

    if layout == "crop":
        _base_crop(g, tpl, w, h, zoom)
        current = "base"
    elif layout == "gaming":
        _base_gaming(g, tpl, w, h, zoom)
        current = "base"
    elif layout == "sports":
        _base_sports(g, tpl, w, h, zoom)
        current = "base2"
    else:
        _base_fit(g, tpl, w, h, zoom)
        current = "base"

    # Marco encima de todo (PNG con transparencia)
    bg = tpl.get("bg") or {}
    frame = str(bg.get("frame") or "")
    if frame:
        path = config.MARCA / frame
        if path.exists():
            index = g.add_image(path)
            g.add(f"[{index}:v]scale={w}:{h}:force_original_aspect_ratio=decrease,"
                  f"pad={w}:{h}:(ow-iw)/2:(oh-ih)/2:color=black@0,setsar=1,loop=loop=-1:size=1:start=0[frame]")
            g.add(f"[{current}][frame]overlay=0:0:shortest=1[fr]")
            current = "fr"

    # Título
    ti = tpl.get("title") or {}
    if ti.get("enabled", True):
        text = str(ti.get("text") or "").replace("{canal}", channel or "TU CANAL")
        text = text.replace("{titulo}", title or channel or "")
        if title and text in ("", "{canal}", "TU CANAL"):
            text = title
        size = max(18, int(_num(ti.get("size"), 78) * w / OUT_W))
        pos = str(ti.get("pos") or "top").lower()
        if pos == "bottom":
            y = f"h-text_h-{int(h * 0.10)}"
        elif pos == "center":
            y = f"(h-text_h)/2"
        else:
            y = str(int(h * 0.07))
        bgcol = str(ti.get("bg") or "").strip()
        box = "" if bgcol.lower() in ("", "none", "transparent") else bgcol
        current = _add_text(
            g, current, text, str(ti.get("font") or "Impact"), size,
            str(ti.get("color") or "#FFFFFF"), "(w-text_w)/2", y,
            box=box, border=max(2, size // 14), tag="title",
        )

    # Gancho de los primeros segundos
    fx = tpl.get("fx") or {}
    if fx.get("hook") and hook and not sample:
        secs = max(0.3, _num(fx.get("hook_secs"), 3.0))
        hsize = max(22, int(_num((tpl.get("subs") or {}).get("size"), 84) * w / OUT_W * 1.15))
        current = _add_text(
            g, current, hook, str((tpl.get("subs") or {}).get("font") or "Arial Black"),
            hsize, str(fx.get("hook_color") or "#FFFFFF"), "(w-text_w)/2",
            str(int(h * 0.22)), box=str(fx.get("hook_bg") or "#FF3B47"),
            border=max(2, hsize // 12), enable=f"lt(t,{secs:.2f})", tag="hook",
        )

    # Marca de agua (desactivada de fábrica)
    mk = tpl.get("mark") or {}
    if mk.get("enabled"):
        kind = str(mk.get("kind") or "text").lower()
        opacity = _clamp(_num(mk.get("opacity"), 0.7), 0.05, 1.0)
        size = max(14, int(_num(mk.get("size"), 0.035) * h))
        if kind == "logo" and mk.get("logo"):
            path = config.MARCA / str(mk.get("logo"))
            if path.exists():
                index = g.add_image(path)
                g.add(f"[{index}:v]scale=-2:{size},format=rgba,"
                      f"colorchannelmixer=aa={opacity:.2f},loop=loop=-1:size=1:start=0[logo]")
                pos = str(mk.get("pos") or "br")
                x = {"tl": "24", "tr": "W-w-24", "bl": "24", "br": "W-w-24",
                     "center": "(W-w)/2"}.get(pos, "W-w-24")
                y = {"tl": "24", "tr": "24", "bl": "H-h-24", "br": "H-h-24",
                     "center": "(H-h)/2"}.get(pos, "H-h-24")
                if mk.get("x") is not None and mk.get("y") is not None:
                    x = f"W*{_clamp(_num(mk.get('x'), 0.5), 0, 1):.3f}-w/2"
                    y = f"H*{_clamp(_num(mk.get('y'), 0.5), 0, 1):.3f}-h/2"
                g.add(f"[{current}][logo]overlay={x}:{y}:shortest=1[mk]")
                current = "mk"
        else:
            text = str(mk.get("text") or "")
            mode = str(mk.get("mode") or "fixed")
            col = f"{_color('#FFFFFF')}@{opacity:.2f}"
            if mode == "tile":
                count = max(1, min(24, int(_num(mk.get("count"), 6))))
                positions = []
                for i in range(count):
                    col_i = i % 3
                    row_i = i // 3
                    positions.append((col_i, row_i))
                for i, (ci, ri) in enumerate(positions):
                    current = _add_text(
                        g, current, text, "Arial Black", size, col,
                        f"w*{(ci + 0.5) / 3:.3f}-text_w/2",
                        f"h*{(ri + 0.5) / max(1, math.ceil(count / 3)):.3f}-text_h/2",
                        border=0, tag=f"mk{i}",
                    )
            else:
                pos = str(mk.get("pos") or "br")
                x = {"tl": "24", "tr": "w-text_w-24", "bl": "24",
                     "br": "w-text_w-24", "center": "(w-text_w)/2"}.get(pos, "w-text_w-24")
                y = {"tl": "24", "tr": "24", "bl": "h-text_h-24",
                     "br": "h-text_h-24", "center": "(h-text_h)/2"}.get(pos, "h-text_h-24")
                if mk.get("x") is not None and mk.get("y") is not None:
                    x = f"w*{_clamp(_num(mk.get('x'), 0.5), 0, 1):.3f}-text_w/2"
                    y = f"h*{_clamp(_num(mk.get('y'), 0.5), 0, 1):.3f}-text_h/2"
                enable = ""
                if str(mk.get("mode")) == "move":
                    every = max(1.0, _num(mk.get("every"), 4.0))
                    x = (f"mod(floor(t/{every:.2f})*{w // 3},w-text_w)")
                    enable = ""
                current = _add_text(
                    g, current, text, "Arial Black", size, col, x, y,
                    border=0, enable=enable, tag="mark",
                )

    # Subtítulos quemados
    if ass_file is not None and ass_file.exists():
        g.add(f"[{current}]ass=filename='{media.ff_path(ass_file)}'"
              f":fontsdir='{media.ff_path(config.fonts_dir())}'[sub]")
        current = "sub"

    g.add(f"[{current}]setsar=1,fps=30,format=yuv420p[vout]")
    return g.inputs, ";".join(g.parts)


# --------------------------------------------------------------------------- #
# Render
# --------------------------------------------------------------------------- #
def _encoder_choice() -> str:
    mode = "auto"
    try:
        from . import contexto

        mode = (contexto.ctx.almacen.ajustes.get("encoder") or "auto") if contexto.ctx.almacen else "auto"
    except Exception:
        mode = "auto"
    return media.pick_encoder(mode)


def _encoder_args(quality: int, fast: bool = False, encoder: str | None = None) -> list[str]:
    if fast:
        return ["-c:v", "libx264", "-preset", "ultrafast", "-crf", str(max(18, quality))]
    enc = encoder or _encoder_choice()
    return media.encoder_args(enc, quality)


def _run_ffmpeg(cmd: list[str], total: float | None, progress=None) -> bytes:
    err = tempfile.TemporaryFile()
    proc = subprocess.Popen(
        cmd, stdout=subprocess.PIPE, stderr=err,
        creationflags=getattr(media, "NO_WINDOW", 0),
    )
    out = b""
    estado = {"ultimo": time.time(), "matado": False}

    def vigilar() -> None:
        # Si ffmpeg se queda colgado (controlador gráfico, stream que no
        # termina…) el corte se quedaba «creando» para siempre. Si pasan
        # cuatro minutos sin progreso se mata y el corte pasa a error.
        while proc.poll() is None:
            time.sleep(5)
            if time.time() - estado["ultimo"] > 240:
                estado["matado"] = True
                try:
                    proc.kill()
                except OSError:
                    pass
                return

    threading.Thread(target=vigilar, daemon=True, name="vigilar-ffmpeg").start()
    assert proc.stdout is not None
    for raw in proc.stdout:
        estado["ultimo"] = time.time()
        line = raw.decode("utf-8", "ignore").strip()
        if total and progress and line.startswith("out_time_us="):
            try:
                done = float(line.split("=", 1)[1])
                progress(min(99, max(0, int(done / max(1.0, total * 1_000_000) * 100))))
            except ValueError:
                pass
        else:
            out += raw
    proc.wait()
    if estado["matado"]:
        err.close()
        raise RuntimeError(
            "El codificador de vídeo se quedó bloqueado más de 4 minutos. "
            "Se canceló para no dejar la app colgada: vuelve a intentarlo."
        )
    if proc.returncode != 0:
        err.seek(0)
        detail = err.read().decode("utf-8", "ignore").strip()
        raise RuntimeError(detail[-2500:] or f"ffmpeg falló ({proc.returncode})")
    err.close()
    return out


def _tam_salida(draft: bool) -> tuple[int, int]:
    """Tamaño real de salida. La vista rápida se monta ya a 540x960."""
    return (540, 960) if draft else (OUT_W, OUT_H)


def render_clip(
    src: Path,
    start: float,
    duration: float,
    out_path: Path,
    tpl: dict,
    words: list[dict],
    *,
    title: str = "",
    hook: str = "",
    channel: str = "",
    crop_t: float | None = None,
    quality: int = 23,
    progress=None,
    ass_path: Path | None = None,
    draft: bool = False,
    info: dict | None = None,
) -> Path:
    out_path = Path(out_path)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    duration = max(0.2, float(duration))
    start = max(0.0, float(start))
    ancho, alto = _tam_salida(draft)

    ass_file = None
    subs = tpl.get("subs") or {}
    if subs and words:
        # El .ass sigue en 1080x1920: libass lo escala solo al tamaño del
        # vídeo, así la vista rápida se ve igual que el corte final.
        ass_file = build_ass(
            words, start, subs,
            Path(ass_path) if ass_path else out_path.with_suffix(".ass"),
        )

    inputs, graph = build_graph(
        tpl, words, start, ass_file, title=title, hook=hook,
        channel=channel, crop_t=crop_t, w=ancho, h=alto,
    )
    inputs = [str(src) if item == "{SRC}" else item for item in inputs]

    sonda = {}
    try:
        sonda = media.probe(src)
    except Exception:
        pass
    has_audio = bool(sonda.get("has_audio", True))

    silence_index = None
    if not has_audio:
        silence_index = inputs.count("-i")
        inputs = [
            *inputs,
            "-f", "lavfi", "-t", f"{duration:.3f}", "-i", "anullsrc=r=48000:cl=stereo",
        ]

    def montar(video_args: list[str], hwdec: bool) -> list[str]:
        entradas = (["-hwaccel", "qsv"] if hwdec else []) + inputs
        cmd = [
            media.FFMPEG, "-hide_banner", "-loglevel", "error", "-nostats",
            "-ss", f"{start:.3f}", "-t", f"{duration:.3f}", *entradas,
            "-filter_complex", graph,
            "-map", "[vout]",
            "-t", f"{duration:.3f}",
        ]
        if has_audio:
            cmd += [
                "-map", "0:a:0?", "-af",
                "asetpts=PTS-STARTPTS,highpass=f=150,lowpass=f=5000,"
                "loudnorm=I=-16:TP=-1.5:LRA=11",
                "-shortest", "-c:a", "aac", "-b:a", "192k", "-ar", "48000",
            ]
        else:
            cmd += [
                "-map", f"{silence_index}:a:0", "-shortest",
                "-c:a", "aac", "-b:a", "128k", "-ar", "48000",
            ]
        return [
            *cmd, *video_args,
            "-pix_fmt", "yuv420p", "-profile:v", "high",
            "-movflags", "+faststart",
            "-progress", "pipe:1", "-y", str(out_path),
        ]

    encoder = _encoder_choice()
    quiere_hwdec = encoder == "h264_qsv" and os.environ.get("CLIPSITORD_HWDEC") == "1"
    if encoder == "libx264":
        intentos = [("libx264", False)]
    else:
        intentos = ([(encoder, True)] if quiere_hwdec else []) + [
            (encoder, False), (encoder, False), ("libx264", False),
        ]

    usado = info if info is not None else {}
    ultimo_error = ""
    for n, (enc, hwdec) in enumerate(intentos):
        try:
            _run_ffmpeg(montar(_encoder_args(quality, encoder=enc), hwdec), duration, progress)
            usado.update({"encoder": enc, "hwdec": hwdec, "fallback": enc != encoder})
            if ultimo_error:
                usado["error_hw"] = ultimo_error[-600:]
            return out_path
        except RuntimeError as exc:
            ultimo_error = str(exc)
            try:
                out_path.unlink(missing_ok=True)
            except OSError:
                pass
            if n == len(intentos) - 1:
                raise
    raise RuntimeError(ultimo_error or "ffmpeg falló")


def make_thumb(video: Path, out_path: Path, at: float = 0.6, width: int = 640) -> Path:
    out_path = Path(out_path)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    raw = media.frame_jpeg(video, at, width=width)
    out_path.write_bytes(raw)
    return out_path


def preview(
    tpl: dict,
    source: Path | None,
    at: float,
    words: list[dict],
    *,
    title: str = "",
    channel: str = "",
    video: bool = False,
    duration: float = 4.0,
    out_dir: Path | None = None,
) -> bytes:
    """Imagen (jpg) o animación (mp4) de la plantilla."""
    out_dir = Path(out_dir or config.CACHE)
    out_dir.mkdir(parents=True, exist_ok=True)

    fake = not words and bool((tpl.get("subs") or {}))
    if fake:
        base = at
        words = [
            {"start": base + 0.0, "end": base + 0.45, "word": "ASÍ"},
            {"start": base + 0.45, "end": base + 0.85, "word": "SE"},
            {"start": base + 0.85, "end": base + 1.30, "word": "VERÁ"},
            {"start": base + 1.35, "end": base + 1.90, "word": "TU"},
            {"start": base + 1.90, "end": base + 2.45, "word": "CORTE"},
        ]

    ass_file = None
    if (tpl.get("subs") or {}) and words:
        ass_file = build_ass(words, at, tpl.get("subs") or {}, out_dir / "preview.ass")

    w, h = (540, 960) if video else (720, 1280)
    inputs, graph = build_graph(
        tpl, words, at, ass_file, title=title, hook="",
        channel=channel, sample=True, w=w, h=h,
    )

    info = {}
    if source is not None:
        try:
            info = media.probe(source)
        except Exception:
            info = {}
    has_audio = bool(info.get("has_audio")) and video

    cmd = ["-hide_banner", "-loglevel", "error", "-nostats"]
    pairs = [inputs[i:i + 2] for i in range(0, len(inputs), 2)]
    n_images = max(0, len(pairs) - 1)
    rest: list[str] = []
    for flag, value in pairs:
        if value == "{SRC}":
            continue
        rest += [flag, value]

    if source is not None:
        cmd += ["-ss", f"{max(0.0, at):.3f}", "-t", f"{duration:.3f}",
                "-i", str(source)]
    else:
        cmd += ["-f", "lavfi", "-t", f"{duration:.3f}", "-i",
                "color=c=#1b1b21:s=1280x720:r=30"]
    cmd += rest
    audio_index = 1 + n_images

    if not video:
        cmd += ["-filter_complex", graph, "-map", "[vout]", "-frames:v", "1"]
        if has_audio:
            cmd += ["-an"]
        cmd += ["-f", "image2pipe", "-vcodec", "mjpeg", "-"]
    else:
        if not has_audio:
            cmd += ["-f", "lavfi", "-t", f"{duration:.3f}", "-i", "anullsrc=r=48000:cl=stereo"]
        cmd += ["-filter_complex", graph, "-map", "[vout]"]
        if has_audio:
            cmd += ["-map", "0:a:0?", "-c:a", "aac", "-b:a", "128k", "-shortest"]
        else:
            cmd += ["-map", f"{audio_index}:a:0", "-shortest", "-c:a", "aac"]
        cmd += [
            *_encoder_args(23, fast=True), "-pix_fmt", "yuv420p",
            "-movflags", "+faststart", "-t", f"{duration:.3f}",
            "-f", "mp4", "-movflags", "frag_keyframe+empty_moov", "-",
        ]
    return media.run(cmd)


# --------------------------------------------------------------------------- #
# Recorte previo (editor)
# --------------------------------------------------------------------------- #
def trim_window(session_dir: Path, clip: dict, src: Path, base: float = 0.0) -> tuple[Path, float, float]:
    """Corta [a-pad, b+pad] del fuente a un mp4 pequeño para el editor.

    ``base`` es el segundo del vídeo original en el que empieza ``src`` (para
    los VOD, que se descargan por tramos). Devuelve tiempos absolutos.
    """
    info = media.probe(src)
    duration = float(info.get("duration") or 0.0)
    pad = 20.0
    local_a = float(clip.get("a") or 0.0) - base
    local_b = float(clip.get("b") or 0.0) - base
    w0 = max(0.0, local_a - pad)
    w1 = min(duration or local_b + pad, local_b + pad)
    if w1 <= w0:
        w1 = w0 + max(5.0, float(clip.get("dur") or 15.0))
    out = Path(session_dir) / f"trim_{clip['id']}_{int(round(base))}.mp4"
    if not out.exists() or out.stat().st_size == 0:
        cmd = [
            "-hide_banner", "-loglevel", "error", "-nostats",
            "-ss", f"{w0:.3f}", "-t", f"{w1 - w0:.3f}", "-i", str(src),
            "-vf", "scale=-2:720,setsar=1",
            *media.encoder_args("libx264", 26),
            "-c:a", "aac", "-b:a", "128k", "-movflags", "+faststart",
            "-y", str(out),
        ]
        media.run(cmd)
    return out, base + w0, base + w1


def audio_levels(src: Path, w0: float, w1: float, step: float = 0.5,
                 offset: float = 0.0) -> tuple[list, float]:
    """Niveles [[t, db], ...] para dibujar la onda del editor."""
    from app import media as m

    try:
        pcm = m.extract_pcm(src, w0, max(0.5, w1 - w0), sr=16000)
    except Exception:
        return [], step
    import numpy as np

    n = max(1, int(16000 * step))
    if len(pcm) == 0:
        return [], step
    # Bloques completos en numpy; el último trozo se calcula aparte para no
    # alargar el array con ceros.
    bloques = len(pcm) // n
    medias = []
    if bloques:
        fr = np.asarray(pcm[: bloques * n], dtype=np.float32).reshape(bloques, n)
        medias.append(np.einsum("ij,ij->i", fr, fr) / n)
    resto = np.asarray(pcm[bloques * n:], dtype=np.float32)
    if len(resto):
        medias.append(np.asarray([float(np.mean(resto * resto))], dtype=np.float32))
    rms = np.sqrt(np.concatenate(medias)) + 1e-9
    niveles = np.clip(20.0 * np.log10(rms), -90.0, 0.0)
    out = [
        [round(offset + w0 + i / 16000.0, 2), round(float(db), 1)]
        for i, db in enumerate(niveles)
    ]
    return out, step


# --------------------------------------------------------------------------- #
# Proyectos y resumen
# --------------------------------------------------------------------------- #
def project_zip(session, clip: dict, src: Path, tpl: dict) -> Path:
    """ZIP con el corte, los subtítulos y la plantilla para editarlo fuera."""
    from app import transcribe

    cid = clip["id"]
    out = Path(session.dir) / f"proyecto_{cid}.zip"
    tmp = out.with_suffix(".zip.part")
    clip_file = session.clip_path(clip)
    ass = Path(session.dir) / f"{cid}.ass"
    transcript = session.transcripcion() or {}
    text = transcribe.plain_text(transcript, clip.get("a", 0), clip.get("b", 0))
    readme = (
        "Proyecto de Clipsito\r\n"
        "=======================\r\n\r\n"
        f"Corte: {clip.get('name','')}\r\n"
        f"Canal: {session.datos.get('channel','')}\r\n"
        f"Título: {clip.get('title','')}\r\n"
        f"Duración: {clip.get('dur',0):.1f} s\r\n\r\n"
        "Archivos:\r\n"
        "  corte.mp4    vídeo vertical con subtítulos y diseño\r\n"
        "  corte.ass    subtítulos (se pueden cambiar y volver a quemar)\r\n"
        "  texto.txt    lo que se dice en el corte\r\n"
        "  plantilla.json  diseño usado (colores, fuentes, posiciones)\r\n"
    )
    with zipfile.ZipFile(tmp, "w", zipfile.ZIP_DEFLATED) as z:
        if clip_file and clip_file.exists():
            z.write(clip_file, "corte.mp4")
        if ass.exists():
            z.write(ass, "corte.ass")
        z.writestr("texto.txt", text)
        z.writestr("plantilla.json", json.dumps(tpl, indent=2, ensure_ascii=False))
        z.writestr("LEEME.txt", readme)
    # Se renombra al final: si la web lo pide mientras se crea, no recibe un
    # ZIP a medias (0 bytes) como pasaba antes.
    tmp.replace(out)
    return out
