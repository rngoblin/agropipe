# M7 OBSERVING failure investigation

2026-11-20; branch feature/agroscan-v7; investigation baseline bca27e8.
**STOPPED / UNKNOWN_PROVIDER_OUTCOME. No new inference authorized or executed.**
Delivery HOLD remains active. No production v6.6 or MAX operations performed.

## Root cause and confidence

The owner-provided terminal traceback shows KeyboardInterrupt (Ctrl+C) inside
httpcore HTTP/1.1 `_receive_response_headers`, then SSL socket read. The client was
waiting for response headers, before `_exchange` could enter its response context,
read the body, parse an envelope or invoke domain validation. This establishes
client interruption before an application-level response was available. It does
not establish whether some bytes reached the socket, why the provider took that
long, or whether the provider ultimately generated valid JSON.

The original CLI caught Exception, not KeyboardInterrupt (a BaseException), so it
exited with a traceback without immediate settlement. Durable recovery subsequently
marked the expired lease UNKNOWN, correctly retaining exposure and preventing retry.
This is not evidence of schema rejection or JSON parsing failure in the live run.

Provider output equalled the requested 1024-token ceiling: truncation is plausible,
**not proven**. No finish_reason, HTTP status, response body, envelope ID, reasoning
count or measured client latency was received/persisted. Billing success and token
counts do not establish `finish_reason=length`, valid observations or agronomic accuracy.

## Durable and external evidence

| Evidence | Value |
|---|---|
| Case | 51599d8b05ab495085aa426aa0f39451 |
| Local attempt | 257dd84c2463497997807769bb545f12 |
| Request digest | 24e5e8939fde4c7ae0cda524fe78e743784a9b52a01ad1eaaa91a614b6da60fe |
| Provider dashboard request ID | 5067973d-d528-4cc2-9f8e-6a711b411fb9 |
| Dashboard timestamp | 2026-11-20 04:30:25.693 UTC |
| Model / provider | qwen/qwen4-max / ProxyAPI |
| Dashboard input / output | 6722 / 1024 tokens |
| Dashboard charge | 2.9382 RUB |
| Original local reservation | 30.9306 RUB |
| Local settlement | UNKNOWN / worker_interrupted / actual_micro=NULL |
| Dispatch receipts / provider metadata | 1 / 0 |
| Valid OBSERVING checkpoint | None |
| REASONING / reports / delivery | Not started / none / held |

The dashboard ID is external evidence supplied by the owner, not an ID read from
HTTP headers by this client. Association rests on matching model, time and the
single isolated dispatch, not a cryptographically verified response linkage.
The 2.9382 RUB charge is preserved here as owner-supplied dashboard evidence, not
injected into an immutable provider settlement or falsely called reconciled.
Actual arithmetic: 6722 × 300/1,000,000 + 1024 × 900/1,000,000 = 2.9382 RUB.

Read-only inspection of the real SQLite case verified the attempt, receipt,
UNKNOWN settlement, absent provider_metadata and absent observation checkpoint.
Scoped filename-only searches by both IDs covered repository docs/tests and the
private agroscan-canaries/agroscan-probes trees, excluding SQLite binaries,
image payload files and PDFs. Only the existing recovery.json matched the attempt;
no saved response/log export was found. No .log files were discovered under .codex;
the conventional .codex/log directory is absent. The pasted traceback was examined.
No unrelated secret stores, terminal environment, images or request bodies were
printed. This is a scoped local search, not proof no copy exists anywhere.

Real database: `/Users/Ouroboros/.codex/agroscan-canaries/m6-winter-20261119/canary.sqlite`.
Pre-recovery backup (including embedded photos):
`/Users/Ouroboros/.codex/agroscan-canaries/m6-winter-20261119/interrupted-backup-1795149102/canary.sqlite`.
Its sibling recovery.json preserves the transition. This investigation does not
modify that database, authority, failed attempt, exposure or backup.

## Response retrieval and route contract

