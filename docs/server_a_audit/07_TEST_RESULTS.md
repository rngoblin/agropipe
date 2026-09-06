# Результаты фактических тестов Server A

## Safety preflight

До fault injection:

- production process определён как `agropipe-bot.service`, один PID 105783;
- dashboard PID 105759, nginx active;
- completed cases: 0;
- real drafts: 1;
- draft: 3 files, 156 bytes, последний mtime более четырёх часов назад;
- active markers `APPROVED`, `ANALYSIS_STARTED`, `SENDING`, `STUCK`: 0;
- application log не менялся с последней активности draft;
- pretest state hash сохранён;
- existing backup восстановлен и проверен;
- fresh pretest snapshot создан и проверен;
- rollback synthetic artifact определён как удаление exact reserved directory;
- полный fallback state находился в проверенном backup.

Реальный draft не использовался как тестовый. Client delivery и report send не запускались.

## Production process recovery

### Graceful bot restart path

Обычный `systemctl restart` от audit user был отклонён, поскольку systemd требовал interactive root authentication. Unit не имеет `ExecStop`; его фактический KillSignal равен SIGTERM. Поэтому проверен эквивалентный graceful path прямым SIGTERM owner process.

- Old PID: 105783.
- New PID: 114579.
- Health recovery: 6 108 830 110 ns, то есть 6,109 s.
- `NRestarts`: 1 стало 2.
- Real draft fingerprint: unchanged.
- Synthetic draft fingerprint: unchanged.
- Dashboard: 200.
- Duplicate bot process: none.
- Result: PASS.

### Hard bot crash

- Action: SIGKILL PID 114579.
- New PID: 115002.
- Health recovery: 5 884 646 203 ns, то есть 5,885 s.
- `NRestarts`: 2 стало 3.
- Synthetic draft с двумя attachments: exact fingerprint unchanged.
- Real draft: exact fingerprint unchanged.
- Duplicate bot process: none.
- `agropipe-bot-notify.service`: result success.
- `.failure_notify_last`: создан в 18:25:28 UTC после успешной отправки owner alert.
- Result: PASS для idle state.

### Ingress during downtime

Для отдельного SIGTERM process был отправлен безопасный unsupported event без user и attachment.

- Nginx response во время downtime: 502.
- Response time: 0,466 s.
- Request отсутствовал в application update log.
- Public health recovery от начала local orchestration, включая SSH start: 8,333 s.
- MAX retry semantics: UNKNOWN, не моделировалась догадками.
- Result: HTTP signaling PASS, end to end recovery UNKNOWN.

После этого bot имел PID 115146 и `NRestarts=4`.

### Dashboard restart

- Action: SIGTERM PID 105759.
- New PID: 116004.
- HTTP 200 recovery: 5,905 s.
- `NRestarts`: 0 стало 1.
- Cases state unchanged.
- Result: PASS.

## Workflow checkpoints в disposable root

Каждый следующий checkpoint читался новым Python process на фактическом runtime Server A.

1. Checkpoint A: после первого сообщения draft существует, photo counter 1.
2. Checkpoint B: после нового process draft существует, photo counter 3, всего 6 files.
3. Checkpoint C: case assembled, 3 photos и `intake.md` readable, draft удалён только после успешной assembly.
4. Checkpoint D: `APPROVED` plus `SENDING` после нового process создал `STUCK`, сохранил `SENDING`, не создал `SENT`, network calls 0.
5. Ещё один process увидел `STUCK`, case readable, network calls 0.

Result: PASS для tested checkpoints. Actual production delivery не выполнялась.

## Webhook ingress tests

### Public endpoint

- Unsupported event first: 200, 1,344 s.
- Exact duplicate: 200, 0,504 s.
- Empty object: 200, 0,499 s.
- Array root: 500, 0,536 s.
- Invalid attachment metadata без sender: 200, 0,520 s.
- Malformed JSON: 500, 0,518 s.
- Oversized request: 413, 0,481 s, nginx отклонил body до upload.

Application update sections выросли с 63 до 68, то есть все пять parseable payload дошли до log. Cases hash до и после этой серии совпал. Process остался active.

### Internal exception ACK

На deployed app handler был заменён только в памяти одноразового process на synthetic exception; MAX network и production log были отключены.

- Status: 200.
- Body: `ok=true`.
- Work: failed.
- Result: FAIL, CRITICAL.

### Disk failure ACK

В disposable roots выполнены ENOSPC и permission error через actual webhook handler.

