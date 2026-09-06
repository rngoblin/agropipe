# Security и network boundary Server A

## Public ingress

DNS `agropipeline.ru` разрешился во внешний IPv4 `200.169.177.209`. HTTP port 80 возвращает 301 на HTTPS. TLS termination выполняет nginx 1.28.3.

Certificate facts:

- Subject: `CN=agropipeline.ru`.
- Issuer: Let's Encrypt `YE2`.
- Validity: 31 августа 2026 08:46:39 UTC до 29 ноября 2026 08:46:38 UTC.
- SAN: `agropipeline.ru`, `www.agropipeline.ru`.
- Certificate verify: OK.
- Nginx config разрешает TLS 1.2 и 1.3.
- Certbot timer active, enabled, следующий запуск был запланирован на 7 сентября 2026.

TLS private key находится под `/etc/letsencrypt/live`, directory mode 700 root. User `nikita` не может прочитать его, что является правильной границей.

## Nginx boundary

Фактический vhost находится в `/etc/nginx/sites-available/default` и включён symlink `sites-enabled/default`. Он публикует:

- `/` – стандартный static nginx page;
- `/webhook` – proxy на `127.0.0.1:8000/webhook`;
- `/health` – proxy на `127.0.0.1:8000/health`.

Dashboard route не опубликован и снаружи дал 404. Directory listing явно не включён.

Настроенные forwarded headers: `Host` и `X-Real-IP`. Не настроены `X-Forwarded-For` и `X-Forwarded-Proto`. Request size и proxy timeouts явно не заданы, поэтому действуют nginx defaults. Фактический oversized test был отклонён nginx ответом 413 до передачи 1 100 000 bytes body.

Отсутствуют rate limit, source allowlist, request signature verification и security response headers. `server_tokens build` раскрывает exact nginx build в response. Публичный root page не нужен для webhook и увеличивает информационную поверхность.

## Webhook authentication

Application webhook не проверяет HMAC, secret header, client certificate, source IP или MAX event signature. `.env` содержит только key names `MAX_BOT_TOKEN` и `OWNER_USER_ID`; webhook secret отсутствует. Nginx также не проверяет источник.

Следствие доказано публичным test: unauthenticated synthetic POST с произвольным `update_type` получил 200 и два одинаковых POST были оба записаны как отдельные updates.

Особенно опасен recognized attachment path: application принимает URL из webhook payload и выполняет server side download. Без аутентификации источника attacker может заставить Server A обращаться к выбранному URL. Возможность чтения ответа наружу не доказана, но SSRF reachability и resource consumption являются реальным риском.

Severity: CRITICAL.

## ACK и schema behavior

Фактические ответы:

- Valid unsupported synthetic event – 200.
- Точный duplicate event – 200 два раза.
- Empty object – 200.
- Invalid attachment metadata без sender – 200.
- JSON array вместо object – 500.
- Malformed JSON – 500.
- Body больше nginx limit – 413.
- Bot downtime – 502.
- Исключение recognized handler – 200 с `ok=true`.
- ENOSPC или permission error внутри handler – 200 с `ok=true`.

Ключевой дефект находится в route: body parse и `body.get` находятся вне controlled validation, а exceptions dispatch поглощаются до unconditional success response. Application log не является durable accept queue.

Severity: CRITICAL.

## Network surface

Внешне подтверждены TCP connections:

- 22 – SSH administration.
- 80 – nginx HTTP.
- 443 – nginx HTTPS.
- 10050 – Zabbix agent.

Только loopback:

- 8000 – bot uvicorn.
- 8080 – dashboard uvicorn.
- local resolver ports 53.
- chrony UDP 323.

Zabbix bind установлен на `0.0.0.0:10050`. Его application config разрешает server addresses `92.53.116.12`, `92.53.116.111`, `92.53.116.119`, но TCP handshake с audit host прошёл. Желательно ограничить port firewall rules только monitoring sources.

UFW и nftables нельзя было прочитать без root. Поэтому firewall status не считается подтверждённым. Это audit limitation, а не утверждение, что firewall отсутствует.

## SSH

Snippet `/etc/ssh/sshd_config.d/99-hardening.conf` загружается раньше основного файла и задаёт:

- `PermitRootLogin no`;
- `PasswordAuthentication no`;
- `PubkeyAuthentication yes`.

