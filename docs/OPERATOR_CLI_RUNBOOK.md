# Операторский CLI runbook AUTOMATIZATION

Актуальность: 2026-09-21, после выкладки `8799e24`. Источник текущего статуса –
состояние, снятое на LOCAL MAC, Server A и Server B по шагам этой выкладки.
Старые status-фразы в `RUNBOOK.md`, `PROJECT_CONTEXT.md`, `CLAUDE.md` и архивных
документах не переопределяют этот runbook.

Текущее важное состояние:

| Объект | Exact SHA / состояние |
|---|---|
| LOCAL MAC repository | `/Users/Ouroboros/AUTOMATIZATION`; ветка `main` |
| Server A application | `/home/nikita/agropipe`; `8799e24a368293a3d07e3f0310984347db0aa81d` |
| Server B `current` | `/opt/agropipe/server-b/releases/8799e24a368293a3d07e3f0310984347db0aa81d` |
| Server B default | `mock`, `10.77.0.2:8443`, active + enabled |
| Server B scoped Anthropic | `10.77.0.2:8444`; сокет enabled + active, служба inactive (поднимается сокетом, простаивает 120 с) |
| Server B scoped OpenAI | `10.77.0.2:8444`, disabled + inactive; порт общий с Anthropic, профили взаимоисключающие |
| Цепочка таймаутов owner-test | A: извлечение 310, рассуждение 900, ответ 930, TTL задачи 1200; B: `PROVIDER_TIMEOUT` 900, `EXECUTION_TIMEOUT` 915 (оба профиля) |
| Потолки вывода owner-test | извлечение 16 000, рассуждение 48 000 |
| Автоматический путь владельца на A | включён, `/health/workflow` – `200`, `running` |
| Следующий подготовленный code candidate | нет |

SSH-команды ниже зависят от локального `~/.ssh/config`:

- `agropipe` → Server A, user `nikita`;
- `agropipe-b` → Server B, user `root`.

Публичные IP, ключи и секреты в документе не приводятся. Если алиасы изменятся,
сначала исправить `~/.ssh/config`, а не заменять их голыми IP во всех командах.

## Метки безопасности

- **READ-ONLY** — не меняет authoritative/runtime state. Некоторые проверки
  создают только временные файлы или `build/test-results`.
- **STATE-CHANGING** — меняет checkout, backup, service, symlink, config или case state.
- **LIVE PROVIDER CALL** — может отправить обезличенный материал в OpenAI и потратить деньги.
- **DELIVERY ACTION** — может отправить PDF через MAX.
- **DESTRUCTIVE / НЕ ИСПОЛЬЗОВАТЬ БЕЗ ПЛАНА** — допустимо только по отдельному
  recovery runbook и после проверки backup/in-flight state.

Команды `rm -rf`, `git reset --hard`, `git clean` и SQL `UPDATE`/`DELETE` в
повседневной эксплуатации не использовать.

## 60-секундная проверка системы

Это короткая диагностика. Она не запускает OpenAI, не создаёт case и не делает delivery.

### 1. Git LOCAL MAC

**Что делает:** показывает branch, exact SHA, изменения и расхождение с уже
известным локальным `origin/main`.

**Где выполнять:** LOCAL MAC.

**Команда:**

```bash
cd /Users/Ouroboros/AUTOMATIZATION
git branch --show-current
git rev-parse HEAD
git status --short --branch
git rev-list --left-right --count HEAD...origin/main
```

**Что должно произойти:** branch и SHA напечатаны; `0 0` означает отсутствие
ahead/behind относительно последнего локального fetch.

**Опасность:** **READ-ONLY**.

### 2. Сервисы Server A

**Что делает:** проверяет bot, dashboard, nginx и WireGuard unit.

**Где выполнять:** LOCAL MAC.

**Команда:**

```bash
ssh agropipe 'systemctl is-active agropipe-bot.service agropipe-dashboard.service nginx.service wg-quick@wg0.service'
```

**Что должно произойти:** четыре строки `active`.

**Опасность:** **READ-ONLY**.

### 3. Health Server A

**Что делает:** проверяет bot loopback, dashboard auth redirect и публичный nginx health.

**Где выполнять:** LOCAL MAC.

**Команда:**

```bash
ssh agropipe 'curl -fsS http://127.0.0.1:8000/health && curl -sS -o /dev/null -w "dashboard=%{http_code}\n" http://127.0.0.1:8080/ && curl -fsS https://agropipeline.ru/health'
```

**Что должно произойти:** bot и public health отвечают HTTP 200; dashboard
показывает `303`, то есть redirect на `/login`.

**Опасность:** **READ-ONLY**.

### 4. Очередь и case scanner Server A

**Что делает:** выводит только счётчики ingress и агрегированный scanner result.

**Где выполнять:** LOCAL MAC.

**Команда:**

```bash
ssh agropipe 'cd /home/nikita/agropipe && .venv/bin/python webhook_status.py && .venv/bin/python scan_case_state.py cases summary'
```

**Что должно произойти:** `ok: true`; в штатном idle-состоянии `accepted=0`,
`processing=0`, scanner `ok=true`.

**Опасность:** **READ-ONLY**; payload и owner identifiers не выводятся.

### 5. Сервисы, provider и listeners Server B

**Что делает:** проверяет default B, scoped unit и только non-secret provider setting.

**Где выполнять:** LOCAL MAC.

**Команда:**

```bash
ssh agropipe-b 'systemctl is-active agropipe-server-b.service; systemctl is-enabled agropipe-server-b.service; systemctl is-active agropipe-server-b-openai-test.service || true; systemctl is-enabled agropipe-server-b-openai-test.service || true; grep "^AGROPIPE_B_PROVIDER=" /etc/agropipe/server-b/server-b.env; ss -lntp "( sport = :8443 or sport = :8444 )"'
```

**Что должно произойти:** default `active`, `enabled`, provider `mock`; scoped
`inactive`, `disabled`; слушает только `10.77.0.2:8443`.

**Опасность:** **READ-ONLY**.

### 6. A→B private mTLS readiness

**Что делает:** одновременно проверяет private route, mTLS identity и B readiness.

**Где выполнять:** SERVER A.

**Команда:**

```bash
curl --fail --silent --show-error \
  --resolve server-b.staging.internal:8443:10.77.0.2 \
  --cacert /home/nikita/.config/agropipe-p1-1/tls/server-ca.crt \
  --cert /home/nikita/.config/agropipe-p1-1/tls/a-client.crt \
  --key /home/nikita/.config/agropipe-p1-1/tls/a-client.key \
  https://server-b.staging.internal:8443/health/ready
```

**Что должно произойти:** JSON с `status=ready`, `provider=mock`,
`execution_profile=default-mock`, exact release и SQLite `quick_check=ok`.

**Опасность:** **READ-ONLY**. Endpoint не вызывает provider. Не заменять команду
на plaintext HTTP или `curl -k`.

### 7. WireGuard

**Что делает:** показывает интерфейс, peer, handshake age и traffic counters.

**Где выполнять:** SERVER B.

**Команда:**

```bash
wg show
```

**Что должно произойти:** `wg0`, peer A с allowed IP `10.77.0.1/32` и свежий handshake.

**Опасность:** **READ-ONLY**. ICMP ping A→B на текущей конфигурации не отвечает;
готовность проверять mTLS-командой выше.

### 8. Backup freshness

**Что делает:** показывает last exit code локального backup и безопасный off-host status.

**Где выполнять:** LOCAL MAC.

**Команда:**

```bash
launchctl print gui/$(id -u)/com.agropipe.backup | grep -E 'state =|last exit code ='
jq '{last_attempt_at,last_attempt_result,last_error_code,last_verified:{backup_id:.last_verified.backup_id,verified_at:.last_verified.verified_at,destination_class:.last_verified.destination_class}}' \
  ~/.local/state/agropipe/offhost_backup_status.json
```

**Что должно произойти:** local backup `last exit code = 0`. На snapshot date
off-host status честно показывает `failure`, `remote_create_failed`; последний
verified backup — 2026-09-08, поэтому DR freshness сейчас не green.

**Опасность:** **READ-ONLY**.

### Более долгая проверка

```bash
cd /Users/Ouroboros/AUTOMATIZATION
./scripts/test.sh all -q
```

Это hermetic regression; подробности — в разделе «Regression».

## A. Где находится проект и state

| Где | Назначение | Реальный путь |
|---|---|---|
| LOCAL MAC | Git repository | `/Users/Ouroboros/AUTOMATIZATION` |
| LOCAL MAC | regression results | `/Users/Ouroboros/AUTOMATIZATION/build/test-results/` |
| LOCAL MAC | обычный release builder output | `/Users/Ouroboros/AUTOMATIZATION/build/server-b-release/` |
| LOCAL MAC | local cases backup | `/Users/Ouroboros/agropipe_backup/agropipe_cases/` |
| LOCAL MAC | encrypted Server A off-host backup | `/Users/Ouroboros/agropipe_backup/server_a_offhost/` |
| LOCAL MAC | off-host status | `/Users/Ouroboros/.local/state/agropipe/offhost_backup_status.json` |
| SERVER A | application checkout и venv | `/home/nikita/agropipe`, `/home/nikita/agropipe/.venv` |
| SERVER A | authoritative cases и drafts | `/home/nikita/agropipe/cases/`, `cases/_draft/` |
| SERVER A | ingress SQLite | `/home/nikita/agropipe/.state/webhook_ingress.sqlite3` |
| SERVER A | dashboard audit | `/home/nikita/agropipe/.state/dashboard_audit.jsonl` |
| SERVER A | local backup | `/home/nikita/backups/agropipe_cases/` |
| SERVER A | encrypted off-host spool | `/home/nikita/.local/state/agropipe/offhost-spool/` |
| SERVER A | work-load TLS public certs и A private key | `/home/nikita/.config/agropipe-p1-1/tls/` |
| SERVER A | owner-test config / HMAC path | `/home/nikita/.config/agropipe-owner-test/owner-test.env`, `/home/nikita/.config/agropipe-owner-test/hmac.env` |
| SERVER B | immutable releases | `/opt/agropipe/server-b/releases/<full-sha>/` |
| SERVER B | active symlink | `/opt/agropipe/server-b/current` |
| SERVER B | config/TLS/secret files | `/etc/agropipe/server-b/` |
| SERVER B | default durable DB/temp | `/var/lib/agropipe-server-b/jobs.sqlite3`, `/run/agropipe-server-b/` |
| SERVER B | scoped durable DB/temp | `/var/lib/agropipe-server-b-openai-test/jobs.sqlite3`, `/run/agropipe-server-b-openai-test/` |
| SERVER B | retained live evaluation evidence | `/var/lib/agropipe-server-b/evals/` |
| repository | tracked compact evaluation evidence | `docs/openai_adapter/evidence/` |

