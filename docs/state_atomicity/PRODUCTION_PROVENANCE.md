# Production provenance перед P0.7C

Проверено 2026-09-07 до изменения исполняемого кода P0.7C.

## Однозначный ответ

PID 121406 на Server A исполняет `bot:app`, загруженный из
`/home/nikita/agropipe` в состоянии commit
`600b0f660a272d2f37729434d8e9ea967016f46f`.

Текущий checkout этой же директории находится на commit
`5682fec2711e0c7afbd6b041ceace39ab766fb6e`. Различие не означает смену
исполняемого Python-кода: переход `600b0f6` → `5682fec` изменил только:

- `docs/webhook_ingress/AUTHENTICATION.md`;
- `docs/webhook_ingress/RECOVERY.md`;
- `docs/webhook_ingress/TEST_RESULTS.md`.

Следовательно, код работающего процесса byte-for-byte совпадает с текущим
checkout, но commit происхождения загруженного процесса – `600b0f6`.

## Временная последовательность

- Server A получил `600b0f6` в 21:01:03 UTC.
- systemd запустил PID 121406 в 21:04:17 UTC.
- Server A получил документационный `5682fec` в 21:10:13 UTC.
- После документационного pull процесс не перезапускался.

PID был создан между двумя pull, поэтому не мог загрузить файлы впервые из
`5682fec`.

## systemd и process evidence

- Unit – `/etc/systemd/system/agropipe-bot.service`.
- `WorkingDirectory` – `/home/nikita/agropipe`.
- `ExecStart` – `/home/nikita/agropipe/.venv/bin/uvicorn bot:app` с bind на
  `127.0.0.1:8000`.
- `/proc/121406/cwd` – `/home/nikita/agropipe`.
- Process command – `/home/nikita/agropipe/.venv/bin/python3` и uvicorn из
  той же virtual environment.
- Process executable symlink разрешается в `/usr/bin/python3.14`.
- Health работающего процесса сообщает version 1.1.

Файлы `bot.py` и `webhook_ingress.py` не являются symlink и разрешаются в
основной checkout. Их SHA-256 одновременно совпали с файлами Git object
commit `600b0f6`:

- `bot.py` –
  `66cee5c9c6fe21a8bd7d736dd557f9cf827c2ffa79149cd6911ff887033fe241`;
- `webhook_ingress.py` –
  `9f58153fcf7532e48dc31f47b54eac4f45f7361ff22c6f5749e7c75697dac63b`.

## Исключённые альтернативы

В `/home/nikita` найден второй `bot.py` в
`/home/nikita/backup_before_pull`. systemd, process cwd и command line на него
не указывают. Других production deployment directories с `bot.py` не найдено.

В основном checkout есть `__pycache__/bot.cpython-314.pyc` и
`__pycache__/webhook_ingress.cpython-314.pyc`, созданные в 21:01:03 UTC из
состояния `600b0f6`. Это не stale bytecode: исходники текущего checkout
byte-for-byte те же, а процесс стартовал после создания cache. Tracked files
на Server A не изменены; присутствуют только четыре ранее существовавших
untracked certificate artifact.

## Правило для deployment P0.7C

После будущего pull исполняемый commit нельзя определять только через
`git rev-parse HEAD`. Нужно зафиксировать commit непосредственно перед
restart, затем проверить новый PID, его start timestamp, cwd, command line,
health и hashes загружаемых модулей. Ответ должен иметь форму: «PID N
исполняет код из commit X».

## Production после P0.7C

Deployment выполнен 2026-09-07. Однозначный итог:

**PID 127290 исполняет код из commit
`d240829e26a705e6e458f18815f7425b2b697899`.**

Факты после restart:

* systemd start timestamp: 2026-09-07 05:09:44 UTC;
* `WorkingDirectory`: `/home/nikita/agropipe`;
* command: `.venv/bin/python3` и `.venv/bin/uvicorn bot:app`;
* health: `{"status":"ok","version":"1.2"}`;
* `bot.py` SHA-256:
  `8cc007ad417794791312a63d80816283a313531816d6ab695cd0d811b88b20ec`;
* `state_atomicity.py` SHA-256:
  `742c71eb57a66798ac20117f7a967a6e6c68c5ebe78f9325c764f75c38a321d7`;
* оба disk hashes совпали с Git objects commit;
* bytecode headers `bot.py`, `state_atomicity.py`, `case_state.py` и
  `webhook_ingress.py` совпали с текущими source timestamp и size;
* systemd завершил restart с `Result=success`.

Перед restart на Server A не было `SENDING`, `.CASE_MUTATION.json` или pending
ingress event. Поэтому реальная клиентская mutation не была прервана.
