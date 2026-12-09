# Qwen4-Max single-shot probe plan — NOT EXECUTED

M5 supersedes the execution authorization details below: only v2 authorization is accepted; use [QWEN_LIVE_PREFLIGHT.md](QWEN_LIVE_PREFLIGHT.md) for the current exact fields, payload, budget and gate. Older examples are historical, not executable approval.
Reviewed 2026-11-19. Current code is documented-protocol aligned and offline tested; actual account compatibility, response behavior and agronomic quality remain unproven. No request in this milestone used a live transport. The normal provider, worker and Dashboard remain mock-only regardless of configured credentials.

## Documentation verification and local decisions

| Topic | Verified documentation / implementation |
|---|---|
| Model, scopes, price | `qwen4-max`; Singapore International, Beijing China, Frankfurt/Virginia/Hong Kong/Tokyo Global. Singapore lists $1.50 input / $4.50 output per million tokens, including reasoning. 1M context; published Singapore entry TPM is 5M, tier-dependent. These are documentation values, not verified account quotas or a reserved balance. [Model specification](https://www.alibabacloud.com/help/en/model-studio/qwen4-max). |
| Endpoint/auth | Use `https://<WorkspaceId>.ap-southeast-1.maas.aliyuncs.com/compatible-mode/v1/chat/completions`, POST JSON, region-bound key in Authorization Bearer header. The English compatibility table incorrectly repeats a Singapore URL for Beijing; the detailed regional API page identifies `cn-beijing`. Probe permits only Singapore. [Compatibility guide](https://www.alibabacloud.com/help/en/model-studio/compatibility-of-openai-with-dashscope). |
| Multimodal format | User content array combines text and `image_url.url` with JPEG data URI; system prompt separate. Response `id`, assistant choice and prompt/completion/total token fields are checked. `max_completion_tokens` covers thinking plus answer and allows up to ten excess tokens: reservation now includes ten. Never add reasoning details twice. Thinking explicitly disabled, no search/tools/streaming. [Detailed API contract](https://www.alibabacloud.com/help/zh/model-studio/qwen-api-via-openai-chat-completions). |
| JSON | Multimodal JSON Schema requests can fall back to JSON Object. Use `json_object`, include JSON in prompt and independently validate exact local schema. The model page advertises Schema, but that is not a guarantee for image requests. [Structured output restrictions](https://docs.modelstudio.console.alibabacloud.com/en/model-studio/qwen-structured-output). |
| Images/tokenization | Qwen4 image estimates use resized 32×32 patches plus two tokens; minimum 65,536 pixels. Default high detail caps at 16,777,216 pixels; low/auto at 2,621,440. Documented workspace body cap 64 MB; image/data-URI limits apply independently. Local normalization limits 1–4 JPEG/PNG inputs, 2 MB original each, 16M decoded pixels, resized to 1600×1600, 12 MB body. The byte-plus-16,384-per-image admission bound is deliberately larger than local normalized patch estimates; actual tokenizer/overhead still needs verification. [Vision sizing/accounting](https://www.alibabacloud.com/help/zh/model-studio/vision). |
| Privacy | Standard retention up to 30 days has exceptions; enterprise ZDR requires approved account, workspace activation and covered model. No customer data in this probe. Owner must verify residency, applicable terms and actual workspace controls. [Retention policy](https://www.alibabacloud.com/help/en/model-studio/data-retention-policy). |
| Failures | Local adapter distinguishes 401/403, 429, 5xx, other rejection, network failure, timeout, oversized/invalid envelopes, truncation and tools/refusal. Without trustworthy usage it retains UNKNOWN even for a rejection; HTTP status alone is not a zero-charge receipt. SDK retry defaults are irrelevant: raw httpx transport has retries=0 and redirects disabled. httpx's 30s timeout is an inactivity timeout, not a strict total wall-clock deadline; fenced leases prevent late publication. Live deadline/latency testing is still required. |

`id` is the Chat Completions identity, not an independently verified invoice line or undocumented response header. Successful usage settlement means usage-valued application accounting, not confirmed external charges. Missing/model-mismatched/inconsistent metadata is conservative UNKNOWN. Actual error-ID/header behavior remains part of the live test.

## Request and expected result

One generated 384×256 image shows a red circle on the left and a blue square on the right against white. Text asks for shape/color/position without disclosing the answer. Exact response schema `agro.v7.visual-probe/v1` has background and two objects (shape, color, position). Schema validity and geometry/color correctness are separate recorded booleans; wrong interpretation does not erase billed usage. This tests image interpretation and structured output, not diagnosis. A correct response alone cannot exclude all model guessing; it is an initial smoke test, not a benchmark.

512 requested completion tokens; **522 reserved** with documented slack; conservative 20,000 input bound. At the listed Singapore rates, reservation is **32,349 micro-USD ($0.032349)**. Owner authorization must cover at least that amount and at most $0.10. This is a local exposure ceiling under declared bounds/pricing, not a provider-enforced hard spending cap. Actual usage over a bound yields DISCREPANCY; no retry. Pricing and tokenizer assumptions must be explicitly accepted before execution. This milestone authorizes $0.

## Exact future procedure — separate owner authorization required

1. Use a dedicated isolated v7 checkout/venv and a new mode-0700 directory whose absolute path has no symlink ancestors. Keep secrets outside Git, history, logs and argv. Set only `AGROSCAN_V7_QWEN_ENDPOINT` and `AGROSCAN_V7_QWEN_API_KEY` via a protected environment source. Do not load production v6 env overlays.
2. Safe check, with or without credentials: `python -m agroscan_v7.probe`. This prints public configuration/request hashes and credential presence only; no request is sent. Re-run after any code or endpoint change.
3. Obtain explicit owner approval for this exact model, workspace/region, request hash, config hash, rates/cap, privacy review, one-shot ledger path and expiry under 24h. Create a mode-0600 JSON file with exactly the authorization fields listed in [authorization contract](LIVE_QWEN_PROBE.md). `schema` stays `agro.v7.live-probe-authorization/v1`; `cap_micro=32349` at current rates. No executable approval document is shipped. The reviewer verifies the exact file SHA-256 independently; hash pinning is not a digital signature or proof of genuine approval.
4. ONLY after that authorization, the future operator invokes once:

```sh
python -m agroscan_v7.probe --execute \
  --authorization /absolute/private/probe-authorization.json \
  --approval-sha256 EXACT_REVIEWED_SHA256
```

5. Preserve the private SQLite ledger and sanitized result: request identity, latency, usage, schema flag, interpretation flag and reported cost/state. Compare invoice/account usage separately; do not print raw model output or credentials. A contract/interpretation failure is evidence to investigate, not permission for another paid call.

## Rollback and uncertainty

The exclusive ledger file and durable UNKNOWN reservation precede any network side effect. Repeating the same authorization fails even after process death; no automatic paid retry or ledger reset. A partial/empty ledger also blocks reuse. Resolve ambiguous external charges using independently obtained provider evidence and owner review; do not remove the file, change its path or issue fresh approval to evade uncertainty. Stopping the diagnostic does not undo a provider request. The pipeline remains on HOLD and v6.6 continues independently throughout. No rollout, webhook change or service restart follows automatically.

Offline tests invoke this exact path only with HTTPTransport replaced by MockTransport and socket.connect forbidden. They verify reservation-before-dispatch, successful and wrong visual responses, timeout/crash persistence, authorization failures, cap/slack and one-shot behavior. No live API probe was performed.