Kbd interactive auth также выключен. `.ssh` mode 700, `authorized_keys` и private repo deploy key mode 600. X11 forwarding остаётся включённым. TCP forwarding остаётся доступным и используется для private dashboard access.

## Secrets

### MAX credentials

- Storage: `/home/nikita/agropipe/.env`.
- Mode: 600, owner `nikita:nikita`.
- Git: ignored и не tracked.
- Process arguments: secret values отсутствуют.
- Initial process environment, видимый через `/proc`, не содержал MAX key names, поскольку dotenv загружает их после process start.

Однако dashboard и bot работают одним user. Compromise dashboard process позволяет прочитать `.env` напрямую или память bot. Фактическая permission isolation отсутствует.

### HMAC и provider credentials

Webhook HMAC secret отсутствует. Server B HMAC или mTLS material не развёрнуты в production A в рамках этого этапа. `OPENAI_API_KEY` и `ANTHROPIC_API_KEY` отсутствуют.

### SSH credentials

Repo deploy key хранится в `/home/nikita/.ssh/repo`, mode 600. Его read access имеет тот же user, что и оба application services.

### TLS credentials

Let's Encrypt private key защищён root directory mode 700. Четыре untracked certificate artifacts в repo не содержат private key header. Два из них являются публичными PEM certificates, два – маленькие HTML error or download pages.

### Backup credentials

Текущее destination локальное, отдельных backup credentials нет. Данные backup не зашифрованы.

## Logs и privacy

`bot.py` пишет полные request headers и полное body каждого accepted JSON webhook в `/home/nikita/agropipe/webhook.log`.

Фактическая выборка на финале:

- size 100 066 bytes, 255 sections;
- 68 headers и 68 updates;
- 187 occurrences user ID field до synthetic ingress tests;
- full sender structures и message body присутствуют;
- 25 attachment token fields были обнаружены, длины 84, 108 или 128 characters;
- authorization header не обнаружен;
- stack traces присутствуют в error sections.

Attachment token может давать временный доступ к вложению, поэтому это sensitive credential material. Full body также содержит PII и agronomic client content.

Mode log file 664, но `/home/nikita` mode 750 ограничивает других local users. Главная проблема – один shared application user и отсутствие retention enforcement.

Repo содержит `deploy/agropipe-bot.logrotate` с weekly rotation, 4 copies, max 20 MiB и create mode 0640. Фактически `/etc/logrotate.d/agropipe-bot` отсутствует. Значит `webhook.log` растёт без rotation. За период с 31 августа до 6 сентября он вырос примерно до 100 KiB при текущем низком traffic; это наблюдение, не прогноз production growth.

Nginx logs имеют mode 640 `www-data:adm`, daily rotation и retention 14 compressed rotations. User audit не входит в `adm`, полный их content не читался.

## Systemd sandbox

Оба uvicorn services не имеют:

- `NoNewPrivileges`;
- `PrivateTmp`;
- `ProtectSystem`;
- `ProtectHome`;
- `RestrictAddressFamilies`;
- capability bounding;
- syscall filters;
- explicit `UMask`;
- memory или CPU limits.

Exposure score `systemd-analyze security`: 9.2 `UNSAFE` для обоих. Они работают non root, что снижает ущерб на уровне host, но dashboard compromise всё равно получает доступ ко всему application state и secrets user `nikita`.

## Provider isolation

На фактическом Server A:

- distribution `openai` отсутствует;
- distribution `anthropic` отсутствует;
- оба module import недоступны;
- `OPENAI_API_KEY` отсутствует в `.env` и process environment;
- `ANTHROPIC_API_KEY` отсутствует;
- scan 186 application files не нашёл endpoints `api.openai.com` или `api.anthropic.com`;
- running bot стартует и работает без provider SDK и provider connectivity.

Это deployment invariant подтверждено. OpenAI API и Server B не использовались.

## Приоритет security remediation

1. Проверять подлинность webhook до parsing attachment URL и до любых side effects.
2. Сделать durable accept плюс idempotency ledger, только после этого возвращать 2xx.
3. Убрать body и attachment token из обычного log либо применить field allowlist и redaction.
4. Установить logrotate policy.
5. Разделить bot и dashboard Unix users; дать dashboard read only ACL только на необходимые artifacts и отдельный cache write path.
6. Добавить systemd sandbox и resource limits через tested rollout.
7. Ограничить Zabbix port firewall sources и проверить cloud security group.
8. Отключить nginx version disclosure и default landing page, добавить rate limits и explicit timeouts.
