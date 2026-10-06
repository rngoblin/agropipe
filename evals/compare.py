"""Stage-separated aggregation and comparison for evaluation runs."""
from __future__ import annotations

from collections import defaultdict
from statistics import mean
from typing import Iterable

from llm_execution.contracts import StageName

from .contracts import EvalRun, EvalStageResult, StageAggregate


def percentile(values: Iterable[float], percentile_value: float) -> float:
    ordered = sorted(values)
    if not ordered:
        return 0.0
    if len(ordered) == 1:
        return ordered[0]
    rank = (len(ordered) - 1) * percentile_value
    lower = int(rank)
    upper = min(lower + 1, len(ordered) - 1)
    fraction = rank - lower
    return ordered[lower] + (ordered[upper] - ordered[lower]) * fraction


def aggregate_results(results: Iterable[EvalStageResult]) -> tuple[StageAggregate, ...]:
    groups: dict[tuple[StageName, str, str], list[EvalStageResult]] = defaultdict(list)
    for result in results:
        groups[(result.stage, result.provider, result.model)].append(result)

    aggregates = []
    for (stage, provider, model), rows in sorted(groups.items(), key=lambda item: tuple(map(str, item[0]))):
        count = len(rows)
        costs = [
            row.usage_cost.estimated_cost if row.usage_cost.cost_completeness == "COMPLETE" else None
            for row in rows
        ]
        currencies = {row.usage_cost.currency for row in rows if row.usage_cost.currency}
        cost_per_case = None if any(cost is None for cost in costs) else mean(costs)  # type: ignore[arg-type]
        aggregates.append(StageAggregate(
            stage=stage,
            provider=provider,
            model=model,
            case_count=count,
            hard_pass_rate=sum(row.hard_pass for row in rows) / count,
            schema_pass_rate=sum(row.schema_pass for row in rows) / count,
            semantic_pass_rate=sum(row.semantic_pass for row in rows) / count,
            hallucinations_per_case=sum(len(row.hallucinations) for row in rows) / count,
            omissions_per_case=sum(len(row.omissions) for row in rows) / count,
            quality_mean=mean(row.quality_score for row in rows),
            human_score_mean=None,
            latency_p50_ms=percentile((row.timing.total_ms for row in rows), 0.50),
            latency_p95_ms=percentile((row.timing.total_ms for row in rows), 0.95),
            cost_per_case=cost_per_case,
            currency=next(iter(currencies)) if len(currencies) == 1 else None,
        ))
    return tuple(aggregates)


def compare_runs(left: EvalRun, right: EvalRun) -> dict:
    """Compare A and B without mixing extraction and reasoning stages."""
    output: dict[str, object] = {
        "schema": "agro.eval.comparison/v1.0",
        "run_a": left.run_id,
        "run_b": right.run_id,
        "stages": {},
    }
    stages: dict[str, object] = output["stages"]  # type: ignore[assignment]
    for stage in StageName:
        left_rows = [row for row in left.aggregates if row.stage == stage]
        right_rows = [row for row in right.aggregates if row.stage == stage]
        stages[stage.value] = {
            "a": [row.model_dump(mode="json") for row in left_rows],
            "b": [row.model_dump(mode="json") for row in right_rows],
        }
    return output
