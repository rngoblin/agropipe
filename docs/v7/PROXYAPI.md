# ProxyAPI profile — offline preparation, HOLD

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

Remaining blockers: model-specific visual capability, actual token-limit and
reasoning behavior, account/privacy approval, provider-side spending limit,
explicit paid authorization, and RUB-aware durable accounting/reconciliation.
The existing durable ledger assumes USD; ProxyAPI reservations fail before any
write. The paid probe and nonmock ProxyAPI exchange fail before transport or
ledger creation, so old Alibaba approvals cannot authorize ProxyAPI spending.
Use mock adapter tests and check/export only until those blockers are resolved.
A vision-capable first-stage model may be necessary; none is substituted silently.

Verification:
```sh
/Users/Ouroboros/AUTOMATIZATION/.venv/bin/python -m unittest discover -s tests/v7 -q
uv tool run --from ruff ruff check agroscan_v7 tests/v7 --select F
```

Result: 103 offline tests passed; Ruff F checks passed. No paid request made.
