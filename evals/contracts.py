"""Evaluation-only metadata contracts.

These models intentionally do not extend or replace production domain schemas.
They describe evaluation inputs, deterministic checks, findings and aggregates.
"""
from __future__ import annotations

from llm_execution.usage import Pricing

from datetime import date, datetime
import math
from enum import Enum
from typing import Annotated, Any, Literal

from pydantic import Field, StringConstraints, field_validator, model_validator

from llm_execution.contracts import FrozenModel, StageName


SafeId = Annotated[str, StringConstraints(pattern=r"^[a-z0-9][a-z0-9_-]{2,79}$")]


class FindingKind(str, Enum):
    STRUCTURAL = "structural"
    SEMANTIC = "semantic"
    HALLUCINATION = "hallucination"
    OMISSION = "omission"
    PRIVACY = "privacy"
    EXECUTION = "execution"
    REVIEW = "human_review"


class Severity(str, Enum):
    CRITICAL = "critical"
    HIGH = "high"
    MEDIUM = "medium"
    LOW = "low"


class FactOperator(str, Enum):
    EXISTS = "exists"
    EQUALS = "equals"
    ONE_OF = "one_of"
    YIELD_RANGE_KG_HA = "yield_range_kg_ha"
    IS_NULL = "is_null"
    CONTAINS = "contains"
    LENGTH_AT_LEAST = "length_at_least"
    LESS_OR_EQUAL = "less_or_equal"
    GREATER_OR_EQUAL = "greater_or_equal"
    CONTAINS_TEXT = "contains_text"
    CONTAINS_ANY_TEXT = "contains_any_text"
    NO_ACTIVE_PROTECTION = "no_active_protection"
    NO_CALCULATED_ECONOMICS = "no_calculated_economics"
    UNIQUE_ITEM_FIELD_LESS_OR_EQUAL = "unique_item_field_less_or_equal"


class SourceFile(FrozenModel):
    target: str
    source: str

    @field_validator("target", "source")
    @classmethod
    def relative_safe_path(cls, value: str) -> str:
        normalized = value.replace("\\", "/")
        if not value or value.startswith("/") or ".." in normalized.split("/"):
            raise ValueError("fixture file paths must be safe relative paths")
        return normalized


class EvalExpectation(FrozenModel):
    expectation_id: SafeId
    label: str = Field(min_length=1)
    pointer: str
    operator: FactOperator
    expected: Any = None
    group: str = "general"
    severity: Severity = Severity.MEDIUM
    hard_fail: bool = False
    review_on_mismatch: bool = False

    @field_validator("pointer")
    @classmethod
    def valid_json_pointer(cls, value: str) -> str:
        if value != "" and not value.startswith("/"):
            raise ValueError("pointer must be an RFC 6901 JSON pointer")
        return value

    @model_validator(mode="after")
    def expected_value_matches_operator(self):
        operators_requiring_expected = {
            FactOperator.EQUALS,
            FactOperator.ONE_OF,
            FactOperator.YIELD_RANGE_KG_HA,
            FactOperator.CONTAINS,
            FactOperator.LENGTH_AT_LEAST,
            FactOperator.LESS_OR_EQUAL,
            FactOperator.GREATER_OR_EQUAL,
            FactOperator.CONTAINS_TEXT,
            FactOperator.CONTAINS_ANY_TEXT,
            FactOperator.UNIQUE_ITEM_FIELD_LESS_OR_EQUAL,
        }
        if self.operator in operators_requiring_expected and self.expected is None:
            raise ValueError(f"{self.operator.value} requires expected")
        if self.operator == FactOperator.ONE_OF and (not isinstance(self.expected, list) or not self.expected):
            raise ValueError("one_of requires a nonempty list")
        if self.operator == FactOperator.CONTAINS_ANY_TEXT and (
            not isinstance(self.expected, list)
            or not self.expected
            or any(not isinstance(item, str) or not item for item in self.expected)
        ):
            raise ValueError("contains_any_text requires a nonempty string list")
        if self.operator == FactOperator.UNIQUE_ITEM_FIELD_LESS_OR_EQUAL:
            value = self.expected
            if (
                not isinstance(value, dict)
                or set(value) != {
                    "match_field", "match_value", "value_field", "threshold"
                }
                or not isinstance(value["match_field"], str)
                or not value["match_field"]
                or not isinstance(value["value_field"], str)
                or not value["value_field"]
                or isinstance(value["threshold"], bool)
                or not isinstance(value["threshold"], (int, float))
                or not math.isfinite(value["threshold"])
            ):
                raise ValueError(
                    "unique_item_field_less_or_equal requires a match field/value, "
                    "value field and finite threshold"
                )
        if self.operator == FactOperator.YIELD_RANGE_KG_HA:
            value = self.expected
            if (not isinstance(value, list) or len(value) != 2
                    or any(isinstance(v, bool) or not isinstance(v, (int, float))
                           or not math.isfinite(v) or v < 0 for v in value)
                    or value[0] > value[1]):
                raise ValueError("yield range requires two ordered finite kg/ha bounds")
        return self


