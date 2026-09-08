# End-to-end pipeline trace

## Trace scope

Ниже прослежен основной путь: вход MAX → локальный draft/case → preprocessing → два ручных LLM-прохода → детерминированные расчёты/merge → human review → HTML/PDF → MAX delivery → backup/outcome.

Исполнение не запускалось против production/network: это нарушило бы запрет на изменения и могло отправить сообщения. Trace подтверждён control flow кода и локальным артефактом `cases/buguruslan_corn`, где присутствуют intake, photos, extraction, geo, score, reasoning, case, current HTML и оба PDF. В локальной копии этого кейса нет `APPROVED`/`SENT`; поэтому delivery подтверждён кодом, но не данным локальным execution record.

## Path A: intake и сборка кейса

### 1. HTTP ingress

| Item | Detail |
|---|---|
| Entrypoint | `bot.py:606 webhook(request)` |
| Input | JSON update from MAX; headers |
| Dispatch | `update_type`: `bot_started`, `message_created`, `message_callback` |
| Side effect | `_log()` appends raw headers and update to `webhook.log` (`bot.py:100-102,608-610`) |
| Error behavior | Any handler exception is logged; response remains `{"ok": true}` (`bot.py:614-624`) |
| Schema | None; raw dict access |
| Security | No source/signature/shared-secret validation in route |

### 2. Message preprocessing

`bot.handle_message_created()` (`bot.py:330`) obtains a process-local lock with `intake.get_user_lock(user_id)`. `_ingest_attachments()` (`bot.py:219`) iterates MAX attachment descriptors:

- image/audio bytes are downloaded via `intake.MaxAPI.download()` (`intake.py:226-245`);
- `content-length` and streamed total are limited to 20 MiB per attachment;
- image goes to `intake.save_photo()` (`intake.py:369`), which uses SHA-256 duplicate tracking;
- audio goes to `intake.save_voice_raw()` (`intake.py:382`);
- text goes to `intake.append_text()` (`intake.py:345`);
- counters/settings go to `cases/_draft/<user_id>/meta.json` through `save_meta()` (`intake.py:329-342`).

Inputs are MAX-specific dicts. There is no Pydantic request model, update ID deduplication or durable inbound event envelope. Locking works only inside one process.

### 3. Human submit callback and case assembly

`bot.handle_message_callback()` (`bot.py:493`) requires at least three photos, asks for missing configured fields, then calls `intake.assemble_case()` (`intake.py:697-741`).

Execution:

1. `_id_lock` serializes `next_case_id()` only inside the process; new `cases/<id>/` is created.
2. `_collect_photos()` copies images, extracts summarized EXIF and invokes resize/re-encode; outputs `photos/`, `photo_exif.json`, hashes.
3. `_collect_voice()` uses ffmpeg conversion where necessary (`intake.py:594,632`); subprocess has no explicit timeout.
4. `_render_intake_md()` writes a human-readable text contract.
5. Draft directory is deleted; last-case mapping and `NOTIFIED_ASSEMBLED` may be written; owner is notified.

Crash properties: the case directory is removed only if failure occurs inside the collect/write try block. Draft deletion, last-case mapping and notification are outside one transaction. Writes are direct, not temp-file + atomic rename.

## Path B: analysis and enrichment

### 4. Local speech-to-text

| Item | Detail |
|---|---|
| Entrypoint | `transcribe.py` CLI |
| Function | `find_audio()`, then `transcribe()` (`transcribe.py:23-39`) |
| Input | `.mp3`/`.ogg`; intake converts other accepted formats to mp3 |
| Engine | local `faster_whisper.WhisperModel("medium", cpu, int8)` |
| Output | adjacent `.txt` |
| Schema | Plain text |
| Side effect | Model may be downloaded by library if absent; project-level timeout/fallback absent |

### 5. Analysis marker

`mark_analysis_started.py` creates `ANALYSIS_STARTED`. Repeated call preserves the original start marker by design. This marker is operational metadata, not a job record.

