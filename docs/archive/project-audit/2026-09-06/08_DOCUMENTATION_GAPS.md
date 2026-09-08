# Documentation versus implementation

## Method

`PROJECT_CONTEXT.md`, `RUNBOOK.md`, `CLAUDE.md`, `TAILS.md`, task/audit briefs and deployment comments were treated as claims. Each important claim was checked against current code/config/artifacts. `PROJECT_CONTEXT.md` itself is untracked in the audited working tree, so it may not exist in another clone or deployed revision.

Status vocabulary is exact:

- `DOCUMENTED` — stated in documentation, without independent runtime proof.
- `CONFIRMED BY CODE` — current implementation supports the statement.
- `CONTRADICTS CODE` — current implementation materially differs.
- `NOT VERIFIED` — repository cannot prove external/live fact.
- `MISSING FROM DOCUMENTATION` — important implemented/risk fact is not adequately described.

## PROJECT_CONTEXT.md: fact-by-fact comparison

| Claim / topic | Documentation evidence | Code evidence | Status | Audit note |
|---|---|---|---|---|
| System has always-on MAX bot plus manually run analysis pipeline | `PROJECT_CONTEXT.md:28` | `bot.py`, `intake.py`, RUNBOOK CLI entrypoints; no orchestrator | CONFIRMED BY CODE | This is the most important correct architectural statement. |
| LLM is outside runtime and JSON is written by interactive assistant/operator | `PROJECT_CONTEXT.md:28,228,308` | No LLM client/import/call; prompts/checkers only | CONFIRMED BY CODE | Actual provider/model per historical case remains unknown. |
| No OpenAI runtime dependency | `PROJECT_CONTEXT.md:627-629` | No OpenAI package/import/API/model in production code/config | CONFIRMED BY CODE | Literal claim that an exhaustive search of all `.md` produced no `OpenAI` matches contradicts the document itself/current docs; substantive runtime conclusion is correct. |
| Anthropic coupling is process-only | `PROJECT_CONTEXT.md:633-668` | `CLAUDE.md:84-85` names Sonnet/Opus; no Anthropic SDK/API | CONFIRMED BY CODE | Coupling also includes Claude-specific session commands. |
| Local faster-whisper, not OpenAI Whisper API | `PROJECT_CONTEXT.md:676` | `transcribe.py:30-39`; `requirements.txt` | CONFIRMED BY CODE | First model acquisition/cache behavior is environment-dependent. |
| Filesystem is case source of truth; no DB/Redis | `PROJECT_CONTEXT.md:405,716` | `intake.py:40` and all Path reads/writes; dependencies contain no DB/Redis client | CONFIRMED BY CODE | No canonical revision/transaction manifest is documented. |
| Delivery has retry/backoff and STUCK detection | `PROJECT_CONTEXT.md:58` | `intake.py:1386-1512` | CONFIRMED BY CODE | Missing-PDF/user branches do not exhaust; backoff clock is memory-only. |
| Backup has restore verification at every destination | Broad wording at `PROJECT_CONTEXT.md:58,399` and backup narrative | `backup_cases.py:364-369` verifies local destination or local rsync mirror, not remote destination | CONTRADICTS CODE | Separate manual remote pull verification exists, but normal `run_once` does not prove remote restore. |
| Every downstream script is idempotent for same inputs | `PROJECT_CONTEXT.md:556` | LLM stages are nondeterministic/manual; build uses current date; incomplete weather reruns network; crop climate range depends on current year; render/markers/backups have side effects | CONTRADICTS CODE | Only selected operations/cache hits are idempotent. |
| Photo/voice ingestion is hash-deduplicated | `PROJECT_CONTEXT.md:554` | Photo hashes in `intake.py:352-365`; voice/text have no equivalent event/content dedupe | CONTRADICTS CODE | The statement is overbroad: photo dedupe is confirmed; voice dedupe is not. |
| WeasyPrint rendering is pure-Python | `PROJECT_CONTEXT.md:463` | `setup.sh:41-67` requires native Pango/Harfbuzz/Cairo/GDK/ffi/fontconfig libraries | CONTRADICTS CODE | No Chromium/wkhtmltopdf is correct, but deployment is not pure-Python. |
| Open-Meteo failure blocks entire vegetation/yield section | `PROJECT_CONTEXT.md:534` | `CROPCALC.calc()` yield branch does not require weather; `calc_vegetation()` does | CONTRADICTS CODE | Failure blocks vegetation, not necessarily yield potential. |
| There is one server and one workstation; second server is not provisioned | `PROJECT_CONTEXT.md:493` | Deployment files target Linux/macOS; no second-server code/deploy | NOT VERIFIED | Absence from repo does not prove actual infrastructure inventory or provisioning status. |
| Outbound prepares a minimized package before first LLM pass | `PROJECT_CONTEXT.md` / RUNBOOK outbound description | `outbound.py:404-406` optionally includes extraction counts, weather and cropcalc | CONTRADICTS CODE | Future intended timing may be before extraction, but current builder shape spans later-stage artifacts. |
| Outbound photos are already stripped | `PROJECT_CONTEXT.md` outbound narrative | Intake resize path is intended to strip EXIF; `outbound.build_package()` itself never verifies/re-encodes | DOCUMENTED | Verified only by manual test/current artifacts, not enforced for each outbound call. |
| Reverse proxy fronts `/webhook` and `/health` | `PROJECT_CONTEXT.md:753` and RUNBOOK | No proxy/TLS config in repo | NOT VERIFIED | Provider/product/firewall details unknown. |
| Current major features work | `PROJECT_CONTEXT.md:58` | Several fixtures/checkers and local outputs exist | DOCUMENTED | Analysis/render partially confirmed; live delivery, alerts, backup remote and services were not exercised in this audit. |