На Server A нет release symlink: это обычный Git checkout. На Server B `current`
должен быть относительной атомарной ссылкой вида `releases/<full-sha>`.

Secret files перечислены только по путям. Не выполнять `cat`, `env`, `set`,
`systemctl show -p Environment` или копирование их содержимого в terminal history.

## B. Git

### Текущая branch, SHA, status и commits

**Что делает:** диагностирует checkout без сетевого доступа.

**Где выполнять:** LOCAL MAC или SERVER A, предварительно перейти в соответствующий repository.

**Команда:**

```bash
git branch --show-current
git rev-parse HEAD
git status --short --branch
git log -10 --oneline --decorate
```

**Что должно произойти:** выводится текущий checkout. На Server A ожидаются
runtime-local `M geo_cache.json` и четыре untracked public certificate files.

**Опасность:** **READ-ONLY**. На Server A **никогда не использовать `git add .`**:
она захватит runtime-local files. Для документированного изменения добавлять
только точный путь: `git add docs/OPERATOR_CLI_RUNBOOK.md`.

### Fetch и ahead/behind

**Что делает:** обновляет remote refs, затем считает commits слева/справа.

**Где выполнять:** LOCAL MAC или SERVER A.

**Команда:**

```bash
git fetch --prune origin
git rev-list --left-right --count HEAD...origin/main
```

**Что должно произойти:** два числа: ahead и behind. Проверка после fetch является актуальной.

**Опасность:** `git fetch` — **STATE-CHANGING** для remote refs, рабочие файлы и runtime не меняет;
`git rev-list` — **READ-ONLY**.

### Проверить exact release SHA

**Что делает:** доказывает существование commit и точное совпадение текущего checkout.

**Где выполнять:** LOCAL MAC или SERVER A.

**Команда:**

```bash
EXPECTED_RELEASE=REPLACE_WITH_FULL_40_CHARACTER_COMMIT_SHA
git cat-file -e "$EXPECTED_RELEASE^{commit}"
git show -s --format='%H %cI %s' "$EXPECTED_RELEASE"
test "$(git rev-parse HEAD)" = "$EXPECTED_RELEASE" && echo EXACT || echo DIFFERENT
```

**Что должно произойти:** первые две команды успешны; `EXACT` только на checkout
указанного release.

**Опасность:** **READ-ONLY**.

### Проверить exact release Server B

**Что делает:** сравнивает symlink и manifest, не доверяя имени каталога отдельно.

**Где выполнять:** SERVER B.

**Команда:**

```bash
readlink -f /opt/agropipe/server-b/current
jq '{commit_sha,release_id,archive_sha256,requirements_profile}' \
  /opt/agropipe/server-b/current/release-manifest.json
```

**Что должно произойти:** path и `commit_sha` совпадают и равны ожидаемому release SHA.

**Опасность:** **READ-ONLY**.

## C. Regression

### Полный regression

**Что делает:** запускает весь hermetic pytest gate и safety guard.

**Где выполнять:** LOCAL MAC, корень `/Users/Ouroboros/AUTOMATIZATION`.

**Команда:**

```bash
cd /Users/Ouroboros/AUTOMATIZATION
./scripts/test.sh all -q
```

**Что должно произойти:** exit code 0; для privacy-remediation candidate было
`702 passed, 0 failed`. Допустима одна известная Starlette `TestClient`
deprecation warning. `build/test-results/junit.xml` и `safety.json` должны появиться;
safety guard не должен обнаружить изменение Git tree, real `cases/` или protected state.

**Опасность:** **READ-ONLY для production**; пишет только `build/test-results` и
disposable test workspaces. External provider calls отсутствуют.

Используется `/Users/Ouroboros/AUTOMATIZATION/.venv/bin/python`. Переопределение
разрешено через `AGROPIPE_PYTHON=/absolute/path/to/python`. Если venv отсутствует:

```bash
python3 -m venv .venv
.venv/bin/python -m pip install -r requirements-dev.txt
```

Это **STATE-CHANGING** для локального `.venv`, не для production.

### Targeted pytest

**Что делает:** запускает штатную marker group или точные test files.

**Где выполнять:** LOCAL MAC.

**Команда:**

```bash
./scripts/test.sh privacy -q
./scripts/test.sh all -q tests/test_privacy_redaction_stage.py tests/test_owner_test_e2e.py
```

**Что должно произойти:** exit code 0 и JUnit в том же `build/test-results`.

**Опасность:** **READ-ONLY для production**; provider network не используется.

## D. Server A — сервисы

### Status и listeners

**Что делает:** показывает unit state и loopback/public listeners.

**Где выполнять:** SERVER A.

**Команда:**

```bash
systemctl status agropipe-bot.service agropipe-dashboard.service nginx.service wg-quick@wg0.service --no-pager
systemctl is-enabled agropipe-bot.service agropipe-dashboard.service nginx.service wg-quick@wg0.service
ss -lnt | grep -E '(:8000|:8080|:80|:443)[[:space:]]'
sudo nginx -t
```

**Что должно произойти:** services active/enabled; bot на `127.0.0.1:8000`,
dashboard на `127.0.0.1:8080`, nginx на 80/443; `nginx -t` successful.

**Опасность:** **READ-ONLY**.

### Health

**Что делает:** проверяет bot, auth boundary dashboard и public health.

**Где выполнять:** SERVER A.

**Команда:**

```bash
curl -fsS http://127.0.0.1:8000/health
curl -sS -o /dev/null -w '%{http_code} %{redirect_url}\n' http://127.0.0.1:8080/
curl -fsS https://agropipeline.ru/health
```

**Что должно произойти:** 200; затем 303 с `/login`; затем 200.

**Опасность:** **READ-ONLY**.

### Последние logs / follow

**Что делает:** читает systemd journal без raw case files.

**Где выполнять:** SERVER A.

**Команда:**

```bash
journalctl -u agropipe-bot.service -n 100 --no-pager
journalctl -u agropipe-dashboard.service -n 100 --no-pager
journalctl -u nginx.service -n 100 --no-pager
journalctl -fu agropipe-bot.service
```

**Что должно произойти:** recent records; follow завершается `Ctrl+C`.

**Опасность:** **READ-ONLY**. Не использовать `tail webhook.log` по умолчанию:
historical файл может содержать raw MAX/client material.

### Restart / stop / start

**Что делает:** управляет ровно одним указанным service.

**Где выполнять:** SERVER A.

**Команда:**

```bash
sudo systemctl restart agropipe-bot.service
sudo systemctl restart agropipe-dashboard.service

sudo systemctl stop agropipe-bot.service
sudo systemctl start agropipe-bot.service
```

**Что должно произойти:** unit возвращается в `active`; после restart повторить health.
Restart dashboard инвалидирует активные dashboard sessions.

**Опасность:** **STATE-CHANGING**. Stop bot останавливает ingress/delivery loop;
сначала проверить ingress queue и отсутствие `SENDING`/`STUCK`.

## E. Server B — сервисы

### Default B status, config и ports

**Что делает:** проверяет production-safe Mock process и listener.

**Где выполнять:** SERVER B.

**Команда:**

```bash
systemctl status agropipe-server-b.service --no-pager
systemctl is-enabled agropipe-server-b.service
grep -E '^(AGROPIPE_B_EXECUTION_PROFILE|AGROPIPE_B_PROVIDER|AGROPIPE_B_HOST|AGROPIPE_B_PORT|AGROPIPE_B_EXPECTED_RELEASE_SHA)=' \
  /etc/agropipe/server-b/server-b.env
ss -lntp '( sport = :8443 or sport = :8444 )'
```

**Что должно произойти:** `active`, `enabled`, `default-mock`, `mock`,
`10.77.0.2:8443`; 8444 отсутствует при остановленном scoped unit.

**Опасность:** **READ-ONLY**. Фильтр намеренно не выводит HMAC/TLS/key values.

### Scoped OpenAI status

**Что делает:** проверяет unit без запуска.

**Где выполнять:** SERVER B.

**Команда:**

```bash
systemctl is-active agropipe-server-b-openai-test.service || true
systemctl is-enabled agropipe-server-b-openai-test.service || true
systemctl status agropipe-server-b-openai-test.service --no-pager
```

**Что должно произойти:** сейчас `inactive`, `disabled`; unit использует port 8444
только во время отдельно авторизованного owner test.

**Опасность:** **READ-ONLY**.

### Journal

**Что делает:** читает metadata-only Server B logs.

**Где выполнять:** SERVER B.

**Команда:**

```bash
journalctl -u agropipe-server-b.service -n 100 --no-pager
journalctl -fu agropipe-server-b.service
journalctl -u agropipe-server-b-openai-test.service -n 100 --no-pager
```

**Что должно произойти:** service lifecycle/job metadata; follow завершается `Ctrl+C`.

**Опасность:** **READ-ONLY**.

### Restart / stop / start default Mock

**Что делает:** управляет только default Mock service.

**Где выполнять:** SERVER B.

**Команда:**

```bash
sudo systemctl restart agropipe-server-b.service
sudo systemctl stop agropipe-server-b.service
sudo systemctl start agropipe-server-b.service
```

**Что должно произойти:** после start/restart unit active; затем mTLS readiness с A.

**Опасность:** **STATE-CHANGING**. Не restart при `accepted`/`running` job без
reconciliation plan: startup переводит orphaned `running` в `ambiguous`.

## F. Network / transport

### WireGuard A и B

**Что делает:** показывает operational peer state без вывода private key.

**Где выполнять:** SERVER A и SERVER B.

**Команда:**

```bash
sudo wg show
systemctl is-active wg-quick@wg0.service
```

**Что должно произойти:** interface `wg0`, peer и свежий handshake; unit active.

**Опасность:** **READ-ONLY**.

### mTLS health/readiness

**Что делает:** проверяет B через WireGuard и обязательную client identity.

**Где выполнять:** SERVER A.

**Команда:**

```bash
for endpoint in live ready; do
  curl --fail --silent --show-error \
    --resolve server-b.staging.internal:8443:10.77.0.2 \
    --cacert /home/nikita/.config/agropipe-p1-1/tls/server-ca.crt \
    --cert /home/nikita/.config/agropipe-p1-1/tls/a-client.crt \
    --key /home/nikita/.config/agropipe-p1-1/tls/a-client.key \
    "https://server-b.staging.internal:8443/health/$endpoint"
  printf '\n'
done
```

**Что должно произойти:** оба HTTP 200; `ready` показывает exact release,
`provider=mock`, DB `quick_check=ok`.

