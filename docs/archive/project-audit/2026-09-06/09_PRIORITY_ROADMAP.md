# Priority roadmap

This is a sequencing plan only. It does not authorize implementation. Each item has an explicit Definition of Done so that work can be reviewed independently.

## Dependency overview

```mermaid
flowchart TD
    P01["P0.1 Durable authenticated ingress"] --> P02["P0.2 Canonical state/artifact model"]
    P02 --> P03["P0.3 Formal schemas"]
    P03 --> P04["P0.4 Hermetic regression baseline"]
    P04 --> P05["P0.5 Date correctness"]
    P03 --> P06["P0.6 LLM execution contract"]
    P03 --> P07["P0.7 Server A-B protocol"]
    P07 --> P08["P0.8 Privacy/legal gate"]
    P02 --> P11["P1.1 Atomic storage and locking"]
    P06 --> P12["P1.2 OpenAI adapter and eval"]
    P07 --> P13["P1.3 Server B staging"]
    P11 --> P14["P1.4 Durable workers"]
    P11 --> P15["P1.5 Reliable backups"]
```

## P0 — необходимо до дальнейшей миграции

### P0.1. Защитить и сделать durable ingress

- **Цель:** ни один принятый webhook event не теряется и не исполняется неавторизованным источником.
- **Зачем:** current route can accept spoofed input and acknowledges internal failure as success.
- **Затрагиваемые компоненты:** `bot.py`, reverse proxy, event persistence, MAX subscription/config.
- **Зависимости:** подтвердить официальные MAX signature/retry/event-ID semantics; доступ к proxy config.
- **Risk:** HIGH implementation risk because acknowledgement semantics affect duplicate delivery.
- **Definition of Done:** authenticated/verified request; size/schema limits; durable inbox commit before 2xx; stable event idempotency key; retryable failures return correct status; duplicate/text/audio/callback and disk-failure tests pass; redacted logging.

### P0.2. Описать каноническую state machine и artifact revision

- **Цель:** заменить неявную трактовку marker combinations единым versioned contract.
- **Зачем:** crash/retry/approval/host handoff нельзя безопасно решать без authoritative state.
- **Затрагиваемые компоненты:** intake, delivery, dashboard, build/render, outcome, backup, outbound.
- **Зависимости:** P0.1 event identity; inventory in this audit.
- **Risk:** HIGH; incorrect transition migration could strand existing cases.
- **Definition of Done:** documented states/transitions/invariants; typed job/case record with monotonic revision; legacy marker mapping; impossible-state detector; artifact manifest with hashes; explicit owner/lease/attempt; migration/rollback test over sanitized copies of all current shapes.

### P0.3. Formalize every pipeline contract

- **Цель:** structural validation at each input/output boundary.
- **Зачем:** text contracts and direct dict indexing make automation/provider changes unsafe.
- **Затрагиваемые компоненты:** extraction, reasoning, screening, geo, weather, cropcalc, score, outbound, outcome, final Case.
- **Зависимости:** P0.2 revision/version policy.
- **Risk:** MEDIUM/HIGH due legacy artifact incompatibilities.
- **Definition of Done:** versioned Pydantic/JSON Schemas; `extra` and nullability policies; semantic checkers remain; invalid fixtures produce actionable errors; generated schema docs; compatibility/migration tests for current case artifacts.

### P0.4. Establish one hermetic regression gate

- **Цель:** every change runs the same safe suite without touching real `cases/`.
- **Зачем:** existing high-value checks are optional and inconsistently isolated.
- **Затрагиваемые компоненты:** all `CHECK_*.py`, fixtures, renderer, CI.
- **Зависимости:** initial schemas from P0.3 can proceed incrementally.
- **Risk:** MEDIUM; visual/native tests can be flaky across OS.
- **Definition of Done:** one command from clean clone; disposable storage enforced; no git/cases mutation; fast/unit/integration/render groups; CI required; machine-readable report and coverage; current fixtures pass.

### P0.5. Unify resolved survey date

- **Цель:** weather, applicability, vegetation/harvest and final report use one resolved date.
- **Зачем:** current EXIF mismatch can produce internally inconsistent recommendations.
- **Затрагиваемые компоненты:** `geo.py`, `weather.py`, `CROPCALC.py`, `SCORE.py`, `build_case.py`, schemas/fixtures.
- **Зависимости:** P0.3 typed timing artifact, P0.4 regression gate.
- **Risk:** HIGH domain risk; historical outputs may change.
- **Definition of Done:** single documented source-resolution rule; claimed/resolved dates both preserved; all computations consume resolved value; expert-approved mismatch fixtures; before/after impact report for existing sanitized cases.

### P0.6. Define provider-neutral LLM execution contract

