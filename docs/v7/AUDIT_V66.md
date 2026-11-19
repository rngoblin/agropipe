# AGROSCAN v6.6 forensic audit

Date: 2026-11-19. Scope: actual source, read-only runtime metadata, no customer payloads or secret values. This is an initial engineering audit, not certification of every deployed route or recovery path.

## Release and isolation evidence

The original local checkout is dirty on `codex/v6-autonomous-pilot`, HEAD `315d5af01acb750f1558c45247a2d85e1a106fb7`. Its changes were neither moved nor committed. The managed v7 worktree uses branch `feature/agroscan-v7`.

Read-only SSH established that Server A's bot and Dashboard are active/running from `/home/nikita/agropipe-r10/releases/1464c6c41cf5f3d59a03164ae2320263962eba87`. `/proc/167202/cwd` independently confirmed the bot directory. The old `/home/nikita/agropipe` checkout is `853e73b9fc04f2bb76afe243edb00e80f8d93829`, with a modified geo cache and four certificate files. It is NOT the active release. The v7 branch was corrected to start at `1464c6c…`, present in local Git. All 423 selected Python/template/YAML/text/systemd files matched SHA-256 against that installed release (BASELINE_EVIDENCE.json). This does not verify dependencies, secrets, runtime data, or every file in the release.

Server B's `current` resolves to release `853e73b…`. Base mock service and Anthropic test service are active; the Anthropic socket reports failed, while OpenAI-test and R08 services are inactive. This is observed topology, not proof that the live A route uses any particular B profile. Do not repair/restart these during v7 development. A has four logical CPUs, 7,934 MiB RAM, 6,541 MiB available at inspection, no swap, and 63,545 MiB disk available. Capacity and API reachability under load remain unmeasured.

A uses six layered environment files (v63, hotfix, singlecase, showcase, beta, OpenAI release). Only paths were inspected; contents were not printed. Source commit and runtime configuration therefore need independent release identities. Existing egress timer is active; v7 must not change it. Production DBs were not opened, checkpointed, backed up, migrated, or queried. Source schema analysis below is not a runtime DB integrity claim.

Rollback references: active A commit above and B `853e73b…` are retained. Historical releases remain installed. Existing installer/rollback and `release_identity.verified_archive_release` verify archive hashes. Source recoverability is verified; a full deployed rollback drill and data restore are NOT yet verified. Retain v6 indefinitely until a separately approved cutover and restore drill succeed.

## Actual lifecycle and dependencies

| Stage | Source evidence and behavior |
|---|---|
| MAX ingress | `bot.py:webhook` sanitizes activation payloads, authenticates ingress, normalizes through `webhook_ingress.normalize_event`; stable event identity based on MAX mid/callback id, payload conflict detection |
| Persistence/queue | `webhook_ingress.IngressStore`: events, conflicts, metrics, metadata, failure history, business effects; durable claim/requeue, independent filesystem effect receipt |
| Attachments/intake | `bot._ingest_attachments` uses hashes/download and commit guards; `intake.py` owns draft assembly, MaxAPI, recipient mapping and delivery. Assembly and original message evidence are persisted in case directories |
| Access | `client_access.AccessStore`: additive ingress-DB schema versions 1/2; cryptographic 24-byte random invite, SHA-256 verifier, target identity, activation window, expiry, revocation, quota/premium modes, replay-safe activation, audit triggers; reservations consumed after durable SENT |
| Orchestration | `owner_workflow.process_case` calls `owner_test_e2e.process_automated`; branches through showcase, client admission, autonomous runtime and v6 quality closure. Cutoff/activation files determine eligibility |
| Context | `geo.py`, `weather.py`, `CROPCALC.py`, `knowledge_review.py`, crop profiles; context assembled before inference, freshness and missing data matter |
| A/B transport | `server_boundary.server_a/server_b`, network client/server, privacy, security, replay, route contracts, TLS and HMAC; durable remote jobs and attempts, route/catalog/release binding |
| Inference | `llm_execution.executor`, stage/contracts/prompts, provider protocol and OpenAI/Anthropic adapters; extraction and reasoning outputs saved independently; native SDK tests separated |
| Decision/validation | `artifact_contracts`, `diagnostic_policy`, v6 morphology/evidence/runtime/quality gate and `agronomy` assessment pipeline; structural validity plus evidence binding |
| PDF | `template/render.py`, `agronomy/render.py`, Jinja/WeasyPrint, report projections and photo selection; page validation exists and should be retained behind a v7 projection |
| Approval/delivery | `case_state`: immutable publication/approval revisions, delivery attempts, sending/sent/unknown evidence. `intake._send_file_when_ready` and delivery orchestration upload/send through MAX; ambiguous sends must reconcile rather than blindly repeat |
| Dashboard | FastAPI/Jinja; `dashboard.auth` Argon2, opaque sessions, CSRF; app actions delegate to services; filesystem-derived status and history; client access UI exists in deployed release |
| Maintenance | systemd, release archives, `backup_cases.py`, offhost backup and verify tooling; production install/config/financial authority still requires operator/developer procedures |

