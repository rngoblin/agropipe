"""Дата съёмки спрашивается отдельным шагом и берётся на A из анкеты.

Решение владельца 18.09 (TASK_after_first_run.md, п. 1; TAILS.md, находки 1 и
12): у кадров из MAX нет EXIF, а общий переспрос полей пропускается кнопкой
«Отправить как есть». Поэтому перед сборкой – отдельный шаг «Сегодня / Вчера /
Другая дата / Не знаю», который «как есть» не пропускает. Ответ «не знаю» и
«не спросили» – разные состояния, живут только на A (assembly.json), на B не
едут. geo.resolve_date берёт дату из intake.md, приоритет EXIF > анкета;
перенос даты моделью остаётся для сверки, расхождение – признак.
"""
from __future__ import annotations

import asyncio
import io
import json
import os
from datetime import date, datetime, timedelta
from pathlib import Path

import pytest
from PIL import Image
from pydantic import ValidationError

os.environ.setdefault("MAX_BOT_TOKEN", "survey-date-test-token")
os.environ.setdefault("MAX_WEBHOOK_SECRET", "survey-date-test-secret")

import bot  # noqa: E402
import geo  # noqa: E402
import intake  # noqa: E402
import reasoning.SCORE as score_mod  # noqa: E402
from llm_execution.stages import build_request, hydrate_request  # noqa: E402
from server_boundary.privacy import sanitize_provider_inputs  # noqa: E402
from survey_timing import SURVEY_TIMING_SCHEMA, GeoSurveyTimingV1, SurveyTimingV1  # noqa: E402


REPO_ROOT = Path(__file__).resolve().parent.parent
BASE_EXTRACTION = REPO_ROOT / "fixtures" / "extraction_kukuruza_zerno.json"
USER_ID = 920000088
SURVEY_KEY = "дата съёмки"


def _jpeg(seed: int) -> bytes:
    buffer = io.BytesIO()
    Image.new("RGB", (64, 64), color=(seed * 40 % 256, 90, 150)).save(buffer, format="JPEG")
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


def _photos(n: int = 3, text: str | None = "Подсолнечник, пятна на листьях.") -> dict:
    return {"message": {
        "sender": {"user_id": USER_ID, "name": "Synthetic"},
        "body": {"text": text, "attachments": [
            {"type": "image", "payload": {"url": f"https://invalid/{i}"}} for i in range(1, n + 1)
        ]},
    }}


def _text(text: str) -> dict:
    return {"message": {"sender": {"user_id": USER_ID, "name": "Synthetic"}, "body": {"text": text}}}


def _callback(payload: str, callback_id: str = "cb") -> dict:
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
    intake.start_new_intake(USER_ID, action_id="survey-new")
    fake = FakeAPI()
    fake.cases = cases
    return fake


def _cases(api) -> list[Path]:
    return [p for p in api.cases.iterdir() if p.is_dir() and not p.name.startswith(("_", "."))]


def _step_payloads(buttons) -> set[str]:
    return {button["payload"] for row in buttons or [] for button in row}


def _submit_asis(api) -> None:
    """Фото, «Материалы загружены», затем «Отправить как есть» на переспросе полей."""
    _run(bot.handle_message_created(_photos(), api))
    _run(bot.handle_message_callback(_callback(bot.SUBMIT_PAYLOAD, "submit"), api))
    _run(bot.handle_message_callback(_callback(bot.SUBMIT_ASIS_PAYLOAD, "asis"), api))


# ---------------------------------------------------------------- бот


@pytest.mark.integration
def test_submit_as_is_does_not_skip_the_survey_date_step(api):
    _submit_asis(api)
    assert _cases(api) == [], "кейс собран без ответа на шаг даты"
    assert _step_payloads(api.sent[-1][2]) == set(bot.SURVEY_DATE_PAYLOADS.values())

    # повторное «как есть» шаг тоже не пропускает
    _run(bot.handle_message_callback(_callback(bot.SUBMIT_ASIS_PAYLOAD, "asis-2"), api))
    assert _cases(api) == []


@pytest.mark.integration
@pytest.mark.parametrize("choice, days_ago", (("today", 0), ("yesterday", 1)))
def test_today_and_yesterday_assemble_with_the_date_in_intake(api, choice, days_ago):
    _submit_asis(api)
    _run(bot.handle_message_callback(_callback(bot.SURVEY_DATE_PAYLOADS[choice], "date"), api))
    (case_dir,) = _cases(api)
    expected = (datetime.now().date() - timedelta(days=days_ago)).strftime("%d.%m.%Y")
    assert f"съёмка:        {expected}" in (case_dir / "intake.md").read_text(encoding="utf-8")
    assembly = json.loads((case_dir / "assembly.json").read_text(encoding="utf-8"))
    assert assembly["survey_date_answer"] == "given"


