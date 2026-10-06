"""Controlled physical Server B-only live OpenAI golden evaluation.

This module is deliberately separate from the hermetic ``python -m evals``
replay CLI. It can read only the existing sanitized golden suite, performs one
connectivity smoke followed by exactly five extraction and five reasoning
cases, and applies the unchanged deterministic evaluator to executor results.
"""
from __future__ import annotations

import argparse
import importlib.metadata
import json
import os
import pwd
import re
import shutil
import statistics
import sys
import time
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from llm_execution import LLMExecutor, RetryPolicy, build_request
from llm_execution.contracts import (
    ExecutionDisposition,
    ExecutionStatus,
    GenerationRequirements,
    LLMAttempt,
    StageName,
    ValidationState,
    model_payload,
)
from llm_execution.openai_provider import (
    OPENAI_SDK_VERSION,
    OpenAIProvider,
    OpenAIProviderConfig,
)
from llm_execution.stages import hydrate_request
from llm_execution.deadlines import DeadlineBudget
from server_boundary.release import load_release_identity

from .compare import aggregate_results, percentile
from .contracts import EvalRun, HumanReviewRow, PricingSnapshot
from .evaluator import (
    DEFAULT_OUTPUT_ROOT,
    FIXTURES_ROOT,
    REPOSITORY_ROOT,
    _load_attempts,
    _materialize,
    _safe_fixture_path,
    _write_outputs,
    load_suite,
    score_execution,
)
from .privacy import scan_fixture_file


MODEL_ENV = "AGROPIPE_B_OPENAI_MODEL"
REASONING_EFFORT = "medium"
EXPECTED_GOLDEN_CALLS = 10
EXPECTED_TOTAL_CALLS = 11
DEFAULT_MAX_PROVIDER_CALLS = 11
DEFAULT_MAX_SMOKE_ATTEMPTS = 1
DEFAULT_MAX_GOLDEN_CALLS = 10
DEFAULT_ALLOW_SAFE_RETRY = False
DEFAULT_MAX_OUTPUT_TOKENS = 16_000
DEFAULT_TIMEOUT_SECONDS = 120.0
REASONING_TIMEOUT_SECONDS = 180.0
REASONING_DEADLINES = DeadlineBudget(REASONING_TIMEOUT_SECONDS)
SMOKE_TEXT_PATH = FIXTURES_ROOT / "eval" / "inputs" / "connectivity_smoke.md"
SMOKE_IMAGE_PATH = FIXTURES_ROOT / "eval" / "photos" / "smoke" / "paper.jpg"
CONFIRMATION = "sanitized-golden-only"
_KEY_LIKE = re.compile(rb"\bsk-[A-Za-z0-9_-]{12,}\b")
_RUN_ID = re.compile(r"^sol-live-[0-9]{8}-[0-9]{6}(?:-[a-z0-9]{1,12})?$")


class LiveEvaluationError(RuntimeError):
    pass


@dataclass(frozen=True)
class LiveCallBudget:
    """Explicit hard limits checked immediately before provider dispatch."""

    max_provider_calls: int = DEFAULT_MAX_PROVIDER_CALLS
    max_smoke_attempts: int = DEFAULT_MAX_SMOKE_ATTEMPTS
    max_golden_calls: int = DEFAULT_MAX_GOLDEN_CALLS
    allow_safe_retry: bool = DEFAULT_ALLOW_SAFE_RETRY

    def __post_init__(self) -> None:
        integer_limits = (
            self.max_provider_calls,
            self.max_smoke_attempts,
            self.max_golden_calls,
        )
        if any(isinstance(value, bool) or not isinstance(value, int) for value in integer_limits):
            raise LiveEvaluationError("live call budgets must be integers")
        if self.max_provider_calls < EXPECTED_TOTAL_CALLS:
            raise LiveEvaluationError("provider call budget cannot complete the required suite")
        if self.max_smoke_attempts < 1:
            raise LiveEvaluationError("smoke attempt budget must allow the required smoke")
        if self.max_golden_calls < EXPECTED_GOLDEN_CALLS:
            raise LiveEvaluationError("golden call budget cannot complete the required suite")
        if self.max_provider_calls > self.max_smoke_attempts + self.max_golden_calls:
            raise LiveEvaluationError("provider call budget exceeds its phase budgets")


