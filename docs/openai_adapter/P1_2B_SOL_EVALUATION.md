# P1.2B GPT-5.6 Sol evaluation evidence

## Result

**BLOCKED at the mandatory connectivity smoke.** The controlled runner did
not start any golden extraction or reasoning case.

Execution release:
`03b6b0382358ea76f83e837da01546c3cb5401ce`.

Run ID: `sol-live-20260908-212357`.

## OpenAI profile

- SDK: `openai==3.8.0`;
- exact model ID: `gpt-5.6-sol`;
- API: Responses API;
- reasoning effort: `medium`;
- persistence: `store=false`;
- output contract: strict JSON Schema Structured Outputs;
- concurrency: `1`.

The exact model ID and price snapshot were verified on 2026-09-09 against the
[official OpenAI model page](https://developers.openai.com/api/docs/models/gpt-5.6-sol).

## Connectivity smoke

| Metric | Result |
| --- | --- |
| Provider calls | 1 |
| Retries | 0 |
| Status | `provider_error` |
| Disposition | `terminal` |
| HTTP status | 429 |
| Sanitized provider code | `credit_balance_exhausted` |
| Project category | `provider_quota_unavailable` |
| Provider latency | 6.398 s |
| Total attempt latency | 6.433 s |
| Token usage | not returned |
| Cost | not measurable from API usage |

The terminal quota classification is intentionally not retryable. The normal
call plan was 1 smoke plus 10 golden calls; actual calls were 1. No golden call
was attempted after the failed smoke.

## Extraction

Not executed. Hard pass, semantic reliability, hallucinations, omissions,
latency and cost per case are **not measured**.

## Reasoning

Not executed. Hard pass, semantic reliability, hallucinations, omissions,
latency and cost per case are **not measured**. A human agronomic worksheet
was therefore not generated and no human score was assigned.

## Projected full case

Mean/max cost and sequential latency cannot be projected from this run because
the provider returned no successful usage sample.

## Fixture blocker resolved before the smoke

The first fail-closed attempt (`sol-live-20260908-210654`) made zero provider
calls and exposed that the historical `fixtures/photos/*.jpg` files were
zero-byte placeholders. It also exposed that grain and silage referenced the
same files despite mutually exclusive maturity evidence.

Release `03b6b038...` adds dedicated deterministic JPEG evidence under
`fixtures/eval/photos/`, with separate grain/silage scenarios, no EXIF and a
visible `NOT CLIENT DATA` marker. It does not change prompts, domain schemas or
evaluator scoring. Full regression after this repair: **550 passed**. The
hermetic 10-case replay passed before and after the live smoke with 100% hard,
schema and semantic pass rates and zero recorded hallucinations or omissions.

## Evidence

The generated run is intentionally not committed. Operator-local evidence:

- `build/evals/sol-live-20260908-212357/call_ledger.json`, SHA-256
  `8cba991d3f40d9d28355a3278b82f773c775bafb4750d8a0620584c684498dec`;
- `build/evals/sol-live-20260908-212357/failure.json`, SHA-256
  `c89beba6a04551feac2b6698529fdc924a3e8e5ff695e904a932d2d213c0ef79`.

The corresponding B-side evidence remains under
`/var/lib/agropipe-server-b/evals/sol-live-20260908-212357/`.

## Safety

- client data: none;
- live case `2026-09-08_001`: not referenced or used;
- OpenAI key: remains only in the B evaluation environment file, owned by
  `root:agropipe-b` with mode `0640`;
- exact-key scan: zero matches in Git release files, evaluation artifacts,
  journald, process arguments and process environments after the run;
- Server A: OpenAI SDK absent, key absent, provider module/config absent;
- Server B service after the run: healthy, exact release, provider `mock`;
- production workflow: not switched;
- P1.2C: not started.

## Recommendation

- Extraction production-capable: **NEEDS_REVIEW** (not executed).
- Reasoning production-capable: **NEEDS_REVIEW** (not executed).
- Proceed to P1.2C: **NO**.

The OpenAI project used by Server B must receive available API credit or an
appropriate spend limit. A new controlled run requires a separate explicit
operator instruction; this failed run must not be retried blindly.
