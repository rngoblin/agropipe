"""Versioned provider-neutral accounting; unknown is never a free attempt."""
from datetime import date
from decimal import Decimal
from typing import Literal, get_args

from pydantic import Field, model_validator
from .contracts import FrozenModel, TokenUsage


ServiceTier = Literal['auto', 'default', 'flex', 'scale', 'priority', 'fast', 'ultrafast']


def safe_service_tier(value):
    """Only scalar SDK tier enums may enter durable evidence."""
    return value if isinstance(value, str) and value in get_args(ServiceTier) else None


class CanonicalUsage(FrozenModel):
    schema_id: Literal['agro.llm.usage/v2.0'] = 'agro.llm.usage/v2.0'
    input_total_tokens: int | None = Field(default=None, ge=0)
    input_uncached_tokens: int | None = Field(default=None, ge=0)
    input_cache_read_tokens: int | None = Field(default=None, ge=0)
    input_cache_write_tokens: int | None = Field(default=None, ge=0)
    output_total_tokens: int | None = Field(default=None, ge=0)
    output_reasoning_tokens: int | None = Field(default=None, ge=0)
    output_visible_tokens: int | None = Field(default=None, ge=0)
    # OpenAI writes are a subset of uncached input; Anthropic writes are additive.
    # Token partition is independent of the versioned pricing policy.
    input_partition: Literal['uncached_plus_read', 'uncached_plus_read_plus_write']

    @model_validator(mode='after')
    def consistent(self):
        parts = [self.input_uncached_tokens, self.input_cache_read_tokens]
        if self.input_partition == 'uncached_plus_read_plus_write':
            parts.append(self.input_cache_write_tokens)
        if self.input_total_tokens is not None and all(x is not None for x in parts):
            if sum(parts) != self.input_total_tokens:
                raise ValueError('inconsistent input partition')
        if (self.input_partition == 'uncached_plus_read'
                and self.input_cache_write_tokens is not None
                and self.input_uncached_tokens is not None
                and self.input_cache_write_tokens > self.input_uncached_tokens):
            raise ValueError('cache-write subset exceeds uncached input')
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


class TokenRates(FrozenModel):
    input_uncached_per_million: Decimal = Field(ge=0, allow_inf_nan=False)
    input_cache_read_per_million: Decimal = Field(ge=0, allow_inf_nan=False)
    input_cache_write_per_million: Decimal = Field(ge=0, allow_inf_nan=False)
    output_per_million: Decimal = Field(ge=0, allow_inf_nan=False)


class ContextRates(FrozenModel):
    short: TokenRates
    long: TokenRates


class Pricing(FrozenModel):
    schema_id: Literal['agro.llm.pricing/v1.0', 'agro.llm.pricing/v2.0'] = 'agro.llm.pricing/v1.0'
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

    # v1 remains readable. Only reviewed v2 schedules prove OpenAI dimensions.
    long_context_threshold: int | None = Field(default=None, ge=0)
    regional_uplift_rate: Decimal | None = Field(default=None, ge=0, allow_inf_nan=False)
    service_tier_rates: dict[ServiceTier, ContextRates] = Field(default_factory=dict)
    source_urls: tuple[str, ...] = ()

    @model_validator(mode='after')
    def schedule_complete(self):
        if self.schema_id == 'agro.llm.pricing/v2.0':
            if (self.provider != 'openai' or self.long_context_threshold is None
                    or self.regional_uplift_rate is None or not self.service_tier_rates
                    or 'auto' in self.service_tier_rates or not self.source_urls):
                raise ValueError('v2 pricing requires reviewed explicit OpenAI dimensions')
        return self


class Cost(FrozenModel):
    amount: Decimal | None = None
    known_subtotal: Decimal = Decimal(0)
    completeness: Literal['COMPLETE', 'PARTIAL', 'UNKNOWN'] = 'UNKNOWN'
    currency: str | None = None
    pricing_snapshot_id: str | None = None

    # Historical serialized costs must not acquire a new estimator attribution.
    estimator_version: Literal['cache-subset-tier/v2'] | None = None
    ordinary_uncached_cost: Decimal | None = None
    cache_write_cost: Decimal | None = None
    cache_read_cost: Decimal | None = None
    output_cost: Decimal | None = None
    regional_uplift: Decimal | None = None
    context_tier: Literal['short', 'long'] | None = None
    missing_dimensions: tuple[str, ...] = ()


