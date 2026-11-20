# Current readiness — 2026-11-20

**M7 authorized canary: NO-GO / BLOCKED before dispatch.**
[Execution/preflight result](MILESTONE_7_LIVE_RESULT.md) supersedes earlier statements
that owner permission is absent: the owner has now approved this exact case, up to
two attempts and a 70 RUB local limit, and reports provider key restrictions.
142 regression tests pass. Photos, hashes, isolation and real-canary backup verify.

Two blockers remain: the credential is only in the owner's terminal, and the
existing authority schema insists on maximum_exposure_verified=true, which cannot
truthfully be inferred from the new local authorization/owner report. No gate was
bypassed or authority installed. Paid calls 0, new cost 0 RUB, prior unresolved
exposure 10 RUB unchanged. Case RECEIVED, delivery held, no client messages or
production changes. No live PDF or full-case compatibility/accuracy evidence exists.

## Historical M6 readiness

# Release readiness after Milestone 6 — 2026-11-19

**Offline integration PASS; production NO-GO.**
Current implementation and evidence: [Milestone 6](MILESTONE_6.md).

| Evidence level | Current status |
|---|---|
| Offline durable ProxyAPI integration | PASS: 134 tests; both stages, recovery, currency-safe budgets, PDF, backup/restore |
| Real ProxyAPI connectivity | PASS from the prior one-shot probe |
| Real synthetic image interpretation | PASS from that probe only |
| Full live two-stage case | NOT TESTED; prepared and disabled |
| Agronomic quality | NOT VALIDATED; current owner photos lack exact crop/context/expert labels |
| Prior dashboard billing | OWNER-REPORTED 0.14 RUB; usage calculation 0.135 RUB |
| Authenticated provider billing | NOT VERIFIED; exposure remains held |
| Direct Alibaba compatibility | NOT TESTED |

Existing pipeline uses schema 4, immutable authorities/attempts/results, fenced
leases, explicit currency, atomic reservations and one-use dispatch receipts.
Normal provider remains mock-only. The isolated live canary is a narrowly scoped
exception requiring exact private authority and verified financial-bound review;
no global live switch or delivery permission was added.

[Prepared canary](TWO_STAGE_CANARY_PREFLIGHT.md): four explicitly permitted photos
of owner-described winter crops; crop UNKNOWN; case
`51599d8b05ab495085aa426aa0f39451`; zero calls, no installed authority. Two calls
are proposed, never implicitly approved. Draft request/case/day/experiment caps
are 35/70/80/80 RUB, with 10 RUB existing exposure carried into day/experiment.
No new paid request occurred in M6. The prior 10 RUB probe authority is consumed.

Remaining gates:
- A reliable maximum financial exposure is unverified; live authority refuses
  this state. Obtain provider evidence/review, then a separate owner approval of
  the exact case, two calls and budget. Current proposal expires=0 and cannot run.
- Expert agronomic evaluation and a characterized dataset. This incomplete example
  tests integration/uncertainty only; no disease or treatment accuracy claim.
- Real two-stage compatibility/latency/usage and exact transactional billing data.
  Append-only comparison exists; authenticated release/UNKNOWN resolution remains
  a separate reviewed workflow. Submitted files never silently release reserves.
- Privacy/retention, real MAX upload/send/receipts, webhook isolation and lost-ack
  reconciliation. No client messages were sent.
- Server A packaging, secrets/rotation, HTTPS/session controls, load/restore/rollback,
  monitoring and explicit deployment approval. v6.6 and Server B remain unchanged.

Financial runtime HOLD and delivery HOLD remain the default. Existing 108 tests
continue passing within the 134-test suite. No new external dependencies/services.
Earlier M5 and handoff documents describe historical preparation; this snapshot
supersedes their statements that ProxyAPI case accounting is not implemented.
