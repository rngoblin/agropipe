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

Заполняется после deployment: commit, PID, synthetic root results, scanner
counts, P0.7B ledger и production fingerprint до и после.
