from __future__ import annotations

import copy
import io
import json
import re
from datetime import datetime, timezone
from pathlib import Path

import pytest
from PIL import Image

from intake_case_builder import build_intake_case, solid_jpeg
from state_atomicity import atomic_write_text, sha256_file
from artifact_contracts import validate_extraction
from llm_execution import build_request
from llm_execution.contracts import StageName
from server_boundary.bundle import OutboundBundleStore, build_outbound_bundle
from server_boundary.contracts import SanitizedArtifactV1
from server_boundary.errors import PrivacyError
from server_boundary.privacy import (
    ResultPrivacyError,
    TEXT_SANITIZER_VERSION,
    assert_result_privacy,
    encode_content,
    result_privacy_evidence,
    sanitize_intake_with_evidence,
    sanitize_transcript_with_evidence,
)
from server_boundary.privacy_evidence import (
    AUTO_CLEAR,
    PRIVACY_REVIEW_REQUIRED,
    PrivacyEvidenceStore,
)
from server_boundary.security import sha256_bytes
from server_boundary.server_a import ServerAClient
from scripts.replay_privacy_case import replay


A_SECRET = b"a" * 32
B_SECRET = b"b" * 32


def _redact_intake(text: str, case_id: str = "case_new"):
    return sanitize_intake_with_evidence(
        text.encode("utf-8"),
        case_id,
        source_revision="sha256:" + "1" * 64,
        stage="extraction",
        created_at=datetime(2026, 9, 13, 12, 0, tzinfo=timezone.utc),
    )


@pytest.mark.privacy
@pytest.mark.parametrize(
    "identity",
    (
        "ООО Ромашка",
        "ООО «Ромашка Агро»",
        "ИП",
        "ИП Иванов",
        "Хозяйство",
        "хозяйство Заря",
    ),
)
def test_synthetic_organization_fixture_set(identity):
    content, _, evidence = _redact_intake(
        f"культура: кукуруза\n\n{identity}; влажность 18 %.\n"
    )
    assert evidence.disposition == AUTO_CLEAR
    assert "[ORGANIZATION]" in content.decode("utf-8")
    assert not evidence.findings_after


@pytest.mark.privacy
def test_org_markers_multiple_identities_and_agronomic_facts_are_redacted():
    content, _, evidence = _redact_intake(
        "культура: кукуруза\nфаза: BBCH 83\n\n"
        "ООО Ромашка и ИП Иванов: влажность 18 %, междурядья 70 см. "
        "Хозяйство «Заря» сообщило об осадках 12 мм.\n"
    )
    text = content.decode("utf-8")

    assert evidence.disposition == AUTO_CLEAR
    assert not evidence.findings_after
    assert "ООО" not in text
    assert "ИП" not in text
    assert "Ромашка" not in text
    assert "Иванов" not in text
    assert "Заря" not in text
    assert text.count("[ORGANIZATION]") == 3
    assert "влажность 18 %" in text
    assert "междурядья 70 см" in text
    assert "осадках 12 мм" in text
    assert {row.category for row in evidence.redacted_spans} == {"organization"}
    serialized = json.dumps(evidence.as_dict(), ensure_ascii=False)
    assert "Ромашка" not in serialized
    assert "Иванов" not in serialized
    assert "Заря" not in serialized


@pytest.mark.privacy
def test_mixed_identity_crop_date_symptoms_and_treatment_preserves_agronomy_deterministically():
    raw = (
        "культура: кукуруза\n\nВ хозяйстве ООО Ромашка кукуруза посеяна "
        "12 мая; листья желтеют; обработка гербицидом 20 мая. "
        "Иван Петров и Пётр Сидоров осмотрели растения.\n"
    )
    first, _, first_evidence = _redact_intake(raw)
    second, _, second_evidence = _redact_intake(raw)
    text = first.decode("utf-8")

    assert first == second
    assert first_evidence.as_dict() == second_evidence.as_dict()
    assert text.count("[PERSON]") == 2
    assert "[ORGANIZATION]" in text
    for fact in (
        "кукуруза посеяна 12 мая",
        "листья желтеют",
        "обработка гербицидом 20 мая",
    ):
        assert fact in text


