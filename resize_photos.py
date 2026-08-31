#!/usr/bin/env python3
"""Ужимает кадры кейса по длинной стороне до 1120 px.

Кросс-платформенная замена `sips -Z 1120` (RUNBOOK, шаг 0) – sips есть
только на macOS, на сервере его нет. EXIF сохраняется как есть: если он
был в присланном кадре, он остаётся и после ужимания (geo.py читает GPS
из EXIF на следующем шаге).

    python resize_photos.py cases/<id>/photos
"""
import sys
from pathlib import Path

from PIL import Image

MAX_SIDE = 1120
EXTS = (".jpg", ".jpeg", ".png", ".webp")


def resize_one(path: Path) -> bool:
    """Ужимает файл на месте. Возвращает True, если что-то поменялось."""
    img = Image.open(path)
    if max(img.size) <= MAX_SIDE:
        return False
    exif = img.info.get("exif")
    img.thumbnail((MAX_SIDE, MAX_SIDE), Image.LANCZOS)
    img.save(path, exif=exif) if exif else img.save(path)
    return True


if __name__ == "__main__":
    if len(sys.argv) != 2:
        sys.exit("python resize_photos.py <папка с кадрами>")
    folder = Path(sys.argv[1])
    for p in sorted(folder.iterdir()):
        if p.suffix.lower() in EXTS:
            changed = resize_one(p)
            print(f"{'ужат' if changed else 'без изменений'} -> {p.name}")
