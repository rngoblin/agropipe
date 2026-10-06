# M2 – R03 + R04 + R05 decision report

## RESULT

**DONE. R03=PASS, R04=PASS, R05=PASS. P0 remaining=0.** Только M2; R06 не начат.

## STARTING STATE

- Starting commit: `5d9503b6ae00e615d2066f2b83363974ed9a99ae`, branch `main`, рабочее дерево чистое.
- Предыдущие решения: M0/R01 `ac355967cb4a9ac95a02aa317be1350173c0a2a1`, R02 `5d9503b…`.
- Baseline предыдущего принятого состояния: 1495 passed, 0 failed/errors/skipped, одно известное предупреждение Starlette; источник `docs/openai_migration/R02_DECISION_REPORT.md`.
- Инструкции M2 прочитаны как два фрагмента одного задания. Исполнение локальное, fixture-only. Исходный `OPENAI_MIGRATION_AUDIT.md`, prompts, domain schemas, cases, refbook и production config не изменялись.

## CURRENT EXECUTION MODEL

До изменений: A строит canonical request и generation requirements; B выбирает provider/config, материализует обезличенные inputs во временную папку; адаптер ограничивает tokens/timeout конфигом B, формирует Responses/Messages payload; executor разбирает JSON, проверяет структуру, выполняет разрешённую нормализацию, проверяет semantics; B подписывает результат и сохраняет его в SQLite. Папка с provider response, attempt и normalization evidence удаляется.

| Значение | До M2 | После M2 |
|---|---|---|
| Requested cap/timeout | В request | Сохранены также в immutable profile |
| Effective B model/effort/caps/schema/temperature | Рассеяны в runtime config и адаптере | Снимок перед dispatch, SHA-256 |
| Provider returned model | Sanitized metadata/result | Отдельно от model, отправленной провайдеру |
| HTTP request ID / response ID | Допускался fallback response → request | Раздельно, отсутствие = null |
| Fence/order transformations | Локальные временные файлы, fence не учитывался | Минимизированные hashes и stable IDs в SQLite |
| Cache/reasoning/write usage | Несовместимая v1 семантика, часть полей терялась | Canonical usage v2 в каждой telemetry attempt |
| Cost | Универсальное input − cache, частичные суммы | Provider-neutral buckets, Decimal, полнота |

A остаётся provider-blind. Его generation/request builders и приём исторических подписанных результатов сохраняются. Структурные и агрономические validators не ослаблены.

## ROOT CAUSES

**R03.** Request не описывал весь effective B config. Canonical temperature мог молча игнорироваться; config не имел сохранённого immutable digest, не было явного requested/effective различия.

**R04.** Основная evidence находилась внутри temporary case. После cleanup нельзя было проверить normalization; response ID мог подставляться вместо HTTP request ID. Поздние результаты bounded call отбрасывались целиком.

**R05.** OpenAI input включает cached subset; Anthropic input – noncached bucket. Универсальное вычитание cache ошибочно для Anthropic. Cache creation и reasoning usage терялись; legacy/частичный usage мог превращаться в правдоподобную точную стоимость.

## DESIGN

```text
Canonical Request
  → frozen provider/config snapshot
  → ExecutionProfile + deterministic digest
  → durable running telemetry checkpoint
  → provider dispatch (existing retry policy)
  → canonical response/usage
  → normalization + structural/semantic validation
  → immutable completed telemetry
  → signed legacy result / existing durable job
  → attempt-based pricing and evaluation

Late response → separate immutable late evidence; execution stays AMBIGUOUS.
```

New evidence contracts размещены отдельно от исторического A↔B result. Pydantic сериализует `ProviderTokenUsage` в старом `TokenUsage`-typed result как прежний base contract; расширение `canonical` явно сохраняется в новой telemetry. Поэтому не требуется косметическое изменение wire version и переписывание старых signatures/checksums.

## EXECUTION PROFILE CONTRACT

`agro.llm.execution_profile/v1.0`, frozen Pydantic model, extra fields forbidden.

Содержит profile ID, provider, stage, requested model override (null: A модель не выбирает), configured model (модель фактического provider request), pinned SDK identity/version, installed SDK version или null, native/injected client mode, adapter source digest; requested/configured/effective token caps и timeouts, SDK timeout; application max attempts/allowed dispositions и SDK retries=0; reasoning mode/effort; requested/effective temperature; prompt ID/version/hash; output schema ID/hash/mode; image detail; store/stream/truncation.