- **Цель:** make extraction/reasoning/translation/screening callable and auditable independent of provider.
- **Зачем:** OpenAI integration cannot safely start from manual filesystem editing.
- **Затрагиваемые компоненты:** prompts, new executor boundary, job metadata, artifact store, validators.
- **Зависимости:** P0.2 job identity; P0.3 schemas; P0.4 tests.
- **Risk:** HIGH; formalization can change hidden interactive behavior.
- **Definition of Done:** `LLMRequest`/`Attempt`/`Result` contracts; prompt IDs+hashes; ordered image/input manifest; provider/model/parameters/usage/latency recorded; timeout/retry/refusal/truncation states; human correction represented as a new revision; no provider types in domain code.

### P0.7. Specify Server A ↔ Server B protocol before provisioning

- **Цель:** turn outbound concept into an interoperable, replay-safe design.
- **Зачем:** current builder cannot send or receive anything and local state cannot move safely.
- **Затрагиваемые компоненты:** outbound, state machine, schemas, transport, deployment, observability.
- **Зависимости:** P0.2, P0.3; security/legal constraints from P0.8.
- **Risk:** HIGH security/privacy/distributed-systems risk.
- **Definition of Done:** approved protocol spec for auth/encryption, request/result schemas, idempotency, acknowledgements, retries/dead-letter, checksums/signatures, cancellation/replay, retention/deletion, version negotiation and correlation; threat model and failure matrix reviewed.

### P0.8. Make outbound privacy and legal decision explicit

- **Цель:** prevent data transfer unless a verifiable privacy policy is satisfied.
- **Зачем:** EXIF/face controls are not enforced at outbound runtime; cross-border/provider permission is unknown.
- **Затрагиваемые компоненты:** outbound, image processing, review UI/state, logs, backups, retention.
- **Зависимости:** owner/legal decision; P0.3/P0.7.
- **Risk:** CRITICAL if rushed; can leak personal/location data.
- **Definition of Done:** approved data classification/DPIA-like record; fail-closed EXIF recheck/re-encode; explicit face/privacy approval bound to artifact hashes; minimized bundle manifest; retention/delete policy; adversarial PII tests; legal destination/provider decision recorded.

## P1 — желательно до масштабирования

### P1.1. Atomic storage and concurrency control

- **Цель:** safe operation under crashes and more than one process.
- **Зачем:** direct writes and process-local locks are insufficient.
- **Затрагиваемые компоненты:** all artifact/marker writers, case ID/token allocation, geo cache.
- **Зависимости:** P0.2 state model, P0.4 tests.
- **Risk:** HIGH migration risk for live filesystem state.
- **Definition of Done:** atomic publish or DB transaction for every state transition; unique IDs; optimistic revision checks; declared single-/multi-writer policy; corruption quarantine; crash/concurrency tests pass.

### P1.2. Build OpenAI adapter and evaluate against baseline

- **Цель:** add OpenAI without embedding provider logic in domain modules.
- **Зачем:** target migration requires measured quality parity, not prompt copy/paste.
- **Затрагиваемые компоненты:** LLM executor adapters, config/secrets, eval harness, schemas.
- **Зависимости:** P0.3, P0.4, P0.6, P0.8.
- **Risk:** HIGH quality/cost/privacy risk.
- **Definition of Done:** adapter passes structured-output and multimodal contract tests; bounded retry/rate-limit behavior; sanitized gold evaluation meets owner-approved thresholds; cost/latency reported; manual fallback/rollback proven; no OpenAI object crosses adapter boundary.

### P1.3. Implement Server B in staging

- **Цель:** execute one non-production job end-to-end across two hosts.
- **Зачем:** validate protocol, packaging, deployment and recovery before real cases.
- **Затрагиваемые компоненты:** sender, receiver/worker, artifact storage, result ingestion, auth, monitoring.
- **Зависимости:** P0.7/P0.8, P1.1; optionally P1.2.
- **Risk:** HIGH.
- **Definition of Done:** duplicate/replay/tamper/network-partition tests; exact result correlation; no raw identity on B; bounded retention/deletion verified; full trace visible on A; rollback does not lose case.

### P1.4. Introduce durable workers/queue

- **Цель:** remove slow downloads/media/analysis/delivery from fragile request and in-process loops.
- **Зачем:** webhook timeout and process restart currently threaten liveness/duplicates.
- **Затрагиваемые компоненты:** bot, media preprocessing, LLM jobs, delivery, housekeeping.
- **Зависимости:** P0.1/P0.2, P1.1 storage choice.
- **Risk:** HIGH; queue semantics can introduce duplicate execution.
- **Definition of Done:** durable jobs with leases, attempts, retry classes, jitter, dead-letter/quarantine and idempotent handlers; webhook ack decoupled; kill/restart/load tests pass.

