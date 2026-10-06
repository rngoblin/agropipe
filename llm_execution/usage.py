"""Versioned provider-neutral accounting; unknown is never a free attempt."""
from datetime import date
from decimal import Decimal
from typing import Literal

from pydantic import Field, model_validator
from .contracts import FrozenModel, TokenUsage


class CanonicalUsage(FrozenModel):
    schema_id: Literal['agro.llm.usage/v2.0'] = 'agro.llm.usage/v2.0'
    input_total_tokens: int | None = Field(default=None, ge=0)
    input_uncached_tokens: int | None = Field(default=None, ge=0)
    input_cache_read_tokens: int | None = Field(default=None, ge=0)
    input_cache_write_tokens: int | None = Field(default=None, ge=0)
    output_total_tokens: int | None = Field(default=None, ge=0)
    output_reasoning_tokens: int | None = Field(default=None, ge=0)
    output_visible_tokens: int | None = Field(default=None, ge=0)
    # OpenAI writes are an input subset billed at the ordinary input rate in
    # this adapter policy, not a separately additive input bucket.
    input_partition: Literal['uncached_plus_read', 'uncached_plus_read_plus_write']

    @model_validator(mode='after')
    def consistent(self):
        parts = [self.input_uncached_tokens, self.input_cache_read_tokens]
        if self.input_partition == 'uncached_plus_read_plus_write':
            parts.append(self.input_cache_write_tokens)
        if self.input_total_tokens is not None and all(x is not None for x in parts):
            if sum(parts) != self.input_total_tokens:
                raise ValueError('inconsistent input partition')
        for part in (self.output_reasoning_tokens, self.output_visible_tokens):
            if part is not None and self.output_total_tokens is not None and part > self.output_total_tokens:
                raise ValueError('output subset exceeds total')
        return self


class ProviderTokenUsage(TokenUsage):
    """Adapter-only extension. Legacy wire/attempt serialization stays v1.

    Pydantic deliberately serializes a TokenUsage-typed field as its declared
    base type. Canonical evidence is persisted separately in telemetry v1.
    """
    canonical: CanonicalUsage


class Pricing(FrozenModel):
    schema_id: Literal['agro.llm.pricing/v1.0'] = 'agro.llm.pricing/v1.0'
    snapshot_id: str = Field(min_length=1, max_length=128)
    provider: str = Field(min_length=1, max_length=64)
    model: str = Field(min_length=1, max_length=128)
    currency: str = Field(pattern=r'^[A-Z]{3}$')
    unit: Literal['per_1m_tokens'] = 'per_1m_tokens'
    effective_date: date
    input_uncached_per_million: Decimal | None = Field(default=None, ge=0)
    input_cache_read_per_million: Decimal | None = Field(default=None, ge=0)
    input_cache_write_per_million: Decimal | None = Field(default=None, ge=0)
    output_per_million: Decimal | None = Field(default=None, ge=0)


class Cost(FrozenModel):
    amount: Decimal | None = None
    known_subtotal: Decimal = Decimal(0)
    completeness: Literal['COMPLETE', 'PARTIAL', 'UNKNOWN'] = 'UNKNOWN'
    currency: str | None = None
    pricing_snapshot_id: str | None = None


def estimate(usage, pricing, *, provider, model):
    if pricing is None:
        return Cost()
    info = dict(currency=pricing.currency, pricing_snapshot_id=pricing.snapshot_id)
    if usage is None or provider != pricing.provider or model != pricing.model:
        return Cost(**info)
    buckets = [(usage.input_uncached_tokens, pricing.input_uncached_per_million),
               (usage.input_cache_read_tokens, pricing.input_cache_read_per_million),
               (usage.output_total_tokens, pricing.output_per_million)]
    if usage.input_partition == 'uncached_plus_read_plus_write':
        buckets.append((usage.input_cache_write_tokens, pricing.input_cache_write_per_million))
    if any(tokens is None or (tokens != 0 and rate is None) for tokens, rate in buckets):
        return Cost(**info)
    amount = sum((Decimal(tokens) * (rate or 0) for tokens, rate in buckets), Decimal(0)) / 1_000_000
    return Cost(amount=amount, known_subtotal=amount, completeness='COMPLETE', **info)


def aggregate(costs):
    costs = tuple(costs)
    currencies = {x.currency for x in costs if x.currency is not None}
    if len(currencies) > 1:
        return Cost()
    known = [x for x in costs if x.completeness != 'UNKNOWN']
    subtotal = sum((x.known_subtotal for x in known), Decimal(0))
    complete = bool(costs) and all(x.completeness == 'COMPLETE' for x in costs)
    return Cost(amount=subtotal if complete else None, known_subtotal=subtotal,
                completeness='COMPLETE' if complete else ('PARTIAL' if known else 'UNKNOWN'),
                currency=next(iter(currencies), None))
