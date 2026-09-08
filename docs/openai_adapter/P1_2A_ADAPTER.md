# P1.2A OpenAI provider adapter contract

## Architecture

P1.2A adds one provider implementation on the Server B side of the existing
boundary:

`Server A → signed privacy-cleared job → Server B → LLMExecutor → OpenAIProvider → ProviderResponse → existing validators → signed result`

`OpenAIProvider` lives in `llm_execution/openai_provider.py`. It implements the
existing `LLMProvider` protocol and returns only application-owned
`ProviderResponse`, `TokenUsage`, status, disposition, and safe scalar
metadata. OpenAI SDK objects never leave the adapter. There is no second
executor, validator, prompt registry, fallback router, domain calculation, or
publication path.

Provider selection is explicit through `AGROPIPE_B_PROVIDER=mock|openai`.
Unknown values fail closed. Mock remains the default. There is no silent
Mock/OpenAI fallback.

## Dependency isolation

The base `requirements-server-b.txt` remains Mock-only and contains no OpenAI
SDK. `requirements-server-b-openai.txt` adds the base profile plus the exact
pin `openai==3.8.0`.

The optional profile SHA-256 at implementation time is:

`75ed08da2954dfdbab9155ddd639707d890a8e11127584da483d781abe72f367`

`requirements.txt` and `requirements-server-a.txt` are unchanged. The adapter
imports the SDK lazily only when an OpenAI client must actually be constructed.
Importing or running Mock-only Server B therefore does not require the SDK.

## Responses API

The adapter calls only `client.responses.create`. Every request is stateless:

- `store=false` is explicit and invariant-checked;
- `stream=false` is explicit;
- `truncation=disabled` prevents silent input truncation;
- the canonical project prompt is passed unchanged as `instructions`;
- provider-neutral artifacts are framed only with their existing role and
  media type;
- no conversation, previous response, tool, or provider-side persistence is
  used.

OpenAI's Responses API reference states that `store` defaults to true when it
is omitted, so relying on the default would violate this boundary:
https://developers.openai.com/api/reference/python/resources/responses/methods/create

## Structured Outputs

The outgoing schema is generated directly from current `ExtractionV2` or
`ReasoningV2`. The deterministic dialect conversion:

1. keeps the current fields, nesting, enums, nullability, and aliases;
2. removes Pydantic defaults from the request schema;
3. maps Pydantic `ge`/`le` annotations to JSON Schema
   `minimum`/`maximum`;
4. marks every object property required;
5. sets `additionalProperties=false` on every object;
6. sends the result through Responses `text.format` with
   `type=json_schema` and `strict=true`.

This follows the strict Structured Outputs subset, which requires every field
to be required and every object to reject additional properties:
https://developers.openai.com/api/docs/guides/structured-outputs

Structured Outputs is a generation constraint, not acceptance. Output still
passes JSON parsing, current P0.3 structural validation, and the current
semantic checker in `LLMExecutor`. Invalid JSON, structurally invalid JSON,
and semantically invalid JSON remain different terminal evidence states.

## `store=false`

`store` is not configurable. The adapter always sets it to the boolean value
`False`, verifies the constructed request before the SDK call, and records only
the safe fact `store=false` in provider evidence. A dedicated request-shape
test fails if this value is absent or different.

## Multimodal extraction

Extraction accepts the existing provider-neutral hydrated bundle only. Text
roles must be exactly `intake` plus optional `transcript`. Images must:

- be in contiguous canonical position order;
- use `image/jpeg`;
- have a JPEG envelope;
- have no EXIF marker after the privacy re-encode.

Images are converted in memory to `data:image/jpeg;base64,...` input blocks.
`relative_path` is never used to build the request, so neither a local path nor
an original or boundary filename is sent. Non-JPEG/raw media fails locally
before any SDK invocation.

The primary privacy enforcement remains the signed Server B job verifier and
the existing `pillow-jpeg-reencode-v2` bundle contract. The adapter's checks
are defense in depth; it does not acquire filesystem paths and cannot read raw
case photos.

## Reasoning

Reasoning accepts only the existing ordered roles:

`extraction → score → cropcalc → optional refbook`

It rejects media. Weather/timing effects remain in the existing deterministic
artifacts; the adapter adds none. Prompt ID, version, SHA-256, input manifest,
and case revision remain owned and persisted by the existing executor.

## Error taxonomy

| OpenAI outcome | Provider status | Disposition | Category |
| --- | --- | --- | --- |
| authentication failure | `provider_error` | `terminal` | `authentication_failure` |
| permission/model unavailable | `provider_error` | `terminal` | `permission_or_model_unavailable` |
| ordinary 429 rate rejection | `rate_limited` | `safe_retryable` | `rate_limit_before_inference` |
| quota/spend-limit 429 | `provider_error` | `terminal` | `provider_quota_unavailable` |
| proven no-bytes-sent connect failure | `provider_error` | `safe_retryable` | `connect_failure_before_send` |
| timeout after dispatch may have begun | `timeout` | `ambiguous` | `ambiguous_provider_timeout` |
| connection reset/connection failure | `provider_error` | `ambiguous` | `ambiguous_connection_failure` |
| provider 5xx | `provider_error` | `ambiguous` | `ambiguous_provider_5xx` |
| structured refusal | `refusal` | `terminal` | `provider_refusal` |
| incomplete/max output | `truncated` | `terminal` | `output_incomplete` |
| content filter/policy block | `provider_error` | `terminal` | `content_policy_block` |
| completed response without output | `provider_error` | `terminal` | `malformed_provider_response` |
| unexpected outcome after dispatch | `provider_error` | `ambiguous` | `ambiguous_unexpected_provider_error` |