**Опасность:** **READ-ONLY**. Не использовать `-k`, public route, plaintext HTTP
или ручную отправку `/v1/jobs/*` в обход HMAC composition.

### Комплексная A egress verification

**Что делает:** проверяет nft provider deny, допустимые TLS endpoints, local health,
NTP и B mTLS readiness. OpenAI HTTP/API request не выполняет.

**Где выполнять:** SERVER A из exact checkout.

**Команда:**

```bash
cd /home/nikita/agropipe
sudo .venv/bin/python deploy/server-a/verify_egress_policy.py
```

**Что должно произойти:** JSON `status=PASS`, B ready, bot healthy, dashboard
reachable, NTP synchronized, текущие provider IP заблокированы.

**Опасность:** **READ-ONLY**; делает TCP-only deny checks и TLS handshakes к
разрешённым MAX/Open-Meteo endpoints. Требует sudo для чтения nft state.

## G. Dashboard

### Проверить / запустить

**Что делает:** проверяет dashboard service и auth redirect; при необходимости запускает service.

**Где выполнять:** SERVER A.

**Команда:**

```bash
systemctl is-active agropipe-dashboard.service
curl -sS -o /dev/null -w '%{http_code} %{redirect_url}\n' http://127.0.0.1:8080/
sudo systemctl start agropipe-dashboard.service
```

**Что должно произойти:** первые две команды дают `active` и `303 .../login`;
третья нужна только если unit был остановлен.

**Опасность:** status/curl — **READ-ONLY**; start — **STATE-CHANGING**.

### Открыть SSH tunnel

**Что делает:** публикует dashboard только на loopback operator Mac.

**Где выполнять:** LOCAL MAC.

**Команда:**

```bash
ssh -N -o ExitOnForwardFailure=yes \
  -L 127.0.0.1:18080:127.0.0.1:8080 agropipe
```

**Что должно произойти:** terminal остаётся занят; открыть
`http://127.0.0.1:18080/login`.

**Опасность:** **READ-ONLY**. Credentials находятся в
`/home/nikita/.config/agropipe/dashboard.env` с mode 0600; содержимое не выводить.

### Завершить tunnel

**Что делает:** закрывает только SSH port forward.

**Где выполнять:** LOCAL MAC, terminal с tunnel.

**Команда:** нажать `Ctrl+C`.

**Что должно произойти:** SSH process завершается, локальный port 18080 освобождается.

**Опасность:** **STATE-CHANGING** только для локального tunnel; services продолжают работать.

## H. Case operations

Использовать только case ID, уже видимый в dashboard. Не вставлять путь или raw
owner identifier вместо ID.

```bash
CASE_ID=REPLACE_WITH_CASE_ID
CASE_DIR="/home/nikita/agropipe/cases/$CASE_ID"
```

### Найти case

**Что делает:** ищет только directory первого уровня, не читая content.

**Где выполнять:** SERVER A.

**Команда:**

```bash
cd /home/nikita/agropipe
find cases -mindepth 1 -maxdepth 1 -type d -name "$CASE_ID" -print
```

**Что должно произойти:** один путь `cases/<id>` или пусто.

**Опасность:** **READ-ONLY**.

### Общая целостность case state

**Что делает:** валидирует authoritative artifacts, bindings и markers без изменения файлов.

**Где выполнять:** SERVER A.

**Команда:**

```bash
cd /home/nikita/agropipe
.venv/bin/python scan_case_state.py cases summary
```

**Что должно произойти:** `ok=true`; `issue_counts` пустой в green state.

**Опасность:** **READ-ONLY**; не выводит raw case content.

### Status/timeline owner-only E2E case

**Что делает:** показывает owner-test events, publication presence и delivery markers.

**Где выполнять:** SERVER A.

**Команда:**

```bash
cd /home/nikita/agropipe
.venv/bin/python owner_test_e2e.py status "$CASE_ID"
```

**Что должно произойти:** JSON с `events`, `publication`, `approval`,
`send_requested`, `sending`, `sent`. Команда предназначена для owner-test flow.

**Опасность:** **READ-ONLY**.

### Classification

**Что делает:** выводит только classification и timestamp, без `classified_by`.

**Где выполнять:** SERVER A.

**Команда:**

```bash
jq '{classification,classified_at}' "$CASE_DIR/operator_metadata.json"
```

**Что должно произойти:** `test` или `client` и время классификации.

**Опасность:** **READ-ONLY**.

### Publication и artifacts

**Что делает:** показывает exact revision и artifact filename/hash без чтения PDF/HTML.

**Где выполнять:** SERVER A.

**Команда:**

```bash
jq '{revision,committed_at,artifacts:[.artifacts[]|{filename,role,sha256}]}' \
  "$CASE_DIR/publication.json"
```

**Что должно произойти:** committed revision и список bound artifacts; если файла
нет, publication ещё не создана.

**Опасность:** **READ-ONLY**.

### Approval

**Что делает:** показывает безопасную часть exact approval binding.

**Где выполнять:** SERVER A.

**Команда:**

```bash
if test -f "$CASE_DIR/APPROVED"; then
  jq '{kind,case_revision,artifact,artifact_sha256,classification,delivery_mode,delivery_policy}' \
    "$CASE_DIR/APPROVED"
else
  echo APPROVAL_ABSENT
fi
```

**Что должно произойти:** exact binding или `APPROVAL_ABSENT`; destination/owner
identifier не выводится.

**Опасность:** **READ-ONLY**.

### Delivery state

**Что делает:** проверяет наличие marker files без чтения recipient data.

**Где выполнять:** SERVER A.

**Команда:**

```bash
for marker in SEND_REQUESTED SENDING SENT STUCK; do
  test -f "$CASE_DIR/$marker" && echo "$marker=PRESENT" || echo "$marker=ABSENT"
done
```

**Что должно произойти:** одна строка на marker. `STUCK` или `SENDING` требуют
reconciliation, а не повторной отправки.

**Опасность:** **READ-ONLY**.

Полная timeline, фото/голос, classification change, просмотр artifacts,
approval, archive/restore и delivery выполняются через authenticated dashboard.
Безопасной универсальной CLI-команды для этих mutations нет. Approval —
**STATE-CHANGING**; запрос отправки — **DELIVERY ACTION**. Не создавать marker
files вручную и не вызывать MAX API напрямую.

## I. Privacy

Новые `privacy_redactions/`, `privacy_timeline.jsonl`, immutable original media и
новая dashboard privacy view есть в release `4f06ea1…` и позже; на A/B с более
ранним release их нет. Не выдавать historical
case `2026-09-13_001` за мигрированный: он остаётся неизменяемым evidence.

### Privacy status / hold / sanitized bundle

**Что делает:** открывает проверенную A-side view без terminal dump sensitive text.

**Где выполнять:** dashboard после SSH tunnel.

**Команда:** открыть `http://127.0.0.1:18080/privacy`.

**Что должно произойти:** на release `4f06ea1…` или позже видны redaction records,
`AUTO_CLEAR`/`PRIVACY_REVIEW_REQUIRED`, findings до/после, safe span metadata,
bundle и clearance status.

**Опасность:** просмотр — **READ-ONLY**. Кнопка privacy clearance —
**STATE-CHANGING**; использовать только после проверки exact bundle.

### Redaction evidence без sanitized/raw text

**Что делает:** выводит hashes, categories, offsets, rules и disposition, удаляя
поле `sanitized_text` из CLI output.

**Где выполнять:** SERVER A, только на release `4f06ea1…` или позже и для нового case.

**Команда:**

```bash
find "$CASE_DIR/privacy_redactions" -maxdepth 1 -type f -name 'redaction_*.json' -print
for evidence in "$CASE_DIR"/privacy_redactions/redaction_*.json; do
  test -f "$evidence" || continue
  jq '{evidence_id,evidence_sha256,source_revision,stage,role,created_at,rules_version,scan_before,scan_after,findings_before,findings_after,disposition,reason_codes,redacted_spans,sanitized_text_sha256}' \
    "$evidence"
done
```

**Что должно произойти:** immutable content-addressed evidence; ни raw matched
строка, ни `sanitized_text` не выводятся.

**Опасность:** **READ-ONLY**.

### Privacy hold timeline

**Что делает:** выводит fail-closed hold metadata без case text.

**Где выполнять:** SERVER A на release `4f06ea1…` или позже.

**Команда:**

```bash
jq -c '{event_id,timestamp,event_type,case_revision,stage,evidence_id,evidence_sha256,rules_version,categories,reason_codes,disposition,fail_closed,outbound_bundle_created,provider_dispatched}' \
  "$CASE_DIR/privacy_timeline.jsonl"
```

**Что должно произойти:** hold содержит `fail_closed=true`,
`outbound_bundle_created=false`, `provider_dispatched=false`.

**Опасность:** **READ-ONLY**.

### Leak/integrity scan

**Что делает:** повторно валидирует case state, remote bundles, clearance,
privacy/media bindings без вывода payload.

**Где выполнять:** SERVER A.

**Команда:**

```bash
cd /home/nikita/agropipe
.venv/bin/python scan_case_state.py cases summary
```

**Что должно произойти:** `ok=true`. Детали sanitized bundle просматривать только
в authenticated dashboard; безопасной отдельной CLI для content preview нет.

**Опасность:** **READ-ONLY**.

### EXIF removal

**Что делает:** открывает рабочие изображения и проверяет отсутствие EXIF.

**Где выполнять:** SERVER A.

**Команда:**

```bash
cd /home/nikita/agropipe
.venv/bin/python CHECK_photo_exif.py "$CASE_DIR"
```

**Что должно произойти:** `OK: EXIF не найден...`; finding блокирует дальнейшее использование.

**Опасность:** **READ-ONLY**.

### Original/working/outbound media provenance

**Что делает:** показывает только paths, sizes, hashes и sanitizer versions.

**Где выполнять:** SERVER A на release `4f06ea1…` или позже и для case, принятого после deploy.

**Команда:**

```bash
find "$CASE_DIR/original_media" -type f -name '*.blob' -printf '%m %u:%g %f\n'
jq '{schema,updated_at,items:[.items[]|{media_id,kind,position,original_sha256,original_size_bytes,original_blob,working_path,working_sha256,working_size_bytes,working_transform_version,outbound_derivatives}]}' \
  "$CASE_DIR/media_provenance.json"
```

**Что должно произойти:** original blobs mode `0400`; provenance связывает
original → working → outbound hashes. EXIF/GPS и original bytes не выводятся.

**Опасность:** **READ-ONLY**.

## J. OpenAI / provider — красная зона

### Доказать, что production B = Mock