@pytest.mark.integration
def test_unknown_is_a_state_on_side_a_and_never_reaches_b(api):
    _submit_asis(api)
    _run(bot.handle_message_callback(_callback(bot.SURVEY_DATE_PAYLOADS["unknown"], "date"), api))
    (case_dir,) = _cases(api)
    assembly = json.loads((case_dir / "assembly.json").read_text(encoding="utf-8"))
    assert assembly["survey_date_answer"] == "unknown"
    intake_md = (case_dir / "intake.md").read_text(encoding="utf-8")
    assert "съёмка:        не заявлена" in intake_md

    request = build_request("extraction", case_dir)
    inputs = hydrate_request(request, case_dir)
    artifacts, _ = sanitize_provider_inputs(request, inputs)
    outbound = json.dumps([item.model_dump(mode="json") for item in artifacts], ensure_ascii=False)
    for marker in ("unknown", "не знает", "survey_date_answer", "не знаю"):
        assert marker not in outbound, marker


@pytest.mark.integration
def test_other_date_is_parsed_and_rechecked(api):
    _submit_asis(api)
    _run(bot.handle_message_callback(_callback(bot.SURVEY_DATE_PAYLOADS["other"], "date"), api))
    assert _cases(api) == []

    # неразборчиво – переспрос с кнопками шага
    _run(bot.handle_message_created(_text("где-то в начале месяца"), api))
    assert _step_payloads(api.sent[-1][2]) == set(bot.SURVEY_DATE_PAYLOADS.values())
    assert intake.load_meta(USER_ID).get("survey_date_answer") is None

    # позже обращения – переспрос
    future = (datetime.now().date() + timedelta(days=2)).strftime("%d.%m.%Y")
    _run(bot.handle_message_created(_text(future), api))
    assert _step_payloads(api.sent[-1][2]) == set(bot.SURVEY_DATE_PAYLOADS.values())
    assert intake.load_meta(USER_ID).get("survey_date_answer") is None

    past = (datetime.now().date() - timedelta(days=5)).strftime("%d.%m.%Y")
    _run(bot.handle_message_created(_text(past), api))
    meta = intake.load_meta(USER_ID)
    assert meta["survey_date_answer"] == "given"
    assert meta["fields"][SURVEY_KEY] == past
    _run(bot.handle_message_callback(_callback(bot.SUBMIT_PAYLOAD, "submit-2"), api))
    (case_dir,) = _cases(api)
    assert f"съёмка:        {past}" in (case_dir / "intake.md").read_text(encoding="utf-8")


@pytest.mark.integration
def test_date_already_named_in_fields_skips_the_step(api):
    _run(bot.handle_message_created(_photos(), api))
    _run(bot.handle_message_callback(_callback(bot.SUBMIT_PAYLOAD, "submit"), api))
    past = (datetime.now().date() - timedelta(days=3)).strftime("%d.%m.%Y")
    _run(bot.handle_message_created(_text(f"культура: подсолнечник\nдата съёмки: {past}"), api))
    _run(bot.handle_message_callback(_callback(bot.SUBMIT_PAYLOAD, "submit-2"), api))
    (case_dir,) = _cases(api)
    assembly = json.loads((case_dir / "assembly.json").read_text(encoding="utf-8"))
    assert assembly["survey_date_answer"] == "given"


# ---------------------------------------------------------------- разрешение даты на A


def _case(tmp_path, *, intake_date: str | None, model_date: str | None,
          answer: str | None, exif_date: str | None = None) -> Path:
    case_dir = tmp_path / "case"
    case_dir.mkdir()
    rendered = intake._render_intake_md(
        {"user_id": USER_ID, "fields": {SURVEY_KEY: intake_date} if intake_date else {}},
        False, 3, 0, "",
    )
    (case_dir / "intake.md").write_text(rendered, encoding="utf-8")
    assembly = {"schema": intake.ASSEMBLY_SCHEMA, "status": "committed"}
    if answer is not None:
        assembly["survey_date_answer"] = answer
    (case_dir / "assembly.json").write_text(json.dumps(assembly), encoding="utf-8")
    extraction = json.loads(BASE_EXTRACTION.read_text(encoding="utf-8"))
    extraction["timing"]["date_survey"] = (
        {"value": model_date, "confidence": 1.0, "source": "text"}
        if model_date else {"value": None, "confidence": 0, "source": None}
    )
    (case_dir / "extraction.json").write_text(json.dumps(extraction, ensure_ascii=False), encoding="utf-8")
    if exif_date:
        (case_dir / "photo_exif.json").write_text(
            json.dumps({"date_survey": exif_date, "date_spread_days": 0}), encoding="utf-8")
    return case_dir