OpenAI documents 429 rate responses as rejection for exceeding request/token
rate and directs clients to `Retry-After`; quota/spend codes are separated and
are not retryable here. This classification is deliberately narrow:
https://developers.openai.com/api/docs/guides/error-codes

Refusal text, provider error messages, response bodies, prompts, agronomic
content, and base64 are not copied into safe metadata or logs.

## Ambiguity

Timeouts, resets, general connection failures without proof of zero bytes sent,
5xx, and unknown post-dispatch failures are `AMBIGUOUS`. The executor's current
retry policy excludes ambiguity. Tests give the executor a two-attempt budget
and prove there is still exactly one SDK-boundary call for each ambiguous
outcome.

## Retries

The project executor remains the only retry owner. The SDK client is
constructed with `max_retries=0`, and the same zero value is applied with
`with_options` on every request. A safe retry is available only for:

- an ordinary rate-limit rejection; or
- an exception whose transport explicitly proves `request_not_sent=True`.

No idempotency header is invented in P1.2A. Existing logical request/job
identity remains authoritative. OpenAI response/request identifiers are
diagnostic metadata only.

## Usage

The adapter normalizes input, output, total, and cached input tokens into the
existing `TokenUsage`. Image count is safe immutable provider evidence.
Provider response ID and SDK `_request_id`/`request_id`, when syntactically
safe, are recorded as safe provider metadata and propagated through existing
result provenance. Neither is treated as logical idempotency identity.

The API reference documents `input_tokens_details.cached_tokens`; OpenAI also
documents `x-request-id` as a troubleshooting identifier exposed by top-level
SDK responses:
https://developers.openai.com/api/reference/python/resources/responses/methods/create
https://platform.openai.com/docs/api-reference/introduction

The adapter does not calculate cost. Pricing remains a separate snapshot-based
evaluation concern.

## Configuration

OpenAI configuration exists only in Server B process state:

- `AGROPIPE_B_PROVIDER=openai`;
- `OPENAI_API_KEY` (required, never printed);
- `AGROPIPE_B_OPENAI_MODEL` (required; the live model is deferred);
- `AGROPIPE_B_PROVIDER_TIMEOUT`;
- `AGROPIPE_B_EXECUTION_TIMEOUT` (must exceed provider timeout by at least five
  seconds);
- `AGROPIPE_B_OPENAI_MAX_OUTPUT_TOKENS`;
- optional `AGROPIPE_B_OPENAI_REASONING_EFFORT`;
- optional `AGROPIPE_B_OPENAI_TEMPERATURE`.

Model-specific reasoning and temperature are omitted unless explicitly
configured. `provider=openai` fails check-config when the key, model, optional
SDK, timeout margin, or generation settings are invalid. `provider=mock`
ignores and does not require OpenAI configuration. Check-config and readiness
perform no provider network probe.

## Threat model

The adapter sees only the content that passed the existing privacy-clearance
bundle and Server B verification. Server B and OpenAI must not receive client
identity, MAX metadata, coordinates, original filenames, operator identity,
credentials, or Server A paths. OpenAI receives the same or a strict subset of
Server B provider inputs, never more.

The SDK key exists only in the Server B environment. Server A requirements,
runtime modules, wire job, logs, and signed results contain no key or OpenAI
configuration.

## Test strategy

`tests/test_openai_provider.py` uses synthetic JPEGs, existing sanitized domain
fixtures, three minimal synthetic recorded-response fixtures, and an injected
fake SDK boundary. It covers dependency isolation, explicit provider
selection, missing key/SDK, timeout layering, both schemas, request shape,
media order, privacy, extraction/reasoning success, structural and semantic
rejection, malformed JSON/response, refusal, auth, model access, rate limit,
quota, safe pre-send failure, ambiguous timeout/reset/5xx, truncation, policy
block, usage, request ID, SDK retry disabling, and network blocking.

No project validator is monkeypatched in success or rejection integration
tests.

## No-live-call evidence

P1.2A has no API key and performs no OpenAI request. Adapter tests inject a
fake client. The explicit no-network test replaces socket creation and
connection with a failing sentinel while a successful fake adapter call still
completes. Runtime contamination tests confine all OpenAI symbols to the B
adapter/config and prove the base B and Server A dependency profiles remain
free of the SDK.

Expected and observed P1.2A external OpenAI calls: `0`.

## Deferred P1.2B

P1.2B is intentionally not started. It must separately choose and authorize a
pinned live model, provision the key only on physical Server B, install the
optional dependency profile, deploy an exact audited revision, and run a
controlled sanitized evaluation with cost/quality evidence and explicit
rollback. P1.2A does not deploy to either physical server and does not mutate
any case.
