from __future__ import annotations

import asyncio
import hashlib
import io
import json
import os
from pathlib import Path

from PIL import Image

os.environ.setdefault("MAX_BOT_TOKEN", "fresh-intake-test-token")
os.environ.setdefault("MAX_WEBHOOK_SECRET", "fresh-intake-test-secret")

import bot  # noqa: E402
import geo  # noqa: E402
import intake  # noqa: E402
from case_state import scan_cases  # noqa: E402
from dashboard import config as dashboard_config  # noqa: E402
from dashboard import data as dashboard_data  # noqa: E402


USER_ID = 920000001


class FakeAPI:
    def __init__(self):
        self.sent: list[tuple[int, str, list | None]] = []
        self.answered: list[tuple[str, str]] = []

    async def send_text(self, user_id, text, buttons=None):
        self.sent.append((user_id, text, buttons))

    async def answer_callback(self, callback_id, text):
        self.answered.append((callback_id, text))

    async def download(self, url, max_bytes=None):
        digest = hashlib.sha256(url.encode("utf-8")).digest()
        image = Image.new("RGB", (12, 12), color=tuple(digest[:3]))
        buffer = io.BytesIO()
        image.save(buffer, format="JPEG")
        return buffer.getvalue(), "image/jpeg"


def _message(*, text: str | None = None, photos: tuple[str, ...] = ()) -> dict:
    return {
        "message": {
            "sender": {"user_id": USER_ID, "name": "Synthetic"},
            "body": {
                "text": text,
                "attachments": [
                    {"type": "image", "payload": {"url": f"https://invalid/{name}"}}
                    for name in photos
                ],
            },
        }
    }


def _callback(payload: str, callback_id: str) -> dict:
    return {
        "callback": {
            "callback_id": callback_id,
            "payload": payload,
            "user": {"user_id": USER_ID},
        }
    }


def _sandbox(monkeypatch, tmp_path: Path) -> Path:
    cases = tmp_path / "cases"
    cases.mkdir()
    monkeypatch.setattr(intake, "CASES_DIR", cases)
    monkeypatch.setattr(bot, "LOG", tmp_path / "webhook.log")
    intake._user_locks.clear()
    return cases


def test_fresh_empty_state_first_message_and_photo_create_valid_draft(tmp_path, monkeypatch):
    cases = _sandbox(monkeypatch, tmp_path)
    api = FakeAPI()
    asyncio.run(bot.handle_message_created(
        _message(text="Дата съёмки: 2026-09-08", photos=("one",)), api
    ))

    draft = cases / "_draft" / str(USER_ID)
    meta = intake.load_meta(USER_ID)
    assert draft.is_dir()
    assert meta["photos"] == 1
    assert meta["texts"] == 1
    assert meta["fields"]["дата съёмки"] == "08.09.2026"
    assert intake._load_intake_session(USER_ID)["status"] == "active"


def test_explicit_new_case_clears_recent_case_binding(tmp_path, monkeypatch):
    cases = _sandbox(monkeypatch, tmp_path)
    old_case = cases / "old_case"
    old_case.mkdir()
    intake.record_last_case(USER_ID, old_case.name)

    result = intake.start_new_intake(USER_ID, action_id="new-1")

    assert result["session"]["boundary"] == "explicit"
    assert intake.recent_case_dir(USER_ID) is None


def test_explicit_new_case_separates_old_draft_without_inheritance(tmp_path, monkeypatch):
    cases = _sandbox(monkeypatch, tmp_path)
    meta = intake.load_meta(USER_ID)
    intake.append_text(USER_ID, "old material")
    meta["texts"] = 1
    intake.save_meta(USER_ID, meta)
    intake.save_photo(USER_ID, b"old-image", "jpg")

    result = intake.start_new_intake(USER_ID, action_id="new-2")
    asyncio.run(bot.handle_message_created(_message(text="new material"), FakeAPI()))

    archived = Path(result["archived_draft"])
    assert archived.is_dir()
    assert "old material" in (archived / "text.txt").read_text(encoding="utf-8")
    active_text = (cases / "_draft" / str(USER_ID) / "text.txt").read_text(encoding="utf-8")
    assert active_text.strip() == "new material"
    assert not (cases / "_draft" / str(USER_ID) / "photos").exists()


def test_continuation_stays_in_one_active_session(tmp_path, monkeypatch):
    _sandbox(monkeypatch, tmp_path)
    api = FakeAPI()
    intake.start_new_intake(USER_ID, action_id="new-3")
    session_id = intake._load_intake_session(USER_ID)["session_id"]

    asyncio.run(bot.handle_message_created(_message(text="first", photos=("one",)), api))
    asyncio.run(bot.handle_message_created(_message(text="second", photos=("two",)), api))

    assert intake._load_intake_session(USER_ID)["session_id"] == session_id
    assert intake.load_meta(USER_ID)["photos"] == 2
    assert (intake.draft_dir(USER_ID) / "text.txt").read_text(encoding="utf-8").splitlines() == [
        "first", "second"
    ]


