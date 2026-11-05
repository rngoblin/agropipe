# Restricted deployment with financial HOLD

`/health/ready` and all inference consumers retain their previous meaning. Financial HOLD never yields ordinary `ready`. New mTLS-protected `/health/deployment` returns HTTP 200 with status `DEPLOYABLE_WITH_FINANCIAL_HOLD` only for the restricted state; otherwise 503. It does not authorize provider calls.

Required B environment (persist in the last systemd EnvironmentFile, also apply on A for consistent operator status):

```
AGROPIPE_V63_RUNTIME=1
AGROPIPE_COST_ACCOUNTING_MODE=production-v1
AGROPIPE_DEPLOYMENT_FINANCIAL_HOLD=1
AGROPIPE_DEPLOYMENT_HOLD_REASON=token_cost_bound_unverified
```

Known reasons: `pricing_applicability_unverified`, `token_cost_bound_unverified`, `owner_financial_hold`. Missing/unknown reason or malformed HOLD flag blocks restricted deployment AND paid dispatch. A missing flag does not grant restricted deployment. This explicit hold is independent of pricing freshness and approved financial bounds; a later pricing refresh cannot remove it. Removing it requires separate owner authorization/configuration deployment, not route switching.

B checks runtime database/directory/disk/provider configuration, AES-GCM keys, every catalog route's actual signed profile and compatibility, existing production-v1 ledger policy, explicit three-table/six-trigger migration, zero unknown/pending financial outcomes, zero unresolved reservations/stages and no accepted/running/ambiguous jobs or unfinished attempts. Existing reservations are never released to obtain readiness: drain/reconcile separately or STOP. The narrow initial state requires quiescence rather than attempting live migration with interrupted operations.

Accounting reserve and mark_dispatch, paid recovery, and the final routed SDK wrapper independently reject HOLD before provider invocation. Reconciliation/settlement remains permitted. No amounts, existing transaction rules, job or result schemas, signatures, credentials, allowlists, delivery policy or historical exclusions change.

The existing `server_boundary.route_cli verify|switch` gains explicit `--deployment-hold`. Ordinary mode stays operational-readiness-only. Restricted mode uses the existing authenticated transport and the shared exact release/route/generation/timeout validation without rewriting HOLD to READY. It requires a durable existing active pointer. A switch checks remote HOLD again inside its route transaction before commit. Failure rolls back pointer and audit; bindings and financial records are untouched. The recorded switch audit includes the restricted state and known HOLD reason. After success, run a separate verify again. No automatic retries.

Endpoint health is only the B runtime portion of deployment acceptance. Before any installation the operator must still verify backups/restoration, protected credentials, A dashboard/intake compatibility, cutoff/exclusions and canonical case hashes. After switching repeat these A-side checks, effective process configuration and signed-route verification. Do not label endpoint HTTP 200 a complete production acceptance or paid-inference GO.

## Existing operations under HOLD

- MAX intake and durable assembly: unchanged, no provider calls, retain queued evidence.
- Existing completed jobs/results: unchanged; read/replay already stored signed evidence under existing identity checks.
- Interrupted or ambiguous paid jobs: preserve reservation and HOLD; do not reissue provider request. Such jobs deny restricted deployment until reconciled.
- Financial settlement: allowed for existing dispatched work with valid usage; no automatic reservation release on missing usage.
- Local quality/PDF/checkpoint recovery: allowed only when complete durable inputs already exist. Recovery that would issue any new SDK request remains blocked.
- Manual APPROVE and explicitly requested delivery of completed PDFs: unchanged, recipient binding/privacy/idempotency still required. HOLD is not permission to deliver. Empty autoapproval allowlist means no automatic approval/send request; a human-approved send may use the existing delivery spool.
- Dashboard operations: available; no dependency of inference admission on dashboard availability.

Offline tests use fake providers/MAX and temporary databases. Production behavior is not claimed before separate owner-authorized deployment.

## Rollback boundaries

The route-switch transaction rolls back if its postcheck fails or the process dies before commit. Keep the newly installed code's persistent HOLD while assessing failures; never resume old scoped-test code automatically. Previous code reads additive financial tables but does not enforce the $10 scope or this new explicit HOLD. An old-code rollback therefore requires an explicit maintenance boundary that prevents every paid execution path; do not rely on old code honoring this flag. Keep migrated DB and all new transactions. Never restore a stale ledger over newer jobs/reservations/spend.

No new database migration is introduced by readiness separation. Existing financial migration remains required, and empty authorization tables do not grant $10 to any case. Existing archive b89519ed is preserved byte-for-byte; this patch is packaged as a successor only.
