# AGROSCAN 7.0 architecture

Status: approved-for-offline-engineering design; production NO-GO. Source baseline: 1464c6c. No permission to spend or deploy is encoded here.

## Boundaries and data flow

```text
MAX adapter -> authenticated intake/access -> canonical cases + durable jobs
                                               |
                    context + reviewed knowledge -> observation provider
                                               -> reasoning provider
                                               -> evidence validation
                                               -> PDF -> approval -> delivery outbox -> MAX receipt
Operator Dashboard -> application commands ---->| audit + attempts + costs
```

One Python application, one dedicated SQLite WAL database, one worker initially and one FastAPI web process on Server A. No B dependency, broker, vector DB or provider SDK required for core. Use httpx for a small future Qwen HTTP adapter. systemd owns processes. New `/opt/agroscan-v7`, `/var/lib/agroscan-v7`, `/etc/agroscan-v7`, loopback port 8077 (must check availability before installation). Never use legacy env names/default storage/credentials. Start only manually in isolated local development now.

Module contracts: intake accepts normalized immutable event identity/content hash; store returns durable case/job IDs. Worker claims fenced leases, invokes a stage handler, then commits immutable output plus next job in one transaction. Provider accepts model/config version, sanitized text and approved image bytes; returns status, request ID, raw structured content, usage and elapsed time. Evidence validation accepts observations and hypotheses separately; reasoning references observation IDs, never overwrites extraction. Renderer accepts only a validated report projection. Delivery accepts an approved immutable report digest and recipient binding. Dashboard invokes these services, never shell commands or raw SQL.

## Canonical storage

`cases` unique ingress identity, payload hash, explicit current stage, created/updated time. `jobs` unique case/stage, state, availability, lease token/deadline, bounded attempt count. `attempts` append-only starts and terminal outcome, immutable result JSON, config/prompt/model/version provenance in result. `audit` immutable transition events. First implemented schema has only this core and strict application_id/user_version; unrelated SQLite files are refused. Additional migrations add `access_grants`, `access_redemptions`, `budget_authorizations`, `reservations`, `usage`, `reports`, `approvals`, `delivery_outbox`. Each must land with tests, not unused speculative tables.

Artifacts stored privately by case ID and digest, published by atomic rename before metadata reference. Orphan files may be swept after grace period; never infer state from file existence. Historical completed case artifacts are immutable; reprocessing creates a new revision/case linkage. SQLite online backup API captures committed WAL contents; restore into a fresh destination, validate application/schema identity, integrity and foreign keys, then inspect pending attempts before any external action.

## State and recovery contract

READY -> OBSERVING -> REASONING -> VALIDATING -> RENDERING -> AWAITING_APPROVAL -> DELIVERING -> SENT. NORMALIZATION is an intake transaction before READY. CANCELLED/FAILED/BLOCKED are explicit terminal/held outcomes. Job states READY/RUNNING/DONE/FAILED/UNKNOWN represent scheduling; they are not a competing case state. RETRY_WAIT uses READY with a future availability time. UNKNOWN_PROVIDER_OUTCOME and UNKNOWN_DELIVERY_OUTCOME require reconciliation.

| Transition | Preconditions / atomic effect | Deadline/retry/recovery/operator |
|---|---|---|
| Intake -> READY | unique scoped event key, canonical payload hash; case + first job + audit commit together | conflict fails, identical replay returns existing ID |
| Claim -> stage | job eligible, attempt limit, no competing lease; new attempt + fenced random lease + case state | configurable lease; offline default 60s; live stage must have explicit call timeout and longer lease |
| Complete -> next | unexpired matching lease; validate output first; immutable attempt result + job done + next job + case transition + audit | stale worker rejected; checkpoint survives process death |
| Safe failure -> RETRY_WAIT | known no external side effect; terminal attempt recorded | capped attempts with bounded backoff; exhausted -> FAILED |
| Lease expiry, local stage | fence old worker, record interrupted attempt | retry within cap |
| Lease expiry, external stage | durable dispatch intent exists or cannot prove absence | UNKNOWN; no automatic retry; preserve financial exposure |
| Approval -> DELIVERING | current report digest, authorized operator, delivery enabled | atomic outbox creation; one logical delivery per revision |
| Delivery -> SENT | validated provider receipt and recipient binding | timeout/crash -> UNKNOWN; no repeat until reconciled |
| Cancel | no dispatched external operation unresolved | audit; cannot erase cost exposure or delivered history |

