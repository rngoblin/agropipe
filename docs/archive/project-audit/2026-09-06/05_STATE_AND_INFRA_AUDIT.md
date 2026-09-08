# State, infrastructure and multi-server audit

## Executive finding

The system's database, job queue and workflow engine are all effectively the local filesystem. This is sufficient for one process and one operator under light load, but it is neither transactionally safe nor shareable. Server portability is the largest architectural gap and is independent from LLM-provider portability.

## Stateful components

| Component | State | Location | Writer concurrency | Recovery behavior |
|---|---|---|---|---|
| Inbound drafts | meta, text, raw voice/photos, hashes, stale/last-case records | `cases/_draft/<user_id>/` | per-user `asyncio.Lock` in one process | Survives process restart; not host loss; partial writes possible |
| Case workflow | input, intermediate/output JSON, media, PDFs and markers | `cases/<id>/` | bot plus arbitrary operator CLI/processes | Resume manually by inspecting files; no transaction/job ledger |
| Delivery | `APPROVED`, `SENDING`, `SENT`, `STUCK`, `delivery_attempts.json`; in-memory `_last_attempt` | case directory + process memory | one expected bot process | Ambiguous send becomes STUCK; backoff resets on restart |
| Outcome collection | per-user pending JSON + final `outcome.json` + reminder marker | local draft/service dirs and case | one bot expected | Pending survives restart; one pending case per user can be overwritten |
| Geo cache | query → result/none | root `geo_cache.json` | any CLI process | JSON corruption/lost updates possible; no lock/atomic rename |
| Weather cache | full/incomplete response | `cases/<id>/weather.json` | operator CLI | complete exact-parameter hit resumes; incomplete reruns network |
| Dashboard cache | thumbnails keyed by path+mtime | `dashboard/.cache/thumbs/` | dashboard requests | Rebuildable; no eviction/size limit |
| Health | heartbeat and alert dedupe markers | repository root | bot/backup | Local only; stale marker can outlive topology changes |
| Backup | snapshots/manifests plus last-success/stale markers and local mirror | home directories + repo root | cron, launchd and post-SENT thread can overlap | Next run retries; shared staging unsafe |
| Outbound identity/privacy | token, review markers | each case directory | operator/CLI | Persistent locally; token uniqueness not centrally checked |

## Database, queue and shared services

| Capability | Current status | Evidence |
|---|---|---|
| SQL/NoSQL database | Absent | No code/dependency/config; all reads/writes are `Path` operations |
| Redis/cache service | Absent | Cache files only |
| Queue/message broker | Absent | Background `asyncio` scan every 45 s |
| Worker framework | Absent | No Celery/RQ/Arq/Dramatiq/etc. |
| Shared object storage | Absent | Photos/PDF local paths |
| Distributed lock | Absent | `asyncio.Lock` only (`intake.py:317-322`) |
| Durable inbox/outbox | Absent | raw log is not replayed as queue; SENT is post-send marker |
| Workflow engine | Absent | operator RUNBOOK + marker conventions |

## Filesystem state model

Typical case:

```text
cases/<id>/
├── intake.md
├── photos/
├── photo_exif.json / voice.mp3 / voice.txt
├── extraction.json
├── geo.json
├── weather.json
├── cropcalc.json
├── score.json
├── reasoning.json
├── case.json
├── <slug>_zakluchenie.html/.pdf
├── <slug>_list.html/.pdf
├── outbound_token.json
└── marker files: ANALYSIS_STARTED, NEEDS_REVIEW, APPROVED,
    SENDING, SENT, STUCK, delivery_attempts.json, outcome.json, ...
```

There is no canonical manifest saying which artifacts form one consistent revision. Files can originate from different reruns/prompts/dates. Approval is not bound to a content hash.

### Atomicity

Most JSON/text/marker writes use `Path.write_text()` directly. No fsync, temp-file + `os.replace`, write-ahead log or directory transaction is used. Examples: draft metadata (`intake.py:339-342`), photo hash list (`intake.py:360-365`), attempts (`intake.py:783-795`), weather (`weather.py:149-150`), token (`outbound.py:69-82`), final case (`build_case.py:441-442`).

Consequences:

- process/host crash can leave truncated JSON;
- paired files/counters can disagree;
- readers may observe partially written output;
- rerun behavior after corruption is inconsistent (some loaders crash, some silently reset).

### Locking

- `_user_locks` serializes one user's bot events only inside one Python process.
- `_id_lock` serializes case ID allocation only inside that process.
- No file/advisory lock protects case writes, rendering, geo cache or backups.
- Multiple uvicorn workers, two bot instances, concurrent operator commands or cron/post-SENT overlap are unsafe.
- `filelock` appears in frozen dependencies as a transitive package but is not used by project code.

