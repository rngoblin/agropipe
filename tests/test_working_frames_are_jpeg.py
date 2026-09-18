"""Рабочий кадр кейса – всегда JPEG с именем `NNN.jpg`.

Кейс 2026-09-18_001: MAX прислал шесть кадров `image/webp`, приём сохранил их
как `001.webp`…`006.webp` (`intake.IMAGE_EXT`, `resize_one` формат не меняет), и
после успешного ответа модели (73,5 с) A отверг результат на контракте:
`frames.0.file` не совпал с `artifact_contracts` (только `.jpg`). Вторая сторона
той же дыры: байты WebP уезжали провайдеру под именем `media_NNN.jpg` и с
заявленным `image/jpeg` (`anthropic_provider.py:361,378-380`).

Решение владельца 18.09: приводить рабочий кадр к JPEG на приёме. Неизменяемый
исходник в `original_media/` остаётся в присланном формате.
"""
from __future__ import annotations

import io
import json
import re
from pathlib import Path

import pytest
from PIL import Image

import exif_extract
import intake
import media_retention
import resize_photos
from artifact_contracts import Frame


def _frame_pattern() -> re.Pattern[str]:
    # Шаблон берётся из самого контракта, а не переписывается в тест: правка
    # контракта должна менять и эту проверку.
    for rule in Frame.model_fields["file"].metadata:
        pattern = getattr(rule, "pattern", None)
        if pattern:
            return re.compile(pattern)
    raise AssertionError("у поля Frame.file нет шаблона имени")


FRAME_PATTERN = _frame_pattern()


def _image_bytes(fmt: str, size=(64, 48), color=(30, 90, 40)) -> bytes:
    buffer = io.BytesIO()
    Image.new("RGB", size, color).save(buffer, format=fmt)
    return buffer.getvalue()


def _format_of(path: Path) -> str:
    with Image.open(path) as image:
        return image.format


@pytest.mark.fast
@pytest.mark.parametrize(("fmt", "ext"), (("WEBP", "webp"), ("PNG", "png"), ("JPEG", "jpg")))
def test_working_frame_is_normalized_to_jpeg(tmp_path, fmt, ext):
    source = tmp_path / f"001.{ext}"
    source.write_bytes(_image_bytes(fmt))

    result = resize_photos.normalize_working_frame(source)

    assert result == tmp_path / "001.jpg"
    assert _format_of(result) == "JPEG"
    assert sorted(p.name for p in tmp_path.iterdir()) == ["001.jpg"]


@pytest.mark.fast
def test_normalized_frame_keeps_the_resize_and_exif_rules(tmp_path):
    source = tmp_path / "001.webp"
    source.write_bytes(_image_bytes("WEBP", size=(2400, 1600)))

    result = resize_photos.normalize_working_frame(source)

    with Image.open(result) as image:
        assert max(image.size) == resize_photos.MAX_SIDE
        assert not len(image.getexif())


@pytest.mark.fast
def test_case_frame_added_after_assembly_is_a_jpeg_the_contract_accepts(tmp_path, monkeypatch):
    case_dir = tmp_path / "cases" / "2026-09-18_001"
    (case_dir / "photos").mkdir(parents=True)
    monkeypatch.setattr(intake, "HERE", tmp_path)

    written = intake.append_photo_to_case(case_dir, _image_bytes("WEBP"), "webp")

    assert written is not None
    assert written.name == "001.jpg"
    assert _format_of(written) == "JPEG"
    assert [p.name for p in (case_dir / "photos").iterdir()] == ["001.jpg"]
    assert FRAME_PATTERN.fullmatch(written.name)

    exif = json.loads((case_dir / exif_extract.PHOTO_EXIF_FILENAME).read_text(encoding="utf-8"))
    assert set(exif["photos"]) == {"001.jpg"}


@pytest.mark.fast
def test_draft_frames_reach_the_case_as_jpeg(tmp_path):
    draft_photos = tmp_path / "draft" / "photos"
    draft_photos.mkdir(parents=True)
    for name, fmt in (("001.webp", "WEBP"), ("002.png", "PNG")):
        content = _image_bytes(fmt, color=(20, 70, 30) if name.startswith("001") else (40, 20, 90))
        # Учёт приёма: у рабочего кадра обязан быть неизменяемый исходник.
        media_retention.preserve_original(draft_photos.parent, content, "photo")
        (draft_photos / name).write_bytes(content)
    case_photos = tmp_path / "case" / "photos"

    count, _ = intake._collect_photos(draft_photos, case_photos)

    assert count == 2
    assert sorted(p.name for p in case_photos.iterdir()) == ["001.jpg", "002.jpg"]
    assert all(_format_of(p) == "JPEG" for p in case_photos.iterdir())
    exif = json.loads(
        (case_photos.parent / exif_extract.PHOTO_EXIF_FILENAME).read_text(encoding="utf-8")
    )
    assert set(exif["photos"]) == {"001.jpg", "002.jpg"}
    for name in exif["photos"]:
        assert FRAME_PATTERN.fullmatch(name)