@pytest.mark.privacy
def test_dosed_seed_products_survive_but_adjacent_identifiers_are_redacted():
    raw = (
        "культура: озимая пшеница\nхозяйство: КФХ Тестовое\n\n"
        "обработка семян: Янтари Семена А — 0,5 л/т; "
        "Янтари Семена Б — 0,5 л/т; Суперфосфор — 1,0 л/т; "
        "Триагро — 0,25 л/т; Тиара — 0,5 л/т; "
        "Гуми-20М Б 5:6:9 — 0,25 л/т; Альбит — 0,05 л/т; "
        "агроном Иван Петров; контакт agronom@example.org; "
        "общий расход препаратов — 3,05 л/т; рабочий раствор — 9 л/т.\n"
    )
    content, _, evidence = _redact_intake(raw)
    text = content.decode("utf-8")
    for product in (
        "Янтари Семена А — 0,5 л/т", "Янтари Семена Б — 0,5 л/т",
        "Суперфосфор — 1,0 л/т", "Триагро — 0,25 л/т",
        "Тиара — 0,5 л/т", "Гуми-20М Б 5:6:9 — 0,25 л/т",
        "Альбит — 0,05 л/т",
    ):
        assert product in text
    assert "общий расход препаратов — 3,05 л/т" in text
    assert "рабочий раствор — 9 л/т" in text
    assert "Иван Петров" not in text
    assert "agronom@example.org" not in text
    assert "Тестовое" not in text
    assert "[PERSON]" in text and "[CONTACT]" in text
    assert evidence.disposition == AUTO_CLEAR


@pytest.mark.privacy
@pytest.mark.parametrize("line", (
    "Янтари Семена А — 0,5 л/т; агроном Иван Петров.",
    "обработка семян: Янтари Семена А; агроном Иван Петров.",
    "обработка семян: Янтари Семена А — без дозы; агроном Иван Петров.",
))
def test_product_exception_requires_complete_seed_treatment_context(line):
    content, _, _ = _redact_intake("культура: пшеница\n\n" + line + "\n")
    assert "Янтари Семена" not in content.decode("utf-8")


@pytest.mark.privacy
def test_seed_product_context_does_not_protect_nearby_private_details():
    raw = (
        "культура: пшеница\n\n"
        "обработка семян: Янтари Семена А — 0,5 л/т; "
        "агроном Иван Петров; КФХ «Тестовое поле»; "
        "телефон +7 912 345-67-89; email agronom@example.org; "
        "поле Северное; case_new.\n"
    )
    content, _, evidence = _redact_intake(raw)
    text = content.decode("utf-8")
    assert "Янтари Семена А — 0,5 л/т" in text
    for private in ("Иван Петров", "Тестовое поле", "912", "example.org", "Северное", "case_new"):
        assert private not in text
    assert "[PERSON]" in text
    assert "[ORGANIZATION]" in text
    assert "[CONTACT]" in text
    assert "[FIELD]" in text
    assert "[A_ONLY_ID]" in text
    assert evidence.disposition == AUTO_CLEAR


@pytest.mark.privacy
def test_false_positive_like_word_is_unchanged():
    content, _, evidence = _redact_intake(
        "культура: кукуруза\n\nКипение раствора не наблюдалось; pH 5.5.\n"
    )
    assert evidence.disposition == AUTO_CLEAR
    assert "Кипение раствора не наблюдалось" in content.decode("utf-8")
    assert not evidence.redacted_spans


@pytest.mark.privacy
def test_agronomic_decimal_pair_is_preserved_but_precise_coordinates_are_redacted():
    content, _, evidence = _redact_intake(
        "культура: кукуруза\n\nТемпературы 18.5, 20.5 °C; точка 55.7558, 37.6173.\n"
    )
    text = content.decode("utf-8")
    assert evidence.disposition == AUTO_CLEAR
    assert "18.5, 20.5" in text
    assert "55.7558" not in text
    assert "[LOCATION]" in text


@pytest.mark.privacy
def test_short_numeric_sowing_date_is_not_a_phone_candidate():
    content, _, evidence = _redact_intake(
        "культура: подсолнечник\n\nдата сева: 06.06.25; норма 65 000 шт/га.\n"
    )
    text = content.decode("utf-8")
    assert evidence.disposition == AUTO_CLEAR
    assert "дата сева: 06.06.25" in text
    assert "65 000 шт/га" in text
    assert "[CONTACT]" not in text


