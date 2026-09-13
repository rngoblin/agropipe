#!/usr/bin/env python3
"""Ужимает кадры кейса по длинной стороне до 1120 px.

Кросс-платформенная замена `sips -Z 1120` (RUNBOOK, шаг 0) – sips есть
только на macOS, на сервере его нет.

TASK_exif_extract.md, п.1: EXIF теперь вычищается полностью и безусловно –
раньше он переживал ужимание (`img.save(path, exif=exif)`), из-за чего
`geo.py` мог найти координаты прямо в `photos/`, но это единственная
копия персональных геоданных, которая никуда не должна доезжать дальше
первого сервера. Извлечение нужного (exif_extract.py) происходит раньше,
из необработанных байт, до вызова этой функции – после неё читать уже
нечего, и так и должно быть."""
import sys
from io import BytesIO
from pathlib import Path

from PIL import Image, ImageOps

import exif_extract
from state_atomicity import atomic_write_bytes

MAX_SIDE = 1120
EXTS = (".jpg", ".jpeg", ".png", ".webp")


def resize_one(path: Path) -> bool:
    """Ужимает файл на месте и вычищает EXIF безусловно – даже если кадр
    уже укладывается в MAX_SIDE и геометрия не меняется, метаданные всё
    равно счищаются пересохранением. Возвращает True, если поменялась
    геометрия (для CLI-вывода ниже); чистка EXIF в возврат не входит –
    вызывающему коду в intake.py она не нужна, там своя проверка "был ли
    EXIF" по возврату exif_extract.read_one()."""
    with Image.open(path) as source:
        resized = max(source.size) > MAX_SIDE
        img = ImageOps.exif_transpose(source).copy()
        img.info.clear()
        if resized:
            img.thumbnail((MAX_SIDE, MAX_SIDE), Image.LANCZOS)
        output = BytesIO()
        image_format = source.format or {
            ".jpg": "JPEG", ".jpeg": "JPEG", ".png": "PNG", ".webp": "WEBP",
        }.get(path.suffix.lower())
        if image_format is None:
            raise ValueError(f"неизвестный формат изображения: {path}")
        img.save(output, format=image_format)  # без exif= – метаданные не публикуются
        atomic_write_bytes(path, output.getvalue())
    return resized


if __name__ == "__main__":
    if len(sys.argv) != 2:
        sys.exit("python resize_photos.py <папка с кадрами>")
    folder = Path(sys.argv[1])
    # TASK_exif_extract.md: этот CLI – путь для кейсов, собранных вручную,
    # не через бота (intake.py извлекает EXIF сам, до своего собственного
    # вызова resize_one – см. docstring модуля). Без этого извлечения здесь
    # ручная сборка молча теряла бы EXIF без единого следа, ровно то, от
    # чего вся задача.
    new_entries: dict = {}
    for p in sorted(folder.iterdir()):
        if p.suffix.lower() in EXTS:
            extracted = exif_extract.read_one(p)
            new_entries[p.name] = extracted
            if extracted["date"] is None and extracted["lat"] is None:
                print(f"! кадр {p.name}: EXIF пуст или нечитаем")
            changed = resize_one(p)
            print(f"{'ужат' if changed else 'без изменений'} -> {p.name}")
    if new_entries:
        exif_extract.update_case_file(folder.parent, new_entries)