## Idempotency and duplicate semantics

| Operation | Status | Analysis |
|---|---|---|
| Photo intake | Partial | SHA-256 dedupe within draft/case; good protection for repeated photo bytes |
| Voice/text intake | No event idempotency | Duplicate webhook/update can append duplicates |
| Case ID allocation | Single-process only | Directory scan + in-memory lock; two processes can race |
| Case assembly | Not transactional | Partial rollback before draft deletion, but not an idempotent job |
| Geo/weather | Partial | Geocode cache and complete weather cache; network failure/rerun can differ |
| Cropcalc | Partial | Core math deterministic, climate norm makes repeated network calls and time-based year selection |
| LLM stages | No machine idempotency | Exact request/model/attempt absent; output can change |
| Build/render | No revision idempotency | generated date, direct overwrite, marker side effects and archive behavior |
| Approval | Marker create is repeat-safe | Not tied to exact artifact revision |
| Delivery | At-most-one biased, not exactly-once | SENDING/STUCK prevents blind retry after ambiguity, requiring human resolution |
| Backup | Intentionally new snapshot | Timestamp output; concurrent runs unsafe |
| Outbound token | Usually stable after first write | Concurrent first calls can produce different tokens; 24-bit collision not globally checked |

## Crash recovery and resume

### What works

- Drafts survive bot restart because they are disk-backed.
- `SENDING` makes an interrupted/timeout send visible and prevents automatic duplicate.
- Upload/send attempt counts survive restart, though timing backoff does not.
- Existing stage files allow a human to restart the RUNBOOK at an inferred step.
- Complete weather response can be reused.
- systemd restarts bot/dashboard processes.

### What does not

- Webhook handler has no durable event record before acknowledgement and returns success on internal failure.
- The same event cannot be deterministically replayed/deduplicated.
- Partial JSON/write recovery is undefined.
- There is no job lease, checkpoint, attempt history or ownership transfer between hosts.
- `SENDING` ambiguity cannot be resolved automatically because no idempotency key/query-by-request is used.
- `delivery_no_pdf` and `delivery_no_user_id` never progress to persistent STUCK/exhaustion (`intake.py:1432-1442`).
- Full PDF can exist while list render failed and analysis marker has already been cleared.
- Backup overlap and live-tree mutation can make a snapshot unverifiable.

## Server A → Server B portability

### Can the next stage run on another server today?

Only by manually copying the complete required files and reproducing environment assumptions. There is no supported handoff.

| Stage | Minimal state needed on Server B | Can hand off with existing protocol? |
|---|---|---|
| Extraction | photos + intake/transcript + prompt/version | No; `outbound.build_package` can prepare data but cannot send/track it |
| Geo/weather/cropcalc | extraction + EXIF/geo + refs + network | No shared state; manual copy possible |
| Reasoning | extraction + score/cropcalc/geo/refbooks/prompt | No |
| Build/render | all JSON + photos + i18n/templates/fonts/native libs | No; manual filesystem replica possible |
| Delivery | approved exact PDF + original MAX user mapping + token/config | Must stay with bot state or receive a safe result transfer |

The outbound package intentionally excludes original `max_user_id` and local case ID. That is appropriate for privacy, but it makes the first-server mapping and return correlation critical. Only local `outbound_token.json` exists; no return receiver uses it.

### Missing distributed protocol elements

- versioned request and result schemas;
- collision-safe globally unique job ID/idempotency key;
- sender/upload implementation;
- receiver/worker/deploy unit;
- authentication and authorization;
- transport and at-rest encryption requirements;
- acknowledgement/state polling or callback;
- timeout/retry/dead-letter/quarantine semantics;
- result signature/checksum;
- mapping of result to exact input/prompt revision;
- cancellation/replay and duplicate-result policy;
- privacy approval record;
- shared observability/correlation ID.

### Current outbound privacy boundary

`outbound.py` has a whitelist, removes several direct identity fields, truncates region granularity and blocks selected text heuristics. However:

- package construction includes optional `counts_extraction`, weather and cropcalc (`outbound.py:404-406`), so it is not strictly an intake-before-extraction envelope in retrospective cases;
- photos are returned as paths without runtime EXIF inspection (`outbound.py:366-409`);
- face check marker is explicitly nonblocking (`outbound.py:311-319`);
- exact-string/regex redaction cannot prove absence of indirect identifiers;
- no data-retention/deletion mechanism exists for Server B because Server B does not exist in code.

## Deployment and environment assumptions

### Linux

`deploy/agropipe-bot.service` and dashboard unit assume:

- systemd;
- user `nikita`;
- checkout `/home/nikita/agropipe`;
- in-repo `.venv`;
- loopback ports 8000 and 8080;
- environment loaded by application `.env`, not `EnvironmentFile`;
- external reverse proxy for public webhook.

