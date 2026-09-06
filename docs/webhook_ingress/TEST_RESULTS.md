# Результаты проверки P0.7B

Дата локальной проверки: 2026-09-07.

## Baseline до изменения

- Ревизия – `8a81031`.
- Команда – `./scripts/test.sh all -q`.
- Результат – 149 passed.
- Время – 32,64 с.
- Safety guard – реальные `cases/`, `.env`, markers, webhook log и прочее production state не изменены.

## Локальная проверка после реализации

- Ревизия основного слоя – `a4bd2d5`, последующее hardening войдёт в
  итоговую ревизию P0.7B.
- Команда – `./scripts/test.sh all -q`.
- Результат – 186 passed.
- Время – 32,62 с.
- Новые проверки – 37.
- Предупреждение – одно upstream предупреждение совместимости FastAPI TestClient и httpx, не failure.

Подтверждено в disposable roots:

- valid authenticated acceptance и durable duplicate ACK;
- missing и invalid secret до любой ledger записи;
- malformed JSON, wrong content type, отсутствующие поля и неизвестный type;
- duplicate text, voice и photo до и после restart;
- duplicate во время `processing`;
- callback identity и fallback identity `bot_started`;
- тот же identity с другим hash даёт conflict;
- simulated permission, unavailable, locked и ENOSPC errors;
- реальные SQLite read only connection, exclusive lock и page-limit full fault;
- commit failure и unexpected precommit exception дают 503 и ноль accepted rows;
- attachment network failure сохраняется как retryable, не оставляет partial files и после recovery записывает каждый voice ровно один раз;
- restart до mutation requeue-ит событие и даёт одну мутацию;
- restart после mutation checkpoint даёт terminal ambiguous и не повторяет мутацию;
- реальные SIGKILL до commit, после commit до mutation и после mutation
  checkpoint сохраняют заявленный ledger contract;
- document, location и sticker дают один контролируемый unsupported response;
- retention удаляет replay payload, но оставляет duplicate tombstone;
- status и log redaction не раскрывают payload, auth secret, token или headers.

## Production Server A

Заполняется после безопасного cutover и синтетических проверок на фактическом хосте. До deployment production revision остаётся `1647df2`, реальная подписка не содержит secret, поэтому локальная готовность ещё не равна завершённому DoD.
