# Карта состояния Server A

## Модель владения

Authoritative state живёт в filesystem. Базы данных нет. Главный writer – `agropipe-bot.service`; ручные стадии конвейера также пишут артефакты в case directory. Dashboard задуман как reader, а backup читает всё дерево `cases`.

Фактический OS boundary слабее логического: bot и dashboard работают как `nikita`, поэтому kernel не запрещает dashboard изменять `cases` или читать `.env`. Read only является свойством текущего кода dashboard, не permission boundary.

## Черновики

### `cases/_draft/<user_id>/meta.json`

- Writer: intake в bot process.
- Readers: intake, dashboard.
- Содержание: counters, bytes, display name, workflow flags и user ID.
- Запись: прямой `Path.write_text` в целевой файл.
- Atomicity: отсутствует.
- fsync: отсутствует.
- Фактический mode текущего файла: 644, owner `nikita:nikita`.
- Доказанный отказ: SIGKILL посередине записи оставил 500 069 bytes усечённого JSON. Intake reader получил `JSONDecodeError`; quarantine и automatic repair отсутствуют. Dashboard поймал parse error и продолжил работу.

### `cases/_draft/<user_id>/text.txt`

- Writer: intake append.
- Reader: case assembly и dashboard через activity scan.
- Запись: append напрямую.
- Atomicity: только обычная семантика append конкретного process; общей transaction с `meta.json` нет.
- Доказанный отказ: два независимых process сохранили две строки, но итоговый `meta.json` содержал counter 1. Межфайловый invariant нарушился.

### `cases/_draft/<user_id>/photos/*`

- Writer: intake после скачивания.
- Readers: assembly.
- Запись: прямой `write_bytes`.
- Dedupe: SHA256 исходных bytes в `photo_hashes.json`.
- Доказанный результат: два одновременных одинаковых image event в одном process оставили одно фото.
- Риск: `photo_hashes.json` также пишется напрямую и может разойтись с самим photo при crash.

### `cases/_draft/<user_id>/voice*.*`

- Writer: intake.
- Readers: assembly и ffmpeg conversion.
- Dedupe: отсутствует.
- Доказанный результат: повтор одного voice event сохранил два файла и counter 2.

### `_draft/_last_case` и `_draft/_stale`

- Writer: intake.
- Readers: intake и dashboard filters.
- Назначение: окно досылки и архивирование старых draft.
- Запись JSON и marker: напрямую, без atomic rename и fsync.

## Собранный case

### `cases/<case_id>/intake.md`

- Writer: `assemble_case`, затем возможная ручная правка и append при досылке.
- Readers: ручной pipeline, dashboard, delivery для получения MAX user ID.
- Authoritative role: источник контекста обращения и связи с внутренним user ID.
- Запись: прямой `write_text`, append и точечная полная перезапись counters.
- Риск: нет transaction с photo collection и удалением draft.

### `photos/*`, `photo_hashes.json`, `exif.json`

- Writer: assembly, EXIF extraction и resize path.
- Readers: analysis pipeline, render, dashboard.
- Privacy behavior: image переписывается через Pillow; EXIF извлекается отдельно, затем удаляется из выдаваемого изображения.
- Atomicity: каждый файл пишется отдельно; общей case transaction нет.
- На пойманном exception `assemble_case` удаляет частичный case directory, оставляя исходный draft. На SIGKILL этот exception handler не выполняется.

### `extraction.json`, `reasoning.json`, `score.json`, `cropcalc.json`, `case.json`

- Writers: соответствующие ручные stages и build scripts.
- Readers: validators, render, dashboard, Server B boundary code в будущей архитектуре.
- Schema: validators существуют для основных artifacts.
- Запись: большинство scripts пишут целевой JSON напрямую.
- Partial input behavior: dashboard преобразует malformed JSON в `_parse_error`; strict pipeline validators fail closed. Intake `meta.json` не имеет такого защитного loader.

### PDF и HTML

