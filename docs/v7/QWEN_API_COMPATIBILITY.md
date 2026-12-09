# Qwen API compatibility — M5 evidence register

Reviewed official documentation on 2026-11-19. **Documentation-aligned / offline tested; real compatibility NOT TESTED.** The owner confirmed that the API is not yet available and requested completing keyless work. No account access, credentials, balances, invoices or selected workspace were invented or inspected through legacy configuration.

| Requirement | Official contract and local handling | Evidence limit |
|---|---|---|
| Model / regions | `qwen4-max` is the production identifier. Singapore: International; Beijing: China; Frankfurt, Virginia, Tokyo, Hong Kong: Global. Proposed probe is Singapore only. | Model page is not evidence that an account can access it. |
| Pricing / rate limit | Singapore lists $1.50/M input and $4.50/M output, with reasoning included. Published entry TPM 5M; tier/account dependent. | No balance, free quota, account rate or tax assumption. |
| Endpoint / authentication | Workspace HTTPS POST `/compatible-mode/v1/chat/completions`, region-bound API key in Bearer header. Local env uses only AGROSCAN_V7 names. | No workspace/key supplied. No authenticated request. |
| Image request | User content array: text and `image_url.url` inline JPEG data URI. No client URLs. Local synthetic probe is one 384×256 image, body 8,187 bytes, explicit 65,536-byte ceiling. | Exact exported bytes validated locally, not accepted by real API yet. |
| JSON | Multimodal JSON Schema may fall back to JSON Object. Request uses json_object; local schema forbids extra keys and checks bounded strings/enums/object count. | No real structured response yet. |
| Reasoning/output | Thinking disabled; 512 requested completion tokens, 522 reserved for documented ten-token allowance. Optional reasoning count must fit completion total; no double counting. | Actual mode/usage/overshoot needs the authorized response. |
| Image token accounting | Documented Qwen4 estimate uses 32×32 patches plus two tokens and minimum 65,536 pixels. This 384×256 image estimates 98 image tokens. Text/vision count together as input; no separate per-image fee assumed from these docs. Local admission reserves 20,000 total input tokens conservatively. | Tokenizer/overhead and invoice remain unverified. |
| Response identity | HTTP status, validated completion `id`, matching model, optional safe x-request-id, reasoning/usage counts, latency and body/content hashes now retained. | Header availability is optional, not assumed. No actual response observed. |
| Failure behavior | HTTP 401/403, 429, 5xx/other, timeout/network, malformed/oversized envelope and incomplete/tool/refusal are classified. Only allowlisted error codes retained; arbitrary messages dropped. Missing usage remains UNKNOWN. | These are mocked tests, not induced real errors. |
| Privacy | Standard retention up to 30 days has exceptions; enterprise ZDR needs eligible account/workspace/model controls. Only synthetic shapes are proposed. | No account privacy clearance, ZDR or residency guarantee established. |

Sources: [model, regional capabilities/pricing/quotas](https://www.alibabacloud.com/help/en/model-studio/qwen4-max), [HTTP contract and combined token limit](https://www.alibabacloud.com/help/zh/model-studio/qwen-api-via-openai-chat-completions), [multimodal Schema limitation](https://docs.modelstudio.console.alibabacloud.com/en/model-studio/qwen-structured-output), [image formats and accounting](https://www.alibabacloud.com/help/zh/model-studio/vision), [privacy and retention](https://www.alibabacloud.com/help/en/model-studio/data-retention-policy).

The model page's broad Schema support does not override the multimodal restriction. The earlier English endpoint table's Beijing/Singapore inconsistency is avoided by selecting only the explicitly documented Singapore workspace route. Do not generalize this preparation to another region without rechecking scope, key, pricing and privacy.

## Request/charge surface audit

- `probe.execute` is the sole normal command constructing real `httpx.HTTPTransport(retries=0)`. Its one call to `_exchange` can charge even if response is lost. It requires an exact v2 authorization and a new dedicated ledger; no automatic retry.
- `_exchange` is an internal wire helper callable by trusted Python code. Arbitrary local code/OS administrators can bypass application code, so this is not an adversarial OS security boundary. Normal `QwenProvider` refuses all but exact MockTransport. Dashboard/worker have no probe route.
- Demo/evaluation use MockTransport; MAX refuses live transport and records fake messages locally. Renderer fetches only allowlisted local fonts and inline JPEGs. Maintenance/billing comparison do not network.
- Reading official public documentation performs web requests but is not authenticated API connectivity or inference. No API GET/models, console login, billing query, DNS/TLS handshake to a workspace, POST or other speculative request was performed. “GET” is not assumed free without endpoint-specific evidence.

## Both inference stages remain guarded

Observation and reasoning already share build_request/_exchange/Response and local schema validation, but normal execution remains mock-only. A future live case requires separate stage-scoped authorization and budget integration, durable reservation before each dispatch, immutable checkpoints, fencing and UNKNOWN recovery. The single diagnostic authority cannot enter Pipeline or authorize either stage. PDF approval and delivery HOLD remain independent. A successful small probe must not automatically trigger a full agronomic case.

## Timeouts, costs and trust limits

httpx uses 30-second inactivity timeouts, not an absolute total deadline; redirects and HTTP retries are disabled. Fenced jobs protect stage publication, but the standalone probe is still subject to ambiguous network termination. No retry is an intentional safety property.

Provider budget-stop enforcement can lag. A local calculated reserve is not a hard provider-side guarantee. [Official budget-management limitations](https://docs.modelstudio.console.alibabacloud.com/en/model-studio/budget-management). This gap must be accepted or independently resolved before any owner approval. No claim of verified external billing is made by matching usage arithmetic or an operator-supplied file.

## Observed single live probe — 2026-11-19

The owner executed the approved one-shot launcher in their terminal. The local
immutable probe ledger was subsequently opened read-only and matched the supplied
output. [Sanitized persisted result](PROXYAPI_LIVE_RESULT.json) records HTTP 200,
model `qwen/qwen4-max`, valid structured JSON and correct identification of the
red circle on the left and blue square on the right against a white background.
Latency: 2.546 seconds. Usage: 282 input tokens, 56 output tokens, including
11 reasoning tokens (not charged twice in local calculation).

Connectivity and synthetic multimodal interpretation: PASS for this exact
ProxyAPI route/request. This is not direct Alibaba compatibility verification or
agronomic accuracy evidence. General vision quality and full two-stage live cases
remain untested. The earlier model-card modality ambiguity is resolved for this
specific request by the actual response.

Calculated usage charge: 135,000 micro-RUB = 0.135 RUB (13.5 kopecks).
External account billing remains UNRECONCILED; no invoice or account debit was
independently checked. Reserved exposure remains 10 RUB. The one authorization
is consumed and cannot be retried. Runtime HOLD and delivery HOLD remain active.
No further request was made during result verification. Next: compare the matching
request in ProxyAPI billing; then prepare RUB case accounting before any separately
authorized full-case test.