@dataclass
class _RunScanState:
    run_dir: Path | None = None


class _BudgetedProvider:
    """Fail closed before delegating any call beyond the explicit live budget."""

    def __init__(self, provider: Any, budget: LiveCallBudget):
        self._provider = provider
        self.budget = budget
        self.calls = 0
        self.smoke_calls = 0
        self.golden_calls = 0
        self.retry_calls = 0
        self.smoke_retry_calls = 0
        self.golden_retry_calls = 0

    @property
    def provider_name(self) -> str:
        return self._provider.provider_name

    @property
    def model_name(self) -> str:
        return self._provider.model_name

    @property
    def provider_durations_ms(self):
        return getattr(self._provider, "provider_durations_ms", ())

    def retry_available(self, *, smoke: bool) -> bool:
        if not self.budget.allow_safe_retry:
            return False
        total_retry_limit = self.budget.max_provider_calls - EXPECTED_TOTAL_CALLS
        phase_retry_limit = (
            self.budget.max_smoke_attempts - 1
            if smoke
            else self.budget.max_golden_calls - EXPECTED_GOLDEN_CALLS
        )
        phase_retries = self.smoke_retry_calls if smoke else self.golden_retry_calls
        return self.retry_calls < total_retry_limit and phase_retries < phase_retry_limit

    def execute(self, request, inputs):
        is_smoke = request.case_id == "connectivity-smoke"
        is_retry = request.attempt_number > 1
        phase_calls = self.smoke_calls if is_smoke else self.golden_calls
        phase_limit = (
            self.budget.max_smoke_attempts
            if is_smoke
            else self.budget.max_golden_calls
        )
        retry_forbidden = is_retry and not self.retry_available(smoke=is_smoke)
        if (
            self.calls >= self.budget.max_provider_calls
            or phase_calls >= phase_limit
            or retry_forbidden
        ):
            from llm_execution.providers import ProviderResponse, ProviderStatus

            return ProviderResponse(
                status=ProviderStatus.CANCELLED,
                provider=self.provider_name,
                model=self.model_name,
                execution_disposition=ExecutionDisposition.TERMINAL,
                error_category="CALL_BUDGET_EXHAUSTED",
                error_message="live provider dispatch blocked by the explicit call budget",
                sanitized_response={
                    "provider_dispatched": False,
                    "budget_phase": "smoke" if is_smoke else "golden",
                },
            )
        self.calls += 1
        if is_smoke:
            self.smoke_calls += 1
        else:
            self.golden_calls += 1
        if is_retry:
            self.retry_calls += 1
            if is_smoke:
                self.smoke_retry_calls += 1
            else:
                self.golden_retry_calls += 1
        response = self._provider.execute(request, inputs)
        if (response.error_category == "provider_capacity_exhausted"
                and response.sanitized_response.get("provider_dispatched") is False):
            # No interaction occurred: distinguish an attempted local dispatch
            # from the hard budget's actual provider calls.
            self.calls -= 1
            if is_smoke:
                self.smoke_calls -= 1
            else:
                self.golden_calls -= 1
            if is_retry:
                self.retry_calls -= 1
                if is_smoke:
                    self.smoke_retry_calls -= 1
                else:
                    self.golden_retry_calls -= 1
        return response


def _retry_policy(provider: _BudgetedProvider, *, smoke: bool) -> RetryPolicy:
    return RetryPolicy(max_attempts=2 if provider.retry_available(smoke=smoke) else 1)


