# R07 — pinned SDK / native HTTP contract verification

## RESULT

**DONE / R07 PASS.** Реальные закреплённые SDK прошли локальную проверку HTTP
serialization/deserialization, ошибок, retries, IDs, usage и M2/R06 evidence.
Обнаружен и исправлен один дефект OpenAI error-envelope mapping. Публичных
provider API calls нет. R08 не начат.

Это проверка SDK/wire совместимости, не live account/model access, не подтверждение
provider-side принятия всех параметров/schema, не production readiness и не
завершение миграции.

## STARTING STATE

- Дата: 2026-10-06; `/Users/Ouroboros/AUTOMATIZATION`, `main`, worktree clean.
- Исходный HEAD: `a8bf38fef68671e7d3d2aec5eb076f5cdb4ac568`.
- M0, R01–R06 PASS; baseline: 1564 passed, 0 failures/errors/skipped,
  один известный Starlette/httpx warning.
- До изменений прочитаны R07 task, R06 report, актуальные adapters/config/registry,
  contracts/evidence/usage/deadlines, fake clients, M2/R06 tests и eval/live harness.
- Реализация разрешена запросом «продолжаем» с заданием R07. Выполнены native RED,
  минимальное исправление, GREEN, шесть процессных мутаций, targeted/full regression.
- Коммит локальный, push не выполнялся. R08 и live harness не запускались.

## ENVIRONMENTS / EXACT INSTALLED VERSIONS

| Компонент | Native environment |
|---|---|
| Python | 3.12.14, Clang 21.0.0 |
| Platform | macOS 26.5.2, arm64 |
| openai | **3.8.0** |
| anthropic | **1.6.0** |
| HTTP client SDK | httpx2 **2.13.1** |
| HTTP client base dependencies | httpx 0.28.1 |
| Pydantic | 2.13.5 |
| pytest | 8.4.2 |

SDK pins подтверждены repository-authoritative optional requirements. Новое
изолированное окружение: `build/r07/venv`, установка из `requirements-dev.txt` и
обоих существующих `requirements-server-b-*.txt`. Base `.venv` не менялось:
metadata подтверждает отсутствие openai и anthropic. Существующее
`.venv-anthropic` прочитано для инвентаризации, не изменялось. Dependency pins
в репозитории не обновлялись; установка packages отделена от provider verification.

`build/r07/versions.json` и `install.log` содержат точные сведения. HTTPX2 —
фактический HTTP-клиент этих SDK, а не предположение по старым fake clients.

Команды воспроизведения и устройство suite: [tests/native_sdk/README.md](../../tests/native_sdk/README.md).
Native suite явно исключён из base discovery через `norecursedirs`, запускается
`./scripts/test-native-sdk.sh -q`; отсутствующий или неверный pin даёт отказ,
`importorskip` и скрытых skips нет. Full base suite запускается отдельно.

## CURRENT NATIVE SDK GAPS

Fake SDK clients доказывали intended Python kwargs и canonical mapping, но не
проверяли HTTP path/body, native response models, SDK exception envelope и retries.
R07 устраняет этот пробел настоящими constructors/resources SDK и локальным
HTTP transport. Объекты ответов не собираются вручную как SimpleNamespace.

Найдено существенное различие OpenAI 3.8.0: `_make_status_error` извлекает
`body['error']` в `exc.body`, оставляя полный HTTP JSON в `exc.response`.
Прежний adapter видел только вложенный error и терял top-level usage/output.
Usage-bearing 429 ошибочно становился SAFE_RETRYABLE вместо AMBIGUOUS.

Отдельно исправлено предположение тестового harness: Anthropic использует base URL
без `/v1`, потому что Messages resource добавляет `/v1/messages`. Production
adapter не задавал этот тестовый URL и исправления пути не требовал.

