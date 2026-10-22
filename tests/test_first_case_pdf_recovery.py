"""Offline recovery of owner-supplied seed treatment in the assembled report."""
from __future__ import annotations

import json
import subprocess
from pathlib import Path

import pytest

from artifact_contracts import ArtifactContractError
from build_case import build_farm, owner_treatment_history
from first_case_treatments import EXPECTED, project
from i18n.loader import load_lang
from template.case_schema import Case
from template.render import render


def _history_case(tmp_path: Path) -> Path:
    case_dir = tmp_path / "2026-10-20_001"
    case_dir.mkdir()
    raw = ("обработка семян: " + "; ".join(
        f"{name} — {dose} л/т" for name, dose in EXPECTED
    ) + "\n").encode()
    (case_dir / "intake.md").write_bytes(raw)
    projected, _ = project(raw, case_dir.name)
    (case_dir / "treatment_history.md").write_bytes(projected)
    return case_dir


@pytest.mark.fast
def test_verified_owner_history_preserves_exact_pairs_and_provenance(tmp_path):
    case_dir = _history_case(tmp_path)
    original = (case_dir / "treatment_history.md").read_bytes()
    result = owner_treatment_history(case_dir, {"field_context": {"treatments": []}}, "ru")
    assert result["provenance"] == "owner-provided"
    assert result["intake_sha256"].startswith("sha256:")
    assert result["projection_sha256"].startswith("sha256:")
    assert [(row["param"], row["value"]) for row in result["items"]] == [
        (name, f"{dose} л/т") for name, dose in EXPECTED
    ]
    assert (case_dir / "treatment_history.md").read_bytes() == original


@pytest.mark.fast
def test_missing_history_keeps_existing_default(tmp_path):
    assert owner_treatment_history(tmp_path, {}, "ru") is None


@pytest.mark.fast
def test_verified_history_is_not_listed_among_missing_farm_facts():
    t = load_lang("ru")
    extraction = {"field_context": {}, "evidence_flags": {"farm_field_identified": False}}
    old = build_farm(extraction, t)
    current = build_farm(extraction, t, has_owner_treatments=True)
    assert t["farm_label_treatments"].casefold() in old["missing"].casefold()
    assert t["farm_label_treatments"].casefold() not in current["missing"].casefold()
    assert current["provided"] is False


@pytest.mark.fast
def test_changed_owner_projection_is_rejected(tmp_path):
    case_dir = _history_case(tmp_path)
    path = case_dir / "treatment_history.md"
    path.write_bytes(path.read_bytes().replace(b"0.05", b"0.5"))
    with pytest.raises(ArtifactContractError, match="differs"):
        owner_treatment_history(case_dir, {}, "ru")


@pytest.mark.fast
def test_conflicting_extraction_treatment_is_rejected(tmp_path):
    case_dir = _history_case(tmp_path)
    extraction = {"field_context": {"treatments": [
        {"what": "Другое средство", "value": "1 л/т"},
    ]}}
    with pytest.raises(ArtifactContractError, match="conflicts"):
        owner_treatment_history(case_dir, extraction, "ru")


@pytest.mark.render
def test_full_report_labels_owner_history_without_changing_model_outputs(tmp_path):
    root = Path(__file__).resolve().parent.parent
    source = root / "experiments/visual-v2/fixtures/buguruslan_corn.json"
    data = json.loads(source.read_text(encoding="utf-8"))
    history = _history_case(tmp_path)
    data["owner_treatment_history"] = owner_treatment_history(
        history, {"field_context": {"treatments": []}}, "ru"
    )
    Case.model_validate(data)
    case_path = tmp_path / "case.json"
    case_path.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    output = tmp_path / "report.pdf"
    render(str(case_path), str(output))
    text = subprocess.run(
        ["pdftotext", str(output), "-"], capture_output=True, text=True, check=True
    ).stdout
    assert "Со слов владельца" in text
    assert "не является наблюдением по фотографии" in " ".join(text.split())
    for row in data["owner_treatment_history"]["items"]:
        assert row["param"] in text
        assert row["value"] in text