@pytest.mark.privacy
def test_person_field_address_and_contacts_use_canonical_placeholders():
    raw = (
        "Иван Петров осмотрел поле Северное. Телефон +7 912 345-67-89, "
        "почта agronom@example.org, адрес: село Рассветное."
    ).encode("utf-8")
    content, evidence = sanitize_transcript_with_evidence(
        raw,
        {},
        "case_new",
        source_revision="sha256:" + "2" * 64,
        stage="extraction",
        created_at=datetime(2026, 9, 13, 12, 1, tzinfo=timezone.utc),
    )
    text = content.decode("utf-8")

    assert evidence.disposition == AUTO_CLEAR
    assert not evidence.findings_after
    assert "[PERSON]" in text
    assert "[FIELD]" in text
    assert text.count("[CONTACT]") == 2
    assert "[ADDRESS]" in text
    for private in ("Иван Петров", "Северное", "912", "example.org", "Рассветное"):
        assert private not in text


@pytest.mark.privacy
def test_detailed_district_is_a_only_while_coarse_region_and_agronomy_remain():
    content, _, evidence = _redact_intake(
        "культура: подсолнечник\n\nБашкортостан, Чишминский район, "
        "влажность 18 %, NPKS 100 кг/га.\n"
    )
    text = content.decode("utf-8")
    assert evidence.disposition == AUTO_CLEAR
    assert "Башкортостан" in text
    assert "Чишминский район" not in text
    assert "[ADDRESS]" in text
    assert "влажность 18 %" in text
    assert "NPKS 100 кг/га" in text


@pytest.mark.privacy
def test_generic_farm_marker_false_positive_is_safely_rewritten():
    content, _, evidence = _redact_intake(
        "культура: пшеница\n\nХозяйство использует NPK 16-16-16, 150 кг/га.\n"
    )
    assert evidence.disposition == AUTO_CLEAR
    assert "[ORGANIZATION] использует NPK 16-16-16, 150 кг/га" in content.decode("utf-8")


@pytest.mark.privacy
def test_known_farm_placeholder_is_not_reflagged_by_legacy_rescan():
    content, _, evidence = _redact_intake(
        "культура: кукуруза\n"
        "хозяйство: ООО Рассвет\n"
        "поле: Северное\n"
        "отправитель: Иван Петров\n\n"
        "Иван Петров осмотрел поле Северное хозяйства ООО Рассвет. "
        "Влажность 18 %, междурядья 70 см.\n"
    )
    text = content.decode("utf-8")

    assert evidence.disposition == AUTO_CLEAR
    assert not evidence.findings_after
    assert "[CLIENT]" in text
    assert "[FIELD]" in text
    assert "[FARM]" in text
    assert "Влажность 18 %" in text
    assert "междурядья 70 см" in text


@pytest.mark.privacy
def test_unresolved_sensitive_value_persists_fail_closed_without_bundle_or_raw_log(tmp_path):
    case_dir = build_intake_case(
        tmp_path / "cases",
        "case_hold",
        photos=[("field.jpg", solid_jpeg((16, 16), (20, 50, 80)))],
        files={"intake.md": "культура: кукуруза\n\napi_key=TOPSECRET123456, влажность 18 %.\n"},
    )
    request = build_request("extraction", case_dir)
    client = ServerAClient(
        signing_key_id="a-current",
        signing_secret=A_SECRET,
        b_verification_keys={"b-current": B_SECRET},
    )

    with pytest.raises(PrivacyError, match="A-side review"):
        client.prepare_privacy_preview(request, case_dir)

    records = PrivacyEvidenceStore(case_dir).list()
    assert len(records) == 1
    assert records[0]["disposition"] == PRIVACY_REVIEW_REQUIRED
    assert records[0]["scan_after"] == "PASS"
    assert records[0]["reason_codes"] == ["secret_metadata"]
    assert "TOPSECRET" not in records[0]["sanitized_text"]
    assert not (case_dir / "remote_bundles").exists()
    assert not (case_dir / "remote_jobs").exists()
    timeline = (case_dir / "privacy_timeline.jsonl").read_text(encoding="utf-8")
    event = json.loads(timeline)
    assert event["event_type"] == "privacy_redaction_hold"
    assert event["fail_closed"] is True
    assert event["outbound_bundle_created"] is False
    assert event["provider_dispatched"] is False
    assert "TOPSECRET" not in timeline