def test_completion_finalizes_session_and_builds_one_case(tmp_path, monkeypatch):
    cases = _sandbox(monkeypatch, tmp_path)
    api = FakeAPI()
    intake.start_new_intake(USER_ID, action_id="new-4")
    asyncio.run(bot.handle_message_created(_message(
        text="Подсолнечник. Дата съёмки: 08.09.2026.",
        photos=("one", "two", "three"),
    ), api))

    asyncio.run(bot.handle_message_callback(_callback(bot.SUBMIT_PAYLOAD, "complete-1"), api))

    case_dirs = [path for path in cases.iterdir() if path.is_dir() and not path.name.startswith("_")]
    assert len(case_dirs) == 1
    session = intake._load_intake_session(USER_ID)
    assert session["status"] == "finalized"
    assert session["case_id"] == case_dirs[0].name
    assert not intake.draft_dir(USER_ID).exists()
    assembly = json.loads((case_dirs[0] / "assembly.json").read_text(encoding="utf-8"))
    assert assembly["media_invariants"] == {
        **assembly["media_invariants"],
        "schema": "agro.media-invariants/v1.0",
        "photos": 3,
        "voice": 0,
        "original_references": 3,
        "unique_original_blobs": 3,
        "working_derivatives": 3,
    }
    assert len(list((case_dirs[0] / "original_media" / "photos").glob("*.blob"))) == 3
    assert len(json.loads((case_dirs[0] / "media_provenance.json").read_text())["items"]) == 3


def test_owner_message_after_committed_case_starts_new_implicit_intake(
    tmp_path, monkeypatch
):
    cases = _sandbox(monkeypatch, tmp_path)
    api = FakeAPI()
    monkeypatch.setattr(intake, "is_owner", lambda user_id: user_id == USER_ID)

    intake.start_new_intake(USER_ID, action_id="first-owner-case")
    asyncio.run(bot.handle_message_created(
        _message(text="first case", photos=("one", "two", "three")), api
    ))
    first_case_id, _ = asyncio.run(
        intake.assemble_case(USER_ID, intake.load_meta(USER_ID))
    )
    first_session = intake._load_intake_session(USER_ID)
    first_case = cases / first_case_id
    first_assembly = (first_case / "assembly.json").read_bytes()

    asyncio.run(bot.handle_message_created(
        _message(text="second case", photos=("one",)), api
    ))

    second_session = intake._load_intake_session(USER_ID)
    assert second_session["status"] == "active"
    assert second_session["boundary"] == "implicit"
    assert second_session["session_id"] != first_session["session_id"]
    assert (first_case / "assembly.json").read_bytes() == first_assembly
    assert intake.load_meta(USER_ID)["photos"] == 1
    assert (intake.draft_dir(USER_ID) / "text.txt").read_text().strip() == "second case"


def test_duplicate_new_case_callback_is_idempotent_after_material(tmp_path, monkeypatch):
    _sandbox(monkeypatch, tmp_path)
    api = FakeAPI()
    callback = _callback(bot.NEW_CASE_PAYLOAD, "duplicate-new")
    asyncio.run(bot.handle_message_callback(callback, api))
    first_session = intake._load_intake_session(USER_ID)["session_id"]
    asyncio.run(bot.handle_message_created(_message(text="keep me"), api))

    asyncio.run(bot.handle_message_callback(callback, api))

    assert intake._load_intake_session(USER_ID)["session_id"] == first_session
    assert (intake.draft_dir(USER_ID) / "text.txt").read_text(encoding="utf-8").strip() == "keep me"
    assert not (intake.drafts_dir() / "_separated").exists()


def test_restart_preserves_explicit_new_case_boundary(tmp_path, monkeypatch):
    _sandbox(monkeypatch, tmp_path)
    intake.start_new_intake(USER_ID, action_id="restart-boundary")
    session_id = intake._load_intake_session(USER_ID)["session_id"]
    intake._user_locks.clear()

    asyncio.run(bot.handle_message_created(_message(text="after restart"), FakeAPI()))

    assert intake._load_intake_session(USER_ID)["session_id"] == session_id
    assert intake.explicit_intake_session_active(USER_ID)


def test_date_parser_accepts_unaccented_label_without_colon():
    assert intake.parse_survey_date_claim("дата съемки 08.09.2026") == "08.09.2026"


