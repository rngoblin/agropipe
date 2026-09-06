# Результаты проверки P0.7B

Дата локальной проверки: 2026-09-07.

## Baseline до изменения

- Ревизия – `8a81031`.
- Команда – `./scripts/test.sh all -q`.
- Результат – 149 passed.
- Время – 32,64 с.
- Safety guard – реальные `cases/`, `.env`, markers, webhook log и прочее production state не изменены.

## Локальная проверка после реализации

- Итоговая ревизия исполняемого кода – `600b0f6`.
- Команда – `./scripts/test.sh all -q`.
- Результат – 186 passed.
- Время – 32,65 с.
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

Cutover выполнен на фактическом хосте
`8958299-jz770127.twc1.net`, Python 3.14.4.

- Production revision до cutover – `1647df2`.
- Production revision после cutover – `600b0f6`.
- Bot version – 1.1.
- MAX subscription – HTTP 200, `success=true`, типы `message_callback`,
  `message_created`, `bot_started`.
- Первый restart – PID 115146 → 121088.
- Restart после processed synthetic event – PID 121088 → 121406.
- Оба restart завершились `Result=success`; systemd и dashboard active.
- Одновременно слушает ровно один bot process на `127.0.0.1:8000` и один
  dashboard process на `127.0.0.1:8080`.

### Публичный Nginx boundary

- POST без secret – 401 `unauthorized`.
- POST с правильным secret и malformed JSON – 400 `invalid_json`. Это
  подтверждает, что Nginx сохранил auth header.
- Authenticated пустой объект – 422 `invalid_update`.
- Health – 200, version 1.1.
- При `BEGIN EXCLUSIVE` на production ledger authenticated valid request
  получил через публичный Nginx 503 `temporary_storage_failure` за 2,585 с.
- После снятия lock ledger не содержал строку этого события.
- Body 1 100 000 bytes отклонён Nginx кодом 413.
- До и после probes raw log содержит 70 header sections и 70 update
  sections: новые запросы не добавили raw headers или bodies.

Actual Nginx config не содержит custom header log format,
`proxy_intercept_errors`, explicit size или timeout directives. Наблюдаемые
проверки подтвердили default 1 MiB boundary, передачу secret header и
сохранение upstream 503. Versioned explicit snippet находится в
`deploy/agropipe-nginx-webhook.conf`, но не установлен без interactive root
permission. Application busy timeout ограничил проверенный storage failure
2,585 с, существенно ниже 30 секунд MAX.

### Production ledger

Один PII-free synthetic callback с неизвестным payload использован для
end-to-end проверки. Этот тип проходит handler без изменения `cases/` и без
вызова MAX API.

- Первая доставка – 200 `accepted`.
- Немедленный повтор – 200 `duplicate`.
- После restart тот же replay – 200 `duplicate`.
- Итог – 1 processed, 0 pending, 0 processing, 0 failed, 2 duplicates,
  0 conflicts.
- SQLite – WAL, synchronous value 2, schema version 1.
- `.state` – mode `0700`; database – mode `0600`, owner `nikita:nikita`.

### Restart и SIGKILL на фактическом хосте

Отдельная проверка в disposable directory Server A использовала Fake MAX API
и synthetic user IDs. Production paths не передавались обработчику.

- Сценарий A: accepted → новый store instance → processed once.
- Сценарий B: processed → новый store instance → replay → no second mutation.
- Сценарий C: duplicate while processing → one execution.
- SIGKILL precommit – durable row отсутствует, success ACK невозможен.
- SIGKILL postcommit premutation – startup scan requeue-ит событие.
- SIGKILL после mutation checkpoint – terminal ambiguous, blind retry нет.
- SIGKILL postmutation prestatus – одна fsync-нутая logical mutation,
  terminal ambiguous, второй mutation нет.
- Disposable storage failure – HTTP 503.
- Общее время набора – 0,253 с.

### Safety proof

Перед cutover создан и распакован backup
`cases_2026-09-06_205712.tar.gz`; manifest совпал. Непосредственно до и после
deployment production `cases/` имел 3 файла, 186 bytes и SHA-256
`b3af5dae1b10c114c4f142ad535ceccaf4e8592a68bf4b684ba2ab5e207cb784`.

Реальные клиентские webhook не генерировались. Synthetic callback не создал
draft, case, attachment или outbound call. Secret отсутствует в
`webhook.log` и доступном systemd journal; traceback после cutover нет.
Nginx logs недоступны пользователю `nikita` для прямого content scan, но
readable config не содержит custom format с header, а значение secret ни в
одной диагностической команде не печаталось.

### Оставшиеся CRITICAL и HIGH из P0.7A

Закрыты три прежних CRITICAL: unauthenticated ingress, false 200 до durable
accept и обычные webhook duplicates. Открыты:

- CRITICAL – legacy JSON и markers в `cases/` пишутся без общей atomic
  transaction, temp file, fsync и quarantine;
- CRITICAL – backup остаётся на том же незашифрованном диске;
- HIGH – bot и dashboard работают одним Unix user;
- HIGH – фактически установленным units не хватает systemd sandbox и resource
  limits, versioned `UMask` ещё не установлен;
- HIGH – historical raw `webhook.log` остаётся на диске, logrotate не
  установлен, хотя новые webhook больше не пишутся raw;
- HIGH – backup может быть несогласован при конкурентной mutation;
- HIGH – power-loss durability legacy file state не доказана на ext4
  `commit=30,nobarrier`;
- HIGH – Nginx, units, cron, certificates и logrotate ещё не управляются одной
  воспроизводимой deployment-процедурой.

Неоднозначный crash после внешней или файловой mutation остаётся явным
`failed_terminal / ambiguous`, а не скрытым повтором. Полный transactional
outbox и atomic business state не выдаются за выполненные в P0.7B.