### 6. LLM pass 1 — extraction

There is **no callable function** for this step.

| Item | Detail |
|---|---|
| Actor | Human/operator using an external interactive LLM session |
| Prompt | `extraction/EXTRACTION_2.0.md` |
| Inputs | case photos, `intake.md`, optional transcript |
| Output | operator writes `cases/<id>/extraction.json` |
| Expected contract | Prompt-described JSON with identification, timing, context, frames, observations, absent/not-checked lists and evidence flags |
| Validation | `extraction/CHECK_EXTRACTION.py` |
| Formal schema | None |
| Provider/model/request/response ID | `UNKNOWN` / not recorded |
| Retry/timeout/fallback | Human process only; not implemented in code |

Validator strengths include vocabulary bans, evidence/source conventions, observation/frame references, flag types and some date requirements. It is not a closed recursive schema and directly indexes some nested keys; malformed structure can fail with Python exceptions instead of a complete validation report.

### 7. Geo and resolved survey date

`geo.py` is run against the case:

1. `resolve()` (`geo.py:255-277`) prefers `photo_exif.json`, then residual image EXIF, then geo attachment, then geocoded extraction region.
2. `_geocode_query()` (`geo.py:196-231`) uses Open-Meteo with 10 s timeout and local `geo_cache.json`.
3. `resolve_date()` (`geo.py:280-316`) prefers EXIF date and records claimed date only if mismatch exceeds one day.
4. CLI prints JSON, normally redirected by operator to `geo.json`.

Output has an implicit dict contract (`lat`, `lon`, `precision`, `source`, `date_survey`, mismatch metadata), not a formal schema.

### 8. Weather

`weather.py` uses `geo.json` and extraction sowing date through `_auto_params()` (`weather.py:154-179`). `resolve()` (`weather.py:139-151`) reuses a complete cache only when coordinates and date range exactly match; otherwise `fetch_range()` calls:

- Open-Meteo archive ERA5-Land;
- Historical Forecast API for missing dates.

Each request has a 20 s timeout, but no retry/backoff. Output `weather.json` includes `schema: agro.weather/v1.0`, requested range, day rows, completeness, errors, source counts and licensing note. The `schema` string is metadata; no model validates it.

### 9. Deterministic crop calculations

`CROPCALC.py` has two branches:

- `calc()` (`CROPCALC.py:151`) calculates yield range from counted components and mass assumptions;
- `calc_vegetation()` (`CROPCALC.py:390-445`) uses weather, geo and crop refbooks for GDD, maturity and harvest window.

It writes/prints `cropcalc.json` per RUNBOOK. `CHECK_CROPCALC.py` verifies selected semantic invariants.

Critical inconsistency: weather ends at `geo.json.date_survey`, but `calc_vegetation()` passes raw `extraction.timing.date_survey.value` to `harvest_window_note()` (`CROPCALC.py:398,432-433`). On an EXIF mismatch, different calculations can use different survey dates.

### 10. Deterministic score

`reasoning/SCORE.py:165 score()` loads extraction and optional `geo.json`:

- `confidence()` computes weighted evidence score and band;
- `applicability()` computes date-lag classification using resolved geo date where available;
- output is `score.json`.

This is an important separation: the LLM is not allowed to calculate the confidence score.

### 11. LLM pass 2 — reasoning

Again there is no code call.

| Item | Detail |
|---|---|
| Actor | Human/operator using external interactive LLM |
| Prompt | `reasoning/REASONING_2.0.md` |
| Inputs | `extraction.json`, `score.json`, optional `geo.json`, `weather.json`, `cropcalc.json`, refbooks; prompt says no image re-analysis |
| Output | `reasoning.json` written by operator |
| Validation | `reasoning/CHECK_REASONING.py:86 check()` |
| Formal schema | None |
| Guardrails | 100% probability sums, sort/order, `src` vocabulary, evidence refs, six consistency checks, numerical transfer from cropcalc, forbidden values/hedges |
| Provider controls | None in code |

