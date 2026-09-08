# PROJECT_CONTEXT.md

Generated: 2026-09-06 (UTC). Repository state at generation time:
- git commit: `1647df2897d31247f9a3d0ace123c7620923bc19`
- branch: `main`
- working tree: dirty — 23 untracked files at generation time (task docs, `agroscan.py`, `experiments/visual-v2/` additions), no modified tracked files (`git status --short`, see §3).

## Methodology and evidence markers

This document was produced by static inspection of the repository (file reads, `grep`/`find` searches, dependency and git metadata inspection) plus one full end-to-end trace of the primary case-intake code path. No code was executed beyond read-only shell commands (`git log`, `find`, `wc -l`, `grep`). No `.env` values, tokens, or secrets were read into or reproduced in this document — only variable names and their consumption sites.

Every factual claim below carries one of three markers:

| Marker | Meaning |
|---|---|
| `[CODE]` | Confirmed by reading the actual source. A `path/to/file.py:line` reference follows. |
| `[DOC]` | Asserted by project documentation (`CLAUDE.md`, `RUNBOOK.md`, `TAILS.md`, docstrings) but not independently verified against running code. |
| `[UNVERIFIED]` | Cannot be determined from the repository alone; the gap is stated explicitly. |

Where documentation and code disagree, code is treated as ground truth for describing current behavior, and the discrepancy is logged in §29. Unmarked declarative sentences carry the same weight as `[CODE]` — every claim traces to something read directly.

---

## 1. Executive Summary

AUTOMATIZATION (repo name; runtime name `agropipe`) is a small, single-tenant SaaS-shaped pipeline that turns field photographs, a voice note, and a short questionnaire into a 3–7 page PDF agronomic report ("заключение") for row crops (currently corn and sunflower). The commissioning entity is ООО «ЕвроАгроКемикалс», hard-pinned throughout the codebase and enforced by dedicated regression checks [CODE] `template/CHECK_executor.py:1-142`.