@pytest.mark.privacy
def test_invalid_utf8_has_exact_raw_hash_and_durable_hold(tmp_path):
    raw = b"\xff\xfeprivate"
    case_dir = build_intake_case(
        tmp_path / "cases",
        "case_invalid_utf8",
        photos=[("field.jpg", solid_jpeg((16, 16), (20, 50, 80)))],
        files={"intake.md": raw},
    )
    request = build_request("extraction", case_dir)
    client = ServerAClient(
        signing_key_id="a-current",
        signing_secret=A_SECRET,
        b_verification_keys={"b-current": B_SECRET},
    )

    with pytest.raises(PrivacyError):
        client.prepare_privacy_preview(request, case_dir)

    record = PrivacyEvidenceStore(case_dir).list()[0]
    assert record["role"] == "intake"
    assert record["raw_text_sha256"] == sha256_bytes(raw)
    assert record["reason_codes"] == ["invalid_utf8"]
    assert record["disposition"] == PRIVACY_REVIEW_REQUIRED
    assert not (case_dir / "remote_bundles").exists()


@pytest.mark.privacy
def test_materialize_rejects_unscanned_text_even_with_valid_bundle_hash(tmp_path):
    unsafe = "ООО Ромашка"
    artifact = SanitizedArtifactV1(
        position=1,
        role="intake",
        media_type="text/plain",
        content_base64=encode_content(unsafe.encode("utf-8")),
        size_bytes=len(unsafe.encode("utf-8")),
        sha256=sha256_bytes(unsafe.encode("utf-8")),
        sanitizer_version=TEXT_SANITIZER_VERSION,
    )
    bundle = build_outbound_bundle(
        stage=StageName.EXTRACTION,
        source_revision_hash="sha256:" + "3" * 64,
        artifacts=(artifact,),
        media=(),
        created_at=datetime(2026, 9, 13, tzinfo=timezone.utc),
    )
    case_dir = tmp_path / "case"
    case_dir.mkdir()
    with pytest.raises(PrivacyError):
        OutboundBundleStore(case_dir).materialize(bundle)
    assert not (case_dir / "remote_bundles").exists()


@pytest.mark.privacy
def test_original_media_is_immutable_and_linked_to_working_and_outbound_hashes(tmp_path):
    image_path = Path("customer-name-gps.jpg")
    image = Image.new("RGB", (32, 24), color=(20, 90, 40))
    exif = Image.Exif()
    exif[315] = "Private Photographer"
    buffer = io.BytesIO()
    image.save(buffer, "JPEG", exif=exif)
    original_bytes = buffer.getvalue()

    # кейс через настоящую сборку приёма: она же вызывает intake._collect_photos
    case_dir = build_intake_case(
        tmp_path / "cases",
        "case_new",
        photos=[(image_path.name, original_bytes)],
    )
    photos = case_dir / "photos"
    assembly = json.loads((case_dir / "assembly.json").read_text(encoding="utf-8"))
    rendered_intake = (case_dir / "intake.md").read_text(encoding="utf-8")
    atomic_write_text(
        case_dir / "intake.md",
        "съёмка: 13.09.2026\nкультура: кукуруза\n\nВлажность 18 %.\n",
        expected_sha256=sha256_file(case_dir / "intake.md"),
    )

    assert assembly["photos"] == 1
    assert re.search(r"^exif:\s+есть$", rendered_intake, re.M)
    provenance = json.loads((case_dir / "media_provenance.json").read_text())
    row = provenance["items"][0]
    original_blob = case_dir / row["original_blob"]
    assert original_blob.read_bytes() == original_bytes
    assert row["original_sha256"] == "sha256:" + sha256_bytes(original_bytes).removeprefix("sha256:")
    assert original_blob.stat().st_mode & 0o777 == 0o400
    assert (photos / image_path.name).read_bytes() != original_bytes
    with Image.open(photos / image_path.name) as working:
        assert len(working.getexif()) == 0

    request = build_request("extraction", case_dir)
    client = ServerAClient(
        signing_key_id="a-current",
        signing_secret=A_SECRET,
        b_verification_keys={"b-current": B_SECRET},
    )
    preview = client.prepare_privacy_preview(request, case_dir)
    after = json.loads((case_dir / "media_provenance.json").read_text())["items"][0]
    assert after["working_sha256"] == request.ordered_media[0].sha256
    assert after["outbound_derivatives"][0]["bundle_sha256"] == preview["bundle_sha256"]
    assert after["outbound_derivatives"][0]["sanitized_sha256"] == preview["media"][0]["sha256"]
    assert original_blob.read_bytes() == original_bytes
    bundle_json = next((case_dir / "remote_bundles").glob("[0-9a-f]*/bundle.json")).read_text()
    assert "customer-name-gps" not in bundle_json
    assert "Private Photographer" not in bundle_json


