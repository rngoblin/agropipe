"""Геометка MAX (вложение location) принимается и остаётся на стороне A.

Опыт владельца 19.09 (TASK_geo_and_date_channels.md): в отвергнутом вложении
location координаты приходят числами на верхнем уровне – latitude, longitude.
EXIF в пути MAX не появится никогда (TAILS.md, запись 19), координаты – только
вложением. Бот кладёт их в черновик, при сборке – в cases/<id>/geo_attachment.json,
который geo.py уже читает; строка «геометка» intake.md – есть/нет. На B не
уходят ни числа, ни сама строка.
"""
from __future__ import annotations

import asyncio
import base64
import io
import json
import os
from pathlib import Path

import pytest
from PIL import Image

os.environ.setdefault("MAX_BOT_TOKEN", "geo-attachment-test-token")
os.environ.setdefault("MAX_WEBHOOK_SECRET", "geo-attachment-test-secret")

import bot  # noqa: E402
import geo  # noqa: E402
import intake  # noqa: E402
import webhook_ingress  # noqa: E402
from llm_execution.stages import build_request, hydrate_request  # noqa: E402
from server_boundary.privacy import sanitize_provider_inputs  # noqa: E402


USER_ID = 920000099
LAT, LON = 55.123457, 61.402891


def _jpeg(seed: int) -> bytes:
    buffer = io.BytesIO()
    Image.new("RGB", (64, 64), color=(seed * 50 % 256, 120, 60)).save(buffer, format="JPEG")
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
        return _jpeg(int(url.rsplit("/", 1)[-1])), "image/jpeg"


def _message(attachments: list[dict], text: str | None = None, mid: str = "m") -> dict:
    return {
        "update_type": "message_created",
        "timestamp": 1_000 + len(mid),
        "message": {
            "sender": {"user_id": USER_ID, "name": "Synthetic"},
            "recipient": {"chat_id": 1},
            "body": {"mid": mid, "text": text, "attachments": attachments},
        },
    }


def _photos(n: int = 3) -> list[dict]:
    return [{"type": "image", "payload": {"url": f"https://invalid/{i}"}} for i in range(1, n + 1)]


def _location(lat=LAT, lon=LON) -> dict:
    return {"type": "location", "latitude": lat, "longitude": lon}


def _callback(payload: str, callback_id: str) -> dict:
    return {"callback": {"callback_id": callback_id, "payload": payload, "user": {"user_id": USER_ID}}}


def _run(coro):
    return asyncio.run(coro)


@pytest.fixture()
def api(tmp_path, monkeypatch):
    cases = tmp_path / "cases"
    cases.mkdir()
    monkeypatch.setattr(intake, "CASES_DIR", cases)
    monkeypatch.setattr(bot, "LOG", tmp_path / "webhook.log")
    intake._user_locks.clear()
    intake.start_new_intake(USER_ID, action_id="geo-new")
    fake = FakeAPI()
    fake.cases = cases
    return fake


def _draft_geo(api) -> Path:
    return intake.draft_dir(USER_ID) / intake.GEO_ATTACHMENT_FILENAME


def _assemble(api) -> Path:
    _run(bot.handle_message_callback(_callback(bot.SUBMIT_ASIS_PAYLOAD, "asis"), api))
    _run(bot.handle_message_callback(_callback(bot.SURVEY_DATE_PAYLOADS["unknown"], "date"), api))
    (case_dir,) = [p for p in api.cases.iterdir() if p.is_dir() and not p.name.startswith(("_", "."))]
    return case_dir


@pytest.mark.integration
def test_location_is_accepted_and_is_not_a_frame(api):
    _run(bot.handle_message_created(_message(_photos() + [_location()]), api))
    assert json.loads(_draft_geo(api).read_text(encoding="utf-8")) == {"lat": LAT, "lon": LON}
    assert intake.load_meta(USER_ID)["photos"] == 3
    texts = [text for _, text, _ in api.sent]
    assert bot.UNSUPPORTED_ATTACHMENT_TEXT not in texts
    assert bot.GEO_ATTACHMENT_RECEIVED_TEXT in texts


