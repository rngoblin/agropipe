# Durable store и recovery

## Расположение и защита

По умолчанию база находится в `.state/webhook_ingress.sqlite3` внутри checkout Server A. Путь можно переопределить через `AGROPIPE_INGRESS_DB`.

- каталог, если его создаёт приложение, получает mode `0700`;
- SQLite database, WAL и shared memory получают mode `0600`;
- versioned systemd unit содержит `UMask=0077`;
- `.state/` исключён из Git;
- status и application log не выводят payload, source ID или secret.

Payload хранится, потому что без него невозможно обработать accepted event после restart. Для processed events replay body удаляется через 30 дней по умолчанию. Event key, hash, timestamps и результат остаются как idempotency tombstone. Срок можно изменить через `AGROPIPE_INGRESS_PAYLOAD_RETENTION_DAYS`.

Официальное окно доставки MAX известно и составляет до 8 часов. Тридцать дней оставляют большой запас для расследования и ручного восстановления, не превращая второй raw log в бессрочный архив PII.

## SQLite contract

Схема version 1 содержит:

- `event_key`, `source_event_id`, `event_type`, `payload_hash`;
- replay payload;
- `received_at`, `durable_accepted_at`, `processing_started_at`, `processed_at`, `updated_at`;
- `state`, `attempt`, `next_attempt_at`;
- `mutation_started`, `result_category`, `last_error_category`;
- bounded conflict records и aggregate metrics.

Настройки – WAL journal, `synchronous=FULL`, foreign keys, busy timeout 2500 ms. Acceptance использует `BEGIN IMMEDIATE`, unique primary key и явный commit до ACK.

## Состояния

- `accepted` – durable commit есть, handler ещё не claim-нут.
- `processing` – один worker claim-нул событие и увеличил `attempt`.
- `processed` – handler вернулся успешно и результат committed.
- `failed_retryable` – безопасный локальный retry назначен.
- `failed_terminal` – retry exhausted или выполнение неоднозначно после mutation checkpoint.

Переход основного пути: `accepted` → `processing` → `processed`.

## Restart scan

При каждом старте до приёма трафика выполняется bounded SQL recovery scan,
не больше 1000 строк каждой interrupted-категории за одну transaction.
Startup допускает до 100 таких batches и fail closed при превышении safety
bound, вместо неограниченной блокировки запуска:

- `processing` с `mutation_started = 0` возвращается в `accepted`;
- `processing` с `mutation_started = 1` становится `failed_terminal / ambiguous`;
- `accepted` остаётся готовым к claim;
- due `failed_retryable` снова claim-ится;
- `processed` и `failed_terminal` не исполняются повторно.

Worker выбирает по одной строке короткой транзакцией. Один процесс uvicorn остаётся обязательной deployment-моделью Server A. Несколько worker processes без отдельного distributed coordinator не включаются.

Attachment download использует до трёх локальных попыток с интервалами 60, 150 и 375 секунд. Перед записью все поддерживаемые вложения staged в spooled temporary files. Network failure закрывает staging и оставляет business state неизменённым.

## Операторский статус

Команда:

```text
.venv/bin/python webhook_status.py
```

Она возвращает counts для `accepted`, `processing`, `processed`, `failed_retryable`, `failed_terminal`, aggregate `duplicates` и `conflicts`, время старейшего pending event, schema version и SQLite settings.

Если `failed_terminal` больше нуля, оператор сверяет application log по короткому `event_ref` и состояние черновика или кейса. Автоматический replay ambiguous event запрещён. Отдельной команды force replay в P0.7B нет именно для защиты от случайного двойного outbound action.

## Граница восстановления

Ledger переживает process restart и reboot при сохранном диске. Он не защищает от потери самого диска Server A. P0.7A уже установил, что текущий production backup находится на том же filesystem. Внешняя копия и machine-level disaster recovery остаются HIGH risk и не выдаются за решённые в P0.7B.

Существующие cases и прежний `webhook.log` не импортируются. Cutover начинает ledger только для новых authenticated webhook после deployment version 1.1.

На фактическом Server A установленный root-owned systemd unit пока не
обновлён: remote user не имеет noninteractive administrative permission.
Это не ослабило проверенные права ledger, потому что приложение само создало
`.state` с mode `0700`, а database с mode `0600`. Установка versioned unit и
Nginx snippet остаётся частью configuration management hardening.
