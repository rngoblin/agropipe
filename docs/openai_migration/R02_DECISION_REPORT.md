# R02 DECISION REPORT

Дата: 2026-10-06. Scope: только R02, autonomous voice transcription integrity.

## RESULT

DONE. R02: PASS. P0_REMAINING: 0. VOICE_COMPLETENESS: PASS. REVISION_INTEGRITY: PASS. RAW_AUDIO_BOUNDARY: PASS.

Это закрытие двух конкретных P0 аудита (R01/R02), не разрешение production switch. R03–R10 не реализованы.

## STARTING STATE

Starting commit: `ac355967cb4a9ac95a02aa317be1350173c0a2a1`. M0/R01: PASS согласно [M0_R01_DECISION_REPORT.md](M0_R01_DECISION_REPORT.md). `git status --short` перед работой пуст, предыдущий test baseline: 1466 passed, 1 существовавший warning.

Исходный audit и baseline M0 сохранены без изменений. Prompts, extraction/reasoning schemas, provider adapters/profiles, deployment, dependencies не менялись. Новая schema относится только к локальному A-side transcription proof.

## CURRENT VOICE PATH

До R02 фактический путь был таким:

```text
MAX attachment
 → intake.save_voice_raw
 → immutable original + voice_hashes.json
 → intake._collect_voice / append_voice_to_case
 → voice.mp3, voice_2.mp3, ...
 → committed assembly + original→working media_provenance
 → owner_workflow.process_case → owner_test_e2e.process_automated
 → prepare privacy/request (без transcription)
 → EXTRACTION: intake.md + optional voice.txt + photos
```

`transcribe.py` был отдельным CLI: рекурсивно находил mp3/ogg и писал соседние TXT. Autonomous path его не вызывал. `llm_execution.stages._extraction_inputs` включал только `voice.txt`, независимо от числа реально полученных voice messages. Raw voice и его hashes не участвовали в LLM input revision; дополнительное аудио не инвалидировало request. Restart воспроизводил тот же пропуск.

Авторитетный порядок committed voice задают `position`, `working_path`, original/working SHA-256 в `media_provenance.json`; исходный порядок приёма хранится также в `voice_hashes.json` и последовательных draft filenames. Дополнительно RED-тест выявил ошибку сборки: лексикографический sort ставил `voice_10` раньше `voice_2` и затем присваивал неправильные committed positions.

## ROOT CAUSE

Текстовый transcript был необязательным удобством, а не доказанным результатом обработки всего committed audio manifest. Не было общей проверки N inputs ↔ N successful transcripts, кэша с привязкой к audio hash и transcriber identity или pre-extraction gate. Assembly обеспечивал сохранность аудио, но это не означало его использования моделью.

## DESIGN

```text
A: committed voice manifest (intake positions + original/working hashes)
 → validate intake assembly/index/provenance
 → bounded audio preflight
 → local faster-whisper
 → per-audio atomic cache records
 → complete ordered manifest + combined text artifact
 → read-only completeness/revision gate
 → existing transcript privacy/minimization
 → A↔B text artifact → provider-neutral EXTRACTION
```

Raw audio остаётся на A. Все N сегментов представлены одним существующим artifact `role=transcript`; новая LLM schema или дополнительный model pass не нужны. Представление canonical UTF-8 JSON внутри text artifact:

```json
{"voice_segments":[{"order":1,"text":"Первое сообщение."},{"order":2,"text":"Второе сообщение."}]}
```

Формат выбран потому, что существующий transcript contract принимает свободный UTF-8 текст, privacy обрабатывает его как текст, а JSON escaping однозначно отделяет сегменты даже при кавычках/переносах/тегах внутри речи. На B передаются только order и text; локальные имена, original/audio hashes и transcriber metadata остаются в proof на A.

Policy: `complete-local-voice/v1`. Локальная proof schema: `agro.voice-transcription/v1.0`. Directory `.voice_transcription` mode 0700, записи atomic writers mode 0600. Используются существующие bounded file lock, fsync и atomic publication primitives.

## IMPLEMENTATION