@pytest.mark.fast
def test_intake_date_is_resolved_by_code_not_by_the_model(tmp_path):
    timing = geo.resolve_date(
        _case(tmp_path, intake_date="10.09.2026", model_date="2026-09-10", answer="given"))
    assert timing["timing_schema"] == SURVEY_TIMING_SCHEMA == "agro.survey_timing/v1.1"
    assert timing["date_survey"] == "2026-09-10"
    assert timing["date_survey_source"] == "intake"
    assert timing["date_survey_answer"] == "given"
    assert timing["date_survey_model"] == "2026-09-10"
    assert timing["date_model_mismatch"] is False


@pytest.mark.fast
def test_model_transfer_divergence_is_a_flag_and_intake_wins(tmp_path):
    timing = geo.resolve_date(
        _case(tmp_path, intake_date="10.09.2026", model_date="2026-09-01", answer="given"))
    assert timing["date_survey"] == "2026-09-10"
    assert timing["date_survey_source"] == "intake"
    assert timing["date_survey_model"] == "2026-09-01"
    assert timing["date_model_mismatch"] is True


@pytest.mark.fast
def test_exif_still_beats_the_intake_date(tmp_path):
    timing = geo.resolve_date(_case(
        tmp_path, intake_date="10.09.2026", model_date="2026-09-10", answer="given",
        exif_date="2026-09-05"))
    assert timing["date_survey"] == "2026-09-05"
    assert timing["date_survey_source"] == "exif"
    assert timing["date_survey_claimed"] == "2026-09-10"
    assert timing["date_mismatch"] is True


@pytest.mark.fast
@pytest.mark.parametrize("answer, expected", ((None, "not_asked"), ("unknown", "unknown")))
def test_unknown_and_not_asked_are_distinct_states(tmp_path, answer, expected):
    timing = geo.resolve_date(_case(tmp_path, intake_date=None, model_date=None, answer=answer))
    assert timing["date_survey"] is None
    assert timing["date_survey_answer"] == expected


# ---------------------------------------------------------------- контракт


@pytest.mark.fast
def test_contract_rejects_intake_source_with_a_different_claimed_date():
    with pytest.raises(ValidationError):
        GeoSurveyTimingV1(date_survey="2026-09-10", date_survey_source="intake",
                       date_survey_claimed="2026-09-08", date_survey_answer="given")


@pytest.mark.fast
def test_contract_rejects_a_silent_model_divergence():
    with pytest.raises(ValidationError):
        GeoSurveyTimingV1(date_survey="2026-09-10", date_survey_source="intake",
                       date_survey_claimed="2026-09-10", date_survey_answer="given",
                       date_survey_model="2026-09-01", date_model_mismatch=False)


@pytest.mark.fast
def test_contract_keeps_historical_v1_0_documents_and_forbids_new_values_in_them():
    old = GeoSurveyTimingV1.model_validate({
        "timing_schema": "agro.survey_timing/v1.0", "date_survey": "2026-09-10",
        "date_survey_source": "text", "date_survey_claimed": "2026-09-10",
        "date_mismatch": False, "date_spread_days": 0,
    })
    assert old.as_json_dict()["timing_schema"] == "agro.survey_timing/v1.0"
    assert "date_survey_answer" not in old.as_json_dict()
    for extra in (
        {"date_survey_source": "intake", "date_survey_answer": "given"},
        {"date_survey_source": "text", "date_survey_model": "2026-09-10"},
    ):
        with pytest.raises(ValidationError):
            GeoSurveyTimingV1.model_validate({
                "timing_schema": "agro.survey_timing/v1.0", "date_survey": "2026-09-10",
                "date_survey_claimed": "2026-09-10", **extra,
            })