The system has two distinct halves that must not be confused: (1) a small always-on FastAPI bot (`bot.py`/`intake.py`) that receives materials from farmers over the Russian MAX messenger, stores them as a flat-file "database" under `cases/<id>/`, and later delivers finished PDFs back to the same chat; and (2) a manually-run, code-heavy analysis pipeline (`RUNBOOK.md` steps 0–7) in which a human operator (or, in practice, this Claude Code session acting on the operator's instructions) applies two large natural-language prompts — `extraction/EXTRACTION_2.0.md` and `reasoning/REASONING_2.0.md` — to the case materials and writes the resulting JSON by hand into the case folder. **There is no LLM SDK, no HTTP call to any LLM provider, and no `ANTHROPIC_API_KEY`/`OPENAI_API_KEY`-shaped code anywhere in the repository** [CODE] (confirmed by `requirements.txt` and by `grep` across all `.py` files, see §8/§24/§25). The "AI" in the pipeline is entirely outside the codebase's runtime: it is an interactive coding-assistant session (this one) that reads the prompt files as instructions and writes JSON by hand, checked afterwards by deterministic Python (`CHECK_EXTRACTION.py`, `CHECK_REASONING.py`, `SCORE.py`). This is the single most important architectural fact for any OpenAI/Anthropic migration audit: there is no provider-specific SDK code to migrate in the pipeline core — the dependency is on a human/agent operating a CLI tool outside this repo, governed by prose specification files.

Everything the code computes deterministically (weather-derived growing-degree-days, yield estimates, a 14-factor confidence score, date-based applicability rules) is implemented in plain Python with no model involvement, per an explicit project rule ("достоverность считает код, не модель" — confidence is computed by code, never by the model) [DOC] `CLAUDE.md:117-118`, enforced by `reasoning/SCORE.py`.

Current state: actively developed (136 commits since 2026-08-20, see §3), pre-production/pilot. The bot, dashboard, backup, and monitoring subsystems are deployed and operating on a single Linux server plus a macOS workstation used for the manual analysis half of the pipeline; there is no containerization, no CI/CD, and no automated deployment — everything is `systemd` units and shell one-liners installed by hand (§17).

---

## 2. Project Purpose

Domain problem: a Russian agrochemical distributor (ООО «ЕвроАгроКемикалс») wants to offer prospective and existing customers (farms) a fast, low-cost agronomic diagnosis service — "send photos of your field problem, get a written expert opinion" — as a lead-generation and customer-service tool, without requiring an agronomist to travel to every field.

User: a farm representative ("хозяйство") who messages a MAX bot with photographs of a crop problem (pest, disease, abiotic damage), optionally a voice note describing what they see, and a few free-text facts (crop, region, farm name). The bot is deliberately minimal in what it asks for up front [CODE] `bot.py:69-90` (`GREETING`, `HOW_TO_SHOOT`) — most agronomic detail is expected to arrive as free text/voice, not structured form fields.

Output/business result: a two-part PDF deliverable — a full report ("заключение", unlimited length, soft target 6 pages, `template/zakluchenie.html.j2`) and a one-page "decision sheet" ("лист решения", `template/list.html.j2`) — delivered back into the same MAX chat, gated by manual human approval (`APPROVED` marker) before it is sent [CODE] `intake.py:1392,1445-1481`. A secondary, faster "screening" product exists for single-photo, minute-scale triage before a full case is opened [DOC] `RUNBOOK.md:13-56`, `screening/SCREENING_1.0.md`.

The stated business metric is "average number of agronomist corrections per document, classified by type," tracked in `RUNBOOK.md`'s "Журнал" section, with the explicit goal of approaching zero before opening client-facing self-service access [DOC] `CLAUDE.md:150-155`. This confirms the product is still in an expert-in-the-loop verification phase, not yet fully autonomous.

---

## 3. Current Status

**Maturity: pilot / pre-production, actively iterated daily.** Not a prototype (it has real customer-facing delivery, backups, monitoring, and a dashboard) but not hardened production either (no containerization, no CI, secrets in a single `.env`, one production server).

Git activity [CODE] (`git log`):
- Repository age: first commit 2026-08-20; current HEAD `1647df2` dated 2026-09-06 — **17 days of history, 136 commits**, i.e. roughly 8 commits/day.
- Commits in the last 30 days: 136 (the entire history — repo is younger than 30 days).
- Commits in the last 90 days: 136 (same reason).
- Working tree at generation time: 23 untracked files, 0 modified tracked files (`git status --short`). Untracked files are exclusively new planning/task/audit Markdown documents (`AUDIT2.md`, `AUDIT3_adversarial.md`, `TASK_*.md`, etc.), one new standalone script `agroscan.py` (unrelated lead-generation scraper, see §4), and a new `experiments/visual-v2/BRIEF_visual_v3.md`/`FIX_visual_v3_1.md` pair — i.e. in-flight planning artifacts, not code changes to the running pipeline.

What works (evidenced by passing regression scripts and by `RUNBOOK.md` describing them as routine): photo/voice/text intake via MAX bot; EXIF-based geo/date resolution; Open-Meteo weather and yield/vegetation calculations; 14-factor confidence scoring and date-based applicability; two-template (v1/v2) PDF rendering with deterministic page-length truncation; delivery with retry/backoff and stuck-case detection; hourly + post-delivery backups with restore verification; a read-only ops dashboard; liveness monitoring (process crash, `/health` endpoint, delivery-loop heartbeat); outcome feedback collection; an outbound data-minimization package builder for a not-yet-provisioned second server.

What is explicitly incomplete or known-fragile, per the project's own tracking file `TAILS.md` (21 open items as of generation time) [DOC] `TAILS.md`:
- `refbook/corn.yaml` and `refbook/sunflower.yaml` are filled from the model's general knowledge (`src: memory`), not verified against an authoritative source; `cultivars: {}` is empty in both, so hybrid-specific maturity-group lookup (needed for the vegetation/yield sections) never fires even when data is otherwise complete [DOC] `TAILS.md:21-30`, [CODE] `refbook/corn.yaml:121`.
- Only two crops (corn, sunflower) have any reference data; cereals/other crops always fall back to a "protocol, not a number" state in `CROPCALC.py` [CODE] `CROPCALC.py:96-104,156-171`.
- Several validation gaps are known and unclosed: no automated check that `crop_identified: false` suppresses recommendation sections [DOC] `TAILS.md:39-42`; no confidence-weighted threshold on `crop_identified`/`phase_identified` flags [DOC] `TAILS.md:58-61`; no `CHECK_SCORE.py` at all (applicability day-thresholds and confidence weights are unverified by any test) [DOC] `TAILS.md:70-74`.
- One real case (`nut_saratov`) suffered accidental data loss during test-isolation development on 2026-09-04 and was only partially recoverable; its English-translated artifacts are permanently lost [DOC] `TAILS.md:151-167`.
- The commercial/free-tier licensing status of the Open-Meteo weather data (non-commercial-use license vs. a document sold to a paying customer) is flagged as an open **business**, not technical, question [DOC] `TAILS.md:11-19`, `weather.py:26-32`.
- `cases/` — the actual per-customer working data — exists as two independent, non-synchronized directories on two different machines (a Linux server and a macOS workstation) with no code-level sync between them; transfer is manual (`scp`/`rsync` by hand, not scripted) [DOC] `TAILS.md:169-220`. This is a significant multi-instance/state-sharing gap, elaborated in §27.

---

## 4. Repository Map

Full top-level tree, generated by `find` excluding `.git`, `.venv`, `__pycache__`, `cases/`, `dashboard/.cache`, `experiments/visual-v2/out` (rendered artifacts) and `.DS_Store` files — all excluded because they are either VCS-internal, a Python virtualenv (never committed, see `.gitignore:5`), a decoy customer-data directory (never committed, `.gitignore:3`), or generated render output.

```
AUTOMATIZATION/
├── CLAUDE.md                    principles/rules for any AI agent working in this repo
├── RUNBOOK.md                   the literal step-by-step procedure to process one case
├── TAILS.md                     open technical debt log (21 entries at generation time)
├── SCREENING_LOG.md             per-screening manual log (append-only, referenced by RUNBOOK)
├── SPEC_full_diagnostics.md     domain spec for yield/vegetation formulas (§5 referenced by CROPCALC.py)
├── setup.sh                     one-shot environment bootstrap (venv, system libs, fonts)
├── requirements.txt             pinned Python dependencies (pip, no lockfile beyond pins)
├── .env                         secrets: MAX_BOT_TOKEN, OWNER_USER_ID (not committed; read via python-dotenv)
├── bot_config.yaml              runtime-tunable thresholds for bot.py/intake.py (not secret)
├── outbound_config.yaml         whitelist config for the second-server data package (outbound.py)
├── backup_config.example.yaml   template; real backup_config.yaml is gitignored (per-machine paths)
├── geo_cache.json               committed cache of geocoding lookups (grows over time, versioned)
├── webhook.log                  raw MAX webhook log (gitignored; logrotate configured separately)
├── bot.py                       FastAPI app: MAX webhook endpoint, thin dispatcher over intake.py
├── intake.py                    core bot logic: draft accumulation, case assembly, delivery loop,
│                                 approval, outcome survey, heartbeat/housekeeping (1513 lines)
├── outcome.py                   schema/helpers for the post-delivery outcome-feedback JSON
├── mark_analysis_started.py     writes the ANALYSIS_STARTED marker (manual RUNBOOK step 3)
├── notify_failure.py            systemd OnFailure= hook: direct MAX message on crash
├── subscribe.py                 one-off script to (re)register the MAX webhook subscription
├── resize_photos.py             cross-platform photo downscaling + unconditional EXIF stripping
├── exif_extract.py              reads survey date + GPS from raw EXIF before stripping
├── transcribe.py                local speech-to-text for voice notes (faster-whisper)
├── geo.py                       resolves field coordinates + survey date (EXIF > attachment > geocode)
├── weather.py                   Open-Meteo ERA5-Land daily weather fetch + local cache
├── CROPCALC.py                  deterministic yield + vegetation (growing-degree-day) calculations
├── build_case.py                merges reasoning.json + score.json + extraction.json into case.json
├── gaps.py                      "what would raise the confidence score" ladder (reuses SCORE.py weights)
├── outbound.py                  builds a privacy-scrubbed data package for a not-yet-provisioned 2nd server
├── backup_cases.py              tar+manifest snapshot of cases/ to one or more destinations
├── verify_backup.py             restore-verification: unpack latest snapshot, diff against manifest
├── httpx_body.py                shared helper: raise HTTPStatusError with response body attached
├── agroscan.py                  UNRELATED standalone lead-gen web scraper (cold-call list enrichment);
│                                 not imported by, and does not import, any pipeline module
├── extraction/
│   ├── EXTRACTION_2.0.md        prompt spec for pass 1 (photo/voice → structured observations)
│   └── CHECK_EXTRACTION.py      deterministic validator for extraction.json
├── reasoning/
│   ├── REASONING_2.0.md         prompt spec for pass 2 (extraction+score+cropcalc → diagnosis versions)
│   ├── CHECK_REASONING.py       deterministic validator for reasoning.json
│   └── SCORE.py                 confidence (14 weighted factors) + applicability (date-lag rules)
├── screening/                   separate, lighter "one-minute answer" entry point (no full RUNBOOK)
│   ├── SCREENING_1.0.md, TRANSLATE_SCREENING.md, build_screening.py,
│   └── CHECK_SCREENING.py, CHECK_EN_SCREENING.py
├── i18n/                        Russian/English report translation
│   ├── ru.yaml, en.yaml, glossary.yaml, loader.py, units.py, TRANSLATE_2.0.md, CHECK_EN.py
├── template/                    Jinja2 + WeasyPrint PDF rendering
│   ├── render.py                 orchestrates truncation cascade + WeasyPrint HTML→PDF (both templates)
│   ├── case_schema.py            pydantic contract for case.json (Case model)
│   ├── artifacts.py               post-processing scrub of leaked internal field names/ids
│   ├── zakluchenie.html.j2 / zakluchenie_v1.html.j2 / list.html.j2 / screening.html.j2
│   ├── case_sample.json, fonts/, TEMPLATE_MAX.pdf, TEMPLATE_MIN.pdf (layout reference samples)
│   ├── CHECK_executor.py, CHECK_artifacts.py
├── refbook/                      reference data: corn.yaml, sunflower.yaml (both src: memory)
├── fixtures/                     versioned golden-file fixtures for the CHECK_*.py scripts
├── dashboard/                     separate read-only FastAPI ops UI (own systemd service, port 8080)
│   ├── app.py, data.py, config.py, health.py, thumbs.py, templates/*.html.j2, static/style.css
├── deploy/                        systemd unit files + logrotate config (installed by hand on server)
│   ├── agropipe-bot.service, agropipe-bot-notify.service, agropipe-dashboard.service,
│   ├── agropipe-bot.logrotate, mac/com.agropipe.backup.plist (macOS launchd for backups)
├── tools/
│   └── rerender_cases.sh         batch re-render all existing cases with the current template
├── experiments/visual-v2/        template-design sandbox: fixtures, its own render.py, .out/ (untracked)
├── cases/                         PER-CASE WORKING DATA — gitignored entirely, not in repository
└── CHECK_*.py (repo root)         cross-cutting regression scripts: CHECK_bot_draft.py, CHECK_dashboard.py,
                                    CHECK_outbound.py, CHECK_photo_exif.py, CHECK_CROPCALC.py
```

Excluded from the tree above and from all further analysis: `.git/` (VCS internals), `.venv/` (Python virtualenv, `.gitignore:5`), `__pycache__/` (bytecode cache), `cases/` (customer data, `.gitignore:3`), `dashboard/.cache/thumbs/` (generated image cache), `experiments/visual-v2/out/` (generated render output, contains PDFs/JPEGs), `.DS_Store` files, `webhook.log` and `heartbeat.txt` (runtime logs/markers, gitignored).

No monorepo structure and no sub-projects in the polyrepo sense: everything is one Python package rooted at the repository root, imported by bare module name (`import intake`, `import outbound`, etc.), with `sys.path.insert(0, ...)` used in several scripts to reach sibling packages (`extraction/`, `reasoning/`, `i18n/`, `template/`) [CODE] e.g. `build_case.py:23-25`, `gaps.py:16`, `template/render.py:58`. The one exception is `dashboard/`, a proper Python package (`dashboard/__init__.py` present) importing the root modules (`outcome`, `outbound`) by absolute name — it runs as its own process but shares the same virtualenv and codebase, not a separate deployable unit in the polyrepo sense.

`agroscan.py` is a standalone, self-contained script (uses `requests`/`BeautifulSoup`, not in `requirements.txt`) for enriching a cold-call company list for sales outreach. It shares no imports, no data format, and no runtime with the agronomic pipeline; it is effectively a separate, unrelated tool that happens to live in the same repository.

---

## 5. Runtime Architecture

Two long-running server processes, both FastAPI/uvicorn, both installed as independent `systemd` units on one Linux server (`/home/nikita/agropipe`), plus manual/interactive processes on a separate macOS workstation for the analysis half of the pipeline. There is no container runtime, no orchestrator, and no service mesh — process supervision is `systemd` alone [CODE] `deploy/agropipe-bot.service:1-19`, `deploy/agropipe-dashboard.service:1-15`.

```mermaid
graph TB
    subgraph "MAX messenger platform (external, RU)"
        MAX["platform-api2.max.ru"]
    end

    subgraph "Linux server (agropipe), systemd-supervised"
        BOT["agropipe-bot.service\nuvicorn bot:app :8000\nWebhook receiver + delivery loop"]
        DASH["agropipe-dashboard.service\nuvicorn dashboard.app:app :8080\n(127.0.0.1 only, read-only)"]
        NOTIFY["agropipe-bot-notify.service\n(oneshot, OnFailure= trigger)"]
        CASES[("cases/ on local disk\n(flat-file 'database')")]
        HB["heartbeat.txt"]
        CRON["cron: backup_cases.py hourly"]
    end

    subgraph "macOS workstation (manual analysis half)"
        AGENT["Claude Code session\n(applies EXTRACTION_2.0.md / REASONING_2.0.md by hand)"]
        MCASES[("cases/ — SEPARATE, unsynced copy")]
        LAUNCHD["launchd: backup_cases.py hourly"]
    end

    subgraph "External services"
        OM_ARCHIVE["archive-api.open-meteo.com"]
        OM_FORECAST["historical-forecast-api.open-meteo.com"]
        OM_GEO["geocoding-api.open-meteo.com"]
        SSH_BACKUP["~/backups/agropipe_cases*\n(rsync backup targets)"]
    end

    MAX <--webhook POST /webhook--> BOT
    BOT --uses--> CASES
    BOT --GET /health--> UPTIMEROBOT["external uptime monitor\n(operator sets up manually)"]
    BOT -.OnFailure=.-> NOTIFY
    NOTIFY --direct API call--> MAX
    BOT --writes hourly--> HB
    CRON --tar+rsync--> SSH_BACKUP
    DASH --reads only--> CASES
    Operator["Nikita (browser via ssh -L tunnel)"] -->|8080 via ssh tunnel| DASH

    AGENT <-->|manual copy: scp/rsync, NOT scripted| CASES
    AGENT --runs geo.py/weather.py/CROPCALC.py--> OM_ARCHIVE
    AGENT --> OM_FORECAST
    AGENT --> OM_GEO
    LAUNCHD --tar+rsync--> SSH_BACKUP
    AGENT --writes--> MCASES
```

Ports: `bot.py` binds `127.0.0.1:8000` [CODE] `deploy/agropipe-bot.service:14`; `dashboard/app.py` binds `127.0.0.1:8080` [CODE] `deploy/agropipe-dashboard.service:9`, explicitly never exposed publicly — access is only via an SSH tunnel (`ssh -L 8080:127.0.0.1:8080 agropipe`) [DOC] `RUNBOOK.md:806-811`; there is no authentication in the dashboard itself, the SSH key is the entire access control [DOC] `RUNBOOK.md:803-804`. A reverse proxy is referenced in documentation (must forward `/webhook` and `/health` publicly for `bot.py`) [DOC] `RUNBOOK.md:912-914` but **no nginx/traefik/Caddy configuration file exists in the repository** [UNVERIFIED] — its configuration lives entirely outside this repo, on the server, undocumented in-repo beyond the requirement that it exist.

Process interdependency: `agropipe-bot.service` internally runs two concurrent `asyncio` tasks in one process — the webhook HTTP handler and `intake.run_delivery_loop` (polling every 45s) plus `intake.run_heartbeat_watchdog` (checking every 600s) — all sharing one `httpx.AsyncClient` instance [CODE] `bot.py:105-119`. `agropipe-dashboard.service` is fully independent; its docstring states explicitly that a crash in one must not take down the other [CODE] `dashboard/app.py:6-8`. `agropipe-bot-notify.service` is a `oneshot` unit triggered exclusively by `systemd`'s `OnFailure=` on the bot service, never invoked from application code [CODE] `deploy/agropipe-bot.service:8`, `deploy/agropipe-bot-notify.service:1-11`.

---

## 6. End-to-End Pipeline

This is the result of Phase 3 tracing, following the single most common path — a farmer submitting a case through the MAX bot, through to the customer receiving a PDF. A second path (manual case creation for demo/test cases, bypassing the bot entirely) is also traced, more briefly, since it shares the entire analysis half of the pipeline.

### 6.1 Primary path: bot-submitted case → delivered PDF

| # | Stage | File : Function : Line | Input | Output | Persisted at |
|---|---|---|---|---|---|
| 1 | Webhook receives MAX update | `bot.py:606-624` `webhook()` | HTTP POST JSON body | dispatch by `update_type` | `webhook.log` (raw, `bot.py:100-102`) |
| 2 | Attachment/text ingestion into draft | `bot.py:330-473` `handle_message_created()`, `bot.py:219-280` `_ingest_attachments()` | MAX attachments/text | photo/voice bytes, text | `cases/_draft/<user_id>/{photos/*.ext, voiceN.ext, text.txt, meta.json}` — `intake.py:369-389,345-349` |
| 3 | User taps "Отправить" (submit) | `bot.py:493-604` `handle_message_callback()` (payload `SUBMIT_PAYLOAD`) | draft dir + button press | validated photo count ≥3 (`intake.py:162`); optional one-time required-fields reprompt (`bot_config.yaml:50-62`) | — |
| 4 | Case assembly | `intake.py:697-741` `assemble_case()` | draft dir | new `cases/<YYYY-MM-DD>_<NNN>/` | case dir created, `intake.py:701-704` |
| 4a | Photo copy + EXIF extraction (before stripping) | `intake.py:598-629` `_collect_photos()`, `exif_extract.py:53-88` `read_one()` | raw draft photo bytes | per-photo date/GPS | `cases/<id>/photo_exif.json` — `exif_extract.py:128-139` |
| 4b | EXIF stripped, photo downscaled to 1120px | `resize_photos.py:25-39` `resize_one()` | copied photo | stripped/resized JPEG | overwritten in place under `cases/<id>/photos/` |
| 4c | Voice normalized to mp3 | `intake.py:632-637` `_collect_voice()`, `_ensure_mp3()` (`intake.py:590-596`, shells out to `ffmpeg`) | draft voice file | `voice.mp3` | `cases/<id>/voice*.mp3` |
| 4d | `intake.md` rendered | `intake.py:662-694` `_render_intake_md()` | draft meta + any answered required fields | questionnaire text file, mostly "не заявлено" placeholders except what the bot explicitly asked | `cases/<id>/intake.md` |
| 5 | Owner notified case is assembled | `intake.py:723-737` (`notify_owner`) | case_id, counts | MAX text message to `OWNER_USER_ID` | `cases/<id>/NOTIFIED_ASSEMBLED` marker |
| 6 | *(Manual, RUNBOOK step 1)* Voice transcription | `transcribe.py:30-39` `transcribe()` — local `faster-whisper`, model `medium`, CPU | `voice.mp3` | Russian transcript | `cases/<id>/voice.txt` |
| 7 | *(Manual, RUNBOOK step 2)* `intake.md` hand-completed by operator | — (human edit) | operator's knowledge of the sales call | filled-in crop/farm/field/sowing-date/etc. fields | `cases/<id>/intake.md` (overwritten by hand) |
| 8 | *(Manual, RUNBOOK step 3)* Analysis-started marker | `mark_analysis_started.py:33-42` `mark()` | case dir | idempotent marker | `cases/<id>/ANALYSIS_STARTED` |
| 9 | **Pass 1 — EXTRACTION (no code call)** | operator/agent applies `extraction/EXTRACTION_2.0.md` prompt to photos + `voice.txt` + `intake.md`, using an interactive LLM session (this Claude Code tool) — **not invoked by any function in this repository** | photos, transcript, questionnaire | structured observations JSON | `cases/<id>/extraction.json` (hand-written by the agent, not by a script) |
| 10 | Extraction validated | `extraction/CHECK_EXTRACTION.py:73-212` `check()` | `extraction.json` | pass/fail list | exits nonzero on failure; no file written |
| 11 | Geo + date resolution | `geo.py:255-277` `resolve()`, `geo.py:280-316` `resolve_date()` | `photo_exif.json` → EXIF in `photos/` → `geo_attachment.json` → Open-Meteo geocoding of `extraction.identification.region` | lat/lon + precision + resolved survey date | `cases/<id>/geo.json` (stdout redirected, `RUNBOOK.md:297`) |
| 12 | Weather fetch | `weather.py:139-151` `resolve()`, `weather.py:61-72` `_fetch()` → `archive-api.open-meteo.com` and `historical-forecast-api.open-meteo.com` | lat/lon, sowing date, resolved survey date (auto-read from `geo.json`/`extraction.json`, `weather.py:154-179`) | daily Tmax/Tmin series | `cases/<id>/weather.json` (cache, only refetched if incomplete) |
| 13 | Yield + vegetation calc | `CROPCALC.py:151-237` `calc()`, `CROPCALC.py:390-453` `calc_vegetation()` | `extraction.json`, `weather.json`, `geo.json`, `refbook/<crop>.yaml` | yield range (kg/ha, ±15%) or "protocol" state; GDD/maturity/harvest-window or "protocol" state | `cases/<id>/cropcalc.json` |
| 14 | Confidence + applicability | `reasoning/SCORE.py:71-101` `confidence()`, `SCORE.py:131-162` `applicability()` | `extraction.json` evidence flags, `geo.json` | 0–100 score + band; applicability level from date-lag rules | `cases/<id>/score.json` |
| 15 | **Pass 2 — REASONING (no code call)** | operator/agent applies `reasoning/REASONING_2.0.md` prompt to `extraction.json` + `score.json` + `cropcalc.json` + `refbook/<crop>.yaml` — **photos are never shown to this pass** | four JSON/YAML documents, no images | diagnostic version rows with probabilities, protection scheme, survey protocol, client note | `cases/<id>/reasoning.json` (hand-written) |
| 16 | Reasoning validated | `reasoning/CHECK_REASONING.py:86-304` `check()` | `reasoning.json`, `score.json`, `extraction.json`, `cropcalc.json` | pass/fail list (probability sums, forbidden terms, cross-checked numbers) | exits nonzero on failure |
| 17 | Case document assembly | `build_case.py:307-418` `build()` | `reasoning.json`, `score.json`, `extraction.json`, `intake.md` | merged, pydantic-validated document | `cases/<id>/case.json` |
| 18 | PDF rendering (both documents) | `template/render.py:271-418` `render()`, `template/render.py:510-580` `render_list()` | `case.json` | full report + one-page decision sheet, with deterministic truncation cascade if >6 pages | `cases/<id>/<slug>_zakluchenie.{pdf,html}`, `cases/<id>/<slug>_list.{pdf,html}`; clears `ANALYSIS_STARTED` (`render.py:153-163`) |
| 19 | Human review + approval | operator opens both PDFs, then either `touch cases/<id>/APPROVED` by hand or taps "Одобрить и отправить" in MAX | PDFs | approval marker | `cases/<id>/APPROVED` — `intake.py:801-816` `approve_case()`, triggered from `bot.py:484-490` |
| 20 | Delivery loop picks up approved case | `intake.py:1386-1513` `_deliver_once()`, polled every 45s from `run_delivery_loop` (`intake.py:1314-1341`) | `APPROVED` marker, PDF file | file uploaded, message sent | `cases/<id>/SENDING` → `SENT` (with MAX message id) |
| 21 | Outcome-survey button sent | `intake.py:1476-1481` | — | MAX button message | (state lives in `cases/_outcome_pending/<user_id>.json` once answered) |
| 22 | Post-delivery backup | `backup_cases.run_once()` invoked in a background thread, `intake.py:1491-1494` | `cases/` tree | tar.gz snapshot + sha256 manifest | `~/backups/agropipe_cases/cases_<timestamp>.tar.gz` (off working copy) |

```mermaid
flowchart LR
    A["MAX chat: photos + voice + text"] --> B["bot.py webhook\n(draft accumulation)"]
    B -->|"Отправить" tapped| C["intake.assemble_case()\nEXIF extract → strip → resize"]
    C --> D["cases/&lt;id&gt;/\n(intake.md, photos/, voice.mp3)"]
    D -->|manual: RUNBOOK steps 0-3| E["transcribe.py\nvoice.txt"]
    E --> F["EXTRACTION_2.0.md\n(applied by human/agent, NOT code)"]
    F --> G["extraction.json"]
    G --> H["CHECK_EXTRACTION.py"]
    H --> I["geo.py → weather.py → CROPCALC.py"]
    I --> J["reasoning/SCORE.py\n(confidence + applicability)"]
    G --> J
    J --> K["REASONING_2.0.md\n(applied by human/agent, NOT code)"]
    K --> L["reasoning.json"]
    L --> M["CHECK_REASONING.py"]
    M --> N["build_case.py → case.json"]
    N --> O["template/render.py\n(Jinja2 + WeasyPrint)"]
    O --> P["2 PDFs in cases/&lt;id&gt;/"]
    P -->|human approval: APPROVED marker| Q["intake._deliver_once()\nMAX upload + send"]
    Q --> R["Customer receives PDF in MAX chat"]
    Q --> S["backup_cases.run_once()\n(background thread)"]
```

**Trace note (break in automation, not in tracing):** stages 6–19 (voice transcription through human approval) are not orchestrated by any scheduler, queue, or cron job — they are a documented manual procedure (`RUNBOOK.md`) executed by a human operator using an interactive coding assistant. This is not a gap in this trace; it is the actual, current architecture, and is treated as such throughout this document (see §8 "Orchestration layer").

### 6.2 Secondary path: manually-created case (no bot)

For demo/test cases, or materials transferred from elsewhere, the operator creates `cases/<id>/photos/` by hand [DOC] `RUNBOOK.md:81-85`, runs `resize_photos.py` directly as a CLI (which also extracts EXIF first, `resize_photos.py:51-61`) instead of going through `intake.py`, and hand-writes `intake.md` from a template [DOC] `RUNBOOK.md:191-237`. From RUNBOOK step 1 onward (voice transcription) the path is identical to §6.1 stage 6 onward. This path never touches `bot.py`/`intake.py` and therefore never produces `NOTIFIED_ASSEMBLED`/`APPROVED`/`SENT` markers unless the operator manually delivers the PDF through some other channel — the dashboard's stage-detection logic explicitly accounts for this case (`dashboard/data.py:104-108`, fallback to `intake.md` mtime when `NOTIFIED_ASSEMBLED` is absent).

### 6.3 Tertiary path: screening (not traced in full)

A separate, lighter entry point exists for a single-photo "answer in a minute" product, deliberately outside the RUNBOOK state machine (no slots, no blocking on dates) [DOC] `RUNBOOK.md:13-56`. It shares the case folder (`cases/<id>/photos/`) but runs its own prompt (`screening/SCREENING_1.0.md`), its own validator (`screening/CHECK_SCREENING.py`), and its own single-command build+render (`screening/build_screening.py:37-95`, which directly calls `template/render.py`'s `render_screening()`). Not traced end-to-end here because it duplicates the same "no LLM SDK, human-in-the-loop prompt application" pattern as §6.1 stage 9/15, at smaller scale.

---

## 7. Components and Responsibilities

| Component | Responsibility | Key files | Depends on |
|---|---|---|---|
| MAX bot (webhook) | Receive/ack MAX platform updates, route to intake logic | `bot.py` | `intake.py`, MAX platform API |
| Intake/draft engine | Accumulate multi-message drafts per user, enforce limits, dedupe by hash | `intake.py` (draft functions) | `resize_photos.py`, `exif_extract.py`, `bot_config.yaml` |
| Case assembly | Turn an approved draft into a `cases/<id>/` folder with normalized files | `intake.py:assemble_case`, `_collect_photos/_collect_voice` | `exif_extract.py`, `resize_photos.py` |
| Delivery/approval loop | Poll for approved cases, upload+send PDFs, retry/backoff, stuck detection | `intake.py:_deliver_once,run_delivery_loop` | MAX platform API, `backup_cases.py` |
| Liveness monitoring | Detect process crash, external outage, silently-stalled delivery loop | `bot.py:/health`, `notify_failure.py`, `intake.py:run_heartbeat_watchdog` | `systemd`, external uptime monitor (outside repo) |
| Outcome feedback | Post-delivery survey (3-step MAX button flow), stats | `outcome.py`, `intake.py:handle_outcome_*` | case's `case.json` (leading-version snapshot) |
| Voice transcription | Local speech-to-text | `transcribe.py` | `faster-whisper` (local model, no network) |
| EXIF/geo/date resolution | Extract survey date + GPS before privacy-stripping; resolve authoritative date/coords | `exif_extract.py`, `geo.py` | Open-Meteo Geocoding API |
| Weather | Daily historical weather series with cache | `weather.py` | Open-Meteo Archive + Historical Forecast APIs |
| Deterministic yield/vegetation math | Class-B calculations (never model-estimated) | `CROPCALC.py` | `refbook/*.yaml`, `weather.py` |
| Confidence & applicability scoring | 14-factor weighted score; date-lag-based applicability | `reasoning/SCORE.py` | `geo.json` (optional) |
| Confidence-improvement ladder | "What to close, cheapest first" recommendation | `gaps.py` | `reasoning/SCORE.py` (imports weights, does not duplicate) |
| Extraction prompt + validator | Pass-1 spec and its deterministic gate | `extraction/EXTRACTION_2.0.md`, `extraction/CHECK_EXTRACTION.py` | — |
| Reasoning prompt + validator | Pass-2 spec and its deterministic gate | `reasoning/REASONING_2.0.md`, `reasoning/CHECK_REASONING.py` | `reasoning/SCORE.py` (imports constants) |
| Case document builder | Merge three JSON sources + `intake.md` into the render-ready contract | `build_case.py` | `template/case_schema.py`, `i18n/loader.py`, `gaps.py` |
| Rendering | Jinja2 templating + WeasyPrint HTML→PDF, page-budget truncation, artifact scrubbing | `template/render.py`, `template/artifacts.py` | `template/case_schema.py`, `i18n/*` |
| i18n | Russian/English translation of the *second-pass* output only | `i18n/loader.py`, `i18n/units.py`, `i18n/TRANSLATE_2.0.md`, `i18n/CHECK_EN.py` | — |
| Outbound data-minimization package | Whitelisted, redacted export for a future second (non-RF) server | `outbound.py`, `outbound_config.yaml` | `intake.md` only (not `case.json`) |
| Backup/restore | Multi-destination snapshot + restore verification | `backup_cases.py`, `verify_backup.py` | `backup_config.yaml`, `ssh`/`rsync` |
| Ops dashboard | Read-only status UI, no writes to `cases/` | `dashboard/*` | `outcome.py`, `outbound.py` (constants reuse only) |
| Regression test suite | Deterministic checks over fixtures and sandboxed scenarios | root `CHECK_*.py`, `template/CHECK_*.py`, `extraction/CHECK_EXTRACTION.py`, `reasoning/CHECK_REASONING.py`, `i18n/CHECK_EN.py`, `screening/CHECK_*.py` | `fixtures/`, `experiments/visual-v2/fixtures/` |

---

## 8. Agent / Model Architecture

There is exactly one LLM "agent" concept in this system, and it is **not instantiated by any code**: it is the interactive coding-assistant session (this Claude Code tool, per `CLAUDE.md`'s framing of "who works with the repository") operating under two mutually-exclusive, hand-authored specifications:

1. **Extraction pass** — governed by `extraction/EXTRACTION_2.0.md` (344 lines). Given photographs and a voice transcript, produces `extraction.json`: closed-vocabulary morphological observations, evidence flags, counts, and metadata — explicitly forbidden from naming a pest/disease species, assigning probabilities, or recommending anything [DOC] `extraction/EXTRACTION_2.0.md:17-38`.
2. **Reasoning pass** — governed by `reasoning/REASONING_2.0.md` (418 lines). Given `extraction.json` + `score.json` + `cropcalc.json` + the relevant `refbook/<crop>.yaml` (never the photographs), produces `reasoning.json`: ranked diagnostic version rows with probabilities, a protection scheme, a survey protocol, and a client-facing summary [DOC] `reasoning/REASONING_2.0.md:7-31`.

The separation is architectural, not stylistic: pass 1 never sees diagnostic hypotheses (so it cannot rationalize photos toward a pre-conceived diagnosis) and pass 2 never sees photographs (so it cannot silently re-interpret an image beyond what pass 1 already recorded) [DOC] `CLAUDE.md:11-14`, `RUNBOOK.md:366-368`.

There is no agent framework, no tool-calling loop, no multi-agent orchestrator, and no "merger" component in code — the "merge" of the two passes' outputs happens entirely inside `build_case.py`'s deterministic Python (`build_case.py:307-418`), which is not itself a model call.

**Model selection**: the choice of *which* LLM/model performs the extraction and reasoning passes is made by whoever runs the interactive session, not by any code in this repository — there is no `model=` parameter, no routing table, and no environment variable naming a model anywhere in the codebase [UNVERIFIED beyond: confirmed absent by exhaustive grep, see §9]. `CLAUDE.md` recommends (as operational guidance to the human/agent, not as enforced code) using a cheaper/faster model for rote RUNBOOK execution and a more capable one for prompt/architecture development [DOC] `CLAUDE.md:75-77`.

A third, much smaller "model" is used for translation: `i18n/TRANSLATE_2.0.md` governs a third manual pass that translates *only* `reasoning.json` into English (`case_en.json`/`reasoning_en.json`), never touching `extraction.json` [DOC] `i18n/TRANSLATE_2.0.md` header, `build_case.py:112-115`. This is the same "prompt file + human/agent execution + deterministic checker" pattern as the two main passes, checked by `i18n/CHECK_EN.py`.

---

## 9. LLM Integration

Because no LLM is invoked by code, this section documents the *interface contract* the pipeline expects the human/agent-executed passes to honor, and the deterministic tooling that enforces it — there is no invocation table of `file:line → SDK call` because no such calls exist.

| Prompt / pass | Spec file | Input surface | Output contract | Enforced by |
|---|---|---|---|---|
| Extraction (pass 1) | `extraction/EXTRACTION_2.0.md` | photos (`cases/<id>/photos/*`), `voice.txt`, `intake.md` | `extraction.json` — closed vocabularies for morphotype, event type, evidence-flag values, three-state observation model (`observed`/`checked_absent`/`not_checked`) | `extraction/CHECK_EXTRACTION.py` (regex/set-membership only, no model call) |
| Reasoning (pass 2) | `reasoning/REASONING_2.0.md` | `extraction.json`, `score.json`, `cropcalc.json`, `refbook/<crop>.yaml` — no images | `reasoning.json` — ranked probability rows summing to 100, `refs` traceability to `obs_id`, forbidden-term list (dosages, registration numbers, class-C lab values as numbers) | `reasoning/CHECK_REASONING.py` |
| Translation (pass 3) | `i18n/TRANSLATE_2.0.md` | `reasoning.json` only | `reasoning_en.json`/`case_en.json` — structural parity (same list lengths, same probabilities) with the Russian original | `i18n/CHECK_EN.py` |
| Screening (alternate, minute-scale) | `screening/SCREENING_1.0.md` | photos only, no questionnaire required | `screening.json` | `screening/CHECK_SCREENING.py` |

"Structured output" in this system means: a human/agent is instructed to produce a JSON file matching an informally-specified schema (described in prose inside the `.md` prompt files, cross-checked against `template/case_schema.py`'s pydantic model only at the very end of the pipeline, `build_case.py:434-439`). There is no `response_format`/JSON-mode/function-calling contract with any provider, because there is no provider call. **Tool/function calling**: not present — the "model" never executes code or receives tool results; all computation the model would need (weather, yield, confidence) is precomputed by Python and handed to it as plain JSON input.

**Retries/timeouts/backoff/rate limits/token accounting/context-window management**: none of these concepts appear in the extraction/reasoning code path, because there is no API call to retry or rate-limit. They exist, extensively, for the *unrelated* HTTP integrations: MAX platform API (`intake.py:1119-1147` attachment-not-ready retry with exponential backoff; `intake.py:766` `MAX_DELIVERY_ATTEMPTS = 5`; `intake.py:259-260` in-process 2-msg/sec rate limiter) and Open-Meteo (`weather.py`/`geo.py` catch `httpx.HTTPError` and degrade to an explicit "incomplete"/`None` state rather than retrying — see §19/§20).

**Model routing**: none in code. The only "routing"-shaped decision in the entire codebase is `TEMPLATE_VERSION` (`v1`/`v2`), which selects a *Jinja2 template file*, not a model — read once via `os.environ.get("TEMPLATE_VERSION", "v2")` [CODE] `template/render.py:83-84`.

---

## 10. Data Models and Contracts

The pipeline is a chain of JSON files, each with an informally-versioned `schema` string field and, in most cases, a Python-side deterministic validator. There is no single central schema registry; contracts are enforced at three different levels of rigor:

1. **Pydantic (formal, strict)** — `template/case_schema.py`, a tree of `Strict(BaseModel)` subclasses with `extra="forbid"` (`case_schema.py:28-31`), used for exactly two documents: `case.json` (`Case` model, validated on write by `build_case.py:434-439` and on read by `template/render.py:171-175`) and `outcome.json` (`Outcome` model, `case_schema.py:241-255`, validated in the `CHECK_bot_draft.py` suite, not on the hot write path in `intake.py:finalize_outcome`).
2. **Hand-written regex/set-membership checks (CHECK_*.py)** — `extraction.json` and `reasoning.json` (the two model-authored documents) are *not* pydantic-validated at all; they are checked by bespoke Python walking the dict tree (`extraction/CHECK_EXTRACTION.py:73-212`, `reasoning/CHECK_REASONING.py:86-304`) for closed-vocabulary membership, cross-references between `obs_id`s, forbidden substrings, and numeric consistency against `cropcalc.json`.
3. **No validation at all** — `geo.json`, `weather.json`, `cropcalc.json`, `photo_exif.json` are plain `dict`s produced and consumed by trusted first-party code only; their "schema" is a `schema` string convention (e.g. `"agro.weather/v1.0"`, `weather.py:123`) documented in module docstrings but not machine-checked.

Inter-stage contracts (what crosses each boundary, verbatim from the trace in §6):

| From → To | Contract | Where enforced |
|---|---|---|
| photos/voice → `extraction.json` | closed morphotype/event-type/evidence-flag vocabularies; three-state observation model | `extraction/CHECK_EXTRACTION.py` |
| `extraction.json` → `geo.json`/`weather.json`/`CROPCALC.py` | `identification.region.value`, `timing.date_survey.value`, `field_context.sowing_date.value`, `counts[]` (metric-keyed) | consumer code reads with `.get()` defaults, no schema enforcement |
| `extraction.json` + `score.json` + `cropcalc.json` → `reasoning.json` | version rows must sum to 100%, must reference real `obs_id`s, yield/vegetation numbers must match `cropcalc.json` exactly (to a rounding tolerance) | `reasoning/CHECK_REASONING.py:69-160` |
| `reasoning.json` + `score.json` + `extraction.json` → `case.json` | pydantic `Case` model, `extra="forbid"` | `build_case.py:434-439`, `template/render.py:171-175` |
| `case.json` → PDF | same pydantic model, re-validated at render time in case the file was hand-edited or built by an older `build_case.py` | `template/render.py:171-175` |

`template/case_schema.py`'s own docstring documents that this pydantic layer *replaced* an earlier, weaker "compare key sets" script (`CHECK_fixtures.py`, still present in `experiments/visual-v2/`) specifically because the older approach didn't catch type/shape errors in nested fields [DOC] `template/case_schema.py:12-16`.

---

## 11. State and Persistence

There is no database. State is entirely file-based markers and JSON documents inside `cases/<id>/`, functioning — by the project's own explicit framing — as "a database, just laid out in folders," with an intended future migration to Postgres [DOC] `CLAUDE.md:60-62`.

Case lifecycle is reconstructed by the dashboard purely from marker-file presence, in latest-wins order (`dashboard/data.py:82-108`, `case_stage()`), not from any explicit status field:

```mermaid
stateDiagram-v2
    [*] --> черновик: draft accumulating (cases/_draft/&lt;user_id&gt;/)
    черновик --> принят: assemble_case() writes NOTIFIED_ASSEMBLED
    принят --> в_разборе: mark_analysis_started.py writes ANALYSIS_STARTED
    в_разборе --> собран: template/render.py writes *_zakluchenie.pdf (clears ANALYSIS_STARTED)
    собран --> одобрен: human writes APPROVED (touch, or MAX button)
    одобрен --> отправлен: intake._deliver_once() writes SENT
    собран --> застрял: STUCK (delivery interrupted mid-flight, ambiguous outcome)
    одобрен --> застрял: STUCK (5 failed delivery attempts, or interrupted send)
    застрял --> одобрен: human clears STUCK via retry_stuck_case()
    отправлен --> [*]
    в_разборе --> NEEDS_REVIEW: build_case.py/render.py find a missing photo file or date mismatch (blocks delivery, does not change stage)
```

Marker files observed in `cases/<id>/`, each written by exactly one function [CODE, all cross-referenced above in §6 and §7]: `NOTIFIED_ASSEMBLED`, `ANALYSIS_STARTED`, `NEEDS_REVIEW`, `APPROVED`, `NOTIFIED_AWAITING_APPROVAL`, `SENDING`, `STUCK`, `SENT` (JSON payload with MAX message id), `delivery_attempts.json`, `outcome.json`, `PRIVACY_REVIEW_REQUIRED`/`.privacy_reviewed` (outbound-package gate only), `PHOTOS_FACE_CHECK_NOTE` (one-time, non-blocking), `outbound_token.json` (pseudonym mapping, never leaves the first server), `.stale_notified`/`.outcome_reminder_sent` (notification-dedup markers).

Draft-level state (pre-case, `cases/_draft/<user_id>/`): `meta.json` (photo/voice/text counters, `greeted`/`awaiting_fields`/`awaiting_recount` flags — `intake.py:329-336`), `photo_hashes.json` (sha256 dedup set, `intake.py:352-366`), plus two synthetic sibling folders that are *not* per-user drafts: `_last_case/<user_id>.json` (30-minute "append window" marker, `intake.py:448-475`) and `_stale/` (archived abandoned drafts, `intake.py:400-422`). `cases/_outcome_pending/<user_id>.json` tracks in-progress outcome-survey state across bot restarts (`intake.py:867-896`).

Ephemeral vs. must-survive-restart: `_user_locks` (in-process `asyncio.Lock` dict, `intake.py:317-322`) and `_last_attempt`/`_notify_send_times` (in-process rate-limit/backoff state, `intake.py:259-260,759`) are process-memory only and reset on restart — a restart mid-delivery is explicitly handled by treating a leftover `SENDING` marker as ambiguous and escalating to a human (`intake.py:1413-1426`), not by silently retrying (risk of duplicate delivery). Everything else listed above is a file and survives restart by construction.

---

## 12. Storage and File Flow

All storage is local POSIX filesystem — no object storage (S3/MinIO), no blob service. Three logical roots:

- **`cases/<id>/`** — the working data for one case: `intake.md`, `photos/*.{jpg,png,webp}` (EXIF-stripped after extraction, capped at 1120px longest side, `resize_photos.py:21,25-39`), `photos/_print/` (a second, further-downscaled 700px/JPEG-quality-78 copy generated lazily by the renderer purely to shrink PDF weight, `template/render.py:100-129`), `voice*.mp3`, `voice*.txt`, then the JSON chain (`photo_exif.json`, `extraction.json`, `geo.json`, `weather.json`, `cropcalc.json`, `score.json`, `reasoning.json`, `case.json`, optionally `case_en.json`/`reasoning_en.json`), then the two PDF/HTML output pairs, `NOTES.md`, and the marker files from §11.
- **`cases/_draft/<user_id>/`** — pre-assembly accumulation area, cleared (`shutil.rmtree`) once a case is assembled (`intake.py:718`).
- **Backup destinations** (`~/backups/agropipe_cases/` by default, or as configured in the gitignored `backup_config.yaml`) — tar.gz snapshots + sha256 manifests + excluded-patterns sidecar, explicitly kept *outside* the working copy so that deleting the repo directory cannot also destroy the backups [DOC] `RUNBOOK.md:619-621`.

File size/limit controls: `MAX_ATTACHMENT_BYTES = 20 MiB` per file, `MAX_DRAFT_FILES = 40`, `MAX_DRAFT_TOTAL_BYTES = 150 MiB`, `MAX_DRAFT_PHOTOS = 20`, `MAX_CASES_PER_USER_PER_DAY = 5` [CODE] `intake.py:162-178`. Downloads are streamed with an early abort on `content-length` or accumulated-byte overflow, not buffered fully into memory first [CODE] `intake.py:226-245`.

Lifecycle: photo bytes exist in three states in sequence — original bytes in MAX's own storage (never persisted raw beyond the download step) → briefly on disk with EXIF intact (`intake.py:_collect_photos`, read once by `exif_extract.read_one`) → permanently on disk EXIF-stripped and downscaled. `CHECK_photo_exif.py` exists specifically because this "stripped" claim was found to be false in practice on 2026-09-05 (every photo in `cases/` at the time still carried EXIF) [DOC] `CHECK_photo_exif.py:6-12` — a `resize_one()` docstring claim that turned out not to match behavior until this fix; see §29.

**`cases/` is explicitly excluded from git** (`.gitignore:3`) by design — it holds personal data (farmer names, field photos) that must never enter commit history [DOC] `CLAUDE.md:78-79`. This makes the tar+manifest backup system in `backup_cases.py`/`verify_backup.py` the *only* durability mechanism for this data (§20 elaborates on the near-miss incident that motivated it).

---

## 13. API Layer

The only inbound HTTP API surface in the entire system is the two-endpoint MAX webhook receiver and two-endpoint dashboard status pages/health checks; there is no REST/GraphQL API intended for third-party or programmatic client use.

| Method | Path | Handler (file:line) | Request model | Auth | Sync/Async |
|---|---|---|---|---|---|
| GET | `/webhook` | `bot.py:124-126` `health()` | none | none | sync |
| POST | `/webhook` | `bot.py:606-624` `webhook()` | raw MAX `Update` JSON, no pydantic model — parsed by `dict.get()` throughout | none (MAX platform trusts by network path / bearer token held by the bot, not verified inbound) [UNVERIFIED: no signature/HMAC check found in code] | async |
| GET | `/health` | `bot.py:129-131` `health_check()` | none | none | sync; returns `{"status": "ok", "version": BOT_VERSION}` only, deliberately reveals nothing about cases/clients |
| GET | `/` | `dashboard/app.py:80-83` `home()` | none | none (SSH-tunnel-only) | sync |
| GET | `/cases` | `dashboard/app.py:86-102` `cases_list()` | query params `stage`, `sort` | none | sync |
| GET | `/cases/{case_id}` | `dashboard/app.py:105-113` `case_card()` | path param, path-traversal guarded (`_safe_case_dir`, `app.py:62-71`) | none | sync |
| GET | `/cases/{case_id}/photo/{filename}` | `dashboard/app.py:116-123` | path params, both traversal-guarded | none | sync |
| GET | `/cases/{case_id}/thumb/{filename}` | `dashboard/app.py:126-134` | path params | none | sync |
| GET | `/cases/{case_id}/pdf/{which}` | `dashboard/app.py:137-148` | `which ∈ {zakluchenie, list}` | none | sync |
| GET | `/clients` | `dashboard/app.py:151-155` | none | none | sync |
| GET | `/outcomes` | `dashboard/app.py:158-162` | none | none | sync |
| GET | `/health` (dashboard) | `dashboard/app.py:165-174` | none | none | sync |

No POST/PUT/DELETE route exists anywhere in `dashboard/app.py` — enforced as an explicit regression check, `CHECK_dashboard.py` asserts zero write routes and zero writes to `cases/` [DOC] `RUNBOOK.md:846-849`.

---

## 14. Background Jobs / Queues

**No message broker exists** (no Redis, RabbitMQ, Kafka, Celery, SQS). All "background work" is one of two patterns:

1. **In-process asyncio polling loops**, started once at FastAPI app startup via `lifespan` (`bot.py:105-119`) and running for the life of the process:
   - `intake.run_delivery_loop` (`intake.py:1314-1341`) — polls `cases/*` every `POLL_INTERVAL = 45` s (`intake.py:107`) for approved-but-unsent cases; also runs a less-frequent (`HOUSEKEEPING_INTERVAL = 1200` s, `intake.py:109`) housekeeping pass (disk space, stale cases, abandoned drafts, outcome reminders) and writes an hourly heartbeat.
   - `intake.run_heartbeat_watchdog` (`intake.py:1371-1384`) — checks every `HEARTBEAT_WATCHDOG_INTERVAL = 600` s (`intake.py:119`) whether the above loop's heartbeat has gone stale.
2. **External schedulers invoking one-shot scripts**: `cron` on the Linux server and `launchd` on macOS both call `backup_cases.py` hourly [DOC] `RUNBOOK.md:638-642,772-781`; these scheduler entries are **not defined in the repository** — the crontab line and the `launchd` plist install path are documented in `RUNBOOK.md` as manual, one-time setup steps, and only the `.plist` file itself (`deploy/mac/com.agropipe.backup.plist`) is checked in.

There is no task/job queue with named queues, priorities, worker pools, concurrency limits, or dead-letter handling in the message-broker sense. The closest analogue — delivery retry — is a per-case counter file (`delivery_attempts.json`) with a hardcoded retry cap of 5 (`intake.py:766`) and a fixed 180s backoff (`intake.py:108` `RETRY_BACKOFF`), checked inline in the polling loop, not a queue.

---

## 15. Human-in-the-Loop

This system is human-in-the-loop at more points than almost any other axis of its architecture:

1. **The two LLM passes themselves** (§8/§9) — a human/agent, not code, produces `extraction.json` and `reasoning.json`. This is the deepest and most unusual HITL point: the "model call" *is* a documented manual procedure.
2. **RUNBOOK step-by-step execution** — every step in §6.1 stages 6–18 is a manually-typed shell command per `RUNBOOK.md`, with explicit "look at this with your own eyes" checklists after each script run (e.g. `RUNBOOK.md:264-278` for extraction, `RUNBOOK.md:384-397` for reasoning) that are not automatable — they ask a human to judge things like "does the phase determination actually use the cross-section photo, not just the wide shot."
3. **Case approval gate** — `APPROVED` marker, written either by a literal `touch` command or by the operator tapping a MAX button (`intake.py:801-816`); no case is ever delivered without this, `_deliver_once` explicitly skips any case lacking it (`intake.py:1392`).
4. **`NEEDS_REVIEW` gate** — automatically set by `build_case.py`/`template/render.py` when a referenced photo file is missing or when EXIF/claimed survey dates disagree by more than a day; delivery is blocked until a human investigates and clears it — there is no automated way to clear this marker [CODE] `build_case.py:141-178`, `intake.py:1396-1404`.
5. **`PRIVACY_REVIEW_REQUIRED` gate** (outbound package only) — `outbound.build_package()` refuses to produce a package if free-text heuristics flag possible PII, and only a human calling `outbound.clear_review()` can lift it [CODE] `outbound.py:271-306`.
6. **Post-delivery outcome survey** — a 2–3 step MAX button conversation with the *customer* (not the operator) asking whether the diagnosis was confirmed, implemented as a small explicit state machine in `intake.py:956-1077`.
7. **Refbook curation** — `RUNBOOK.md` explicitly instructs the operator to hand-edit `refbook/<crop>.yaml` whenever a "memory-sourced" pest appears that isn't yet catalogued, as part of routine case closing, not a separate task [DOC] `RUNBOOK.md:591-597`.

Resumption after human intervention is always marker-file-based (remove `STUCK`, write `APPROVED`, call `outbound.clear_review()`) — never a database transaction or API call with rollback semantics.

---

## 16. Report / Artifact Generation

Rendering pipeline: Jinja2 (`Environment` with `StrictUndefined` — any template variable that isn't explicitly supplied raises immediately rather than rendering blank, a deliberate choice documented as catching several past silent-omission bugs [CODE] `template/render.py:304-306,308-320`) → HTML string → WeasyPrint `HTML(string=html, base_url=...).render()` → `doc.write_pdf()` [CODE] `template/render.py:321-323,406-407`. WeasyPrint is the only external rendering binary/library dependency (pure-Python, no headless Chromium, no `wkhtmltopdf`) [CODE] `requirements.txt:56`.

Four templates, two rendering entry points each producing a paired PDF+HTML on disk (HTML kept for debugging, `render.py:406`): `zakluchenie.html.j2` (current, v2) / `zakluchenie_v1.html.j2` (legacy fallback, selected by `TEMPLATE_VERSION=v1` env var) for the full report; `list.html.j2` for the one-page decision sheet (always rendered alongside the full report, never independently — `render.py` docstring, lines 6-10); `screening.html.j2` for the separate screening product.

Deterministic length management — this is the most elaborate piece of non-trivial business logic in the rendering layer, and it is fully described with its 5-step (v1) / 2-step (v2) truncation cascade, hard "never cut" list, and the "6-page soft ceiling, unlimited hard ceiling" policy at `template/render.py:1-44` (module docstring) and traced step-by-step in `template/render.py:325-404`. Truncation never happens in the model output — `reasoning.json` is written with no awareness of page budget [DOC] `CLAUDE.md:198-201`; all cutting is post-hoc, in code, and every cut is recorded in an `omitted_sections` list that is itself rendered into the document so the reader knows content was removed for length, not lost by accident (`template/render.py:326-332`).

Post-processing: `template/artifacts.py` scrubs internal identifiers (`obs_NN`, field names like `extraction`/`memory`/`checked_absent`) that the model sometimes leaks into prose, via a three-layer approach (known-token substitution table → unknown-token detector that only logs, never blocks → the regression test `template/CHECK_artifacts.py`) [CODE] `template/artifacts.py:1-27,275-294`. This is explicitly documented as a symptom patch, with the real fix (prompt wording) tracked separately in `TAILS.md` [CODE] `template/artifacts.py:4-7`.

Fonts (IBM Plex Sans/Mono, `.woff`) are bundled in `template/fonts/` and duplicated in `experiments/visual-v2/fonts/` for sandbox independence [DOC] `RUNBOOK.md:461-464`; `setup.sh:93-127` fetches them from npm on first setup if absent, otherwise expects them to have arrived via `git clone` (they are committed binary assets).

Output location: always alongside `case.json`, inside `cases/<id>/`, named `<culture>_<region>_<date>_zakluchenie.pdf` / `..._list.pdf`, slug computed from the rendered document's own crop/region fields with graceful degradation to the case id if both are empty (`template/render.py:485-507`).

---

## 17. Infrastructure and Deployment

**No Docker, no Docker Compose, no Kubernetes, no CI/CD pipeline, no Infrastructure-as-Code tool (Terraform/Ansible/Pulumi) exists anywhere in this repository.** Not present in repository. Searched: repository root and all subdirectories for `Dockerfile`, `docker-compose*`, `.github/workflows/`, `.gitlab-ci.yml`, `*.tf`, `Makefile`; none found (confirmed by `find`, §4 investigation).

Deployment is entirely manual, `systemd`-based, on a single Linux server, described procedurally in `RUNBOOK.md` and via the unit files under `deploy/`:

- `deploy/agropipe-bot.service` — `uvicorn bot:app --host 127.0.0.1 --port 8000`, `User=nikita`, `WorkingDirectory=/home/nikita/agropipe`, `Restart=always`/`RestartSec=5`, `OnFailure=agropipe-bot-notify.service` [CODE] `deploy/agropipe-bot.service:1-19`. Hardcoded absolute paths (`/home/nikita/agropipe`, the venv's `uvicorn` binary path) — this file is not portable to a different username or install path without manual editing.
- `deploy/agropipe-bot-notify.service` — `Type=oneshot`, runs `notify_failure.py agropipe-bot.service`; documented as installed together with the bot service, never independently enabled [CODE] `deploy/agropipe-bot-notify.service:1-11`.
- `deploy/agropipe-dashboard.service` — same pattern, port 8000 replaced by 8080, no `OnFailure=`.
- `deploy/agropipe-bot.logrotate` — installed manually to `/etc/logrotate.d/agropipe-bot`, weekly rotation, 4-week retention, 20 MiB size cap [CODE] `deploy/agropipe-bot.logrotate:13-22`.
- `deploy/mac/com.agropipe.backup.plist` — macOS `launchd` agent for the workstation-side hourly backup, `RunAtLoad` + `StartInterval`, installed to `~/Library/LaunchAgents/` by hand [DOC] `RUNBOOK.md:767-781`.

Reverse proxy: required (RUNBOOK explicitly instructs adding `/health` to whatever already proxies `/webhook`) but its configuration is **not in this repository at all** [UNVERIFIED — config lives on the server, outside version control].

Cron entries (server) and the crontab line itself are documented as text in `RUNBOOK.md:638-642` but not installed by any script in the repo — `setup.sh` does not touch cron, `systemd`, or `launchd` at all; it only prepares the Python virtualenv, checks system libraries, and does a smoke-test render [CODE] `setup.sh:1-136`.

There is exactly one server (`agropipe`, addressed by an SSH config alias, never a literal IP in the repo) and one developer workstation (macOS) that additionally runs the manual analysis half of the pipeline and its own backup cron via `launchd`. A second server is planned but **not provisioned** — the entire `outbound.py`/`outbound_config.yaml`/`CHECK_outbound.py` subsystem exists solely to have the data-minimization contract ready in advance [DOC] `RUNBOOK.md:512-570`.

---

## 18. Configuration and Environment

Environment variables read anywhere in the codebase [CODE, exhaustive grep for `os.environ`]:

| Variable | Purpose | Required? | Default | Read at |
|---|---|---|---|---|
| `MAX_BOT_TOKEN` | Bearer token for the MAX platform API | **Required** (no default; `KeyError` if missing) | none | `bot.py:31`, `subscribe.py:21`; also read by `notify_failure.py:52` and `backup_cases.py:312` via `.get()` (optional there — those two degrade gracefully) |
| `OWNER_USER_ID` | MAX user id that receives all operator notifications | Optional | `None` (all owner notifications silently disabled, logged once) | `intake.py:105` |
| `WEBHOOK_URL` | Public webhook URL to register with MAX | Optional | `https://agropipeline.ru/webhook` | `subscribe.py:22` |
| `TEMPLATE_VERSION` | Selects `v1` (legacy) or `v2` (current) report template | Optional | `"v2"` | `template/render.py:83` |
| `AGROPIPE_CASES_DIR` | Overrides the `cases/` root (used for load testing / non-default working dir) | Optional | `<repo>/cases` | `dashboard/config.py:18`, `CHECK_outbound.py:43` |
| `AGROPIPE_BOT_SERVICE` | `systemd` unit name the dashboard queries for bot liveness | Optional | `"agropipe-bot"` | `dashboard/config.py:38` |
| `AGROPIPE_WEBHOOK_LOG` | Path override for the fallback liveness check | Optional | `<repo>/webhook.log` | `dashboard/config.py:39` |
| `AGROPIPE_HEARTBEAT_PATH` | Path override for the delivery-loop heartbeat file | Optional | `<repo>/heartbeat.txt` | `dashboard/config.py:46` |

Loaded via `python-dotenv`'s `load_dotenv(HERE / ".env")`, called explicitly and early in every entrypoint that needs it (`bot.py:22`, `notify_failure.py:30`, `subscribe.py:19`), with an explicit in-code comment warning that `import intake` must happen *after* `load_dotenv()` because `intake.py` reads `OWNER_USER_ID` at module-import time — a bug that existed until this ordering was fixed [CODE] `bot.py:24-29`.

No `.env.example` file exists in the repository [UNVERIFIED-confirmed-absent — searched repository root and `find -iname ".env*"`], so there is no in-repo enumeration of required variables to compare against; the table above is derived solely from source reads.

Non-secret, file-based configuration (YAML, versioned in git except where noted):
- `bot_config.yaml` — `ca_bundle` path, five duration thresholds (`draft_abandoned_hours`, `draft_stale_hours`, `stale_case_hours`, `heartbeat_stale_hours`, `outcome_reminder_days`), and the `required_fields` list the bot reprompts for. Read by `intake.py:48-51,54-55` — **absence is fatal** (`SystemExit`, `intake.py:49-50`).
- `outbound_config.yaml` — whitelist/blacklist field lists for the second-server package. Read by `outbound.py:54-58`, also fatal if absent.
- `backup_config.yaml` — per-machine backup destinations; **gitignored** (`.gitignore:9`) because paths and SSH host aliases differ per machine; template committed as `backup_config.example.yaml`. Absence is *not* fatal — `backup_cases.load_destinations()` falls back to one default local destination [CODE] `backup_cases.py:129-130`.
- `refbook/*.yaml` — domain reference data, versioned, hand-maintained.

Validation: there is no Pydantic Settings object or centralized config-validation layer for either environment variables or YAML config — each module reads what it needs with ad hoc `.get()`/`os.environ[...]` calls and either a documented default or an explicit `SystemExit`.

Hardcoded machine/OS/locale assumptions found in code: `CA_BUNDLE` defaults to the Debian/Ubuntu system CA path `/etc/ssl/certs/ca-certificates.crt` [CODE] `intake.py:63`, explicitly noted as not portable to macOS (motivating the separate `max_ca_bundle.pem` file mechanism used by `backup_cases.py`/`notify_failure.py` on the workstation, `backup_cases.py:52-71`); the `Europe/Moscow` timezone is hardcoded for the outcome-reminder "business hours" rule regardless of server locale [CODE] `intake.py:149`; `deploy/*.service` files hardcode the Linux username `nikita` and the absolute path `/home/nikita/agropipe`.

---

## 19. External Dependencies

| Dependency | What for | Criticality | Behavior if unavailable |
|---|---|---|---|
| MAX messenger platform API (`platform-api2.max.ru`) | Inbound material receipt, outbound PDF delivery, all owner/operator notifications | Critical — the entire bot half of the system is unusable without it | `httpx.HTTPStatusError`/`httpx.TimeoutException` caught per-call; delivery marks the case `STUCK` rather than silently losing it (`intake.py:1495-1504`); a TLS failure due to a missing CA bundle is logged loudly once at startup, not retried (`intake.py:66-79`) |
| Open-Meteo Geocoding API (`geocoding-api.open-meteo.com`) | Region-name → lat/lon fallback when no EXIF/attachment coordinates exist | Non-critical, degrades gracefully | On network/parse error, returns `None` (not cached as "not found") so the next case can retry; a genuine empty result *is* cached (`geo.py:196-231`) |
| Open-Meteo Archive + Historical Forecast APIs | Historical daily weather for GDD/yield calculations | Non-critical for report delivery, but blocks the entire vegetation/yield section | On any error, that section's `complete: false`, and downstream code (`CROPCALC.py`) refuses to compute rather than guessing (`weather.py:88-136`) |
| `faster-whisper` local model (`medium`) | Voice transcription | Non-critical to case creation, but blocks having a transcript for the extraction pass | Runs fully offline once model weights are cached by `huggingface_hub`; no network dependency at inference time beyond first-time model download [UNVERIFIED: model download source/caching location not traced in this pass] |
| `ffmpeg` (external binary, not a Python package) | Voice format normalization to mp3 | Required — `subprocess.run(["ffmpeg", ...], check=True)` raises if missing/failing [CODE] `intake.py:594-595` | Case assembly fails; `assemble_case()`'s `except Exception: shutil.rmtree(case_dir)` rolls back the partial case directory rather than leaving a half-built one (`intake.py:706-716`) |
| WeasyPrint (+ Pango/Cairo/HarfBuzz system libraries) | HTML→PDF rendering | Critical — no report can be produced without it | Not caught anywhere; a rendering failure is an unhandled exception, stopping `render.py` |
| `systemd` | Process supervision, crash-notification trigger, dashboard liveness signal | Critical for the "always-on" character of the bot; the dashboard's `bot_status()` explicitly falls back to a webhook-log-freshness heuristic if `systemctl` is unavailable [CODE] `dashboard/health.py:23-41` | — |
| External uptime monitor (UptimeRobot or similar) | Detects total server/network outage, which `systemd` cannot see from inside the dead server | Operator sets this up manually outside the repo; **not present in repository, by design** [DOC] `RUNBOOK.md:920-930` | — |
| `pip`/PyPI | All Python dependencies | Critical at install time only | — |
| npm (only during `setup.sh`, optional) | IBM Plex font download if not already present in `template/fonts/` | Non-critical — `setup.sh` skips this step entirely if fonts are already on disk (expected after `git clone`, since they're committed binaries) [CODE] `setup.sh:93-127` | — |
| `pdftotext`/`pdfinfo` (Poppler utilities) | Used only by `template/CHECK_executor.py` regression test, not by the runtime pipeline | Test-only | — |

---

## 20. Error Handling / Retry / Recovery

The dominant philosophy, stated repeatedly in code comments and `CLAUDE.md`, is: **prefer an explicit, human-visible stuck/incomplete state over any silent guess or automatic retry that could risk a duplicate action** (double-send, double-charge-equivalent). Concretely:

- **MAX delivery**: a per-case `delivery_attempts.json` counter caps automatic retries at 5 (`intake.py:766`); on exhaustion, a `STUCK` marker is written with the last error and a "Повторить" (retry) button is sent to the owner — no further automatic attempts (`intake.py:1080-1098`). A `SENDING` marker left over from a previous, interrupted attempt (crash or timeout mid-send) is treated as genuinely ambiguous — the code does not assume success or failure, it escalates to a human to check with the recipient directly, because re-sending risks a duplicate and giving up risks silently losing a paying customer's report (`intake.py:1406-1426,1495-1504`).
- **MAX attachment-not-ready (async processing on MAX's side)**: a discovered, undocumented API behavior (`400 {"code": "attachment.not.ready"}`) is retried with a fixed exponential backoff schedule `[2, 4, 8, 16, 32]` seconds, separate from and not counted against the delivery-attempt cap (`intake.py:1106-1147`).
- **Weather/geocoding**: never retried automatically; every call is wrapped in a narrow `except (httpx.HTTPError, ValueError)` that records the error string and leaves the affected data as `None`/`incomplete`, explicitly documented as "no caller may backfill missing days from memory or a neighboring year" [DOC] `weather.py:34-36`.
- **Case assembly**: wrapped in `try/except Exception: shutil.rmtree(case_dir); raise` — any failure during photo/voice/intake.md assembly deletes the partially-built case directory (not the user's still-intact draft) and re-raises, letting the caller apologize and ask the user to retry (`intake.py:706-716`, `bot.py:585-599`).
- **Idempotency**: `assemble_case` photo/voice ingestion is hash-deduplicated (`_photo_is_duplicate`, `intake.py:352-366`) specifically because MAX was observed in production to redeliver the same attachment multiple times on client-side retry (a real incident cited in the code comment, `intake.py:357-359`). `mark_analysis_started.py` is idempotent by design — re-running it never resets the "started at" timestamp (`mark_analysis_started.py:14-17,33-37`).
- **Backup**: failure of one destination does not prevent the others from receiving the snapshot; failure of *all* destinations, or degradation of one destination beyond 24 hours, triggers an owner notification via a separate, dependency-light MAX call (not `intake.MaxAPI`, to avoid coupling backup health to the bot's TLS configuration) — see `backup_cases.py:300-410`.
- **Recovery/resume**: nothing in the pipeline is resumable mid-computation in the sense of checkpointing a partial LLM output — because there is no automated LLM call, "resume" only applies to file-based state (a case can be re-entered at any RUNBOOK step by re-running that step's script against the existing `cases/<id>/` folder; every downstream script is idempotent given the same inputs, e.g. `weather.py`'s cache check at `weather.py:139-147`).
- **Data-loss recovery**: `backup_cases.py`/`verify_backup.py` provide the only durability guarantee for `cases/` (which is deliberately outside git). The system was validated against a real accidental-deletion incident: an adversarial test of the sandbox guard briefly disabled the very isolation it was testing and ran `shutil.rmtree` against a real case directory, which was only recoverable because it happened to be duplicated as a rendering fixture elsewhere in the repo — a coincidence the team explicitly does not expect to repeat for a real customer case [DOC] `TAILS.md:151-167`, `RUNBOOK.md:611-617`.

---

## 21. Logging and Observability

No structured logging library (no `structlog`, no JSON logger) and no correlation/trace IDs anywhere in the codebase. Two distinct, deliberately simple mechanisms:

1. **`webhook.log`** (`bot.py:100-102`, function `_log()`) — every inbound webhook body and every significant intake/delivery event is appended as a labeled JSON blob (`--- {kind}\n{json}\n`), opened and closed per write (not held open) specifically so `logrotate` can rotate it without signaling the process (`deploy/agropipe-bot.logrotate:10-12`). It is unstructured for machine parsing (grep-oriented) but complete — it is explicitly the "read by fact, not by assumed format" source of truth [CODE] `bot.py:6-8`. It is rotated weekly, 4-week retention, 20 MiB size cap [CODE] `deploy/agropipe-bot.logrotate`.
2. **`backup_cases.py`'s own `_log()`** (`backup_cases.py:104-107`) — plain timestamped stdout lines, `key=value` pairs, meant for the cron/launchd job's own log redirection, not aggregated anywhere.

Everything else prints via bare `print()` to stdout/stderr — `geo.py`, `weather.py`, `CROPCALC.py`, `build_case.py`, `template/render.py` all emit human-readable progress/warning lines to the terminal a human operator is watching during a manual RUNBOOK run; none of this is captured centrally, because these scripts are run interactively, not as unattended services.

Observability of system health: three independent, deliberately non-overlapping mechanisms, documented in `RUNBOOK.md`'s "Мониторинг живости" section and implemented as described in §19:
- Process crash → `systemd` `OnFailure=` → `notify_failure.py` → direct MAX message (does not depend on the crashed bot itself, `notify_failure.py:2-6`).
- Whole-server/network outage → external uptime monitor (outside the repo) polling `GET /health`.
- Silently-stalled delivery loop (bot process alive, loop not progressing) → in-process heartbeat watchdog (`intake.py:1353-1384`).

Gaps for diagnosis, stated explicitly by the codebase's own authors rather than inferred here: `_housekeeping_once`'s docstring notes that external service outages (Open-Meteo) and `CHECK_*.py` failures are invisible to the running service because those calls happen only during manual RUNBOOK execution, not inside the always-on process [DOC] `intake.py:1150-1156`. There is no metrics/tracing system (no Prometheus, no OpenTelemetry) anywhere in the repository — health is entirely marker-file- and log-line-based.

---

## 22. Testing

No `pytest`/`unittest` framework is used anywhere — `pytest` is not in `requirements.txt`, and no `test_*.py`/`*_test.py` file exists. Instead, every `CHECK_*.py` script is a standalone, `if __name__ == "__main__"`-driven regression runner that returns a nonzero exit code and prints `FAIL  <reason>` lines on failure — designed to be run by a human (or by this agent, per the `CLAUDE.md` workflow rule "run the matching CHECK after every prompt edit, against a fixture") rather than by an automated test runner [DOC] `CLAUDE.md:143-146`.

Test-like assets, by scope:

| Script | Scope | What it covers |
|---|---|---|
| `extraction/CHECK_EXTRACTION.py` | one `extraction.json` at a time | closed vocabularies, three-state observation consistency, forbidden species/hedging/active-ingredient terms, cross-references |
| `reasoning/CHECK_REASONING.py` | one `reasoning.json` (+ siblings) at a time | probability sums, `refs` traceability, forbidden terms, numeric cross-check against `cropcalc.json` |
| `template/CHECK_executor.py` | all `experiments/visual-v2/fixtures/*.json`, both template versions, all three render entry points | commissioning-entity string is present and no wrong-entity leak, including PDF metadata |
| `template/CHECK_artifacts.py` | fixtures + 3 named real cases, v2 template only | no leaked internal field-name/id tokens in rendered text/HTML |
| `CHECK_outbound.py` | 8 named real cases + 3 synthetic cases | outbound package field whitelist, PII-heuristic gate, EXIF-free photo verification (opens actual bytes, does not trust a flag) |
| `CHECK_photo_exif.py` | all `cases/*/photos/` | zero photos carry EXIF |
| `CHECK_dashboard.py` | dashboard app against a synthetic `cases/` tree (via `AGROPIPE_CASES_DIR` override) | zero write routes, path-traversal rejection, all 7 stage classifications |
| `CHECK_bot_draft.py` | full `bot.py`/`intake.py` behavior via a faked `MaxAPI` and a **sandboxed** `cases/` directory | 22 named scenarios (draft/resend/dedup/approve/retry/outcome-survey ×9/heartbeat/notify-failure/sandbox-escape-guard), listed exhaustively at `CHECK_bot_draft.py:172-193` |
| `i18n/CHECK_EN.py` | one `reasoning_en.json` vs. its Russian source (+ optional HTML) | no stray Cyrillic, structural list-length parity, probability parity, unit conversion |
| `screening/CHECK_SCREENING.py`, `CHECK_EN_SCREENING.py` | screening pipeline | analogous, smaller-scope checks |
| `CHECK_CROPCALC.py` | `CROPCALC.py` in isolation | yield/vegetation formula correctness against known fixtures |

Fixtures are split into two trust tiers, both versioned in git: `fixtures/` (repo root — extraction/reasoning/score/cropcalc goldens per real, named case) and `experiments/visual-v2/fixtures/` (fully synthetic + a few real-case snapshots, used specifically for template-rendering regression so that visual changes can be tested without touching real customer JSON) [DOC] `RUNBOOK.md:455-464`.

`CHECK_bot_draft.py` contains the most sophisticated test-isolation mechanism in the repository: a monkeypatched-`open`/`Path.mkdir`/`shutil.rmtree` "sandbox guard" that raises `SandboxEscapeError` if any write operation resolves to the *real* `cases/` directory while the sandbox is active, added after a real incident where an earlier, weaker isolation approach let a test scenario write into (and, once, delete) a real customer case directory [CODE] `CHECK_bot_draft.py:38-51,93-168`, [DOC] `TAILS.md:151-167`. The guard itself is tested by deliberately trying to escape it (`check_sandbox_guard_blocks_escape`).

No mocking of the LLM exists because there is no LLM to mock — extraction/reasoning "test coverage" is instead the deterministic `CHECK_EXTRACTION.py`/`CHECK_REASONING.py` validators run against committed golden JSON files that represent what a correct model output should look like.

Testing gaps, as self-documented in `TAILS.md` (not inferred): no `CHECK_SCORE.py` at all — the confidence-weight table and the 7/14/14/30-day applicability thresholds in `reasoning/SCORE.py` are unverified by any automated check [DOC] `TAILS.md:70-74`; no check that abiotic damage is never routed into `not_damage` instead of a proper versioned object [DOC] `TAILS.md:81-86`; no check for third-party PII leakage into report text (acknowledged as possibly not regex-formalizable at all) [DOC] `TAILS.md:81-86`.

---

## 23. Security / Secrets Boundaries

Secrets inventory (names only, per task instruction — no values read or reproduced): `.env` at repository root, `chmod`-restricted (`-rw-------`, confirmed by `ls -la`), gitignored (`.gitignore:1`), containing `MAX_BOT_TOKEN` and `OWNER_USER_ID`. No `.env.example` exists to cross-check against (§18 gap). `max_ca_bundle.pem` (gitignored, `.gitignore:9`) is not itself secret material (it is a CA bundle plus certifi's public root store) but is treated with the same "prepare once per machine, never commit" discipline as `.env`. `backup_config.yaml` (gitignored) contains SSH host aliases and local paths, not credentials — actual SSH auth relies on `~/.ssh/config` and key-based auth entirely outside the repo.

Auth/authz surfaces:
- **Bot webhook** (`POST /webhook`): no inbound signature/HMAC verification found in `bot.py` [UNVERIFIED — absence confirmed by reading the entire handler; MAX's webhook contract may or may not require one, not determinable from this repo alone]. Effective trust boundary is "whatever the reverse proxy allows through," which is configured outside this repository.
- **Owner-only actions** (approve case, retry stuck case, reprocess commands) are gated by comparing the MAX `user_id` in the incoming callback/message against `OWNER_USER_ID` from `.env` — a single hardcoded numeric ID, not a role system [CODE] `intake.py:278-282`. If `OWNER_USER_ID` is unset, `is_owner()` always returns `False` — a fail-closed default [CODE] `intake.py:281-282`.
- **Outcome survey**: gated by `is_case_sender()`, comparing the responding `user_id` to the `max_user_id` recorded in that case's `intake.md` — i.e., only the person who originally sent the case materials may answer, not the operator [CODE] `intake.py:899-903`.
- **Dashboard**: no application-level authentication at all; the entire access-control model is "bind to 127.0.0.1, require an SSH tunnel" [DOC] `RUNBOOK.md:803-804`. Path-traversal is explicitly guarded for case IDs and filenames (`dashboard/app.py:59-77`), and `CHECK_dashboard.py` specifically tests `..`-style escape attempts.

What appears in logs: `webhook.log` stores the *entire* raw MAX update, including sender names and attachment URLs, unredacted — explicitly by design ("we look at the actual data, not an assumed format," `bot.py:6-8`), which means it accumulates personal data indefinitely absent the logrotate policy; this was flagged as a defect and fixed with the retention policy in `deploy/agropipe-bot.logrotate` (see §29).

Third-party-PII boundary (a named project rule, not just a security nicety): personal data of people other than the case's own contact must never enter the generated report text — an operator/agent rule (`CLAUDE.md:145`) with **no automated enforcement**, acknowledged as such in `TAILS.md:81-86`. The `outbound.py` PII heuristics (phone/INN digit runs, email regex, org-form markers, genitive-case name-near-"field" pattern) exist for the *second-server package* only, not for the primary report text delivered to the customer.

The `cases/`-outside-git policy (§4/§12) is itself a security control: it prevents customer photographs and personal data from ever entering commit history, which would otherwise be effectively permanent and widely distributed (anyone with repo access, forever) [DOC] `CLAUDE.md:82-84`.

---

## 24. OpenAI Dependencies

**Zero.** Exhaustive search (`grep -rniE "openai|gpt-|chat\.completions|api\.openai\.com"` across every `.py`, `.yaml`, and `.md` file, excluding `.venv/`) found no matches. `openai` is not in `requirements.txt`. No code imports an OpenAI client, references an OpenAI model name, or calls an OpenAI-hosted endpoint. There are zero integration points to enumerate.

---

## 25. Anthropic Dependencies

**Zero in application code**, with one contextual exception at the *documentation/process* layer, not the codebase:

1. `CLAUDE.md` (the project's own operating instructions for an AI coding assistant) is written assuming the assistant *is* Claude Code specifically — it references "Claude Code," gives it session-management instructions (`/clear`, `/compact`), and names Sonnet/Opus as the two operating tiers to switch between for routine-execution vs. architecture work [DOC] `CLAUDE.md:75-77`. This is a *process* dependency (which interactive coding tool the human operator uses to run the pipeline), not a *runtime/library* dependency — no Python file imports `anthropic`, no HTTP call targets `api.anthropic.com`, and `anthropic` is not in `requirements.txt`.

Exhaustive search (`grep -rniE "anthropic|claude-|api\.anthropic\.com"` across every `.py` file, excluding `.venv/`) found no code-level matches at all. There are zero code-level integration points to enumerate.

---

## 26. Provider-Agnostic Components

Effectively the *entire* codebase is provider-agnostic, because it contains no LLM-provider-specific code to begin with. More precisely, every component in §7 is provider-agnostic by construction:

- All deterministic computation (`reasoning/SCORE.py`, `CROPCALC.py`, `gaps.py`, `geo.py`, `weather.py`) — pure Python/HTTP-to-non-LLM-services, no model awareness whatsoever.
- The entire bot/intake/delivery/backup/dashboard stack — talks to the MAX messenger platform and the local filesystem only.
- The rendering stack (`template/render.py`, Jinja2, WeasyPrint) — consumes plain JSON (`case.json`), has no concept of "which model produced this."
- The two prompt specification files (`extraction/EXTRACTION_2.0.md`, `reasoning/REASONING_2.0.md`) are themselves provider-agnostic prose — they specify a task and an output contract, not an API call shape. They could be handed to any sufficiently capable multimodal (for extraction) or text (for reasoning) model, human or machine, with no code change, **because no code currently reads them programmatically at all** — a human/agent reads and executes them by hand.

The only place where "which provider" could ever matter is the *out-of-band* choice of which interactive coding-assistant product is used to execute the two prompts — and that choice is made per-session by whoever launches the tool, not encoded anywhere in this repository.

---

## 27. Migration-Relevant Architecture

Per the task's explicit instruction, this section records properties only — no migration plan, no adapter design, no recommendation.

### 27.1 Anthropic-specific coupling

| Aspect | Coupling | File |
|---|---|---|
| SDK/client | None — no `anthropic` package imported anywhere | — |
| Message format | None — no `system`/`messages` parameter shape appears in code | — |
| Tool schema | None — no tool/function-calling definitions exist | — |
| Model parameters | None | — |
| Behavioral coupling | Only at the *process* level: `CLAUDE.md` is written as operating instructions for "Claude Code" specifically, naming Sonnet/Opus as the two model tiers an operator should switch between | `CLAUDE.md:75-77` |

### 27.2 OpenAI-specific coupling

| Aspect | Coupling | File |
|---|---|---|
| SDK/client | None | — |
| `response_format`/JSON mode | None | — |
| Assistants API / tools / embeddings / Whisper | None (speech-to-text is a **local, offline** `faster-whisper` model, not the OpenAI Whisper API) | `transcribe.py` |

### 27.3 Provider-agnostic components

All of §7's component list is provider-agnostic (elaborated in §26). Degree of coupling between "LLM provider" and "domain logic": **there is no code-level coupling to sever**, because the LLM invocation itself is not code — it is a documented human/agent procedure. The domain logic (scoring, yield math, applicability rules, rendering, delivery) has zero abstraction leakage from any LLM provider because it was never written against one.

### 27.4 Where model selection happens

There is no in-repository model-selection decision point. The only "which model" decision is made by a human, outside any code path, when they start an interactive coding-assistant session and (optionally) choose a model tier within it, per the operational guidance in `CLAUDE.md:75-77`. This is categorically different from a `model=` config value or routing table — there is nothing in the repository to point to as "the place where the model is chosen."

### 27.5 Schemas/contracts tied to a specific API's shape

None found. `extraction.json`/`reasoning.json`'s schemas (informally specified in the two `.md` prompt files) are plain, generic JSON object shapes with closed-vocabulary string enums and numeric fields — they do not resemble any provider's native tool-call schema, content-block structure, or structured-output JSON-schema format. `case.json`'s pydantic model (`template/case_schema.py`) is a from-scratch domain schema with no trace of any LLM API's response shape.

### 27.6 Areas that would need an adapter if a provider dependency were introduced

Since no provider dependency exists today, this describes where one *would first appear* if the currently-manual passes were ever automated with a direct API call — stated as a factual observation about the current manual boundary, not a proposed design:

- The point in `RUNBOOK.md` step 3 where the operator/agent is told "take the prompt `extraction/EXTRACTION_2.0.md`, apply it to the photos in `cases/<id>/photos/`" (`RUNBOOK.md:255-258`) is the exact current boundary between "deterministic code" and "human/agent judgment." Any future automation would insert an API call at precisely this point, and again at the equivalent point in step 6 (`RUNBOOK.md:369-371`) for reasoning.
- Both prompt files' informally-specified schemas (§27.5) would need to be formalized (e.g. into a JSON Schema or pydantic model) before they could be handed to any structured-output API — today they exist only as prose plus a downstream regex/set-membership validator.
- `CHECK_EXTRACTION.py`/`CHECK_REASONING.py` currently validate *after the fact*, tolerantly (they report a list of failures, they don't reject-and-retry); an automated caller would need to decide how to handle a validation failure (retry with feedback? hard-fail the case?) — a decision this codebase does not currently have to make, because a human always sees and fixes a validation failure interactively.

### 27.7 Second-server / multi-instance readiness

Explicitly and extensively hardcoded to single-machine, single-operator assumptions, listed here as concrete blockers to running an identical pipeline on a second instance:

| Blocker | File |
|---|---|
| Hardcoded Linux username (`nikita`) and absolute install path (`/home/nikita/agropipe`) in every `systemd` unit | `deploy/agropipe-bot.service:12-14`, `deploy/agropipe-dashboard.service:8-9`, `deploy/agropipe-bot-notify.service:9-10` |
| `CA_BUNDLE` default hardcodes the Debian/Ubuntu system CA path | `intake.py:63` |
| `Europe/Moscow` timezone hardcoded for the outcome-reminder business-hours rule, independent of server locale | `intake.py:149` |
| `uvicorn` console-script shebang bakes in the venv's absolute path at creation time — breaks if the repo directory is ever moved (encountered in practice on the macOS workstation) | [DOC] `RUNBOOK.md:841-845` |
| `cases/` is a **local-disk, single-instance** flat-file "database" with no shared/networked storage backing it — the codebase itself calls this out as needing a future Postgres migration | `CLAUDE.md:60-62` |
| Two independent, non-code-synchronized `cases/` trees already exist today (server vs. macOS workstation) — file transfer between them is manual `scp`/`rsync`, not scripted; `extraction.json`/`score.json`/`reasoning.json`/`case.json`/`geo.json`/`weather.json`/`cropcalc.json` exist **only** on the macOS workstation, never on the server, in current practice | [DOC] `TAILS.md:169-220` |
| In-process `asyncio.Lock` dicts (`_user_locks`) and rate-limiter state (`_notify_send_times`, `_last_attempt`) are per-process memory — running two bot instances behind a load balancer would break the per-user serialization and delivery-attempt bookkeeping these locks/counters currently guarantee | `intake.py:317-322,259-260,759` |
| `geo_cache.json` and `refbook/*.yaml` are plain files read/written without any locking — concurrent writers (e.g. two servers) could race | `geo.py:143-151` |
| Backup destinations and SSH host aliases are per-machine, gitignored config (`backup_config.yaml`) — there is no shared backup target two servers would write to safely without collision (each server's `cases/` is backed up to its own path segment, by convention, not by code enforcement) | `backup_cases.py:125-149` |

### 27.8 State/storage that would need to be shared or synchronized between instances

`cases/<id>/` in its entirety (all marker files, all JSON, all photos/PDFs) — currently the single source of truth for a case's entire lifecycle, read and written by both the bot process and the manual analysis half of the pipeline, with no locking beyond the in-process `asyncio.Lock` per `user_id` (`intake.py:321-322`). `cases/_draft/` similarly. `geo_cache.json` (committed but not currently updated by more than one writer). Any future multi-server design would need to resolve this before a second server could run "the identical pipeline" rather than a data-siloed copy of it — precisely the gap already observed in practice between the current server and macOS workstation (§27.7, and see §3).

---

## 28. Known Technical Debt / Fragile Areas

Sourced primarily from `TAILS.md` (the project's own tracked debt log, 21 entries at generation time) plus `grep` for `TODO`/`FIXME`/`HACK` markers (none found in code comments — the project uses `TAILS.md` as its debt tracker instead of inline markers) [UNVERIFIED-confirmed-absent by grep]. Selected highest-impact items, each already cited with its source location earlier in this document:

- **Reference data provenance**: both `refbook/*.yaml` files are entirely `src: memory` (the model's general knowledge, unverified against any authoritative agronomic source), and `cultivars: {}` is empty in both — meaning hybrid-specific vegetation/yield calculations never actually fire in current practice regardless of how complete the rest of a case's data is [DOC] `TAILS.md:21-30`, [CODE] `refbook/corn.yaml:121`.
- **Untested confidence/applicability core logic**: `reasoning/SCORE.py` — the single component the entire project's credibility rule ("code computes confidence, never the model") rests on — has no dedicated automated test (`CHECK_SCORE.py` does not exist) [DOC] `TAILS.md:70-74`.
- **Unenforced rules with no matching check**, violating the project's own stated principle that "everything checkable by regex must be checked by regex" [DOC] `CLAUDE.md:135-136`: no check that a contradicting observation produces a second object rather than revising the original observation (rule 6, `CLAUDE.md:36`); no check that model-recalled (non-refbook) numbers carry `memory: true` (rule 7); no automated third-party-PII scan of report text (rule 9) — all three acknowledged by the project as possibly unformalizable by regex at all [DOC] `TAILS.md:81-86`.
- **`obs_id` → object-letter attribution is fundamentally heuristic and known-wrong in at least one real case** (`buguruslan_sunflower`) because `template/artifacts.py`'s cleanup layer never receives `extraction.json`, so it cannot reconstruct the true `obs_id`-to-object mapping when a cross-reference is cited outside its own object's prose first [CODE] `template/artifacts.py:98-138`, [DOC] `TAILS.md:112-129`.
- **One real customer case's derived artifacts are permanently, unrecoverably lost** (`case_en.json`/`reasoning_en.json` for `nut_saratov`) following the 2026-09-04 sandbox-escape incident; the case's core artifacts were recovered only by coincidence (fixture duplication elsewhere in the repo) [DOC] `TAILS.md:151-167`.
- **No code-level synchronization between the two existing `cases/` trees** (server vs. macOS workstation) — elaborated fully in §27.7/§27.8; this is arguably the single largest correctness/durability risk in the current architecture, since the macOS copy holds every case's actual analysis artifacts with no automated backup path to the server at all [DOC] `TAILS.md:193-220`.
- **`outbound.py`'s PII redaction is exact-match only**, demonstrated in production to miss a real speech-to-text misspelling of a region name and a partial farm-name match, by the project's own explicit design choice not to extend regex-based scrubbing beyond a fixed heuristic list [DOC] `TAILS.md:282-298`.
- **Business/legal, not technical**: Open-Meteo's free-tier terms restrict use to non-commercial purposes, while the weather data flows into a paid customer deliverable — flagged, not resolved [DOC] `TAILS.md:11-19`.
- **`resize_photos.resize_one`'s EXIF-stripping claim was false in practice until a dedicated check caught it** (2026-09-05) — a cautionary example, already fixed, of a docstring assertion that had silently drifted from actual behavior; kept here as a fragility pattern to watch for elsewhere, not as an open item [DOC] `TAILS.md` (closed-item context), `CHECK_photo_exif.py:6-12`.
- **No portable process-supervision configuration**: every `systemd` unit hardcodes a specific username and absolute path (§27.7), making the deployment non-reproducible on a different account or path without manual editing of the unit files themselves.

---

## 29. Documentation vs. Implementation Discrepancies

| Documentation claim | What the code actually does | Impact |
|---|---|---|
| `resize_photos.resize_one()`'s original docstring/design intent asserted EXIF was fully stripped from every photo saved into `cases/` | A retrospective audit on 2026-09-05 found every photo in `cases/` at the time still carried EXIF intact — the "cleaned" claim held only by comment, never by a check, until `CHECK_photo_exif.py` was written specifically to test the fact rather than trust the docstring | Personal-data (GPS) exposure risk in stored/backed-up photos, now closed by the check, but the discrepancy existed in production for an unknown period before detection [DOC] `CHECK_photo_exif.py:6-12`, `TAILS.md` cross-reference |
| `RUNBOOK.md`'s idealized `intake.md` template (§2 of RUNBOOK, `RUNBOOK.md:196-213`) shows a fully-populated questionnaire (culture, farm, field, sowing date, predecessor, harvest target, counts, etc.) | The bot's actual auto-generated `intake.md` (`intake.py:662-694`, `_render_intake_md`) only fills 4 fields from a one-time optional reprompt (culture, region, farm, survey date, per `bot_config.yaml:required_fields`) — every other field (field/plot, hybrid, sowing date, predecessor, harvest target, counts, representative, event type) is hardcoded to a "not stated" placeholder string unless the operator hand-edits the file afterward (RUNBOOK step 2, an explicitly manual step) | The gap between "what the questionnaire template implies is normally known" and "what the bot actually collects" is real and large; RUNBOOK step 2 exists precisely to bridge it by hand, but a reader of RUNBOOK alone would not know how little the bot itself actually captures |
| `SPEC_full_diagnostics.md`/`CROPCALC.py`'s docstring frames the earlier project state as having whole pipeline steps "not yet built" | `TAILS.md`'s own "Пока не построено" section, updated after AUDIT4, explicitly corrects this: all of steps 0–7 are written and wired up; the table documents narrowness of *reference data*, not missing *code* | Documentation self-corrected in-repo; recorded here because it is a clean example of the project's own "code is ground truth" discipline in action [DOC] `RUNBOOK.md:973-988` |
| `CLAUDE.md`/`RUNBOOK.md` describe a single, unified `cases/` "database" (with a note that Postgres will replace it "later") | In current practice, `cases/` is **two independent, unsynchronized directories** on two machines with different write patterns (server writes only bot-managed markers/materials; macOS workstation is the only place the full JSON analysis chain and PDFs are ever produced) — a materially different reality from "one folder-based database" | A reader relying on `CLAUDE.md`'s "Структура" section alone would not learn that `extraction.json`/`reasoning.json`/`case.json` do not exist on the production server at all today [DOC] `TAILS.md:169-220`, self-documented by the project, not a hidden discrepancy — included here because it is exactly the kind of documentation/implementation gap this section is required to surface |

No discrepancies were found where documentation and code actively contradict each other about *current* behavior without the documentation itself already flagging the gap — this project's `TAILS.md` practice of recording "found ratrospectively, here's the fix" entries means most historical drift is already self-documented rather than silently latent. The table above surfaces the ones with the largest gap between what a new reader would assume from documentation alone and what the code (or `TAILS.md`, read closely) actually shows.

---

## 30. Unknowns / Questions Requiring Human Confirmation

1. **Which specific LLM/model is actually used for the extraction and reasoning passes in current production practice?** Not determinable from the repository — no code names a model, and `CLAUDE.md`'s guidance ("Sonnet for routine runs, Opus for development") is operator advice, not an enforced or logged choice. Needed to assess model-specific migration cost (context window, multimodal capability requirements for the extraction pass).
2. **Is the reverse-proxy (nginx/traefik/etc.) configuration anywhere under version control, even outside this repository?** `RUNBOOK.md` requires it to exist and to proxy both `/webhook` and `/health`, but no config file, host, or tool is named in-repo. Needed for a complete deployment/infrastructure picture and for the "identical pipeline on a second server" question in §27.7.
3. **Does the MAX platform webhook carry any signature/authenticity header that `bot.py` should be (but currently is not) verifying?** The code accepts any POST to `/webhook` with a well-formed body; whether this is safe depends on network-layer controls entirely outside this repo (reverse proxy IP allowlisting?) that cannot be confirmed from the code alone.
4. **What is the actual current size and growth rate of `cases/` on each machine, and is there a plan (beyond "Postgres later") with a timeline?** Relevant to how urgently the two-independent-`cases/`-trees problem (§27.7/§27.8) needs addressing before it causes a real data-loss incident of the kind already narrowly avoided once (`nut_saratov`, §28).
5. **Has a decision been made yet on the Open-Meteo free-tier commercial-use licensing question** flagged in `TAILS.md:11-19`? This affects whether the vegetation/yield sections of every delivered report currently rest on a data source used outside its license terms.
6. **Is there a second server actually being provisioned, and on what timeline?** `outbound.py`/`CHECK_outbound.py` exist "so the contract is ready before the rental, not after" (`RUNBOOK.md:514-517`), but no code in the repository indicates provisioning is imminent — relevant to how much migration-planning weight §27's second-server observations should carry right now versus being purely preparatory.
7. **What is the intended long-term relationship between `agroscan.py` (the lead-generation scraper) and the rest of this repository?** It currently shares no code, data, or runtime with the agronomic pipeline and was untracked at generation time — unclear whether it is meant to become a permanent part of this codebase, a separate repository that was drafted here temporarily, or an unrelated personal tool.
8. **Do the many untracked `TASK_*.md`/`AUDIT*.md`/`BRIEF_*.md` files at the repository root (23 untracked files at generation time) represent completed work awaiting commit, in-flight planning, or already-superseded drafts?** Several (e.g. `TASK_outcome_and_health.md`, whose corresponding features are already merged per `git log`) appear to describe work that is already implemented and committed, which would mean the task doc itself is stale documentation rather than a pending plan — but this cannot be confirmed without asking which of the 23 files are "done and forgotten" versus "not yet started."

---

## 31. Glossary

| Term | Meaning |
|---|---|
| **Кейс (case)** | One customer inquiry, from first photo to delivered PDF; a folder `cases/<id>/`. |
| **Заключение (zakluchenie)** | The full, unlimited-length agronomic report PDF. |
| **Лист решения (decision sheet / "list")** | The companion one-page summary PDF, always generated alongside the full report, never alone. |
| **Скрининг (screening)** | A separate, lighter, single-photo "answer in a minute" product, outside the main RUNBOOK flow. |
| **EXTRACTION (pass 1)** | The human/agent-executed step that turns photos + voice transcript into `extraction.json`, strictly forbidden from diagnosing anything. |
| **REASONING (pass 2)** | The human/agent-executed step that turns `extraction.json` + `score.json` + `cropcalc.json` into `reasoning.json`, the only stage allowed to propose diagnostic hypotheses. |
| **Класс A / B / C (Class A/B/C data)** | A/observed (photo or voice); B/computed by code from A + reference data + weather; C/requires a physical lab sample or measurement and is *never* output as a number, only as a sampling protocol. |
| **`observed` / `checked_absent` / `not_checked`** | The three mutually-exclusive states of any inspected feature: seen; actively looked for and confirmed absent; the relevant area was simply never photographed. |
| **Достоверность (confidence)** | The 0–100 score from `reasoning/SCORE.py`'s 14 weighted evidence factors — always computed by code, never asserted by the model. |
| **Применимость (applicability)** | Whether enough time has passed since the photos were taken that recommending treatment timing is still valid — a date-lag rule, also computed by code, distinct from and more important than the confidence score. |
| **Слоты съёмки (photo slots)** | Nine named shot types (БУМАЖКА/ПОЛЕ/РЯДОК/РАСТЕНИЕ/ВПЛОТНУЮ/ИЗНАНКА/РАЗЛОМ/ЛИНЕЙКА/РАМКА) the sales process asks farmers to capture; different event types require different mandatory subsets. |
| **`src: memory` / `src: refbook`** | Provenance tag on every reasoning-pass version/reference-data entry: "from the model's general training knowledge, unverified" vs. "from a checked reference file." |
| **RUNBOOK** | The literal, step-numbered procedure (`RUNBOOK.md`) a human/agent follows to turn one case's materials into two delivered PDFs. |
| **Прогон (a "run")** | One full execution of RUNBOOK against one case — the unit of work `CLAUDE.md` calls the "routine execution" mode, as opposed to "development" mode. |
| **Класс достоверности лестница (gaps ladder)** | The ranked "cheapest next thing to close" recommendation list from `gaps.py`, reusing `SCORE.py`'s exact weights so it can never drift from the real score. |
| **Хвост (tail / debt item)** | The project's term for a tracked-but-not-yet-fixed piece of technical debt, recorded in `TAILS.md`. |
| **NEEDS_REVIEW** | A marker that blocks customer delivery because the assembled document references data (usually a photo file) that turned out to be missing or inconsistent (date mismatch) — requires human clearance, no automated resolution exists. |
| **Второй сервер (second server)** | A planned, not-yet-provisioned server outside Russia that would eventually run the analysis passes on a data-minimized package; `outbound.py` exists to have this contract ready in advance. |

---

## 32. Critical Files Index

Ordered by importance to understanding and safely modifying the system — not alphabetically.

| Path | Purpose | Why critical |
|---|---|---|
| `CLAUDE.md` | Operating rules for any AI agent (this one included) working in the repo: mode distinction (routine run vs. development), 10 non-negotiable domain rules, structure overview | The single document that defines *how* to behave in this repository at all; misreading it leads to violating explicit, hard-coded business rules (e.g. never naming a pesticide dose) |
| `RUNBOOK.md` | The literal step-by-step procedure from raw materials to delivered PDF | Without it, the manual half of the pipeline (§6.1 stages 6–19) cannot be executed correctly or safely |
| `extraction/EXTRACTION_2.0.md` | The full specification for what the (human/agent-executed) pass-1 output must and must not contain | This *is* "the model" for pass 1 — editing it changes system behavior more than editing any Python file could |
| `reasoning/REASONING_2.0.md` | The full specification for pass-2 diagnostic reasoning output | Same status as above, for pass 2; the two together are the actual "AI system" |
| `reasoning/SCORE.py` | Computes confidence (14 weighted factors) and applicability (date-lag rules) — the two numbers the entire product's credibility rests on | Explicitly the one place the project's core promise ("the model never states a number for confidence") is enforced; has no dedicated test suite (§28) |
| `template/case_schema.py` | Strict pydantic contract for `case.json` (and `outcome.json`) | The one hard, machine-enforced schema boundary in an otherwise loosely-typed JSON pipeline; a rendering bug is far more likely to be caught here than anywhere else |
| `template/render.py` | HTML→PDF rendering, page-budget truncation cascade, artifact scrubbing, both PDF outputs | The most complex single piece of deterministic business logic in the codebase (truncation ordering, template-version branching) |
| `intake.py` | Draft accumulation, case assembly, delivery loop, approval, outcome survey, heartbeat/housekeeping — 1513 lines, the largest file in the repo | The entire always-on "product" (as experienced by a customer messaging the bot) lives here |
| `bot.py` | FastAPI webhook entrypoint, thin dispatch layer over `intake.py` | The literal process entrypoint for the always-on service |
| `build_case.py` | Merges `reasoning.json` + `score.json` + `extraction.json` + `intake.md` into the render-ready `case.json` | The single deterministic "merge" step between the two model passes and the rendered document — a bug here silently corrupts every delivered report |
| `TAILS.md` | Living technical-debt log | The most reliable single source for "what is known-broken or known-fragile right now," used extensively in §3/§28/§29 of this document |
| `extraction/CHECK_EXTRACTION.py` / `reasoning/CHECK_REASONING.py` | Deterministic validators for the two model-authored JSON documents | The only automated gate between "the model wrote something" and "it enters the pipeline" |
| `bot_config.yaml` / `outbound_config.yaml` | Externalized, non-secret runtime configuration for thresholds and field whitelists | Changing operational behavior (timeouts, required fields, PII whitelist) should happen here, not by editing Python |
| `.env` (not committed) | `MAX_BOT_TOKEN`, `OWNER_USER_ID` | Without it, `bot.py` fails to start at all (`os.environ["MAX_BOT_TOKEN"]`, no default) |
| `deploy/agropipe-bot.service` | Production process supervision definition | The only in-repo record of how the bot is actually run in production (port, user, restart policy, failure hook) |
| `refbook/corn.yaml`, `refbook/sunflower.yaml` | Domain reference data for the only two supported crops | Directly gates whether the vegetation/yield sections of a report can ever be a real calculation instead of a "protocol" placeholder |
| `CHECK_bot_draft.py` | Full-stack regression test of the bot/intake system, including the sandbox-escape guard | The only test that exercises `intake.py`'s most complex and highest-blast-radius logic (delivery, approval, outcome survey) end-to-end |
| `outbound.py` / `outbound_config.yaml` / `CHECK_outbound.py` | Data-minimization contract for the not-yet-provisioned second server | The most directly relevant subsystem to any future multi-server or cross-border-data migration work (§27) |