В runtime B profile ID передаётся из уже проверенного `RuntimeConfig.execution_profile`. Для standalone execution используется provider/stage/v1 identity. Provider returned model принадлежит attempt и не входит в profile digest.

Canonical encoding: UTF-8, JSON `ensure_ascii=False`, `sort_keys=True`, separators `(',', ':')`, завершающий LF. Digest: `sha256:` + lowercase SHA-256. В нём нет timestamp, path, mtime, repr, Python object hash или credentials. SDK installed identity честно null при fake-client тестах без установленного SDK.

Binding: executor копирует provider config до dispatch. SDK client holder, capacity semaphore, counters и durations остаются общими; configuration snapshot изолирован. Running checkpoint с полным profile и его digest сохраняется до provider execute. Последующая замена исходного B config не меняет payload подготовленной попытки. SQLite запрещает изменение binding между running/completed/late фазами.

Пример: request=48000, configured=16000, effective=16000. Timeout и SDK margin фиксируются отдельно.

**Temperature compatibility:** политика `legacy_zero_unspecified/v1` явно документирована в `GenerationRequirements` и profile. Исторические zero/None означают отсутствие override, сохраняют старое поведение и идентичность request. Ненулевой override разрешён только если совпадает с поддерживаемым configured OpenAI value; несовпадение или неподдерживаемый Anthropic override отклоняется до dispatch. Чтобы явно выставить zero, оператор задаёт zero в B config. Это versioned deprecation прежнего zero-default, а не обещание применить проигнорированное значение.

## TELEMETRY CONTRACT

`agro.llm.telemetry/v1.0`:

- Job/request/attempt IDs, attempt number, stage, profile snapshot/hash; prompt/schema hashes находятся в profile; input manifest и validator source digest – в attempt.
- `created_at`, dispatch-intent checkpoint `dispatched_at`, `completed_at`; `running`, `completed`, `late` – отдельные immutable phases.
- `client_request_id=null`: отдельный клиентский HTTP correlation header раньше не отправлялся, выдуманный ID не добавлен. `request_id` – application request. `provider_http_request_id` – только реальный HTTP request ID; `provider_response_id` – response/message ID. Returned model хранится отдельно.
- `queue_ms=null`: корректного замера очереди этот слой не имеет. `provider_ms` – span adapter execute (включает local wait), `validation_ms` – span локальной validation/publication, `total_ms` – attempt span. Это не выдуманные серверные тайминги provider. Для late evidence измеряется время фактического позднего завершения, validation не утверждается.
- `raw_sha256` – SHA-256 полученного output text, `normalized_sha256` – output после разрешённых transformations; без transformation hashes равны. Hash принятого canonical domain JSON остаётся в существующем result/output_sha256. Форматирование JSON при storage не объявляется смысловой правкой.
- Structural/semantic statuses и один allowlisted rule ID, без validator error messages с отвергнутым текстом. Validator digest включает artifact contracts, stages, normalization, CHECK_EXTRACTION, CHECK_REASONING и version_rows.
- Canonical usage или null; failure_category берётся только из закрытого Literal списка существующих adapter/executor кодов, failure_layer отдельно отмечает preflight/provider/parse/structural/normalization/semantic/publication. Ни exception prose, ни произвольные provider categories не копируются. Status/disposition представляют SUCCESS, SAFE_RETRYABLE, AMBIGUOUS, TERMINAL и CANCELLED через существующий status/disposition contract.

Status/validation в telemetry описывают LLM executor. Последующая B privacy validation и итоговый job status остаются в существующем signed result; это отдельный слой, не скрытый успех публикации.

Normalizers не менялись. Разрешены только:

| ID | Version | Hash domain | Доказательство сохранения смысла |
|---|---|---|---|
| STRIP_MARKDOWN_FENCE | 1.0 | Raw UTF-8 text → точное содержимое внутри разрешённого fence | Только существующее снятие внешней синтаксической обёртки |
| STABLE_HYPOTHESIS_ORDER | 2.0 | Canonical JSON до/после | `_assert_order_only`: равенство всех прочих полей и Counter полного содержимого rows |

В durable contract не попадают object labels, названия гипотез и прочие текстовые поля старого подробного normalization provenance. Semantic repair и новый LLM repair отсутствуют.

