# ACK contract

## Внешняя гарантия

HTTP 200 означает только следующее:

1. заголовок `X-Max-Bot-Api-Secret` прошёл constant-time проверку;
2. content type, размер, JSON и обязательные поля Update допустимы;
3. stable event key и payload hash рассчитаны;
4. новая строка события или подтверждение точного дубликата committed в SQLite;
5. commit завершился до формирования ответа.

HTTP 200 не обещает, что бизнес-обработка уже закончилась. После durable acceptance её выполняет локальный worker. Такая последовательность соответствует модели MAX, в которой endpoint сначала возвращает 200, а затем выполняет обработку и вызовы API.

Официальный контракт MAX требует 200 в течение 30 секунд. Любой другой код или timeout считается ошибкой доставки. MAX документирует до 10 повторов с растущим интервалом, начиная с 60, 150 и 375 секунд, и автоматическую отписку, если успешного ответа нет в течение 8 часов. Источник – [MAX: POST subscriptions](https://dev.max.ru/docs-api/methods/POST/subscriptions).

## Ответы приложения

- 200 `accepted` – новое событие durably committed.
- 200 `duplicate` – тот же event key и тот же payload hash уже committed; повторная бизнес-обработка не создаётся.
- 400 `invalid_json`, `invalid_content_length` или `body_read_failed` – запрос нельзя структурно разобрать.
- 401 `unauthorized` – secret отсутствует или неверен. До ответа нет записи в ledger и бизнес-состояние не читается и не меняется.
- 409 `event_identity_conflict` – тот же stable identity пришёл с другим payload hash. Conflict зафиксирован без второго payload, исходное событие не заменено.
- 413 `payload_too_large` – body превышает 1 MiB.
- 415 `content_type_required` – content type не `application/json`.
- 422 `invalid_update` – неизвестный тип или отсутствуют обязательные identity-поля.
- 503 `temporary_storage_failure` с `Retry-After: 60` – SQLite недоступен, locked, read only, ENOSPC, commit не подтверждён или возникло неожиданное исключение acceptance path.

Ни один precommit storage или internal failure не преобразуется в 2xx. Если результат commit для процесса оказался неопределённым, endpoint отвечает 503. Повтор безопасен: durable commit, если он всё же состоялся, будет распознан по unique event key и hash.

## После commit

Ошибка worker не меняет уже выданный ACK, потому что payload и состояние остаются в durable ledger. Результат будет одним из:

- `failed_retryable` – доказанно безопасен локальный повтор;
- `failed_terminal` с `retry_exhausted` – безопасные повторы исчерпаны;
- `failed_terminal` с `ambiguous` – mutation checkpoint был пройден и слепой повтор мог бы задвоить внешнее действие.

Эти состояния видны через `webhook_status.py`. Raw payload и identifiers команда не выводит.