@pytest.mark.fast
def test_common_timing_contract_rejects_a_only_fields():
    # score.applicability – общий контракт: поля стороны A он не принимает,
    # так score.json с ними не пройдёт validate_score (TAILS.md, запись 18)
    for extra in ({"date_survey_answer": "unknown"}, {"date_survey_model": "2026-09-01"}):
        with pytest.raises(ValidationError):
            SurveyTimingV1.model_validate({"date_survey": "2026-09-10", "date_survey_source": "text",
                                           "date_survey_claimed": "2026-09-10", **extra})


# ---------------------------------------------------------------- SCORE


@pytest.mark.fast
@pytest.mark.parametrize("model_flag, resolved, expected", (
    (True, None, 0),
    (False, "2026-09-10", 4),
))
def test_survey_date_known_is_counted_from_the_resolved_date(model_flag, resolved, expected):
    extraction = json.loads(BASE_EXTRACTION.read_text(encoding="utf-8"))
    flags = dict(extraction["evidence_flags"], survey_date_known=model_flag)
    timing = (
        {"date_survey": resolved, "date_survey_source": "intake", "date_survey_claimed": resolved,
         "date_survey_answer": "given"}
        if resolved else {}
    )
    geo_doc = {"schema": "agro.geo/v1.0", "lat": None, "lon": None, "precision": "нет",
               "source": None, "note": "нет", "timing_schema": SURVEY_TIMING_SCHEMA, **timing}
    result = score_mod.confidence(flags, geo_doc)
    row = next(row for row in result["rows"] if row["flag"] == "survey_date_known")
    assert row["got"] == expected


@pytest.mark.fast
def test_intake_source_has_a_label_in_both_languages():
    import yaml
    for lang in ("ru", "en"):
        labels = yaml.safe_load((REPO_ROOT / "i18n" / f"{lang}.yaml").read_text(encoding="utf-8"))
        assert labels["date_source_label"].get("intake"), lang


# ---------------------------------------------------------------- пакет второго прохода


_A_ONLY_TIMING_FIELDS = ("date_survey_answer", "date_survey_model", "date_model_mismatch")


def _reasoning_ready_case(tmp_path, *, answer: str) -> Path:
    """Кейс до второго прохода: geo.json с полями v1.1, score.json и
    cropcalc.json настоящими функциями конвейера. Координаты – из геометки,
    чтобы geo.resolve не ходил в геокодер."""
    import CROPCALC

    case_dir = _case(tmp_path, intake_date="10.09.2026", model_date="2026-09-01", answer=answer)
    (case_dir / "geo_attachment.json").write_text(json.dumps({"lat": 52.0, "lon": 52.0}), encoding="utf-8")
    geo_doc = geo.resolve(case_dir)
    geo_doc.update(geo.resolve_date(case_dir))
    (case_dir / "geo.json").write_text(json.dumps(geo_doc, ensure_ascii=False), encoding="utf-8")
    extraction = json.loads((case_dir / "extraction.json").read_text(encoding="utf-8"))
    score = score_mod.score(extraction, case_dir=case_dir)
    (case_dir / "score.json").write_text(json.dumps(score, ensure_ascii=False), encoding="utf-8")
    cropcalc = CROPCALC.calc(extraction)
    cropcalc["vegetation"] = CROPCALC.calc_vegetation(extraction, None, geo_doc)
    (case_dir / "cropcalc.json").write_text(json.dumps(cropcalc, ensure_ascii=False), encoding="utf-8")
    return case_dir


def _keys(value) -> set[str]:
    if isinstance(value, dict):
        return set(value) | {k for v in value.values() for k in _keys(v)}
    if isinstance(value, list):
        return {k for v in value for k in _keys(v)}
    return set()


@pytest.mark.integration
@pytest.mark.parametrize("answer", ("given", "unknown"))
def test_a_only_date_fields_never_reach_the_reasoning_package(tmp_path, answer):
    import base64

    case_dir = _reasoning_ready_case(tmp_path, answer=answer)
    geo_doc = json.loads((case_dir / "geo.json").read_text(encoding="utf-8"))
    assert set(_A_ONLY_TIMING_FIELDS) <= set(geo_doc), "поля должны остаться в geo.json на A"
    assert geo_doc["date_model_mismatch"] is True

    request = build_request("reasoning", case_dir)
    inputs = hydrate_request(request, case_dir)
    artifacts, media = sanitize_provider_inputs(request, inputs)
    assert media == ()
    assert {item.role for item in artifacts} == {"extraction", "score", "cropcalc", "refbook"}
    for item in artifacts:
        if item.media_type != "application/json":
            continue
        keys = _keys(json.loads(base64.b64decode(item.content_base64)))
        assert not keys & set(_A_ONLY_TIMING_FIELDS), (item.role, keys & set(_A_ONLY_TIMING_FIELDS))


