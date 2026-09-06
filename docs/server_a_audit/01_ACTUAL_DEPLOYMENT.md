# Фактическое развёртывание Server A

## Узел и runtime

- Роль – production client and state plane Server A.
- Hostname – `8958299-jz770127.twc1.net`.
- Public IPv4 – `200.169.177.209`.
- Виртуализация – KVM QEMU.
- ОС – Ubuntu 26.04.1 LTS.
- Kernel – `7.0.0-30-generic`.
- Architecture – x86_64.
- Python – 3.14.4.
- Virtualenv – `/home/nikita/agropipe/.venv`.
- Working directory – `/home/nikita/agropipe`.
- Service user – `nikita`, uid 1000.
- Timezone – UTC.
- Time sync – chrony active, stratum 3, system offset около 0,06 ms, leap status normal.
- Production revision – `1647df2897d31247f9a3d0ace123c7620923bc19`.
- Branch – `main`, совпадал с `origin/main` на сервере.
- Local audited revision – `8a6f3e73b490a7214f878bde968fa12aaf9f9932`, на семь commits впереди production.

На production checkout были четыре untracked файла: два корректных публичных PEM certificate и два HTML файла, полученных вместо certificate download. Заголовков private key в них нет. `.env`, `cases` и `webhook.log` корректно исключены из git.

## Фактическая топология

- Internet, TCP 80 и 443 – nginx, HTTP redirect и TLS termination.
- Webhook upstream, `127.0.0.1:8000` – один uvicorn process `bot:app`.
- Dashboard, `127.0.0.1:8080` – один uvicorn process `dashboard.app:app`.
- State, `/home/nikita/agropipe/cases` – filesystem authoritative state.
- Backup, `/home/nikita/backups/agropipe_cases` – tar, manifest и exclusion sidecar на том же `/dev/sda1`.
- Monitoring, TCP 10050 – Zabbix agent, bind на всех IPv4 interfaces.
- Administration, TCP 22 – OpenSSH public key access.

Dashboard снаружи не опубликован: `https://agropipeline.ru/dashboard` дал 404. Он доступен локально и через разрешённый SSH tunnel.

## Process inventory

- Bot – PID 105783 до tests, PID 115146 после; owner `nikita`; `.venv/bin/uvicorn bot:app`; RSS 61 856 KiB; loopback 8000.
- Dashboard – PID 105759 до tests, PID 116004 после; owner `nikita`; `.venv/bin/uvicorn dashboard.app:app`; RSS 60 120 KiB; loopback 8080.
- nginx – master PID 955 на baseline, owner root; четыре www-data workers около 11–12 MiB каждый; public 80 и 443.
- cron – PID 900 на baseline, owner root; постоянный scheduler, network port отсутствует.
- Zabbix – PID 924 и три listener children, owner `zabbix`; public 10050.
- chrony – active system service; NTP synchronization; loopback UDP 323.
- Failure notification – inactive oneshot в норме, result success после SIGKILL; owner `nikita`; `.venv/bin/python notify_failure.py agropipe-bot.service`.

Backup не является постоянным процессом. User crontab запускает его в minute 0 каждого часа. Delivery loop и heartbeat watchdog являются двумя asyncio tasks внутри единственного bot process, а не отдельными services.

Stale и duplicate bot processes не обнаружены. После каждого fault test одновременно был ровно один `uvicorn bot:app`.

## Systemd source of truth

### `agropipe-bot.service`

- Type – simple.
- User – nikita.
- WorkingDirectory – `/home/nikita/agropipe`.
- ExecStart – `/home/nikita/agropipe/.venv/bin/uvicorn bot:app`, loopback port 8000.
- EnvironmentFile – отсутствует.
- Environment source – `bot.py` вызывает `load_dotenv` для `/home/nikita/agropipe/.env`.
- Restart – always.
- RestartSec – 5 s.
- TimeoutStartSec и TimeoutStopSec – 90 s, system defaults.
- KillSignal – SIGTERM.
- OOMPolicy – stop.
- OnFailure – `agropipe-bot-notify.service`.
- Ordering – After и Wants `network-online.target`.
- Enabled – yes.

Installed unit и `deploy/agropipe-bot.service` имеют один SHA256 `e5c1a747d7fd0af4ee1ade150af48160ab8ab627cac7ad91a5499cc65d4ff901`.

