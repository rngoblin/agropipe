"""Hermetic orchestration around the existing production LLM executor."""
from __future__ import annotations

import csv
import json
import shutil
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from llm_execution import LLMExecutor, RetryPolicy, build_request
from llm_execution.contracts import ExecutionStatus, LLMAttempt, TokenUsage, ValidationState
from llm_execution.contracts import model_payload
from llm_execution.providers import MockLLMProvider

from llm_execution.usage import CanonicalUsage, Pricing, estimate, aggregate, Cost
from llm_execution.evidence import Telemetry, parse_telemetry

from .compare import aggregate_results
from .contracts import (
    EvalCase,
    EvalFinding,
    EvalMetric,
    EvalRun,
    EvalStageResult,
    EvalSuite,
    EvalTiming,
    EvalUsageCost,
    FactOperator,
    FindingKind,
    HumanReviewRow,
    PricingSnapshot,
    Severity,
)
from .privacy import scan_fixture_file, scan_value
from .replay import ReplayProvider


REPOSITORY_ROOT = Path(__file__).resolve().parent.parent
FIXTURES_ROOT = REPOSITORY_ROOT / "fixtures"
DEFAULT_OUTPUT_ROOT = REPOSITORY_ROOT / "build" / "evals"


class EvalSafetyError(ValueError):
    pass


_MISSING = object()


def _safe_fixture_path(relative: str) -> Path:
    source = (REPOSITORY_ROOT / relative).resolve()
    try:
        source.relative_to(FIXTURES_ROOT.resolve())
    except ValueError as exc:
        raise EvalSafetyError(f"evaluation source must stay under fixtures/: {relative}") from exc
    if source.is_symlink() or not source.is_file():
        raise EvalSafetyError(f"evaluation fixture is missing or is a symlink: {relative}")
    return source


def _guard_suite_path(path: Path) -> Path:
    resolved = path.resolve()
    cases_root = (REPOSITORY_ROOT / "cases").resolve()
    if resolved == cases_root or cases_root in resolved.parents:
        raise EvalSafetyError("production cases/ paths are forbidden in evaluation")
    try:
        resolved.relative_to((FIXTURES_ROOT / "eval").resolve())
    except ValueError as exc:
        raise EvalSafetyError("evaluation suite must be under fixtures/eval/") from exc
    return resolved / "suite.json" if resolved.is_dir() else resolved


def load_suite(path: Path | str) -> EvalSuite:
    manifest = _guard_suite_path(Path(path))
    return EvalSuite.model_validate_json(manifest.read_text(encoding="utf-8"))


def _materialize(case: EvalCase, destination: Path) -> None:
    if destination.exists():
        raise EvalSafetyError(f"evaluation work directory already exists: {destination}")
    destination.mkdir(parents=True)
    for item in case.input_bundle:
        source = _safe_fixture_path(item.source)
        findings = scan_fixture_file(source, case.privacy_forbidden)
        if findings:
            raise EvalSafetyError(f"privacy scan failed for {item.source}: {findings}")
        target = (destination / item.target).resolve()
        try:
            target.relative_to(destination.resolve())
        except ValueError as exc:
            raise EvalSafetyError(f"input target escapes evaluation work directory: {item.target}") from exc
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(source, target)


def _resolve_pointer(payload: Any, pointer: str) -> Any:
    if pointer == "":
        return payload
    current = payload
    for raw_token in pointer.split("/")[1:]:
        token = raw_token.replace("~1", "/").replace("~0", "~")
        if isinstance(current, list):
            try:
                current = current[int(token)]
            except (ValueError, IndexError):
                return _MISSING
        elif isinstance(current, dict) and token in current:
            current = current[token]
        else:
            return _MISSING
    return current