def estimate(usage, pricing, *, provider, model, requested_service_tier=None,
             actual_service_tier=None, regional_processing=None):
    """Price observed dimensions only; requested tier is never actual evidence.

    regional_processing must come from reviewed endpoint/processing configuration,
    not machine geography. None means that this dimension has not been proven.
    amount is the complete total; component costs/known_subtotal can be partial.
    No network access, model defaults or live pricing lookup occurs here.
    """
    if pricing is None:
        return Cost()
    info = dict(currency=pricing.currency, pricing_snapshot_id=pricing.snapshot_id,
                estimator_version='cache-subset-tier/v2')
    if usage is None or provider != pricing.provider or model != pricing.model:
        return Cost(**info)
    try:
        usage = CanonicalUsage.model_validate(usage.model_dump())
    except (ValueError, AttributeError):
        return Cost(**info, missing_dimensions=('valid_usage',))
    if regional_processing is not None and type(regional_processing) is not bool:
        raise ValueError('regional_processing must be proven bool or unknown')
    missing = []
    rates = pricing
    context = None
    if provider == 'openai':
        if usage.input_partition != 'uncached_plus_read':
            return Cost(**info, missing_dimensions=('openai_input_partition',))
        if pricing.schema_id != 'agro.llm.pricing/v2.0':
            meaningful = usage.input_total_tokens is not None or usage.output_total_tokens is not None
            return Cost(**info, completeness='PARTIAL' if meaningful else 'UNKNOWN',
                        missing_dimensions=('versioned_pricing_dimensions',))
        tier = safe_service_tier(actual_service_tier)
        if tier not in pricing.service_tier_rates:
            missing.append('actual_service_tier')
        if usage.input_total_tokens is None:
            missing.append('input_total_tokens')
        else:
            context = 'long' if usage.input_total_tokens > pricing.long_context_threshold else 'short'
        if regional_processing is None:
            missing.append('regional_processing')
        if tier in pricing.service_tier_rates and context is not None:
            rates = getattr(pricing.service_tier_rates[tier], context)
        else:
            meaningful = usage.input_total_tokens is not None and usage.output_total_tokens is not None
            return Cost(**info, completeness='PARTIAL' if meaningful else 'UNKNOWN',
                        context_tier=context, missing_dimensions=tuple(missing))
    ordinary = usage.input_uncached_tokens
    if usage.input_partition == 'uncached_plus_read':
        ordinary = (ordinary - usage.input_cache_write_tokens
                    if ordinary is not None and usage.input_cache_write_tokens is not None else None)
    buckets = {
        'ordinary_uncached_cost': (ordinary, rates.input_uncached_per_million),
        'cache_write_cost': (usage.input_cache_write_tokens, rates.input_cache_write_per_million),
        'cache_read_cost': (usage.input_cache_read_tokens, rates.input_cache_read_per_million),
        'output_cost': (usage.output_total_tokens, rates.output_per_million),
    }
    # Preserve the R05 all-or-unknown contract for additive Anthropic usage.
    if provider == 'anthropic' and any(
            tokens is None or (tokens != 0 and rate is None)
            for tokens, rate in buckets.values()):
        return Cost(**info)
    components = {}
    for name, (tokens, rate) in buckets.items():
        if tokens is None or (tokens != 0 and rate is None):
            components[name] = None
            missing.append(name)
        else:
            components[name] = Decimal(tokens) * (rate or 0) / 1_000_000
    subtotal = sum((v for v in components.values() if v is not None), Decimal(0))
    all_components = all(v is not None for v in components.values())
    uplift = Decimal(0)
    if provider == 'openai':
        uplift = (subtotal * pricing.regional_uplift_rate if regional_processing and all_components
                  else Decimal(0) if regional_processing is False else None)
    if uplift is not None:
        subtotal += uplift
    complete = not missing and uplift is not None
    meaningful = any(v is not None for v in components.values())
    return Cost(**info, **components, amount=subtotal if complete else None,
                known_subtotal=subtotal, regional_uplift=uplift, context_tier=context,
                missing_dimensions=tuple(missing),
                completeness='COMPLETE' if complete else 'PARTIAL' if meaningful else 'UNKNOWN')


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
