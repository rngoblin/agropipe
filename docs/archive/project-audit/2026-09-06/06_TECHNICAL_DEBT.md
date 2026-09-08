# Technical debt and fragile areas

Оценка severity учитывает потенциальное влияние, вероятность и обнаруживаемость. Для внешних условий последствия сформулированы условно; например, exploit webhook зависит от его реальной сетевой доступности, которая в репозитории не проверяется.

## CRITICAL

### C-01. Неаутентифицированный webhook ingress

- **Issue:** приложение принимает и исполняет любой похожий JSON без проверки origin, signature, proxy-secret или replay ID.
- **Evidence:** `bot.py:606-624`; публичный default URL в `subscribe.py:21-37`; reverse-proxy config отсутствует.
- **Consequence:** если endpoint доступен извне без внешней защиты, посторонний может создавать/изменять draft state, инициировать MAX-ответы и нагрузку. Повтор одного legitimate event также не дедуплицируется.
- **Recommended direction:** формально определить MAX verification mechanism; enforce auth at app/proxy boundary; store provider event ID in durable inbox; reject/replay safely. Если MAX не поддерживает signature, использовать непредсказуемый path/shared proxy secret + allowlisting там, где применимо.

### C-02. Success acknowledgement после необработанной внутренней ошибки

- **Issue:** handler catches all exceptions and always returns `{"ok": true}`.
- **Evidence:** `bot.py:614-624`.
- **Consequence:** transient storage/parser/MAX failures могут потерять пользовательское событие без provider retry; raw log не является replay queue.
- **Recommended direction:** persist event atomically before acknowledgement, return retryable status until durable acceptance, then process asynchronously with idempotency.

### C-03. Отсутствует реальный Server B pipeline

- **Issue:** outbound subsystem builds a local dict/list of paths only.
- **Evidence:** `outbound.py:375-409`; no sender/receiver/API/queue/deploy/result-handler in repository.
- **Consequence:** multi-server migration is blocked; manual copying has no auth, idempotency, correlation, schema or recovery guarantee.
- **Recommended direction:** design versioned request/result protocol and state machine first; implement authenticated encrypted transfer, worker, result validation, dedupe and audit trail.

### C-04. Outbound image privacy is not enforced at the trust boundary

- **Issue:** photos are listed without runtime EXIF validation; face check is explicitly nonblocking.
- **Evidence:** `outbound.py:311-319,366-409`. Existing `CHECK_photo_exif.py` is a manually run regression, not a send gate.
- **Consequence:** a newly added/unprocessed photo may carry exact GPS/device/time metadata or a face to another server/provider despite documentation claiming minimized inputs.
- **Recommended direction:** make outbound packaging copy into a quarantined immutable bundle, strip/re-read metadata there, require explicit face/privacy approval, and fail closed before transport.

### C-05. No canonical transactional state for a case

- **Issue:** workflow is inferred from loosely related local files and marker precedence; writes are mostly non-atomic.
- **Evidence:** `intake.py:317-365,697-720,1386-1512`; `dashboard/data.py:82-108`; direct writes throughout.
- **Consequence:** crash/concurrent writer can create impossible combinations, truncated JSON, duplicate case IDs, stale approval or artifact-mixing. There is no authoritative recovery decision.
- **Recommended direction:** introduce a versioned case/job record with explicit transitions and optimistic version/idempotency checks; make artifact publication atomic and content-addressed.

## HIGH

### H-01. LLM execution layer is absent

- **Issue:** two core stages depend on manual interactive assistant operation.
- **Evidence:** prompts and RUNBOOK; no LLM imports/dependencies/functions.
- **Consequence:** no reproducible input envelope, model provenance, SLA, timeout, retry, cost or automated fallback; OpenAI migration is net-new engineering.
- **Recommended direction:** provider-neutral executor + adapters + immutable attempts + schema/domain validation + review policy.

### H-02. Intermediate contracts are prose, not formal schemas

- **Issue:** extraction/reasoning/screening and most deterministic artifacts are dicts checked selectively.
- **Evidence:** `EXTRACTION_2.0.md`, `REASONING_2.0.md`, `CHECK_*.py`; only `template/case_schema.py` is comprehensive.
- **Consequence:** malformed nesting/types/extras may crash via direct indexing or be accepted until late merge/render.
- **Recommended direction:** versioned Pydantic/JSON Schema at every boundary; retain semantic checkers for cross-field rules.

### H-03. Resolved-date divergence in crop calculations