**Что делает:** проверяет config, process и authenticated readiness.

**Где выполнять:** SERVER B для первых двух команд; SERVER A для readiness из раздела F.

**Команда:**

```bash
grep '^AGROPIPE_B_PROVIDER=mock$' /etc/agropipe/server-b/server-b.env
systemctl is-active agropipe-server-b.service
```

**Что должно произойти:** точная строка `AGROPIPE_B_PROVIDER=mock`, unit active;
mTLS readiness также возвращает `provider=mock`.

**Опасность:** **READ-ONLY**.

### Доказать отсутствие OpenAI runtime на A

**Что делает:** проверяет отсутствие SDK и OpenAI-prefixed переменных в bot/dashboard processes.

**Где выполнять:** SERVER A.

**Команда:**

```bash
cd /home/nikita/agropipe
.venv/bin/python -c 'import importlib.util; assert importlib.util.find_spec("openai") is None; print("openai_sdk_absent")'
for unit in agropipe-bot.service agropipe-dashboard.service; do
  pid=$(systemctl show -p MainPID --value "$unit")
  if tr '\0' '\n' < "/proc/$pid/environ" | cut -d= -f1 | grep -Eq '^(OPENAI_|AGROPIPE_B_PROVIDER|AGROPIPE_B_OPENAI_)'; then
    echo "$unit: FORBIDDEN_PROVIDER_ENV_PRESENT"
  else
    echo "$unit: provider_env_absent"
  fi
done
```

**Что должно произойти:** `openai_sdk_absent` и `provider_env_absent` для обоих units.

**Опасность:** **READ-ONLY**; команда выводит только имена совпавших переменных,
никогда значения. Network deny проверяется `verify_egress_policy.py` из раздела F.

### Scoped process active/inactive

**Что делает:** проверяет изолированный unit и listener.

**Где выполнять:** SERVER B.

**Команда:**

```bash
systemctl is-active agropipe-server-b-openai-test.service || true
systemctl is-enabled agropipe-server-b-openai-test.service || true
ss -lntp '( sport = :8444 )'
```

**Что должно произойти:** обычно `inactive`, `disabled`, listener отсутствует.

**Опасность:** **READ-ONLY**.

### Provider-call ledger/evidence

**Что делает:** показывает только counts/status/tokens/model старого R7 ledger.

**Где выполнять:** SERVER B.

**Команда:**

```bash
LEDGER=/var/lib/agropipe-server-b/evals/sol-live-20260913-123322-r7/call_ledger.json
jq '{entries:length,provider_calls:(map(.provider_calls)|add),attempts:(map(.attempts)|add),retries:(map(.retries)|add),status_counts:(group_by(.status)|map({key:.[0].status,value:length})|from_entries),returned_models:(map(.returned_model)|unique),input_tokens:(map(.input_tokens)|add),cached_input_tokens:(map(.cached_input_tokens)|add),output_tokens:(map(.output_tokens)|add)}' "$LEDGER"
```

**Что должно произойти:** historical immutable R7 evidence summary; команда не
создаёт новых calls. Current owner-test DB counts проверяются в разделе SQLite.

**Опасность:** **READ-ONLY**.

### НЕ ЗАПУСКАТЬ БЕЗ ЯВНОЙ АВТОРИЗАЦИИ

Следующие команды существуют, но не являются повседневными:

```bash
# SERVER B: активирует B-only OpenAI process, но сам start ещё не отправляет request
sudo systemctl start agropipe-server-b-openai-test.service

# SERVER A: materialize privacy preview; пишет exact evidence/bundle
cd /home/nikita/agropipe
.venv/bin/python owner_test_e2e.py prepare "$CASE_ID" \
  --operator "$OPERATOR" \
  --config /home/nikita/.config/agropipe-owner-test/owner-test.env

# SERVER A: пишет immutable authorization exact revision+bundle
.venv/bin/python owner_test_e2e.py authorize "$CASE_ID" \
  --operator "$OPERATOR" \
  --config /home/nikita/.config/agropipe-owner-test/owner-test.env \
  --expected-case-revision "$CASE_REVISION" \
  --expected-bundle-sha "$BUNDLE_SHA"

# SERVER A: реальный extraction + reasoning через scoped OpenAI
.venv/bin/python owner_test_e2e.py run "$CASE_ID" \
  --operator "$OPERATOR" \
  --config /home/nikita/.config/agropipe-owner-test/owner-test.env

# SERVER B: обязательное выключение после complete/block
sudo systemctl disable --now agropipe-server-b-openai-test.service
```

**Что должно произойти:** prepare → dashboard privacy review → exact authorize →
один bounded run → committed publication или fail-closed stop; затем scoped unit off.

**Опасность:** start/prepare/authorize/stop — **STATE-CHANGING**; `run` —
**LIVE PROVIDER CALL**. Approval/send PDF после run — отдельная
**DELIVERY ACTION** через dashboard. Нужна явная авторизация владельца для
конкретных case/revision/bundle и отдельная авторизация delivery. Не использовать
historical `2026-09-13_001` повторно.

## K. Deploy

Deploy не равен `git pull`. A — direct Git checkout; B — verified archive,
immutable release directory и atomic `current` symlink. Все команды раздела —
**STATE-CHANGING**. Выполнять только в maintenance window после backup и проверки
in-flight state.

Порядок текущего owner-test release: build/verify archive → prechecks и exact
fast-forward A → transfer/verify/install B → restart default Mock → mTLS
readiness → установка scoped profile без его запуска. Подразделы ниже можно
читать отдельно, но при реальном deploy сохранять этот порядок.

### Подготовить archive/manifest на LOCAL MAC

**Что делает:** собирает tracked-clean exact HEAD и повторно проверяет package.

**Где выполнять:** LOCAL MAC.

**Команда:**

```bash
cd /Users/Ouroboros/AUTOMATIZATION
RELEASE_SHA=$(git rev-parse HEAD)
echo "$RELEASE_SHA"
git status --short
python3 deploy/server-b/release_tool.py build \
  --repository . \
  --output build/server-b-release \
  --expected-commit "$RELEASE_SHA"
python3 deploy/server-b/release_tool.py verify \
  --archive "build/server-b-release/agropipe-server-b-$RELEASE_SHA.tar.gz" \
  --manifest "build/server-b-release/agropipe-server-b-$RELEASE_SHA.manifest.json" \
  --expected-commit "$RELEASE_SHA"
```

**Что должно произойти:** напечатан полный SHA – его вставлять везде, где на B
и A стоит `REPLACE_WITH_FULL_40_CHARACTER_COMMIT_SHA` для этого release; JSON
`ok=true`, exact commit и safe member count. Builder откажется при modified
tracked tree. Гейт CI по этому SHA должен быть зелёным.

**Опасность:** **STATE-CHANGING** — создаёт release files; provider calls нет.

### Transfer на B

**Что делает:** передаёт archive, manifest и exact installer/verifier scripts в
закрытый существующий `/secure-transfer`.

**Где выполнять:** LOCAL MAC.

**Команда:**

```bash
cd /Users/Ouroboros/AUTOMATIZATION
RELEASE_SHA=$(git rev-parse HEAD)
OUTPUT=build/server-b-release
scp \
  "$OUTPUT/agropipe-server-b-$RELEASE_SHA.tar.gz" \
  "$OUTPUT/agropipe-server-b-$RELEASE_SHA.manifest.json" \
  deploy/server-b/release_tool.py \
  deploy/server-b/install_release.sh \
  deploy/server-b/install_openai_test_profile.sh \
  agropipe-b:/secure-transfer/
```

**Что должно произойти:** пять файлов на B; transfer сам по себе ничего не активирует.
`rollback_release.sh` не передаётся и не запускается (временное правило отката,
раздел «Rollback B»). Установщик профиля Anthropic и скрипт его ключа не
передаются: шаги перехода берут их из `/opt/agropipe/server-b/current/deploy/server-b/`
– это копия из архива, сверенного по манифесту, того же commit, что активирован;
копия в `/secure-transfer` манифестом не покрыта.

Сразу после `scp` – сверка `install_release.sh` и `release_tool.py`: они
запускаются из `/secure-transfer`, манифестом не покрыты, а старая копия на B
отличается от новой только содержимым.

LOCAL MAC, в том же checkout на `RELEASE_SHA` (tree clean):

```bash
shasum -a 256 deploy/server-b/install_release.sh deploy/server-b/release_tool.py
```

SERVER B:

```bash
sha256sum /secure-transfer/install_release.sh /secure-transfer/release_tool.py
```

Хеши обоих файлов совпадают построчно. **Не совпало – стоп:** на B лежит не тот
скрипт; повторить `scp` и сверку, до совпадения дальше не идти.

**Опасность:** **STATE-CHANGING** (`scp`); сверка – **READ-ONLY**.

### Verify и install B

**Что делает:** повторно проверяет package на B и выполняет `install_release.sh
--activate`: распаковывает release (если он уже распакован – только проверяет
окружения, не пересобирает), до переключения собирает и проверяет venv
основной службы и каждого установленного owner-test профиля, затем атомарно
обновляет expected SHA, units и `current`, рестартует default Mock и возвращает
включённым тот owner-test профиль, что был включён до активации (или ни одного),
проверив его без provider request. Установка без `--activate` только
распаковывает release и действующую систему не меняет – для обновления она не
используется. Порядок первой установки на чистом хосте –
`docs/server_b_staging/P1_1_PHYSICAL_DEPLOYMENT_RUNBOOK.md`, шаги 5 и 14.

**Где выполнять:** SERVER B.

**Команда:** в первой строке вставить SHA, напечатанный на маке в разделе
«Подготовить archive/manifest на LOCAL MAC».

```bash
RELEASE_SHA=REPLACE_WITH_FULL_40_CHARACTER_COMMIT_SHA
cd /secure-transfer
python3 release_tool.py verify \
  --archive "agropipe-server-b-$RELEASE_SHA.tar.gz" \
  --manifest "agropipe-server-b-$RELEASE_SHA.manifest.json" \
  --expected-commit "$RELEASE_SHA"
sudo ./install_release.sh \
  --archive "/secure-transfer/agropipe-server-b-$RELEASE_SHA.tar.gz" \
  --manifest "/secure-transfer/agropipe-server-b-$RELEASE_SHA.manifest.json" \
  --expected-commit "$RELEASE_SHA" \
  --activate
systemctl is-active agropipe-server-b.service
systemctl is-active agropipe-server-b-openai-test.socket
systemctl is-active agropipe-server-b-openai-test.service || true
readlink -f /opt/agropipe/server-b/current
```