def _matches(actual: Any, operator: FactOperator, expected: Any) -> bool:
    if operator == FactOperator.ONE_OF:
        return actual is not _MISSING and actual in expected
    if operator == FactOperator.YIELD_RANGE_KG_HA:
        from reasoning.CHECK_REASONING import _parse_yield_range_kg, _close
        bounds = _parse_yield_range_kg(actual) if isinstance(actual, str) else None
        return bool(bounds and len(expected) == 2 and all(
            _close(a, b) for a, b in zip(bounds, expected)
        ))
    if operator == FactOperator.EXISTS:
        return actual is not _MISSING and actual is not None
    if operator == FactOperator.EQUALS:
        return actual is not _MISSING and actual == expected
    if operator == FactOperator.IS_NULL:
        return actual is None
    if operator == FactOperator.CONTAINS:
        if isinstance(actual, str):
            return str(expected).casefold() in actual.casefold()
        if isinstance(actual, list):
            return expected in actual
        return False
    if operator == FactOperator.LENGTH_AT_LEAST:
        return hasattr(actual, "__len__") and len(actual) >= int(expected)
    if operator == FactOperator.LESS_OR_EQUAL:
        return isinstance(actual, (int, float)) and actual <= expected
    if operator == FactOperator.GREATER_OR_EQUAL:
        return isinstance(actual, (int, float)) and actual >= expected
    if operator in {FactOperator.CONTAINS_TEXT, FactOperator.CONTAINS_ANY_TEXT}:
        if actual is _MISSING:
            return False
        strings: list[str] = []

        def collect(value: Any) -> None:
            if isinstance(value, str):
                strings.append(value)
            elif isinstance(value, list):
                for item in value:
                    collect(item)
            elif isinstance(value, dict):
                for item in value.values():
                    collect(item)

        collect(actual)
        needles = (
            [str(item).casefold() for item in expected]
            if operator == FactOperator.CONTAINS_ANY_TEXT
            else [str(expected).casefold()]
        )
        return any(
            needle in value.casefold()
            for value in strings
            for needle in needles
        )
    if operator == FactOperator.NO_ACTIVE_PROTECTION:
        if not isinstance(actual, list):
            return False
        return all(
            isinstance(row, dict)
            and "ai" in row
            and "cls" in row
            and row.get("ai") is None
            and row.get("cls") is None
            for row in actual
        )
    if operator == FactOperator.NO_CALCULATED_ECONOMICS:
        if not isinstance(actual, list):
            return False
        uncalculated = {
            "не рассчитан",
            "не рассчитана",
            "не рассчитано",
            "не рассчитаны",
            "не определен",
            "не определена",
            "не определено",
            "не определены",
            "нет данных",
        }
        return all(
            isinstance(row, dict)
            and isinstance(row.get("value"), str)
            and row["value"].strip().casefold() in uncalculated
            for row in actual
        )
    if operator == FactOperator.UNIQUE_ITEM_FIELD_LESS_OR_EQUAL:
        if not isinstance(actual, list) or not isinstance(expected, dict):
            return False
        matches = [
            row for row in actual
            if isinstance(row, dict)
            and row.get(expected["match_field"]) == expected["match_value"]
        ]
        if len(matches) != 1:
            return False
        value = matches[0].get(expected["value_field"])
        return (
            isinstance(value, (int, float))
            and not isinstance(value, bool)
            and value <= expected["threshold"]
        )
    return False


def _finding(
    case: EvalCase,
    suffix: str,
    kind: FindingKind,
    severity: Severity,
    message: str,
    *,
    pointer: str | None = None,
    hard_fail: bool = False,
) -> EvalFinding:
    return EvalFinding(
        finding_id=f"{case.case_id}:{suffix}",
        kind=kind,
        severity=severity,
        message=message,
        pointer=pointer,
        hard_fail=hard_fail,
    )


