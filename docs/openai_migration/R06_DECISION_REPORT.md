# R06 — coordinated provider switch / rollback

## RESULT

**DONE / R06 PASS.** Локальные проверки подтверждают immutable route/profile
binding, атомарное переключение новых jobs, recovery и обратное переключение.
Provider routing and rollback architecture is ready for the next verification stage.
Это не подтверждение готовности production deployment или завершения миграции.

## STARTING STATE

- Дата: 2026-10-06. Репозиторий: `/Users/Ouroboros/AUTOMATIZATION`, ветка `main`.
- Исходный HEAD: `0ed92ae0aa2c5cae5021cbefc079f984e1c7a93f`, worktree clean.
- До изменений прочитаны Desktop audit, M0/R01, R02, M2/R03–R05 decision reports,
  R06 task и соответствующий код HEAD. Предыдущий checkpoint: M0, R01–R05 PASS;
  1536 passed, один известный warning. Неизвестных изменений не обнаружено.
- Пользователь явно разрешил реализацию: «делаем r06». Сначала восстановлено
  состояние проекта, затем выполнены RED → implementation → GREEN → mutations
  → targeted GREEN → full regression. Push не выполнялся.

## CURRENT ROUTING ARCHITECTURE

`operator preauthorized projection → A RouteStore default → signed owner case
catalog → immutable per-job binding → signed job v1.2 → B admission → exact
prepared execution profile → original provider → durable telemetry v1.1 → signed
result v1.1 → A exact route/request/result verification`.

A хранит только непрозрачные идентификаторы, digest, release/compatibility и
нейтральные бюджеты стадий. B хранит отображение route → adapter/model/config/SDK
и credential reference. Единственный scoped runtime обслуживает обе заранее
проверенные конфигурации на owner-test порту 8444; worker=1, queue=0.

## ROOT CAUSES

В исходном HEAD A сравнивал provider/model/reasoning_effort/store. M2 вычислял
profile digest, но digest не входил в авторизованную A route identity и signed
job/result. Legacy provider installers были асимметричны, а release rollback
не учитывал routed contracts поверх SQLite v2. Эти четыре причины устранены
в пределах R06; автоматический fallback не добавлен.

## DESIGN

Добавлены отдельная A SQLite route store, нейтральные immutable projections,
B-private bound routes и небольшой операторский CLI. Использованы существующие
HMAC, mTLS, owner-only authorization, logical job ID, M2 prepare_execution,
SQLite B job states и replay/reconciliation. Общий framework и доменные
prompts/schemas не переписывались. Подготовка и импорт проекций — явный
контрольный канал; readiness не авторизует неизвестные digest автоматически.

## ROUTE CONTRACT

`ExecutionRoute` v1.0: route_id, execution_profile_id, exact release SHA,
enabled, scope=owner-only, ordered extraction/reasoning capabilities и отдельный
execution_profile_sha256 каждой стадии. SHA-256 канонической проекции включает
все эти поля. `RouteBinding` v1.0 фиксирует route_id, route_sha256, profile ID,
stage profile SHA, release, stage и compatibility.

Compatibility: job=1.2, result=1.1, B database=2, route=1.0,
execution profile=1.0, routed telemetry=1.1. Provider adapter/source/config/SDK
идентичность входит в существующий M2 execution profile; B проверяет её digest.
Неизвестные поля/версии и неполный набор стадий отвергаются.

## DEFAULT VS BOUND ROUTE

Default — единственная строка active в A route store. Binding — отдельная
immutable строка по существующему logical job ID. Switch не меняет job ID и не
переписывает bindings. Повторное создание того же job возвращает исходную
привязку; конфликт отвергается. Привязка коммитится до публикации A job, поэтому
crash между этими действиями не позволяет выбрать другой provider при restart.

Case authorization v1.2 подписывает ограниченный снимок предварительно
установленных разрешённых маршрутов того же release. Новый job получает текущий
default только внутри этого снимка. Добавленный позже маршрут не расширяет
существующее разрешение. EXTRACTION и следующий REASONING могут получить разные
заранее разрешённые маршруты; каждый уже созданный job остаётся неизменным.

## PROFILE DIGEST BINDING

B recomputes profile при preflight и перед execution, сравнивает его с digest
signed job, затем передаёт тот же prepared plan исполнителю. Config drift и
generation mismatch дают отказ до provider dispatch. Routed telemetry содержит
route_id и фактический profile digest. Signed result включает исходный verified
binding. A проверяет точное равенство binding result и durable job вместе с
существующими request/input/provenance/checksum/signature проверками.

В тестах результат с намеренно неверным digest заново корректно подписан fake
B key: A всё равно отказывает. Подмена route в wire без новой подписи также
отвергается. У A нет необходимости вычислять provider-specific profile.

## SWITCH TRANSACTION