| File / function | Old behaviour | New behaviour |
|---|---|---|
| `intake.py`, `_collect_voice` | Lexicographic directory sort | Numeric intake positions; проверяет непрерывность и точное соответствие `voice_hashes.json` перед сборкой. Сохраняет прежнюю поддержку расширений, которые нормализует существующий audio path. |
| `transcribe.py`, `_local_model_path`, `transcriber_identity`, `transcribe` | CLI-only use; WhisperModel по alias мог скачать weights | Reusable function сохранена; разрешены только имеющиеся local weights. Identity включает версии faster-whisper/ctranslate2, model revision, hashes всех model files, язык и параметры. CLI по-прежнему доступен, но не скачивает weights автоматически. |
| `voice_transcription.py`, `voice_inputs` | Отсутствовал | Проверяет committed assembly и index через existing media boundary, provenance, hashes/counts и полный набор audio files. Сортирует по intake position, не filesystem/mtime. |
| `voice_transcription.py`, `ensure_transcripts` | Отсутствовал | Per-case lock; успешный cache reusable по audio hash + identity + policy. Audio preflight, non-empty/size checks, atomic per-item record, затем complete manifest. Ошибки/NO_SPEECH сохраняются явно. |
| `voice_transcription.py`, `validated_transcript` | Отсутствовал | Read-only gate: все inputs, cache keys, statuses, text hashes, manifest и combined bytes должны совпасть. Ничего не исправляет и не транскрибирует во время build/hydrate. |
| `llm_execution/stages.py`, `_transcript_input`, `_extraction_inputs`, `hydrate_request` | Optional `voice.txt`; raw audio не влияло на revision | При audio требуется полный proof. Используется existing transcript artifact с `revision=hash(proof)`. Hydration заново проверяет voice binding, поэтому stale request нельзя использовать после изменения audio/proof. |
| `owner_test_e2e.py`, `_process_with_policy` | Сразу prepare/privacy | После trusted classification выполняет local transcription, до privacy и создания extraction job. Ошибка записывает workflow_failed и блокирует обработку. |
| `owner_workflow_state.py`, `EVENT_STAGES` | Нет voice-stage | Успешная transcription видна как `VOICE_TRANSCRIBED`. Existing BLOCKED/eligibility/restart механизм сохранён. |
| `tests/test_r02_voice_transcription.py` | Нет voice completeness/revision tests | 29 новых hermetic сценариев и adapter contract checks. |

`owner_workflow.py`, privacy sanitizer, Server B, OpenAIProvider/AnthropicProvider, extraction/reasoning prompts и schemas менять не потребовалось. Нет provider-name branches в voice pipeline.

## TRANSCRIPT IDENTITY

Каждая строка input proof содержит `media_id`, position, working filename, original SHA-256 и working audio SHA-256 из validated intake provenance. Ключ cache record:

```text
SHA256(canonical_json(working_audio_sha256, transcriber_identity, policy))
```

Успешная запись содержит `status=SUCCESS`, text и его SHA-256. Manifest связывает входы в authoritative order с cache key/status/transcript hash каждого сегмента и SHA-256 combined bytes. `InputArtifact.sha256` остаётся хешем text bytes; `InputArtifact.revision` является хешем complete proof. Existing request builder включает обе величины в case_revision/input_manifest_hash/idempotency_key.

Поэтому даже изменение audio с тем же распознанным текстом меняет effective input revision. Добавление voice, изменение второго текста или engine/model/policy identity также инвалидируют dependent request. `request_id` в существующем контракте случайный UUID при каждом build; проверка детерминизма основана на case_revision, input manifest и idempotency_key, а не UUID.

## RED TEST EVIDENCE

До production fix: **5 failed, 1 passed**. Упали one/two voice autonomous tests, gate при частичном legacy transcript, блокирование при transcription failure и ordering при 12 сообщениях. No-voice прошёл. RED XML/log сохранены.

После первого fix: **6 passed**. Расширенный первый набор: **17 passed, 2 failed** из-за неверного ожидания детерминированного request UUID в двух новых тестах. Проверки исправлены на существующий logical idempotency key; production request ID semantics не менялись. Остальные проверки revision дополнительно требуют изменения самого case_revision/idempotency_key.

Mutation proof: test-only plugin вернул прежний optional-single-transcript путь и пропустил local transcription. **4 failed, 25 deselected**: one/two voice, partial transcript и failure gate снова поймали дефект. Production files при mutation не изменялись; обычные regression runs plugin не загружают.

## GREEN TEST EVIDENCE

