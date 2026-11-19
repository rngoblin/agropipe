# ProxyAPI profile — single authorized probe, runtime HOLD

Current pipeline implementation: [Milestone 6](MILESTONE_6.md). The preparation
and probe sections below are historical; case accounting now supports scoped RUB
authority, while the real two-stage canary remains disabled.

Provider selection is explicit; keys are never used to infer a provider. In the
terminal where the ProxyAPI key is already exported, run from this checkout:

```sh
cd /Users/Ouroboros/.codex/worktrees/agroscan-v7/AUTOMATIZATION
export AGROSCAN_V7_QWEN_PROVIDER=proxyapi
export AGROSCAN_V7_QWEN_ENDPOINT=https://api.proxyapi.ru/v1/chat/completions
/Users/Ouroboros/AUTOMATIZATION/.venv/bin/python -m agroscan_v7.probe
```

The existing `AGROSCAN_V7_QWEN_API_KEY` variable holds the ProxyAPI key. Do not
paste it into chat, commit it, or use it with the Alibaba profile. These exports
last only for the current terminal. No real key is stored by this change.
The model is pinned to `qwen/qwen4-max`. Endpoint validation rejects cross-provider
hosts and literal workspace placeholders. Alibaba configuration fingerprints
remain compatible with existing offline authorities.

Official sources checked 2026-11-19:
- https://proxyapi.ru/models/qwen/qwen4-max — endpoint/model, 300 RUB input and
  900 RUB output per million tokens, VAT included; modality display is T/T.
- https://proxyapi.ru/docs/vision — inline base64 image_url contract, only for
  vision-capable models; this does not establish Qwen4-Max image support.
- https://proxyapi.ru/docs/reasoning — reasoning_effort parameter; reasoning
  tokens are charged as output. Minimal effort does not guarantee no reasoning.

The profile builds an offline candidate multimodal request using reasoning_effort
minimal instead of Alibaba's enable_thinking field. Mock success verifies local
serialization/parsing only. No live compatibility claim is made.

Preflight reports currency RUB and 6,469,800 micro-RUB (6.4698 RUB) for the
20,000-input/522-output planning bound, with no cache discount. This is an
arithmetic estimate, not a verified provider hard cap. The ten-token output
margin is inherited conservative planning, not a ProxyAPI guarantee.
Provider location and deployment scope are UNVERIFIED, not assumed Singapore.

A single synthetic paid probe is supported by an exact v3 authorization containing
provider=proxyapi, currency=RUB, pinned config/request/prompt hashes, an expiry,
private one-use ledger path and explicit owner approval reference. The current
owner approved one probe with a 10 RUB budget; the reported account top-up is not
an authorization for additional spending. No account balance is independently
verified. The provider-side hard cap remains unverified and must be recorded as
false, never inferred from the arithmetic estimate.

The ledger reserves the full authorized cap before transport creation, records
UNKNOWN until settlement, and retains that exposure even after usage arrives.
It calculates usage in micro-RUB. A billing comparison requires the same currency
as the immutable authority and remains unverified until actual external evidence
is reviewed. Existing v2 USD approvals cannot authorize ProxyAPI dispatches.
Exclusive ledger creation blocks concurrent/repeated attempts, including restart
after crashes. HTTP retries and redirects are disabled. Never delete or replace
the ledger to repeat this authorization.

Remaining blockers for the full pipeline: model-specific visual capability,
actual token-limit and reasoning behavior, account/location/privacy verification,
provider-side spending limit, and RUB-aware durable **case** accounting. The
normal pipeline stays mock-only; its existing USD ledger refuses ProxyAPI calls.
The standalone synthetic probe is the sole live exception. No real photographs,
client records, production services or client messages are in its scope.
A vision-capable first-stage model may be necessary; none is substituted silently.

For an already approved and prepared private authorization, invoke:
```sh
/Users/Ouroboros/AUTOMATIZATION/.venv/bin/python -m agroscan_v7.probe --execute --authorization /absolute/private/authorization.json --approval-sha256 EXACT_DOCUMENT_SHA256
```
Default invocation and --export remain offline. A missing key, changed scope,
expired authority, insufficient budget, old currency, or existing ledger prevents
dispatch. HTTP errors/timeouts consume the one attempt; do not retry automatically.
A 400 alone does not establish lack of visual support. Success requires a valid
structured answer with correct visual facts; billing is a separate check.

Verification:
```sh
/Users/Ouroboros/AUTOMATIZATION/.venv/bin/python -m unittest discover -s tests/v7 -q
uv tool run --from ruff ruff check agroscan_v7 tests/v7 --select F
```

Result: 108 offline tests passed; Ruff F checks passed. No paid request made during preparation.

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

### Owner billing confirmation

After the live result, the owner reported a 14-kopeck charge in the ProxyAPI
dashboard. This is consistent with rounding the 13.5-kopeck token calculation,
but the rounding rule and billing record were not independently verified.
No immutable outcome or retained exposure was changed. See the
[orchestrator handoff](ORCHESTRATOR_HANDOFF_QWEN.md) for current planning and
remaining authorization boundaries.
