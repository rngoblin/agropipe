# Milestone 2: Qwen contract and evidence schemas

Date: 2026-11-19. Compatibility level: official-documentation-based request/response contract, tested with mocked HTTP only. **No live Qwen compatibility claim.**

## Invocation boundary

`QwenConfig` selects HTTPS endpoint, model (default `qwen4-max`, preview rejected), secret, timeout, input admission bound and output cap. `from_env` reads only `AGROSCAN_V7_QWEN_ENDPOINT` and `AGROSCAN_V7_QWEN_API_KEY`; callers may construct all settings explicitly. Secret excluded from repr and configuration digest. Endpoints must use recognized Alibaba domains, `/compatible-mode/v1/chat/completions`, HTTPS, no userinfo/query/fragment. No redirects, proxy inheritance, SDK retries or tools. Credentials alone cannot enable networking: `QwenProvider` requires an exact `httpx.MockTransport`; all other transports raise `live_financial_hold` before constructing an HTTP client.

Payload: `model`, `messages` (system prompt, user evidence), `stream=false`, `enable_thinking=false`, `max_completion_tokens`, `response_format={"type":"json_object"}`. Images use labelled inline JPEG data URIs in `image_url` content parts. A manually forged Request is revalidated before reservation and before transport. Request JSON is immutable text and hashed. Deep-thinking comparison is deferred; no arbitrary undocumented reasoning parameter is passed.

