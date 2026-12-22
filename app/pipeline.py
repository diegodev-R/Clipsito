"""Pipeline compartido: analizar un video y exportar sus clips.

Lo usan tanto la ventana principal como la grabacion automatica de directos,
asi el comportamiento es identico en los dos caminos.
"""
from __future__ import annotations

from pathlib import Path

from . import audio_events, media, moments, reframe, render, transcribe


def analyze(path, st, progress=None, log=None, cancel=None) -> dict:
    """Decodifica audio, transcribe, pasa YAMNet y elige los momentos."""
    def report(pct: int, message: str):
        if progress:
            progress(max(0, min(100, pct)), message)

    report(2, "Decodificando audio…")
    pcm = media.extract_pcm(path)
    if len(pcm) == 0:
        raise RuntimeError("No se pudo leer el audio del archivo")
    info = media.probe(path)

    report(6, "Transcribiendo con Whisper…")
    transcript = transcribe.transcribe(
        path,
        st.whisper_model,
        st.language,
        progress=lambda p, m: report(6 + int(p * 0.6), m),
        cancel=cancel,
        pcm=pcm,
    )

    events = None
    if getattr(st, "use_sound_ai", True):
        onnx = getattr(st, "sound_model", "") or ""
        if not (onnx and Path(onnx).exists()):
            onnx = audio_events.find_model()[0]
        if onnx and Path(onnx).exists():
            report(70, "Analizando sonidos con YAMNet…")
            events = audio_events.score_windows(
                pcm,
                onnx,
                window=moments.WINDOW,
                progress=lambda p, m: report(70 + int(p * 0.2), m),
                cancel=cancel,
            )
            if log:
                log(f"YAMNet: {len(events[0])} ventanas analizadas")
        elif log:
            log("YAMNet no encontrado: se usan solo energia y voz")

    report(92, "Buscando los mejores momentos…")
    found = moments.detect_moments(
        pcm,
        16000,
        transcript,
        count=st.clips_per_video,
        min_len=st.clip_min,
        max_len=st.clip_max,
        aggressiveness=st.aggressiveness,
        total_duration=info["duration"],
        events=events,
    )
    wave = moments.waveform(pcm, 16000, 800)
    report(100, "Analisis listo")
    return {
        "transcript": transcript,
        "moments": found,
        "waveform": wave,
        "info": info,
        "events": events,
    }


def export_clips(
    src,
    st,
    transcript: dict,
    found: list[dict],
    progress=None,
    log=None,
    cancel=None,
    out_dir=None,
) -> dict:
    """Renderiza un MP4 vertical por momento."""
    def report(pct: int, message: str):
        if progress:
            progress(max(0, min(100, pct)), message)

    total = max(1, len(found))
    src = str(src)
    out_dir = Path(out_dir) if out_dir else Path(st.output_dir) / Path(src).stem
    out_dir.mkdir(parents=True, exist_ok=True)
    saved: list[str] = []

    for index, moment in enumerate(found):
        if cancel and cancel():
            break

        crop_t = 0.5
        if st.reframe == "manual":
            crop_t = st.manual_x
        elif st.reframe == "faces":
            report(int(index / total * 100), f"Detectando caras {index + 1}/{total}…")
            crop_t, faces = reframe.crop_position(
                src, moment["start"], moment["duration"], st.face_model
            )
            if log:
                log(f"Clip {index + 1}: {faces} caras · recorte x={crop_t:.2f}")

        words = transcribe.words_between(transcript, moment["start"], moment["end"])
        name = f"{Path(src).stem}_{index + 1:02d}_{int(moment['start'])}s.mp4"
        out_path = out_dir / name

        render.render_clip(
            src,
            moment["start"],
            moment["duration"],
            out_path,
            st,
            words,
            crop_t=crop_t,
            progress=lambda p, m, i=index: report(int((i * 100 + p) / total), m),
            log=log,
        )
        saved.append(str(out_path))
        report(int((index + 1) / total * 100), f"{index + 1}/{total} clips")

    return {"out_dir": str(out_dir), "files": saved}


def analyze_and_export(path, st, progress=None, log=None, cancel=None) -> dict:
    """Atajo para el modo automatico de directos."""
    result = analyze(path, st, progress=progress, log=log, cancel=cancel)
    export = export_clips(
        path, st, result["transcript"], result["moments"],
        progress=progress, log=log, cancel=cancel,
    )
    export["moments"] = result["moments"]
    export["info"] = result["info"]
    return export