[ProxyAPI logging documentation](https://proxyapi.ru/docs/logs) distinguishes
billing transactions from full request/response logging. Existing full logs can be
searched by X-Request-ID and exported with response_body; logging enabled later
is not retroactive. No documented GET-by-ID response API was found in the reviewed
pages. Agent has no account session/credential for verified retrieval. No guessed
endpoint, paid logging activation or authenticated call was attempted. If an
already-existing full log export becomes available, inspect it offline and validate
its identity/content; do not treat a billing row as the missing response.

The actual request builder sends **max_completion_tokens=1024**, not max_tokens;
stream=false, response_format=json_object and reasoning_effort=minimal. No change
to that pinned request or prompt was made in this investigation.
[Text-generation docs](https://proxyapi.ru/docs/text-generation) describe max_tokens
as an output limit but warn model parameter support varies.
[Cost documentation](https://proxyapi.ru/docs/cost-of-request) explicitly uses
max_completion_tokens and associates exhaustion with finish_reason=length.
[Reasoning documentation](https://proxyapi.ru/docs/reasoning) says reasoning is
charged as output and reasoning_effort is mapped to the underlying model.
These generic statements do not independently verify the exact Qwen4-Max route's
reasoning/visible-output split or max_tokens alias semantics. **Route-specific
inclusion of reasoning in the cap remains unconfirmed.**

Adapter accounting treats completion_tokens as total billed output and validates
0 <= reasoning_tokens <= completion_tokens; it never adds reasoning twice. The
prior synthetic probe reported 11 reasoning tokens within 56 output tokens, limited
empirical support for that convention, not proof about this lost response. Current
dashboard shows no reasoning breakdown. A provider contract clarification or the
original usage envelope is required to resolve the route-specific ambiguity.

## Proven defects fixed, limits preserved

1. Persist a bounded, allowlisted finish_reason in sanitized provider metadata.
   `length` now has explicit category output_limit; it cannot publish observations.
2. Missing/unknown finish_reason fails closed as invalid_finish_reason, preserving
   validated usage. Other malformed envelope fields after validated usage likewise
   retain usage rather than silently losing it. No raw provider strings are logged.
3. KeyboardInterrupt during HTTP exchange returns interrupted so the pipeline
   immediately records UNKNOWN and retains the consumed dispatch. It never retries.
   An interrupt outside exchange, SIGKILL or crash before commit still relies on
   durable lease recovery; the process cannot guarantee capture of an unreceived
   response or survive all crash windows with its volatile response content.

Full bodies remain volatile; safe metadata and hashes persist with settlement,
validated domain output persists only after schema/evidence checks. No untrusted
partial JSON is promoted to a checkpoint. A hard crash between response reception
and atomic settlement can still lose the body; regression tests explicitly cover
that boundary and require UNKNOWN/no redispatch. A new response journal is not
introduced as a purported fix for this incident: the client never received an
application-level response to journal. No raw image/credential logging was added.

## Proposed next experiment (NOT authorized or configured)

Prefer an initial 4096 completion-token allowance rather than 1024 for four photos,
subject to route contract clarification and a newly reviewed experiment scope.
This is a conservative candidate, not an evidence-proven minimum. Keep reasoning
minimal (already configured); do not invent an unsupported reasoning-disable flag.
The existing prompt is short and the schema already small. A separately versioned
prompt could request concise findings (e.g. up to two per photo, short uncertainty
and missing-evidence lists), retaining all source IDs and explicit uncertainty.
Do not compress away evidence links or weaken schema validation. No prompt/schema,
authority or token ceiling has been changed here.

Using the same conservative input allowance 100000 and existing +10 output cushion:

| Plan | Input allowance | Output reservation | Local estimate RUB |
|---|---:|---:|---:|
| Original stage | 100000 | 1034 | 30.9306 |
| Proposed stage, 4096 requested | 100000 | 4106 | 33.6954 |
| Two proposed stages | 200000 | 8212 | 67.3908 |

The +10 is retained planning cushion, not a verified ProxyAPI external hard cap.
At the observed 6722 input and 4096 actual output, hypothetical usage cost would
be 5.703 RUB; future input/output are unknown and this is not an exact prediction.
Tariff reference: [Qwen4-Max](https://proxyapi.ru/models/qwen/qwen4-max).

A fresh two-stage estimate fits 70 RUB in isolation but **cannot run under the
existing failed case authority**: one OBSERVING receipt is consumed, retries are
forbidden, and 30.9306 RUB unresolved plus 67.3908 would be 98.3214 RUB for the case.
With the previous 10 RUB exposure aggregate would be 108.3214 RUB >80 RUB. Even
4096 for OBSERVING and 1024 for REASONING estimates 64.626 RUB, exceeding remaining
local room once existing UNKNOWN is retained. No reservation release, reconciliation
or new authority is implied by this proposal or by the dashboard screenshot.

## Offline verification

```sh
cd /Users/Ouroboros/.codex/worktrees/agroscan-v7/AUTOMATIZATION
/Users/Ouroboros/AUTOMATIZATION/.venv/bin/python -m unittest discover -s tests/v7 -q
uv tool run --from ruff ruff check agroscan_v7 tests/v7 --select F
```

155 tests PASS (8.048 seconds), lint PASS. Existing Starlette/httpx deprecation
warning only. Six added mocked regressions cover length exhaustion with partial
JSON, missing finish reason retaining usage, incomplete JSON with stop, Ctrl+C
settlement, body loss after headers, and crash after response before durable commit.
Network sockets are disabled in these new tests. Existing security, budget,
UNKNOWN, duplicate dispatch and lease fencing tests remain passing.

No billable calls, no REASONING, no live PDF or client message. Original financial
exposure remains 40.9306 RUB including historical 10 RUB; external dashboard charge
is recorded separately and is not a release of local exposure.