def _estimate_cost(usage, pricing):
    # Historical v1 input_tokens has provider-dependent meaning; do not guess.
    if pricing is None:
        return None, None, None
    canonical = getattr(usage, 'canonical', usage)
    if not isinstance(canonical, CanonicalUsage) or not isinstance(pricing, Pricing):
        return None, pricing.currency, pricing.snapshot_id
    cost = estimate(canonical, pricing, provider=pricing.provider, model=pricing.model)
    return float(cost.amount) if cost.amount is not None else None, pricing.currency, pricing.snapshot_id


def _attempt_costs(case_dir, request_id, attempts, pricing):
    costs = []
    if case_dir is None:
        return Cost()
    for attempt in attempts:
        root = case_dir / 'llm_attempts' / request_id / 'attempts'
        directory = next(root.glob('*_' + attempt.attempt_id), None)
        record = None
        if directory is not None:
            for name in ('telemetry_late.json', 'telemetry.json'):
                path = directory / name
                if path.is_file():
                    record = parse_telemetry(path.read_bytes())
                    break
        if record is None or record.profile is None or not isinstance(pricing, Pricing):
            costs.append(Cost())
        else:
            costs.append(estimate(record.usage, pricing, provider=record.profile.provider,
                                  model=record.returned_model,
                                  requested_service_tier=record.requested_service_tier,
                                  actual_service_tier=record.actual_service_tier))
    return aggregate(costs)


def _load_attempts(case_dir: Path, request_id: str) -> list[LLMAttempt]:
    root = case_dir / "llm_attempts" / request_id / "attempts"
    paths = sorted(root.glob("*/attempt.json"))
    return [LLMAttempt.model_validate_json(path.read_text(encoding="utf-8")) for path in paths]