**Что должно произойти:** release под `/opt/agropipe/server-b/releases/$RELEASE_SHA`,
`current` указывает на него, default service active и остаётся `provider=mock`;
если до активации был включён owner-test профиль, его socket active, а
credential-bearing service inactive. Installer заранее выполнил `pip check`
всех окружений, а при ошибке вернул прежние `current`, expected SHA и units
(код `1`). Код `70` – откат не дошёл до конца, ремонт по
`deploy/server-b/README.md`. После этого выполнить mTLS readiness с A и
убедиться в exact release и DB ready.

**Опасность:** **STATE-CHANGING**. `--activate` обязателен для атомарной
release/profile транзакции; внешний post-deploy health всё равно обязателен.

### Повторная проверка scoped profile

**Что делает:** legacy/idempotent repair для уже активного exact release. Новый
штатный deployment выполняет эти шаги внутри `install_release.sh --activate`.

**Где выполнять:** SERVER B, только если этот exact release должен поддерживать
отдельно авторизованный owner-test profile.

**Команда:**

```bash
sudo /opt/agropipe/server-b/current/deploy/server-b/install_openai_test_profile.sh "$RELEASE_SHA"
systemctl is-active agropipe-server-b-openai-test.service || true
systemctl is-active agropipe-server-b-openai-test.socket
```

**Что должно произойти:** installer пишет, что profile installed; service
остаётся inactive, socket active.

**Опасность:** **STATE-CHANGING**, но не **LIVE PROVIDER CALL**.

### Deploy A exact fast-forward candidate

**Что делает:** сохраняет direct-checkout architecture A, передвигает branch
только на exact approved commit, синхронизирует Server A venv и restart services.

**Где выполнять:** SERVER A.

**Команда:** во второй строке вставить SHA, напечатанный на маке в разделе
«Подготовить archive/manifest на LOCAL MAC».

```bash
cd /home/nikita/agropipe
RELEASE_SHA=REPLACE_WITH_FULL_40_CHARACTER_COMMIT_SHA
PREVIOUS_SHA=$(git rev-parse HEAD)
.venv/bin/python webhook_status.py
.venv/bin/python scan_case_state.py cases summary
.venv/bin/python verify_backup.py
git status --short --branch
git fetch origin
git cat-file -e "$RELEASE_SHA^{commit}"
git merge-base --is-ancestor "$PREVIOUS_SHA" "$RELEASE_SHA"
git diff --name-only "$PREVIOUS_SHA" "$RELEASE_SHA" -- geo_cache.json
git merge --ff-only "$RELEASE_SHA"
.venv/bin/python -m pip install -r requirements-server-a.txt
.venv/bin/python -m pip check
sudo systemctl restart agropipe-bot.service
sudo systemctl restart agropipe-dashboard.service
git rev-parse HEAD
curl -fsS http://127.0.0.1:8000/health/release | jq .
systemctl show agropipe-bot.service -p MainPID -p ActiveEnterTimestamp
```

**Что должно произойти:** prechecks green; ancestry command exit 0; diff по
`geo_cache.json` между `PREVIOUS_SHA` и `RELEASE_SHA` пуст; exact SHA установлен;
поле `release` из `/health/release` равно этому exact SHA, `MainPID` новый, а
`ActiveEnterTimestamp` позже deployment; bot/dashboard health green. Runtime-local `geo_cache.json` и untracked public
certificates сохранены и не staged.

**Опасность:** **STATE-CHANGING**. Если ancestry/diff/status/in-flight/backup
precheck не соответствует ожидаемому, остановиться. Не использовать `git add .`,
`git reset --hard` или `git clean`.

### Post-deploy verification

**Что делает:** подтверждает exact identity и health обоих серверов.

**Где выполнять:** LOCAL MAC, с SSH на A/B.

**Команда:** повторить «60-секундную проверку», затем полный regression на LOCAL MAC.

**Что должно произойти:** A HEAD = process-loaded A `/health/release.release` =
B manifest/current = approved release SHA; source hashes из `/health/release`
совпадают с exact release; B default остаётся Mock; scoped unit выключен;
queue/scanner/backup status явно записаны.

**Опасность:** **READ-ONLY**.

### Переход A/B: профиль owner-test с OpenAI на Anthropic

**Что делает:** выкладывает один release на A и B и переводит owner-test с
OpenAI на Anthropic. Автоматический путь владельца на A выключен на всё время
перехода, чтобы кейс, пришедший между выкладкой A и правкой её конфига, не
встал `BLOCKED`.

**Где выполнять:** по шагам – SERVER A, SERVER B, LOCAL MAC.

**Опасность:** **STATE-CHANGING**. Шаг 10 активирует службу профиля без вызова
провайдера. Provider call в этом разделе нет.

#### Шаг 0. SERVER B: снять состояние и сверить с таблицей в начале документа

```bash
systemctl is-enabled agropipe-server-b.service agropipe-server-b-openai-test.socket agropipe-server-b-anthropic-test.socket || true
```

```bash
systemctl is-active agropipe-server-b.service agropipe-server-b-openai-test.socket agropipe-server-b-anthropic-test.socket || true
```

```bash
readlink -f /opt/agropipe/server-b/current
```

```bash
sudo ls -la /var/lib/agropipe/server-b/rollback/ 2>/dev/null || echo "no rollback copies"
```

Сверить с таблицей «Текущее важное состояние» (строки Server B `current`,
default, scoped OpenAI). Расхождение записать до продолжения. Непустой
`/var/lib/agropipe/server-b/rollback/` – стоп: ремонт по
`deploy/server-b/README.md`, код `70`. Архив и манифест текущего release
должны лежать в `/secure-transfer` (временное правило отката).

#### Шаг 1. SERVER A: выключить автоматический путь владельца – до выкладки A

`owner_workflow.load_policy()` читает `AGROPIPE_OWNER_WORKFLOW_ENABLED` один раз
при старте цикла (`owner_workflow.py:388-392`, переменная – `:51-54`; значения
`1/true/yes/on` включают, остальные выключают). Цикл стартует вместе с
`agropipe-bot.service` (`bot.py:233-238`), поэтому переменная задаётся в
drop-in юнита и применяется перезапуском бота. Выключенный цикл сразу
завершается, и `/health/workflow` отвечает `503` (`bot.py:273-281`).

```bash
sudo install -d -m 0755 /etc/systemd/system/agropipe-bot.service.d
```

```bash
printf '[Service]\nEnvironment=AGROPIPE_OWNER_WORKFLOW_ENABLED=0\n' | sudo tee /etc/systemd/system/agropipe-bot.service.d/owner-workflow-off.conf >/dev/null
```

```bash
sudo systemctl daemon-reload
```

```bash
sudo systemctl restart agropipe-bot.service
```

Проверить:

```bash
systemctl show agropipe-bot.service -p Environment
```

```bash
curl -sS -o /dev/null -w '%{http_code}\n' http://127.0.0.1:8000/health/workflow
```

```bash
curl -sS http://127.0.0.1:8000/health/workflow
```

Ожидается `AGROPIPE_OWNER_WORKFLOW_ENABLED=0` в Environment, код `503` и
`{"status":"not_ready","owner_workflow":"stopped"}`. Приём кейсов ботом при
этом работает. Кейс владельца, пришедший, пока путь выключен, будет обработан
после шага 11 – уже через Anthropic.

#### Шаг 2. LOCAL MAC: собрать и передать release

Раздел «Подготовить archive/manifest на LOCAL MAC», затем «Transfer на B» со
сверкой sha256. Напечатанный на маке SHA – `RELEASE_SHA` шагов 4 и 5. Гейт CI
по этому SHA должен быть зелёным.

#### Шаг 3. SERVER B: выключить профиль OpenAI – до активации

Сначала – есть ли на B файл юнита службы OpenAI:

```bash
systemctl is-enabled agropipe-server-b-openai-test.service || true
```

`static` – ожидаемо: у юнита службы нет секции `[Install]`, его запускает сокет.
Вторая команда ниже напечатает предупреждение systemd «The unit files have no
installation config…» – это не ошибка, выключать у такого юнита нечего. Шагу 8
`static` не мешает: установщик Anthropic проверяет у службы OpenAI только
`is-active`, у сокета – `is-active || is-enabled`. `not-found` – не стоп: файла
службы нет, останавливать нечего, вторая команда ниже выйдет с кодом `1` («Unit
file … does not exist»), это ожидаемо.

```bash
sudo systemctl disable --now agropipe-server-b-openai-test.socket
```

```bash
sudo systemctl disable --now agropipe-server-b-openai-test.service
```

```bash
systemctl is-enabled agropipe-server-b-openai-test.socket agropipe-server-b-anthropic-test.socket || true
```

Оба `disabled` или `not-found` (сокета Anthropic до шага 8 может не быть).

#### Шаг 4. SERVER B: активировать release

Вставить SHA, напечатанный на маке в разделе «Подготовить archive/manifest на
LOCAL MAC».

```bash
RELEASE_SHA=REPLACE_WITH_FULL_40_CHARACTER_COMMIT_SHA
```

```bash
cd /secure-transfer
```

```bash
sudo ./install_release.sh --archive "/secure-transfer/agropipe-server-b-$RELEASE_SHA.tar.gz" --manifest "/secure-transfer/agropipe-server-b-$RELEASE_SHA.manifest.json" --expected-commit "$RELEASE_SHA" --activate
```

Ожидается строка `до активации: ни одного` и `Installed and activated Server B
release <sha>`. Другая строка «до активации» – стоп, вернуться к шагу 3. Код
`1` – хост на прежнем release; код `70` – ремонт по `deploy/server-b/README.md`.

```bash
readlink -f /opt/agropipe/server-b/current
```

```bash
systemctl is-active agropipe-server-b.service
```

#### Шаг 5. SERVER A: выкладка на тот же SHA

Раздел «Deploy A exact fast-forward candidate» целиком. После него проверить,
что автоматический путь всё ещё выключен (drop-in из шага 1 переживает
перезапуск):

```bash
curl -sS -o /dev/null -w '%{http_code}\n' http://127.0.0.1:8000/health/workflow
```

Ожидается `503`.

#### Шаг 6. SERVER B: ключ Anthropic, интерактивно

```bash
sudo /opt/agropipe/server-b/current/deploy/server-b/provision_anthropic_eval_key.sh
```

#### Шаг 7. SERVER B: env профиля Anthropic

Владелец и права выведены из проверок, а не выбраны:

* служба профиля работает как `User=agropipe-b`, `Group=agropipe-b`
  (`deploy/server-b/agropipe-server-b-anthropic-test.service:9-10`);
