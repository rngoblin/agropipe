# Milestone 6 — ProxyAPI pipeline integration and RUB accounting

Baseline `2c4e06e`; branch `feature/agroscan-v7`; application `7.0.0.dev6`.
Date: 2026-11-19. This milestone performed **offline engineering only**.

## Outcome and separate readiness decisions

| Area | Result |
|---|---|
| Offline integration | PASS: existing durable two-stage pipeline uses mocked ProxyAPI, restores checkpoints, renders PDF |
| External compatibility evidence | Prior single synthetic live probe PASS; no new external calls in M6 |
| Two-stage live case | NOT TESTED; exact disabled proposal prepared; NO-GO pending financial exposure verification and new approval |
| Agronomic quality | NOT VALIDATED; owner supplied winter-crop photos without exact crop/context/expert labels |
| Authenticated billing reconciliation | NOT VERIFIED; comparison + append-only attributed evidence available, automatic release disabled |
| Production readiness | NO-GO; financial runtime and delivery HOLD remain, v6.6 untouched |

The prior probe used one synthetic shapes image through ProxyAPI, outside durable
case processing. Its immutable ledger was not modified. Owner-reported 0.14 RUB
is consistent with rounding the 0.135 RUB usage estimate, but is not authenticated
per-request billing data. The 10 RUB exposure remains included in planning.

## Implemented

- Schema 4 currency/provider/scope labels preserve all old USD rows and outcomes.
  `BudgetPolicy` binds exact model/config/currency/tariff/budget/expiration; legacy
  offline callers remain compatible. RUB requests cannot reuse USD or probe grants.
- Atomic request/case/day/experiment admission, two-stage budget room, explicit
  opening unsettled exposure, UNKNOWN/discrepancy blocking and retained RUB reserves.
- Same Pipeline, Store leases, provider parser and evidence contracts. Live adapter
  requires a consumed durable reservation. Dispatch is fenced and single-use;
  offline authority or an API key alone cannot enable it.
- Safe provider response metadata and append-only reconciliation records. Comparison
  rejects mixed currencies and never authenticates a supplied file by assertion.
- Isolated canary CLI over existing orchestration: prepare/check offline, execute
  only with a private pinned case authority, at most two requests, no MAX delivery,
  private PDF export. Restore remains held; no new orchestration state machine.
- Explicit UNKNOWN crop routing and PDF label; versioned context-v2 preserves old
  crop contexts. WEBP ingestion uses the existing bounded image sanitizer. Four-photo
  cap retained; supplied photos are not silently interpreted as confirmed wheat.

## Structural defects addressed

The old probe verified a route but normal case accounting still assumed USD and
refused ProxyAPI. Replacing rates alone would have mixed currencies. Added explicit
scope/currency validation before arithmetic and before transport.

The old provider call API relied on its caller for one-use dispatch. The new live
case path consumes an immutable dispatch receipt after reservation and immediately
before I/O, rechecking lease time and HOLD. Reusing a lease/request cannot create
a second HTTP attempt. Late workers cannot settle a replacement checkpoint.

The initial data contract could not represent “winter crops, exact species unknown”
and rejected supplied WEBP inputs. It now preserves uncertainty rather than
inventing a crop identity. Original-byte hashes remain in photo provenance.

## Test evidence

Baseline: **108 tests passed** before implementation. Final suite: **134 tests
passed**; Ruff F checks and compileall pass. Existing Starlette TestClient httpx
warning remains; no dependency changes were needed. All regression tests remain;
one old blanket “ProxyAPI disabled” assertion now verifies “no authority, no call”.

26 additional tests cover full ProxyAPI pipeline/restart/PDF/backup; successful
observations preserved after reasoning failure; invalid JSON/schema/missing or
contradictory refs; 429/503/timeouts/missing usage; crash before reservation and
after reservation/possible dispatch; one-use parallel dispatch; stale completion;
remaining lease/HOLD recheck; case and experiment exhaustion at both stages;
old probe/currency/expiry/scope rejection; mixed historical currency; opening
exposure; immutable metadata and reconciliation; WEBP/UNKNOWN provenance;
prompt-injection placement and oversized images; financial max verification gate;
and actual v3 historical USD migration without changing rows.