def test_date_parser_accepts_accented_label_with_colon():
    assert intake.parse_survey_date_claim("дата съёмки: 08.09.2026") == "08.09.2026"


def test_date_parser_accepts_supported_natural_and_iso_forms():
    assert intake.parse_survey_date_claim("снято 08.09.2026") == "08.09.2026"
    assert intake.parse_survey_date_claim("фото от 08.09.2026") == "08.09.2026"
    assert intake.parse_survey_date_claim("2026-09-08") == "08.09.2026"
    assert intake.parse_survey_date_claim("дата сева 08.09.2026") is None


def test_semicolon_metadata_parses_like_multiline_fields():
    text = (
        "Культура: подсолнечник; гибрид: Экселент; "
        "регион: Республика Башкортостан, Чишминский район; "
        "дата съёмки: 08.09.2026; описание: пятна на листьях; "
        "после обработки изменений нет"
    )
    parsed, leftover = intake.parse_fields_reply(text)

    assert parsed["культура"] == "подсолнечник"
    assert parsed["гибрид/сорт"] == "Экселент"
    assert parsed["регион"] == "Республика Башкортостан, Чишминский район"
    assert parsed["дата съёмки"] == "08.09.2026"
    assert leftover == "описание: пятна на листьях; после обработки изменений нет"


def test_mixed_newline_and_semicolon_metadata_is_supported():
    parsed, leftover = intake.parse_fields_reply(
        "культура: кукуруза; сорт: РОСС 199\n"
        "регион: Оренбургская область\n"
        "дата съемки: 2026-09-08\n"
        "свободный комментарий"
    )

    assert parsed == {
        "культура": "кукуруза",
        "гибрид/сорт": "РОСС 199",
        "регион": "Оренбургская область",
        "дата съёмки": "08.09.2026",
    }
    assert leftover == "свободный комментарий"


def test_semicolon_inside_ordinary_description_is_not_metadata_split():
    parsed, leftover = intake.parse_fields_reply(
        "описание: первый лист пожелтел; второй лист без изменений; "
        "обычный текст без ключа"
    )

    assert parsed == {}
    assert leftover == (
        "описание: первый лист пожелтел; второй лист без изменений; "
        "обычный текст без ключа"
    )


def test_parsed_semicolon_fields_are_rendered_without_losing_source_text():
    source = (
        "Культура: подсолнечник; гибрид: Экселент; "
        "регион: Башкортостан; дата съёмки: 08.09.2026; "
        "описание: контрольный материал"
    )
    meta = intake.apply_intake_text_fields({"user_id": USER_ID, "fields": {}}, source)
    rendered = intake._render_intake_md(meta, False, 3, 0, source)

    assert "культура:      со слов подсолнечник" in rendered
    assert "гибрид/сорт:   Экселент" in rendered
    assert "регион:        Башкортостан" in rendered
    assert "съёмка:        08.09.2026" in rendered
    assert source in rendered


def test_existing_multiline_intake_field_format_is_preserved():
    parsed, leftover = intake.parse_fields_reply(
        "культура: подсолнечник\n"
        "регион: Курганская область\n"
        "хозяйство: ООО Заря\n"
        "дата съёмки: 03.09.2026"
    )

    assert parsed == {
        "культура": "подсолнечник",
        "регион": "Курганская область",
        "хозяйство": "ООО Заря",
        "дата съёмки": "03.09.2026",
    }
    assert leftover == ""


def test_exif_date_remains_canonical_over_claimed_date(tmp_path):
    case_dir = tmp_path / "case"
    case_dir.mkdir()
    extraction = json.loads(
        (Path(__file__).parent.parent / "fixtures/extraction_kukuruza_zerno.json").read_text(
            encoding="utf-8"
        )
    )
    extraction["timing"]["date_survey"] = {
        "value": "2026-09-08", "confidence": 1.0, "source": "text"
    }
    (case_dir / "extraction.json").write_text(
        json.dumps(extraction, ensure_ascii=False), encoding="utf-8"
    )
    (case_dir / "photo_exif.json").write_text(
        json.dumps({"date_survey": "2026-09-06", "date_spread_days": 0}),
        encoding="utf-8",
    )

    timing = geo.resolve_date(case_dir)

    assert timing["date_survey"] == "2026-09-06"
    assert timing["date_survey_source"] == "exif"
    assert timing["date_survey_claimed"] == "2026-09-08"


def test_normal_intake_uses_existing_obrashchenie_event_type():
    rendered = intake._render_intake_md(
        {"user_id": USER_ID, "fields": {}}, False, 3, 0, ""
    )
    assert "тип:           обращение" in rendered