SQLite inventories are distributed: ingress tables plus access tables; B jobs/attempts/telemetry/tombstones; stage cost/authorization ledgers; dashboard audit. Filesystem markers and JSON artifacts carry additional canonical-looking state. These are separately guarded stores, not one transaction across a case.

Dependencies worth retaining: Python, FastAPI/Starlette/Uvicorn, httpx, Pydantic, SQLite, Jinja2, Pillow, WeasyPrint/pypdf, Argon2, PyYAML. Full existing requirements also include local audio/ML dependencies (faster-whisper, ctranslate2, onnxruntime, numpy); they are unnecessary for the first photo/text v7 slice. Do not install the whole legacy dependency set just to run the new durable core. No new dependency is needed for that core.

## Significant findings

| Finding / evidence | Cause and operational impact | v7 remedy | Risk / verification |
|---|---|---|---|
| Active release differs from old A checkout and local HEAD | Multiple release roots; auditing wrong tree omits access module and deployed behavior | Pin actual release, hash evidence, independent config identity | Config drift still possible; release inventory and read-only service checks |
| `dashboard.data.case_stage/workflow_stage_code` derive state from marker precedence; `case_state` validates many combinations | State spread across files, ledgers and workflows; partial commits require scans | One case row, transactional job/checkpoint/audit updates | Migration can misclassify legacy history; keep legacy read-only, only new cases in v7 |
| `owner_workflow.process_case` depends on owner test entrypoint, showcase/client/autonomous flags | Historical paths became runtime orchestration; small behavior changes cross modules | Explicit stage handlers and typed results | Loss of hidden safety gate; port each gate with regression evidence |
| A/B routes require TLS/HMAC/replay/release/catalog lifecycle | Network boundary carries extensive synchronization and recovery work | Local worker + external provider on A | Centralized resource contention; measured single-worker initial configuration |
| `v6/financial_runtime` binds provider/model/workspace and specific financial values | Authorization and provider policy mixed; Qwen substitution unsafe | Separate scoped authorization, reservation, usage, reconciliation tables | Underestimated thinking cost; conservative bound, UNKNOWN global stop, no calls in first slice |
| Six A environment overlays | Effective policy difficult to explain/reproduce | One v7 config manifest with safe public fields plus separate secrets | Wrong defaults; fail closed and test config validation |
| `refbook/sources.yaml` and review records empty; only corn/sunflower books | Reviewed knowledge coverage incomplete; winter wheat profile is not a verified reference book | Crop-tagged, versioned reviewed entries, simple deterministic retrieval | Plausible invented labels; never auto-label entries approved; human review gate |
| Multiple template/report/assessment projections | Useful legacy layouts but overlapping schemas make changes expensive | One v7 report contract and renderer facade | Lost details/overflow; Russian four-photo render and visual QA before delivery |
| B Anthropic socket failed while service active | Runtime inconsistency observed; cause not established | Separate v7 health status and leases; no dependency on B | Do not infer outage or fix v6; inspect separately if owner requests |
| Invite replay returns `code=None` by design (`AccessStore.issue`) | Verifier-only storage prevents recovering a lost one-time code; UI must distinguish lost response from failed issuance | Explicit one-time display, revoke/reissue recovery; preserve idempotent action IDs | No demonstrated issuance bug yet; test transactional issuance/activation/expiry/revocation |
| Privacy/manual release/financial checks rely on filesystem and external procedures | Operator autonomy incomplete even with existing Dashboard controls | Dashboard commands over application services with audit and typed failure categories | Privilege escalation; authenticated roles/CSRF, no shell endpoints |

These are architectural defects/risks supported by code or runtime observations, not a claim that v6 fails every case. Existing provider interfaces, durable ingress, immutable publication and safe UNKNOWN handling are strengths. Do not replace stable safeguards merely for consistency.

## Coverage and unresolved evidence

Existing tests cover ingress dedupe, state atomicity, boundary privacy/replay, backup, release identity, client access/e2e, native provider contracts, quality gates and one-page rendering. File presence is not a passed test result. v7's hermetic tests are recorded separately in EVALUATION.md. No historic customer cases were copied; no expert labels fabricated. Full deployed schema integrity, backup freshness, B profile source hashes, current route, provider account state, customer traffic health and live rollback remain unverified. A running service alone does not demonstrate successful end-to-end delivery.