| ID | Проверка | Expected | Actual |
|---|---|---|---|
| V1 | `test_v1_no_voice_workflow_is_unchanged`, legacy text-only | No voice: прежний workflow, без вызова transcriber | PASS |
| V2 | `test_v2_v3_autonomous_workflow_transcribes_every_voice[1]` | One voice → local transcript → privacy → extraction input | PASS |
| V3 | Та же проверка `[2]` | Оба текста, правильный порядок | PASS |
| V4 | `test_v4_partial_legacy_transcript_cannot_authorize_extraction`, partial/crash/missing cache tests | Partial/missing transcript → extraction запрещён | PASS |
| V5 | `test_v5_transcription_failure_blocks_before_extraction` | Failure → workflow BLOCKED; extraction call count 0 | PASS |
| V6 | Corrupt committed audio + actual ffprobe rejection tests | Invalid audio → FAILED до transcriber/extraction | PASS |
| V7 | `test_v4_v6_v7_second_voice_failure_never_publishes_partial_input[no_speech]` | Empty result → NO_SPEECH, case BLOCKED | PASS |
| V8 | `test_v8_restart_reuses_completed_items_after_partial_crash` | Сохраняется первый success, повторяется только прерванный; отдельный subprocess повторно не транскрибирует successes | PASS |
| V9 | Second-working-audio change + added-second-voice tests | Revision/idempotency изменены, stale executor cancelled, provider calls 0 | PASS |
| V10 | `test_v10_transcriber_version_and_second_transcript_invalidate_request`, policy-upgrade test | Новый legitimate engine policy/text инвалидирует dependent input | PASS |
| V11 | `test_v11_transcript_crosses_privacy_but_no_audio_or_local_provenance`, PII redaction | B/provider materialization содержит только transcript text и image media; PII проходит существующую redaction | PASS |
| V12 | `test_v12_rebuild_is_deterministic_and_legacy_txt_is_not_overwritten`, >9 ordering | Stable order/bytes/proof/logical revision независимо от mtime; historical TXT bytes сохранены | PASS |

Дополнительно проверены отсутствующие/corrupted cache records, combined/manifest corruption, engine unavailable, cache-directory symlink rejection и crash непосредственно перед completeness commit. Success records не переписываются при reuse; повреждённая derived cache запись восстанавливается только local transcription, не LLM repair.

Unit/integration tests используют injectable fake/stub transcriber. Audio fixture – локально сгенерированный ffmpeg MP3; repeated intake transcode в helper заменён копированием этой synthetic fixture, а настоящие assembly/provenance/index/commit проверки сохранены. Actual decoder preflight проверяется отдельно на валидном и corrupted audio.

### Фактический local adapter smoke

**PASS**, 6.618 s. Локальный macOS Milena синтезировал фразу «На нижних листьях кукурузы появились жёлтые пятна. Междурядья сухие.»; ffmpeg создал synthetic MP3. Faster-whisper 1.2.1 / CTranslate2 4.8.1, CPU int8, model medium, cached revision `08e178d48790749d25932bbc082711ddcfdfbc4f`.

ASR вернул: «На нижних листьях кукурузы появились желтые пятна, между рядями сухие.». Проверялось non-empty распознавание фактическим adapter; это функциональный smoke, не эталонная оценка WER или полевого качества.

`HF_HUB_OFFLINE=1`, `TRANSFORMERS_OFFLINE=1`, `local_files_only=True`; Python socket connect/create_connection в smoke принудительно запрещены. Weights уже существовали; downloads/dependency mutations не выполнялись. Audio SHA-256: `96d077f0f08be7664652421414e5a0df638f0c7667f9d2324eeaf9947fa84f2e`. Полная identity с hashes model files: `build/r02/adapter-smoke.json`.


## RESTART / IDEMPOTENCY

Успешные cache records записываются независимо после каждого audio. COMPLETE manifest публикуется последним, после повторной сверки исходного voice manifest. Crash между элементами или между combined artifact и COMPLETE не делает частичный результат допустимым: gate видит PENDING/несогласованность и блокирует extraction. На новом запуске cache records сверяются по exact input hash/identity/text hash и переиспользуются.

Отдельный subprocess тест подтверждает reuse без in-memory transcript state. Kernel lock освобождается при смерти процесса. Failed/NO_SPEECH не считаются success и не допускают extraction. Existing owner workflow исключает BLOCKED cases из автоматической очереди, поэтому нет бесконечного скрытого retry; восстановление требует явного существующего operator flow после устранения причины.

## PRIVACY / BOUNDARY

Existing `sanitize_transcript_with_evidence` обрабатывает combined text. Тест с известным client name подтверждает redaction при сохранении агрономического текста. Не создавались исключения из privacy policy.

A→B имеет existing role=transcript и sanitized JPEG images, без audio artifact/media. На B existing materializer сохраняет только sanitized `voice.txt`; B request builder использует no-audio compatibility path и не загружает Whisper. Проверены decoded boundary artifacts, media MIME types, отсутствие raw bytes/local filenames/engine metadata и provider input после B materialization.