def test_existing_alternate_event_type_is_preserved():
    rendered = intake._render_intake_md(
        {"user_id": USER_ID, "fields": {}, "event_type": "оценка_состояния"},
        False,
        3,
        0,
        "",
    )
    assert "тип:           оценка_состояния" in rendered


def test_intake_renders_all_supported_agronomic_fields_without_losing_comment():
    fields = {
        "культура": "кукуруза",
        "поле": "Северное",
        "фаза": "BBCH 83",
        "площадь": "120 га",
        "дата сева": "12.05.2026",
        "предшественник": "озимая пшеница",
        "обработки сезона": "гербицид 20 мая, 1,2 л/га",
        "норма высева": "65 000 семян/га",
        "цель уборки": "зерно",
        "подсчёты": "6,8 растения/м²",
    }
    rendered = intake._render_intake_md(
        {"user_id": USER_ID, "fields": fields},
        False,
        4,
        0,
        "Листья желтеют с 10 сентября.",
    )
    for value in fields.values():
        assert value in rendered
    assert "Листья желтеют с 10 сентября." in rendered


def test_daily_case_budget_is_configured_bounded_and_observable(tmp_path, monkeypatch):
    cases = _sandbox(monkeypatch, tmp_path)
    today = intake.datetime.now().strftime("%Y-%m-%d")
    for index in range(5):
        case = cases / f"{today}_{index + 1:03d}"
        case.mkdir()
        (case / "intake.md").write_text(
            f"max_user_id: {USER_ID}\n", encoding="utf-8"
        )

    budget = intake.daily_case_budget(USER_ID)

    assert budget["accepted"] == 5
    assert budget["limit"] == intake.MAX_CASES_PER_USER_PER_DAY == 8
    assert budget["remaining"] == 3
    assert "T00:00:00" in budget["reset_at"]
    assert budget["timezone"]


def test_empty_dashboard_state_has_no_stale_rows(tmp_path, monkeypatch):
    cases = tmp_path / "cases"
    cases.mkdir()
    monkeypatch.setattr(dashboard_config, "CASES_DIR", cases)
    monkeypatch.setattr(dashboard_config, "DRAFTS_DIR", cases / "_draft")
    assert dashboard_data.list_cases() == []
    assert dashboard_data.list_drafts() == []


def test_zero_case_scanner_is_clean(tmp_path):
    cases = tmp_path / "cases"
    cases.mkdir()
    assert scan_cases(cases) == {
        "ok": True,
        "cases": 0,
        "drafts": 0,
        "issue_counts": {},
        "issues": [],
    }


def test_intake_ui_exposes_new_case_and_completion_actions():
    api = FakeAPI()
    asyncio.run(bot.handle_bot_started({"user_id": USER_ID}, api))
    start_buttons = api.sent[-1][2]
    assert start_buttons[0][0]["payload"] == bot.NEW_CASE_PAYLOAD
    assert bot._intake_buttons()[0][0] == {
        "type": "callback",
        "text": "Материалы загружены",
        "payload": bot.SUBMIT_PAYLOAD,
    }


# ------------------------------------- R10-V5: поля, которых не хватало

def test_fertilizer_seed_treatment_and_purpose_reach_intake_md():
    """Удобрения, обработка семян и цель обследования больше не теряются.

    До этого отдельных полей не было: сведения попадали в документ только если
    хозяйство само написало их в комментарии, и первый проход их не видел
    строкой анкеты."""
    answer = ("культура: озимая пшеница\n"
              "удобрения: аммофос при севе\n"
              "обработка семян: протравитель по паспорту партии\n"
              "цель обследования: понять причину осветления")
    fields, _rest = intake.parse_fields_reply(answer)
    meta = {"user_id": 1, "fields": fields, "event_type": "обращение"}

    text = intake._render_intake_md(meta, exif_present=False, photos_n=3,
                                     voice_n=0, comment_text="")

    assert "удобрения:     аммофос при севе" in text
    assert "обработка семян: протравитель по паспорту партии" in text
    assert "цель обследования: понять причину осветления" in text


def test_missing_new_fields_are_explicitly_undeclared():
    meta = {"user_id": 1, "fields": intake.parse_fields_reply("культура: кукуруза")[0],
            "event_type": "обращение"}
    text = intake._render_intake_md(meta, exif_present=False, photos_n=3,
                                     voice_n=0, comment_text="")
    assert "удобрения:     не заявлены" in text
    assert "обработка семян: не заявлена" in text
    assert "цель обследования: не заявлена" in text


def test_new_fields_are_offered_in_the_questionnaire():
    prompt = intake.build_fields_prompt()
    for field in ("удобрения", "обработка семян", "цель обследования"):
        assert field in prompt, field