[Официальная документация Python SDK](https://developers.openai.com/api/reference/python)
использована для сверки request IDs, отключения retries и timeout API. Точная
семантика закреплённых packages подтверждена их установленным source и native
тестами; актуальная документация не подменяет доказательство для конкретного pin.

## OPENAI REQUEST CONTRACT

| Adapter / profile | SDK argument → captured HTTP |
|---|---|
| configured_model | responses.create(model=...) → POST `/v1/responses`, JSON `model` |
| prompt_sha256 / canonical prompt | `instructions` = загруженный prompt |
| artifact/media manifest | `input[0].content`: intake, transcript, затем пары label/image по canonical order |
| sanitized JPEG / image_detail | data:image/jpeg;base64 + `detail=high`; bytes совпадают с hydrated JPEG |
| configured/requested/effective cap | EXTRACTION 12000/14000/12000, REASONING 16000/14000/14000; wire effective |
| reasoning_effort | `reasoning.effort=low/high` по стадии |
| temperature policy | requested 0.0 означает unspecified; effective=null, поля temperature на wire нет |
| output_schema_id/SHA/mode | `text.format`: json_schema, extraction_v2/reasoning_v2, strict=true, actual current schema |
| store/stream/truncation | false / false / disabled |
| timeouts | configured=4s, requested=5s, effective=4s, margin=1s, actual HTTP extensions=3s |
| sdk_max_retries | реальный SDK client/with_options max_retries=0; 429/5xx вызывают ровно один HTTP request |

Content-Type=application/json; synthetic Authorization проверяется только в памяти,
в capture сохраняется bool auth_present. Schema проверяется рекурсивно на strict
objects и равенство полному актуальному `structured_output_schema(stage)`; digest
равен ExecutionProfile.output_schema_sha256. Это обе реальные доменные схемы,
не toy schema. Ожидаемый ordered content сравнивается с hydrated artifacts/media,
число/type блоков ограничено: raw audio, local path и voice filename отсутствуют.

Санитизированные детерминированные snapshots:
`tests/native_sdk/snapshots/openai-extraction.json`, `openai-reasoning.json`.
Они сохраняют полную схему и настройки, но заменяют prompt/artifact text/image bytes.

## OPENAI RESPONSE / ERROR CONTRACT

Provider-native HTTP JSON → SDK Response model → OpenAIProvider → ProviderResponse
→ LLMExecutor → parse → structural validation → semantic validation пройден
для EXTRACTION и REASONING. Success artifact fixtures взяты из существующих
синтетических golden fixtures, без изменения доменных правил.

Проверены completed, refusal, incomplete/max_output_tokens; 400/401/403/404;
429; 500/502/503; ReadTimeout и ConnectError через настоящий SDK; реальная
задержка loopback HTTP server с APITimeoutError. Dispositions: обычный 429 без
признаков генерации safe_retryable, 4xx terminal, 5xx/timeout/connection ambiguous;
usage-bearing 429 ambiguous. Application retry scheduler не добавлен.

Native `_request_id` берётся из `x-request-id`; response.id сохраняется отдельно.
Отсутствующий HTTP request ID или response ID остаётся null, без подстановки.
Ошибки сохраняют только безопасную категорию, HTTP status, IDs и usage, без текста.

## OPENAI USAGE

Native response: input=120, cached=20 → uncached=100; output=80, reasoning=30
→ visible=50. Reasoning — подмножество output, не дополнительная стоимость.
Отсутствие optional details сохраняется как null, не ноль.
Refusal/incomplete usage сохраняется. Top-level usage при HTTP error теперь
извлекается из уже прочитанного SDK HTTP response; не теряется и не разрешает retry.
Дополнительные base tests проверяют generated-output evidence без usage и fallback
при malformed/non-object HTTP JSON. Canonical usage v2/R05 arithmetic не менялась.

## ANTHROPIC REQUEST CONTRACT

| Adapter / profile | SDK argument → captured HTTP |
|---|---|
| configured_model | messages.create(model=...) → POST `/v1/messages`, JSON `model` |
| prompt | `system` = canonical prompt |
| cap | `max_tokens` = min(configured stage cap, requested cap), 12000/14000 по стадии |
| artifacts | `messages[0].content` с ordered text blocks, затем canonical image labels/images |
| image | `source.type=base64`, media_type=image/jpeg, точные sanitized JPEG bytes |
| reasoning | thinking.type=adaptive, output_config.effort=low/high |
| temperature / streaming | temperature отсутствует; stream не задан, SDK non-streaming path |
| headers | anthropic-version=2023-06-01, JSON content type, синтетический x-api-key только в памяти |
| SDK options | timeout=3s, max_retries=0 |

Raw audio и приватные paths/names не передаются. Semantic schema digest равен
текущей доменной schema; Anthropic profile честно объявляет local_validation,
поэтому JSON Schema в его request не добавляется. Отдельные snapshots:
`anthropic-extraction.json`, `anthropic-reasoning.json`.

## ANTHROPIC RESPONSE / ERROR CONTRACT

Реальные SDK Message/ContentBlock models обработаны на success, thinking+text,
end_turn и max_tokens. В output_text попадают только text blocks, thinking не
попадает в telemetry/output. Обе стадии проходят structural/semantic validation.

400/401/403/404, 429, 500/502/503, timeout/connection проверены native exceptions.
429/5xx дают по одному HTTP request при одном dispatch. Request ID из request-id
header и message.id независимы, отсутствующий ID остаётся null. Model identity,
stop reason, usage и canonical disposition сохранены. Текст error body не логируется.

## ANTHROPIC USAGE

input_tokens=120 означает uncached, cache_read=20, cache_creation=10;
canonical total=150. Output=80 учитывается один раз. Если cache bucket отсутствует,
он и вычисляемый total остаются null; нельзя вычитать read из input повторно.
Native thinking/max_tokens и usage-bearing HTTP error сохраняют accounting.
Anthropic adapter не потребовал runtime исправлений.

## PROFILE ↔ WIRE CONSISTENCY

По обоим providers и обеим стадиям сопоставлены actual SDK request JSON с
ExecutionProfile: model, stage cap, requested/configured/effective budgets,
SDK timeout/retries, reasoning mode/effort, temperature policy, schema mode/digest,
prompt, images и OpenAI store/stream/truncation. Native installed version входит
в digest. Semantic schema для Anthropic фиксируется для local validation,
а не ошибочно заявляется отправленной API.

Дополнительный native R06 roundtrip использует оба SDK за локальными transports:
OpenAI → Anthropic → OpenAI, подписи A/B, exact route/profile digest в job/result/
telemetry и replay без нового HTTP request. Counts=2/1, bindings неизменны.

Late test: blocking local transport возвращает настоящий SDK object после outer
attempt deadline. B остаётся AMBIGUOUS, поздние usage/IDs записываются в durable
SQLite telemetry, temporary inputs удалены, domain output не публикуется, replay
возвращает исходные signed failure bytes, calls=1. MockTransport намеренно не
навязывает socket read timeout в этом сценарии; реальные SDK read timeouts
независимо проверяются loopback HTTP server.

## SDK VERSION GUARD

Actual profile sdk_installed_version равен 3.8.0/1.6.0 и входит в profile SHA.
Существующие B readiness guards `_validate_openai_config` и
`_validate_anthropic_config` успешно проверены с реальными installed packages.
Подмена metadata.version на 0.0.0-drift отвергается readiness до dispatch;
requests=0. Profile digest при таком drift отличается. Native runner дополнительно
отказывает до pytest при неверном pin. Architecture/readiness guard не обходится
автоматической заменой разрешённого digest.

## NETWORK FAIL-CLOSED

Финальный native GREEN:

| Счётчик | Значение |
|---|---:|
| real OpenAI public calls | 0 |
| real Anthropic public calls | 0 |
| local OpenAI HTTP requests | 24 |
| local Anthropic HTTP requests | 23 |
| blocked non-loopback attempts | 4 |

Большинство запросов обрабатывает httpx2.MockTransport после SDK serialization;
по одному запросу каждого provider приходит на настоящий 127.0.0.1 HTTP server.
Trust_env=false. Endpoint guard принимает только http + literal loopback IP.
Socket/DNS guard блокирует внешний адрес до system resolver/connect.
API ключи синтетические, реальные env values не читаются.

Полный журнал уникальных native запусков, включая RED, snapshot capture,
исправление, мутации и повторный GREEN: `build/r07/network-inventory.json`.
Итого **122 локальных HTTP-запроса каждого provider**, **16 blocked attempts**,
публичных provider calls=0. В исходном RED и M6 намеренно пропущенный URL guard
позволяет только in-process MockTransport обработать external.invalid: никаких
сокетов он открыть не может. Эти локальные callback invocations входят в totals,
но не являются публичными вызовами. Package download traffic не provider traffic.

## IMPLEMENTATION

| Файл | Изменение / причина |
|---|---|
| `llm_execution/openai_provider.py` | `_exception_payload` читает доступный полный native HTTP error JSON; `_normalize_exception` извлекает только generation evidence/usage, сохраняя fallback на exc.body |
| `tests/test_openai_provider.py` | 4 base regression cases: SDK nested error, output-only evidence, malformed/non-object JSON, content privacy |
| `tests/native_sdk/harness.py` | Real SDK constructors, local HTTP capture, endpoint guard, deterministic snapshot sanitizer |
| `tests/native_sdk/conftest.py` | DNS/socket guard, fake env, network counters; repository safety hooks наследуются |
| `tests/native_sdk/native_contract.py` | 50 parametrized native acceptance cases O/A/X |
| `tests/native_sdk/fixtures/*.json` | 24 sanitized provider-native JSON fixtures: success обеих стадий, refusal/incomplete/thinking/stop, 4xx/5xx |
| `tests/native_sdk/snapshots/*.json` | 4 frozen sanitized actual request snapshots, включая полные OpenAI schemas |
| `tests/native_sdk/mutations.py` | 6 explicit process-only monkeypatch mutations, без правки production source |
| `scripts/test-native-sdk.sh` / README | Изолированный воспроизводимый запуск с exact-pin preflight, без dependency install/API calls |
| `pytest.ini` | Явное отделение optional native suite от base discovery, без runtime skip |
| Этот report | Decision/evidence/limits и остановка перед R08 |

## RED EVIDENCE

1. Initial native RED: **6 failed, 28 passed**, `build/r07/red.log/xml`.
   Два отсутствующих OpenAI snapshots; два Anthropic `/v1/v1/messages` harness
   mismatches; два non-loopback URL safety assertions. SDK errors/IDs/usage уже
   прошли 28 тестов. OS/DNS guard действовал даже до transport URL guard.
2. Expanded native RED: **3 failed, 46 passed**, `native-mismatch-red.log/xml`.
   Один реальный adapter defect: native usage-bearing OpenAI 429 classified
   safe_retryable; два неверных новых тестовых ожидания late replay exception.
   B уже корректно возвращал cached signed AMBIGUOUS failure: тесты исправлены
   на exact bytes equality + HTTP requests=1, а не изменением B semantics.
3. Только после зафиксированного SDK mismatch изменён OpenAI adapter.
   Production/domain validators, retries и R06 binding не ослаблялись.

## GREEN EVIDENCE O1–O21 / A1–A16 / X1–X6

| Группа | Доказательство |
|---|---|
| O1–O9 | native_wire[extraction/reasoning-openai]: path/body, actual strict schemas, image/order/detail, transcript-only, reasoning, caps, temperature, store/stream/truncation |
| O10/O16/O17 | errors_single_request: 429/500/502/503 actual SDK, request count=1 |
| O11 | native_transport_exceptions, real_loopback_delayed_read_timeout, native_late_durable_evidence |
| O12 | native_wire: SDK → adapter → executor → structural/semantic PASS |
| O13/O14 | native_variants: refusal/incomplete usage и disposition |
| O15 | native 400/401/403/404 mapping |
| O18/O19 | ids_usage: missing IDs/details, cache/reasoning arithmetic; usage_bearing_native_http_error |
| O20/O21 | profile↔wire assertions, real installed version, readiness drift rejection |
| A1–A5 | native_wire[extraction/reasoning-anthropic]: messages/system/model/caps/images/adaptive effort |
| A6–A9 | validated success, thinking exclusion, end_turn/max_tokens, cache/null accounting |
| A10–A13 | HTTP errors/count, SDK timeout/connection and real delayed loopback |
| A14–A16 | IDs/null, profile↔wire и version guard |
| X1 | Actual SDK response class module checked; raw ProviderResponse metadata contains no SDK models; signed native R06 roundtrip/telemetry serializable |
| X2 | A import subprocess does not import openai/anthropic even when installed; base metadata has neither package |
| X3/X4 | R01/R02 and M2 targeted/full regression; native durable late evidence |
| X5 | R06 base regression and native signed route roundtrip |
| X6 | non-loopback URL, socket/DNS fail-closed; mutation-sensitive guard |

Normal GREEN after runtime fix: 49 passed. После всех мутаций и добавления
native R06 roundtrip: 50 passed. Final native run: **50 passed, 0 failures/errors/
skipped**, 4.78 s; 24 OpenAI-specific, 24 Anthropic-specific, 2 shared tests.
`build/r07/final-native.log/xml`, `final-native-network.json`, `final-native-safety.json`.

## MUTATION EVIDENCE M1–M6

| Мутация | Что намеренно сломано | Фактическое падение |
|---|---|---|
| M1 | SDK max_retries=1 вместо 0 | 4 failed: 429/500 оба providers; каждый HTTP request count=2 |
| M2 | response/message ID подставлен в HTTP request ID | 8 failed: оба providers, включая missing ID cases |
| M3 | profile effective cap +1, wire не меняется | 4 failed: обе стадии обоих providers |
| M4 | Anthropic thinking добавлен в output_text | 1 failed: thinking sentinel exclusion |
| M5 | cache read повторно вычитается из Anthropic uncached | 1 failed: input_uncached 100 вместо 120 |
| M6 | transport URL guard отключён | 2 failed: external.invalid неправильно принят local mock handler |

Каждый процесс exit=1, errors=0; это failures assertions, не setup/collection
errors. Логи/XML/network/safety: `build/r07/M1.*` … `M6.*` и companion JSON.
Source файлы мутациями не менялись. После них normal native GREEN 50 passed и
base targeted/full GREEN. Повторять мутации на production нельзя и не требуется.

## TARGETED REGRESSION

**414 passed**, 21.65 s, 0 failures/errors/skipped. Normal base interpreter,
`./scripts/test.sh all -q` с явными тестами OpenAI/Anthropic config/registry,
LLM executor/deadlines, M2 evidence/usage/pricing, R06 routes, R01 media/R02 voice,
Server A/B/boundary/privacy/replay, eval и mocked live harness tests.
`build/r07/targeted.log/xml`, `targeted-safety.json`.

## FULL REGRESSION

Команда: `./scripts/test.sh all -q`, base `.venv`, fake MAX_BOT_TOKEN/OWNER_USER_ID,
пустые OPENAI_API_KEY/ANTHROPIC_API_KEY, RUNNER_TEMP=build/r07/runtime,
PYTHONDONTWRITEBYTECODE=1.

**1568 passed, 0 failures, 0 errors, 0 skipped, 1 warning**, 214.10 s, exit=0.
Единственный warning — прежний StarletteDeprecationWarning: httpx в
starlette.testclient. Dependencies ради него не менялись.
`build/r07/full.log/xml`, `full-safety.json`.

Shell syntax, Python AST и git diff --check пройдены. Native suite учитывается
отдельно и не маскируется skipped tests в base regression.

## SECURITY / PRIVACY

Native HTTP capture хранится только в памяти. Authorization/x-api-key values не
записываются в capture: только auth_present. Durable snapshots заменяют canonical
prompt, artifact text и base64 image contents, сохраняя структуру/schema/settings.
Private filename/path, geo sentinel 55.7558, raw audio, key value, rejected text
и hidden reasoning отсутствуют в ожидаемых snapshots/telemetry. Исходные JSON
response fixtures содержат только синтетические test sentinels для rejection/
thinking: это тестовый вход, не сохранённые реальные рассуждения или user content.

Telemetry не сохраняет error prose или native SDK objects. OpenAI fix использует
полный error payload только в памяти для bounded canonical fields; SDK error
message/output content не попадают в ProviderResponse output_text или evidence.
Фактические raw metadata и serializable result проверены; domain artifacts
проходят существующие validators без ослабления.

## COMPATIBILITY

Новых wire/schema/database versions нет. Historical jobs/results/telemetry не
переписываются; R01–R06 regressions проходят. Изменение source адаптера меняет
существующий M2 adapter_sha256 и profile digest: ранее разрешённые routes остаются
immutable и отвергают drift. При будущем deployment нужен обычный explicit
preauthorized profile/release update, автоматической переавторизации нет.
Никакие реальные routes/profiles/catalogs в R07 не менялись.

## SAFETY

Real OpenAI calls=0; real Anthropic calls=0; paid calls=0; production changes=0;
real cases modified=0; messages sent=0; real provider switch=0. SSH/production
A/B/systemd/SQLite/firewall/WireGuard/mTLS не использовались. Новые SDK packages
установлены только в ignored local verification environment.

Safety snapshots RED, expanded RED, GREEN, M1–M6, final native, targeted и full:
`git_tree_unchanged=true`, `real_cases_unchanged=true`,
`production_state_unchanged=true` для каждого запуска. Evidence:
`build/r07/*-safety.json`. Это сравнение состояния до/после тестов;
ожидаемые изменения разработки между запусками фиксируются в Git.

## DIFF SUMMARY

Runtime change ограничен одним OpenAI error mapping. Остальные изменения —
native fixtures/snapshots/harness, test runner/config, regression tests и report.
Anthropic runtime, prompts, domain schemas, requirements, `cases/`, `refbook/`,
production configuration не менялись. Evidence и точные SHA-256:
`build/r07/evidence-sha256.json`; воспроизводимые fixtures/tests входят в Git.
Один локальный коммит на русском, SHA указан в итоговом ответе; push отсутствует.

## REMAINING RISKS

- R08: live account/model access, bounded production-like smoke, recovery/rollback
  ещё не проверены. Local SDK serialization не доказывает принятие запроса live API.
- R09: paired agronomic quality benchmark не выполнялся.
- R10: prompt/documentation alignment не выполнялся, доменные prompts сохранены.
- R11: retry scheduler/Retry-After/jitter остаётся вне scope; SDK retries=0,
  application default attempts=1. Usage-bearing/ambiguous errors нельзя повторять.
- R12: subprocess budgets/long-lived metrics остаются отдельным прежним риском.
- HTTP fixtures синтетические и намеренно детерминированные: не исчерпывают все
  будущие provider extensions, потоковый режим или live infrastructure failures.
- Pinned native SDK совместимость не разрешает удаление Anthropic или production
  switch. Production deployment и новая route authorization требуют отдельного этапа.

## NEXT STEP

**R08 — bounded live OpenAI production-like smoke / recovery / rollback.**
**R08 NOT STARTED.** После отчёта и локального коммита R07 работа остановлена.
