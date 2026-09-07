"""Provider-neutral execution layer for application-owned LLM stages."""

from .contracts import (
    ExecutionDisposition,
    ExecutionStatus,
    HumanCorrection,
    LLMAttempt,
    LLMRequest,
    LLMResult,
    RetryPolicy,
)
from .executor import LLMExecutor, apply_human_correction
from .providers import LLMProvider, MockLLMProvider, MockScenario
from .stages import build_request

__all__ = [
    "ExecutionStatus",
    "ExecutionDisposition",
    "HumanCorrection",
    "LLMAttempt",
    "LLMExecutor",
    "LLMProvider",
    "LLMRequest",
    "LLMResult",
    "MockLLMProvider",
    "MockScenario",
    "RetryPolicy",
    "apply_human_correction",
    "build_request",
]