CLI проверяет target projection, mTLS readiness, release, generic budgets и
таймауты. B readiness включает проверку adapter registration, credential reference,
SDK/profile identity и database schema. Затем RouteStore выполняет
`BEGIN IMMEDIATE`: повторно читает immutable target, читает old default,
обновляет default, добавляет audit и перечитывает active; commit общий.
SQLite synchronous=FULL. Исключение до commit откатывает default и audit.

Audit v1.0 содержит event ID, UTC timestamp, old/new route IDs и route digests,
release/compatibility, outcome=activated и bounded action switch/rollback.
Значения ключей и произвольный операторский текст не записываются. Preflight
failure не создаёт activation event. Повторный switch на тот же route идемпотентен.

Лимиты: 64 definitions, 1 000 000 bindings, 100 000 audit events. Переполнение
даёт отказ, не удаляет историю. Каталог B ограничен 64 маршрутами и 256 KiB.

## RESTART / RECOVERY

Restart читает default и bindings из SQLite, не из mtime или service availability.
RUNNING завершает исходный provider call, не мигрирует. Existing B recovery
переводит orphaned RUNNING в AMBIGUOUS; switch не делает его retryable.
AMBIGUOUS допускает существующее reconciliation, без новой inference.
COMPLETED сохраняет exact signed bytes, route/profile и telemetry. Повторный
запрос возвращает исходный результат; changed-route replay отвергается.

Проверены новый процесс с повторным открытием A store, новый экземпляр B над
той же SQLite и реальное завершение дочернего fixture процесса через os._exit
в точках after_update/after_audit. Незавершённый switch полностью откатывается.

## ROUTE vs RELEASE ROLLBACK

Route rollback — обычный verified switch на прежний маршрут с action=rollback.
Он не останавливает RUNNING, не затрагивает историю и не меняет binary.
Операторские list/install/verify/switch/status и dry-run описаны в
[R06_OPERATIONS.md](R06_OPERATIONS.md).

`rollback_release.sh` остаётся binary rollback. Он отказывает при активном
scoped/routed runtime и проверяет совместимость scoped DB и routed contracts
до изменения current symlink. `install_release.sh --activate` также отказывает
при активном routed runtime: legacy transaction не координирует его catalog,
environment и разрешения. Unpack без activation сохраняет прежнее поведение.

## SQLITE V2 COMPATIBILITY

B jobs database остаётся user_version=2, без downgrade и нового schema migration.
Старая schema=1 binary не может открыть v2. Даже M2 binary с schema=2 недостаточна
для routed records: guard требует routed job/result readers, RoutedTelemetry
и точное совпадение всего Compatibility. A route database отдельная, version=1;
создание schema и version выполняется атомарно. Все проверки используют temp DB.

## IMPLEMENTATION

| Файл / функция | Было → стало; причина |
|---|---|
| `server_boundary/route_contracts.py` | Нет нейтральной identity → версионированные ExecutionRoute/RouteBinding/Compatibility |
| `server_boundary/routes.py`, RouteStore | Нет durable default/bindings/audit → отдельная транзакционная A SQLite |
| `server_boundary/route_cli.py`, main | Ручная смена env → bounded verify/switch/status с отказом до mutation |
| `server_boundary/b_routes.py`, BoundRoute/describe_route/load_catalog | Один ambient provider → B-private catalog, digest preflight и exact prepared plan |
| `owner_test_e2e.py`, RouteConfig/authorization/_remote_stage | Provider knobs на A → нейтральная проекция, подписанный allowed catalog и per-job route |
| `server_boundary/server_a.py`, create_job/accept_result; `store.py` | Default мог определять новое исполнение → binding до публикации, exact result match, legacy явно сохранён |
| `server_boundary/contracts.py` | Только legacy wire → отдельные routed subclasses и dual readers |
| `server_boundary/server_b.py`, handle | Один provider → точный route dispatch после durable admission; replay/recovery сохранены |
| `llm_execution/executor.py` | Prepare внутри executor → возможность использовать уже проверенный plan и route telemetry |
| `llm_execution/evidence.py`, `durable_store.py`, `evals/evaluator.py` | Telemetry v1.0 → dual reader и routed v1.1; R05 accounting не менялся |
| `b_service.py`, `network_server.py` | Provider-specific readiness → нейтральная routed readiness, изолированный catalog runtime |
| `server_boundary/release.py`, `deploy/server-b/release_tool.py` | Legacy manifest → additive routed contract versions |
| `deploy/server-b/*routes*` | Нет общей scoped службы → подготовительные service/socket/env templates и installer без activation |
| Legacy installers/install_release/rollback_release | Асимметричные guards → взаимное исключение scoped sockets и binary compatibility gates |
| `deploy/server-a/owner-test.env.example` | EXPECTED provider knobs → AGROPIPE_OWNER_TEST_ROUTE_STORE |
| `tests/test_r06_routes.py` | Нет R06 coverage → local fake-adapter E2E, crash/concurrency/authorization/deployment tests |
| `tests/test_owner_test_e2e.py`, `test_openai_provider.py` | Legacy fixture readiness → нейтральные fixtures, сохранённые timeout/privacy checks; B loader явно B-only |