* `check-config` проверяет файл как секрет (`server_boundary/b_service.py:696`
  -> `_validate_secret_file`, `:602-613`): обычный файл, не ссылка
  (`:590-599`); владелец – root или сама служба (`:585-587`); нет прав на
  запись группе и никаких прав остальным (`mode & 0o027`, `:608`); если группе
  разрешено чтение, группа должна быть группой службы (`:610`); служба должна
  его прочитать (`:612`). Служба не root и не владелец, значит читает через
  группу: `root:agropipe-b 0640`;
* установщик профиля требует обычный файл, не ссылку
  (`deploy/server-b/install_anthropic_test_profile.sh:58-64`) и при записи SHA
  сохраняет владельца и права файла (`:90-122`).

```bash
sudo install -o root -g agropipe-b -m 0640 "/opt/agropipe/server-b/releases/$RELEASE_SHA/deploy/server-b/anthropic-test.env.example" /etc/agropipe/server-b/anthropic-test.env
```

Руками ничего не заполняется: `AGROPIPE_B_EXPECTED_RELEASE_SHA` остаётся
заглушкой из примера – её пишет установщик на шаге 8; модель, потолки, усилие,
таймауты `900/915`, адрес `10.77.0.2:8444`, файл HMAC и пути TLS берутся из
примера. Сверить общие с профилем OpenAI значения – они должны совпасть
построчно:

```bash
sudo grep -hE '^AGROPIPE_B_(HOST|PORT|HMAC_FILE|TLS_[A-Z_]+|RELEASE_MANIFEST)=' /etc/agropipe/server-b/openai-test.env /etc/agropipe/server-b/anthropic-test.env
```

Расхождение – стоп: пример и работающий профиль OpenAI разошлись.

#### Шаг 8. SERVER B: установщик профиля Anthropic

**Сознательное исключение до решения части 2б `TASK_owner_test_path.md`:**
установщик собирает `.venv-anthropic` внутри текущего release
(`install_anthropic_test_profile.sh:75-81`), хотя `install_release.sh`
распакованный release на месте не пересобирает. На шаге 4 env Anthropic ещё не
было, поэтому окружение Anthropic может собрать только установщик.

```bash
sudo /opt/agropipe/server-b/current/deploy/server-b/install_anthropic_test_profile.sh "$RELEASE_SHA"
```

```bash
systemctl is-active agropipe-server-b-anthropic-test.socket
```

```bash
systemctl is-active agropipe-server-b-anthropic-test.service || true
```

Ожидается: сокет `active`, служба `inactive`.

#### Шаг 9. SERVER A: конфиг owner-test

Добавить строки, которых ещё нет, из `deploy/server-a/owner-test.env.example`
того же release и выставить значения Anthropic:
`AGROPIPE_OWNER_TEST_EXPECTED_RELEASE=<RELEASE_SHA>`,
`AGROPIPE_OWNER_TEST_EXPECTED_PROVIDER=anthropic`,
`AGROPIPE_OWNER_TEST_EXPECTED_MODEL=claude-opus-5`,
`AGROPIPE_OWNER_TEST_EXECUTION_PROFILE=owner-test-anthropic`,
`AGROPIPE_OWNER_TEST_EXPECTED_REASONING_EFFORT=high`,
`AGROPIPE_OWNER_TEST_EXPECTED_STORE=none`.

```bash
nano /home/nikita/.config/agropipe-owner-test/owner-test.env
```

```bash
stat -c '%a %U' /home/nikita/.config/agropipe-owner-test/owner-test.env
```

Права `600`, владелец `nikita`: иначе A откажет на загрузке конфига.

#### Шаг 10. SERVER A: готовность B по маршруту owner-test

Запрос активирует службу профиля Anthropic через сокет (provider call нет);
служба сама остановится после простоя (`AGROPIPE_B_IDLE_SHUTDOWN_SECONDS=120`).

```bash
curl --fail --silent --show-error --resolve server-b.staging.internal:8444:10.77.0.2 --cacert /home/nikita/.config/agropipe-p1-1/tls/server-ca.crt --cert /home/nikita/.config/agropipe-p1-1/tls/a-client.crt --key /home/nikita/.config/agropipe-p1-1/tls/a-client.key https://server-b.staging.internal:8444/health/ready
```

Ожидается: `provider` `anthropic`, `model` `claude-opus-5`, `execution_profile`
`owner-test-anthropic`, `reasoning_effort` `high`, `store` `null`,
`provider_timeout_seconds` `900`, `execution_timeout_seconds` `915`, `release`
– `RELEASE_SHA`.

#### Шаг 11. SERVER A: включить автоматический путь владельца и проверить

```bash
sudo rm /etc/systemd/system/agropipe-bot.service.d/owner-workflow-off.conf
```

```bash
sudo systemctl daemon-reload
```

```bash
sudo systemctl restart agropipe-bot.service
```

```bash
systemctl show agropipe-bot.service -p Environment
```

```bash
curl -sS -o /dev/null -w '%{http_code}\n' http://127.0.0.1:8000/health/workflow
```

```bash
curl -sS http://127.0.0.1:8000/health/workflow
```

Ожидается: `AGROPIPE_OWNER_WORKFLOW_ENABLED` в Environment нет, код `200` и
`{"status":"ready","owner_workflow":"running"}`. `enabled: true` в
`bot_config.yaml` при этом должен остаться как есть.

#### Повтор перехода на новом release после остановки на шаге 8

**Когда:** шаги 1–7 выполнены на одном release, шаг 8 остановился, и починка
пришла новым release. Так было 17.09: установщик Anthropic принимал `static`
службы OpenAI за включённую (`AUDIT.md`, «Закрыто»).

**Что не повторяется:** шаг 1 (путь владельца уже выключен), шаг 3 (OpenAI уже
выключен), шаг 6 (ключ Anthropic на месте), шаг 7 (`anthropic-test.env` на
месте, SHA в нём пишет активация). Шаг 0 не повторяется, но состояние перед
шагом 4 сверить:

```bash
curl -sS -o /dev/null -w '%{http_code}\n' http://127.0.0.1:8000/health/workflow
```

На SERVER A, ожидается `503`.

```bash
systemctl is-enabled agropipe-server-b-openai-test.socket agropipe-server-b-anthropic-test.socket || true
```

```bash
systemctl is-active agropipe-server-b-openai-test.socket agropipe-server-b-anthropic-test.socket || true
```

На SERVER B, ожидается `disabled` и `not-found`, затем `inactive` и `inactive`.
Сокет Anthropic `enabled` или `active` – стоп: шаг 8 прошлого release дошёл
дальше проверки, разбирать до повтора.

**Порядок:** шаг 2 → шаг 4 → шаг 5 → шаги 8, 9, 10, 11, каждый с SHA, напечатанным
на маке в шаге 2 этого повтора.

Отличия от первого прохода:

* **Шаг 4.** `anthropic-test.env` уже есть, поэтому профиль Anthropic для
  активации установлен: она соберёт `.venv-anthropic` вместе с `.venv-openai`,
  запишет новый SHA в `anthropic-test.env` и поставит юниты Anthropic, сокет не
  включит. Строка по-прежнему `до активации: ни одного`.
* **Шаг 5.** Fast-forward идёт с release первого прохода; `PREVIOUS_SHA` – он.
* **Шаг 8.** `.venv-anthropic` уже собран активацией: установщик не создаёт его
  заново (`install_anthropic_test_profile.sh:75-77`), а доустанавливает пакеты
  по тем же пинам и повторяет `pip check` (`:78-80`), что без изменений проходит.
  SHA в `anthropic-test.env` записывается тот же.
* **Шаг 9.** Выполняется впервые, `AGROPIPE_OWNER_TEST_EXPECTED_RELEASE` –
  новый SHA.

#### Повтор выкладки при включённом Anthropic

**Когда:** переход уже завершён (профиль Anthropic включён, путь владельца
работает), и A и B переводятся на новый release без смены провайдера.

**Порядок:** шаг 1 → шаг 2 → шаг 4 → шаг 5 → шаг 9 → шаг 10 → шаг 11, каждый с
SHA, напечатанным на маке в шаге 2 этого повтора. Шаги 3, 6, 7 и 8 не
выполняются: OpenAI уже выключен, ключ и `anthropic-test.env` на месте, профиль
Anthropic включает обратно сама активация.

Отличия от перехода:

* **Шаг 4.** Сокет Anthropic включён, поэтому ожидается строка
  `до активации: anthropic`, затем `Owner-test profile anthropic re-enabled for
  <sha>.` и `Installed and activated Server B release <sha>`. Активация сама
  запускает службу профиля один раз для `check-config` на новом SHA и
  возвращает её в простой. Строка `до активации: ни одного` – стоп: сокет
  Anthropic выключился без ведома оператора. Проверить после активации:

  ```bash
  systemctl is-active agropipe-server-b-anthropic-test.socket
  ```

  ```bash
  systemctl is-active agropipe-server-b-anthropic-test.service || true
  ```

  Ожидается `active`, затем `inactive`.
* **Шаг 5.** `PREVIOUS_SHA` – release, на котором стояли A и B.
* **Шаг 9.** Провайдер, модель, профиль, усилие и `store` остаются. Всегда
  меняется `AGROPIPE_OWNER_TEST_EXPECTED_RELEASE` – новый SHA.
* **Числа цепочки таймаутов**, если релиз их меняет (сверить
  `deploy/server-a/owner-test.env.example` и
  `deploy/server-b/*-test.env.example` этого релиза с настоящими env). Сами
  файлы не обновляются ничем – это ручной шаг оператора, на обеих сторонах в
  одну выкладку: A сверяет порядок звеньев по готовности B и при
  рассогласовании останавливает кейс до вызова провайдера.
  - **На B – сразу после шага 4**, чтобы не пересечься с установщиком: он
    переписывает в тех же файлах строку `AGROPIPE_B_EXPECTED_RELEASE_SHA`.
    Меняются `AGROPIPE_B_PROVIDER_TIMEOUT` и `AGROPIPE_B_EXECUTION_TIMEOUT` в
    `/etc/agropipe/server-b/anthropic-test.env` и `openai-test.env` (резервный
    профиль держим согласованным). Основную службу (`server-b.env`) не трогать.
    После правки – `sudo systemctl stop agropipe-server-b-<профиль>-test.service`,
    сокет остаётся включённым и поднимет службу с новыми числами. Права и
    владельца файлов сверить до и после: `640 root agropipe-b`.
  - **На A – вместе с шагом 9**: `AGROPIPE_OWNER_TEST_TIMEOUT_EXTRACTION`,
    `_TIMEOUT_REASONING`, `_RESPONSE_TIMEOUT`, `_JOB_TTL` в
    `~/.config/agropipe-owner-test/owner-test.env`. Перезапуск для них не нужен:
    конфиг owner-test читается заново на каждом кейсе.
  - Проверка – шаг 10: `provider_timeout_seconds` и `execution_timeout_seconds`
    в готовности B равны новым числам. Старые числа там – служба читает старый
    env, вернуться к правке на B.