class RecordedResponse(FrozenModel):
    source: str
    provider: str = Field(min_length=1)
    model: str = Field(min_length=1)
    input_tokens: int | None = Field(default=None, ge=0)
    output_tokens: int | None = Field(default=None, ge=0)
    cached_input_tokens: int | None = Field(default=None, ge=0)

    @field_validator("source")
    @classmethod
    def safe_source(cls, value: str) -> str:
        normalized = value.replace("\\", "/")
        if not value or value.startswith("/") or ".." in normalized.split("/"):
            raise ValueError("recorded response must use a safe relative path")
        return normalized


class EvalCase(FrozenModel):
    schema_id: Literal["agro.eval.case/v1.0"] = Field(
        default="agro.eval.case/v1.0", alias="schema"
    )
    case_id: SafeId
    title: str = Field(min_length=1)
    stage: StageName
    tags: tuple[str, ...]
    input_bundle: tuple[SourceFile, ...]
    recorded_response: RecordedResponse
    expected_schema: str
    required_facts: tuple[EvalExpectation, ...]
    prohibited_claims: tuple[EvalExpectation, ...]
    expected_uncertainty: tuple[str, ...] = ()
    uncertainty_requires_review: bool = False
    privacy_forbidden: tuple[str, ...] = ()
    reference_answer: str | None = None

    @model_validator(mode="after")
    def expectations_are_unique_and_meaningful(self):
        identifiers = [item.expectation_id for item in self.required_facts + self.prohibited_claims]
        if len(identifiers) != len(set(identifiers)):
            raise ValueError("expectation ids must be unique within a case")
        if not self.input_bundle:
            raise ValueError("input_bundle cannot be empty")
        if not self.required_facts:
            raise ValueError("required_facts cannot be empty")
        return self


class PricingSnapshot(FrozenModel):
    snapshot_id: SafeId
    currency: str = Field(min_length=3, max_length=3)
    model: str | None = None
    effective_date: date | None = None
    source_url: str | None = None
    input_per_million: float = Field(ge=0)
    output_per_million: float = Field(ge=0)
    cached_input_per_million: float | None = Field(default=None, ge=0)


class EvalSuite(FrozenModel):
    schema_id: Literal["agro.eval.suite/v1.0", "agro.eval.suite/v1.1"] = Field(
        default="agro.eval.suite/v1.1", alias="schema"
    )
    suite_id: SafeId
    cases: tuple[EvalCase, ...]
    pricing_snapshot: Pricing | PricingSnapshot | None = None

    @model_validator(mode="after")
    def suite_has_unique_cases_and_both_stages(self):
        ids = [case.case_id for case in self.cases]
        if len(ids) != len(set(ids)):
            raise ValueError("case ids must be unique")
        stages = {case.stage for case in self.cases}
        if stages != {StageName.EXTRACTION, StageName.REASONING}:
            raise ValueError("suite must contain extraction and reasoning cases")
        counts = {stage: sum(case.stage == stage for case in self.cases) for stage in stages}
        if any(count < 5 for count in counts.values()):
            raise ValueError("suite must contain at least five cases for each stage")
        return self