## USAGE CONTRACT

`agro.llm.usage/v2.0`, unknown = null, известный zero = 0. `input_partition` явно определяет аддитивность input buckets.

| Bucket | OpenAI Responses | Anthropic Messages | Семантика |
|---|---|---|---|
| input_total_tokens | usage.input_tokens | uncached + read + write, только если все известны | Полный input |
| input_uncached_tokens | input_total − cache_read, когда оба известны | usage.input_tokens | Non-read input для OpenAI; отдельный additive uncached для Anthropic |
| input_cache_read_tokens | input_tokens_details.cached_tokens | cache_read_input_tokens | Subset OpenAI total / additive Anthropic |
| input_cache_write_tokens | input_tokens_details.cache_write_tokens, если присутствует | cache_creation_input_tokens | OpenAI informational subset, уже в non-read input; Anthropic additive |
| output_total_tokens | output_tokens | output_tokens | Полный output, считается один раз |
| output_reasoning_tokens | output_tokens_details.reasoning_tokens | null при отсутствии достоверного отдельного поля | Subset output, не прибавляется к output_total |
| output_visible_tokens | output_total − reasoning, когда оба известны | null | Только доказуемое derived значение |

Mappings находятся только в provider adapters. Eval не читает SDK object shapes. Legacy `TokenUsage` остаётся читаемым, но не считается доказанным основанием для новой стоимости.

## OPENAI MAPPING

Responses API, strict `text.format.json_schema`, requested model, explicit image detail, store=false, stream=false, truncation=disabled сохранены и сверяются с profile в тестах. SDK retries остаются 0. Pin OpenAI SDK – 3.8.0, Anthropic – 1.6.0; pins не менялись. Refusal/incomplete и mismatched model не превращаются в успешный output, но известный usage сохраняется. HTTP request ID и response ID раздельны, absence=null.

Usage-bearing exceptions и SDK TimeoutError сохраняют известный usage. Local deadline оставляет AMBIGUOUS; поздний ответ даёт отдельную accounting evidence, без публикации domain output и без новой попытки.