### P1.5. Make backups consistent and restorable

- **Цель:** prove recovery from an immutable consistent backup.
- **Зачем:** live-tree and concurrent staging races undermine current guarantee.
- **Затрагиваемые компоненты:** backup/verify scripts, scheduler, storage, alerts.
- **Зависимости:** P1.1 atomic artifact revision; storage decision.
- **Risk:** MEDIUM/HIGH; retention changes can delete recovery points.
- **Definition of Done:** per-run unique staging + lock; snapshot isolation; atomic destination publish; remote restore/hash verification; encryption/access policy; protected retention; scheduled restore drill; measured RPO/RTO shown in dashboard/alerts.

### P1.6. Bind approval and delivery to exact artifact

- **Цель:** ensure only the reviewed PDF revision is sent once.
- **Зачем:** marker approval and lexicographic selection can diverge from reviewed output.
- **Затрагиваемые компоненты:** renderer manifest, review UI/callback, delivery, dashboard.
- **Зависимости:** P0.2 artifact revision; P1.1 atomic publish.
- **Risk:** MEDIUM/HIGH; delivery cutover must preserve in-flight cases.
- **Definition of Done:** approval record includes PDF hash/revision/reviewer/time; mutation invalidates approval; delivery uses exact path/hash; missing recipient/PDF becomes classified terminal state; ambiguous sends have reconciliation procedure/API where possible.

### P1.7. Observability and privacy-safe operations

- **Цель:** end-to-end visibility without logging case contents/secrets.
- **Зачем:** raw logs and marker age cannot support SLO or multi-server diagnosis.
- **Затрагиваемые компоненты:** bot, jobs, LLM adapters, delivery, backup, dashboard.
- **Зависимости:** P0.2 correlation/job identity.
- **Risk:** MEDIUM; telemetry can itself leak PII.
- **Definition of Done:** structured redacted logs; correlation across event/job/artifact/delivery; metrics for queue age/error/retry/latency/backup verification; external health checks; actionable alerts and retention/access policy; no raw body/header by default.

### P1.8. Reproducible and hardened deployment

- **Цель:** deploy identical supported builds on Server A/B.
- **Зачем:** current paths/users/native dependencies are machine-specific.
- **Затрагиваемые компоненты:** setup, dependencies, systemd, proxy, secrets, OS image/container/IaC.
- **Зависимости:** architecture choice for P1.1/P1.4; P0.7.
- **Risk:** MEDIUM/HIGH operational cutover risk.
- **Definition of Done:** supported platform matrix; hashed dependency lock; parameterized paths/users; startup config validation; secret injection; service hardening/resource limits; versioned proxy/health config; immutable build identifier; clean-machine staging deploy passes.

### P1.9. Authenticate dashboard and close reserved-path gaps

- **Цель:** protect case media even after network misconfiguration.
- **Зачем:** app currently has no auth and guessed `_` service directories may be routable.
- **Затрагиваемые components:** dashboard app, proxy/auth, audit logging, thumbnail retention.
- **Зависимости:** deployment/security policy.
- **Risk:** MEDIUM.
- **Definition of Done:** authenticated authorized access; all reserved dirs denied by one validator; access log is privacy-safe; thumbnails expire with sources; exposure tests pass.

## P2 — архитектурное улучшение

### P2.1. Split `intake.py` and other concentration points

- **Цель:** isolate transport, storage, media, workflow, delivery, outcome and alert responsibilities.
- **Зачем:** god module increases change blast radius.
- **Затрагиваемые компоненты:** `intake.py`, `bot.py`, `backup_cases.py`, `outbound.py`, dashboard imports.
- **Зависимости:** P0.4 tests, P0.2 interfaces, P1.1.
- **Risk:** MEDIUM.
- **Definition of Done:** acyclic module boundaries; dependency direction documented; behavior/regression artifacts unchanged; private cross-module helper use removed.

### P2.2. Adopt durable metadata DB and artifact store

- **Цель:** separate transactional metadata from immutable large artifacts.
- **Зачем:** filesystem markers cannot scale or coordinate hosts.
- **Затрагиваемые компоненты:** repository layer, workers, dashboard, backup, multi-server.
- **Зависимости:** P0.2, P1.1, deployment decision.
- **Risk:** HIGH data migration risk.
- **Definition of Done:** DB schema/migrations/backups; object checksums/versioning; legacy import reconciliation; no direct marker writes outside compatibility layer; rollback and restore proven.

### P2.3. Version prompts, refbooks and calculations as release assets

- **Цель:** reproduce why a historical report was produced.
- **Зачем:** prompt/model/refbook versions are missing or self-reported.
- **Затрагиваемые components:** prompt registry, `refbook/`, CROPCALC/SCORE, case metadata.
- **Зависимости:** P0.3/P0.6.
- **Risk:** MEDIUM.
- **Definition of Done:** immutable IDs/hashes; `refbook/VERSION`; calculation version in outputs; compatibility policy; historical case manifest can resolve every dependency.