### `agropipe-dashboard.service`

- Type – simple.
- User – nikita.
- WorkingDirectory – `/home/nikita/agropipe`.
- ExecStart – `/home/nikita/agropipe/.venv/bin/uvicorn dashboard.app:app`, loopback port 8080.
- EnvironmentFile – отсутствует.
- Restart – always.
- RestartSec – 5 s.
- KillSignal – SIGTERM.
- Ordering – After `network.target`.
- Enabled – yes.

Installed unit и repo unit имеют один SHA256 `12fd11ce83a42f50e4e7609c35d33ee9554e0851a8b99d7cb1e69d54d3dc5723`.

Для обоих services отсутствуют MemoryMax, CPUQuota и защитные filesystem или syscall options. `MemoryMax=infinity`, swap отсутствует. `systemd-analyze security` дал каждому exposure 9.2 `UNSAFE`.

## Filesystem и mounts

Root и оба state paths находятся на `/dev/sda1`, ext4. Mount options: `rw,relatime,discard,nobarrier,commit=30`. Отдельного volume для `cases` или backup нет.

- `/home/nikita` – mode 750, `nikita:nikita`, ограничивает traversal для остальных users.
- `/home/nikita/agropipe` – mode 775, `nikita:nikita`, repo и runtime.
- `cases` – mode 775, `nikita:nikita`, authoritative state.
- `.env` – mode 600, `nikita:nikita`, MAX token и owner ID.
- `webhook.log` – mode 664, `nikita:nikita`, application event log.
- `/home/nikita/backups/agropipe_cases` – mode 775, `nikita:nikita`, local backup.

Фактические файлы текущего `cases` имели mode 644. Это не раскрывает данные другим локальным users из-за `/home/nikita` mode 750, но bot и dashboard работают одним user и потому не изолированы друг от друга.

## Scheduler и backup

Фактический user crontab:

```text
0 * * * * cd /home/nikita/agropipe && /home/nikita/agropipe/.venv/bin/python backup_cases.py >> /home/nikita/backups/backup_cases.log 2>&1
```

`cron.service` active и enabled. В `backup_cases.log` было 35 успешных записей и ни одной `backup_failed` до финального часового запуска. `backup_config.yaml` отсутствует, поэтому действует одно default local destination.

## Reverse proxy

Фактически загружается symlink `/etc/nginx/sites-enabled/default` на `/etc/nginx/sites-available/default`. Отдельный `/etc/nginx/sites-enabled/agropipeline.ru` существует, но имеет нулевой размер и не влияет на runtime.

Nginx публикует root static page, `/webhook` и `/health`. `/webhook` и `/health` проксируются на `127.0.0.1:8000`; передаются `Host` и `X-Real-IP`. TLS certificate Let's Encrypt действителен с 31 августа до 29 ноября 2026 года, SAN содержит основной домен и `www`. Certbot timer active и enabled.

## Open ports

- Port 22 – IPv4 и IPv6 all interfaces, externally reachable, administrative and required.
- Port 80 – IPv4 и IPv6 all interfaces, externally reachable, HTTP redirect and required.
- Port 443 – IPv4 и IPv6 all interfaces, externally reachable, public webhook and health.
- Port 10050 – IPv4 all interfaces, externally reachable, Zabbix and additional attack surface.
- Port 8000 – `127.0.0.1`, not public, bot upstream.
- Port 8080 – `127.0.0.1`, not public, private dashboard.

UFW и nftables потребовали root, поэтому их rules не зафиксированы. Zabbix config ограничивает protocol requests тремя monitoring IP, но TCP handshake с адреса аудитора был возможен.

## Baseline state и ресурсы

На baseline было ноль завершённых case directories и один реальный draft: 3 файла, 156 bytes. Маркеров `APPROVED`, `ANALYSIS_STARTED`, `SENDING`, `SENT` и `STUCK` не было. Последняя активность draft была более четырёх часов назад.

Root filesystem: 77 GiB displayed, 4,2 GiB used, 73 GiB available, 6 процентов. Inodes used 2 процента. RAM: 7,7 GiB total, 7,1 GiB available, swap отсутствует. Финальный load average: 0.12, 0.14, 0.10.

Полный sanitized baseline находится в `baseline.json`.