@pytest.mark.privacy
def test_historical_case_without_intake_provenance_is_rejected_and_not_backfilled(tmp_path):
    """AUDIT.md, К3, задача Б, решение владельца (вариант а, без исключений):
    исторический кейс без учёта приёма граница отвергает целиком – в том
    числе предпросмотр приватности. Учёт задним числом не дописывается."""
    case_dir = tmp_path / "historical_case"
    photos = case_dir / "photos"
    photos.mkdir(parents=True)
    Image.new("RGB", (16, 16), color=(50, 60, 70)).save(photos / "field.jpg", "JPEG")
    (case_dir / "intake.md").write_text("культура: кукуруза\n", encoding="utf-8")
    request = build_request("extraction", case_dir)
    client = ServerAClient(
        signing_key_id="a-current",
        signing_secret=A_SECRET,
        b_verification_keys={"b-current": B_SECRET},
    )
    with pytest.raises(PrivacyError):
        client.prepare_privacy_preview(request, case_dir)
    assert not (case_dir / "original_media").exists()
    assert not (case_dir / "media_provenance.json").exists()
    assert not (case_dir / "remote_bundles").exists()
    reasons = {code for row in PrivacyEvidenceStore(case_dir).list() for code in row["reason_codes"]}
    assert "outbound_media_not_admissible" in reasons


@pytest.mark.privacy
def test_counterfactual_replay_uses_copy_and_preserves_source_tree(tmp_path):
    source = tmp_path / "history" / "2026-09-13_001"
    photos = source / "photos"
    photos.mkdir(parents=True)
    Image.new("RGB", (16, 16), color=(50, 60, 70)).save(photos / "field.jpg", "JPEG")
    (source / "intake.md").write_text(
        "культура: кукуруза\n\nООО Ромашка: листья желтеют, обработка 20 мая.\n",
        encoding="utf-8",
    )
    copy = tmp_path / "replay" / source.name

    result = replay(source, copy)

    assert result["source_unchanged"] is True
    assert result["source_tree_sha256_before"] == result["source_tree_sha256_after"]
    assert result["result"] == AUTO_CLEAR
    assert result["provider_calls"] == 0
    assert result["remote_jobs_created"] == 0
    assert result["evidence"][0]["scan_after"] == "PASS"
    assert "organization" in result["evidence"][0]["redaction_categories"]
    preview = result["sanitized_previews"][0]["content"]
    assert "ООО Ромашка" not in preview
    assert "листья желтеют" in preview
    assert "обработка 20 мая" in preview
    assert not (source / "privacy_redactions").exists()


@pytest.mark.privacy
def test_whitelisted_mixed_headers_redact_identity_and_preserve_measurable_agronomy():
    raw = (
        "съёмка: 14.09.2026\n"
        "культура: кукуруза для ООО Ромашка\n"
        "фаза: BBCH 83, листья желтеют\n"
        "дата сева: 12.05.2026\n"
        "предшественник: озимая пшеница\n"
        "обработки сезона: гербицид 20 мая, 1,2 л/га\n"
        "норма высева: 65 000 семян/га\n"
        "цель уборки: зерно\n"
        "подсчёты: 6,8 растения/м²\n\n"
        "В поле Северное симптомы появились 10 сентября.\n"
    )
    first, _, evidence = _redact_intake(raw)
    second, _, second_evidence = _redact_intake(raw)
    text = first.decode("utf-8")

    assert first == second
    assert evidence.as_dict() == second_evidence.as_dict()
    assert evidence.disposition == AUTO_CLEAR
    assert not evidence.findings_after
    assert "Ромашка" not in text and "Северное" not in text
    assert "[ORGANIZATION]" in text and "[FIELD]" in text
    for fact in (
        "кукуруза",
        "BBCH 83",
        "листья желтеют",
        "12.05.2026",
        "озимая пшеница",
        "гербицид 20 мая, 1,2 л/га",
        "65 000 семян/га",
        "зерно",
        "6,8 растения/м2",
        "симптомы появились 10 сентября",
    ):
        assert fact in text


