from __future__ import annotations

import json

import pytest

import build_case
from state_atomicity import AtomicWriteConflict, is_atomic_temporary


def _stub_builder(monkeypatch, case_dir, *, concurrent_payload=None):
    reasoning = case_dir / "reasoning.json"
    score = case_dir / "score.json"
    reasoning.write_text("{}\n", encoding="utf-8")
    score.write_text("{}\n", encoding="utf-8")
    (case_dir / "extraction.json").write_text("{}\n", encoding="utf-8")
    monkeypatch.setattr(build_case, "load_reasoning", lambda path: {"source": "reasoning"})
    monkeypatch.setattr(build_case, "load_score", lambda path: {"source": "score"})
    monkeypatch.setattr(build_case, "load_extraction", lambda path: {"frames": []})
    monkeypatch.setattr(
        build_case,
        "validate_case",
        lambda payload, source="<memory>": payload,
    )

    def build(reasoning_payload, score_payload, target, lang):
        if concurrent_payload is not None:
            (target / "case.json").write_text(
                json.dumps(concurrent_payload) + "\n",
                encoding="utf-8",
            )
        return {"candidate": "new", "lang": lang}

    monkeypatch.setattr(build_case, "build", build)
    return reasoning, score


@pytest.mark.fast
def test_build_case_cas_publishes_when_observed_revision_is_unchanged(tmp_path, monkeypatch):
    case_dir = tmp_path / "case"
    case_dir.mkdir()
    target = case_dir / "case.json"
    target.write_text('{"candidate":"old"}\n', encoding="utf-8")
    reasoning, score = _stub_builder(monkeypatch, case_dir)

    published = build_case.build_and_publish(case_dir, reasoning, score)

    assert published == target
    assert json.loads(target.read_text(encoding="utf-8")) == {
        "candidate": "new",
        "lang": "ru",
    }


@pytest.mark.fast
def test_build_case_cas_rejects_concurrent_mutation_without_partial_file(
    tmp_path, monkeypatch
):
    case_dir = tmp_path / "case"
    case_dir.mkdir()
    target = case_dir / "case.json"
    target.write_text('{"candidate":"old"}\n', encoding="utf-8")
    concurrent = {"owner": "concurrent-writer"}
    reasoning, score = _stub_builder(
        monkeypatch,
        case_dir,
        concurrent_payload=concurrent,
    )

    with pytest.raises(AtomicWriteConflict):
        build_case.build_and_publish(case_dir, reasoning, score)

    assert json.loads(target.read_text(encoding="utf-8")) == concurrent
    assert not any(is_atomic_temporary(path) for path in case_dir.iterdir())
