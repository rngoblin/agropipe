#!/usr/bin/env python3
"""Расшифровка голосовых комментариев. Локально, faster-whisper, модель medium.

    python transcribe.py cases/nut_saratov

Ищет все *.mp3 и *.ogg в папке кейса и во вложенных подпапках (voice.mp3
в корне, произвольные имена в cases/<id>/voice/ и т.п.) – имя файла и
структура папок не имеют значения. На каждый найденный аудиофайл пишет
.txt рядом с ним, с тем же именем.

Второй и третий аргумент – явные пути к одному аудио и выходному .txt,
это нужно для проверки на конкретном файле, в обычном прогоне не используется.
"""
import os
import sys
from functools import lru_cache
from importlib.metadata import version
from pathlib import Path

from audio_safety import probe_audio
from state_atomicity import atomic_write_text, sha256_file

MODEL = "medium"
LANGUAGE = "ru"
EXTS = (".mp3", ".ogg")


def _local_model_path() -> Path:
    from faster_whisper.utils import download_model

    # Resolve existing cache only. Autonomous processing must never download.
    return Path(download_model(MODEL, local_files_only=True))


@lru_cache(maxsize=4)
def _model_hashes(fingerprint: tuple) -> dict[str, str]:
    return {Path(path).name: sha256_file(Path(path)) for path, _, _ in fingerprint}


def transcriber_identity() -> dict:
    root = _local_model_path()
    files = sorted(path for path in root.iterdir() if path.is_file())
    if not (root / "model.bin").is_file() or not (root / "tokenizer.json").is_file():
        raise RuntimeError("local transcription model files are incomplete")
    fingerprint = tuple((str(path), path.stat().st_size, path.stat().st_mtime_ns) for path in files)
    return {
        "engine": "faster-whisper", "engine_version": version("faster-whisper"),
        "runtime_version": version("ctranslate2"), "model": MODEL,
        "model_revision": root.name, "model_files_sha256": _model_hashes(fingerprint),
        "adapter_version": "local-whisper/v1", "language": LANGUAGE,
        "device": "cpu", "compute_type": "int8", "vad_filter": True,
    }


def find_audio(case_dir: Path) -> list[Path]:
    files = sorted(p for p in case_dir.rglob("*") if p.suffix.lower() in EXTS)
    if not files:
        raise SystemExit(f"нет ни одного .mp3 или .ogg в {case_dir}")
    return files


def speech_segments(audio_path: Path, *, model_path: Path | None = None,
                    cpu_threads: int | None = None, initial_prompt: str | None = None):
    from faster_whisper import WhisperModel

    probe_audio(audio_path)

    # Keep one host thread free for the VAD runtime.
    model = WhisperModel(str(model_path if model_path is not None else _local_model_path()),
                          device="cpu", compute_type="int8",
                          cpu_threads=cpu_threads if cpu_threads is not None else max(1, (os.cpu_count() or 2) - 1),
                          local_files_only=True)
    options = {"language": LANGUAGE, "vad_filter": True}
    if initial_prompt is not None:
        options["initial_prompt"] = initial_prompt
    segments, _ = model.transcribe(str(audio_path), **options)
    return list(segments)


def transcribe(audio_path: Path, *, model_path: Path | None = None, cpu_threads: int | None = None) -> str:
    segments = speech_segments(audio_path, model_path=model_path, cpu_threads=cpu_threads)
    return " ".join(seg.text.strip() for seg in segments).strip()


if __name__ == "__main__":
    if len(sys.argv) < 2:
        sys.exit("python transcribe.py <папка кейса> [аудио] [выход.txt]")
    case_dir_ = Path(sys.argv[1])

    if len(sys.argv) > 2:
        pairs = [(Path(sys.argv[2]), Path(sys.argv[3]) if len(sys.argv) > 3
                  else Path(sys.argv[2]).with_suffix(".txt"))]
    else:
        pairs = [(p, p.with_suffix(".txt")) for p in find_audio(case_dir_)]

    for audio_path_, out_path_ in pairs:
        text = transcribe(audio_path_)
        atomic_write_text(out_path_, text + "\n")
        print(f"OK -> {out_path_}")