* **Шаг 10.** `release` – новый SHA, остальные поля как при переходе.

Кейсы в `BLOCKED` выкладка не трогает и не повторяет.

## L. Rollback

Rollback не выполнять вслепую при ingress `processing`, B `accepted/running`,
A `SENDING`/`STUCK`, активном owner-test run или без свежего проверенного backup.

### Увидеть previous releases B

**Что делает:** показывает installed SHA directories и current target.

**Где выполнять:** SERVER B.

**Команда:**

```bash
readlink -f /opt/agropipe/server-b/current
find /opt/agropipe/server-b/releases -mindepth 1 -maxdepth 1 -type d -printf '%T@ %f\n' | sort -nr
sqlite3 -readonly /var/lib/agropipe-server-b/jobs.sqlite3 \
  'PRAGMA query_only=ON; SELECT state, COUNT(*) FROM jobs GROUP BY state ORDER BY state;'
```

**Что должно произойти:** current и список exact SHA; до rollback нет
`accepted`/`running` или для них существует отдельный reconciliation plan.

**Опасность:** **READ-ONLY**.

### Rollback B

**Временное правило до реализации части 2в `TASK_owner_test_path.md`:**
`rollback_release.sh` не запускать – он переключает `current`, не возвращая
`AGROPIPE_B_EXPECTED_RELEASE_SHA`, и основная служба не стартует. Откат –
`install_release.sh --activate` на прежний SHA с архивом и манифестом прежнего
release. Архивы и манифесты последних двух release в `/secure-transfer` не
удалять. Тот же порядок – `deploy/server-b/README.md`, «Rollback: temporary
rule», и шаг 24 `docs/server_b_staging/P1_1_PHYSICAL_DEPLOYMENT_RUNBOOK.md`.

**Что делает:** активирует прежний release той же транзакцией, что и обновление:
expected SHA, units, `current`, основная служба и прежний owner-test профиль;
при сбое – полный откат обратно (код `1`) или код `70`.

**Где выполнять:** SERVER B.

**Команда:**

```bash
PREVIOUS_SHA=REPLACE_WITH_PREVIOUS_FULL_40_CHARACTER_COMMIT_SHA
```

Включённые owner-test сокеты и сокеты, которые есть в прежнем release:

```bash
systemctl list-unit-files 'agropipe-server-b-*-test.socket' --state=enabled
```

```bash
ls "/opt/agropipe/server-b/releases/$PREVIOUS_SHA/deploy/server-b/"
```

Если включённого сокета нет в прежнем release – выключить его до отката (имя
профиля из вывода выше); активация сама ничего не выключает:

```bash
sudo systemctl disable --now agropipe-server-b-REPLACE_WITH_PROFILE-test.socket
```

```bash
cd /secure-transfer
```

```bash
sudo ./install_release.sh --archive "/secure-transfer/agropipe-server-b-$PREVIOUS_SHA.tar.gz" --manifest "/secure-transfer/agropipe-server-b-$PREVIOUS_SHA.manifest.json" --expected-commit "$PREVIOUS_SHA" --activate
```

```bash
readlink -f /opt/agropipe/server-b/current
```

```bash
sudo grep '^AGROPIPE_B_EXPECTED_RELEASE_SHA=' /etc/agropipe/server-b/server-b.env
```

```bash
systemctl is-active agropipe-server-b.service
```

**Что должно произойти:** `current` и SHA в env – прежний release, служба
активна; повторить mTLS readiness/reconciliation. Код `1` – откат не
состоялся, хост на текущем release; код `70` – ремонт по
`deploy/server-b/README.md`. Схему БД активация до изменений пока не сверяет:
если прежний release не читает текущую схему, служба не стартует и активация
откатится с кодом `1`.

**Опасность:** **STATE-CHANGING**. DB не откатывается и не очищается.

### Rollback A

**Что делает:** возвращает direct checkout к exact known-good commit без удаления case evidence.

**Где выполнять:** SERVER A в maintenance window.

**Команда:**

```bash
cd /home/nikita/agropipe
PREVIOUS_SHA=REPLACE_WITH_PREVIOUS_FULL_40_CHARACTER_COMMIT_SHA
.venv/bin/python webhook_status.py
.venv/bin/python scan_case_state.py cases summary
.venv/bin/python backup_cases.py
.venv/bin/python verify_backup.py
git status --short --branch
git cat-file -e "$PREVIOUS_SHA^{commit}"
git switch --detach "$PREVIOUS_SHA"
.venv/bin/python -m pip install -r requirements-server-a.txt
.venv/bin/python -m pip check
sudo systemctl restart agropipe-bot.service
sudo systemctl restart agropipe-dashboard.service
```

**Что должно произойти:** exact previous commit работает; loopback/public health
и state scanner green. Возврат вперёд — `git switch main`, exact approved commit,
dependency sync и повторный restart/health.

**Опасность:** backup и checkout/restart — **STATE-CHANGING**. Не удалять
append-only approval/delivery/privacy evidence и runtime-local files.

## M. Logs — шпаргалка

| Что | Где | Точная команда | Метка |
|---|---|---|---|
| Bot recent | A | `journalctl -u agropipe-bot.service -n 100 --no-pager` | **READ-ONLY** |
| Bot follow | A | `journalctl -fu agropipe-bot.service` | **READ-ONLY** |
| Dashboard | A | `journalctl -u agropipe-dashboard.service -n 100 --no-pager` | **READ-ONLY** |
| Server B default | B | `journalctl -u agropipe-server-b.service -n 100 --no-pager` | **READ-ONLY** |
| Server B scoped | B | `journalctl -u agropipe-server-b-openai-test.service -n 100 --no-pager` | **READ-ONLY** |
| Nginx | A | `journalctl -u nginx.service -n 100 --no-pager` | **READ-ONLY** |
| WireGuard A/B | A/B | `journalctl -u wg-quick@wg0.service -n 100 --no-pager` | **READ-ONLY** |
| E2E case | A | `/home/nikita/agropipe/.venv/bin/python /home/nikita/agropipe/owner_test_e2e.py status "$CASE_ID"` | **READ-ONLY** |
| Privacy | dashboard | `/privacy`; CLI safe metadata в разделе I | **READ-ONLY** |
| Delivery | dashboard | case → Delivery history и Audit | **READ-ONLY** |
| Local backup | Mac | `tail -n 50 ~/Library/Logs/agropipe-backup.log` | **READ-ONLY** |
| Off-host backup | Mac | `tail -n 50 ~/Library/Logs/agropipe-offhost-backup.log` | **READ-ONLY** |

У delivery нет отдельного безопасного universal CLI log. Canonical evidence —
validated marker/history files и dashboard audit. Historical `webhook.log` не
читать как обычный log: он может содержать raw client content.

## N. SQLite / databases

**Не редактировать production SQLite вручную.** Не выполнять `UPDATE`, `DELETE`,
`INSERT`, `VACUUM`, `.restore` или schema changes. Не копировать только main DB
при активном WAL writer.

### Server A ingress — штатный status

**Что делает:** выводит безопасные queue counters и SQLite settings.

**Где выполнять:** SERVER A.

**Команда:**

```bash
cd /home/nikita/agropipe
.venv/bin/python webhook_status.py
```

**Что должно произойти:** state counts, metrics, WAL, synchronous 2, schema 2.

**Опасность:** **READ-ONLY**.

На Server A `sqlite3` CLI сейчас не установлен. Для `.tables`/`quick_check`
использовать Python stdlib в гарантированном URI read-only mode:

```bash
cd /home/nikita/agropipe
.venv/bin/python - <<'PY'
import sqlite3
from pathlib import Path
p = Path('.state/webhook_ingress.sqlite3').resolve()
db = sqlite3.connect(f'file:{p}?mode=ro', uri=True)
print('tables=' + ','.join(row[0] for row in db.execute(
    "SELECT name FROM sqlite_master WHERE type='table' ORDER BY name")))
print('quick_check=' + db.execute('PRAGMA quick_check').fetchone()[0])
for state, count in db.execute(
    'SELECT state, COUNT(*) FROM ingress_events GROUP BY state ORDER BY state'):
    print(f'{state}={count}')
print('conflicts=' + str(db.execute(
    'SELECT COUNT(*) FROM ingress_conflicts').fetchone()[0]))
PY
```

**Что должно произойти:** список таблиц, `quick_check=ok`, только counts.

**Опасность:** **READ-ONLY**; payload/event identifiers не выбираются.

### Server B default SQLite

**Что делает:** проверяет tables/integrity/mode/schema и агрегаты jobs/attempts.

**Где выполнять:** SERVER B.

**Команда:**

```bash
sqlite3 -readonly /var/lib/agropipe-server-b/jobs.sqlite3 <<'SQL'
.tables
PRAGMA query_only=ON;
PRAGMA quick_check;
PRAGMA journal_mode;
PRAGMA synchronous;
PRAGMA user_version;
SELECT state, COUNT(*) FROM jobs GROUP BY state ORDER BY state;
SELECT state, COUNT(*) FROM attempts GROUP BY state ORDER BY state;
SELECT COUNT(*) AS tombstones FROM job_tombstones;
SELECT COUNT(*) AS nonces FROM envelope_nonces;
SQL
```

**Что должно произойти:** tables `jobs`, `attempts`, `job_tombstones`,
`envelope_nonces`; `ok`, `wal`, `2`, schema `1`, затем state counts.

**Опасность:** **READ-ONLY**. Никогда не выбирать `signed_result`.

### Server B scoped SQLite

**Что делает:** доказывает, были ли owner-test jobs/provider attempts.

**Где выполнять:** SERVER B.

**Команда:**

```bash
sqlite3 -readonly /var/lib/agropipe-server-b-openai-test/jobs.sqlite3 \
  'PRAGMA query_only=ON; PRAGMA quick_check; SELECT COUNT(*) AS jobs FROM jobs; SELECT COUNT(*) AS attempts FROM attempts; SELECT COUNT(*) AS nonces FROM envelope_nonces; SELECT COUNT(*) AS tombstones FROM job_tombstones;'
```

**Что должно произойти:** `ok`; после первой blocked physical attempt все четыре counts были 0.

**Опасность:** **READ-ONLY**.

## O. Backups

### Проверить Server A local backup

**Что делает:** показывает newest snapshot и полностью проверяет его восстановимость в temp.

