# Карта кодовой базы

## Scope и состав

Аудит охватил Python-модули, prompts, YAML-конфигурацию, Jinja-шаблоны, deployment units, tests/checkers, fixtures, operator documentation и структуру локальных case-артефактов. `.venv/`, бинарные fonts/PDF/JPEG и содержимое персональных данных не анализировались построчно: для них проверялись назначение, наличие и точки использования.

В git зарегистрировано 143 файла: 43 в корне, 19 в `template/`, 22 в `experiments/`, 14 в `dashboard/`, 24 в `fixtures/` и остальные в предметных подпапках. Рабочее дерево уже было dirty до аудита: `PROJECT_CONTEXT.md`, `agroscan.py` и ряд task/audit документов не tracked. Этот аудит не менял существующие файлы.

Критичность:

- `CRITICAL` — отказ/ошибка может потерять заявку, отправить неверный результат или раскрыть данные.
- `HIGH` — основной pipeline или production operations.
- `MEDIUM` — supporting operation, UI, localization or development flow.
- `LOW` — reference/history/experiment.

## Root: runtime и pipeline

| Path | Responsibility | Key dependencies | Criticality |
|---|---|---|---|
| `bot.py` | FastAPI routes, MAX update dispatch, user dialogue, callbacks, raw webhook logging | FastAPI, `intake`, `.env` | CRITICAL |
| `intake.py` | MAX client; draft/case filesystem state; media collection; approval, delivery, retries, housekeeping, heartbeat and outcome dialogue | httpx, Pillow, ffmpeg, `backup_cases`, `outcome`, `exif_extract`, `resize_photos` | CRITICAL |
| `outcome.py` | Outcome vocabulary, labels and Pydantic `Outcome` model | Pydantic | HIGH; note model is not enforced by `intake.finalize_outcome` |
| `subscribe.py` | Manual MAX webhook subscription creation/update | httpx, `.env`, `bot_config.yaml` | HIGH; external write operation |
| `notify_failure.py` | systemd OnFailure owner notification | MAX API/config | HIGH |
| `httpx_body.py` | Raises HTTP errors with response-body context | httpx | HIGH; shared error surface |
| `transcribe.py` | Offline Russian audio transcription | faster-whisper, local/HF model cache | HIGH |
| `exif_extract.py` | Extracts photo date/GPS and summarizes conflicts/spread | Pillow | HIGH |
| `resize_photos.py` | Resizes/orientation-normalizes images and strips metadata via re-encoding | Pillow | HIGH |
| `geo.py` | Resolves coordinates/date from photo EXIF, attachment, extraction text and Open-Meteo geocoder | httpx, `exif_extract`, `geo_cache.json` | HIGH |
| `weather.py` | Retrieves and caches archive + forecast-tail weather | httpx, Open-Meteo | HIGH |
| `CROPCALC.py` | Deterministic yield/vegetation/GDD/maturity calculations | `weather`, `refbook/*.yaml` | CRITICAL; domain calculation |
| `gaps.py` | Deterministic evidence-gap ladder | extraction evidence flags | HIGH |
| `build_case.py` | Merges extraction, reasoning, score and locale into final `case.json`; sets review markers | Pydantic schema, `gaps`, i18n | CRITICAL |
| `mark_analysis_started.py` | Creates idempotent `ANALYSIS_STARTED` marker | filesystem | MEDIUM |
| `backup_cases.py` | Snapshot, manifest, retention, multi-destination copy, alert state | tarfile, yaml, ssh/rsync, MAX API | CRITICAL |
| `verify_backup.py` | Extracts a snapshot and compares it with manifest | `backup_cases.manifest_text`, rsync | CRITICAL |
| `CHECK_bot_draft.py` | Large fake-API regression script for bot/intake flows | FastAPI TestClient, temp filesystem | HIGH test |
| `CHECK_dashboard.py` | Dashboard functional/load/safety regression script | FastAPI TestClient, temp filesystem | MEDIUM test |
| `CHECK_outbound.py` | Outbound privacy/package regression and mutation scenarios | real + synthetic cases, `outbound` | HIGH test; not side-effect-free on real tree |
| `CHECK_photo_exif.py` | Verifies EXIF stripping in case photos | Pillow | HIGH test |
| `CHECK_CROPCALC.py` | Selective semantic validation of cropcalc output | JSON fixtures | HIGH test |
| `agroscan.py` | Standalone web crawler using `requests`, including `verify=False` on crawl requests | requests/BeautifulSoup-like stack | LOW/UNCLEAR; untracked and not imported by core |
| `setup.sh` | Interactive bootstrap for Python, native WeasyPrint libs, ffmpeg and fonts; runs smoke render | OS package managers, pip, npm | HIGH deployment |

## LLM prompts and validators

