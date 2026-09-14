# Full pipeline audit: owner-only E2E

Дата аудита: 2026-09-14. Область: production-shaped путь одного нового
owner-bound TEST case. Исторические cases `2026-09-08_001`,
`2026-09-13_001` и `2026-09-14_001` запрещены для physical E2E.

## Результат аудита

Аудит нашёл и закрыл четыре blocking gap до следующего реального intake:

1. deployed checkout A мог не совпадать с кодом, загруженным в процесс bot;
   `GET /health/release` теперь сообщает exact process-loaded commit и SHA-256
   `bot.py`, `intake.py`, `media_retention.py`. Pre-flight требует новый
   `MainPID` и `ActiveEnterTimestamp` после deployment;
2. original retention не был обязательным нижним commit boundary. Теперь
   original сохраняется до decode/lossy transform, provenance записывается для
   draft и append, а `assembly.status=committed` невозможен без полной
   `validate_media_invariants`;
3. normal deterministic redaction могла повторно распознать собственный
   placeholder `[FARM]` как организацию. Re-scan теперь маскирует canonical
   placeholders и их контекст;
4. owner-only run требовал раздельных classification/privacy/authorization/run
   действий и двух dashboard действий. Новый `process` выполняет audited TEST
   classification, scoped privacy clearance и exact authorized workflow, а
   dashboard связывает approval и TEST_OWNER_ONLY send request одним кликом.
5. dashboard lifecycle после успешного physical run принимал только
   `human-reviewed` remote clearance. Теперь `owner-test-automated` считается
   cleared исключительно для TEST case, чей originating MAX chat совпадает с
   configured owner; для CLIENT и чужого recipient он остаётся blocked.

После исправлений hermetic regression: **720 passed, 0 failed** (одно
deprecation warning от зависимости). Provider adapters во всех тестах заменены
Mock/fake; внешних provider calls: **0**.

## Production entry points

| Источник | Production entry point | Может создать/изменить case media | Invariant boundary |
|---|---|---:|---|
| MAX webhook | `bot.webhook` → `webhook_ingress.IngressStore.accept` → `bot.process_one_ingress_event` | да | durable ingress ledger; общий `_ingest_attachments`; `intake` retention/commit |
| MAX message | `bot.handle_message_created` | да | `_DraftSink`/`_CaseSink` используют только `intake.save_*` и `append_*_to_case` |
| MAX completion callback | `bot.handle_message_callback` → `intake.assemble_case` | создаёт committed case | `_assert_media_ready_for_commit` и `validate_media_invariants` |
| MAX append to recent case | `bot.handle_message_created` → `intake.append_*_to_case` | да | original-before-working, provenance, `refresh_committed_media_invariants` до завершения mutation |
| Dashboard/manual | `dashboard.app` → `CaseCommandService` | нет media/case creation | CAS state token, case lock, audit; classification/approval/send only |
| Owner physical orchestrator | `owner_test_e2e.process` | не создаёт intake/media | требует реальный committed owner ingress и повторно валидирует media |
| Imports/legacy CLI | production importer отсутствует; `intake.assemble_case` — единственный assembly boundary | только через общий boundary | commit fail-closed |
| Tests/evaluation | pytest tmp roots; `deploy/server-b/p1_1_acceptance.py`; replay copies | synthetic only | isolated roots; production cases не изменяются |

## Transition audit

В колонке «Физически» значение «pending exact release» означает: код и
production-shaped regression проверены локально, но этот exact новый commit ещё
не был установлен на A/B на момент составления аудита.