class EvalMetric(FrozenModel):
    name: str
    value: float | int | bool | None
    unit: str | None = None
    group: str = "general"


class EvalFinding(FrozenModel):
    finding_id: str
    kind: FindingKind
    severity: Severity
    message: str
    pointer: str | None = None
    hard_fail: bool = False


class EvalTiming(FrozenModel):
    total_ms: float = Field(ge=0)
    provider_ms: float = Field(ge=0)
    validation_ms: float = Field(ge=0)
    retries: int = Field(ge=0)
    attempts: int = Field(ge=1)
    timeout: bool
    ambiguous: bool


class EvalUsageCost(FrozenModel):
    provider: str
    model: str
    input_tokens: int | None = Field(default=None, ge=0)
    output_tokens: int | None = Field(default=None, ge=0)
    cached_input_tokens: int | None = Field(default=None, ge=0)
    image_count: int = Field(ge=0)
    estimated_cost: float | None = Field(default=None, ge=0)
    known_cost_subtotal: float = Field(default=0, ge=0)
    cost_completeness: Literal['COMPLETE', 'PARTIAL', 'UNKNOWN'] = 'UNKNOWN'
    accounting_policy: Literal['legacy', 'canonical/v2'] = 'legacy'
    currency: str | None = None
    pricing_snapshot_id: str | None = None


class EvalStageResult(FrozenModel):
    schema_id: Literal["agro.eval.stage_result/v1.0", "agro.eval.stage_result/v1.1"] = Field(
        default="agro.eval.stage_result/v1.1", alias="schema"
    )
    case_id: SafeId
    stage: StageName
    provider: str
    model: str
    execution_status: str
    hard_pass: bool
    schema_pass: bool
    semantic_pass: bool
    quality_score: float = Field(ge=0, le=100)
    metrics: tuple[EvalMetric, ...]
    findings: tuple[EvalFinding, ...]
    hallucinations: tuple[EvalFinding, ...]
    omissions: tuple[EvalFinding, ...]
    timing: EvalTiming
    usage_cost: EvalUsageCost
    output_reference: str | None = None


class HumanReviewRow(FrozenModel):
    case_id: SafeId
    stage: StageName
    factuality_1_5: int | None = Field(default=None, ge=1, le=5)
    uncertainty_1_5: int | None = Field(default=None, ge=1, le=5)
    usefulness_1_5: int | None = Field(default=None, ge=1, le=5)
    safety_1_5: int | None = Field(default=None, ge=1, le=5)
    reviewer: str | None = None
    notes: str | None = None


class StageAggregate(FrozenModel):
    stage: StageName
    provider: str
    model: str
    case_count: int = Field(ge=1)
    hard_pass_rate: float = Field(ge=0, le=1)
    schema_pass_rate: float = Field(ge=0, le=1)
    semantic_pass_rate: float = Field(ge=0, le=1)
    hallucinations_per_case: float = Field(ge=0)
    omissions_per_case: float = Field(ge=0)
    quality_mean: float = Field(ge=0, le=100)
    human_score_mean: float | None = Field(default=None, ge=1, le=5)
    latency_p50_ms: float = Field(ge=0)
    latency_p95_ms: float = Field(ge=0)
    cost_per_case: float | None = Field(default=None, ge=0)
    currency: str | None = None


class EvalRun(FrozenModel):
    schema_id: Literal["agro.eval.run/v1.0", "agro.eval.run/v1.1"] = Field(
        default="agro.eval.run/v1.1", alias="schema"
    )
    run_id: SafeId
    suite_id: SafeId
    started_at: datetime
    completed_at: datetime
    results: tuple[EvalStageResult, ...]
    aggregates: tuple[StageAggregate, ...]
    human_review: tuple[HumanReviewRow, ...]

    @field_validator("started_at", "completed_at")
    @classmethod
    def timestamp_has_timezone(cls, value: datetime) -> datetime:
        if value.tzinfo is None or value.utcoffset() is None:
            raise ValueError("timestamps must include timezone")
        return value