@pytest.mark.integration
def test_assembled_case_carries_the_point_on_side_a(api):
    _run(bot.handle_message_created(_message(_photos() + [_location()]), api))
    case_dir = _assemble(api)
    assert json.loads((case_dir / "geo_attachment.json").read_text(encoding="utf-8")) == {"lat": LAT, "lon": LON}
    intake_md = (case_dir / "intake.md").read_text(encoding="utf-8")
    assert "геометка:      есть" in intake_md
    assert str(LAT) not in intake_md and str(LON) not in intake_md
    resolved = geo.resolve(case_dir)
    assert resolved["source"] == "geo_attachment"
    assert (resolved["lat"], resolved["lon"]) == (LAT, LON)


@pytest.mark.integration
def test_without_location_the_line_says_no_and_no_file(api):
    _run(bot.handle_message_created(_message(_photos()), api))
    case_dir = _assemble(api)
    assert not (case_dir / "geo_attachment.json").exists()
    assert "геометка:      нет" in (case_dir / "intake.md").read_text(encoding="utf-8")


@pytest.mark.integration
def test_coordinates_never_reach_the_extraction_package(api):
    _run(bot.handle_message_created(_message(_photos() + [_location()]), api))
    case_dir = _assemble(api)
    request = build_request("extraction", case_dir)
    inputs = hydrate_request(request, case_dir)
    artifacts, _ = sanitize_provider_inputs(request, inputs)
    outbound = " ".join(base64.b64decode(item.content_base64).decode("utf-8", "replace") for item in artifacts)
    for marker in (str(LAT), str(LON), "55.12", "61.40", "геометка", "latitude"):
        assert marker not in outbound, marker


@pytest.mark.integration
@pytest.mark.parametrize("lat, lon", (
    ("55.1", 61.4),        # строка, не число
    (True, 61.4),          # bool – не число
    (91.0, 61.4),          # вне пределов широты
    (55.1, -181.0),        # вне пределов долготы
    (float("nan"), 61.4),  # не конечное
))
def test_malformed_location_is_rejected_as_before(api, lat, lon):
    _run(bot.handle_message_created(_message([_location(lat, lon)]), api))
    assert not _draft_geo(api).exists()
    assert bot.UNSUPPORTED_ATTACHMENT_TEXT in [text for _, text, _ in api.sent]


@pytest.mark.integration
def test_second_location_replaces_the_first(api):
    _run(bot.handle_message_created(_message(_photos() + [_location()], mid="a"), api))
    _run(bot.handle_message_created(_message([_location(54.5, 60.5)], mid="bb"), api))
    assert json.loads(_draft_geo(api).read_text(encoding="utf-8")) == {"lat": 54.5, "lon": 60.5}
    assert intake.load_meta(USER_ID)["photos"] == 3


@pytest.mark.integration
def test_durable_ingress_marks_location_terminal_and_completes_the_set(api, tmp_path):
    store = webhook_ingress.IngressStore(tmp_path / "ingress.sqlite3")
    store.initialize()
    body = _message(_photos() + [_location()], mid="durable")
    event = webhook_ingress.normalize_event(body)
    store.accept(event)
    _run(bot.handle_message_created(body, api, retry_attachment_downloads=True,
                                    ingress_store=store, ingress_event_key=event.event_key))
    attachment_set = store.attachment_set(event.event_key)
    assert attachment_set["state"] == "complete"
    assert attachment_set["items"][-1]["state"] == "accepted_location"
    # повтор того же события после сбоя: позиция конечная, файл тот же
    _run(bot.handle_message_created(body, api, retry_attachment_downloads=True,
                                    ingress_store=store, ingress_event_key=event.event_key))
    assert json.loads(_draft_geo(api).read_text(encoding="utf-8")) == {"lat": LAT, "lon": LON}
    assert intake.load_meta(USER_ID)["photos"] == 3


@pytest.mark.integration
def test_location_in_the_append_window_goes_into_the_case(api, monkeypatch):
    monkeypatch.setattr(intake, "is_owner", lambda _user_id: False)
    _run(bot.handle_message_created(_message(_photos(), mid="a"), api))
    case_dir = _assemble(api)
    assert intake.recent_case_dir(USER_ID) == case_dir, "окно дослания должно быть открыто"
    _run(bot.handle_message_created(_message([_location()], mid="bb"), api))
    assert json.loads((case_dir / "geo_attachment.json").read_text(encoding="utf-8")) == {"lat": LAT, "lon": LON}
    assert "геометка:      есть" in (case_dir / "intake.md").read_text(encoding="utf-8")