The checker has a concrete small defect: it accepts 2–5 `client_note` items while error text says 3–5 (`reasoning/CHECK_REASONING.py:249-253`).

## Path C: merge, render and review

### 12. Final merge

`build_case.py:307 build()` reads extraction and receives reasoning/score dicts. It:

- maps farm/context fields;
- resolves local photo URIs and writes `NEEDS_REVIEW` when referenced files are missing;
- writes/appends `NEEDS_REVIEW` for EXIF date mismatch;
- copies reasoning sections, deterministic confidence and applicability;
- generates presentation metadata, current date and footer;
- validates the result with `template.case_schema.Case.model_validate()` (`build_case.py:432-439`);
- directly writes `case.json` (`build_case.py:441-442`).

`Case` is the only comprehensive formal Pydantic boundary in the main analytical pipeline. It uses `extra="forbid"`; the renderer repeats validation on input.

### 13. HTML/PDF rendering

`template/render.py`:

1. `render()` validates `case.json`, applies locale/constant executor/photo mappings and uses Jinja `StrictUndefined`.
2. It iteratively adjusts presentation/layout to a soft page ceiling without dropping core data.
3. It writes `<slug>_zakluchenie.html` and `<slug>_zakluchenie.pdf` (`template/render.py:406-407`).
4. It removes `ANALYSIS_STARTED` immediately after full PDF (`template/render.py:408`).
5. CLI then calls `render_list()` and writes `<slug>_list.html/.pdf`; exit code is non-zero if list exceeds one page (`template/render.py:637-652`).

Renderer side effects are not atomic. A process failure between full report and list report leaves a «built-looking» case with analysis marker already cleared. `TEMPLATE_VERSION` accepts any non-`v1` value as v2 (`template/render.py:83-84`) instead of rejecting invalid values.

### 14. Human review/approval

The operator visually inspects output. Approval is represented by `cases/<id>/APPROVED`, created either manually or by owner callback through `intake.approve_case()` (`intake.py:801-816`). There is no signed review record, reviewer ID inside marker contents, report checksum or binding between APPROVED and one exact PDF version.

If multiple matching PDFs remain, dashboard and delivery choose the lexicographically first filename (`dashboard/data.py:57-64`, `intake.py:1432-1445`). Normal rerender tooling archives previous outputs, but selection itself does not enforce uniqueness or newest/checksummed approved artifact.

## Path D: delivery, recovery and feedback

### 15. Background delivery

`bot.lifespan()` creates `intake.run_delivery_loop()` and the heartbeat watchdog (`bot.py:105-118`). Every 45 seconds `_deliver_once()` scans local directories (`intake.py:1386-1512`). A case is eligible when it has `APPROVED`, lacks `SENT`, `STUCK` and `NEEDS_REVIEW`.

Delivery transaction:

1. select first `*_zakluchenie.pdf`;
2. parse recipient ID from `intake.md`;
3. upload file to MAX;
4. write `SENDING`;
5. send file attachment;
6. write `SENT` with timestamp/message ID;
7. delete `SENDING` and attempt counter;
8. best-effort send outcome button;
9. best-effort trigger `backup_cases.run_once()` in a thread.

Upload/send failures increment a persistent counter, while 180 s backoff timestamp lives only in process memory. After five attempts `_give_up_if_exhausted()` creates `STUCK` and notifies owner. Missing PDF or recipient is only logged and retried forever; it does not enter attempt exhaustion.

If timeout occurs after `SENDING`, delivery is deliberately stopped as ambiguous and requires manual recipient verification. This favors avoiding duplicates over automatic liveness.

### 16. Outcome

After `SENT`, the bot can collect structured user feedback through callbacks/text and `intake.finalize_outcome()` (`intake.py:936`). State for an in-progress answer is local per-user JSON; final output is `outcome.json`. `outcome.py` defines a Pydantic model, but finalization writes the raw assembled dict without calling model validation.

