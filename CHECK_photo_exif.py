#!/usr/bin/env python3
"""Кадр с EXIF в cases/ – красный. Не докстринг, а проверка.

    python CHECK_photo_exif.py [cases/<id> ...]

Без аргументов проверяет все cases/*/photos/. TASK_exif_extract.md:
resize_photos.resize_one обязан вычищать EXIF безусловно из любого кадра,
сохранённого в cases/ – до этой задачи собственный докстринг resize_one
утверждал обратное, и утверждение оказалось неправдой (найдено 05.09.2026,
ретроспективный аудит показал: каждый кадр в cases/ на тот момент нёс
EXIF нетронутым). Утверждение «метаданные вычищены» больше не должно
держаться на слове – эта проверка ловит нарушение фактом, не текстом.

Код возврата 0 – ни одного кадра с EXIF. 1 – хотя бы один, список к
каждому и общий счётчик.
"""
import sys
from pathlib import Path

from PIL import Image

HERE = Path(__file__).resolve().parent
EXTS = (".jpg", ".jpeg", ".png", ".webp")


def check_photos_dir(photos_dir: Path) -> list[str]:
    bad = []
    if not photos_dir.is_dir():
        return bad
    for p in sorted(photos_dir.iterdir()):
        if p.suffix.lower() not in EXTS:
            continue
        try:
            has_exif = bool(len(Image.open(p).getexif()))
        except Exception as e:
            bad.append(f"{p}: не удалось открыть как изображение ({e})")
            continue
        if has_exif:
            bad.append(f"{p}: EXIF не вычищен")
    return bad


if __name__ == "__main__":
    if len(sys.argv) > 1:
        targets = [Path(a) for a in sys.argv[1:]]
    else:
        cases_dir = HERE / "cases"
        targets = sorted(p for p in cases_dir.glob("*") if p.is_dir()) if cases_dir.is_dir() else []

    bad_all: list[str] = []
    checked_dirs = 0
    for t in targets:
        photos_dir = t / "photos" if t.name != "photos" else t
        if photos_dir.is_dir():
            checked_dirs += 1
        bad_all += check_photos_dir(photos_dir)

    if bad_all:
        for b in bad_all:
            print(f"FAIL  {b}")
        print(f"--- {len(bad_all)} кадр(ов) с EXIF из {checked_dirs} проверенных папок photos/ ---")
        sys.exit(1)
    print(f"OK: EXIF не найден ни в одном кадре ({checked_dirs} папок photos/ проверено)")