## RED TEST EVIDENCE S1–S18

Исходный RED: **14 failed**, 0 errors; `build/r06/red.log`, `red.xml`.
S1 упал на provider-specific RouteConfig fields; остальные первоначальные R06
сценарии — на отсутствующей route implementation. Это доказательство отсутствия
возможности, а не утверждение о 18 независимых поведенческих RED failures.
Поведенческая чувствительность критических проверок дополнительно доказана
мутациями после реализации.

| Требование | Финальная проверка |
|---|---|
| S1 | A RouteConfig без provider/model/effort/store; нейтральная readiness |
| S2/S3 | New job binds current default; old job equality после switch |
| S4/S5 | Config drift до calls=0; coherently signed wrong digest rejected |
| S6/S7 | OpenAI → Anthropic → OpenAI; default/bindings восстановлены после restart |
| S8 | Барьер after_running, switch, original provider exactly once |
| S9/S16 | AMBIGUOUS + switch/recovery, оба provider calls=0, no fallback |
| S10 | Cached signed result bytes и completed binding неизменны |
| S11/S12/S13 | Invalid preflight, credential/config, release/schema, exception/process crash |
| S14 | Durable audit old/new IDs/digests, три activation events roundtrip |
| S15 | Legacy job/result читаются без binding/перезаписи; routed dispatch запрещён |
| S17 | R01 media и R02 voice/revision/raw-audio тесты в targeted/full regression |
| S18 | Обе стадии/оба fake adapters: actual telemetry digest совпадает с authorized binding; M2 regression |

## GREEN TEST EVIDENCE

- Targeted финал: **439 passed**, 35.33 s; `build/r06/targeted-final.log/xml`.
- Main adapter roundtrip использует реальные классы OpenAIProvider/AnthropicProvider
  с fake clients: вызовы 2/1, включая третий новый job и cached replay первого.
- Дополнительно: signed tamper/replay, full B restart, SQLite old-reader refusal,
  neutral readiness, fake installed-SDK metadata/catalog validation, CLI dry-run
  и rollback, temp deployment guards, crash до A publication, preauthorized
  catalog и full owner workflow со switch между EXTRACTION/REASONING.
- Промежуточные падения исправлены: fixture счётчик calls, stale profile digest
  после смены test budgets, преждевременный systemctl probe при unpack/incomplete
  rollback, duck-typed legacy readiness и старые authorization fixtures. Guards
  и тесты сохранены; production окружение для прохождения не менялось.

## MUTATION EVIDENCE A–D

Мутации через ephemeral pytest plugin только в тестовом процессе, без изменения
source. `build/r06/r06_mutation.py`, `run_mutations.py`, `mutation-results.json`.

| Mutation | Ожидание | Фактический результат |
|---|---|---|
| A: switch переписывает existing bindings | S3/S7/S8/S9 должны падать | 3 failed: combined roundtrip, RUNNING, AMBIGUOUS; exit=1 |
| B: обход profile drift/returned digest checks | S4/S5 должны падать | 2 failed; exit=1 |
| C: AMBIGUOUS снова accepted и dispatch | S9 ловит повторную inference | 1 failed; captured provider calls after recovery=1; exit=1 |
| D: commit даже при exception | S11 ловит partial switch | 1 failed; default/audit before != after; exit=1 |

Mutation C моделирует запретный повторный dispatch на исходном provider; это
доказывает no-new-inference assertion, а не live cross-provider reroute.
Все падения поведенческие, не collection/setup errors. Для каждого сохранены
log/XML/safety. После мутаций выполнены нормальные targeted GREEN и full GREEN.

## CONCURRENCY

J1/J2 созданы до switch, J3/J4 после; ещё 20 fixture bindings конкурируют со
switch. Каждая binding целиком равна старой либо новой проекции: hybrid route /
profile digest отсутствует. BEGIN IMMEDIATE сериализует создание и активацию.
Один B worker не требует отмены RUNNING: при занятом runtime новый job получает
существующий capacity отказ, без переноса на другого provider.

## AUTHORIZATION / SIGNATURE

Case authorization v1.2 связывает owner, case revision/input identity, release,
privacy clearance и catalog digest через существующие hash/HMAC. Per-job binding
добавляет точный route и request checksum. Signed wire/checksums включают binding.
Запрещены неизвестный default вне catalog, подмена проекции, changed-route replay
и подмена result digest. Legacy authorization читается явно, но не используется
для автоматического создания routed jobs. Owner scope/approval не расширены.