The authorized code path is tested with a mock HTTPTransport and socket connections
forbidden. These tests prove integration mechanics, not new live compatibility.

```sh
cd /Users/Ouroboros/.codex/worktrees/agroscan-v7/AUTOMATIZATION
/Users/Ouroboros/AUTOMATIZATION/.venv/bin/python -m unittest discover -s tests/v7 -q
uv tool run --from ruff ruff check agroscan_v7 tests/v7 --select F
/Users/Ouroboros/AUTOMATIZATION/.venv/bin/python -m compileall -q agroscan_v7
```

A separate local offline exercise with four owner-supplied photos completed two
mock stages, process-object restart, validated result, one-page PDF and held restore.
PDF rendering was inspected as PNG: four photos, readable Russian text, UNKNOWN
crop and explicit OFFLINE MOCK labels. No inference was performed on the photos
by an external model. Live-prepared database remains RECEIVED, with zero calls
and no installed authority.

## Canary and remaining blockers

[Preflight](TWO_STAGE_CANARY_PREFLIGHT.md) and [manifest](TWO_STAGE_CANARY_MANIFEST.json)
identify the prepared case, photo permission, hashes, expected visible facts,
unknown context, two stages, token allowances and exact future invocation form.
Proposal: 70 RUB case budget, 35 RUB per request, 80 RUB day/experiment ceiling
including 10 RUB existing exposure. Arithmetic estimate for two calls: 61.8612 RUB.
No amount is approved by this report. Proposal has expires=0 and no owner approval.

A reliable maximum financial bound has not been independently established.
`maximum_exposure_verified=false` fails closed; an owner-approved review with
supporting provider evidence must precede changing that field. Token arithmetic
alone is not a hard external spending guarantee. No authorization request is
issued while this prerequisite is unresolved. New case/number-of-calls/budget
approval is separate from photo permission and the already consumed old probe.

The case can evaluate integration and appropriate uncertainty, not diagnostic
accuracy. Exact crop, growth stage, location, weather, treatment history and expert
labels are absent, as the owner explicitly stated. We do not fabricate them or
claim that expert-quality validation is complete.

Authenticated financial release remains unimplemented: submitted evidence is
append-only, comparison is reproducible, and exposure remains held. Production
work still needs genuine billing/UNKNOWN resolution, expert evaluation, privacy
and provider-route review, Server A operations/deployment checks and real isolated
MAX transport verification. No Server B decommissioning is in scope.

## Maintainability review

- New runtime modules: **one**, `canary.py`, a CLI around existing Pipeline/budget/
  report, plus one versioned JSON context and one test module. No framework.
- New database tables: **three**, dispatch_receipts, provider_metadata,
  reconciliation_events. No new job/case states. Existing authority rebuilt with
  broader scope check; three labels added to calls. Schema migration is explicit.
- New dependencies/services/servers/queues/vector DB: **zero**.
- New operator actions: prepare/check case; import pinned canary approval and run;
  append a reconciliation review. Existing backup/restore/hold actions retained.
- Normal recovery: unchanged Store state machine, with a durable once-only dispatch
  marker and retained uncertain reservation. No repeat of successful OBSERVING.
- Duplication: canary preflight constructs only the same observation request for
  hashing; two-stage execution stays in Pipeline. Probe remains separate historical
  single-request diagnostic; it does not own new case budgeting or orchestration.
- Manual SQL/SSH: none required. Migration uses Store.migrate, reconciliation and
  canary use CLI, PDF exports privately. No monetary release workaround via SQL.
- Budget aggregation is per authoritative database plus declared opening exposure,
  not automatically account-wide across arbitrarily created databases. Single-case
  canary isolation is intentional; a multi-experiment service is not introduced.

## Deliverables

[Provider integration](PROXYAPI_PIPELINE_INTEGRATION.md),
[RUB accounting](RUB_ACCOUNTING.md),
[canary preflight](TWO_STAGE_CANARY_PREFLIGHT.md),
[readiness](RELEASE_READINESS.md).
All source changes are confined to isolated v7 and its tests/docs. No production
restart/deploy, client delivery, new paid API call or immutable probe rewrite.