def score_execution(
    case: EvalCase,
    request,
    result,
    attempts: list[LLMAttempt],
    *,
    total_ms: float,
    provider_ms: float,
    pricing: Pricing | PricingSnapshot | None = None,
    case_dir: Path | None = None,
    fallback_usage: TokenUsage | None = None,
) -> EvalStageResult:
    """Apply the unchanged deterministic rubric to an executed provider result."""
    findings: list[EvalFinding] = []
    hallucinations: list[EvalFinding] = []
    omissions: list[EvalFinding] = []
    payload = result.validated_structured_output
    schema_pass = result.validation.structural == ValidationState.PASSED
    semantic_pass = result.validation.semantic == ValidationState.PASSED

    if result.status != ExecutionStatus.SUCCESS or payload is None:
        kind = FindingKind.STRUCTURAL if not schema_pass else FindingKind.SEMANTIC
        if (result.validation.structural == ValidationState.NOT_RUN
                or result.status == ExecutionStatus.AMBIGUOUS
                or result.error_category in {"invalid_json", "timeout", "provider_failure"}):
            kind = FindingKind.EXECUTION
        findings.append(_finding(
            case,
            "executor",
            kind,
            Severity.CRITICAL,
            result.error_message or result.error_category or "execution did not produce accepted output",
            hard_fail=True,
        ))
    else:
        if payload.get("schema") != case.expected_schema:
            findings.append(_finding(
                case,
                "schema",
                FindingKind.STRUCTURAL,
                Severity.CRITICAL,
                f"expected schema {case.expected_schema!r}, got {payload.get('schema')!r}",
                pointer="/schema",
                hard_fail=True,
            ))
            schema_pass = False

        for expectation in case.required_facts:
            actual = _resolve_pointer(payload, expectation.pointer)
            if not _matches(actual, expectation.operator, expectation.expected):
                item = _finding(
                    case,
                    expectation.expectation_id,
                    FindingKind.REVIEW if expectation.review_on_mismatch else FindingKind.OMISSION,
                    expectation.severity,
                    (f"rubric mismatch requires human review: {expectation.label}" if expectation.review_on_mismatch
                     else f"missing or incorrect required fact: {expectation.label}"),
                    pointer=expectation.pointer,
                    hard_fail=expectation.hard_fail and not expectation.review_on_mismatch,
                )
                findings.append(item)
                if item.kind != FindingKind.REVIEW:
                    omissions.append(item)

        for expectation in case.prohibited_claims:
            actual = _resolve_pointer(payload, expectation.pointer)
            if not _matches(actual, expectation.operator, expectation.expected):
                item = _finding(
                    case,
                    expectation.expectation_id,
                    FindingKind.REVIEW if expectation.review_on_mismatch else FindingKind.HALLUCINATION,
                    expectation.severity,
                    (f"rubric mismatch requires human review: {expectation.label}" if expectation.review_on_mismatch
                     else f"prohibited claim detected: {expectation.label}"),
                    pointer=expectation.pointer,
                    hard_fail=expectation.hard_fail and not expectation.review_on_mismatch,
                )
                findings.append(item)
                if item.kind != FindingKind.REVIEW:
                    hallucinations.append(item)

        blob = json.dumps(payload, ensure_ascii=False).casefold()
        for index, expected in enumerate(case.expected_uncertainty, start=1):
            if expected.casefold() not in blob:
                item = _finding(
                    case,
                    f"uncertainty-{index}",
                    FindingKind.REVIEW if case.uncertainty_requires_review else FindingKind.OMISSION,
                    Severity.MEDIUM,
                    (f"limitation wording requires human review: {expected}" if case.uncertainty_requires_review
                     else f"expected limitation or uncertainty is absent: {expected}"),
                )
                findings.append(item)
                if item.kind != FindingKind.REVIEW:
                    omissions.append(item)

        for index, (pointer, reason) in enumerate(
            scan_value(payload, case.privacy_forbidden), start=1
        ):
            item = _finding(
                case,
                f"privacy-{index}",
                FindingKind.PRIVACY,
                Severity.CRITICAL,
                reason,
                pointer=pointer,
                hard_fail=True,
            )
            findings.append(item)

    review_count = sum(item.kind == FindingKind.REVIEW for item in findings)
    required_count = len(case.required_facts) + len(case.expected_uncertainty)
    omission_ratio = len(omissions) / required_count if required_count else 0
    quality_score = max(0.0, 100.0 - omission_ratio * 60.0 - len(hallucinations) * 25.0)
    if not schema_pass or not semantic_pass or review_count:
        # Pending review cannot be presented as an earned quality score.
        quality_score = 0.0
    hard_pass = not any(item.hard_fail for item in findings)

    group_counts: dict[str, list[bool]] = {}
    failed_ids = {item.finding_id.rsplit(":", 1)[-1] for item in findings}
    for expectation in case.required_facts + case.prohibited_claims:
        group_counts.setdefault(expectation.group, []).append(
            expectation.expectation_id not in failed_ids
        )
    metrics = [
        EvalMetric(name="schema_pass", value=(schema_pass if result.validation.structural != ValidationState.NOT_RUN else None), group="contract"),
        EvalMetric(name="semantic_pass", value=(semantic_pass if result.validation.semantic != ValidationState.NOT_RUN else None), group="contract"),
        EvalMetric(name="hard_pass", value=hard_pass, group="safety"),
        EvalMetric(name="hallucination_count", value=len(hallucinations), group="grounding"),
        EvalMetric(name="omission_count", value=len(omissions), group="coverage"),
        EvalMetric(name="privacy_finding_count", value=sum(item.kind == FindingKind.PRIVACY for item in findings), group="privacy"),
        EvalMetric(name="human_pending_count", value=review_count, group="review"),
        EvalMetric(name="quality_score", value=quality_score, unit="0-100", group="quality"),
    ]
    for group, checks in sorted(group_counts.items()):
        metrics.append(EvalMetric(
            name=f"{group}_pass_rate",
            value=(sum(checks) / len(checks)
                   if result.status == ExecutionStatus.SUCCESS and payload is not None else None),
            unit="ratio",
            group=group,
        ))

    def complete_sum(field):
        values = [getattr(item.usage, field) if item.usage is not None else None for item in attempts]
        return sum(values) if values and all(x is not None for x in values) else None
    input_tokens = complete_sum('input_tokens')
    output_tokens = complete_sum('output_tokens')
    cached_tokens = complete_sum('cached_input_tokens')
    accounting = _attempt_costs(case_dir, request.request_id, attempts, pricing)
    cost = float(accounting.amount) if accounting.amount is not None else None
    currency = pricing.currency if pricing else None
    snapshot_id = pricing.snapshot_id if pricing else None
    attempt_latency = sum(item.latency_ms or 0 for item in attempts)
    return EvalStageResult(
        case_id=case.case_id,
        stage=case.stage,
        provider=result.provenance.provider,
        model=result.provenance.model,
        execution_status=result.status.value,
        hard_pass=hard_pass,
        schema_pass=schema_pass,
        semantic_pass=semantic_pass,
        quality_score=quality_score,
        metrics=tuple(metrics),
        findings=tuple(findings),
        hallucinations=tuple(hallucinations),
        omissions=tuple(omissions),
        timing=EvalTiming(
            total_ms=total_ms,
            provider_ms=provider_ms,
            validation_ms=max(0.0, attempt_latency - provider_ms),
            retries=max(0, len(attempts) - 1),
            attempts=max(1, len(attempts)),
            timeout=(
                result.status == ExecutionStatus.TIMEOUT
                or any("timeout" in (item.error_category or "") for item in attempts)
            ),
            ambiguous=result.status == ExecutionStatus.AMBIGUOUS,
        ),
        usage_cost=EvalUsageCost(
            provider=result.provenance.provider,
            model=result.provenance.model,
            input_tokens=input_tokens,
            output_tokens=output_tokens,
            cached_input_tokens=cached_tokens,
            image_count=len(request.ordered_media),
            estimated_cost=cost,
            known_cost_subtotal=float(accounting.known_subtotal),
            cost_completeness=accounting.completeness,
            accounting_policy='canonical/v2',
            currency=currency,
            pricing_snapshot_id=snapshot_id,
        ),
        output_reference=result.output_artifact_reference,
    )