## PRIVACY / SECURITY

Route projection/audit содержат только bounded technical IDs/digests/capabilities.
Provider secrets принадлежат B EnvironmentFile; catalog содержит только имя
credential environment variable. Loader отвергает api_key в JSON, проверяет
точные optional SDK pins и ограничения пути/permissions, не выполняя SDK call.
CLI error output нейтрален. Отдельный R06 synthetic sentinel test проверяет отсутствие API-key value,
case name, voice.txt, Authorization и hidden_reasoning_sentinel в route/audit/
binding/telemetry projection. Existing boundary privacy/logging suite, включая
private content/media/geo/transcript, сохранён и прошёл полную регрессию.

## REGRESSION

Команда: `./scripts/test.sh all -q` (через env с fake token/owner, пустыми
OPENAI_API_KEY/ANTHROPIC_API_KEY, RUNNER_TEMP=build/r06/runtime и
PYTHONDONTWRITEBYTECODE=1).

**1564 passed, 0 failures, 0 errors, 0 skipped, 1 warning**, 214.15 s.
Exit code=0. `build/r06/full.log`, `full.xml`.
Единственный warning — известный StarletteDeprecationWarning об использовании
httpx в starlette.testclient; зависимости в R06 не обновлялись.

R01–R05 PASS: media bijection; voice completeness/revision/raw-audio isolation;
profile reproducibility; durable/late telemetry; normalization provenance;
canonical usage/cost completeness. R06 не меняет тарифы/usage/cost semantics.
Shell syntax, Python AST parsing и git diff --check пройдены.

## COMPATIBILITY

Legacy wire/telemetry readers сохранены, существующие records не мигрируются.
Новый routed runtime не исполняет legacy jobs без binding. Перенос живых legacy
DB и автоматическое обновление routed deployment/catalog между releases не
реализованы: требуются отдельный deployment plan и сохранение reconciliation.
Новый routes installer не скачивает SDK, не пишет env и не активирует службу.
Оба существующих optional SDK pins оставлены без изменений; native SDK wire
контракт в R06 не проверялся.

## SAFETY

Paid API calls=0; production changes=0; real cases modified=0; messages sent=0;
real provider switches=0. SSH/systemd/firewall/WireGuard/mTLS production не
использовались. Provider calls в assertions — исключительно fake clients.
Полный запуск использовал fake MAX_BOT_TOKEN/OWNER_USER_ID и пустые provider keys.
Все database и deployment tests — временные fixtures/stub commands.

RED, mutations A–D, targeted GREEN и full regression safety snapshots:
`git_tree_unchanged=true`, `real_cases_unchanged=true`,
`production_state_unchanged=true`. Снимки находятся в `build/r06/*-safety.json`.
Это сравнение состояния до/после каждого запуска тестов; ожидаемые изменения
разработки между запусками фиксируются отдельно в Git.

## DIFF SUMMARY

Изменены только route/control-plane, минимальные versioned boundary/evidence
extensions, scoped deployment guards/templates, tests и R06 documentation.
`cases/`, `refbook/`, prompts, domain schema, dependency pins и production config
не менялись. Evidence в ignored `build/r06/`; SHA-256 inventory:
`build/r06/evidence-sha256.json`. Изменения оформлены одним локальным русским
коммитом; его SHA выдаётся в итоговом ответе, push не выполняется.

## REMAINING RISKS

- R07: pinned SDK/native HTTP contract ещё не подтверждён. Catalog тест проверяет
  metadata с monkeypatch и fake adapters; это не native acceptance.
- R08: bounded production-like OpenAI smoke/recovery/rollback ещё не выполнен.
  Credential presence preflight не подтверждает валидность ключа или доступность API.
- R09: paired agronomic quality benchmark не выполнен.
- R10: prompt/documentation alignment не выполнялся; доменные prompts сохранены.
- R11: bounded retry scheduler/Retry-After+jitter остаётся вне R06. Routed jobs
  используют attempts=1; AMBIGUOUS никогда не становится safe-retryable от switch.
- R12: subprocess budgets и долгоживущие in-memory metrics остаются исходным
  отдельным риском; новый route store имеет явные пределы и fail-closed overflow.
- Подготовка `.venv-routes`, импорт preauthorized projections и активация scoped
  runtime требуют отдельного controlled deployment. Legacy activation scripts
  намеренно отказывают при активном routed runtime; универсальный binary rollback
  этим этапом не доказан. Anthropic удалять на основании R06 нельзя.

## NEXT STEP

**R07 — pinned SDK / native HTTP contract verification. R07 NOT STARTED.**
R06 завершён в локальной области проверки; R07–R12, live calls, deployment,
real provider switch и push не выполнялись.