Units have `Restart=always` but no sandboxing/hardening, resource limits, `ExecStartPre`, health-based restart, structured logging or deployment version metadata.

### macOS

launchd plist assumes exact `/Users/Ouroboros/AUTOMATIZATION` paths and writes a user-library log. `setup.sh` tells macOS users to consult README/Brewfile if present, but neither exists in the repository.

### Native/system dependencies

- Python ≥3.10;
- ffmpeg;
- WeasyPrint native Pango/Harfbuzz/Cairo/GDK/ffi/fontconfig libraries;
- IBM Plex fonts;
- ssh/rsync for remote backup;
- system CA bundle containing Russian trusted roots for MAX;
- CPU/architecture-compatible `ctranslate2`, `onnxruntime`, `av` for speech;
- optional npm/network only when fonts are absent.

`requirements.txt` pins exact versions but includes transitive/platform-sensitive packages and no hashes/lock metadata. Reproducible build across OS/architecture is not proven.

### Paths and addresses

| Value | Location | Portability |
|---|---|---|
| `/home/nikita/agropipe` | systemd units | Hardcoded Linux user/path |
| `/Users/Ouroboros/AUTOMATIZATION` | launchd plist | Hardcoded macOS user/path |
| `/etc/ssl/certs/ca-certificates.crt` | `bot_config.yaml` default | Linux-specific; must override on macOS |
| `https://platform-api2.max.ru` | intake/subscribe/backup notify | Hardcoded service endpoint |
| `https://agropipeline.ru/webhook` | `subscribe.py` default | Hardcoded public default; live DNS/proxy not verified |
| Open-Meteo URLs | geo/weather | Hardcoded external dependencies |
| SSH alias `agropipe` | backup example/local config | Requires out-of-repo `~/.ssh/config` |
| Home-based backup/mirror paths | backup code/config | Machine-local |

## Backup audit

Strengths:

- cases are excluded from git and deliberately copied outside checkout;
- snapshot has SHA-256 manifest and exclusion sidecar;
- local destination is restore-verified;
- retention and alert markers exist;
- successful delivery triggers an additional backup.

Weaknesses:

1. tar and manifest are produced from the live tree in two separate traversals (`backup_cases.py:194-210`), without snapshot isolation.
2. all runs use one `_staging` path and delete it at start/end (`backup_cases.py:352-378`), without process lock.
3. remote run validates the local mirror, not remote bytes (`backup_cases.py:364-369`). `rsync -c` validates transfer decisions, not a restore of the destination archive.
4. `rsync --delete` propagates unintended mirror deletion/corruption.
5. no application-level encryption or permissions hardening is set for PII-containing archives.
6. live `cases/` retention is indefinite; backup retention does not implement data deletion policy.
7. backup notification has separate CA-bundle handling from main MAX client, creating configuration drift.

## Dashboard and observability

- App has no authentication and serves case details, images and PDFs; safety relies entirely on loopback bind and SSH tunnel (`dashboard/app.py:1-11,116-148`).
- `_safe_case_dir` rejects only `_draft`, not every service directory beginning `_`, while list view hides all underscores (`dashboard/app.py:62-71`; `dashboard/data.py:183-191`). A guessed service-directory name may be addressable.
- On systems without systemd, bot health uses `webhook.log` freshness <60 min (`dashboard/health.py:23-41`), which reports a healthy idle bot as inactive.
- Delivery-loop heartbeat and watchdog run on the same event loop, so neither detects a blocked loop or dead process; systemd handles process death.
- Thumbnail cache has no cleanup policy (`dashboard/thumbs.py:24-47`).
- Logging is unstructured raw append; no metrics, tracing, SLOs, centralized search or end-to-end correlation IDs.

## Security and secrets

- `.env` exists and is ignored by git. Audit read only key names, not values.
- Raw webhook headers and body are stored in `webhook.log`; updates contain names, message text and attachment URLs. Header logging could also persist credentials if a proxy/provider sends any.
- `_log()` is called before the handler try block, so disk full/permission error can cause a 500 before controlled error handling.
- Dashboard exposes PII to anyone who can reach its socket.
- Photo GPS is intentionally retained in `photo_exif.json` locally and backups even after image EXIF stripping.
- Case IDs and live PII have no deletion/retention workflow.
- Backup archives are not encrypted by application code.
- `agroscan.py` disables TLS verification for crawl requests, but it is untracked and disconnected from the main system; its intended use is `UNCLEAR`.

## Multi-server readiness score: 2/10

Readiness exists only at the level of a local data-minimization package builder and documentation. Before a second server can safely execute a stage, the project needs a canonical state model, transport protocol, privacy enforcement, distributed idempotency, environment packaging and cross-host observability.