@pytest.mark.privacy
def test_result_safe_neutral_agronomic_prose_and_false_positive_terms_pass():
    payload = {
        "note": (
            "Хозяйство осмотрело поле: растение находится в фазе BBCH 83; "
            "кипение раствора не наблюдалось, норма 1,2 л/га."
        )
    }
    assert result_privacy_evidence(StageName.EXTRACTION, payload) is None
    assert_result_privacy(StageName.EXTRACTION, payload)


@pytest.mark.privacy
@pytest.mark.parametrize(
    ("text", "category"),
    (
        ("Материал подготовило ООО Ромашка.", "organization"),
        # «Осмотр провёл Иван Петров.» – класс person на ответе модели с 21.09
        # предупреждение, не отказ (tests/test_result_name_heuristic.py).
        ("Участок находится в Кетовском районе.", "address"),
        ("Ответ направить agronom@example.org.", "email"),
        ("На бумажке OCR: КФХ Иванов.", "organization"),
        ("Описание относится к [FIELD].", "placeholder_echo"),
    ),
)
def test_result_identity_classes_fail_closed_with_content_free_location(text, category):
    payload = {"observations": [{"note": text}]}
    evidence = result_privacy_evidence(StageName.EXTRACTION, payload)

    assert evidence is not None
    assert evidence.finding_count >= 1
    finding = next(row for row in evidence.findings if row.category == category)
    assert finding.json_path == "$.observations[0].note"
    assert finding.schema_field == "note"
    assert finding.stage == StageName.EXTRACTION
    assert finding.value_type == "string"
    assert finding.value_length == len(text)
    serialized = json.dumps(evidence.model_dump(mode="json", by_alias=True), ensure_ascii=False)
    assert text not in serialized
    with pytest.raises(ResultPrivacyError):
        assert_result_privacy(StageName.EXTRACTION, payload)


@pytest.mark.privacy
def test_offline_valid_extraction_free_text_surface_is_located_field_by_field():
    base = json.loads(
        (Path(__file__).parents[1] / "fixtures/extraction_kukuruza_zerno.json").read_text(
            encoding="utf-8"
        )
    )
    base["field_context"]["treatments"] = [{
        "what": "гербицид",
        "value": "1,2 л/га",
        "note": "обработка 20 мая",
        "confidence": 1,
        "source": "text",
    }]
    base["raw_tensions"] = [{
        "a": "obs_01",
        "b": "obs_02",
        "fact": "признаки относятся к разному времени",
        "note": "нужен повторный осмотр",
    }]
    assert validate_extraction(base) == base
    assert_result_privacy(StageName.EXTRACTION, base)

    surfaces = (
        (("identification", "crop", "basis"), "$.identification.crop.basis"),
        (("identification", "stand_state", "value"), "$.identification.stand_state.value"),
        (("field_context", "treatments", 0, "note"), "$.field_context.treatments[0].note"),
        (("counts", 0, "how"), "$.counts[0].how"),
        (("frames", 0, "quality_note"), "$.frames[0].quality_note"),
        (("observations", 0, "appearance"), "$.observations[0].appearance"),
        (("checked_absent", 0, "note"), "$.checked_absent[0].note"),
        (("not_checked", 0, "why"), "$.not_checked[0].why"),
        (("raw_tensions", 0, "fact"), "$.raw_tensions[0].fact"),
        (("gaps", 0), "$.gaps[0]"),
        (("followup_question",), "$.followup_question"),
        (("media_meta", "note"), "$.media_meta.note"),
    )
    rejected = "Материал относится к ООО Ромашка."
    for keys, expected_path in surfaces:
        payload = copy.deepcopy(base)
        target = payload
        for key in keys[:-1]:
            target = target[key]
        target[keys[-1]] = rejected
        assert validate_extraction(payload) == payload
        evidence = result_privacy_evidence(StageName.EXTRACTION, payload)
        assert evidence is not None
        assert any(
            row.json_path == expected_path and row.category == "organization"
            for row in evidence.findings
        )
        assert rejected not in json.dumps(
            evidence.model_dump(mode="json", by_alias=True), ensure_ascii=False
        )
