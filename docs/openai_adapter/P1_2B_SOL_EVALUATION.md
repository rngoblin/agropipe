# P1.2B GPT-5.6 Sol evaluation evidence

## Result

**BLOCKED pending a new mandatory connectivity smoke.** The second
operator-triggered smoke reached OpenAI and returned a structurally valid
extraction, but the project semantic validator rejected its image filename.
The adapter defect is fixed and fully tested at
`8a5cf0200e3d879e22a5c1e8cb5990e76371b905`. No golden extraction or
reasoning case has been started.

Second smoke execution release:
`1b5d9fe444945cfeb0ed66f57d0075041210081c`.

Run ID: `sol-live-20260909-091709`.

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

## Second connectivity smoke

| Metric | Result |
| --- | --- |
| Provider calls | 1 |
| Retries | 0 |
| Provider response | completed |
| Structural validation | passed |
| Semantic validation | failed |
| Project status | `invalid_output` |
| Project disposition | `terminal` |
| Failure | returned `frames.file=image_1`; materialized file is `paper.jpg` |
| Input tokens | 10,247 |
| Cached input tokens | 0 |
| Output tokens | 1,972 |
| Provider latency | 41.387 s |
| Total attempt latency | 41.420 s |
| Estimated cost | USD 0.080428 |

The output correctly preserved the synthetic smoke's limitations and did not
invent field observations. The only validator failure was the unbound image
filename. The adapter had sent image bytes and their order but not the
canonical filename required by `frames[].file`.

The fix adds a sanitized canonical filename label immediately before every
`input_image`. It rejects arbitrary/original filenames locally and therefore
does not weaken the privacy boundary. Prompts, domain schemas and evaluator
scoring are unchanged. Full regression: **551 passed**. The hermetic 10-case
replay remains at 100% hard/schema/semantic pass with zero recorded
hallucinations or omissions.

## Call history

- `sol-live-20260908-210654`: preflight rejected zero-byte legacy JPEGs; 0 API
  calls.
- `sol-live-20260908-212357`: terminal `credit_balance_exhausted`; 1 API call,
  0 retry, golden suite not started.
- `sol-live-20260909-091709`: completed provider response, local semantic
  filename failure; 1 API call, 0 retry, golden suite not started.

Total OpenAI calls across P1.2B attempts so far: **2**. Both reruns were
operator-triggered; neither was an automatic ambiguous retry.

## Extraction

Golden cases not executed. Hard pass, semantic reliability, hallucinations,
omissions, latency and cost per case are **not measured**.

## Reasoning

Golden cases not executed. Hard pass, semantic reliability, hallucinations,
omissions, latency and cost per case are **not measured**. A human agronomic
worksheet was therefore not generated and no human score was assigned.

## Projected full case

Mean/max cost and sequential latency cannot be projected from a connectivity
smoke alone.

## Fixture blocker resolved before the second smoke

The first fail-closed preflight exposed that historical
`fixtures/photos/*.jpg` files were zero-byte placeholders and that grain and
silage shared files despite mutually exclusive maturity evidence.

Release `03b6b038...` added dedicated deterministic JPEG evidence under
`fixtures/eval/photos/`, with separate grain/silage scenarios, no EXIF and a
visible `NOT CLIENT DATA` marker. This repair passed the full 550-test suite
before the second smoke.

## Evidence

Generated runs are intentionally not committed. Operator-local second-smoke
evidence:

- `build/evals/sol-live-20260909-091709/call_ledger.json`, SHA-256
  `1f6889313ae39d7fd2c9471ed26a06684a11cc426b6454afa634608067c896a3`;
- `build/evals/sol-live-20260909-091709/failure.json`, SHA-256
  `810be67b96ee1b770d58e7dd7e40cee5e51812c6c186d4d45fbcd207339affbd`.

The corresponding B-side evidence remains under
`/var/lib/agropipe-server-b/evals/sol-live-20260909-091709/`.

## Safety

- client data: none;
- live case `2026-09-08_001`: not referenced or used;
- OpenAI key: remains only in the B evaluation environment file, owned by
  `root:agropipe-b` with mode `0640`;
- Server A: OpenAI SDK absent, key absent, provider module/config absent;
- Server B service after the smoke: healthy, provider `mock`;
- production workflow: not switched;
- P1.2C: not started.

## Recommendation

- Extraction production-capable: **NEEDS_REVIEW** (golden suite not executed).
- Reasoning production-capable: **NEEDS_REVIEW** (golden suite not executed).
- Proceed to P1.2C: **NO**.

A fresh connectivity smoke requires a separate explicit operator instruction.
The failed run must not be retried blindly.
