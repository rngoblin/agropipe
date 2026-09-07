# P1.0 Server B mock staging

Дата: 07.09.2026.

## Цель

Подготовить воспроизводимый Server B runtime для отдельного staging host без
OpenAI, provider key и production traffic. Первый реальный deploy обязан доказать
границу A↔B на `MockLLMProvider` до любого платного или клиентского вызова.

## Что уже существует

Repository уже содержит:

* versioned A↔B wire contracts;
* mTLS HTTPS transport;
* разные directional HMAC keys;
* expiry, integrity, privacy и size gates;
* bounded capacity и deadlines;
* durable SQLite idempotency и reconciliation;
* fail-closed `ambiguous` после crash во время execution;
* temporary materialization с cleanup;
* metadata-only B logs;
* extraction и reasoning через настоящий двухпроцессный mock E2E;
* отдельные dependency profiles A и B;
* regression test, запрещающий provider SDK и credentials на Server A.

## Что добавляет P1.0

1. Runtime принимает только явный provider mode `mock`.
2. Bind разрешён только на RFC1918 IPv4 или на loopback с явным staging flag.
   IPv6, wildcard, public и unassigned address fail closed до listener.
3. `check-config` проверяет HMAC shape, signing key, limits, writable state paths,
   TLS certificate, private key, client CA и private key permissions.
4. Безопасный status preflight не выводит secret values или paths.
5. Versioned hardened systemd unit запускает preflight до service process.
6. Env example содержит только невалидные placeholders и не может случайно стать
   рабочей secret configuration.

## Target host layout

```text
/opt/agropipe/server-b/current     immutable application release
/opt/agropipe/server-b/venv        isolated Python environment
/etc/agropipe/server-b.env         root-owned secret environment, mode 0600
/etc/agropipe/server-b/tls/        workload TLS material
/var/lib/agropipe-server-b/        durable SQLite and temporary root
```

Service account: `agropipe-b`, без login shell и без доступа к Server A data.

## Сетевой gate

Предпочтительный маршрут – WireGuard между A и B. Server B слушает только свой
private address. Firewall принимает TCP 8443 только с private address Server A.
mTLS остаётся обязательным, application HMAC не удаляется.

Public wildcard bind запрещён самим runtime. Provider egress появится только в
отдельном OpenAI gate и будет разрешён только на Server B.

## Последовательность этапов

### P1.0 – repository package

* fail-closed runtime configuration;
* hardened unit и env template;
* hermetic tests;
* никакого внешнего хоста и provider call.

### P1.1 – real Server B with mock

* отдельный Linux host в разрешённой юрисдикции;
* отдельный service account;
* WireGuard или эквивалентный private route;
* собственная workload CA, distinct A client и B server certificates;
* distinct A→B и B→A HMAC keys;
* real systemd start, restart и host reboot;
* extraction и reasoning только на synthetic sanitized fixture;
* lost-response reconciliation;
* SQLite backup и restore;
* temporary root empty после success и failure;
* Server A production traffic не переключается.

### P1.2 – OpenAI adapter contract

Adapter реализует только существующий `LLMProvider`. Он не получает case ID,
MAX identity, coordinates, local paths или delivery authority. Provider SDK и key
разрешены только в B profile.

Официальная OpenAI Responses API поддерживает text, image и JSON output. Для
строгого результата следует использовать JSON Schema Structured Outputs, а не
старый JSON mode. Response storage должен быть явно выключен через `store=false`.

Источники:

* https://developers.openai.com/api/reference/cli/resources/responses/methods/create
* https://developers.openai.com/api/reference/cli/resources/beta/subresources/responses

### P1.3 – synthetic OpenAI canary

* отдельный OpenAI project и ограниченный project key;
* заранее выбранные model IDs, без silent fallback;
* один sanitized extraction canary;
* один sanitized reasoning canary;
* token usage, latency и cost recorded;
* raw provider response не попадает в metadata logs;
* timeout, refusal, rate limit, truncation и invalid output fail closed;
* никакого real MAX/client payload.

### P1.4 – synthetic A↔B↔OpenAI E2E

Только после P1.1 и P1.3. A отправляет synthetic sanitized job, B вызывает OpenAI,
валидирует результат, подписывает его и возвращает A. A принимает artifact только
при совпадении correlation, revision, schema, prompt hash и result signature.

### P1.5 – controlled pilot enablement

Требует отдельного owner decision, privacy review, retention decision, budget cap,
monitoring и rollback. До этого production Server A продолжает manual LLM flow.

## P1.1 Definition of Done

1. Host identity и jurisdiction записаны.
2. SSH доступ ограничен и проверен.
3. Private route и firewall проверены с обеих сторон.
4. Server B не имеет public listener на 8443.
5. mTLS без A certificate fail closed.
6. HMAC missing, wrong и retired key fail closed.
7. `check-config` PASS без вывода secrets.
8. Service active и enabled.
9. Host reboot PASS.
10. Synthetic extraction и reasoning PASS через real network.
11. Duplicate job не создаёт второй execution.
12. Lost response возвращается через reconciliation.
13. Crash during execution становится `ambiguous` без silent retry.
14. Temporary root empty после завершения.
15. SQLite backup и isolated restore PASS.
16. Metadata logs не содержат payload, prompt, image, identity или secrets.
17. OpenAI SDK, key и endpoint отсутствуют.
18. Server A production routing не изменено.

## Необходимые данные владельца для P1.1

До внешнего deploy нужны:

* SSH alias или IP отдельного Server B;
* Linux distribution и version;
* подтверждённая страна размещения;
* private networking option или разрешение настроить WireGuard;
* подтверждение, что host предназначен только для staging.

Если Server B ещё не арендован, сначала выбирается провайдер, регион, минимальный
размер VM и бюджет. Покупка или аренда не выполняется без отдельного явного решения.