# ---------------------------------------------------------------- аудит Fable 21.09, пакет A
# AUDIT_fable_2026-09-21.md §3.1, §3.2, §7.1, §7.2; TAILS.md Ф15, Ф16, Ф24, Ф25.

import build_case  # noqa: E402
from extraction.CHECK_EXTRACTION import check as check_extraction  # noqa: E402

BASE_REASONING = REPO_ROOT / "fixtures" / "reasoning_kukuruza_zerno.json"


def _future(days: int = 2) -> str:
    return (datetime.now().date() + timedelta(days=days)).strftime("%d.%m.%Y")


def _draft_text(user_id) -> str:
    path = intake.draft_dir(user_id) / "text.txt"
    return path.read_text(encoding="utf-8") if path.is_file() else ""


@pytest.mark.integration
def test_future_date_in_free_text_does_not_close_the_step(api):
    # Ф24: «фото от <будущая дата>» в комментарии раньше закрывало шаг даты.
    _run(bot.handle_message_created(_photos(text=f"Подсолнечник, фото от {_future()}"), api))
    _run(bot.handle_message_callback(_callback(bot.SUBMIT_PAYLOAD, "submit"), api))
    _run(bot.handle_message_callback(_callback(bot.SUBMIT_ASIS_PAYLOAD, "asis"), api))
    assert _cases(api) == [], "кейс собран с будущей датой съёмки"
    assert SURVEY_KEY not in (intake.load_meta(USER_ID).get("fields") or {})
    assert _step_payloads(api.sent[-1][2]) == set(bot.SURVEY_DATE_PAYLOADS.values())


@pytest.mark.integration
def test_future_date_in_the_fields_reply_does_not_close_the_step(api):
    # Ф24: ответ на переспрос полей с будущей датой – то же самое.
    _run(bot.handle_message_created(_photos(), api))
    _run(bot.handle_message_callback(_callback(bot.SUBMIT_PAYLOAD, "submit"), api))
    future = _future()
    _run(bot.handle_message_created(_text(f"культура: подсолнечник\nдата съёмки: {future}"), api))
    meta = intake.load_meta(USER_ID)
    assert meta["fields"].get("культура") == "подсолнечник"
    assert SURVEY_KEY not in meta["fields"]
    assert future in _draft_text(USER_ID), "будущая дата пропала вместо того, чтобы остаться комментарием"
    _run(bot.handle_message_callback(_callback(bot.SUBMIT_PAYLOAD, "submit-2"), api))
    assert _cases(api) == []
    assert _step_payloads(api.sent[-1][2]) == set(bot.SURVEY_DATE_PAYLOADS.values())


@pytest.mark.integration
def test_unparsed_text_after_other_date_is_kept_as_comment(api):
    # Ф25: текст, не разобранный как дата, раньше выбрасывался.
    _submit_asis(api)
    _run(bot.handle_message_callback(_callback(bot.SURVEY_DATE_PAYLOADS["other"], "date"), api))
    note = "снимали позавчера у лесополосы, пятна по краю"
    _run(bot.handle_message_created(_text(note), api))
    assert _step_payloads(api.sent[-1][2]) == set(bot.SURVEY_DATE_PAYLOADS.values())
    assert note in _draft_text(USER_ID)
    assert intake.load_meta(USER_ID).get("survey_date_answer") is None


@pytest.mark.integration
def test_attachments_sent_with_the_date_reply_are_ingested(api):
    # Ф25: фото в одном сообщении с ответом на «Другая дата» раньше не скачивались.
    _submit_asis(api)
    _run(bot.handle_message_callback(_callback(bot.SURVEY_DATE_PAYLOADS["other"], "date"), api))
    past = (datetime.now().date() - timedelta(days=4)).strftime("%d.%m.%Y")
    message = _photos(n=1, text=past)
    message["message"]["body"]["attachments"][0]["payload"]["url"] = "https://invalid/9"
    _run(bot.handle_message_created(message, api))
    meta = intake.load_meta(USER_ID)
    assert meta["survey_date_answer"] == "given" and meta["fields"][SURVEY_KEY] == past
    assert meta["photos"] == 4, "кадр из сообщения с датой потерян"


