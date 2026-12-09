# Актуальная передача — 2026-12-02

**Production NO-GO; авторизация истекла, HOLD сохранить.** Актуальные состояние, backlog и ограничения: [handoff партнёру](../handover/V7_PARTNER_HANDOFF_2026-12-02.md). Ниже — исторические записи; они не являются новым разрешением.

## Budget comparison correction — 2026-11-20

The owner supplied key settings showing limit70 RUB, balance-query permission
checked, and usage4.56 RUB (rounded display). Displayed remaining is approximately
65.44 RUB, enough for proposed new33.6954 RUB. These are owner-supplied screenshots,
not an authenticated GET result; GET still returns403 for an unresolved reason.
No external budget increase is needed based on this evidence.

Correct comparison: provider remaining allowance >= new reservation. Do not require
provider key limit >= local aggregate105.5566 RUB: retained local reserves are not
provider spending. Local aggregate authorization/reservation enforcement is unchanged,
including historical71.8612 RUB exposure. Inconsistent remaining > key limit still
fails closed. Screenshot evidence does not silently become authenticated evidence;
the automated authenticated check remains NO-GO after403. No new dispatch or grant.
A future owner-reviewed launch must explicitly accept the screenshot evidence level
and separately authorize the one new request; no repeated balance polling is needed.

# M7.3.1 current readiness — awaiting key-budget verification

**PREFLIGHT NO-GO.** Local checks pass;174 regression tests pass. The literal
max_tokens blocker is removed by the owner's explicit instruction to keep the
previously accepted max_completion_tokens family.4096/minimal payload is prepared
without new live calls. M7.1 dashboard evidence now confirms1.62492 RUB with cache
pricing and matching request ID; immutable records and71.8612 exposure are unchanged.

Remaining operator action: run the read-only budget command in
[M7.3.1 preflight](M7_3_PREFLIGHT.md) using the intended key, or supply the active
key budget settings without the secret. Actual limit/remaining allowance are UNKNOWN.
After verification, a separate new one-OBSERVING authorization is still required.
No key copying, paid inference, reserve release, REASONING/MAX or production changes.

# M7.3 current readiness — PREFLIGHT NO-GO

[Final preflight](M7_3_PREFLIGHT.md) and [billing worksheet](M7_3_BILLING_RECONCILIATION.md)
record three distinct historical dispatches, preserved71.8612 RUB exposure and a
disabled4096-token/one-OBSERVING candidate.171 offline tests pass. Usage/body receipts
now persist before domain validation. No credentials are available to the agent;
current key limit/remaining balance and independent billing export remain missing.
Literal max_tokens4096 support is unverified; the existing max_completion_tokens
route is explicitly documented as the proposed alternative. No new grant or paid
call, no reserve release, no REASONING/MAX/production change. Earlier readiness
sections below are historical and superseded.

# M7.2 current readiness

**Offline diagnostics updated; live dispatch NOT AUTHORIZED.**
[Output budget and revised preflight](M7_2_OUTPUT_BUDGET.md) recommends4096 completion
tokens/minimal reasoning for a separately approved OBSERVING-only experiment.
Current live configuration remains1024. Preserved exposure71.8612 RUB; proposed
new reserve33.6954 RUB would raise aggregate exposure to105.5566 RUB. No release,
reconciliation, retry, REASONING, MAX or production changes. Historical sections
below are superseded for current readiness.

# M7.1 retry readiness

Offline readiness: 159 tests PASS. No new paid dispatch authorized.
[Retry preflight](M7_1_RETRY_PREFLIGHT.md) defines a disabled one-stage candidate,
detached launch, read-only monitoring, signal behavior and cumulative exposure.
One OBSERVING retry with unchanged1024 output would retain71.8612 RUB aggregate;
two new stages would require102.7912 RUB and exceed existing80 RUB authority.
Original failed attempt, charge evidence and reserves remain unchanged.

# Current status — interrupted OBSERVING

**STOPPED: UNKNOWN_PROVIDER_OUTCOME. No additional paid calls authorized.**
The prior ready-to-run status below is historical. One dispatch was interrupted
before response headers; dashboard shows 6722/1024 tokens and 2.9382 RUB, while
local unresolved exposure remains 30.9306 RUB plus historical 10 RUB. No validated
observations, REASONING or PDF. See [failure investigation](M7_OBSERVING_FAILURE.md)
for evidence, six new regressions (155 total), safe fixes and proposed costs.
Do not run the old launcher again or reset the consumed authority.

# Current readiness — 2026-11-20

**M7 READY FOR OWNER TERMINAL; production NO-GO.**
Authorization semantics corrected; 149 offline tests pass. Existing owner approval
covers one four-photo case, two dispatch attempts, 70 RUB local limit, accepted
external overspend risk and no retries/delivery. Provider key budget OWNER_REPORTED;
external hard cap NOT_VERIFIED. Old 10 RUB exposure remains accounted for.
Key exists only in owner terminal: no live calls, actual outputs or live PDF yet.
Private pinned launcher is prepared. Financial and delivery HOLD remain effective.
See [current report and exact invocation](MILESTONE_7_LIVE_RESULT.md).

The following M6 section is historical; its missing-owner-approval and mandatory
verified-cap gates are superseded only for the explicitly scoped v2 authority.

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
