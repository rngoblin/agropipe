# R06: маршруты owner-only

R06 реализует локально проверенную архитектуру маршрутизации. Этот документ не
является разрешением на deployment, платный вызов, отправку или изменение серверов.

## Разделение ответственности

A хранит приватную SQLite routes.sqlite3: каталог нейтральных проекций, выбранный
маршрут, неизменяемые привязки job ID и аудит. Провайдер, модель, effort, store,
SDK и credential reference принадлежат B. A не вычисляет профиль из этих настроек.

B загружает заранее подготовленный каталог в одном scoped runtime, обслуживающем
существующий owner-test порт 8444. Один worker, без очереди; разные маршруты
доступны одновременно внутри него. Default на A не изменяет этот каталог.
RUNNING продолжает исходный вызов; новый job может получить обычный отказ capacity,
но не fallback. AMBIGUOUS допускает только reconciliation исходной задачи.

## Подготовка каталога (отдельный controlled deployment)

1. Заморозить release, prompts, adapters, schema и generic generation budgets.
2. Подготовить `.venv-routes` с ОБОИМИ существующими точными optional SDK pins из
   `requirements-server-b-openai.txt` и `requirements-server-b-anthropic.txt`.
   Это новое deployment-окружение, не изменение base/A dependencies. В R06 оно
   не устанавливалось; native SDK acceptance остаётся R07.
3. B-private JSON `agro.b-route-catalog/v1.0` содержит `routes` (1–64 записи).
   Каждая запись: `route`, `adapter`, `sdk_version`, `credential_env`, `config`.
   `adapter`: openai или anthropic. `credential_env`: соответствующее имя
   OPENAI_API_KEY или ANTHROPIC_API_KEY; значение секрета в JSON запрещено.
   `config`: поля существующего provider config без api_key, оба stage_generation,
   max_concurrent_calls=1, sdk_margin_seconds=10. Не переносить значения ключей
   в команды, diff, stdout или журнал.
4. Digest не вводится вручную. На B `b_routes.describe_route(route_id, profile_id,
   provider, b_routes.profile_examples(generations), release=exact_sha)` строит
   `ExecutionRoute` через существующий M2 `prepare_execution` для двух стадий.
   Это только локальное вычисление профиля; SDK execute не вызывается. Generations
   содержат существующие neutral caps/timeouts/temperature=None с A. Профиль
   фиксирует native SDK identity, installed version и adapter source digest.
   Полученная `route.model_dump(mode='json')` входит в B-private запись.
5. Проверить и экспортировать проекции:
   `.venv-routes/bin/python -m server_boundary.b_routes --catalog /etc/agropipe/server-b/routes.json --release EXACT_SHA`.
   Вывод содержит список только нейтральных маршрутов, без config/credentials.
   Каждый JSON-объект передаётся через существующий защищённый deployment канал
   оператору A как заранее разрешённая проекция. Самоподписание неизвестного
   digest по readiness или его автоматическое обновление не допускается.
6. Подготовить routes.env из полного owner-test transport/resource config;
   `routes.env.example` перечисляет только различия и не является полным env.
   Каталог подключается через AGROPIPE_B_ROUTE_CATALOG. Outer provider=mock
   является только bootstrap существующей службы; routed runtime запрещает
   новый dispatch legacy jobs. Секреты загружаются только B systemd EnvironmentFile.
   HMAC остаётся изолированным owner-test; порт 8443 запрещён.
7. `agropipe-server-b-routes.service/.socket` – новые шаблоны. Перед их активацией
   необходим отдельный deployment plan, bounded drain legacy служб и сохранение
   их state для reconciliation. Старые OpenAI/Anthropic sockets используют тот же
   порт и не могут работать одновременно с routed socket. Установщик routes
   проверяет это, устанавливает только подготовленные unit templates и НЕ активирует
   их, не ставит SDK и не переписывает env. В этом задании он не исполнялся на хосте.

Старые jobs без route остаются legacy. Новое исполнение их через routed runtime
запрещено. Исторические signed results читаются без перезаписи. Перенос живых
legacy баз или реконструкция их маршрутов из названия провайдера не реализованы
и не должны выполняться догадкой.

