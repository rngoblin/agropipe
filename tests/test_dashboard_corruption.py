from __future__ import annotations

import json
from pathlib import Path

import dashboard.config as config
import dashboard.data as data


REPO = Path(__file__).resolve().parents[1]


def test_dashboard_labels_corrupt_case_instead_of_treating_it_as_absent(
    tmp_path, monkeypatch
):
    cases_root = tmp_path / "cases"
    case_dir = cases_root / "corrupt_probe"
    case_dir.mkdir(parents=True)
    payload = json.loads(
        (REPO / "experiments/visual-v2/fixtures/buguruslan_corn.json").read_text(
            encoding="utf-8"
        )
    )
    payload["meta"]["case_id"] = case_dir.name
    payload["photos"] = []
    (case_dir / "case.json").write_text(json.dumps(payload), encoding="utf-8")
    (case_dir / "outcome.json").write_text("{", encoding="utf-8")
    (case_dir / "SENT").write_text("legacy", encoding="utf-8")
    monkeypatch.setattr(config, "CASES_DIR", cases_root)

    summary = data.case_summary(case_dir)
    detail = data.case_detail(case_dir.name)

    assert summary.stage == "повреждён"
    assert any(issue["code"] == "corrupt_json" for issue in summary.state_issues)
    assert summary.outcome_status is None
    assert detail is not None and detail["outcome"] is None


def test_dashboard_exposes_corrupt_draft_metadata(tmp_path, monkeypatch):
    drafts_root = tmp_path / "cases" / "_draft"
    draft = drafts_root / "42"
    draft.mkdir(parents=True)
    (draft / "meta.json").write_text("{", encoding="utf-8")
    monkeypatch.setattr(config, "DRAFTS_DIR", drafts_root)

    drafts = data.list_drafts()

    assert len(drafts) == 1
    assert drafts[0].state_issues
    assert any(issue["code"] == "corrupt_json" for issue in drafts[0].state_issues)