Official sources rechecked on 2026-11-19: [Qwen4-Max model parameters](https://www.alibabacloud.com/help/en/model-studio/qwen4-max), [Chat Completions API](https://docs.modelstudio.console.alibabacloud.com/en/model-studio/qwen-api-via-openai-chat-completions), [vision inputs](https://docs.modelstudio.console.alibabacloud.com/en/model-studio/vision), [structured-output limitations](https://docs.modelstudio.console.alibabacloud.com/en/model-studio/qwen-structured-output). These document the model, direct HTTP fields, image content parts and token usage. Multimodal JSON-schema mode may fall back to JSON-object, so local field/type/reference checks are authoritative. Documentation evidence does not verify an account endpoint or actual response behavior.

Response is a frozen `Response` with category, hidden-from-repr content, optional frozen `Usage`, provider completion/request identity and monotonic elapsed seconds. A 200 envelope must include matching model, safe bounded `id`, one assistant choice, stop completion, and integer nonnegative prompt/completion/total token counts with consistent sum. Tool calls/refusals and truncated answers never become checkpoints. Duplicate JSON keys, nonfinite values, invalid JSON, unknown domain fields or schema versions are rejected. No repair call is attempted.

| Condition | Category / financial handling |
|---|---|
| Valid envelope + valid evidence | success; token-valued cost and checkpoint committed atomically |
| Valid usage but invalid model JSON/schema/evidence | block; preserve reported token cost, failed attempt/response hash, no retry |
| Refusal, tool attempt, truncation with valid usage | block and account for usage; no checkpoint |
| 429 | rate_limited; conservative UNKNOWN cost exposure, no retry |
| 5xx | server_error; UNKNOWN, no retry |
| 401/403, other non-200, redirects | classified rejection; UNKNOWN when usage unavailable; no follow-up |
| Timeout / network failure | timeout / network_error; UNKNOWN, no retry |
| Missing/inconsistent usage or malformed envelope | invalid_envelope; UNKNOWN |
| Response over 1 MB | response_too_large; UNKNOWN |
| Usage exceeds reserved bounds | DISCREPANCY; retain reported cost and reserved exposure, block further inference |

Untrusted response bodies/headers/exceptions are never copied to audit messages or raised diagnostics. Successful content is persisted as validated data; failed content has a hash, not a success checkpoint. No raw chain-of-thought is stored. This intentionally favors false stops over untracked liability; HTTP status alone is not treated as proof of zero charge.

## Intake and image contract

The stored offline fixture payload has exactly `crop`, `text`, `photos`, `context`. Crops: sunflower, corn, winter_wheat. Text: at most 8,000 characters. Context permits only growth_stage, weather and management_history strings up to 1,000 characters; absent facts become UNKNOWN. Photos: one through four entries with exactly `id`, `media_type`, `base64`. IDs are photo-1 through photo-4. No filesystem paths or remote URLs are accepted.

Images are limited to 2 MB decoded each, 16 million pixels, dimensions at least 32 pixels, static JPEG/PNG, verified file signatures and matching MIME. Decode before use, apply EXIF orientation, convert RGB, resize within 1600×1600, re-encode JPEG without metadata. Duplicate sanitized bytes and duplicate IDs are rejected. Track both original and sanitized hashes. Inline images are verified again at provider boundary. Stored payload/normalized images reside in the private SQLite DB for this bounded offline slice; a future artifact-store migration may move bytes without changing IDs/hashes. Total intake/request bounds are 12 MB; no large customer collection was imported.

## Domain schemas

The executable validators in `contracts.py` are the schema authority; prompts describe the same versioned fields. Shapes are strict, not permissive JSON parsing.

`agro.v7.observations/v1`:

- Exact keys: schema, crop, uncertainty, observations, missing_evidence.
- Observation: id, kind=OBSERVED, text, nonempty distinct source_refs.
- IDs unique; sources must exist in the supplied photo list or be client_text. Missing findings may produce no observations, but must explain missing evidence.
- Crop/uncertainty nonempty, bounded strings. Syntactic validation cannot prove a photograph actually supports a statement; expert evaluation remains required.

`agro.v7.reasoning/v2`:

- Exact keys: schema, hypotheses, actions, uncertainty, missing_information.
- Up to five ranked hypotheses: id, label, kind=HYPOTHESIS, supporting_refs, contradicting_refs, confidence=low|medium|high.
- Each hypothesis has visual observation support; client text alone is insufficient. References must exist; support and contradiction sets cannot overlap. High confidence is forbidden when contrary or missing evidence is declared.
- One to five actions: code plus observation_refs. Allowed codes: compare_affected_healthy, inspect_leaf_underside, capture_whole_plant, ask_management_history, consult_agronomist. Action wording comes from the application, not model prose. No chemical product/rate/action is accepted.
- Empty hypotheses are valid for insufficient evidence. No replacement observations field is allowed.

`agro.v7.inference-checkpoint/v1`: data plus provenance including model, application version, config/prompt/knowledge/request/response hashes, prompt version, attempt ID, request identity, token counts, elapsed time and observation hash for reasoning. Settlement validates binding to the reserved request/attempt and revalidates domain evidence inside the transaction.

`agro.v7.validated-assessment/v1`: unchanged accepted observations, validated assessment, deterministic recommendations, source-photo hash manifest and both stage provenances. Approval remains required; quality is explicitly structural/evidence-reference checks only. Successful VALIDATING queues RENDERING; this pipeline cannot claim that stage and therefore cannot create a fake report or delivery.

## Context and injection containment

Versioned prompts reside in `agroscan_v7/prompts/`. Deterministic crop selection returns one entry from `knowledge/context-v1.json`, with a hash and `context_questions_only_not_expert_labels` status. These entries are collection questions, not verified diagnostic literature. No invented expert labels or treatment authority and no vector database.

Client text and reference material stay in JSON user evidence, never system instructions. The model has no tools/admin/delivery interface. Unknown output fields and tool responses are rejected; action codes cannot invoke arbitrary commands. These controls contain model instructions structurally; they do not prove resistance to every semantic hallucination or malicious image. Human review and real agronomic evaluation remain gates.

## Milestone 3 boundaries

Normal QwenProvider remains MockTransport-only. The unchanged wire exchange/parser is factored into internal `_exchange` so the separate future `probe.py` can perform one specifically authorized call; no pipeline/Dashboard route invokes it. Check-only is default; LIVE_QWEN_PROBE.md specifies the separate authorization and UNKNOWN ledger. No live compatibility has been confirmed.

Validated inference schema remains unchanged. Rendering consumes persisted normalized photos and `agro.v7.validated-assessment/v1`, revalidates observations/reasoning/reference bindings, and writes a versioned render checkpoint plus immutable PDF. Schema 3 database tables do not imply an inference contract version change. New MAX normalization and receipt boundary is documented in MAX_ADAPTER.md.

## Milestone 4 accounting/probe contract changes

Request `max_completion_tokens` remains the requested maximum; financial output bound now reserves ten additional tokens permitted by the documented API. The config digest includes this bound. Completion reasoning subcounts must be nonnegative integers within completion total; they are not billed twice. Historical rows stay immutable; discrepant exposure is max(reservation, reported usage-valued amount). Read-only external statement comparison cannot settle UNKNOWN.

Diagnostic schema `agro.v7.visual-probe/v1` tests two-shape image interpretation separately from agronomic observation schema. The response contains background and two shape/color/position objects; content is not logged. Default probe remains check-only. Current protocol sources and exact procedure: QWEN_LIVE_PROBE_PLAN.md. No live compatibility established.

## Milestone 5 metadata and authorization

Response adds optional http_status, reported_model (only matching configured model), reasoning_tokens, safe transport_request_id, allowlisted provider_error_code and body_sha256. Existing category/content/usage/id fields and stage contracts remain intact. Missing usage retains UNKNOWN but preserves valid response identity; arbitrary error text and echoed credentials are not retained. Probe v2 authorization pins prompt and expected-fact hashes and a dedicated experimental budget; see QWEN_LIVE_PREFLIGHT.md. No account/API compatibility is verified by this schema change.
