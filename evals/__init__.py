"""Hermetic, provider-neutral evaluation harness for recorded LLM outputs."""

from .compare import compare_runs
from .contracts import (
    EvalCase,
    EvalFinding,
    EvalMetric,
    EvalRun,
    EvalStageResult,
    EvalSuite,
)
from .evaluator import evaluate_case, evaluate_suite
from .replay import ReplayProvider

__all__ = [
    "EvalCase",
    "EvalFinding",
    "EvalMetric",
    "EvalRun",
    "EvalStageResult",
    "EvalSuite",
    "ReplayProvider",
    "compare_runs",
    "evaluate_case",
    "evaluate_suite",
]