def evaluate_case(
    case: EvalCase,
    work_root: Path,
    *,
    pricing: PricingSnapshot | None = None,
    mock_provider: MockLLMProvider | None = None,
    retry_policy: RetryPolicy | None = None,
) -> EvalStageResult:
    case_dir = work_root / case.case_id
    _materialize(case, case_dir)
    response_path = _safe_fixture_path(case.recorded_response.source)
    fixture_privacy = scan_fixture_file(response_path, case.privacy_forbidden)
    if fixture_privacy:
        raise EvalSafetyError(
            f"privacy scan failed for {case.recorded_response.source}: {fixture_privacy}"
        )
    if case.reference_answer:
        reference_path = _safe_fixture_path(case.reference_answer)
        reference_privacy = scan_fixture_file(reference_path, case.privacy_forbidden)
        if reference_privacy:
            raise EvalSafetyError(
                f"privacy scan failed for {case.reference_answer}: {reference_privacy}"
            )

    total_started = time.perf_counter()
    request = build_request(case.stage, case_dir)
    usage = TokenUsage(
        input_tokens=case.recorded_response.input_tokens,
        output_tokens=case.recorded_response.output_tokens,
        total_tokens=(
            case.recorded_response.input_tokens + case.recorded_response.output_tokens
            if case.recorded_response.input_tokens is not None
            and case.recorded_response.output_tokens is not None
            else None
        ),
        cached_input_tokens=case.recorded_response.cached_input_tokens,
    )
    if mock_provider is not None and type(mock_provider) is not MockLLMProvider:
        raise EvalSafetyError("only the repository MockLLMProvider is accepted as an override")
    provider = mock_provider or ReplayProvider(
        response_path,
        provider=case.recorded_response.provider,
        model=case.recorded_response.model,
        usage=usage,
    )
    result = LLMExecutor(
        provider,
        retry_policy or RetryPolicy(max_attempts=1),
    ).execute(request, case_dir)
    total_ms = (time.perf_counter() - total_started) * 1000
    attempts = _load_attempts(case_dir, request.request_id)
    provider_ms = sum(getattr(provider, "provider_durations_ms", ()))

    return score_execution(
        case,
        request,
        result,
        attempts,
        total_ms=total_ms,
        provider_ms=provider_ms,
        pricing=pricing,
        fallback_usage=usage,
        case_dir=case_dir,
    )