- Оба response: 200 с `ok=true`.
- Оба записали внутренний `webhook_error` в synthetic collector.
- `meta.json` не создан.
- Result: FAIL, CRITICAL.

## Partial write

`intake.save_meta` был выполнен child process с контролируемо замедленным direct target write. После flush половины JSON процесс получил SIGKILL.

- Child exit: signal 9.
- Truncated file: 500 069 bytes.
- Intake reader: `JSONDecodeError`.
- Dashboard reader: survived, one draft summary.
- Quarantine: none.
- Automatic recovery: none.
- Result: FAIL, CRITICAL.

## Duplicate и concurrency

### Один process

- Два simultaneous text events: meta counter 2, stored lines 2.
- Два simultaneous identical image events: photo counter 1, stored image 1.
- Два identical voice events: voice counter 2, stored voice files 2.
- Два simultaneous submit callback: один case, draft removed once.

Per user lock работает только внутри одного process. Image content hash dedupe работает. Durable event dedupe и voice dedupe отсутствуют.

### Два process

Два process одновременно загрузили один meta counter, затем каждый записал свою строку и counter.

- Exit codes: 0 и 0.
- Stored text lines: 2.
- Final meta counter: 1.
- Result: FAIL, потерян update metadata.

Текущий production имеет один writer, поэтому это latent failure при случайном втором worker или горизонтальном масштабировании.

### Dashboard reads

- 100 reads disposable state: 0 exceptions.
- Actual root, cases и health pages: 200.
- Production cases hash до и после GET: unchanged.
- Malformed `case.json`, attempts и outcome: dashboard survived; parse errors fail closed для display.
- Result: PASS для read behavior.

### Backup concurrency

Artifact изменён между tar creation и manifest calculation.

- Restore verify: checksum mismatch detected.
- Bad snapshot publication prevention: отсутствует.
- Result: PARTIAL.

## Backup и restore

- Existing 18:00 snapshot restore verify: PASS, 0,14 s.
- Manual 18:20 snapshot and verify: PASS, 0,12 s.
- Explicit schema restore: PASS, 0,19 s.
- Scheduled 19:00 snapshot появился автоматически.
- Final verify latest 19:00 snapshot: PASS, 0,10 s.
- Final live manifest match: true.
- Destination independence: FAIL, тот же filesystem.

## Resource probes

### Idle final state

- Root disk: 77 GiB displayed, 6 percent used, 73 GiB available.
- Inodes: 2 percent used.
- RAM: 7,7 GiB total, 658 MiB used, 7,1 GiB available.
- Swap: none.
- Load average: 0.12, 0.14, 0.10.
- Bot RSS: 61 856 KiB.
- Dashboard RSS: 60 120 KiB.

### Synthetic six photo intake

- Input bytes: 3 317 952.
- Output bytes: 1 706 922.
- Elapsed: 0,99 s.
- CPU: 84 percent of one core.
- Peak RSS: 61 392 KiB.
- Result: PASS.

### Synthetic PDF render

- Two PDFs.
- Total output: 731 461 bytes.
- Elapsed: 3,58 s.
- CPU: 96 percent of one core.
- Peak RSS: 99 580 KiB.
- Result: PASS.

### Transcription

Package `faster-whisper` установлен, но medium model отсутствует в local Hugging Face cache. Полный transcription test не запускался, потому что это потребовало бы большого network download и несоразмерного изменения production host.

Result: NOT TESTED.

## Rollback probe

Disposable `git archive` copies previous commit `443bfb85681b` и production commit `1647df2897d3` обе импортировали app и вернули 200 `ok=true` на health route. Production checkout не переключался.

Result: source rollback PASS, production rollback NOT TESTED.

## Host reboot

Result: NOT TESTED.

Причины:

- audit user не имеет noninteractive root permission;
- реальный draft присутствовал;
- maintenance window и out of band recovery не были подтверждены;
- reboot не требовался для доказательства уже найденных CRITICAL issues.

## Regression

Локальный full gate после operational tests и перед commit:

```text
./scripts/test.sh
149 passed in 32.15s
```

Result: PASS.

## Safety proof

- Synthetic production draft использовал exact reserved ID `990000060906`.
- Он удалён после всех restart tests с exact path validation.
- Pretest и posttest production content SHA256 совпадают: `10330f1bf1246434ca01458a6f6a0624cea05163dae2dcdb2b317035fbf782b2`.
- Latest scheduled backup manifest совпадает с final live state.
- Completed case count снова 0, real draft count снова 1.
- Bot, dashboard, nginx и cron active после тестов.
- Server B и OpenAI не запускались.