## Confirmed architecture documented elsewhere

| Fact | Source | Implementation | Status |
|---|---|---|---|
| Drafts are disk-backed to survive process restart | `intake.py` module docstring / RUNBOOK | `cases/_draft/<user_id>` helpers | CONFIRMED BY CODE |
| Manual approval gates delivery | RUNBOOK/CLAUDE | `APPROVED` requirement in `_deliver_once` | CONFIRMED BY CODE |
| Ambiguous timeout requires human confirmation | task docs/comments | `SENDING` → `STUCK` logic | CONFIRMED BY CODE |
| Dashboard is read-only and expected behind SSH tunnel | dashboard docstring/RUNBOOK | No write routes; loopback systemd bind; thumbnail cache outside cases | CONFIRMED BY CODE |
| Cases are excluded from git because they contain sensitive material | CLAUDE/.gitignore | `.gitignore` excludes `cases/` | CONFIRMED BY CODE |
| Linux MAX TLS needs configured CA bundle | RUNBOOK/config comments | `intake.MaxAPI(... verify=CA_BUNDLE)` | CONFIRMED BY CODE |
| List PDF has hard one-page constraint | RUNBOOK/template comments | renderer exits nonzero if `list_pages > 1` | CONFIRMED BY CODE |
| Final case uses formal strict schema | task documentation | `Case.model_validate` in build and render | CONFIRMED BY CODE |

## Contradictions and stale instructions outside PROJECT_CONTEXT

| Documented claim | Code reality | Status |
|---|---|---|
| `TAILS.md` historical note says `CHECK_REASONING` does not validate `versions.src` | Current checker enforces `refbook`/`memory` at `reasoning/CHECK_REASONING.py:214-220` | CONTRADICTS CODE / stale |
| Setup points macOS users to README/Brewfile «if present» | Neither file exists | DOCUMENTED dependency gap |
| Backup comments say manifest at each destination «сошёлся» | Remote path is not restore-verified during `run_once` | CONTRADICTS CODE |
| Outbound comments imply photos are already safe because intake cleaned them | No fail-closed check inside outbound boundary | DOCUMENTED assumption, not enforced |
| Prompt/checker message says `client_note` requires 3–5 items | Code accepts 2–5 | CONTRADICTS CODE (`reasoning/CHECK_REASONING.py:249-253`) |
| Dashboard health fallback treats recent webhook log as process status | This is implemented, but operational meaning «bot alive» is not valid during idle hour | DOCUMENTED/CONFIRMED mechanism; semantic limitation missing |

