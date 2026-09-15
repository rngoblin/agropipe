"""Граница отвергает пакет с листком (слот paper), где бы он ни лежал.

AUDIT.md, К3, задача Б. Два рубежа в момент сборки пакета
(ServerAClient._bundle_for_request):

1. учёт: кейс собран приёмом, assembly.json совпадает с копией в
   .state/case-assembly/, учёт медиа (media_provenance.json, исходники,
   photo_hashes.json) цел – подброшенный в photos/ файл не проходит;
2. слот: ни исходник, ни рабочий файл кадра не совпадает с листком из
   media_slots (assembly.json и копии в .state).

Нарушение – отказ всего пакета (PrivacyError) с записью причины в журнал
приватности, а не молчаливое исключение файла.

Проба – prepare_privacy_preview: локальная сборка пакета без отправки.
"""
from __future__ import annotations

import io
import json
import shutil
from datetime import datetime, timezone
from pathlib import Path

import pytest
from PIL import Image

import intake
import media_retention
from intake_case_builder import build_intake_case
from llm_execution import build_request
from server_boundary.errors import PrivacyError
from server_boundary.privacy_evidence import PrivacyEvidenceStore
from server_boundary.server_a import ServerAClient


INTAKE_MD = (
    "съёмка: 10.09.2026\n"
    "обращение: 10.09.2026\n"
    "тип: оценка_состояния\n"
    "культура: кукуруза\n"
)


def _jpeg(color: tuple[int, int, int]) -> bytes:
    buffer = io.BytesIO()
    Image.new("RGB", (48, 48), color=color).save(buffer, format="JPEG", quality=95)
    return buffer.getvalue()


PAPER = _jpeg((240, 240, 20))


def _client() -> ServerAClient:
    return ServerAClient(
        signing_key_id="a-paper-slot",
        signing_secret=b"a-paper-slot-test-secret-32bytes",
        b_verification_keys={"b-paper-slot": b"b-paper-slot-test-secret-32bytes"},
    )


def _case(tmp_path: Path) -> Path:
    return build_intake_case(
        tmp_path / "cases",
        "paper_slot_case",
        photos=[(f"{i:03d}.jpg", _jpeg((40 * i, 30, 200 - 40 * i))) for i in (1, 2, 3)],
        paper_sheets=[("001.jpg", PAPER)],
        files={"intake.md": INTAKE_MD},
    )


def _preview(case_dir: Path) -> dict:
    request = build_request(
        "extraction", case_dir,
        request_id="req_" + "1" * 32,
        created_at=datetime(2026, 9, 15, tzinfo=timezone.utc),
    )
    return _client().prepare_privacy_preview(request, case_dir)


def _assembly(case_dir: Path) -> dict:
    return json.loads((case_dir / "assembly.json").read_text(encoding="utf-8"))


def _write_assembly(case_dir: Path, payload: dict) -> None:
    (case_dir / "assembly.json").write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")


# ---------------------------------------------------------------- поломки данных


def _paper_in_photos_with_slot(case_dir: Path) -> None:
    """Листок положен прямо в photos/, строка слота в манифесте указывает на него."""
    (case_dir / "photos" / "004.jpg").write_bytes(PAPER)
    assembly = _assembly(case_dir)
    assembly["media_slots"][0]["path"] = "photos/004.jpg"
    _write_assembly(case_dir, assembly)


def _paper_renamed_to_002(case_dir: Path) -> None:
    """Листок переименован в 002.jpg поверх кадра, строка слота осталась."""
    shutil.move(case_dir / "paper_sheet" / "001.jpg", case_dir / "photos" / "002.jpg")


def _manifest_row_deleted(case_dir: Path) -> None:
    """Строка слота удалена из assembly.json, файл листка лежит в photos/."""
    (case_dir / "photos" / "004.jpg").write_bytes(PAPER)
    assembly = _assembly(case_dir)
    assembly["media_slots"] = []
    _write_assembly(case_dir, assembly)


def _coordinated_forgery(case_dir: Path) -> None:
    """Согласованная подделка: листок проведён в photos/ через учёт приёма
    (исходник, media_provenance, photo_hashes), assembly.json переписан под
    четыре кадра и без строки слота. Копия в .state не тронута."""
    intake.append_photo_to_case(case_dir, PAPER, "jpg")
    assembly = _assembly(case_dir)
    assembly["photos"] = 4
    assembly["media_slots"] = []
    assembly["media_invariants"] = media_retention.validate_media_invariants(
        case_dir, expected_photos=4, expected_voice=0
    )
    _write_assembly(case_dir, assembly)


def _paper_appended_through_intake(case_dir: Path) -> None:
    """Листок проведён в кадры законным досыланием приёма: учёт, счётчики и
    копия в .state согласованы, строка слота на месте. Ловит только рубеж 2 –
    сравнение хешей кадров с листком."""
    intake.append_photo_to_case(case_dir, PAPER, "jpg")
    intake.refresh_committed_media_invariants(case_dir)


FORGERIES = {
    "листок в photos/ со слотом paper": _paper_in_photos_with_slot,
    "листок переименован в 002.jpg": _paper_renamed_to_002,
    "строка манифеста удалена": _manifest_row_deleted,
    "согласованная подделка, .state не тронута": _coordinated_forgery,
    "листок проведён досыланием приёма": _paper_appended_through_intake,
}


@pytest.mark.privacy
def test_clean_intake_case_is_admitted(tmp_path):
    case_dir = _case(tmp_path)
    preview = _preview(case_dir)
    assert len(preview["media"]) == 3


@pytest.mark.privacy
def test_legit_append_through_intake_window_is_admitted(tmp_path):
    case_dir = _case(tmp_path)
    intake.append_photo_to_case(case_dir, _jpeg((10, 120, 10)), "jpg")
    intake.refresh_committed_media_invariants(case_dir)
    preview = _preview(case_dir)
    assert len(preview["media"]) == 4


@pytest.mark.privacy
@pytest.mark.parametrize("forgery", list(FORGERIES), ids=list(FORGERIES))
def test_paper_sheet_forgery_rejects_whole_bundle(tmp_path, forgery):
    case_dir = _case(tmp_path)
    FORGERIES[forgery](case_dir)
    with pytest.raises(PrivacyError):
        _preview(case_dir)
    assert not (case_dir / "outbound_bundles").exists() or not any((case_dir / "outbound_bundles").rglob("*.json"))
    reasons = {code for row in PrivacyEvidenceStore(case_dir).list() for code in row["reason_codes"]}
    assert "outbound_media_not_admissible" in reasons, reasons
