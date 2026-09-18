"""Листок с датой и номером поля (слот paper) – отдельный шаг приёма.

Решение владельца по AUDIT.md, К3: кадр листка внешнему провайдеру не
отправляется. Бот принимает его отдельным шагом диалога, кладёт на сторону А,
пишет слот в манифест кейса (assembly.json) и в исходящий пакет не включает.

Тест идёт настоящим путём бота: три кадра, кнопка «листок», сообщение с
листком, отправка, сборка кейса, затем исходящий пакет EXTRACTION
(build_request → hydrate_request → sanitize_provider_inputs). Листок
опознаётся в пакете по содержимому (свой цвет), а не по имени файла.
"""
from __future__ import annotations

import asyncio
import base64
import hashlib
import io
import json
import os
from pathlib import Path

import pytest
from PIL import Image

os.environ.setdefault("MAX_BOT_TOKEN", "paper-sheet-test-token")
os.environ.setdefault("MAX_WEBHOOK_SECRET", "paper-sheet-test-secret")

import bot  # noqa: E402
import intake  # noqa: E402
from llm_execution.stages import build_request, hydrate_request  # noqa: E402
from server_boundary.privacy import sanitize_provider_inputs  # noqa: E402


USER_ID = 920000077
PAPER_SHEET_PAYLOAD = getattr(bot, "PAPER_SHEET_PAYLOAD", "intake_paper_sheet")
COLORS = {"one": (200, 30, 30), "two": (30, 200, 30), "three": (30, 30, 200), "sheet": (240, 240, 20)}


def _jpeg(color: tuple[int, int, int]) -> bytes:
    buffer = io.BytesIO()
    Image.new("RGB", (64, 64), color=color).save(buffer, format="JPEG", quality=95)
    return buffer.getvalue()


class FakeAPI:
    def __init__(self):
        self.sent: list[tuple[int, str, list | None]] = []
        self.answered: list[tuple[str, str]] = []

    async def send_text(self, user_id, text, buttons=None):
        self.sent.append((user_id, text, buttons))

    async def answer_callback(self, callback_id, text):
        self.answered.append((callback_id, text))

    async def download(self, url, max_bytes=None):
        return _jpeg(COLORS[url.rsplit("/", 1)[-1]]), "image/jpeg"


def _message(*, text: str | None = None, photos: tuple[str, ...] = ()) -> dict:
    return {"message": {
        "sender": {"user_id": USER_ID, "name": "Synthetic"},
        "body": {"text": text, "attachments": [
            {"type": "image", "payload": {"url": f"https://invalid/{name}"}} for name in photos
        ]},
    }}


def _callback(payload: str, callback_id: str) -> dict:
    return {"callback": {"callback_id": callback_id, "payload": payload, "user": {"user_id": USER_ID}}}


def _mean_color(content: bytes) -> tuple[int, int, int]:
    with Image.open(io.BytesIO(content)) as image:
        small = image.convert("RGB").resize((1, 1))
        return small.getpixel((0, 0))


def _close(a, b, tolerance: int = 12) -> bool:
    return all(abs(x - y) <= tolerance for x, y in zip(a, b))


@pytest.fixture()
def assembled_case(tmp_path, monkeypatch):
    cases = tmp_path / "cases"
    cases.mkdir()
    monkeypatch.setattr(intake, "CASES_DIR", cases)
    monkeypatch.setattr(bot, "LOG", tmp_path / "webhook.log")
    intake._user_locks.clear()
    api = FakeAPI()

    intake.start_new_intake(USER_ID, action_id="paper-new")
    asyncio.run(bot.handle_message_created(
        _message(text="Подсолнечник, пятна на корзинке.", photos=("one", "two", "three")), api))
    asyncio.run(bot.handle_message_callback(_callback(PAPER_SHEET_PAYLOAD, "paper-step"), api))
    asyncio.run(bot.handle_message_created(_message(photos=("sheet",)), api))
    asyncio.run(bot.handle_message_callback(_callback(bot.SUBMIT_ASIS_PAYLOAD, "paper-submit"), api))
    # шаг даты съёмки (18.09.2026) «как есть» не пропускает
    asyncio.run(bot.handle_message_callback(_callback(bot.SURVEY_DATE_PAYLOADS["unknown"], "paper-date"), api))

    case_dirs = [p for p in cases.iterdir() if p.is_dir() and not p.name.startswith(("_", "."))]
    assert len(case_dirs) == 1, [p.name for p in cases.iterdir()]
    return case_dirs[0]


