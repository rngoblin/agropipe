> 2026-11-20 superseding correction: local 70 RUB authorization and accepted
> external overspend risk are now represented by case-authority/v2. Provider key
> budget is OWNER_REPORTED; provider hard cap remains NOT_VERIFIED and is not a
> mandatory gate for this explicitly accepted scope. Atomic budgets, UNKNOWN and
> default HOLD remain enforced. See [current evidence, tests and exact invocation](MILESTONE_7_LIVE_RESULT.md).
> Historical verified-cap/missing-approval statements below do not apply to v2.

# M6 — currency-safe case accounting

Schema 4 extends the existing case budget ledger; there is no second pipeline
budget service. Currency is a mandatory property of `BudgetPolicy` and each
`provider_calls` row. Settlements and reconciliation records inherit/bind the
call currency; all public cost projections include it. Amounts/rates are integer
micro-units (1 RUB = 1,000,000 micro-RUB), with integer ceiling division. Token
counts are integers; reasoning is already included in output, never billed twice.

## Migration and authority

`Store.migrate()` transactionally upgrades v1/v2/v3 to v4. Operator command:
`python -m agroscan_v7.maintenance --database /absolute/private/canary.sqlite migrate`. Historical authority
JSON, calls, amounts and settlements are preserved. Historical calls receive
explicit `alibaba`, `USD`, `offline` labels. Authority table is rebuilt only to
allow the new canary scope; identical old rows and immutability triggers survive.
No USD value is multiplied or reinterpreted as RUB. Legacy `OfflinePolicy` remains
an alias for `BudgetPolicy`; absent historical fields resolve to USD/offline.

One immutable authority per database binds config hash, provider, model, currency,
pricing version, budget ID, scope and expiration. Canary authority additionally
binds case ID, payload hash, absolute database path, first request hash, templates
and contracts digest, exactly two maximum calls, data permission, owner approval
and financial exposure review. Private authorization is imported with its exact
SHA256; approval is not minted by the CLI. The previous probe schema is refused.
A copied/moved database cannot reuse a path-bound canary authority. Matching
re-import is idempotent only to resume the same case, not to create new calls.

Canary authority expires within 24 hours of import. `maximum_exposure_verified`
is false by default; an independently reviewed bound and evidence reference are
required before it can be attested true. Merely adding a reference or key does not
pass this gate. It is an OS-trusted reviewer attestation, not an automatic provider
verification. No such verification was obtained in M6. Do not set it true based
on token arithmetic or account balance alone.

## Atomic admission and dispatch

`BEGIN IMMEDIATE` serializes reservations. Admission checks:
- exact policy/config/mode/case/templates and active fenced lease;
- request, case, UTC-day and experiment caps, outstanding uncertainty and concurrency;
- matching currency/provider on every prior row before arithmetic;
- two-stage room at OBSERVING admission and remaining room at REASONING;
- no prior reservation for that job and at most two inference calls per case.

A single-case live canary cannot consume another case's authority. Admission for
multiple *offline* cases can later refuse stage two when an experiment cap is
consumed by other cases; validated stage-one evidence remains intact.

After reservation, `dispatch_receipts` consumes the job once in another fenced
transaction immediately before transport creation. It rechecks expiration,
remaining lease time, HOLD, request hash and authority bindings. A crash even
before the actual send retains reserved exposure conservatively. No automatic
paid redispatch occurs. This is at-most-one application dispatch, not a provider
idempotency guarantee or an atomic transaction spanning SQLite and the network.

## Exposure, outcomes and reconciliation

For ProxyAPI, held exposure is `max(reserved, usage-valued amount)` even for a
successful REPORTED result. UNKNOWN/DISCREPANCY blocks additional admission.
Malformed evidence may still have a known bill; output acceptance and accounting
are separate. Safe provider metadata is append-only and persists alongside usage.

`opening_exposure_micro` carries explicitly reviewed external unsettled exposure
into experiment and daily limits (conservatively every day). The M6 proposal
carries 10 RUB from the consumed probe. This is not account-wide discovery:
all experiments must use the same authoritative ledger or carry documented opening
exposure. Creating independent authorities/DBs to bypass aggregate caps is outside
the approved workflow. There is no multi-process account-wide budget server.

Reconciliation v2 requires currency, job/provider identity, integer charge and
SHA256 of the retained source evidence. Commands compare without writing, or append
an admin-attributed review event. An operator-submitted document is not by itself
an authenticated provider record. Preserve any actual provider export separately,
record its digest, and review its authenticity/transaction identity explicitly.
Dashboard balances and rounded displays are not exact per-request micro-unit data.

```sh
python -m agroscan_v7.maintenance --database /absolute/private/canary.sqlite reconcile --evidence /absolute/private/evidence.json
python -m agroscan_v7.maintenance --database /absolute/private/canary.sqlite record-reconciliation --evidence /absolute/private/evidence.json --actor OWNER
```

Example evidence (replace with actual per-request data, never estimated amounts):
```json
{"schema":"agro.v7.billing-evidence/v2","attested_by":"OWNER","entries":[{"job_id":"JOB_ID","provider_id":"PROVIDER_REQUEST_ID","currency":"RUB","billed_micro":140000,"evidence_sha256":"SHA256_OF_ACTUAL_BILLING_RECORD"}]}
```
The example is intentionally not valid executable evidence until real identifiers
and a 64-character digest are supplied. Record events never edit immutable
outcomes, clear UNKNOWN, release exposure or authorize a retry. No release command
is implemented: authenticated release/ambiguous-outcome recovery remains a later
reviewed operation. This conservative limitation prevents unverified claims from
funding new calls. No manual SQL edits are part of the workflow.