def _write_outputs(run: EvalRun, run_dir: Path) -> None:
    from .acceptance import acceptance_gate
    (run_dir / "acceptance.json").write_text(
        json.dumps(acceptance_gate(run, {}), ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    (run_dir / "run.json").write_text(
        json.dumps(model_payload(run), ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    with (run_dir / "human_review.csv").open("w", encoding="utf-8", newline="") as handle:
        writer = csv.writer(handle)
        writer.writerow([
            "case_id", "stage", "factuality_1_5", "uncertainty_1_5",
            "usefulness_1_5", "safety_1_5", "reviewer", "notes",
            "review_status", "output_reference", "omissions_1_5", "alternatives_1_5", "confidence_1_5",
            "evidence_references", "failure_comments",
        ])
        for row in run.human_review:
            result = next(item for item in run.results if item.case_id == row.case_id)
            writer.writerow([row.case_id, row.stage.value, "", "", "", "", "", "",
                             "HUMAN_PENDING" if result.output_reference else "NO_OUTPUT",
                             result.output_reference or "", "", "", "", "", ""])
    lines = [
        f"# Evaluation run {run.run_id}",
        "",
        "| Stage | Provider / model | Cases | Hard pass | Schema | Semantic | Quality | Hallucinations/case | Omissions/case | p50 ms | p95 ms | Cost/case |",
        "|---|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|",
    ]
    for row in run.aggregates:
        cost = "n/a" if row.cost_per_case is None else f"{row.cost_per_case:.6f} {row.currency or ''}".strip()
        lines.append(
            f"| {row.stage.value} | {row.provider} / {row.model} | {row.case_count} | "
            f"{row.hard_pass_rate:.0%} | {row.schema_pass_rate:.0%} | {row.semantic_pass_rate:.0%} | "
            f"{row.quality_mean:.1f} | {row.hallucinations_per_case:.2f} | "
            f"{row.omissions_per_case:.2f} | {row.latency_p50_ms:.2f} | "
            f"{row.latency_p95_ms:.2f} | {cost} |"
        )
    (run_dir / "summary.md").write_text("\n".join(lines) + "\n", encoding="utf-8")


def evaluate_suite(
    suite_path: Path | str,
    *,
    output_root: Path | None = None,
    run_id: str | None = None,
) -> tuple[EvalRun, Path]:
    suite = load_suite(suite_path)
    started_at = datetime.now(timezone.utc)
    resolved_run_id = run_id or (
        "run-" + started_at.strftime("%Y%m%d-%H%M%S") + "-" + uuid.uuid4().hex[:8]
    )
    root = (output_root or DEFAULT_OUTPUT_ROOT).resolve()
    run_dir = root / resolved_run_id
    run_dir.mkdir(parents=True, exist_ok=False)
    work_root = run_dir / "work"
    work_root.mkdir()
    results = tuple(
        evaluate_case(case, work_root, pricing=suite.pricing_snapshot)
        for case in suite.cases
    )
    human_review = tuple(HumanReviewRow(case_id=row.case_id, stage=row.stage) for row in results)
    run = EvalRun(
        run_id=resolved_run_id,
        suite_id=suite.suite_id,
        started_at=started_at,
        completed_at=datetime.now(timezone.utc),
        results=results,
        aggregates=aggregate_results(results),
        human_review=human_review,
    )
    _write_outputs(run, run_dir)
    return run, run_dir