| Transition | Production entry point / exact function | Persisted input → persisted output | Prerequisites; nullable/optional | Failure, retry, restart | Regression | Физически exact production path |
|---|---|---|---|---|---|---|
| MAX → ingress | `POST /webhook`: `bot.webhook`; `IngressStore.accept` | authenticated normalized event → SQLite ingress row before HTTP 200 | MAX secret required; no optional auth | pre-commit/storage error = 4xx/503 and no ACK; duplicate exact event ACKs same row; conflict quarantined | `test_webhook_ingress.py`: auth, commit fault, SQLite lock/full, duplicates | Да на прошлых releases; pending exact release |
| durable ingress → dispatch | `IngressStore.claim_next`; `bot.process_one_ingress_event`; `mark_processed` | accepted row → processing → processed plus independent business-effect marker | one in-flight event per user | restart before mutation requeues; restart after unproven mutation = terminal ambiguous; no duplicate execution | duplicate/processing/restart/SIGKILL tests | Да на прошлых releases; pending exact release |
| attachment download | `bot._ingest_attachments`; `MaxAPI.download` | MAX URL descriptor → bounded exact bytes and durable attachment-set row | image/audio URL; media/type/size limits | network failure before commit retryable; per-position manifest resumes; changed bytes rejected | attachment failure/restart/position tests | Да; previous case downloaded 6 photos |
| original retention | `media_retention.preserve_original`; called by `intake.save_photo`, `save_voice_raw`, append and collect | downloaded bytes → `original_media/<kind>/<sha256>.bin` mode 0400 | bytes required; voice optional | atomic create; conflicting/non-regular blob fails; content-addressed retry idempotent | privacy original/provenance tests; download-boundary original test | Previous attempt exposed stale process and missed blobs; pending exact release |
| working derivative | `intake.save_photo`, `_collect_photos`, `_collect_voice`, `append_*_to_case` | preserved original → photo/audio working file plus ordered working hash | voice optional; EXIF date optional | decode/conversion failure blocks commit; retry uses retained original; no committed partial mutation | fresh intake, media append, audio failure tests | Working images existed previously; new ordered binding pending exact release |
| media provenance | `media_retention.record_working_derivative` | original/working hash, size, kind, position → `media_provenance.json` | exact position and preserved original required | atomic locked update; mismatch blocks; restart validates durable rows | ordered provenance and lost-provenance tests | Missing previously; pending exact release |
| case staging | `intake.assemble_case` | draft/session/meta/media → staged case and `assembly.json status=staged` | at least meaningful intake; text/voice nullable by policy | assembly identity/index makes retry idempotent; checkpoints recover one case | parameterized assembly recovery checkpoints | Mock/local only for new path |
| case commit | `intake._assert_media_ready_for_commit`; `validate_media_invariants`; `_finish_assembly_recovery` | staged case → `assembly.json status=committed` with media snapshot and indexes | N originals, hashes, working files and provenance rows exactly match | mismatch writes durable `CASE_COMMIT_BLOCKED`; never committed; restart recovers only valid assembly | commit missing provenance/original tests | pending exact release |
| append committed case | `intake.append_photo_to_case`, `append_voice_to_case`; `refresh_committed_media_invariants` | committed case + new bytes → ordered media/provenance and refreshed assembly snapshot | active recent owner case; limits | mutation marker remains on invariant failure; scanner surfaces block; safe retry checks manifest/hash | append order and lost provenance tests | pending exact release |
| TEST classification | `owner_test_e2e.ensure_owner_test_classification` → `CaseCommandService.classify` | real owner assembly → `operator_metadata.json classification=test` + audit | authenticated configured admin; exact originating owner; CLIENT never relabelled | CAS/audit failure blocks; existing TEST idempotent | owner process classification/non-owner/CLIENT tests | pending new case |
| privacy detection/redaction | `privacy.sanitize_provider_inputs`; `outbound.sanitize_intake_with_evidence`, `sanitize_transcript_with_evidence`, `sanitize_image_with_info` | committed working inputs → sanitized text/JPEGs and redaction evidence | transcript/media optional; unresolved secret-like content not optional | deterministic scan/re-scan; unresolved data writes hold and no bundle; retry deterministic over same revision | organization/person/address/field/contact/coordinates/mixed/unresolved corpus | Mock physical prior path; exact release pending |
| outbound media provenance | `media_retention.record_outbound_derivatives` | sanitized bundle media → outbound hash linked to original/working row | photos optional | exact count/order/hash mismatch fails closed | original→working→outbound and EXIF tests | Mock physical prior path; exact release pending |
| privacy clearance | `OutboundBundleStore.materialize`; `ServerAClient.approve_owner_test_automated_clearance`; `verify_clearance` | bundle + scan artifact → signed exact clearance | AUTO_CLEAR for normal case; human review only on genuine ambiguity; owner auto-clear requires `a-owner-test-*` key | bundle mutation/stale proof rejected; existing exact bundle/clearance reusable | isolated owner key, production key rejection, B key binding, tamper tests | Scoped live path pending new case |
| A deterministic prerequisites | `llm_execution.stages.build_request`; `hydrate_request`; `assert_request_fresh` | sanitized artifacts/prompt/schema → immutable request manifest/revision | transcript optional; ordered media can be empty if contract allows | symlink/path/hash/stale revision fail closed; exact request idempotency | request determinism, stale revision, media order tests | Mock physical prior path; exact release pending |
| physical A→B | `HTTPSRemoteTransport`; `ServerAClient.run_remote` | signed envelope over WireGuard/mTLS/HMAC → remote response/status | WG, mTLS identities, clock, exact B readiness | timeout/lost response marks A unknown_ambiguous; only reconcile same job; never direct-B runner | transport/security/reconciliation tests plus physical acceptance | Physical mTLS/HMAC Mock passed prior release; exact release pending |
| B durable job | `ServerBService.handle`; durable B store | verified job → accepted/running/succeeded or terminal durable state | exact release/profile/schema/TTL/nonce; privacy proof | commit before execution/result response; duplicate exact job returns durable state; restart running→ambiguous | duplicate/replay/tamper/expiry/restart tests | Physical Mock prior release; exact release pending |
| OpenAI extraction | `LLMExecutor.execute` → `OpenAIProvider.execute` on scoped B | hydrated extraction request → raw attempt/result | `gpt-5.6-sol`, medium, Responses API, strict schema, `store=false`, retries 0 | timeout/reset/ambiguous 5xx = AMBIGUOUS and no retry; terminal failure preserved | OpenAI adapter contract/fake SDK tests and executor ambiguity tests | **Нет; pending one authorized new case** |
| extraction validation | `validate_structure`; `validate_semantics`; executor storage | raw JSON → validated `extraction.json`, validation/provenance | accepted ObservationRef/ImageSlot/nullable semantics | any structural/semantic/unsupported claim error rejects output; no manual repair | structural/semantic invalid output and extraction checker tests | Mock physical prior path; live pending |
| geo/weather/CROPCALC/SCORE | `owner_test_e2e.run`: `geo.py`, conditional `weather.py`, `CROPCALC.py`, `reasoning/SCORE.py` | validated extraction → deterministic JSON artifacts | weather nullable when coordinates/dates unavailable; others required | nonzero command blocks; completed exact artifacts are safe inputs on recovery | production-shaped owner Mock pipeline and existing deterministic suites | Local full Mock; physical full Mock pending exact release |
| reasoning request | `build_request(StageName.REASONING)`; `ServerAClient.create_job` | extraction + SCORE + CROPCALC + optional refbook → signed job | exact input manifest required; no raw identity | stale/missing deterministic artifact blocks; same logical job recovered | reasoning input/request boundary tests | Mock physical prior path; exact release pending |
| OpenAI reasoning | `LLMExecutor.execute` → `OpenAIProvider.execute` on scoped B | hydrated reasoning request → raw structured result | same bounded live profile; retries 0 | same ambiguity policy as extraction; no blind second call | adapter/executor tests | **Нет; pending same authorized workflow** |
| normalization/validation | `normalize_stage_output`; `validate_structure`; `validate_semantics` | immutable raw reasoning → canonical reasoning + normalization provenance | equal-probability rows retain provider order; nullable contract fields allowed | only row ordering may change; any content mutation/unsupported claim blocks | normalization, semantic and provenance tests | Mock physical prior path; live pending |
| signed B result | `ServerBService.handle` | validated result → durable signed result/envelope/checksum | B signing key/profile exact | result committed before response; response loss reconciles same result | wrong signature/checksum/job/schema tests | Physical Mock prior release; exact release pending |
| A reconciliation | `ServerAClient.reconcile_remote`; `accept_result`; `AJobStore` | remote durable status/result → accepted result and authoritative stage file | exact job/request/revision/prompt/input/media mapping | unknown stays ambiguous; accepted target recovered after crash; conflicting target quarantined | lost response, accepted-result restart, stale/concurrent writer tests | Physical Mock prior release; exact release pending |
| case result | `build_case.build_and_publish` | reasoning + score + deterministic artifacts → `case.json`, `build_input_manifest.json` | required inputs exact; optional agronomic fields retain nullable semantics | operation lock, before/after hash recheck, atomic CAS; failure leaves no false publication | build/publication and production-shaped pipeline tests | Local full Mock; physical full Mock pending |
| HTML/PDF/publication | `template.render.render_publication`; `case_state._write_publication_manifest_locked` | `case.json` → immutable HTML/PDF artifacts + `publication.json` | list PDF must fit one page; render inputs verified | staging directory + case mutation marker; manifest committed last; restart/scanner surfaces interrupted mutation | publication exact hash, changed PDF, interrupted mutation tests | Local full Mock reached exact PDFs; physical full Mock pending |
| approval readiness | `case_state.load_publication`; `dashboard.services.observe_case` | verified publication → dashboard exact revision/PDF SHA/action token | no HIGH/CRITICAL issues, NEEDS_REVIEW or privacy hold | stale/tampered publication removes readiness; refresh required | dashboard exact artifact/stale submit tests | Dashboard prior releases; exact new publication pending |
| one-click owner confirmation | route `/cases/{case_id}/approve-and-send-test`; `CaseCommandService.approve_and_request_test_owner_send`; `write_test_owner_approval_and_send_request` | exact UI token/revision/PDF SHA → `APPROVED` + `SEND_REQUESTED` under one lock/audit action | TEST, authenticated admin, originating owner destination, explicit click | duplicate click idempotent; crash between markers recovered by repeat; stale/wrong owner/CLIENT blocked | dashboard and TEST owner delivery tests | UI physical pending new case |
| TEST_OWNER_ONLY delivery | `intake.run_delivery_loop`; `_deliver_once`; `prepare_delivery_attempt`; `write_sent`/`write_stuck` | approval/request/publication → immutable spool, `SENDING`, MAX send, `SENT` | exact owner destination and exact PDF bytes; no autosend before request | definite pre-send failure retryable within policy; lost/ambiguous response → STUCK, no blind retry; restart preserves one attempt | mocked send, double loop, exact spool, ambiguity, stale/wrong owner tests | Mock boundary passed; real PDF delivery pending owner click |

