# Prioritized migration plan

1. DONE: separate worktree/branch; actual A release verified against 423 source hashes. Preserve original checkout. Keep BASELINE_EVIDENCE.json and both release commits; do not tag a dirty checkout as production.
2. First offline slice: explicit new private DB, schema migration identity guard, stable fixture ingress/deduplication, durable leased worker, immutable attempts/checkpoints/audit, bounded local recovery and external UNKNOWN barrier, backup/restore, zero-network demo and failure injection tests.
3. Access/intake: adapt deployed `client_access` behavior into independent services; preserve secure verifier/identity/expiry/revocation/quota semantics. Add recorded sanitized MAX event normalization and validated image ingestion. Never register a second production webhook.
4. Provider/accounting: atomic independent authorization/reservation ledger and Qwen request builder/response classifier; mocked transport only. Prove daily/global/per-request/concurrency caps and ambiguous timeout accounting before adding live transport.
5. Quality: observation/reasoning schemas, provenance and prompt versions, reviewed crop retrieval. Review corn/sunflower coverage and obtain winter wheat references. No fabricated experts/labels.
6. Report/approval/outbox: adapt mature renderer, independent report DTO; visual QA and crash/duplicate-send tests. Customer delivery remains disabled.
7. Dashboard: reuse FastAPI/Jinja/auth patterns; implement v7 case history, failure recovery, approval, worker/DB/delivery health, costs, access and audited controls. No cosmetic redesign.
8. Reproducible deployment package, backups/restore and rollback drill on disposable state; then readiness review. systemd units/config must be separate and reviewed before installation.

Reuse: stable validation patterns, image sanitization, renderer, authentication primitives and test cases. Adapt: MAX normalization, access, evidence/knowledge, report projection. Replace for new cases: filesystem state orchestration, cross-server inference routes, layered financial policies. Retire from v7 dependency graph only: B transport, route catalog and distributed signing. Do not delete their v6 code/services or Server B.

External gates, separately authorized: synthetic paid probe (USD 10 maximum only after approval); one authorized stored-case shadow with privacy approval; controlled dataset evaluation; separate-bot owner canary; controlled pilot; production deployment/routing. Each gate requires preceding evidence, exact model/region/config, cost bound and acceptance criteria. No real case corpus is assembled until authorized data provenance is established.

A/B rollback references are source-verified/identified, not a tested complete production restore. Before any cutover capture immutable release/config/service/dependency manifests and verified consistent backups under existing procedures; test restore on separate directories. Rollback is routing back to untouched v6 after disabling v7 ingress/workers/delivery under explicit authorization; reconcile in-flight UNKNOWN first. Never migrate v6 DBs in place. Server B can only be decommissioned after v7 acceptance, rollback retention expiry, successful restore and separate owner approval.

## Milestone 2 progress

Offline portions of steps 4–5 are now implemented: Qwen contract/mock transport, scoped synthetic finance, strict two-stage evidence pipeline, crop-question context selection and persisted end-to-end fixture. This does not complete live transport/accounting reconciliation, reviewed agronomic references, or steps 3/6/7/8. See MILESTONE_2.md for exact migration/run commands and RELEASE_READINESS.md for blockers. No cutover authorization is implied.

## Milestone 3 offline storage migration

Store.create builds schema 3; opening a v1/v2 private v7 database applies additive migrations transactionally (v1 → v2 → v3). Foreign application IDs, unsupported versions and unsafe paths remain rejected. Before updating any non-disposable v7 installation, stop its worker, make a SQLite online backup and retain the previous code. No production migration was run here.

Schema 3 stores immutable PDFs in the application database, so its online backup includes case evidence, inference usage, reports, approvals and outbox. Restore to a fresh private path and validate integrity/foreign keys before resuming. Recover stale leases before any dispatch. Never restore fake or real provider state from the application backup or interpret an application rollback as proof that external delivery did not occur. UNKNOWN needs independent positive evidence. Schema downgrade is unsupported; rollback means compatible code plus inspected backup, with unresolved external effects held.
