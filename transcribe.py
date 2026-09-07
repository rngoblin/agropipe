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
from pathlib import Path

from audio_safety import probe_audio
from state_atomicity import atomic_write_text

MODEL = "medium"
LANGUAGE = "ru"
EXTS = (".mp3", ".ogg")


def find_audio(case_dir: Path) -> list[Path]:
    files = sorted(p for p in case_dir.rglob("*") if p.suffix.lower() in EXTS)
    if not files:
        raise SystemExit(f"нет ни одного .mp3 или .ogg в {case_dir}")
    return files


def transcribe(audio_path: Path) -> str:
    from faster_whisper import WhisperModel

    probe_audio(audio_path)

    # ровно os.cpu_count() потоков конфликтует с отдельным пулом onnxruntime
    # для vad_filter и роняет процесс с recursive_mutex lock failed при выходе,
    # проверено на реальном файле – один поток в запасе убирает краш.
    model = WhisperModel(MODEL, device="cpu", compute_type="int8",
                          cpu_threads=max(1, os.cpu_count() - 1))
    segments, _ = model.transcribe(str(audio_path), language=LANGUAGE, vad_filter=True)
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
