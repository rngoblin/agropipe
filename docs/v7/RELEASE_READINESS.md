# Release readiness — 2026-11-19

**NO-GO for production; GO for offline ProxyAPI pipeline integration.**
Current handoff and next milestone scope: [Orchestrator report](ORCHESTRATOR_HANDOFF_QWEN.md).
This snapshot supersedes earlier keyless/pre-probe readiness statements in M5.

## Evidence

| Level | Current status |
|---|---|
| Offline pipeline | PASS: 108 tests in the last pre-probe run; Ruff F checks pass |
| ProxyAPI connectivity | PASS: one owner-authorized request, HTTP 200 |
| Synthetic multimodal result | PASS: correct shapes/colors/positions, validated local JSON schema |
| Real agronomic two-stage case | NOT TESTED |
| Dashboard charge | OWNER-REPORTED: 0.14 RUB, consistent with rounding the usage estimate of 0.135 RUB |
| Independently authenticated billing | NOT VERIFIED; ledger remains UNRECONCILED |
| Direct Alibaba live compatibility | NOT TESTED |

[Persisted live result](PROXYAPI_LIVE_RESULT.json): 282 input tokens, 56 output
including 11 reasoning tokens, 2.546 seconds. The private immutable ledger was
checked read-only after owner execution. The owner's dashboard statement is
recorded in the handoff, not substituted for authenticated billing evidence.
The 10 RUB one-shot authorization is consumed; retained exposure is still 10 RUB.
The reported 1000 RUB account top-up does not authorize further requests.

## Existing implementation

Durable SQLite cases/jobs, immutable attempts/results, fenced leases and recovery;
two-stage mocked Qwen inference with evidence/photo references; versioned prompts
and local crop context for sunflower, corn and winter wheat; access and quotas;
operator console; PDF, human approval and durable mock MAX outbox; backup/restore.
ProxyAPI request profile and a separately authorized one-shot RUB probe are ready
and the latter has been used successfully. No production service was changed.

## Remaining blockers

- RUB-aware **case** accounting, aggregate authorization/reservations and append-only
  billing review. Existing case authority assumes USD and refuses ProxyAPI.
- Gated live provider integration into durable jobs. Normal QwenProvider remains
  mock-only; probe authority cannot authorize case traffic.
- Separately authorized two-stage real canary, cost/token-bound checks, expert
  agronomic evaluation, approved data and privacy/retention review. A successful
  shape-recognition probe does not establish diagnostic quality or an SLA.
- Provider-side spending cap, authenticated billing evidence and explicit handling
  of unreconciled exposure. Estimates do not guarantee external spending bounds.
- Real MAX upload/send/receipt transport and isolated authenticated webhook,
  lost-ack reconciliation and delivery approval. No client messages were sent.
- Server A packaging, secrets/rotation, HTTPS/session controls, bounded load,
  monitored backups, restore/rollback drill and explicit deployment authorization.

Financial runtime HOLD and delivery HOLD remain active. Offline controls cannot
activate paid inference or real sending. v6.6 production stays untouched; Server B
is not required. No new paid request, deploy, restart or client delivery is
permitted by this readiness report.

Historical preparation: [Milestone 5](MILESTONE_5.md).
Current provider/probe design: [ProxyAPI](PROXYAPI.md).
