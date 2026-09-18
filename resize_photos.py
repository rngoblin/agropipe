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


def normalize_working_frame(path: Path) -> Path:
    """Рабочий кадр кейса – всегда JPEG с расширением `.jpg`, каким бы ни был
    присланный формат. Возвращает путь итогового файла (для не-JPEG он новый:
    расширение меняется, исходный файл удаляется).

    Найдено кейсом 2026-09-18_001: MAX прислал `image/webp`, приём сохранял
    `001.webp`, а контракт извлечения (`artifact_contracts.CanonicalFrameFilename`)
    принимает только `.jpg` – кейс встал уже после оплаченного ответа модели.
    Там же вторая сторона: границе и адаптеру провайдера кадр объявлялся как
    `image/jpeg` независимо от содержимого. Неизменяемый исходник в
    `original_media/` остаётся в присланном формате, меняется только рабочая копия.

    EXIF вычищается тем же способом, что в resize_one, и по той же причине:
    нужное уже извлечено раньше (exif_extract), дальше метаданным хода нет."""
    target = path.with_suffix(".jpg")
    if target != path and target.exists():
        raise ValueError(f"рабочий кадр уже существует: {target}")
    with Image.open(path) as source:
        image_format = source.format or {
            ".jpg": "JPEG", ".jpeg": "JPEG", ".png": "PNG", ".webp": "WEBP",
        }.get(path.suffix.lower())
        if image_format is None:
            raise ValueError(f"неизвестный формат изображения: {path}")
        if image_format == "JPEG" and target == path:
            resize_one(path)
            return path
        img = ImageOps.exif_transpose(source).copy()
        img.info.clear()
        if max(source.size) > MAX_SIDE:
            img.thumbnail((MAX_SIDE, MAX_SIDE), Image.LANCZOS)
        if img.mode not in ("RGB", "L"):
            # У WebP и PNG бывает альфа-канал, JPEG его не знает.
            img = img.convert("RGB")
        output = BytesIO()
        img.save(output, format="JPEG")  # без exif= – метаданные не публикуются
    atomic_write_bytes(target, output.getvalue())
    if target != path:
        path.unlink()
    return target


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