**Где выполнять:** SERVER A.

**Команда:**

```bash
find /home/nikita/backups/agropipe_cases -maxdepth 1 -type f -name 'cases_*.tar.gz' -printf '%T@ %f\n' | sort -nr | head -1
cd /home/nikita/agropipe
.venv/bin/python verify_backup.py
crontab -l
```

**Что должно произойти:** newest snapshot, `OK: ... восстанавливается корректно`,
hourly cron с `backup_cases.py`.

**Опасность:** **READ-ONLY**; verifier пишет только temp files и удаляет их.

### Запустить Server A local backup

**Что делает:** создаёт snapshot+manifest и применяет retention.

**Где выполнять:** SERVER A.

**Команда:**

```bash
cd /home/nikita/agropipe
.venv/bin/python backup_cases.py
```

**Что должно произойти:** `backup_ok`; новый archive под
`/home/nikita/backups/agropipe_cases/`.

**Опасность:** **STATE-CHANGING** для backup destination; case state не меняет.

### Проверить Mac local и rsync backup destinations

**Что делает:** проверяет последний snapshot каждого назначения по manifest.

**Где выполнять:** LOCAL MAC.

**Команда:**

```bash
cd /Users/Ouroboros/AUTOMATIZATION
.venv/bin/python verify_backup.py --name local
.venv/bin/python verify_backup.py --name server
launchctl print gui/$(id -u)/com.agropipe.backup | grep -E 'state =|last exit code =|runs ='
tail -n 30 ~/Library/Logs/agropipe-backup.log
```

**Что должно произойти:** оба destinations `OK`; LaunchAgent last exit 0;
log содержит `backup_ok destination=local/server`.

**Опасность:** **READ-ONLY** для backup data; server verification делает rsync
pull во временный каталог.

### Проверить off-host freshness / последний successful run

**Что делает:** показывает только status envelope, last verified ID/time и error code.

**Где выполнять:** LOCAL MAC.

**Команда:**

```bash
jq '{last_attempt_at,last_attempt_result,last_error_code,last_verified:{backup_id:.last_verified.backup_id,created_at:.last_verified.created_at,verified_at:.last_verified.verified_at,destination_class:.last_verified.destination_class,server_commit:.last_verified.server_commit,file_count:.last_verified.file_count}}' \
  ~/.local/state/agropipe/offhost_backup_status.json
launchctl print gui/$(id -u)/com.agropipe.offhost-backup | grep -E 'state =|last exit code =|runs ='
tail -n 30 ~/Library/Logs/agropipe-offhost-backup.log
```

**Что должно произойти:** если `last_attempt_result=success` и `verified_at` не
старше 26 h — fresh. Сейчас last attempt failure `remote_create_failed`, last
verified 2026-09-08, LaunchAgent last exit 1: off-host backup stale/unsafe.

**Опасность:** **READ-ONLY**.

### Запустить полный off-host backup

**Что делает:** Mac запускает remote create на A, тянет ciphertext, проверяет
decryptability/manifest/SQLite/audit/scanner и синхронизирует status обратно на A.

**Где выполнять:** LOCAL MAC.

**Команда:**

```bash
cd /Users/Ouroboros/AUTOMATIZATION
.venv/bin/python offhost_backup_pull.py
```

**Что должно произойти:** machine-readable `status=success` и новый encrypted
object+receipt в `/Users/Ouroboros/agropipe_backup/server_a_offhost/`. При dirty
tracked A checkout операция fail closed; текущий `M geo_cache.json` необходимо
разобрать по отдельному maintenance plan, а не обходить guard.

**Опасность:** **STATE-CHANGING** для backup spool/destination/status; production
case state не меняет. Не считать failure новым verified backup.

Восстановление не помещено в повседневные команды. Использовать только
`docs/offhost_backup/RESTORE.md` и `docs/offhost_backup/DISASTER_RECOVERY.md`.

## P. Quick command index

| Хочу | Где | Команда | Метка |
|---|---|---|---|
| Проверить local Git | Mac | `cd /Users/Ouroboros/AUTOMATIZATION && git status --short --branch && git rev-parse HEAD` | READ-ONLY |
| Обновить remote refs | Mac/A | `git fetch --prune origin` | STATE-CHANGING |
| Ahead/behind | Mac/A | `git rev-list --left-right --count HEAD...origin/main` | READ-ONLY |
| Последние commits | Mac/A | `git log -10 --oneline --decorate` | READ-ONLY |
| Проверить bot | A | `systemctl is-active agropipe-bot.service` | READ-ONLY |
| Смотреть bot log | A | `journalctl -fu agropipe-bot.service` | READ-ONLY |
| Проверить dashboard | A | `systemctl is-active agropipe-dashboard.service` | READ-ONLY |
| Открыть dashboard | Mac | `ssh -N -o ExitOnForwardFailure=yes -L 127.0.0.1:18080:127.0.0.1:8080 agropipe` | READ-ONLY |
| Проверить nginx | A | `systemctl is-active nginx.service` | READ-ONLY |
| Проверить WireGuard | A/B | `sudo wg show` | READ-ONLY |
| Проверить B default | B | `systemctl is-active agropipe-server-b.service` | READ-ONLY |
| Проверить provider B | B | `grep '^AGROPIPE_B_PROVIDER=' /etc/agropipe/server-b/server-b.env` | READ-ONLY |
| Проверить scoped OpenAI | B | `systemctl is-active agropipe-server-b-openai-test.service || true` | READ-ONLY |
| Проверить B ports | B | `ss -lntp '( sport = :8443 or sport = :8444 )'` | READ-ONLY |
| A→B readiness | A | `curl -fsS --resolve server-b.staging.internal:8443:10.77.0.2 --cacert /home/nikita/.config/agropipe-p1-1/tls/server-ca.crt --cert /home/nikita/.config/agropipe-p1-1/tls/a-client.crt --key /home/nikita/.config/agropipe-p1-1/tls/a-client.key https://server-b.staging.internal:8443/health/ready` | READ-ONLY |
| Проверить queue | A | `cd /home/nikita/agropipe && .venv/bin/python webhook_status.py` | READ-ONLY |
| Проверить cases | A | `cd /home/nikita/agropipe && .venv/bin/python scan_case_state.py cases summary` | READ-ONLY |
| Найти case | A | `find /home/nikita/agropipe/cases -mindepth 1 -maxdepth 1 -type d -name "$CASE_ID" -print` | READ-ONLY |
| Status owner-test case | A | `/home/nikita/agropipe/.venv/bin/python /home/nikita/agropipe/owner_test_e2e.py status "$CASE_ID"` | READ-ONLY |
| Проверить publication | A | `jq '{revision,committed_at,artifacts}' "$CASE_DIR/publication.json"` | READ-ONLY |
| Проверить approval | A | `test -f "$CASE_DIR/APPROVED" && echo PRESENT || echo ABSENT` | READ-ONLY |
| Проверить delivery | A | `for m in SEND_REQUESTED SENDING SENT STUCK; do test -f "$CASE_DIR/$m" && echo "$m=PRESENT" || echo "$m=ABSENT"; done` | READ-ONLY |
| Privacy metadata | A | `find "$CASE_DIR/privacy_redactions" -maxdepth 1 -type f -name 'redaction_*.json' -print` | READ-ONLY |
| Проверить EXIF | A | `/home/nikita/agropipe/.venv/bin/python /home/nikita/agropipe/CHECK_photo_exif.py "$CASE_DIR"` | READ-ONLY |
| Запустить regression | Mac | `cd /Users/Ouroboros/AUTOMATIZATION && ./scripts/test.sh all -q` | READ-ONLY для production |
| Проверить local backup | A | `cd /home/nikita/agropipe && .venv/bin/python verify_backup.py` | READ-ONLY |
| Проверить Mac backup | Mac | `cd /Users/Ouroboros/AUTOMATIZATION && .venv/bin/python verify_backup.py --name local` | READ-ONLY |
| Проверить off-host status | Mac | `jq '{last_attempt_at,last_attempt_result,last_error_code}' ~/.local/state/agropipe/offhost_backup_status.json` | READ-ONLY |

## Проверка и известные противоречия

При составлении использованы:

- `PROJECT_HANDOFF.md` как status authority;
- `scripts/test.sh`, `scan_case_state.py`, `webhook_status.py`,
  `owner_test_e2e.py`, backup scripts и их `--help`;
- systemd units под `deploy/` и фактически установленные units A/B;
- `deploy/server-b/release_tool.py`, `install_release.sh`,
  `install_openai_test_profile.sh`, `rollback_release.sh`;
- `docs/server_b_staging/P1_1_PHYSICAL_DEPLOYMENT_RUNBOOK.md`,
  `docs/server_boundary/*`, `docs/dashboard_v2/*`, `docs/offhost_backup/*` и
  актуальные P1.2B decision/deployment документы;
- live read-only SSH checks A/B 2026-09-13.

Фактически проверены без mutation: Git status/SHA/ahead-behind, A/B paths и
current symlink, unit active/enabled state, installed unit names, listeners,
A local/public health, dashboard 303 auth redirect, A→B mTLS readiness,
B provider value, B WireGuard state, journals, ingress/scanner status,
owner-test status, safe publication/approval projections, A/B SQLite
quick-check/state counts, Server A local backup verify и LOCAL MAC local backup
verify. Команды mutation проверены по exact scripts/unit files, но не запускались
ради документа.

Не удалось завершить в ограниченное время ручную LOCAL MAC проверку rsync
destination `verify_backup.py --name server`; текущий hourly backup log отдельно
показывает успешные `local`/`server` runs. A `sudo wg show`, `sudo nginx -t`,
egress verifier, service restart/start/stop, deploy, rollback, backup create,
OpenAI process start/E2E и delivery не выполнялись, поскольку это требует sudo,
меняет state или создаёт внешний эффект.

Устаревшие или противоречивые инструкции существуют:

- `RUNBOOK.md`, `PROJECT_CONTEXT.md` и `CLAUDE.md` местами ещё утверждают, что
  physical Server B отсутствует; фактически B развёрнут;
- `RUNBOOK.md` содержит старую status-фразу про отсутствие real provider;
  scoped OpenAI profile теперь существует, но по умолчанию выключен;
- `docs/dashboard_v2/DEPLOYMENT.md` использует простой `git pull`; для current
  exact-release deployment применять раздел K этого runbook;
- старые audit/archive документы описывают исторические paths/state и не являются
  authority после `PROJECT_HANDOFF.md`.

Exact Git SHA последней версии этого документа получать командой:

```bash
git log -1 --format=%H -- docs/OPERATOR_CLI_RUNBOOK.md
```
