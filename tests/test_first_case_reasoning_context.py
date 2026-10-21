"""Reasoning receives owner-reported history separately from accepted extraction."""
from __future__ import annotations

import json

import pytest

from llm_execution.stages import _reasoning_inputs
from llm_execution.stages import build_request
from first_case_treatments import EXPECTED, TreatmentProjectionStop, project
from server_boundary.privacy import sanitize_intake_with_evidence
from server_boundary.privacy import verify_remote_job_privacy
from server_boundary.server_b import ServerBService


TREATMENTS = (
    ("Янтари Семена А", "0.5"),
    ("Янтари Семена Б", "0.5"),
    ("Суперфосфор", "1.0"),
    ("Триагро", "0.25"),
    ("Тиара", "0.5"),
    ("Гуми-20М Б 5:6:9", "0.25"),
    ("Альбит", "0.05"),
)


@pytest.mark.fast
def test_seven_treatments_survive_intake_privacy_boundary():
    raw = ("Обработка семян: " + "; ".join(
        f"{name} — {dose} л/т" for name, dose in TREATMENTS
    ) + "\n").encode()
    sanitized, _, evidence = sanitize_intake_with_evidence(
        raw, "2026-10-20_001", source_revision="sha256:" + "a" * 64,
        stage="reasoning", created_at="2026-10-21T00:00:00+00:00",
    )
    assert evidence.disposition == "AUTO_CLEAR"
    text = sanitized.decode()
    for name, dose in TREATMENTS:
        assert f"{name} — {dose} л/т" in text


@pytest.mark.fast
def test_reasoning_uses_narrow_treatment_artifact_when_present(tmp_path):
    from test_llm_execution import _reasoning_case

    case_dir = _reasoning_case(tmp_path)
    original = json.loads((case_dir / "extraction.json").read_text())
    (case_dir / "treatment_history.md").write_text(
        "Обработка семян: Янтари Семена А — 0.5 л/т\n", encoding="utf-8"
    )
    artifacts, media = _reasoning_inputs(case_dir)
    assert [item.role for item in artifacts] == [
        "extraction", "score", "cropcalc", "treatment_history", "refbook"
    ]
    assert media == ()
    assert json.loads((case_dir / "extraction.json").read_text()) == original


@pytest.mark.fast
def test_first_case_projection_contains_only_seven_verified_pairs():
    raw = (
        "хозяйство: КФХ Тестовое\n"
        "съёмка: 16.10.2026\n\n"
        "обработка семян: " + "; ".join(
            f"{name} — {dose} л/т" for name, dose in EXPECTED
        ) + "; общий расход препаратов — 3,05 л/т; "
        "рабочий раствор — 9 л/т; агроном Иван Петров\n"
    ).encode()
    content, source_sha = project(raw, "2026-10-20_001")
    text = content.decode()
    assert source_sha.startswith("sha256:")
    assert text.count("л/т") == 7
    for name, dose in EXPECTED:
        assert f"{name} — {dose} л/т" in text
    for private in ("Тестовое", "Иван Петров", "16.10.2026", "9 л/т"):
        assert private not in text


@pytest.mark.fast
@pytest.mark.parametrize("mutate", (
    lambda x: x.replace("Альбит — 0.05", "Альбит — 0.5"),
    lambda x: x.replace("Тиара — 0.5 л/т; ", ""),
    lambda x: x + "; Неизвестный препарат — 1 л/т",
))
def test_treatment_projection_rejects_missing_changed_or_extra_pairs(mutate):
    line = "обработка семян: " + "; ".join(
        f"{name} — {dose} л/т" for name, dose in EXPECTED
    )
    with pytest.raises(TreatmentProjectionStop):
        project((mutate(line) + "\n").encode(), "2026-10-20_001")


@pytest.mark.integration
def test_projected_treatments_survive_a_b_request_reconstruction(tmp_path):
    from test_boundary_astra_fixes import _client, _reasoning_case

    case = _reasoning_case(tmp_path)
    raw = ("обработка семян: " + "; ".join(
        f"{name} — {dose} л/т" for name, dose in EXPECTED
    ) + "\n").encode()
    projected, _ = project(raw, case.name)
    (case / "treatment_history.md").write_bytes(projected)
    client = _client()
    request = build_request("reasoning", case)
    job = client.create_job(request, case)
    artifacts, media = verify_remote_job_privacy(job)
    target = tmp_path / "server-b" / case.name
    target.mkdir(parents=True)
    ServerBService._materialize(job, artifacts, media, target)
    reconstructed = build_request("reasoning", target,
                                  created_at=request.created_at,
                                  generation=request.generation).model_copy(
                                      update={"idempotency_key": job.idempotency_key})
    ServerBService._verify_materialized_request(job, reconstructed)
    text = (target / "treatment_history.md").read_text()
    for name, dose in EXPECTED:
        assert f"{name} — {dose} л/т" in text