Cache/proof содержит личный transcript только на A в защищённых локальных files; диагностические exception messages transcriber/decoder не сохраняются как transcript или в workflow status. На B нет audio fallback, нет обращения к внешнему speech service и нет LLM угадывания пропущенного материала.

## REGRESSION

Targeted initial: **439 passed, 1 warning**. Final targeted после двух дополнительных crash/policy tests: **441 passed, 1 warning**. Включены новые R02, все R01, intake/webhook, owner workflow/E2E, stage revision/executor, privacy/boundary/replay и state atomicity.

Полный suite: **1495 passed, 0 failures, 0 errors, 0 skipped, 1 warning, 211.48 s**. Единственный warning прежний: `StarletteDeprecationWarning` о deprecated httpx test client. Environmental failures и скрытых skips нет.

Команда:

```sh
env RUNNER_TEMP=/Users/Ouroboros/AUTOMATIZATION/build/r02/runtime \
  PYTHONDONTWRITEBYTECODE=1 MAX_BOT_TOKEN=regression-fake-token \
  OWNER_USER_ID=900000099 OPENAI_API_KEY= ANTHROPIC_API_KEY= \
  ./scripts/test.sh all -q
```

Во всех сохранённых pytest запусках защитные снимки PASS: git_tree_unchanged, real_cases_unchanged, production_state_unchanged. Отчёт сохранён после завершения тестов. Хеши 14 baseline assets из M0 (prompts, schema sources, profiles и audit) совпали с freeze.

Локальные ignored logs/XML содержат synthetic test data. Ниже hashes для воспроизводимости; ключевые результаты уже отражены в отчёте.

| Evidence | SHA-256 |
|---|---|
| `red.log` | `e1232e45fbeb30d3d7bb4784c6ce15b133cceaca98880c59057ea5e8b8d80713` |
| `red.xml` | `f3f6ebd01f80388e6fa3f1150b0e3f01d35d63acb68a332fc29069c3f53a37c1` |
| `red-safety.json` | `259cf89fa854474752152efbb6330ee4953eed9c6dd300e4b3e0f07b83f8274f` |
| `green-initial.log` | `4aa65a2dc0e4c41a5fcb1f46398a5db27c0812785bf161e4e49c63d6227a015a` |
| `green-initial.xml` | `8e626bb07fab02cc9e57988d0c35c7eac7a619df1c17a3d423937ce267645f8d` |
| `green-initial-safety.json` | `0a222dc402c909508564149a6b02e05a6f7bba446ec15f80f329623be8dda4ba` |
| `green-expanded-initial.log` | `7bc2cb76678c02ca1ba29479727ef4843d629f49f019e9af14f6095ba7a574d8` |
| `green-expanded-initial.xml` | `d8643f5fe146424d0861f44e980f5c6398735baa6ab746abfd73dd9b7f9f0e88` |
| `green-expanded-initial-safety.json` | `5b5af343ae5c7502f51619b0b83076c4cbb38d26be3b492b4496be94c23f01ae` |
| `green-expanded.log` | `ee855c3ef8ebd7d4f8cf9dfa9e160caa8932d0af1f26aa0650f9267f88c1e6a2` |
| `green-expanded.xml` | `682926baf13024695807970d09eeae5f56bed2e73817cfb557b68641e8f08ef0` |
| `green-expanded-safety.json` | `166d012f24fcbe2e5091b7e138e9d0c9073ce8585cbf9ac56d351100d6e17365` |
| `targeted-initial.log` | `774db5d4703451271e7fa5f08cc644e59ea0585e9a8a24d364e50360410b1b21` |
| `targeted-initial.xml` | `842b5c6415f2329c8538d8e49fea3064b612ae33accd8cfbf771869852178406` |
| `targeted-initial-safety.json` | `c1390f222e8da2c8ee4e164eb1421e91e48900f5e992a47902b2b0edacf78e28` |
| `r02_disabled.py` | `752a133add54895c3a8076e0c077dea95a68ecf50e455fbb61f2f2d21df2acaf` |
| `mutation.log` | `5efa923ee9021639703aff8d5ed7eba5e8dde91e0d15b6c40684d9776517e60f` |
| `mutation.xml` | `e36b70d7bf2f01b736b19008921f5592531d8c033ceea943fc2a7a64df82d6c0` |
| `mutation-safety.json` | `063a46e0995011186eeed368afefd5885ac01307e62526409a0cdfa910606225` |
| `targeted.log` | `7361b25563d426cfb07921490dbd1bc4946dccd3b4dacdc34fb3e93dda42db62` |
| `targeted.xml` | `79739ddd224c11e34d4ee2b2f36072d6396be8b13e5a62ef44889fc843c7f435` |
| `targeted-safety.json` | `063a46e0995011186eeed368afefd5885ac01307e62526409a0cdfa910606225` |
| `full.log` | `e50c1d730c9ca5dc05aa994575096ea7ff8f746c3e7cfec756b9cf83f48dcd1d` |
| `full.xml` | `870bae1692a84c6233162fad6361263a0cc59dfd704ca27a730a94c6717ca4bb` |
| `full-safety.json` | `063a46e0995011186eeed368afefd5885ac01307e62526409a0cdfa910606225` |
| `adapter-smoke.py` | `66995ea8931c8b15e594faa1d98d5ead2baeb2edb769963d599e467969e2af97` |
| `adapter-smoke.json` | `03ef5cbb7ecbac3500506e2885a6b4509a6041eea5c50c17ef1de59dd92392b0` |
| `adapter-smoke.log` | `03ef5cbb7ecbac3500506e2885a6b4509a6041eea5c50c17ef1de59dd92392b0` |