## NOT VERIFIED external facts

The following cannot be established from this repository and must remain `UNKNOWN` or `NOT VERIFIED`:

- live Linux services, their deployed git revision and environment;
- actual reverse proxy software/configuration, webhook auth added externally, TLS certificates and firewall;
- MAX webhook retry/signature guarantees and message-query/idempotency facilities;
- actual production LLM provider/model/settings and manual edit policy;
- Server B existence, country/provider, network and provisioning timeline;
- whether Mac and Linux case trees are synchronized outside documented backups;
- remote backup contents, permissions, encryption and successful restore;
- cron entry currently installed on Linux;
- production request volume, latency, failure rate, RPO/RTO and incident history beyond comments;
- commercial/legal permission for current Open-Meteo usage and cross-border data transfer;
- OS/filesystem-level encryption, host access control and secrets management.

## MISSING FROM DOCUMENTATION

### Security/trust boundaries

- Webhook route performs no application-level origin/authentication check.
- Generic handler error is acknowledged as success and can lose an event.
- Raw request headers/body are persisted; redaction and retention are absent.
- Dashboard protection is a deployment assumption, with no defense if exposed.
- Live case/backup retention and deletion obligations are not defined.
- Approval does not bind to a PDF checksum/revision.

### State/concurrency/recovery

- Most writes are non-atomic and have no corruption recovery.
- Locks are process-local; multiple uvicorn workers/instances are unsupported.
- Case ID generation, token generation, geo cache and backup staging can race.
- The state machine is implicit and marker combinations can be inconsistent.
- Missing PDF/user ID loops forever without durable exhaustion.
- Full-report render can publish before list-report success.
- One user's pending outcome can be overwritten by another case interaction.

### Multi-server

- There is no sender, receiver, result path, transport auth, idempotency or deployment for Server B.
- Outbound runtime does not verify EXIF/face approval.
- Result-to-input/prompt/artifact revision mapping is not defined.
- No shared DB/Redis/storage or explicit copy protocol exists.

### LLM

- No saved provider/model/request ID/prompt hash/input manifest/attempt history.
- No timeout, retry, rate-limit, fallback, cost/token or refusal policy.
- No formal schema for extraction/reasoning/screening.
- No gold evaluation or cutover criteria for OpenAI.
- No explicit separation of automated answer from human edits.

### Reliability/deployment

- Backup live-tree/staging races and lack of normal remote restore verification.
- No CI/test runner/coverage/deploy gate.
- No supported OS/architecture/dependency compatibility matrix.
- No reverse proxy/IaC/container/reproducible deploy definition.
- No centralized metrics/tracing/correlation/SLO/alert routing.
- No documented case for invalid `TEMPLATE_VERSION` or missing `refbook/VERSION`.

## Documentation structure problem

Current documentation mixes four kinds of material:

1. current operator procedure (`RUNBOOK.md`);
2. architectural rules (`CLAUDE.md`, prompt specifications);
3. historical task/incident narratives (`TASK_*`, `AUDIT*`, many inline comments);
4. generated architectural snapshot (`PROJECT_CONTEXT.md`).

They have no declared authority/version/last-verified commit. Several are untracked. Recommended direction after behavior is tested:

- one current architecture document generated/verified against code;
- one short operator runbook;
- versioned ADRs for decisions;
- versioned data-contract reference generated from schemas;
- deployment runbook with environment matrix;
- historical briefs archived and clearly marked non-authoritative;
- owner and review date on every operational document.

## Documentation acceptance criteria

Documentation can be considered reliable when:

- every runtime/service/contract points to current code and schema version;
- external facts are explicitly labeled `NOT VERIFIED` and have a verification procedure;
- architecture and runbook are tracked in git;
- CI checks paths/commands/schema links and flags missing referenced files;
- provider/model and deployment revisions are captured per execution;
- known contradictions in this report are resolved without deleting the historical record.
