# План устранения findings Server A

## Принцип

P0.7A не превращался в refactor. Ни одна найденная проблема не блокировала безопасное завершение самого аудита, поэтому production code и config не менялись. Ниже отдельные changes с собственными acceptance tests и rollback.

## P0 – до публичной демонстрации

### P0.7B – authenticated durable webhook accept

Проблемы: публичный unauthenticated endpoint, SSRF surface, false ACK.

Изменение:

1. Выбрать документированный MAX authentication mechanism. Если MAX даёт secret header или signature, проверять его constant time. Если не даёт, использовать случайный route secret плюс nginx source controls как defense in depth.
2. Проверять content type, object root и минимальную schema до dispatch.
3. Записывать accepted event и idempotency key durable до 2xx.
4. При failure durable write возвращать non 2xx.
5. Attachment URL разрешать только после auth и проверять scheme plus destination policy.

Acceptance:

- request без auth получает 401 или 403 и не создаёт network call;
- wrong signature не записывает state;
- ENOSPC до durable accept получает non 2xx;
- internal dispatch failure не теряет accepted event;
- success ACK означает, что event можно replay после crash;
- production nginx и app tests используют synthetic payload.

Rollback: отдельная versioned ingress route; предыдущая route остаётся выключаемой только в maintenance window.

### P0.7C – webhook idempotency

Проблема: duplicate text и voice, возможные повторные external actions.

Изменение:

- durable event ledger по provider event ID plus normalized payload hash;
- unique constraint;
- handler state transitions в одной transaction;
- отдельные idempotency keys для callback, attachment и delivery.

Acceptance:

- 100 exact duplicates дают один state transition;
- retry после crash продолжает один accepted event;
- reuse event ID с другим payload отвергается;
- duplicate voice, text, submit и outcome не меняют state второй раз;
- ledger переживает host restart.

### P0.7D – redacted logging и logrotate

Проблема: full PII и attachment token в unlimited log.

Изменение:

1. Перейти на allowlisted structured fields: event ID, update type, duration, outcome code, hashed user reference.
2. Не писать headers целиком, message body, text, URL query и attachment token.
3. Установить repo policy `deploy/agropipe-bot.logrotate`.
4. Создавать log mode 0640 или строже.

Acceptance:

- synthetic token и text отсутствуют в log;
- rotation test создаёт compressed old file и новый mode 0640;
- error trace не содержит payload;
- retention документирован.

## P0 – до платного пилота

### P0.7E – atomic state layer

Проблемы: truncated JSON, cross process lost update, direct marker writes.

Рекомендуемый scope:

- SQLite WAL для event ledger, draft metadata и state transitions;
- photos и PDF остаются files, но публикуются через temp file, fsync и atomic rename;
- foreign key or invariant checks между metadata и files;
- quarantine table or directory для malformed legacy artifacts;
- startup reconciliation с явным operator alert.

Acceptance:

- SIGKILL в каждой точке write не оставляет unreadable authoritative state;
- два processes не теряют counters;
- draft to case transition даёт либо целый draft, либо целый case;
- corrupted legacy JSON не сбрасывает retry counter;
- backup получает consistent transaction snapshot.

### P0.7F – independent encrypted backup

Проблема: live и backup на одном disk, no encryption.

Изменение:

- второй destination на другом host или object storage;
- client side encryption с отдельным key;
- least privilege append or object lock policy;
- verify by pull back;
- внешний alert channel;
- scheduled disposable restore.

Acceptance:

- loss `/dev/sda1` не уничтожает latest confirmed backup;
- remote restore checksum and schema pass;
- key recovery отдельно проверен;
- measured full VM RPO and RTO задокументированы.

### P0.7G – service identity и sandbox

Проблема: dashboard имеет write and secret access как bot.

Изменение:

- users `agropipe-bot` и `agropipe-dashboard`;
- group read access dashboard только к нужным artifacts;
- cache directory writable только dashboard;
- `.env` readable только bot;
- systemd `NoNewPrivileges`, `PrivateTmp`, `ProtectSystem`, scoped `ReadWritePaths`, restricted address families и capability set;
- explicit `UMask` 0027;
- MemoryMax, TasksMax и CPU quota после измерения.

Acceptance:

- dashboard читает cards и создаёт thumb cache;
- dashboard не может открыть `.env` и изменить `cases`;
- bot может принять synthetic material и писать state;
- restart and backup tests проходят;
- exposure score materially improves.

### P0.7H – reproducible deployment

Проблема: manual nginx, cron, logrotate, certificates и drift commits.

Изменение:

- idempotent bootstrap or configuration management;
- versioned nginx template;
- installation of units, cron, logrotate and directories;
- release manifest;
- preflight and rollback script;
- deploy current approved commit only after compatibility gate.

Acceptance:

- clean disposable VM разворачивается по одной documented procedure;
- hashes installed config совпадают с release manifest;
- rollback previous release и forward current оба проходят health tests;
- dirty runtime files не блокируют и не удаляются deploy process.

## P1 – до unattended production

### P1.1 – scheduled reboot and host recovery drill

- Maintenance window без active delivery.
- Fresh off host backup.
- Provider console access.
- Measured SSH, mounts, chrony, nginx, bot, dashboard, cron, certbot, Zabbix и webhook recovery.
- Проверка 502 window и фактического MAX retry.

### P1.2 – ingress and proxy hardening

- Explicit `client_max_body_size` по documented contract.
- Explicit connect, read и send timeouts.
- Rate limit and connection limit.
- Hide server build.
- Remove default landing page.
- Forward normalized client IP and scheme.
- External monitoring, которое не зависит от bot process.

### P1.3 – Zabbix and firewall review

- Root audit UFW, nftables и cloud security group.
- TCP 10050 только с трех approved monitoring addresses.
- SSH source policy where operationally possible.
- Проверка после изменения, что доступ operator не потерян.

### P1.4 – resource envelopes

Measured baseline:

- bot около 62 MiB RSS;
- dashboard около 60 MiB RSS;
- six photo intake peak около 61 MiB;
- two PDF render peak около 100 MiB;
- backup peak около 25 MiB.

На этой основе задать conservative limits и проверить одновременно intake, render, backup и dashboard. Отдельно измерить transcription после controlled installation local Whisper model. Swap decision принять после этой пробы, не на глаз.

### P1.5 – backup publication safety

- Snapshot сначала в staging.
- Verify staging archive.
- Atomic publish exact triplet.
- Latest pointer только после verify.
- Automatic retry при concurrent mutation.
- Cleanup incomplete snapshot без удаления последней known good copy.

## P2 – operational quality

- Удалить или переместить untracked public certificates и HTML download errors после фиксации provenance.
- Убрать empty nginx enabled file.
- Добавить controlled 4xx для unsupported root types и malformed schema.
- Отключить X11 forwarding, если он не нужен.
- Добавить dashboard banner для corrupted artifact и link на repair procedure.
- Ввести capacity metrics для `cases`, logs, cache и backup отдельно.

## Порядок работ

1. P0.7B auth plus durable ACK.
2. P0.7C idempotency.
3. P0.7D privacy logging.
4. P0.7E atomic state.
5. P0.7F off host backup.
6. P0.7G service isolation.
7. P0.7H reproducible deployment.
8. P1 reboot, proxy, firewall, resources и backup publish.

Этот порядок сначала закрывает silent loss и unauthorized ingress, затем corruption and disaster recovery, и только после этого масштабирование. Server B deployment и OpenAI integration не входят в этот plan execution.