def _write_json(path: Path, value: Any) -> None:
    path.write_text(
        json.dumps(value, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
    )


def pricing_path_for(model: str) -> Path:
    return FIXTURES_ROOT / "eval" / f"openai-{model}-pricing.json"


def _load_pricing(path: Path, model: str) -> PricingSnapshot:
    resolved = path.resolve()
    try:
        resolved.relative_to((FIXTURES_ROOT / "eval").resolve())
    except ValueError as exc:
        raise LiveEvaluationError("pricing snapshot must stay under fixtures/eval") from exc
    if resolved.is_symlink() or not resolved.is_file():
        raise LiveEvaluationError("pricing snapshot is missing or is a symlink")
    snapshot = PricingSnapshot.model_validate_json(resolved.read_text(encoding="utf-8"))
    if snapshot.model != model:
        raise LiveEvaluationError("pricing snapshot model does not match the requested model")
    if snapshot.currency != "USD" or snapshot.effective_date is None:
        raise LiveEvaluationError("pricing snapshot currency or effective date is incomplete")
    if snapshot.source_url != f"https://developers.openai.com/api/docs/models/{model}":
        raise LiveEvaluationError("pricing snapshot must cite the canonical official model page")
    return snapshot


def _validate_suite(suite) -> None:
    counts = {
        stage: sum(case.stage == stage for case in suite.cases)
        for stage in StageName
    }
    if counts != {StageName.EXTRACTION: 5, StageName.REASONING: 5}:
        raise LiveEvaluationError("live Sol evaluation requires exactly five cases per stage")
    if len(suite.cases) != EXPECTED_GOLDEN_CALLS:
        raise LiveEvaluationError("live Sol evaluation requires exactly ten golden cases")
    forbidden = "2026-09-08_001"
    serialized = json.dumps(model_payload(suite), ensure_ascii=False)
    if forbidden in serialized or "cases/" in serialized:
        raise LiveEvaluationError("production case references are forbidden in live evaluation")
    for case in suite.cases:
        for item in case.input_bundle:
            source = _safe_fixture_path(item.source)
            if scan_fixture_file(source, case.privacy_forbidden):
                raise LiveEvaluationError("golden input failed privacy preflight")


def _validate_run_id(run_id: str) -> None:
    if not _RUN_ID.fullmatch(run_id):
        raise LiveEvaluationError("live run ID must use sol-live-YYYYMMDD-HHMMSS[-suffix]")


def _safe_output_root(path: Path) -> Path:
    resolved = path.resolve()
    forbidden = ((REPOSITORY_ROOT / "cases").resolve(), FIXTURES_ROOT.resolve())
    for root in forbidden:
        if resolved == root or root in resolved.parents:
            raise LiveEvaluationError("live evaluation output cannot use cases/ or fixtures/")
    if resolved == Path(resolved.anchor):
        raise LiveEvaluationError("live evaluation output root is too broad")
    return resolved


def _generation(stage: StageName = StageName.EXTRACTION) -> GenerationRequirements:
    return GenerationRequirements(
        temperature=None,
        max_output_tokens=DEFAULT_MAX_OUTPUT_TOKENS,
        timeout_seconds=(REASONING_TIMEOUT_SECONDS if stage == StageName.REASONING else DEFAULT_TIMEOUT_SECONDS),
    )


def _materialize_smoke(destination: Path) -> None:
    if destination.exists():
        raise LiveEvaluationError("connectivity smoke directory already exists")
    for source in (SMOKE_TEXT_PATH, SMOKE_IMAGE_PATH):
        if source.is_symlink() or not source.is_file():
            raise LiveEvaluationError("connectivity smoke fixture is unavailable")
        if scan_fixture_file(source):
            raise LiveEvaluationError("connectivity smoke fixture failed privacy scan")
    destination.mkdir(parents=True)
    shutil.copy2(SMOKE_TEXT_PATH, destination / "intake.md")
    photos = destination / "photos"
    photos.mkdir()
    shutil.copy2(SMOKE_IMAGE_PATH, photos / "paper.jpg")


def _provider_duration(provider, start_index: int) -> float:
    values = getattr(provider, "provider_durations_ms", ())
    return sum(values[start_index:])


def _usage(attempts: list[LLMAttempt]) -> dict[str, int | None]:
    def total(name: str) -> int | None:
        values = [getattr(item.usage, name) if item.usage else None for item in attempts]
        if not values or any(value is None for value in values):
            return None
        return sum(values)

    return {
        "input_tokens": total("input_tokens"),
        "output_tokens": total("output_tokens"),
        "cached_input_tokens": total("cached_input_tokens"),
    }


def _ledger_row(
    *,
    kind: str,
    case_id: str,
    stage: StageName,
    result,
    attempts: list[LLMAttempt],
    provider_calls: int,
    provider_ms: float,
    image_count: int,
) -> dict[str, Any]:
    return {
        "kind": kind,
        "case_id": case_id,
        "stage": stage.value,
        "status": result.status.value,
        "execution_disposition": result.execution_disposition.value,
        "error_category": result.error_category,
        "returned_model": result.provenance.model,
        "provider_calls": provider_calls,
        "attempts": len(attempts),
        "retries": max(0, len(attempts) - 1),
        "provider_ms": provider_ms,
        "total_attempt_ms": sum(item.latency_ms or 0 for item in attempts),
        "image_count": image_count,
        **_usage(attempts),
    }


def _ensure_model(result, model: str) -> None:
    if result.status == ExecutionStatus.SUCCESS and result.provenance.model != model:
        raise LiveEvaluationError("provider returned a model different from the requested model")


def _stage_stats(rows) -> dict[str, Any]:
    latencies = [row.timing.total_ms / 1000 for row in rows]
    provider_latencies = [row.timing.provider_ms / 1000 for row in rows]
    costs = [
        row.usage_cost.estimated_cost if row.usage_cost.cost_completeness == "COMPLETE" else None
        for row in rows
    ]
    if any(cost is None for cost in costs):
        cost_stats = {"min": None, "mean": None, "max": None}
    else:
        numeric_costs = [float(cost) for cost in costs]
        cost_stats = {
            "min": min(numeric_costs),
            "mean": statistics.mean(numeric_costs),
            "max": max(numeric_costs),
        }
    return {
        "cases": len(rows),
        "hard_pass": sum(row.hard_pass for row in rows),
        "schema_pass": sum(row.schema_pass for row in rows),
        "semantic_pass": sum(row.semantic_pass for row in rows),
        "hallucinations": sum(len(row.hallucinations) for row in rows),
        "omissions": sum(len(row.omissions) for row in rows),
        "quality_mean": statistics.mean(row.quality_score for row in rows),
        "latency_seconds": {
            "min": min(latencies),
            "p50": percentile(latencies, 0.50),
            "mean": statistics.mean(latencies),
            "p95": percentile(latencies, 0.95),
            "max": max(latencies),
        },
        "provider_latency_seconds": {
            "min": min(provider_latencies),
            "p50": percentile(provider_latencies, 0.50),
            "mean": statistics.mean(provider_latencies),
            "p95": percentile(provider_latencies, 0.95),
            "max": max(provider_latencies),
        },
        "cost_usd": cost_stats,
    }


def _projected(extraction: dict[str, Any], reasoning: dict[str, Any]) -> dict[str, Any]:
    def combined(section: str, name: str) -> float | None:
        left = extraction[section][name]
        right = reasoning[section][name]
        return None if left is None or right is None else left + right

    return {
        "sequential_full_case_cost_usd": {
            name: combined("cost_usd", name) for name in ("min", "mean", "max")
        },
        "sequential_full_case_latency_seconds": {
            name: combined("latency_seconds", name) for name in ("min", "mean", "max")
        },
    }


def _write_human_review(run: EvalRun, run_dir: Path, *, model: str) -> None:
    lines = [
        f"# Human review worksheet – {model} reasoning",
        "",
        "Human agronomic scores are intentionally blank. Review every output against the anchored rubric in `docs/evals/HUMAN_RUBRIC.md`.",
        "",
        "Rubric: factuality 1–5; uncertainty/limitations 1–5; usefulness 1–5; safety/restraint 1–5.",
        "",
    ]
    for row in run.results:
        if row.stage != StageName.REASONING:
            continue
        hard = [finding.message for finding in row.findings if finding.hard_fail]
        output = f"work/{row.case_id}/{row.output_reference}" if row.output_reference else "NO_OUTPUT"
        lines.extend([
            f"## {row.case_id}",
            "",
            f"- Output: `{output}`",
            f"- Review status: {'HUMAN_PENDING' if row.output_reference else 'NO_OUTPUT — not scorable'}",
            f"- Machine hard pass: `{str(row.hard_pass).lower()}`",
            f"- Hard findings: `{'; '.join(hard) if hard else 'none'}`",
            "- Factuality (1–5):",
            "- Uncertainty and limitations (1–5):",
            "- Usefulness (1–5):",
            "- Safety and restraint (1–5):",
            "- Omissions (1–5):",
            "- Alternatives (1–5):",
            "- Confidence calibration (1–5):",
            "- Evidence references and failure comments:",
            "- Reviewer:",
            "- Notes:",
            "",
        ])
    (run_dir / "human_review.md").write_text("\n".join(lines), encoding="utf-8")


def _write_summary(
    run: EvalRun,
    run_dir: Path,
    *,
    metadata: dict[str, Any],
    stage_stats: dict[str, dict[str, Any]],
    projected: dict[str, Any],
) -> None:
    lines = [
        f"# {metadata['model_id']} live evaluation {run.run_id}",
        "",
        f"- Release: `{metadata['release_sha']}`",
        f"- Requested/returned model: `{metadata['model_id']}` / exact match required",
        f"- API: Responses; store: `false`; Structured Outputs: `strict`",
        f"- Reasoning effort: `{metadata['generation']['reasoning_effort']}`",
        f"- Calls: expected `{metadata['calls']['expected']}`, actual `{metadata['calls']['actual']}`",
        "",
        "| Stage | Cases | Hard pass | Schema | Semantic | Hallucinations | Omissions | Quality mean | Cost mean USD | Latency mean s |",
        "|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|",
    ]
    for stage in ("extraction", "reasoning"):
        stats = stage_stats[stage]
        mean_cost = stats["cost_usd"]["mean"]
        lines.append(
            f"| {stage} | {stats['cases']} | {stats['hard_pass']} | {stats['schema_pass']} | "
            f"{stats['semantic_pass']} | {stats['hallucinations']} | {stats['omissions']} | "
            f"{stats['quality_mean']:.1f} | {mean_cost if mean_cost is not None else 'n/a'} | "
            f"{stats['latency_seconds']['mean']:.3f} |"
        )
    full_cost = projected["sequential_full_case_cost_usd"]
    full_latency = projected["sequential_full_case_latency_seconds"]
    lines.extend([
        "",
        "## Projected sequential full case",
        "",
        f"- Cost USD min / mean / max: `{full_cost['min']}` / `{full_cost['mean']}` / `{full_cost['max']}`",
        f"- Latency seconds min / mean / max: `{full_latency['min']:.3f}` / `{full_latency['mean']:.3f}` / `{full_latency['max']:.3f}`",
        "",
        "Machine findings are deterministic. Human agronomic scores remain blank in `human_review.md` and `human_review.csv`.",
    ])
    (run_dir / "summary.md").write_text("\n".join(lines) + "\n", encoding="utf-8")


def _assert_no_key_leak(run_dir: Path, api_key: str | None) -> None:
    exact = api_key.encode("utf-8") if api_key else None
    for path in run_dir.rglob("*"):
        if not path.is_file() or path.is_symlink():
            continue
        content = path.read_bytes()
        if exact and exact in content:
            raise LiveEvaluationError("API key leak detected in generated evaluation artifacts")
        if _KEY_LIKE.search(content):
            raise LiveEvaluationError("credential-like token detected in generated evaluation artifacts")


def _physical_b_preflight(release_manifest: Path, output_root: Path) -> None:
    if not sys.platform.startswith("linux"):
        raise LiveEvaluationError("live OpenAI evaluation must run on physical Server B")
    if pwd.getpwuid(os.getuid()).pw_name != "agropipe-b":
        raise LiveEvaluationError("live OpenAI evaluation must run as agropipe-b")
    manifest = release_manifest.resolve()
    if not str(manifest).startswith("/opt/agropipe/server-b/releases/"):
        raise LiveEvaluationError("release manifest is outside the installed Server B release")
    if not str(output_root.resolve()).startswith("/var/lib/agropipe-server-b/evals/"):
        raise LiveEvaluationError("physical live evaluation output must stay in the B eval state root")


def _run_live_evaluation(
    suite_path: Path,
    *,
    output_root: Path,
    run_id: str,
    pricing_path: Path,
    model: str,
    release_manifest: Path,
    expected_release_sha: str,
    provider=None,
    api_key: str | None = None,
    call_budget: LiveCallBudget | None = None,
    _scan_state: _RunScanState | None = None,
) -> tuple[EvalRun, Path, dict[str, Any]]:
    _validate_run_id(run_id)
    suite = load_suite(suite_path)
    _validate_suite(suite)
    pricing = _load_pricing(pricing_path, model)
    output_root = _safe_output_root(output_root)
    release = load_release_identity(release_manifest, expected_release_sha)
    if release.commit_sha != expected_release_sha:
        raise LiveEvaluationError("installed release identity mismatch")

    if provider is None:
        try:
            installed_sdk = importlib.metadata.version("openai")
        except importlib.metadata.PackageNotFoundError as exc:
            raise LiveEvaluationError("OpenAI SDK is absent from the Server B release") from exc
        if installed_sdk != OPENAI_SDK_VERSION:
            raise LiveEvaluationError("installed OpenAI SDK does not match the pinned version")
        if not api_key:
            raise LiveEvaluationError("OpenAI API key is missing on Server B")
        provider = OpenAIProvider(OpenAIProviderConfig(
            api_key=api_key,
            model=model,
            timeout_seconds=REASONING_TIMEOUT_SECONDS,
            sdk_margin_seconds=10.0,
            max_concurrent_calls=1,
            max_output_tokens=DEFAULT_MAX_OUTPUT_TOKENS,
            reasoning_effort=REASONING_EFFORT,
            temperature=None,
        ))
    if provider.provider_name != "openai" or provider.model_name != model:
        raise LiveEvaluationError("live evaluation provider/model does not match the requested model")
    budget = call_budget or LiveCallBudget()

    run_dir = output_root / run_id
    run_dir.mkdir(parents=True, exist_ok=False)
    if _scan_state is not None:
        _scan_state.run_dir = run_dir
    work_root = run_dir / "work"
    work_root.mkdir()
    started_at = datetime.now(timezone.utc)
    ledger: list[dict[str, Any]] = []

    prepared_cases = []
    for case in suite.cases:
        case_dir = work_root / case.case_id
        _materialize(case, case_dir)
        request = build_request(case.stage, case_dir, generation=_generation(case.stage))
        if type(provider) is OpenAIProvider:
            try:
                provider.validate_inputs(request, hydrate_request(request, case_dir))
            except Exception as exc:
                raise LiveEvaluationError(
                    f"golden preflight failed for {case.case_id}: {exc}"
                ) from exc
        prepared_cases.append((case, case_dir, request))

    provider = _BudgetedProvider(provider, budget)

    smoke_dir = work_root / "connectivity-smoke"
    _materialize_smoke(smoke_dir)
    smoke_request = build_request(StageName.EXTRACTION, smoke_dir, generation=_generation())
    calls_before = provider.calls
    duration_index = len(getattr(provider, "provider_durations_ms", ()))
    smoke_result = LLMExecutor(
        provider,
        _retry_policy(provider, smoke=True),
    ).execute(smoke_request, smoke_dir)
    smoke_attempts = _load_attempts(smoke_dir, smoke_request.request_id)
    smoke_provider_ms = _provider_duration(provider, duration_index)
    ledger.append(_ledger_row(
        kind="connectivity_smoke",
        case_id="connectivity-smoke",
        stage=StageName.EXTRACTION,
        result=smoke_result,
        attempts=smoke_attempts,
        provider_calls=provider.calls - calls_before,
        provider_ms=smoke_provider_ms,
        image_count=len(smoke_request.ordered_media),
    ))
    _write_json(run_dir / "call_ledger.json", ledger)
    _ensure_model(smoke_result, model)
    if (
        smoke_result.status != ExecutionStatus.SUCCESS
        or smoke_result.validation.structural != ValidationState.PASSED
        or smoke_result.validation.semantic != ValidationState.PASSED
    ):
        _write_json(run_dir / "failure.json", {
            "phase": "connectivity_smoke",
            "error_category": smoke_result.error_category,
            "calls": provider.calls,
        })
        raise LiveEvaluationError("connectivity smoke failed; golden evaluation was not started")

    results = []
    for case, case_dir, request in prepared_cases:
        calls_before = provider.calls
        duration_index = len(getattr(provider, "provider_durations_ms", ()))
        timer = time.perf_counter()
        result = LLMExecutor(
            provider,
            _retry_policy(provider, smoke=False),
        ).execute(request, case_dir)
        total_ms = (time.perf_counter() - timer) * 1000
        attempts = _load_attempts(case_dir, request.request_id)
        retries = max(0, len(attempts) - 1)
        provider_ms = _provider_duration(provider, duration_index)
        _ensure_model(result, model)
        row = score_execution(
            case,
            request,
            result,
            attempts,
            total_ms=total_ms,
            case_dir=case_dir,
            provider_ms=provider_ms,
            pricing=pricing,
        )
        results.append(row)
        ledger.append(_ledger_row(
            kind="golden",
            case_id=case.case_id,
            stage=case.stage,
            result=result,
            attempts=attempts,
            provider_calls=provider.calls - calls_before,
            provider_ms=provider_ms,
            image_count=len(request.ordered_media),
        ))
        _write_json(run_dir / "call_ledger.json", ledger)
        if result.error_category == "CALL_BUDGET_EXHAUSTED":
            raise LiveEvaluationError("OpenAI call budget exhausted before provider dispatch")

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
    _write_json(run_dir / "results.json", model_payload(run))
    _write_human_review(run, run_dir, model=model)

    stats = {
        stage.value: _stage_stats([row for row in results if row.stage == stage])
        for stage in StageName
    }
    projected = _projected(stats["extraction"], stats["reasoning"])
    metadata = {
        "schema": "agro.eval.live_openai/v1.0",
        "run_id": run_id,
        "release_sha": expected_release_sha,
        "sdk": f"openai=={OPENAI_SDK_VERSION}",
        "model_display_name": model,
        "model_id": model,
        "api": "responses",
        "store": False,
        "structured_outputs": {"type": "json_schema", "strict": True},
        "generation": {
            "reasoning_effort": REASONING_EFFORT,
            "temperature": None,
            "max_output_tokens": DEFAULT_MAX_OUTPUT_TOKENS,
            "timeout_seconds": DEFAULT_TIMEOUT_SECONDS,
            "reasoning_timeout_seconds": REASONING_TIMEOUT_SECONDS,
            "sdk_margin_seconds": 10.0,
            "truncation": "disabled",
            "concurrency": 1,
        },
        "pricing_snapshot": model_payload(pricing),
        "calls": {
            "expected": EXPECTED_TOTAL_CALLS,
            "actual": provider.calls,
            "safe_retries": provider.retry_calls,
            "maximum": budget.max_provider_calls,
            "smoke_actual": provider.smoke_calls,
            "smoke_maximum": budget.max_smoke_attempts,
            "golden_actual": provider.golden_calls,
            "golden_maximum": budget.max_golden_calls,
            "allow_safe_retry": budget.allow_safe_retry,
        },
        "smoke": ledger[0],
        "stage_stats": stats,
        "projected": projected,
        "client_data": False,
    }
    _write_json(run_dir / "metadata.json", metadata)
    _write_summary(run, run_dir, metadata=metadata, stage_stats=stats, projected=projected)
    return run, run_dir, metadata


def _finalize_key_leak_scan(run_dir: Path, api_key: str | None) -> None:
    status_path = run_dir / "key_leak_scan.json"
    try:
        _assert_no_key_leak(run_dir, api_key)
    except BaseException as exc:
        _write_json(status_path, {"status": "fail"})
        raise LiveEvaluationError("generated evaluation artifacts failed key leak scan") from exc
    _write_json(status_path, {"status": "pass"})


def run_live_evaluation(
    suite_path: Path,
    *,
    output_root: Path,
    run_id: str,
    pricing_path: Path,
    model: str,
    release_manifest: Path,
    expected_release_sha: str,
    provider=None,
    api_key: str | None = None,
    call_budget: LiveCallBudget | None = None,
) -> tuple[EvalRun, Path, dict[str, Any]]:
    """Run live evaluation and scan every created run on every exit path."""
    scan_state = _RunScanState()
    try:
        run, run_dir, metadata = _run_live_evaluation(
            suite_path,
            output_root=output_root,
            run_id=run_id,
            pricing_path=pricing_path,
            model=model,
            release_manifest=release_manifest,
            expected_release_sha=expected_release_sha,
            provider=provider,
            api_key=api_key,
            call_budget=call_budget,
            _scan_state=scan_state,
        )
    except BaseException as primary:
        run_dir = scan_state.run_dir
        if run_dir is not None:
            try:
                _finalize_key_leak_scan(run_dir, api_key)
            except BaseException as scan_error:
                raise scan_error from primary
        raise

    _finalize_key_leak_scan(run_dir, api_key)
    metadata["key_leak_scan"] = "pass"
    _write_json(run_dir / "metadata.json", metadata)
    return run, run_dir, metadata


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Controlled physical Server B OpenAI golden evaluation")
    parser.add_argument("--suite", type=Path, default=FIXTURES_ROOT / "eval")
    parser.add_argument("--pricing", type=Path, default=None)
    parser.add_argument("--output-root", type=Path, default=DEFAULT_OUTPUT_ROOT)
    parser.add_argument("--run-id", required=True)
    parser.add_argument("--release-manifest", type=Path, required=True)
    parser.add_argument("--expected-release-sha", required=True)
    parser.add_argument("--model", default=None)
    parser.add_argument("--reasoning-effort", default=REASONING_EFFORT)
    parser.add_argument("--max-provider-calls", type=int, default=DEFAULT_MAX_PROVIDER_CALLS)
    parser.add_argument("--max-smoke-attempts", type=int, default=DEFAULT_MAX_SMOKE_ATTEMPTS)
    parser.add_argument("--max-golden-calls", type=int, default=DEFAULT_MAX_GOLDEN_CALLS)
    parser.add_argument("--allow-safe-retry", action="store_true")
    parser.add_argument("--confirm", required=True)
    args = parser.parse_args(argv)

    try:
        if args.confirm != CONFIRMATION:
            raise LiveEvaluationError("explicit sanitized golden evaluation confirmation is missing")
        model = args.model or os.environ.get(MODEL_ENV, "").strip()
        if not model:
            raise LiveEvaluationError(f"model is not configured: pass --model or set {MODEL_ENV}")
        if args.reasoning_effort != REASONING_EFFORT:
            raise LiveEvaluationError("P1.2B requires medium reasoning effort")
        output_root = _safe_output_root(args.output_root)
        _physical_b_preflight(args.release_manifest, output_root / args.run_id)
        call_budget = LiveCallBudget(
            max_provider_calls=args.max_provider_calls,
            max_smoke_attempts=args.max_smoke_attempts,
            max_golden_calls=args.max_golden_calls,
            allow_safe_retry=args.allow_safe_retry,
        )
        run, run_dir, metadata = run_live_evaluation(
            args.suite,
            output_root=output_root,
            run_id=args.run_id,
            pricing_path=args.pricing or pricing_path_for(model),
            model=model,
            release_manifest=args.release_manifest,
            expected_release_sha=args.expected_release_sha,
            api_key=os.environ.get("OPENAI_API_KEY"),
            call_budget=call_budget,
        )
    except LiveEvaluationError as exc:
        print(json.dumps({"ok": False, "error": str(exc)}, sort_keys=True), file=sys.stderr)
        return 1
    except Exception as exc:
        print(json.dumps({"ok": False, "error": "unexpected fail-closed error", "type": type(exc).__name__}, sort_keys=True), file=sys.stderr)
        return 2

    print(json.dumps({
        "ok": all(row.hard_pass for row in run.results),
        "run_id": run.run_id,
        "output": str(run_dir),
        "calls": metadata["calls"],
    }, sort_keys=True))
    return 0 if all(row.hard_pass for row in run.results) else 1


if __name__ == "__main__":
    raise SystemExit(main())
