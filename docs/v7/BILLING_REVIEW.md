# Billing and failure review — M4

Application calculation and external charges are deliberately different facts. `estimated_micro` is a diagnostic estimate. `reserved_micro` covers admitted upper bounds before dispatch. `reported_micro` is integer usage × configured rates, never an invoice. `unknown_micro` is conservative exposure for UNKNOWN/DISCREPANCY; M4 fixes it to max(reservation, reported amount) per unresolved call, so usage above the reservation is not understated. Reported and unknown totals overlap for discrepancies and must not be summed as independent charges. `reconciled_micro` remains null until a genuine authenticated reconciliation design exists.

One shared integer `token_cost` function now serves pipeline and probe. Completion tokens already include reasoning; optional reasoning details are checked against that total and never added twice. Documented ten-token output overshoot is included in reservations (4096 requested → 4106 reserved; probe 512 → 522). Config hash includes the bound, so old scope cannot silently admit changed liability. Historical reservations/settlements are immutable and not retroactively rewritten.

| Required case | Evidence and behavior |
|---|---|
| Before dispatch | Atomic BEGIN IMMEDIATE authority + cap + lease checks; provider call row before HTTP. Probe test opens its ledger inside mocked dispatch and sees UNKNOWN reservation. |
| Success with usage | Fenced usage settlement and valid checkpoint/next job are one transaction; synthetic cost remains distinct from externally charged amount. |
| Rejection | 401/403/429 and other non-200 responses classify explicitly; absent trustworthy usage does NOT imply zero cost. Reserve stays UNKNOWN, no automatic retry. This is deliberately conservative. |
| Possible dispatch timeout | Network/read timeout stores UNKNOWN; no paid retry, repeated case blocked. |
| Missing/invalid usage | UNKNOWN; no validated success publication or release. Reasoning subcount cannot exceed completion total. |
| Duplicate/concurrent worker | Unique job/attempt dispatch intent and atomic global/concurrency limit; duplicate reservation rejected. |
| Stale response | Expired/mismatched lease cannot publish or settle; recovery retains unresolved exposure. |
| Restart/reserved funds | Reopen preserves dispatch row; expired external lease becomes UNKNOWN, not claimable. Subprocess and simulated-crash tests cover this. |
| Exhausted global/daily/request budget | Admission denied before provider invocation. |
| Unauthorized probe | Absent/wrong hash, expiry, region/privacy/scope/cap fail before HTTPTransport construction. Tests are socket-disabled and use synthetic credentials only. |
| Disk full during settlement | Injected SQLite failure rolls back settlement/checkpoint while prior reservation survives; after restart it becomes UNKNOWN. |
| User-supplied zero-charge evidence | Read-only maintenance comparison flags unmatched identity/unresolved status; it cannot clear the ledger or enable another call. |

The one-shot probe ledger is separate from case accounting because it is outside runtime financial authority and must never authorize normal pipeline spending. Exclusive ledger creation prevents reuse; changing the path requires new pinned owner approval. The authorized OS operator remains trusted; this is not a malicious-admin-proof billing system. Provider-side service ceilings can lag and cannot replace local accounting.

`maintenance reconcile` accepts a bounded statement manifest, verifies call membership/unique IDs/types, and reports matching/mismatched usage-valued charge evidence with its hash. It expressly reports `externally_verified=false`, makes no SQL mutations and cannot release UNKNOWN. Full provider invoice retrieval, authenticated charge confirmation and safe authority renewal are still release blockers. That boundary is preferable to inventing a reconciliation control that silently forgives uncertain paid calls.

## Milestone 5 single-probe ledger

Probe authorization is now `agro.v7.live-probe-authorization/v2`: prompt/expected-fact hashes, named budget ID and experimental_budget_micro join the existing exact request/config/scope/rates/expiry/owner references. Bound <= request cap <= $0.10; request cap <= declared experiment budget <= $10. The proposed first experiment uses $0.032349 for both caps. These validations are not an account-wide budget service across separately minted ledgers, and the assignment authorizes no spend.

A new private probe ledger (application ID, schema 2) contains immutable authority and singleton attempt plus append-only singleton outcome. Exclusive file creation prevents repeated dispatch even after crash or concurrent execution. No migration deletes/reuses an old ledger. The probe view reports UNKNOWN when no outcome exists. REPORTED denotes valid usage-valued accounting only: billing_status stays UNRECONCILED and retained_exposure_micro stays max(reservation, calculated actual). Invalid visual/schema results may still have known billed usage. No outcome rewrites authority or attempt identity.

`python -m agroscan_v7.probe_billing --ledger /absolute/private/probe.sqlite --evidence /absolute/private/statement.json` reads only. Statement fields: schema=`agro.v7.probe-billing-evidence/v1`, attempt_id, request_sha256, provider_id, currency=`USD`, nonnegative integer billed_micro, billing_record_sha256, attested_by. Preserve the actual record in protected authorized storage; do not invent it or submit secrets. The report compares IDs, calculated/statement charge and differences, retains higher exposure and explicitly returns externally_verified=false, ledger_changed=false and UNRECONCILED. Matching a local declaration does not authenticate its provider origin. Delayed billing/access remains unavailable in M5; no true reconciliation is claimed.