- **Issue:** vegetation window uses claimed extraction date while weather/score/final report prefer resolved EXIF date.
- **Evidence:** `CROPCALC.py:390-433`; compare `weather.py:154-179`, `reasoning/SCORE.py:113-163`, `build_case.py:343-366`.
- **Consequence:** GDD, applicability and harvest-window narrative may refer to different dates for the same case.
- **Recommended direction:** create one typed resolved timing artifact and require every downstream calculation to consume it; add EXIF-mismatch regression.

### H-04. Process-local locks protect shared disk state

- **Issue:** `_user_locks` and `_id_lock` do not coordinate workers/processes/hosts.
- **Evidence:** `intake.py:317-322,697-704`.
- **Consequence:** multiple uvicorn workers or blue/green instances can race draft counters, hashes, case IDs and delivery.
- **Recommended direction:** explicitly enforce single-writer until durable storage exists; then use DB transactions/leases or robust filesystem lock on a single host.

### H-05. Backup snapshot and staging races

- **Issue:** archive and manifest traverse live tree separately; all invocations share/deletes `_staging`; no lock.
- **Evidence:** `backup_cases.py:194-210,338-378`; both scheduled and post-SENT invocations are expected.
- **Consequence:** valid activity can yield manifest mismatch, failed backup or cross-run staging damage; same-second filenames can collide.
- **Recommended direction:** one backup mutex, per-run unique temp directory, immutable source snapshot/filesystem snapshot, atomic destination publish.

### H-06. Remote backup is not actually restore-verified during normal run

- **Issue:** rsync destination success validates local mirror, not remote archive.
- **Evidence:** `backup_cases.py:364-369`; remote pull exists only in separate/manual verification path.
- **Consequence:** permissions/storage/remote corruption can remain undetected; docs overstate guarantee.
- **Recommended direction:** verify remote manifest/size/hash through remote command or scheduled pull-and-restore drill; alert on last verified restore, not last rsync only.

### H-07. Approval is not bound to the approved artifact

- **Issue:** `APPROVED` is a timestamp marker; delivery chooses first lexicographic matching PDF.
- **Evidence:** `intake.py:801-816,1432-1445`; `dashboard/data.py:57-64`.
- **Consequence:** rerender after approval or duplicate current files can cause delivery of an unreviewed/wrong PDF.
- **Recommended direction:** approval record includes artifact content hash, renderer/schema/prompt versions, reviewer and time; delivery requires exact hash.

### H-08. Render publication can be partial

- **Issue:** full HTML/PDF is written and analysis marker removed before list render and one-page assertion.
- **Evidence:** `template/render.py:406-408,637-652`.
- **Consequence:** dashboard may report «built» while list is missing/invalid; rerender failure can leave mixed versions.
- **Recommended direction:** render all outputs into unique staging, validate both, then atomically publish a manifest/revision.

### H-09. Missing-PDF/recipient delivery errors never exhaust

- **Issue:** these branches only log and update process-memory backoff.
- **Evidence:** `intake.py:1432-1442`.
- **Consequence:** permanently broken approved case loops forever without persistent `STUCK` state or guaranteed owner alert.
- **Recommended direction:** count all non-progress states durably, classify retryable/permanent, quarantine and alert with remediation.

### H-10. Raw PII logging and indefinite retention

- **Issue:** webhook headers/body, case media/GPS and outputs persist locally/backups without application retention policy.
- **Evidence:** `bot.py:100-102,608-610`; `photo_exif.json`; `.gitignore` confirms cases are sensitive; backup keeps full live tree snapshots.
- **Consequence:** larger breach/insider exposure and unclear compliance obligations; signed attachment URLs or auth headers may enter logs.
- **Recommended direction:** structured redacted logs, least-retention data policy, access controls/encryption, delete workflow and audit log.

### H-11. No mandatory automated test gate

- **Issue:** tests are standalone scripts, not discoverable suite/CI.
- **Evidence:** many `CHECK_*.py`; no `.github/`, CI config, pytest/unittest runner.
- **Consequence:** known guards can be skipped; integration and concurrency regressions reach production.
- **Recommended direction:** wrap current fixtures/checkers in one hermetic runner, enforce in CI, publish artifacts/coverage.

### H-12. Webhook performs slow work before acknowledgement

- **Issue:** attachment downloads occur inline; callback path assembles/copies/converts media before response.
- **Evidence:** `bot.py:219-280,330,493`; `intake.py:697-741`; ffmpeg at `intake.py:594`.
- **Consequence:** provider timeout/redelivery can duplicate non-photo data or create ambiguous state.
- **Recommended direction:** durable enqueue immediately; asynchronous worker with event dedupe and per-job limits.

## MEDIUM

### M-01. `intake.py` is a god module