| Path | Responsibility | Key dependencies | Criticality |
|---|---|---|---|
| `extraction/EXTRACTION_2.0.md` | Natural-language contract for multimodal factual extraction | Interactive LLM/operator | CRITICAL |
| `extraction/CHECK_EXTRACTION.py` | Ad-hoc semantic/shape checks after extraction | JSON | CRITICAL |
| `reasoning/REASONING_2.0.md` | Natural-language contract for interpretation/recommendations using extraction + deterministic artifacts | Interactive LLM/operator | CRITICAL |
| `reasoning/SCORE.py` | 14-factor confidence and date applicability, intentionally outside LLM | extraction, optional `geo.json` | CRITICAL |
| `reasoning/CHECK_REASONING.py` | Semantic guardrails, probability/source/reference checks and cropcalc consistency | reasoning/score/extraction/cropcalc JSON | CRITICAL |
| `screening/SCREENING_1.0.md` | Optional first-look/screening prompt | Interactive LLM/operator | MEDIUM |
| `screening/CHECK_SCREENING.py` | Screening output checks | JSON | MEDIUM |
| `screening/build_screening.py` | Maps screening JSON to render data | i18n | MEDIUM |
| `screening/TRANSLATE_SCREENING.md` | Manual translation prompt | Interactive LLM/operator | LOW/MEDIUM |
| `screening/CHECK_EN_SCREENING.py` | English screening consistency check | `i18n.CHECK_EN` | MEDIUM |

## Formal models, renderer and localization

| Path | Responsibility | Key dependencies | Criticality |
|---|---|---|---|
| `template/case_schema.py` | Strict Pydantic model for final `case.json` (`extra="forbid"`) | Pydantic | CRITICAL |
| `template/render.py` | Validates case; renders full report, decision list and screening HTML/PDF | Jinja2 StrictUndefined, WeasyPrint, `case_schema`, i18n | CRITICAL |
| `template/zakluchenie.html.j2` | Current v2 full-report template | CSS/fonts and final Case contract | CRITICAL |
| `template/zakluchenie_v1.html.j2` | Legacy v1 report template | same | MEDIUM |
| `template/list.html.j2` | One-page decision list | final Case contract | CRITICAL |
| `template/screening.html.j2` | Screening report | screening build contract | MEDIUM |
| `template/artifacts.py` | Derived artifact naming/archival helpers | filesystem | HIGH |
| `template/CHECK_artifacts.py` | PDF/text/artifact regression; performs controlled mutations/restoration | Poppler CLI, renderer | HIGH test |
| `template/CHECK_executor.py` | Executor-name render regression | Poppler CLI, renderer | MEDIUM test |
| `template/case_sample.json` | Render smoke input | Case schema | MEDIUM fixture |
| `template/fonts/` | Vendored IBM Plex WOFF assets | Jinja/CSS/WeasyPrint | MEDIUM |
| `i18n/ru.yaml`, `i18n/en.yaml` | Report vocabulary and constant executor label | loader/renderer/build | HIGH |
| `i18n/loader.py`, `i18n/units.py` | Locale loading and unit conversion | YAML | HIGH |
| `i18n/TRANSLATE_2.0.md` | Manual reasoning translation contract | Interactive LLM/operator | MEDIUM |
| `i18n/CHECK_EN.py` | Translation consistency and forbidden residual-language checks | JSON/HTML | HIGH test |
| `i18n/glossary.yaml` | Translation terminology | translation prompt/operator | MEDIUM |

## Outbound / future Server B

| Path | Responsibility | Key dependencies | Criticality |
|---|---|---|---|
| `outbound.py` | Builds data-minimized dict and returns local photo paths; pseudonym token and privacy markers | YAML, Pillow import, local case files | CRITICAL future boundary |
| `outbound_config.yaml` | Whitelists intake/weather/cropcalc outbound fields and redaction inputs | `outbound.py` | CRITICAL |
| `CHECK_outbound.py` | Tests known-field redaction and forbidden data patterns | outbound + cases/fixtures | CRITICAL test |

No transport implementation exists: there is no HTTP/queue sender, receiver service, upload storage, authentication protocol, result schema, callback/polling path or deploy unit for Server B.

## Dashboard

| Path | Responsibility | Key dependencies | Criticality |
|---|---|---|---|
| `dashboard/app.py` | Read-only HTML routes and raw photo/PDF serving | FastAPI, `data`, `health`, `thumbs` | HIGH due PII visibility |
| `dashboard/data.py` | Derives case stages and operational views from files/markers | `outbound.parse_intake_md`, `outcome` | HIGH |
| `dashboard/health.py` | systemd/log heartbeat, backup markers, disk and stage counts | subprocess, `backup_cases` | HIGH |
| `dashboard/config.py` | Paths and thresholds; only component with `AGROPIPE_CASES_DIR` override | bot YAML + env | HIGH |
| `dashboard/thumbs.py` | On-demand SHA-keyed thumbnail cache | Pillow | MEDIUM |
| `dashboard/templates/`, `dashboard/static/` | Operations UI | Jinja/HTML/CSS | MEDIUM |