Every state update validates expected prior state. Claims serialize with BEGIN IMMEDIATE; lease token fences completion even if same worker name returns. Shutdown stops claims; unfinished calls remain protected by durable intent. Watchdog surfaces expired leases and old pending/approval cases. Human approval time is separately measured; the 12-minute target cannot promise bounded human response.

## Provider, quality and accounting

Model defaults to `qwen4-max`, never preview. Two versioned prompts outside code: visual observations and evidence-linked reasoning. JSON-object mode plus strict local schema/semantic validation; prohibit tools and administrative effects. Four distinct photographs, decoded and resized with Pillow, metadata removed, size/pixel caps; no arbitrary remote image fetching by provider. Raw client identity never enters diagnostic prompt. Context/retrieval entries are untrusted evidence, not instructions. Missing weather/reference data explicitly marked UNKNOWN.

Live invocation is absent from the first slice. A future adapter must require scoped owner authorization, verified region/privacy/config/pricing, atomic reservation covering all billed tokens (including thinking), daily/global/environment caps, max concurrency and no unresolved UNKNOWN. USD 10 is a planning ceiling, not an authorization. Money uses integer micro-USD. Reservation, reported usage and invoice reconciliation stay distinct. No success without usage; discrepancy blocks. HTTP retries default zero; a timeout after dispatch is UNKNOWN even if no response arrives. An UNKNOWN call cannot silently become a retry. Reconciliation stores actor/evidence and retains original attempt. No exactly-once external API claim.

Only reviewed reference items selected by crop/symptom/stage/context, with source version and locator. Unsupported chemical rates/labels prohibited; local validation requires current jurisdiction-specific registration evidence. Expert evaluation gate remains independent of software correctness. PDF reuse decision: adapt existing Jinja/WeasyPrint behind a new projection, test four-photo first block, Russian typography, page count, overflow and evidence references before publication.

## Security, operations and ADRs

Reuse reviewed Argon2/session/CSRF patterns; roles operator/admin, deny default. Token invites secure random, hash-only, identity-bound, transactional activation/revocation and usage reservation. One-time secret display; lost code requires revoke/reissue. Audit stores actor and opaque IDs, never token/payload/body. Files/DB 0600 and private parent 0700; no implicit production path. Logs whitelist event IDs/categories; provider exceptions must not leak URLs/headers/content. Retention/deletion policy and Alibaba scope approval required before customer data tests.

ADR-01: modular monolith reduces A/B recovery surface; resource contention accepted, concurrency initially one pending load testing.
ADR-02: SQLite/WAL sufficient provisionally, transaction contention measured before increasing workers; no unmeasured scale claim.
ADR-03: keep knowledge/prompts/schema versions separate; no vector infrastructure until retrieval evidence demands it.
ADR-04: preserve UNKNOWN rather than repeat ambiguous external calls; slower manual reconciliation buys bounded liability.
ADR-05: start from verified deployed source, leave dirty local work untouched; legacy modules are not imported by the new core.
ADR-06: deliver first vertical durable offline slice before provider/network/UI integration; each later slice has its own gate and tests.

## Milestone 2 implemented refinement (supersedes first-slice descriptions)

The implemented path is RECEIVED -> NORMALIZING -> OBSERVING -> REASONING -> VALIDATING -> RENDERING (pending, not claimed by inference runner). It does not skip normalization, enter approval without a PDF, or include MAX delivery. `pipeline.Pipeline` replaces generic handlers for inference. `provider` owns wire contracts and only accepts mocked transport; `images` owns decoding/sanitization; `contracts` owns strict domain validation; `budget` uses the store's same SQLite transaction for settlement and checkpoints. No B/network service is required.

Schema v2 adds immutable synthetic budget authority, dispatch reservations and settlements, a tracked-dispatch marker on jobs, and immutable case-source trigger. The immutable outcomes table is separate from attempt starts. Existing v1 jobs retain conservative uncertainty; newly tracked jobs without dispatch intent can safely retry on lease expiry. Public generic completion refuses inference stages. Strict schemas and request/attempt/usage bindings are checked again at the atomic commit boundary. Whole attempt histories are preserved on failure.

The current bounded offline slice stores inline images in the private DB rather than the future external artifact layout. Four sanitized photos and their original/sanitized digests persist. Later migration to separate files must preserve these identities. Only httpx/Pillow are additional dependencies of the stdlib M1 core; both already exist in the legacy stack. No web server/framework is needed to exercise the inference pipeline.

Synthetic authority never removes live HOLD. Reservations, estimates, usage-valued reported cost and unknown exposure are distinct; invoice-reconciled cost remains null. No live spending approval or live HTTP transport exists. No automatic retries after a call's durable dispatch intent. All remaining production gates are in RELEASE_READINESS.md. Detailed contracts and tradeoffs: PROVIDER_AND_SCHEMAS.md and MILESTONE_2.md.