- **Issue:** 1512 lines combine MAX adapter, storage, media, state machine, delivery, outcomes, housekeeping and alerts.
- **Evidence:** module function inventory and imports.
- **Consequence:** changes have wide regression surface; unit isolation and ownership are difficult.
- **Recommended direction:** after tests/state contract exist, separate transport, repository, media, workflow, delivery and observability services.

### M-02. `backup_cases` / `verify_backup` circular dependency

- **Issue:** backup lazily imports verifier; verifier imports manifest builder back.
- **Evidence:** `backup_cases.verify_dir()` and `verify_backup` imports; static import graph cycle.
- **Consequence:** hidden initialization coupling and harder reuse/testing.
- **Recommended direction:** move manifest/snapshot verification primitives into dependency-free module.

### M-03. Dashboard couples to private outbound parser

- **Issue:** `dashboard.data` calls `outbound._clean_value` and imports outbound config at module load.
- **Evidence:** `dashboard/data.py:17-19,67-79`; `outbound.py:54-58`.
- **Consequence:** an unrelated outbound config failure can break dashboard; view rules drift with transport module.
- **Recommended direction:** shared typed intake parser/read model module.

### M-04. Dashboard access relies only on network placement

- **Issue:** no app authentication; raw PII photos/PDFs served by routes.
- **Evidence:** `dashboard/app.py:1-11,105-148`.
- **Consequence:** proxy/bind misconfiguration becomes full data exposure.
- **Recommended direction:** keep loopback/firewall, add authenticated reverse proxy or application auth, audit accesses.

### M-05. Hidden service directories are list-hidden but URL-addressable

- **Issue:** list excludes every `_` directory; route rejects only `_draft`.
- **Evidence:** `dashboard/data.py:183-191`; `dashboard/app.py:62-71`.
- **Consequence:** guessed synthetic/service directories may be exposed.
- **Recommended direction:** shared `is_case_id` validator and deny all reserved prefixes.

### M-06. Health fallback reports idle as dead

- **Issue:** absent systemd, `webhook.log` older than 60 minutes means inactive.
- **Evidence:** `dashboard/health.py:23-41`.
- **Consequence:** false alerts during normal quiet periods.
- **Recommended direction:** probe `/health` and dedicated process/worker heartbeats; report signals separately.

### M-07. Watchdog shares the event loop it monitors

- **Issue:** both delivery loop and watchdog are tasks in the same process/event loop.
- **Evidence:** `bot.py:105-118`; `intake.py:1314-1383`.
- **Consequence:** event-loop stall/process death prevents watchdog alert; only systemd may notice process exit.
- **Recommended direction:** external health monitor or separate supervisor process; measure loop lag.

### M-08. Network resilience is inconsistent

- **Issue:** MAX client has timeout and delivery retry, but geocoder/weather have timeout without retry/jitter; ffmpeg no timeout; first model download unspecified.
- **Evidence:** `intake.py:195-256,1119-1160`; `geo.py:209-219`; `weather.py:61-120`; `intake.py:594`; `transcribe.py:30-39`.
- **Consequence:** transient dependencies create incomplete artifacts/manual reruns; hung subprocess can block worker thread.
- **Recommended direction:** central retry policy by idempotency, bounded timeout, jitter, cancellation and explicit degraded states.

### M-09. Crop climate norm is network-expensive and time-sensitive

- **Issue:** up to ten annual archive fetches are made without dedicated cache/retry; selected years depend on current date.
- **Evidence:** `CROPCALC.py:310-349` and `weather.fetch_range`.
- **Consequence:** slow/non-repeatable reruns, rate pressure and external-outage sensitivity.
- **Recommended direction:** versioned climate dataset/cache keyed by location, model and year range; record data snapshot.

### M-10. Configuration and deployment are machine-specific

- **Issue:** fixed Linux/macOS users/paths and Linux CA bundle; no immutable image/IaC.
- **Evidence:** deployment units/plist and `bot_config.yaml:4-9`.
- **Consequence:** second install depends on undocumented manual differences; drift likely.
- **Recommended direction:** parameterized service templates/container or reproducible package; startup config validation.

### M-11. Dependency reproducibility/security is incomplete

- **Issue:** exact freeze includes transitives/platform binaries but no hashes or supported-platform matrix.
- **Evidence:** `requirements.txt`; setup native packages.
- **Consequence:** build may fail/change across architecture and supply-chain integrity is not pinned.
- **Recommended direction:** lock direct dependencies with hashes per supported platform; automated vulnerability/license scan.

### M-12. Schema/version fields are not closed everywhere