## Configuration and data contracts

| Path | Responsibility | Key dependencies | Criticality |
|---|---|---|---|
| `.env` | `MAX_BOT_TOKEN`, `OWNER_USER_ID` in current checkout | python-dotenv | CRITICAL secret; ignored by git |
| `.gitignore` | Excludes `.env`, `cases/`, `.venv`, logs, CA/config/markers | git | HIGH |
| `bot_config.yaml` | CA bundle, stale/draft/heartbeat/outcome thresholds, required intake fields | bot/intake/dashboard | HIGH |
| `backup_config.example.yaml` | Template for local + rsync backup destinations | backup | HIGH |
| `backup_config.yaml` | Machine-local actual backup paths/SSH alias | backup | CRITICAL operational; ignored |
| `geo_cache.json` | Shared geocode cache | `geo.py` | MEDIUM |
| `refbook/corn.yaml`, `refbook/sunflower.yaml` | Domain values for maturity/vegetation calculations | CROPCALC | CRITICAL domain data |
| `requirements.txt` | Exact versions, including transitive and native-sensitive dependencies | pip/OS | HIGH deployment |

`refbook/VERSION` is read optionally by `build_case.py:334-336` but absent, so rendered metadata uses «not specified» rather than a versioned refbook release.

## Deployment

| Path | Responsibility | Key dependencies | Criticality |
|---|---|---|---|
| `deploy/agropipe-bot.service` | Linux bot unit | user/path `/home/nikita/agropipe`, systemd | CRITICAL |
| `deploy/agropipe-dashboard.service` | Linux dashboard unit | same machine-specific path | HIGH |
| `deploy/agropipe-bot-notify.service` | OnFailure sender | same path, MAX | HIGH |
| `deploy/agropipe-bot.logrotate` | Rotates raw webhook log | logrotate | HIGH due PII/storage |
| `deploy/mac/com.agropipe.backup.plist` | Hourly/run-at-load macOS backup | hardcoded `/Users/Ouroboros/AUTOMATIZATION` | HIGH |

Absent from repository: Dockerfile, Compose, Kubernetes manifests, CI workflows, `pyproject.toml`, package lock with hashes, reverse-proxy/TLS configuration, infrastructure-as-code and versioned cron definition.

## Fixtures, experiments and documentation

| Path | Responsibility | Key dependencies | Criticality |
|---|---|---|---|
| `fixtures/` | Extraction/reasoning/score/cropcalc/screening and image regression inputs | check scripts | HIGH tests |
| `experiments/visual-v2/` | Historical renderer prototypes, visual fixtures and many generated outputs | separate renderer/template | LOW for production; useful regression history |
| `RUNBOOK.md` | Operator sequence and commands | entire manual pipeline | CRITICAL operational doc |
| `CLAUDE.md` | Project rules and Claude-specific operator guidance | external interactive assistant | HIGH process coupling |
| `PROJECT_CONTEXT.md` | Broad architectural narrative | untracked; snapshot claims | MEDIUM evidence only; see `08_DOCUMENTATION_GAPS.md` |
| `TAILS.md` | Known gaps/open issues | implementation history | MEDIUM; partially stale |
| `AUDIT*.md`, `TASK_*.md`, `BRIEF*.md`, `FIX*.md`, `QUEUE*.md` | Historical requirements, incidents and implementation notes | human process | LOW/MEDIUM; duplicated/stale facts possible |
| `SERVER_COMMANDS.md` | Operational commands | server environment | HIGH when used; untracked |

## Coupling and cycles

- Static import analysis found one cycle: `backup_cases → verify_backup → backup_cases`. `backup_cases.verify_dir()` imports lazily, so startup succeeds, but ownership of manifest/verification is split across mutually dependent modules.
- `dashboard.data` imports private helper `outbound._clean_value`; the dashboard therefore couples its view parsing to a future transport module.
- `dashboard.health` imports `backup_cases`, whose import-level constants point at repository/machine paths; UI health is coupled to backup implementation rather than an interface.
- Configuration is partly shared (`bot_config.yaml`) and partly asymmetric: dashboard can override `cases/`, while bot/intake hardcode repository-local `cases/`.

## Size / concentration

Largest production modules by physical lines:

| File | Lines | Observation |
|---|---:|---|
| `intake.py` | 1512 | God module: API client, storage, media, business state, delivery, outcome, alerts |
| `template/render.py` | 652 | Multiple render products and layout adaptation in one module |
| `bot.py` | 624 | Conversation flow and HTTP adapter combined |
| `CROPCALC.py` | 495 | Multiple domain calculations plus network-driven climate norm |
| `build_case.py` | 443 | Large mapping layer and side-effect markers |
| `backup_cases.py` | 428 | Snapshot, transport, retention, state and alerts combined |
| `outbound.py` | 427 | Privacy/redaction/token/package concerns combined |
| `dashboard/data.py` | 401 | Many filesystem projections into one read model |