### 17. Backup

Post-SENT and scheduled jobs call `backup_cases.run_once()`:

- `make_snapshot()` creates tar, then separately walks current `cases/` for manifest (`backup_cases.py:194-210`);
- local destination is copied and restore-verified;
- rsync destination is synchronized with `--delete`, then only its **local mirror** is restore-verified (`backup_cases.py:264-277,338-378`);
- retention keeps hourly snapshots for 24 h and daily snapshots to 14 days.

There is no global lock. Scheduled and post-SENT runs share `~/.agropipe_backup_mirror/_staging`, so overlap can delete or corrupt each other's staging work. Remote bytes are not pulled back/verified in the normal run.

## Optional path: outbound package for Server B

`outbound.build_package()` (`outbound.py:375-409`) is a library/CLI package builder, not a distributed execution path:

1. parse `intake.md`;
2. redact exact known farm/field strings;
3. block some phone/email/tax-ID/org-marker heuristics through `PRIVACY_REVIEW_REQUIRED`;
4. generate/persist 24-bit random pseudonym token;
5. copy whitelisted fields and optional extraction counts/weather/cropcalc summaries;
6. return Python dict + local photo paths.

It neither serializes/uploads photos nor sends JSON. It does not inspect photo EXIF at this boundary. Face review marker is informational and nonblocking. No receiver returns extraction/reasoning; no token collision registry, response validation, request status or retry exists.

## Actual local artifact check

At audit time the current local `cases/` contained:

- 10 `extraction.json`, 10 `score.json`, 10 `reasoning.json`, 10 `case.json`;
- 10 current conclusion PDFs and 10 current decision-list PDFs at case root;
- 10 `geo.json`, 3 `weather.json`, 4 `cropcalc.json`;
- 2 `NEEDS_REVIEW`;
- no `APPROVED`, `SENT`, `SENDING`, `STUCK`, `ANALYSIS_STARTED`, `outcome.json` or `delivery_attempts.json` at inspected depth.

Interpretation: local artifacts confirm analysis/build/render paths but **do not confirm** live MAX delivery, outcome collection or production-state history.

## Stage contract summary

| Stage | Input | Output | Formal validation | Idempotent? |
|---|---|---|---|---|
| Webhook receive | arbitrary JSON | draft writes | No | No event dedupe; photo-only content dedupe |
| Assemble case | local draft | case folder/intake/media | Partial imperative checks | No cross-process guarantee |
| Transcribe | audio | text | No | Overwrites; deterministic enough but model/library-dependent |
| Extraction LLM | photos/text/prompt | extraction JSON | Ad-hoc checker | Human-dependent; not recorded |
| Geo | EXIF/extraction | geo JSON/stdout | No schema | Cache/network/time dependent |
| Weather | geo/dates | weather JSON | `complete` convention only | Complete cache makes same range stable; incomplete reruns vary |
| Cropcalc | extraction/weather/geo/refbook | cropcalc JSON | Selective checker | Climate requests/time can vary |
| Score | extraction/geo | score JSON | Reasoning checker consumes it | Mostly deterministic for same inputs |
| Reasoning LLM | prior artifacts/prompt | reasoning JSON | Ad-hoc checker | Human/model-dependent |
| Build | reasoning/score/extraction | case JSON + markers | Pydantic Case | `generated_at` and marker side effects vary |
| Render | case JSON | HTML/PDF + marker deletion | Pydantic + StrictUndefined + page rule | Direct overwrites/partial completion possible |
| Approval | marker/callback | APPROVED | No artifact hash binding | Marker create is repeat-safe |
| Delivery | APPROVED + PDF | MAX message + SENT | API response only | Ambiguous timeout requires human; exactly-once not guaranteed |
| Backup | live cases tree | tar/manifest | Local restore compare | New timestamped side effect; overlap unsafe |