Источники по shapes/семантике: [OpenAI reasoning items](https://developers.openai.com/cookbook/examples/responses_api/reasoning_items), [Responses API reference](https://developers.openai.com/api/reference/resources/responses/methods/retrieve). Большая reference-страница не загрузилась целиком через браузер; usable официальная cookbook-страница и существующие fake contracts использованы для проверки, не как доказательство native pinned SDK.

## ANTHROPIC MAPPING

Messages API: `input_tokens` сохраняется как uncached; cache read и cache creation/write учитываются отдельно. Output считается один раз. Stop reason сохраняется как safe metadata. Thinking blocks не входят в output text или telemetry. Adaptive thinking/effort, fallback и existing retry semantics сохранены.

Официальное описание input partition: [Anthropic prompt caching](https://platform.claude.com/docs/en/build-with-claude/prompt-caching). Текущие реальные цены в этом задании не проверялись и не утверждаются.

## COST MODEL

`agro.llm.pricing/v1.0`: snapshot ID, provider, model, currency, unit=per_1m_tokens, effective_date, Decimal rates для uncached/read/write/output. Tests используют только synthetic tariffs. Полное совпадение provider/model обязательно. Unknown usage/rate не заменяется zero.

Input partition определяет buckets расчёта. Reasoning не добавляется к output повторно. Canonical rate для OpenAI non-read input включает его informational write subset; отдельная additive write rate применяется к трёхкомпонентному partition. Для неизвестных или неподдержанных pricing assumptions total должен оставаться неизвестным.

`Cost`: amount, known_subtotal, COMPLETE/PARTIAL/UNKNOWN, currency и pricing snapshot reference. Одна попытка – минимальная единица; `aggregate` учитывает все attempts. При хотя бы одной неизвестной попытке amount=null; известный subtotal доступен с PARTIAL. Разные валюты не суммируются.

Eval загружает canonical telemetry каждой попытки, включая late evidence; проверяет actual returned model против pricing. Старые snapshots/usage продолжают читаться, но стоимость UNKNOWN. Eval suite/stage_result/run v1.1 явно версионируют новое представление pricing/completeness; v1.0 остаётся читаемым. Accounting policy нового eval – canonical/v2. Stage/run aggregates распространяют null вместо ложной точности и дополнительно проверяют completeness, включая historical numeric estimates. Live ledger теперь не пропускает неизвестную attempt при суммировании tokens.

Synthetic exact example: Anthropic uncached=10, read=100, write=40, output=20; rates 1 / 0.1 / 2 / 1 per million → Decimal 0.00012 USD. Две такие попытки → 0.00024; одна известная + одна unknown → total=null, subtotal=0.00012, PARTIAL.

## IMPLEMENTATION

| File | Functions/classes | Было → стало; причина |
|---|---|---|
| llm_execution/evidence.py | ExecutionProfile, PreparedExecution, prepare_execution, Telemetry, Transformation | Новый immutable configuration/evidence contract, canonical digest, validators |
| llm_execution/usage.py | CanonicalUsage, ProviderTokenUsage, Pricing, Cost, estimate, aggregate | Новая provider-neutral usage/cost модель с null/completeness |
| llm_execution/contracts.py | GenerationRequirements.temperature | Явная документированная legacy deprecation без изменения сериализованного request |
| llm_execution/openai_provider.py | _usage, _response_metadata, execution_settings, execute | Canonical mapping, separate IDs, profile settings, image detail, predispatch override check, exception/late usage, общий SDK client/counters для snapshots |
| llm_execution/anthropic_provider.py | Аналогичные adapter methods | Uncached/read/write semantics, stop reason и отсутствие thinking content |
| llm_execution/executor.py | LLMExecutor._execute_once | Profile binding до dispatch, durable sink, safe normalization/validation evidence, late accounting |
| llm_execution/deadlines.py | BoundedCalls.run | Optional late observer; SDK timeout exception сохраняет известные поля; retry policy прежняя |
| server_boundary/durable_store.py | SQLiteBJobStore | Schema 2 с immutable bounded phases, version-1 migration/read, binding check, retention cleanup, private new DB creation |
| server_boundary/server_b.py | ServerBService | Передача durable sink/job/profile ID до temp cleanup |
| server_boundary/b_service.py | main | Передача уже проверенного execution_profile ID |
| evals/contracts.py | EvalSuite, EvalUsageCost, EvalStageResult, EvalRun | New pricing union, completeness, explicit v1.1 + v1.0 reader |
| evals/evaluator.py | _estimate_cost, _attempt_costs, score_execution | Каждая attempt из canonical telemetry, nullable totals, сохранение known subtotal |
| evals/live_openai.py | score_execution call, _usage, _stage_stats | Evidence path; unknown attempt не исчезает из totals; legacy estimate не становится COMPLETE |
| evals/compare.py | aggregate_results | Сводная цена формируется только из COMPLETE estimates |
| evals/saved_run_replay.py | score_execution call | Передача evidence path |
| tests/test_m2_execution_evidence.py | P/T/U + integration regressions | Новые hermetic acceptance tests |
| tests/test_evals.py | Legacy pricing test | Legacy numeric guess → UNKNOWN; корректная canonical arithmetic отдельно доказана M2 tests |
| tests/test_openai_live_eval.py | Legacy fixture expectations | Старый fixture не получает выдуманную canonical цену; остальные sequential/bounded checks сохранены |
| tests/test_server_b_physical_readiness.py | SQLite version check | Ожидается schema 2; future version rejection сохранён |

## RED TEST EVIDENCE

Все логи: `build/m2/` (ignored, не удалены).

- `red.log`: 16 failed до production changes: отсутствуют profile/usage/cost contracts, override молча исполняется, IDs объединяются.
- `red-durable.log`: durable store не имеет reader; 2 failed/19 passed. Второе падение было ошибкой fixture теста ordering (corn не содержит objects); исправлено выбором существующего nut fixture, normalization policy не менялась.
- `red-failures.log`: 2 failed/21 passed: usage-bearing exception и late callback.
- `red-eval.log`: 1 failed/23 passed: evaluator не принимает canonical pricing/usage.
- `red-timeout-ledger.log`: 2 failed/34 passed: Future wrapper теряет SDK timeout usage; ledger выбрасывает unknown attempt.
- `red-failure-category.log`: 2 failed/36 passed: ещё не сохранялись известные safe failure category/layer; добавлены без изменения retry policy.
- `red-legacy-aggregate.log`: 2 failed/39 passed: legacy numeric estimate с PARTIAL/UNKNOWN ошибочно попадала в полный aggregate; теперь summaries требуют COMPLETE.
- Промежуточные implementation regressions сохранены: `targeted-first.log` (9 падений общего counter после snapshot copy), `targeted-second.log` (7 падений из-за отсутствующего case_dir в eval). Исправлены; последующие targeted/full прогоны проходят.

## GREEN TEST EVIDENCE

| Requirement | Evidence |
|---|---|
| P1 | Stable canonical digest, reversed dict insertion order |
| P2/P3/P4 | Model/effort/token cap mutations; actual outgoing payload checks |
| P5/P6 | Schema/prompt hash mutation changes profile digest |
| P7 | Image detail mutation + actual payload detail equality |
| P8 | Unsupported temperature rejected, zero calls |
| P9 | Requested 48000 / configured-effective 16000 |
| P10 | Original provider config replaced after preparation; dispatched model/cap remain bound |
| Дополнительный R03 | Retry policy mutation, incompatible version/digest rejection |
| T1/T2 | SQLite survives temp removal; new store and separate Python process read identical digest |
| T3 | No transform: equal raw/normalized hashes, changed=false |
| T4 | Fence transformation, hashes differ, structural failure safe evidence |
| T5 | Multiset preservation; executor persists STABLE_HYPOTHESIS_ORDER, no labels/content |
| T6/T8 | Rejected-text/key/transcript/geo/filename/thinking sentinels absent from all new evidence files |
| T7 | Response ID cannot substitute absent HTTP request ID; late IDs also remain distinct |
| T9 | Profile digest + immutable phase binding; unsupported versions/digests rejected |
| U1/U2/U3 | OpenAI no-cache/cache/reasoning subset mappings |
| U4/U5/U6 | Anthropic uncached/read/write partition |
| U7 | Missing fields remain null |
| U8 | Refusal/incomplete, usage-bearing errors, SDK timeout and late response preserve usage |
| U9/U10 | Exact Decimal synthetic price; missing snapshot → unknown |
| U11/U12 | Two known attempts sum; mixed unknown gives PARTIAL and null total, including evaluator integration |

Targeted final: **366 passed, 21.64 s** (`targeted-final.log/xml`, safety snapshot). Includes adapters, generation config, executor, normalization, B/boundary/network, eval/pricing, R01/R02.

Full final: **1536 passed, 0 failed, 0 errors, 0 skipped, 1 existing warning, 201.84 s** (`full-final.log/xml`, `full-final-safety.json`). R01/R02: PASS. Новых M2 tests: 41.

Предыдущий полный GREEN перед добавлением failure category/layer: 1531 passed, 0 failed/errors/skipped, 203.27 s; все safety gates=true (`full-1531.log/xml`, `full-1531-safety.json`).

## MUTATION EVIDENCE

`build/m2/m2_mutation.py` is an ephemeral pytest plugin; only process memory is patched, production files are not edited.

| Mutation | Test | Result |
|---|---|---|
| Use original mutable provider instead of bound snapshot | P1/P9/P10 | 1 failed, expected |
| Drop normalization transformations | T3/T4/T6/T8/T9 | 1 failed, contract/evidence rejects loss |
| Restore response→HTTP request ID fallback | T7 | 1 failed |
| Subtract cache from Anthropic uncached input again | U4/U5/U6 | 1 failed |

All four processes exit 1 with actual test failures (`mutation-results.json`); safety snapshots preserved. Subsequent unmutated regression is green.

## DURABILITY

SQLite schema version 2 adds `llm_telemetry`, retaining jobs/attempts/results and their exact bytes. Schema 0/1 initialization upgrades only the fixture DBs exercised here; unsupported future versions fail closed. No production DB was opened or migrated.

Each transaction uses existing WAL + synchronous=FULL/foreign keys. Immutable key: job_id + attempt_id + phase. Record ≤65536 bytes; ≤15 records per job (five attempts × running/completed/late). Request/job correlation and profile/input/validator binding are checked. No unbounded in-process telemetry collection.

New DB created mode 0600; atomic local evidence files mode 0600. Running evidence precedes dispatch. Completed/late evidence survives cleanup and restart. Late evidence never recreates a deleted temp folder. A process killed before any observable response leaves running/ambiguous evidence and unknown usage, not a fabricated zero.

Terminal telemetry is deleted with its job through existing retention policy, default 30 days. Ambiguous jobs retain their existing explicit-resolution lifecycle. They are not silently retried or newly garbage-collected by M2. MemoryBJobStore remains an explicitly volatile test backend; runtime uses SQLite.

## PRIVACY / SECURITY

Only metadata, bounded identifiers, hashes, statuses and token counts enter the new durable records. No API key, Authorization header, raw prompt/user content, transcript, images/audio, private path/filename/geo, hidden reasoning, complete SDK body, rejected validator text or normalization labels is copied.

Synthetic privacy tests place independent sentinels in credentials, transcript, output, hidden reasoning, fake SDK body and private-looking filenames. None appear in telemetry_started/telemetry JSON. Source prompts/domain schemas/media boundary unchanged. R01 and R02 remain green.

## REGRESSION

First full run: **1517 passed, 2 failed, 1 teardown error, 1 existing warning, 199.88 s**. Its two failures were old expected SQLite schema 1 and old exact-price assertion for legacy usage. Both expectations were changed deliberately to new version/UNKNOWN; replacement M2 tests prove exact canonical arithmetic and historical DB byte preservation.

The teardown safety error reported only `.backup_state_*` change. Git tree, cases and all named protected paths were unchanged. Read-only verification found loaded `com.agropipe.backup` and matching existing log events `backup_ok` at 2026-10-06 15:11:09 and 15:11:32, matching marker mtimes. The agent did not launch/stop/change that service. This run is not hidden or called green; `full-first.log/xml` and `full-first-safety.json` are retained.

Final regression and all safety gates: **PASS**: git_tree_unchanged=true, real_cases_unchanged=true, production_state_unchanged=true; `full-final-safety.json`.

Existing warning: Starlette testclient/httpx deprecation. No SDK/dependency upgrades or new skips.

## COMPATIBILITY

- LLM request/attempt/result and signed A↔B job/result versions, signatures and checksum calculation remain unchanged. Canonical v2 usage is carried in an explicit separate telemetry contract, not smuggled into v1 wire payload.
- Old `TokenUsage` and records without profile/telemetry are readable and remain legacy/incomplete. No automatic backfill.
- Fixture DB migration 1→2 leaves existing signed_result bytes unchanged; old jobs have an empty telemetry reader result, not an invented profile.
- Eval v1.0 inputs/results remain readable; new v1.1 output declares accounting/completeness changes. Legacy pricing alone does not prove cost.
- Schema-1 binary не может открывать schema-2 DB: rollback такого бинарника требует отдельного совместимого deployment plan; в M2 production migration не выполнялась.
- Invalid telemetry/profile version or digest fails closed. Actual provider switch/rollback remains R06.
- Both optional SDK packages were absent locally. Native pinned-SDK HTTP tests were therefore not run; fake-client contracts and existing adapters were tested. R07 remains open. No package was downloaded.

## SAFETY

```text
paid_api_calls = 0
production_changes = 0 (agent actions)
real_cases_modified = 0
messages_sent = 0
provider_switch = 0
SSH / deploy / production migrations = 0
```

All execution used fake providers or repository fixtures. No real keys, real cases or real messaging. Existing background backup marker updates from the first full run are disclosed above and are not attributed to M2.

## DIFF SUMMARY

Only execution/accounting/evidence, B persistence integration, eval contracts, relevant tests and this report. No prompts, extraction/reasoning schemas, R01/R02 implementation, fixtures with real pricing, dependency pins, production environment or server configuration changed. Final `git diff --check`: **PASS**. One local Russian commit, no push.

## REMAINING RISKS

- R06: coordinated provider switch/rollback without provider logic leaking into A; not started.
- R07: actual pinned SDK/native HTTP contract verification remains separate; installed SDKs absent.
- R08: new bounded full smoke, recovery and rollback under separate live authorization.
- R09: paired benchmark, corpus identity and quality/acceptance comparability.
- R10: align prompts and operational documentation; untouched here.
- R11: broader execution/error/retry taxonomy; existing policy preserved. Late usage observation does not authorize retry or output publication.
- R12: existing provider_durations_ms / operational logs can accumulate in memory; M2 does not implement a metrics/retention redesign. Existing ambiguous job lifecycle still requires explicit resolution.
- Real prices, actual paid charges and live provider quality are not established by synthetic tests.

## NEXT STEP

R06 – coordinated provider switch / rollback without provider logic leakage into A.

**R06 – NOT STARTED.**