- Writers: template renderer.
- Readers: dashboard, human reviewer, delivery loop.
- Delivery выбирает `*_zakluchenie.pdf` только после `APPROVED`.
- Synthetic render на Server A создал два PDF общим размером 731 461 bytes за 3,58 s.
- Partial render и публикация не образуют одной transaction. `NEEDS_REVIEW` блокирует известный случай отсутствующих photo.

## Delivery markers

### `APPROVED`

- Writers: owner action или manual operation.
- Reader: delivery loop.
- Семантика: разрешение начать delivery.
- Запись: прямой marker file.

### `SENDING`

- Writer: delivery loop перед API send.
- Reader: delivery loop при следующем проходе или process start.
- Семантика: запрос начал ambiguous external side effect.
- Доказанный restart behavior: существующий `SENDING` становится `STUCK`, остаётся на месте, автоматическая повторная отправка не выполняется.

### `SENT`

- Writer: delivery loop только после успешного ответа API.
- Readers: delivery loop, dashboard, outcome flow, backup trigger.
- Содержание: sent timestamp и MAX message ID.
- Риск: прямой JSON write без fsync. Crash после внешней отправки и до durable `SENT` оставляет `SENDING`, что безопасно против автоматического дубля, но требует ручной сверки.

### `STUCK`

- Writer: delivery loop на ambiguous timeout, startup reconciliation или exhausted retries.
- Readers: delivery loop, dashboard, owner retry action.
- Семантика: automatic delivery запрещена до решения человека.

### `delivery_attempts.json`

- Writer: retry logic.
- Readers: retry logic и dashboard.
- При malformed JSON `_read_attempts` возвращает 0. Это fail open для retry budget и может дать дополнительные attempts после повреждения файла.

### `OUTCOME` и `outcome.json`

- Writer: result feedback flow.
- Readers: dashboard и reminder logic.
- Invalid outcome отвергается contract loader и читается как отсутствующий.

## Operational state рядом с repo

- `heartbeat.txt` – delivery loop обновляет раз в час; dashboard и watchdog читают. На baseline возраст был около 54 min при threshold 2 h.
- `.heartbeat_stale_notified` – dedupe alert, на baseline отсутствовал.
- `.backup_state_last_success_default` – timestamp последнего успешного destination.
- `.failure_notify_last` – 15 minute dedupe аварийного alert. Появился после запланированного SIGKILL и подтверждает успешный OnFailure path.
- `webhook.log` – append only application log с полными request bodies и headers.
- `dashboard/.cache/thumbs` – единственная ожидаемая запись dashboard, находится вне `cases`.

## Backup state

Каждый успешный snapshot состоит из archive, SHA256 manifest и, в новых версиях, exclusion sidecar. На финальной проверке было 28 archives, все 28 с manifest, 26 с sidecar. Два старых archive были созданы до появления sidecar, а не потеряли manifest.

Backup не делает filesystem snapshot. Сначала создаётся tar, затем вычисляется manifest. Детерминированная fault injection изменила artifact между этими стадиями: verify обнаружил mismatch. Это хорошее fail detection, но консистентность snapshot зависит от отсутствия конкурентного writer или последующего успешного retry.

## Проверенные invariants

1. При одном bot process `asyncio.Lock` сериализует два события одного user.
2. `_id_lock` сериализует выбор case ID только внутри process.
3. Два одновременных submit в одном process создали один case.
4. Два process не разделяют locks и воспроизводимо разошлись в counter и text lines.
5. Dashboard сделал 100 synthetic reads без exception и три реальные страницы без изменения hash `cases`.
6. После production SIGTERM и SIGKILL реальный draft и synthetic draft сохранили exact fingerprint.
7. После удаления synthetic draft production content hash вернулся к pretest value.

## Требуемая целевая семантика

Critical JSON и marker должны записываться в файл того же filesystem через temp file, flush, fsync, atomic rename и fsync directory. Multi file transitions требуют journal или транзакционный store. Ingress event ID должен стать durable idempotency key. Malformed authoritative artifact должен переходить в quarantine с видимым operator alert, а не silently reset counter или возвращать success ACK.