- **Issue:** geo/score/cropcalc/weather/outbound have implicit or merely decorative schema strings; renderer treats every unknown `TEMPLATE_VERSION` as v2.
- **Evidence:** dict builders; `template/render.py:83-84`.
- **Consequence:** silent compatibility drift.
- **Recommended direction:** reject unsupported version; define migrations and compatibility tests.

### M-13. Outcome model is defined but not enforced

- **Issue:** `Outcome` Pydantic model exists, but `intake.finalize_outcome()` writes raw state.
- **Evidence:** `outcome.py`; `intake.py:936-954`.
- **Consequence:** malformed/partial state can become final feedback and skew statistics.
- **Recommended direction:** validate at state transition and on read; quarantine invalid legacy records.

### M-14. One pending outcome per user

- **Issue:** local per-user pending state can be overwritten by a second case interaction.
- **Evidence:** outcome pending helpers and callback flow in `intake.py:846-1077`.
- **Consequence:** feedback may attach to wrong/lost case when user has multiple active requests.
- **Recommended direction:** key pending dialogue by user + case/conversation token and enforce explicit selection.

### M-15. Thumbnail cache is unbounded

- **Issue:** path+mtime creates a new file on every original change; no eviction.
- **Evidence:** `dashboard/thumbs.py:24-47`.
- **Consequence:** slow disk growth and stale PII derivatives.
- **Recommended direction:** size/age retention and deletion tied to source case.

### M-16. Backup uses destructive mirror convergence

- **Issue:** `rsync --delete` mirrors local state to remote.
- **Evidence:** `backup_cases.py:275-277`.
- **Consequence:** local unintended deletion/config error propagates; snapshots mitigate only within retention and if they survived mirror.
- **Recommended direction:** immutable append-only destination/object lock or independently protected rotation.

### M-17. `is_owner` can raise on malformed IDs

- **Issue:** raw `int()` conversion of environment/user input has no local validation.
- **Evidence:** `intake.py:278-282`.
- **Consequence:** bad config or unexpected payload enters generic webhook catch, which then acknowledges event as success.
- **Recommended direction:** startup-validate config and typed request IDs; fail visibly.

### M-18. Delivery scan includes arbitrary underscore directories except `_draft`

- **Issue:** `_deliver_once` skips only exact `_draft`, while dashboard lists only non-underscore cases.
- **Evidence:** `intake.py:1389-1392`; `dashboard/data.py:183-191`.
- **Consequence:** a service/synthetic directory containing marker/PDF pattern could be processed unexpectedly.
- **Recommended direction:** validate case directory name/manifest centrally.

## LOW

### L-01. Documentation/history noise

- **Issue:** long task/audit comments and untracked documents duplicate current behavior and incidents.
- **Evidence:** numerous `TASK_*.md`, `AUDIT*.md`, large historical inline comments; dirty git status.
- **Consequence:** code review signal decreases; stale prose can be mistaken for current contract.
- **Recommended direction:** after behavior is covered by tests, consolidate ADRs/runbook and remove obsolete implementation-history comments.

### L-02. Test naming is nonstandard

- **Issue:** uppercase `CHECK_*.py` scripts do not auto-discover under common runners.
- **Evidence:** repository test inventory.
- **Consequence:** newcomers may not run them; no standard report/coverage.
- **Recommended direction:** expose one documented runner and gradually wrap scripts as tests.

### L-03. Missing refbook version file

- **Issue:** build code supports `refbook/VERSION`, but it is absent.
- **Evidence:** `build_case.py:334-336`.
- **Consequence:** report metadata cannot identify the reference data revision.
- **Recommended direction:** version and hash refbook content.

### L-04. Pydantic list defaults use literals

- **Issue:** some models use `=[]` rather than `Field(default_factory=list)`.
- **Evidence:** `template/case_schema.py`.
- **Consequence:** Pydantic v2 copies defaults, so no observed shared-list bug; style can confuse future non-Pydantic reuse.
- **Recommended direction:** normalize in later schema cleanup, not urgent.

### L-05. `client_note` validator text and rule disagree

- **Issue:** code accepts 2–5, error says 3–5.
- **Evidence:** `reasoning/CHECK_REASONING.py:249-253`.
- **Consequence:** minor contract ambiguity and inconsistent fixture expectations.
- **Recommended direction:** choose one rule and encode it in schema/tests.

### L-06. Standalone untracked crawler has disabled TLS verification

- **Issue:** `agroscan.py:139` uses `verify=False` and broad exception handling.
- **Evidence:** file is untracked and not imported by production modules.
- **Consequence:** unsafe if adopted; current relationship to product is `UNCLEAR`.
- **Recommended direction:** classify/remove/archive or secure and test it before any operational use.