## Restart and recovery matrix

| Boundary | Durable evidence | Recovery decision |
|---|---|---|
| after original save | content-addressed 0400 blob | reuse exact blob; continue derivative/provenance |
| after working derivative | blob + working file/hash, possibly mutation marker | complete provenance and validate; committed state is forbidden until complete |
| before case commit | staged assembly/index | `assemble_case` resumes same assembly; commit only after invariants |
| after privacy bundle | bundle + scan artifact + exact clearance | reuse only exact revision/hash/proof; mutation invalidates |
| after B accepted/running | B SQLite job; A job journal | reconcile same job; B restart converts orphaned running to ambiguous |
| lost B response | A `unknown_ambiguous` + B durable state | status/result reconciliation only; no new inference |
| after B result, before A artifact | signed B result + A accepted-result journal | verify and republish same bytes; conflict quarantined |
| before publication commit | deterministic artifacts + mutation marker/staging | rerun idempotent build/render after scanner review; manifest remains authority |
| after approval, before send request | exact approval marker | combined action completes matching send request under same binding |
| during MAX delivery | immutable spool + one attempt/SENDING | definite no-send may retry; ambiguous becomes STUCK; no blind duplicate |

## Physical evidence boundary

- Реальный MAX ingress и attachment download доказаны предыдущими cases, но
  `2026-09-14_001` одновременно доказал, что старый bot process обходил новый
  checkout. Поэтому он является failure evidence, а не доказательством нового
  retention path.
- WireGuard + mTLS + directional HMAC и durable B Mock job проверялись физически
  на предыдущем release.
- Новый production-shaped Mock harness локально прошёл всю цепочку от realistic
  committed intake через privacy, extraction, deterministic stages, reasoning,
  signed result, reconciliation, `case.json`, HTML/PDF и
  `publication.json`.
- До deployment exact нового release физически остаются pending: process-loaded
  A identity, новый original/provenance boundary, полный physical Mock A→B→A,
  publication readiness и scoped OpenAI readiness.
- Live OpenAI extraction/reasoning и реальная TEST_OWNER_ONLY доставка
  выполняются только на одном новом owner-bound case после успешного pre-flight.

Этот документ не объявляет E2E PASS. Финальный статус допустим только после
фактического получения exact PDF владельцем в исходном MAX chat.
