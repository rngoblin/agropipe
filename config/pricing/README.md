# Reviewed token pricing

`openai-gpt-5.6-sol-20261007.json` is a dated, manually reviewed USD token-rate
snapshot, not an inference-time web lookup. Review date: 2026-10-07. Estimator:
`cache-subset-tier/v2`; canonical token usage remains `agro.llm.usage/v2.0`.
The pricing schema v2 adds dimensions absent from the readable legacy v1.

| Actual tier / context | Ordinary input | Cache read | Cache write | Output |
|---|---:|---:|---:|---:|
| Standard (`default`), short | 4 | 0.4 | 5 | 20 |
| Standard, long | 8 | 0.8 | 10 | 30 |
| Fast (`priority` or `fast`), short | 8 | 0.8 | 10 | 40 |
| Fast, long | 16 | 1.6 | 20 | 60 |

Rates are per million tokens. Long context means **input total > 272,000**, and
applies to the whole request: 2× input and 1.5× output. Cache writes cost 1.25×
ordinary input but remain a **subset**, so subtract write tokens before pricing
ordinary input. Reasoning is already included in output. Proven regional/data
residency processing adds 10% to the token subtotal. Machine geography proves
nothing about that processing dimension.

Sources reviewed: [model rates and context rule](https://developers.openai.com/api/docs/models/gpt-5.6-sol),
[pricing and regional uplift](https://developers.openai.com/api/docs/pricing),
[Fast mode semantics](https://developers.openai.com/api/docs/guides/fast-mode),
[Responses request/response tier](https://developers.openai.com/api/reference/python/resources/responses/methods/create).
The published introductory Fast pricing is time limited (at least through
2026-11-21); this snapshot must be reviewed for later work. This is token cost,
not an invoice reconciliation including taxes, discounts or unrelated tools.

The pinned Python SDK 3.8.0 exposes `Response.service_tier` as an optional scalar
enum (`auto`, `default`, `flex`, `scale`, `priority`, `fast`, `ultrafast`). Omitted
request tier uses the API's `auto` selection; only a returned actual tier is
pricing evidence. The adapter records an omitted requested tier as null. This
snapshot prices only the reviewed Standard/Fast cards. `auto`, missing values,
and tiers without a reviewed card remain incomplete; there is no default-price
fallback. Unrecognized/non-scalar response values are sanitized to null.

Offline consumers can load `Pricing.model_validate_json(path.read_bytes())`,
then call `estimate(usage, pricing, provider=..., model=...,
actual_service_tier=..., regional_processing=...)`. Regional processing must be
an independently proven boolean, or `None` for unknown. No rate or region is
inferred from the requested tier. `Cost.amount` is the exact total only when
COMPLETE; component fields and `known_subtotal` may be partial. A subtotal with
unknown region is conditional base pricing, not a complete charge.

The existing evaluator passes the retained actual tier, but has no independent
regional evidence, so OpenAI evaluation costs remain PARTIAL. Legacy flat OpenAI
snapshots stay readable but cannot establish complete modern pricing. Historical
telemetry is read without modification; absent tier fields stay null. The new
optional fields preserve old-record readability, not forward readability by an
old deployment's strict parser. Update telemetry consumers before using the new
runtime. Signed remote-result contracts are unchanged.

A future live run requires an aligned B release plus a newly authorized R06
profile/route because the OpenAI adapter source hash changes. Never substitute
new adapter bytes beneath the accepted old digest. This accounting change does
not authorize deployment or another provider request.