@pytest.mark.integration
def test_paper_sheet_is_kept_on_side_a_with_slot_in_manifest(assembled_case):
    sheet = _jpeg(COLORS["sheet"])
    assembly = json.loads((assembled_case / "assembly.json").read_text(encoding="utf-8"))
    rows = [row for row in assembly.get("media_slots", []) if row.get("slot") == "paper"]
    assert len(rows) == 1, assembly.get("media_slots")
    stored = assembled_case / rows[0]["path"]
    assert stored.is_file()
    assert stored.read_bytes() == sheet
    assert rows[0]["sha256"] == "sha256:" + hashlib.sha256(sheet).hexdigest()
    assert assembly["photos"] == 3
    assert len(list((assembled_case / "photos").iterdir())) == 3


@pytest.mark.integration
def test_paper_sheet_is_not_in_outbound_package(assembled_case):
    request = build_request("extraction", assembled_case)
    inputs = hydrate_request(request, assembled_case)
    _, media = sanitize_provider_inputs(request, inputs)

    colors = [_mean_color(item.content) for item in inputs.ordered_media]
    sanitized_colors = [_mean_color(base64.b64decode(item.content_base64)) for item in media]

    assert len(media) == 3
    assert not any(_close(color, COLORS["sheet"]) for color in colors + sanitized_colors), colors
    for name in ("one", "two", "three"):
        assert any(_close(color, COLORS[name]) for color in sanitized_colors), (name, sanitized_colors)


# ---------------------------------------------------------------- CHECK_EXTRACTION

def _extraction_case(tmp_path: Path) -> tuple[Path, dict]:
    case = tmp_path / "extraction_case"
    photos = case / "photos"
    photos.mkdir(parents=True)
    root = Path(__file__).resolve().parent.parent
    payload = json.loads((root / "fixtures/extraction_kukuruza_zerno.json").read_text(encoding="utf-8"))
    for frame in payload["frames"]:
        (photos / Path(frame["file"]).name).write_bytes(b"synthetic-jpeg")
    return case / "extraction.json", payload


@pytest.mark.fast
@pytest.mark.parametrize("field, value", [
    ("gaps", "нет кадра БУМАЖКА – дата и номер поля не подтверждены"),
    ("not_checked", {"what": "листок с датой и номером поля", "why": "слот БУМАЖКА отсутствует в материалах"}),
    ("followup_question", "Пришлите, пожалуйста, фото листка с датой и номером поля?"),
])
def test_extraction_does_not_ask_farm_for_paper_sheet(tmp_path, field, value):
    from extraction.CHECK_EXTRACTION import check as check_extraction

    target, payload = _extraction_case(tmp_path)
    if field == "followup_question":
        payload[field] = value
    else:
        payload[field] = [*payload[field], value]
    target.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
    problems = check_extraction(str(target))
    assert any("листок" in item and "не запрашивается" in item for item in problems), problems


@pytest.mark.fast
def test_paper_slot_frame_itself_is_still_allowed(tmp_path):
    from extraction.CHECK_EXTRACTION import check as check_extraction

    target, payload = _extraction_case(tmp_path)
    assert any(frame["slot"] == "БУМАЖКА" for frame in payload["frames"])
    target.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
    assert not any("не запрашивается" in item for item in check_extraction(str(target)))