@pytest.mark.integration
def test_two_digit_year_is_accepted_after_other_date(api):
    _submit_asis(api)
    _run(bot.handle_message_callback(_callback(bot.SURVEY_DATE_PAYLOADS["other"], "date"), api))
    past = datetime.now().date() - timedelta(days=3)
    _run(bot.handle_message_created(_text(past.strftime("%d.%m.%y")), api))
    assert intake.load_meta(USER_ID)["fields"][SURVEY_KEY] == past.strftime("%d.%m.%Y")


@pytest.mark.fast
def test_unknown_is_not_overridden_by_the_model_date(tmp_path):
    # Ф15, решение владельца 21.09: «не знаю» не перебивается переносом модели.
    timing = geo.resolve_date(_case(tmp_path, intake_date=None, model_date="2026-09-07", answer="unknown"))
    assert timing["date_survey"] is None
    assert timing["date_survey_source"] is None
    assert timing["date_survey_answer"] == "unknown"
    assert timing["date_survey_model"] is None


@pytest.mark.fast
def test_not_asked_still_takes_the_model_date_from_free_text(tmp_path):
    # Исторический или ручной кейс без шага даты – как было.
    timing = geo.resolve_date(_case(tmp_path, intake_date=None, model_date="2026-09-07", answer=None))
    assert timing["date_survey"] == "2026-09-07"
    assert timing["date_survey_source"] == "text"
    assert timing["date_survey_answer"] == "not_asked"


def _geo_json(case_dir: Path) -> dict:
    result = geo.resolve(case_dir)
    result.update(geo.resolve_date(case_dir))
    (case_dir / "geo.json").write_text(json.dumps(result, ensure_ascii=False), encoding="utf-8")
    return result


def _built(case_dir: Path) -> tuple[dict, dict]:
    extraction = json.loads((case_dir / "extraction.json").read_text(encoding="utf-8"))
    score = score_mod.score(extraction, case_dir=case_dir)
    (case_dir / "score.json").write_text(json.dumps(score, ensure_ascii=False), encoding="utf-8")
    reasoning = json.loads(BASE_REASONING.read_text(encoding="utf-8"))
    return score, build_case.build(reasoning, score, case_dir)


@pytest.mark.fast
def test_unknown_case_has_no_lag_and_no_document_date(tmp_path):
    # Ф15 ниже по потоку: ни SCORE, ни build_case не подставляют дату модели.
    case_dir = _case(tmp_path, intake_date=None, model_date="2026-09-07", answer="unknown")
    _geo_json(case_dir)
    score, case = _built(case_dir)
    assert score["applicability"]["level"] == "не определена"
    assert score["applicability"]["lag_days"] is None
    assert score["confidence"]["rows"][9]["flag"] == "survey_date_known"
    assert score["confidence"]["rows"][9]["got"] == 0
    assert case["meta"]["date_survey"] is None
    assert case["verdict"]["applicability"]["level"] == "не определена"


@pytest.mark.fast
def test_survey_date_after_the_intake_date_is_not_applicable(tmp_path):
    # Ф16: раньше «-8 сут., выводы применимы».
    case_dir = _case(tmp_path, intake_date="20.09.2026", model_date="2026-09-20", answer="given")
    _geo_json(case_dir)
    score, case = _built(case_dir)
    applicability = score["applicability"]
    assert applicability["level"] == "не определена"
    assert applicability["lag_days"] == -10
    assert "позже даты обращения" in applicability["note"]
    assert "позже даты обращения" in case["verdict"]["applicability"]["note"]
    assert case["meta"]["urgency"] == case["meta"]["urgency"]  # ключ уровня существует


@pytest.mark.fast
def test_check_extraction_rejects_a_survey_date_after_the_intake_date(tmp_path):
    case_dir = _case(tmp_path, intake_date=None, model_date="2026-09-20", answer=None)
    (case_dir / "photos").mkdir()
    for name in ("paper.jpg", "field.jpg", "row.jpg", "split.jpg", "ruler.jpg", "frame.jpg"):
        (case_dir / "photos" / name).write_bytes(_jpeg(3))
    problems = check_extraction(str(case_dir / "extraction.json"))
    assert any("позже даты обращения" in p for p in problems), problems
    extraction = json.loads((case_dir / "extraction.json").read_text(encoding="utf-8"))
    extraction["timing"]["date_survey"]["value"] = "2026-09-01"
    extraction["timing"]["lag_days"] = -3
    (case_dir / "extraction.json").write_text(json.dumps(extraction, ensure_ascii=False), encoding="utf-8")
    problems = check_extraction(str(case_dir / "extraction.json"))
    assert any("отрицательный лаг" in p for p in problems), problems