## Оператор A

`AGROPIPE_OWNER_TEST_ROUTE_STORE` указывает на приватную routes.sqlite3. Прежние
EXPECTED_PROVIDER/MODEL/REASONING_EFFORT/STORE больше не нужны. Transport TLS/HMAC,
release и neutral caps/timeouts остаются обязательными и строго проверяются.

Начальная установка заранее разрешённой проекции:

```sh
.venv/bin/python -m server_boundary.route_cli install --store /ABS/routes.sqlite3 --projection /ABS/route-primary.json
.venv/bin/python -m server_boundary.route_cli install --store /ABS/routes.sqlite3 --projection /ABS/route-reserve.json
```

Просмотр и проверка:

```sh
.venv/bin/python -m server_boundary.route_cli list --store /ABS/routes.sqlite3
.venv/bin/python -m server_boundary.route_cli verify --store /ABS/routes.sqlite3 --config /ABS/owner-test.env --release EXACT_SHA --route route-reserve
.venv/bin/python -m server_boundary.route_cli switch --store /ABS/routes.sqlite3 --config /ABS/owner-test.env --release EXACT_SHA --route route-reserve --dry-run
```

Одна логическая операция переключения и обратная операция:

```sh
.venv/bin/python -m server_boundary.route_cli switch --store /ABS/routes.sqlite3 --config /ABS/owner-test.env --release EXACT_SHA --route route-reserve
.venv/bin/python -m server_boundary.route_cli switch --store /ABS/routes.sqlite3 --config /ABS/owner-test.env --release EXACT_SHA --route route-primary --rollback
.venv/bin/python -m server_boundary.route_cli status --store /ABS/routes.sqlite3
```

Verify/dry-run читает mTLS readiness, не отправляет inference. CLI требует ровно
тот store, который указан в owner config. Он не запускает systemd, не правит env
и не обращается к API провайдера. Невалидный preflight возвращает rejected и
сохраняет default/привязки/аудит. Initial switch работает после install, даже если
default ещё не выбран. Рабочие owner workflows без выбранного default запрещены.

Case authorization v1.2 подписывает снимок разрешённых проекций. При создании
каждого job RouteStore атомарно выбирает current default либо возвращает ранее
сохранённую привязку того же logical job ID. Выбранный маршрут должен входить в
подписанный case catalog. Добавление нового маршрута после выдачи разрешения
не расширяет это разрешение автоматически. Подписанный per-job binding фиксирует
конкретный route/profile digest вместе с authorization hash и request checksum.

В пределах этого release все переключаемые маршруты должны поддерживать generic
budgets A. Смена budget, SDK identity, модели, prompt/schema или adapter source
требует новой проверенной проекции; старый route ID нельзя переопределить.

## Совместимость и откат

Job v1.2, result v1.1, routed telemetry v1.1, route/binding v1.0; execution profile
остаётся M2 v1.0. Старые wire readers сохранены явно. База B остаётся SQLite v2,
отдельная база маршрутов A имеет user_version=1.

`rollback_release.sh` не является route rollback. Pre-M2 binary с schema=1
не может читать SQLite v2. Даже M2 binary с schema=2 не понимает routed wire и
telemetry. Legacy binary rollback отказывает при активном scoped/routed runtime;
для routed DB дополнительно проверяет поддержку всего compatibility contract.
Никакого downgrade базы нет. Legacy `install_release.sh --activate` также
отказывает при работающем routed runtime: обновление его каталога, release,
SDK окружения и подписанных разрешений требует отдельного согласованного
release plan. Unpack без activation сохраняет прежнюю семантику.

## Ограничения хранения

A: максимум 64 immutable route definitions, 1 000 000 job bindings и 100 000
switch audit events. Достижение лимита блокирует новые записи, не удаляет историю.
SQLite FULL, BEGIN IMMEDIATE; default+audit коммитятся вместе. Recovery не зависит
от mtime или доступности службы. B telemetry хранится по существующей M2 retention.

R06 не доказывает native SDK wire, live availability, качество модели или готовность
production deployment. Следующий этап – R07, затем R08–R10.
