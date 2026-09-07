"""Превью кадров – генерируются один раз и кешируются, не пересжимаются на
каждый запрос (TASK_dashboard.md, п.6). Кеш – dashboard/.cache/thumbs/, а
не "рядом с оригиналами" в cases/<id>/photos/ буквально: приёмка п.2 требует
grep-проверяемого нуля операций записи в cases/ из кода панели, и это
требование сильнее иллюстративной формулировки п.6 – кеш вне cases/ даёт
то же самое ускорение (генерация один раз, дальше только чтение) без
записи в директорию, которая должна оставаться нетронутой панелью.

Ключ кеша – путь кейса/фото и mtime оригинала, так что оригинал, случайно
изменившийся на диске (не панелью – она этого не делает), не отдаст
устаревшее превью молча."""
from __future__ import annotations

import hashlib
import io
from pathlib import Path

from PIL import Image

import dashboard.config as config
from state_atomicity import atomic_publish_generated

THUMB_MAX_PX = 480


def thumb_path(photo_path: Path) -> Path:
    try:
        mtime = photo_path.stat().st_mtime
    except OSError:
        mtime = 0
    key = hashlib.sha256(f"{photo_path.resolve()}::{mtime}".encode()).hexdigest()[:24]
    return config.THUMB_CACHE_DIR / f"{key}.jpg"


def get_or_create_thumb(photo_path: Path) -> Path | None:
    if not photo_path.is_file() or photo_path.is_symlink():
        return None
    out = thumb_path(photo_path)
    if out.is_file():
        return out
    out.parent.mkdir(parents=True, exist_ok=True)
    try:
        def generate(temporary: Path) -> None:
            with Image.open(photo_path) as im:
                im = im.convert("RGB")
                im.thumbnail((THUMB_MAX_PX, THUMB_MAX_PX))
                im.save(temporary, format="JPEG", quality=82)

        atomic_publish_generated(out, generate, expected_sha256=None)
    except Exception:
        return None
    return out


def get_or_create_thumb_bytes(content: bytes) -> Path | None:
    """Build a preview from bytes opened through the case containment boundary."""
    key = hashlib.sha256(content).hexdigest()[:24]
    out = config.THUMB_CACHE_DIR / f"content-{key}.jpg"
    if out.is_file():
        return out
    out.parent.mkdir(parents=True, exist_ok=True)
    try:
        def generate(temporary: Path) -> None:
            with Image.open(io.BytesIO(content)) as image:
                image = image.convert("RGB")
                image.thumbnail((THUMB_MAX_PX, THUMB_MAX_PX))
                image.save(temporary, format="JPEG", quality=82)

        atomic_publish_generated(out, generate, expected_sha256=None)
    except Exception:
        return None
    return out
