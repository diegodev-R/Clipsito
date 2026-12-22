"""Descarga el modelo Whisper small si todavia no existe en el proyecto."""
from __future__ import annotations

from pathlib import Path

from huggingface_hub import snapshot_download

BASE = Path(__file__).resolve().parent.parent
DESTINO = BASE / "modelos" / "whisper-small"
ARCHIVOS = ["config.json", "model.bin", "tokenizer.json", "vocabulary.txt"]


def main() -> None:
    if (DESTINO / "model.bin").exists() or (DESTINO / "model.safetensors").exists():
        print("El modelo de voz ya esta descargado.")
        return

    print("Descargando modelo Whisper small (aprox. 484 MB)...")
    DESTINO.mkdir(parents=True, exist_ok=True)
    snapshot_download(
        repo_id="Systran/faster-whisper-small",
        local_dir=str(DESTINO),
        allow_patterns=ARCHIVOS,
    )
    (DESTINO / ".completo").write_text("ok", encoding="utf-8")
    print("Modelo descargado en modelos/whisper-small")


if __name__ == "__main__":
    main()
