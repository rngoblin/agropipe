# Результаты P0.7C

Дата локальной проверки: 2026-09-07.

## Local regression

Команда: `./scripts/test.sh`.

Результат: **226 passed, 1 warning, 34.15 s**. Baseline перед задачей был
186 passed. Warning прежний: Starlette сообщает о будущей смене интеграции
TestClient с httpx.

Проверены:

* initial create и overwrite;
* serialization и P0.3 validation failure;
* injected ENOSPC до replace;
* replace и directory fsync failure semantics;
* permission failure;
* настоящий subprocess SIGKILL до write, во время temp write, после file fsync,
  до replace, после replace и после directory fsync;
* old valid либо new valid, без truncated final;
* abandoned temp, hidden case assembly и interrupted mutation detection;
* corrupt final detection и explicit quarantine evidence;
* concurrent same-content publication и conflicting revision rejection;
* draft meta stale writer rejection;
* publication commit boundary;
* approval exact revision binding;
* delivery exact revision, PDF hash и attempt binding;
* failed SENT commit сохраняет ambiguous `SENDING` и блокирует resend;
* backup snapshot под общим lock и исключение incomplete mutation;
* dashboard corrupt case и corrupt draft behavior;
* legacy case без publication manifest;
* все P0.7B ingress tests, включая truthful ACK, dedupe, restart recovery и
  отсутствие двойной business mutation.

## Production Server A

Deployment и проверка выполнены 2026-09-07.

Исполняемый commit: `d240829e26a705e6e458f18815f7425b2b697899`.
После controlled restart systemd работает PID 127290, start timestamp
2026-09-07 05:09:44 UTC, health сообщает version 1.2. `WorkingDirectory`
равен `/home/nikita/agropipe`. Хеши `bot.py` и `state_atomicity.py` на диске
совпали с Git objects этого commit. Timestamp и size headers у `bot.py`,
`state_atomicity.py`, `case_state.py` и `webhook_ingress.py` подтвердили, что
их bytecode cache актуален.

Production virtual environment не содержит pytest. Поэтому повторный полный
pytest на Server A отмечен как skipped, а test dependencies в рабочее
окружение намеренно не устанавливались. Вместо этого actual production
Python и код commit были проверены отдельным isolated system probe.

Результат probe: 18 checks passed, 0 failed, duration 0.406 s. Проверены:

* normal initial create и overwrite;
* настоящий SIGKILL в точках `before_temp_open`, `during_temp_write`,
  `after_file_fsync`, `before_replace`, `after_replace` и
  `after_directory_fsync`;
* настоящий SIGKILL initial create в трёх точках до replace;
* startup recovery scan, обнаруживший 12 abandoned temp findings и ничего
  не продвинувший автоматически;
* injected ENOSPC и file fsync failure с сохранением старого final;
* replace permission denied и фактический restricted parent directory с
  сохранением старого final;
* directory fsync failure как явный `AtomicDurabilityUncertain` при целом
  новом final;
* конкурентные conflicting revisions, из которых одна была отклонена;
* synthetic backup archive и восстановление по manifest.

Scanner на реальном `cases/` завершился с exit 0: 0 committed cases, 1 draft,
0 findings. Никакой repair не выполнялся.

Fingerprint production `cases/` до и после тестов и restart одинаков:
`2ceaadd51adac14088f2c3cc58c224a8add134eaf2112b3b13ae420cca4d3ec2`.
Дерево содержит 3 файла в одной draft directory.

P0.7B ingress ledger после restart: SQLite quick check `ok`, 1 processed
event, 0 pending, 0 conflicts; metrics сохранили 1 accepted и 2 duplicates.
Startup case recovery сообщил `ok`, 1 draft и 0 findings.

Прямой `systemctl restart` потребовал интерактивную авторизацию и не изменил
процесс. После проверки `Restart=always` старый uvicorn получил graceful
SIGTERM; systemd поднял новый PID и зафиксировал `Result=success`.
