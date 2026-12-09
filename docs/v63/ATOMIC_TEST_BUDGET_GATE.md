# V6.3 atomic test authorization budget

Base: `08a510df4eabca693b6618b5a93b37349b907c9d`, branch `codex/v6-3-implementation`.
Implementation and tests are offline. Production was not contacted or changed in this task.

## Behavior

The existing production-v1 SQLite financial ledger owns both limits: $300 cumulative global spending and $10 cumulative spending per explicit owner test authorization. All amounts remain integer micro-USD. The test scope has no expiry, automatic reset or replenishment. Each authorization's available balance is its ceiling minus committed spending minus outstanding reservations.

There is no second balance to synchronize: scope totals are JOIN/SUM projections of the existing `cases.spent_micro` and `cases.reserved_micro`. Global totals retain the existing recovery-spend calculation and historical case protection. New authorization-scoped cases cannot enter paid recovery.

`AccountingLedger.reserve` checks both ceilings under the same existing `BEGIN IMMEDIATE` transaction before inserting/updating case/stage reservations and audit evidence. A new test case reserves $5; its bounded two-stage plan must fit $5. Known extraction cost moves into spent and retains the unused case allowance. Reasoning replaces the future allowance with its stage bound, checking both limits again. Known actual cost settles once. Unknown cost or ambiguous outcome retains reservations and blocks new paid operations. Dispatch validates the durable authorization and the already-reserved balances before its one-shot state transition. Zero available balance does not cancel a valid existing reservation.

Non-test cases keep their existing behavior and consume no test allowance. Readiness exposes `test_authorizations` (ceiling, spent, reserved, available). Exhaustion is scoped; it does not reset the global ceiling or transfer credit from another authorization.

## Immutable identity and signed A/B compatibility

Explicit test authorization uses the reserved case-ID namespace `auth_test_...`. This namespace distinguishes the new spending authorization from existing operational TEST classification; historical TEST cases are not retroactively enrolled. Ordinary case IDs cannot be enrolled in this allowance. The existing signed `pilot_case_id` and HMAC sender commitment identify a pre-enrolled case; no signed wire field or protocol version changes.

Owner enrollment must precede A's job creation. The complete case set and sender commitments are recorded once. B checks the grant after signed request verification and pins job ID, case, authorization, stage and request checksum before durable B job registration. The owner-enrollment timestamp must not be later than the signed job creation time; clocks must be synchronized. Existing B jobs lacking a grant are rejected, never backfilled. Replay/restart can reuse an exact grant; changed case/checksum/authorization and another job for the same case/stage are rejected. SDK-bound preparation rechecks the grant.

Authorization, membership and job-binding rows reject UPDATE and DELETE through SQLite triggers. Authorization decision digests are unique, as are case membership and case/stage job binding. Re-enrollment accepts only an exact replay; it cannot expand a case set or reset spending. Binding failures or interrupted job registration may leave an immutable unused grant, but never consume money or permit switching it to another job. Existing ambiguous-operation recovery semantics remain fail closed. Paid reasoning recovery explicitly rejects authorization-scoped cases at enrollment/reserve/dispatch, regardless of the V6.3 environment flag.

## Explicit additive migration

`server_boundary/test_authorization_budget.py::prepare_schema(existing_ledger_path)` creates only:

- `test_authorizations`: immutable authorization ID, fixed $10 ceiling, owner decision digest and creation timestamp.
- `test_authorization_cases`: immutable case membership and signed sender commitment.
- `test_authorization_jobs`: immutable job/stage/request binding, with foreign keys and uniqueness constraints.
- Six UPDATE/DELETE rejection triggers (two per new table).

Migration runs in one transaction, can be repeated without resetting data, and is never called at startup, readiness or paid admission. It requires the existing cost-accounting and production-v1 schema. It does not invoke production-v1 migration, alter existing columns/user_version, rewrite financial history, create a new database/service, or enroll an authorization automatically. Missing migration blocks scoped test admission; ordinary workflows remain compatible.

Future authorized operator sequence, using existing release tooling and existing ledger path:

1. Back up consistent ledger/jobs/configuration, preserving WAL and keys; verify restore offline. Confirm the deployed code includes this gate before allowing test traffic.
2. Invoke `prepare_schema(path)` explicitly. Confirm original financial rows and production-policy audit are unchanged.
3. Verify the actual owner approval; derive its digest and a unique authorization ID. Choose entirely new `auth_test_...` case IDs and obtain their HMAC sender commitments through the existing trusted A mechanism without exporting signing keys.
4. Invoke `authorize(path, authorization_id=..., owner_decision_sha256=..., cases={case_id: sender_commitment_without_sha256_prefix, ...})` before creating A jobs. The helper accepts a complete case map; there is no later append/rebind/reset operation.
5. Verify both balances, account/pricing/bound prerequisites, privacy and delivery isolation, then create only separately authorized test jobs through the existing signed route.

No production migration, enrollment, approval record, test job or spending was created by this implementation task.

Rollback must not discard these tables or history. Old binaries ignore the authorization gate: switching back while accepting scoped test traffic would lose the $10 guarantee. Stop test admission under separate authorization and reconcile all in-flight/unknown jobs before considering an older release. Preserve new bindings and reservations even if code is rolled back; never replay unknown calls.

## Validation

Focused regression/integration suite: **254 PASS, 1 justified SKIP** (the optional operator-provided historical ledger snapshot is absent). After strengthening the no-reset assertion, the final focused suite again passed **24/24**; these 24 tests overlap the 254 and are not additional unique tests. One existing Starlette/httpx deprecation warning. `git diff --check` passed.

Coverage: below/exhausted $10, exhausted $300, concurrent reservations near either/both limits, transaction trace proving both checks and inserts share one transaction, interrupted-write rollback, duplicate job/dispatch, restart, unknown response/cost, partial reconciliation, immutable bindings, late/historical grant rejection, no borrowing, non-test compatibility, unchanged historical rows, and no reset on re-migration/re-enrollment. A full fake-provider signed A/B integration executes six scoped cases/twelve stages, replays accepted results, preserves encrypted reasoning and existing manual delivery, and rejects an unenrolled signed test case before B registration/provider execution. Existing signed/network, privacy/replay, production accounting, pricing lifecycle/snapshot and manual recovery regressions passed. All providers/MAX endpoints were synthetic; network access in integration was restricted to numeric loopback.

## Decision and remaining blockers

**GO for offline preparation of the release containing this gate.** Atomic authorization-scoped accounting is implemented and verified locally. No claim of deployed verification is made.

**NO-GO for production deployment or paid inference under this task.** Existing financial-validation blockers remain: independently verified service-key/account pricing applicability, a defensible exact-model text/framing bound within the $5 case allowance, separate owner authorization for deployment/migration/enrollment and paid tests, and effective manual-approval/no-delivery isolation for those tests. This accounting patch does not turn a token estimate into a provider charge guarantee. Existing tariff/financial admission checks remain in force; none were weakened or auto-approved.
