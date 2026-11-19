# Release readiness after Milestone 2: NO-GO for production

Milestone 2 offline Definition of Done is met: a persisted synthetic four-image case completes both mocked Qwen stages, reaches a validated evidence-traceable result, survives reopen/backup/restore, and obeys synthetic authorization/accounting. This does not establish live model compatibility or agronomic quality.

Implemented: isolated source baseline and v7 durable core; transactional schema v2; scoped offline authorization, atomic reservations and usage settlement; UNKNOWN exposure; Qwen Chat Completions request builder and typed response classifier; image validation/sanitization; versioned prompts; deterministic crop-context selection; strict observation/reasoning schemas; durable pipeline and restart; standalone synthetic demo. Generic completion cannot bypass inference accounting. No live transport exists and live HOLD remains unconditional.

Validation: 51 offline tests cover concurrent claims/reservations, default HOLD, expired/mismatched grants, daily/global/request/concurrency limits, duplicates, token discrepancy, 429/5xx/auth/redirect/network/timeout responses, JSON/schema/evidence failures, source immutability, image bounds/metadata, prompt-injection containment, truncation/refusal/tools, migration, subprocess crash after dispatch intent, late stale response and atomic settlement/checkpoint rollback. Reproducible commands and limitations: MILESTONE_2.md and EVALUATION.md.

Remaining blockers:

- Actual Alibaba account/region/workspace access, privacy/residency/retention approval, approved tariff/token-bound validation and separately authorized synthetic API probe. Documented compatibility only.
- Live authority/reconciliation workflow and transport implementation, owner review, timeout/usage/request-ID verification against actual responses. No live funds or authorization are configured.
- Reviewed crop knowledge, authorized historical dataset, expert labels and case-level quality evaluation; current crop entries only guide context collection.
- MAX access/intake adapter integration, authenticated Dashboard controls and safe operator reconciliation/retry; no ordinary production recovery UI yet.
- Real PDF generation/visual QA, approval/delivery outbox and MAX receipt tests. RENDERING is pending; no PDF or client delivery is claimed.
- Deployment packaging, runtime config/route audit completion, monitored worker/service loop, backup scheduling, production rollback/restore drill, isolated owner-canary and measured <=12-minute latency.

No production connection, deployment, service restart, configuration change, database mutation, webhook change, client message or billable request was performed during M2. No v6 credentials or customer data used. Original working checkout and Server B untouched. Real API expense: USD 0; reported demo micro-USD values are synthetic calculations.

Next safe work: operator-facing recovery and access/fixture adapters, reviewed knowledge interfaces, report/approval/outbox integration, more offline evaluation fixtures. Any live probe needs a concrete scoped proposal and separate owner authorization. A future GO still does not authorize deployment.
