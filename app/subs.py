"""Generacion de subtitulos ASS con karaoke por palabra."""
from __future__ import annotations

from pathlib import Path


def _ass_color(hex_color: str) -> str:
    h = hex_color.lstrip("#")
    if len(h) != 6:
        h = "FFFFFF"
    r, g, b = h[0:2], h[2:4], h[4:6]
    return f"&H00{b}{g}{r}".upper()


def _ass_time(seconds: float) -> str:
    seconds = max(0.0, seconds)
    h = int(seconds // 3600)
    m = int((seconds % 3600) // 60)
    s = seconds % 60
    return f"{h}:{m:02d}:{s:05.2f}"


def _group_lines(words: list[dict], max_words: int, max_span: float = 3.2) -> list[list[dict]]:
    lines: list[list[dict]] = []
    current: list[dict] = []
    for word in words:
        if current:
            gap = word["start"] - current[-1]["end"]
            span = word["end"] - current[0]["start"]
            if len(current) >= max_words or gap > 0.65 or span > max_span:
                lines.append(current)
                current = []
        current.append(word)
    if current:
        lines.append(current)
    return lines


def build_ass(words: list[dict], clip_start: float, st, out_path: Path) -> Path:
    width, height = st.v_width, st.v_height
    font_size = max(24, int(height * st.sub_size_pct / 100.0))
    primary = _ass_color(st.sub_hl)      # color de la palabra ya pronunciada
    secondary = _ass_color(st.sub_color)  # color base
    x = width // 2
    if st.sub_position == "top":
        anchor, y = 8, int(height * 0.11)
    elif st.sub_position == "center":
        anchor, y = 5, height // 2
    else:
        anchor, y = 2, int(height * 0.80)

    boxed = bool(getattr(st, "sub_box", False))
    border_style = 3 if boxed else 1
    outline = max(0, int(st.sub_outline)) * (2 if boxed else 1)
    back = "&H78000000" if boxed else "&H96000000"

    header = f"""[Script Info]
ScriptType: v4.00+
PlayResX: {width}
PlayResY: {height}
WrapStyle: 2
ScaledBorderAndShadow: yes

[V4+ Styles]
Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding
Style: Cap,{st.sub_font},{font_size},{primary},{secondary},&H00000000,{back},-1,0,0,0,100,100,0,0,{border_style},{outline},1,{anchor},40,40,40,1

[Events]
Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text
"""

    anim = ""
    kind = getattr(st, "sub_anim", "none")
    if kind == "pop":
        anim = r"{\fscx80\fscy80\t(0,110,\fscx100\fscy100)}"
    elif kind == "bounce":
        anim = r"{\fscx112\fscy112\t(0,90,\fscx100\fscy100)\t(90,190,\fscx104\fscy104)\t(190,280,\fscx100\fscy100)}"

    uppercase = bool(getattr(st, "sub_uppercase", False))
    clip_end = clip_start
    lines = _group_lines(words, max(1, st.sub_max_words))
    windows: list[list] = []
    for line in lines:
        start = line[0]["start"] - clip_start
        end = line[-1]["end"] - clip_start + 0.18
        if end <= 0:
            continue
        clip_end = max(clip_end, line[-1]["end"])
        windows.append([max(0.0, start), end, line])

    # dos frases nunca se pisan en pantalla: la anterior se corta al empezar la siguiente
    for index in range(len(windows) - 1):
        current, following = windows[index], windows[index + 1]
        current[1] = min(current[1], max(current[0] + 0.06, following[0]))

    events = []
    for start, end, line in windows:
        parts = []
        cursor = start
        for word in line:
            w_start = max(start, word["start"] - clip_start)
            gap = max(0.0, w_start - cursor)
            if gap > 0.02:
                parts.append(f"{{\\kf{int(round(gap * 100))}}}")
            dur_cs = max(1, int(round((word["end"] - word["start"]) * 100)))
            text = word["word"].upper() if uppercase else word["word"]
            parts.append(f"{{\\kf{dur_cs}}}{text} ")
            cursor = max(cursor, word["end"] - clip_start)
        text = "".join(parts).strip()
        pos = f"{{\\an{anchor}\\pos({x},{y})}}{anim}"
        events.append(f"Dialogue: 0,{_ass_time(start)},{_ass_time(end)},Cap,,0,0,0,,{pos}{text}")

    out_path = Path(out_path)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(header + "\n".join(events) + "\n", encoding="utf-8-sig")
    return out_path
