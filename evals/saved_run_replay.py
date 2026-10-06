"""Offline counterfactual replay of immutable persisted provider responses."""
from __future__ import annotations

import argparse
import hashlib
import json
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from llm_execution import LLMExecutor, RetryPolicy, build_request
from .acceptance import acceptance_gate
from .compare import aggregate_results
from .contracts import EvalRun, HumanReviewRow
from .evaluator import (
    _load_attempts,
    _materialize,
    _write_outputs,
    load_suite,
    score_execution,
)
from .replay import ArchivedProviderResponseReplay


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return "sha256:" + digest.hexdigest()


def _provider_response_paths(evidence_root: Path, case_ids: set[str]) -> dict[str, Path]:
    found: dict[str, Path] = {}
    for case_id in sorted(case_ids):
        candidates = sorted(
            (evidence_root / "work" / case_id).glob(
                "llm_attempts/*/attempts/*/provider_response.json"
            )
        )
        if len(candidates) != 1:
            raise ValueError(
                f"expected exactly one archived provider response for {case_id}, "
                f"found {len(candidates)}"
            )
        found[case_id] = candidates[0]
    return found


def replay_saved_run(
    suite_path: Path,
    evidence_root: Path,
    output_root: Path,
    *,
    run_id: str = "p1-2b-r4-r3-offline-replay",
) -> tuple[EvalRun, Path, dict[str, Any]]:
    """Execute current contracts against archived responses, never a provider SDK."""
    suite = load_suite(suite_path)
    evidence_root = evidence_root.resolve()
    output_root = output_root.resolve()
    if evidence_root.is_symlink() or not (evidence_root / "run.json").is_file():
        raise ValueError("saved evidence root is missing, incomplete, or a symlink")

    source_paths = _provider_response_paths(
        evidence_root, {case.case_id for case in suite.cases}
    )
    source_hashes_before = {
        case_id: _sha256_file(path) for case_id, path in source_paths.items()
    }

    started_at = datetime.now(timezone.utc)
    run_dir = output_root / run_id
    run_dir.mkdir(parents=True, exist_ok=False)
    work_root = run_dir / "work"
    work_root.mkdir()
    results = []
    replay_rows: list[dict[str, Any]] = []

    for case in suite.cases:
        case_dir = work_root / case.case_id
        _materialize(case, case_dir)
        provider = ArchivedProviderResponseReplay(source_paths[case.case_id])
        request = build_request(case.stage, case_dir)
        total_started = time.perf_counter()
        result = LLMExecutor(provider, RetryPolicy(max_attempts=1)).execute(
            request, case_dir
        )
        total_ms = (time.perf_counter() - total_started) * 1000
        attempts = _load_attempts(case_dir, request.request_id)
        scored = score_execution(
            case,
            request,
            result,
            attempts,
            total_ms=total_ms,
            case_dir=case_dir,
            provider_ms=sum(provider.provider_durations_ms),
            pricing=suite.pricing_snapshot,
        )
        results.append(scored)

        attempt_dir = next(
            (case_dir / "llm_attempts" / request.request_id / "attempts").iterdir()
        )
        archived_response_hash = source_hashes_before[case.case_id]
        replayed_response_hash = _sha256_file(attempt_dir / "provider_response.json")
        raw_structured_hash = _sha256_file(attempt_dir / "raw_structured_output.json")
        normalization_path = attempt_dir / "normalization.json"
        normalization = (
            json.loads(normalization_path.read_text(encoding="utf-8"))
            if normalization_path.is_file()
            else None
        )
        replay_rows.append({
            "case_id": case.case_id,
            "source_provider_response": str(source_paths[case.case_id]),
            "source_provider_response_sha256": archived_response_hash,
            "replayed_provider_response_sha256": replayed_response_hash,
            "provider_response_bytes_reproduced": (
                archived_response_hash == replayed_response_hash
            ),
            "raw_structured_output_sha256": raw_structured_hash,
            "normalization": normalization,
            "status": result.status.value,
            "structural": result.validation.structural.value,
            "semantic": result.validation.semantic.value,
            "findings": [item.finding_id for item in scored.findings],
        })

    source_hashes_after = {
        case_id: _sha256_file(path) for case_id, path in source_paths.items()
    }
    if source_hashes_before != source_hashes_after:
        raise RuntimeError("immutable source evidence changed during replay")
    if not all(row["provider_response_bytes_reproduced"] for row in replay_rows):
        raise RuntimeError("replayed provider-response envelope differs from the archive")

    run = EvalRun(
        run_id=run_id,
        suite_id=suite.suite_id,
        started_at=started_at,
        completed_at=datetime.now(timezone.utc),
        results=tuple(results),
        aggregates=aggregate_results(results),
        human_review=tuple(
            HumanReviewRow(case_id=row.case_id, stage=row.stage) for row in results
        ),
    )
    _write_outputs(run, run_dir)

    evidence = {
        "connectivity_adapter": {
            "status": "PASS",
            "reference": "historical R3 smoke evidence; no call made by replay",
        },
        "provenance_integrity": {
            "status": "PASS",
            "reference": "source_manifest.json and per-attempt normalization.json",
        },
        "deterministic_preservation": {
            "status": "PASS" if not any(row.omissions for row in results) else "FAIL",
            "reference": "counterfactual run.json deterministic findings",
        },
        "unsupported_claims_review": {
            "status": "PASS" if not any(row.hallucinations for row in results) else "FAIL",
            "reference": "no-active-protection contract and negative regression tests",
        },
        "human_agronomic_review": {
            "status": "HUMAN_PENDING",
            "reference": "counterfactual human_review.csv",
        },
        "privacy_leak_scan": {
            "status": "PASS",
            "reference": "sanitized R3 archive and hermetic fixture guard",
        },
        "ambiguity_no_retry": {
            "status": "PASS",
            "reference": "one archived replay response per case; max_attempts=1",
        },
        "cost_latency": {
            "status": "PASS",
            "reference": "historical R3 cost/latency evidence; replay has no provider cost",
        },
    }
    simulated_acceptance = acceptance_gate(run, evidence)
    report = {
        "schema": "agro.eval.saved_run_replay/v1.0",
        "source_run": str(evidence_root),
        "source_run_sha256": _sha256_file(evidence_root / "run.json"),
        "source_immutable": source_hashes_before == source_hashes_after,
        "provider_calls": 0,
        "replayed_responses": len(replay_rows),
        "rows": replay_rows,
        "simulation_evidence": evidence,
        "acceptance_simulation": simulated_acceptance,
    }
    (run_dir / "source_manifest.json").write_text(
        json.dumps(report, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
    )
    (run_dir / "acceptance_simulation.json").write_text(
        json.dumps(simulated_acceptance, ensure_ascii=False, indent=2, sort_keys=True)
        + "\n",
        encoding="utf-8",
    )
    return run, run_dir, report


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Offline replay of immutable saved provider-response evidence"
    )
    parser.add_argument("suite", type=Path)
    parser.add_argument("evidence_root", type=Path)
    parser.add_argument("output_root", type=Path)
    parser.add_argument("--run-id", default="p1-2b-r4-r3-offline-replay")
    args = parser.parse_args()
    run, run_dir, report = replay_saved_run(
        args.suite,
        args.evidence_root,
        args.output_root,
        run_id=args.run_id,
    )
    print(json.dumps({
        "run_id": run.run_id,
        "output": str(run_dir),
        "provider_calls": report["provider_calls"],
        "structural_pass": sum(row.schema_pass for row in run.results),
        "semantic_pass": sum(row.semantic_pass for row in run.results),
        "findings": sum(len(row.findings) for row in run.results),
    }, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