## COMPATIBILITY

- No-audio case остаётся прежним: optional existing `voice.txt` поддерживается без загрузки ASR model и без создания voice cache. Это также путь sanitized Server B materialization.
- Если raw audio существует, старые `voice.txt`/`voice_2.txt` не признаются proof полноты и не переписываются. Новое исполнение строит отдельный `.voice_transcription/combined.txt` из подтверждённых записей. Старые manual transcripts могут быть прочитаны историческими потребителями, но не обходят новый gate.
- Historical accepted extraction/report artifacts не мигрировали и не переписывались. Старые completed cases не запускаются массово. При попытке нового анализа/recovery с неподтверждённым audio новый preflight может BLOCKED; это сознательное исключение прежнего silent omission, а не разрешение переписать accepted output.
- Старые committed positions не перенумеровываются. Numeric receive-order fix действует при новой сборке; transcription использует сохранённый authoritative order существующего committed manifest.
- Extraction/reasoning и A↔B wire schemas прежние. Новая versioned proof schema локальна A. Dependencies не обновлялись.

## SAFETY

```text
paid_api_calls = 0
production_changes = 0
real_cases_modified = 0
messages_sent = 0
raw_audio_sent_to_server_b = 0
raw_audio_sent_to_llm_provider = 0
```

Ни SSH, ни production services/configuration/deployment, ни firewall/WireGuard/mTLS, ни provider switch не использовались. Все workflow tests выполнялись на temporary synthetic cases, с fake transport/provider/MAX. Реальные keys не использовались. Standalone smoke использовал локальные cached weights и синтетическую речь; downloads не выполнялись.

## DIFF SUMMARY

Пять существующих production files: `intake.py`, `transcribe.py`, `llm_execution/stages.py`, `owner_test_e2e.py`, `owner_workflow_state.py`. Новый A-only module `voice_transcription.py`, новый test module `tests/test_r02_voice_transcription.py` и этот отчёт. Exact function changes приведены в IMPLEMENTATION.

`git diff --check`: PASS. Один локальный commit согласно workflow `CLAUDE.md`; после commit working tree чист. Push не выполнялся. Commit находится через `git log -1 --format=%H -- docs/openai_migration/R02_DECISION_REPORT.md`. Patch/stat и доказательства тестов сохранены локально в ignored `build/r02/`; новые результаты не включают real case contents.

## REMAINING RISKS

- Smoke доказывает работоспособность локального adapter, не качество ASR на шумном полевом аудио. Whisper может ошибаться; оценка точности распознавания агрономических терминов не заменяется completeness proof.
- Missing weights/engine, NO_SPEECH, corruption и превышение text limit блокируют case до extraction. Автоматического download или обхода gate нет; после устранения причины требуется явное возобновление BLOCKED case.
- Inference остаётся CPU-синхронным внутри existing background worker. Успешные элементы долговечны; текущий элемент, прерванный до atomic success record, при restart выполняется заново. Отдельный inference timeout/новый process supervisor в R02 не вводились.
- Сохранённые исторические positions отражают прежнюю сборку и не мигрируют. Исправление sort гарантируется для новых assemblies.
- R03–R10 остаются открыты. Production readiness и качество OpenAI здесь не утверждаются.

## NEXT STEP

R03 – effective generation profile reproducibility.

R03 НЕ НАЧАТ. После R02 работа остановлена.