### P2.4. Build continuous provider evaluation and controlled fallback

- **Цель:** compare providers/models and change them safely.
- **Зачем:** portability should be measured, not assumed.
- **Затрагиваемые components:** eval harness, executor policy, review dashboard, cost/quality metrics.
- **Зависимости:** P1.2 and sufficient labeled cases.
- **Risk:** MEDIUM/HIGH; automatic fallback can mix provenance.
- **Definition of Done:** scheduled sanitized eval; drift thresholds; provider/model per attempt; fallback is explicit policy with audit trail; no silent result promotion.

### P2.5. Normalize external dependency policy

- **Цель:** consistent timeout/retry/cache/license behavior.
- **Зачем:** MAX/Open-Meteo/SSH/model download handle failures differently.
- **Затрагиваемые components:** HTTP clients, weather/geo, speech model, backup transport.
- **Зависимости:** worker/observability foundations.
- **Risk:** MEDIUM.
- **Definition of Done:** documented per-operation idempotency and retry class; bounded timeout/jitter/circuit state; versioned weather/climate cache; rate/license attribution monitored.

## P3 — cleanup

### P3.1. Consolidate documentation and archive history

- **Цель:** make current docs authoritative and history clearly historical.
- **Зачем:** untracked/stale task narratives contradict code.
- **Затрагиваемые components:** README/current architecture/runbook/ADRs/task docs.
- **Зависимости:** completed architectural decisions.
- **Risk:** LOW; accidental loss of incident knowledge.
- **Definition of Done:** tracked current docs with owner/review date; ADR archive; stale claims corrected; referenced paths checked in CI; historical files retained under explicit archive label.

### P3.2. Standardize test/package tooling

- **Цель:** conventional discoverability and local developer workflow.
- **Зачем:** uppercase standalone checks are easy to skip.
- **Затрагиваемые components:** check scripts, `pyproject.toml`, lint/type/coverage config.
- **Зависимости:** P0.4.
- **Risk:** LOW/MEDIUM.
- **Definition of Done:** standard test discovery/markers; one environment command; old checks wrapped with parity; contribution instructions.

### P3.3. Remove config and implementation drift

- **Цель:** single typed configuration system.
- **Зачем:** bot/dashboard/backup have asymmetric path and CA behavior.
- **Затрагиваемые components:** bot config, dashboard config, backup notify, environment validation.
- **Зависимости:** P1.8.
- **Risk:** MEDIUM due deployment compatibility.
- **Definition of Done:** typed startup config; no silent defaults for critical paths; same CA/cases/endpoint source where appropriate; environment report excludes secrets.

### P3.4. Resolve minor contract/code hygiene issues

- **Цель:** eliminate known ambiguity/noise after critical work.
- **Зачем:** small inconsistencies accumulate maintenance cost.
- **Затрагиваемые components:** client-note bounds, template version parsing, Pydantic default factories, circular backup utility, cache cleanup, orphan crawler classification.
- **Зависимости:** corresponding regression tests.
- **Risk:** LOW.
- **Definition of Done:** each item has a focused test; invalid versions fail clearly; cycle removed; unused/unowned code archived or adopted; behavior changes documented.

## Suggested execution order

1. P0.1–P0.4 establish safety, state truth and a regression net.
2. P0.5 closes an existing domain-correctness issue before comparing model outputs.
3. P0.6 and P0.7 proceed in parallel conceptually but share the same job/schema/revision foundation.
4. P0.8 gates any real external/server/provider data transfer.
5. P1.1, P1.4 and P1.5 make execution durable; P1.6 protects customer delivery.
6. P1.2 evaluates OpenAI; P1.3 validates Server B. These remain separate acceptance decisions.
7. P1.7–P1.9 make scaling operable and secure.
8. P2/P3 follow only after critical behavior is protected.

## Program-level completion criteria

The project is ready for a controlled provider/server migration when all of the following are true:

- accepted webhook events are authenticated, durable and replay-safe;
- every case has one authoritative state and artifact revision;
- every stage validates a versioned schema and records provenance;
- current behavior is protected by a hermetic CI suite;
- the EXIF-resolved date produces consistent calculations/reporting;
- LLM execution is provider-neutral and OpenAI meets measured quality thresholds;
- Server B protocol passes duplicate, partition, tamper and privacy tests;
- outbound bundles are fail-closed and legally approved;
- approval identifies an exact PDF and delivery recovery is documented/tested;
- a remote backup restore drill proves the stated RPO/RTO;
- operators can trace one case end-to-end without opening raw PII logs.