## Milestone 3 implementation (current; supersedes earlier future descriptions)

Schema 3 completes the local path: RECEIVED → NORMALIZING → OBSERVING → REASONING → VALIDATING → RENDERING → AWAITING_APPROVAL → DELIVERING → SENT. REJECTED allows a new render revision; UNKNOWN_DELIVERY_OUTCOME requires positive receipt reconciliation. Generic completion now also refuses RENDERING. `report.run_once` is the only renderer publication path, with strict evidence/photo bindings and page/image checks again at fenced commit.

Schema 3 adds access grants, immutable admissions/ingress, immutable PDF reports and decisions, an outbox, immutable delivery attempts/outcomes, audited administrative actions, offline controls and worker heartbeat. PDFs are BLOBs inside SQLite, not separately renamed files: report bytes, digest, immutable attempt output and approval state commit atomically. This makes the online application backup self-contained for evidence and artifacts. Fake external delivery storage remains separate. Original/sanitized photo identities and inference provenance remain immutable. Latest successful render checkpoint selects the newest attempt, retaining old revisions.

Approval inserts the outbox transactionally but need not wait for delivery HOLD removal. Dispatch checks HOLD, current approval and access again; expiry/revocation prevents new sends. Receipt completion is fenced and binds recipient plus PDF digest. The mock transport is intentionally non-idempotent, so duplicate prevention is exercised at the outbox boundary. UNKNOWN never auto-resends; a proof-backed reconciliation adds history without changing old outcomes. A live provider's absent receipt cannot prove non-delivery.

The dedicated renderer reuses only two bundled IBM Plex font assets and the installed WeasyPrint library, not v6 Python/Jinja modules. It fetches only those fonts and validated inline JPEGs. Fixed readable type, a single A4 page and embedded-photo counts are publication requirements; overflow blocks instead of silently truncating. Case/crop, visible observations, ordered supported hypotheses, allowlisted practical actions, uncertainty and source references are projected from validated immutable evidence. No arbitrary treatment text is introduced.

The local console uses existing FastAPI/Uvicorn with a static framework-free page, role-bound bearer tokens, JSON-only mutations, same-origin checks, no cookie ambient authority, output escaping/textContent, no-store responses and administrative audit. This supersedes the proposed session/Argon2 design for this offline slice; production identity/rotation/TLS/rate limiting remain gates. One mock worker thread and SQLite run entirely on Server A-compatible local infrastructure. Rendering claims use a longer 120s lease; delivery uses 60s, both bounded and fenced. No process supervision is installed.

Runtime Qwen/MAX remain mock-only. `probe.py` alone contains a future explicit one-shot live path with separate pinned private authorization, exclusive ledger and UNKNOWN-before-network semantics. It is outside the worker/Dashboard and cannot change financial HOLD. Configuration checks are safe; execution has not been performed. See MILESTONE_3.md, MAX_ADAPTER.md, LIVE_QWEN_PROBE.md and RELEASE_READINESS.md for exact implemented scope and unresolved gates.

## Milestone 4 refinement

Schema remains 3; no new services/dependencies. Shared integer token costing now includes documented ten-token output allowance in the reserved bound/config hash, while request limits remain unchanged. DISCREPANCY exposure uses max(reserved, usage-valued actual); it is not confirmed billing. Existing grants intentionally mismatch changed configuration; no silent scope expansion.

Offline evaluation reuses Pipeline and contracts, isolates synthetic reference facts from expert labels, and supports matched recorded baselines without network. Maintenance reuses SQLite backup, stages restored copies under both holds before publication, and compares charge evidence read-only. A worker disk-low preflight and resilient heartbeat failure path handle storage pressure conservatively. These are local operations, not deployed monitoring. Full evidence and remaining integration gaps: MILESTONE_4.md.

## Milestone 5 preparation

Case schema stays 3; runtime remains mock-only. Probe uses separately versioned prompt/facts/schema and exportable exact synthetic payload. Its v2 single-use authorization is persisted alongside immutable request/attempt and append-only outcome; standalone probe ledger schema 2 has no production migration. Typed provider results now preserve safe HTTP/model/identity/reasoning metadata and hashes without arbitrary error text. Read-only probe billing comparison cannot mutate uncertainty or grant authority. These are offline preparations, not evidence of real provider connectivity or account billing. See MILESTONE_5.md and QWEN_LIVE_PREFLIGHT.md.
