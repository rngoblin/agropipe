# P1.1 physical Server B deployment runbook

Дата подготовки: 08.09.2026.

## Назначение и граница

Этот runbook разворачивает отдельный Server B на Ubuntu 24.04 только с
`MockLLMProvider`. Он не переключает production Server A, не подключает OpenAI
или Anthropic и не передаёт реальные клиентские материалы.

Server B является зарубежным execution plane. Он не получает local case ID,
MAX identity, координаты, пути Server A или полномочия доставки. Его durable
SQLite содержит только opaque job state, signed sanitized result и данные для
idempotency/reconciliation.

## Assumptions и входы оператора

До начала должны быть известны:

* SSH alias или IP новой staging VM;
* sudo-доступ и резервная консоль провайдера;
* Ubuntu Server 24.04 LTS;
* provider, region, VPS ID и подтверждённая юрисдикция;
* private route: WireGuard `10.77.0.1/32` на A и `10.77.0.2/32` на B либо
  эквивалентная provider private network;
* public или private Server A peer IP для firewall;
* TLS identity B, например `server-b.staging.internal`;
* полный ожидаемый Git commit SHA;
* чистый tracked tree этого commit.

Секретов в repository нет. Все команды ниже используют файлы с закрытыми
правами. Секреты не вводятся в аргументы команд, shell history или audit output.

## 1. Зафиксировать VPS и юрисдикцию

Скопировать
`deploy/server-b/jurisdiction-record.example.json` во внешний закрытый каталог,
заполнить provider, region, VPS ID, время и оператора. Только после проверки
поставить `"acknowledged": true`. Страну не кодировать в runtime.

Сохранить рядом:

* invoice или provider order ID;
* public IP B;
* admin source CIDR;
* выбранный private route;
* дату удаления staging host.

## 2. Собрать проверяемый release на доверенной машине

В корне repository:

```bash
expected_commit="$(git rev-parse HEAD)"
git status --short
python3 deploy/server-b/release_tool.py build \
  --repository . \
  --output build/server-b-release \
  --expected-commit "$expected_commit"
```

Builder откажется от modified tracked tree. Untracked файлы не входят в
`git archive`. Manifest содержит полный commit, build time, archive SHA-256,
Server B requirements hash, Python profile и wire/privacy versions.

Проверить пакет ещё раз до передачи:

```bash
python3 deploy/server-b/release_tool.py verify \
  --archive "build/server-b-release/agropipe-server-b-$expected_commit.tar.gz" \
  --manifest "build/server-b-release/agropipe-server-b-$expected_commit.manifest.json" \
  --expected-commit "$expected_commit"
```

## 3. Передать release без origin/main

Передать на B только три файла:

* archive;
* manifest;
* `deploy/server-b/release_tool.py` или всю папку `deploy/server-b` из того же
  archive.

Transport может быть `scp` или provider console upload. На B повторить
`release_tool.py verify` с тем же полным SHA. Git remote, branch и `origin/main`
не участвуют в доверии.

## 4. Обновить ОС и выполнить bootstrap

Оставить текущую SSH-сессию открытой. Firewall пока не включать.

```bash
sudo install -o root -g root -m 0755 bootstrap_ubuntu_24_04.sh \
  /usr/local/sbin/agropipe-b-bootstrap
sudo /usr/local/sbin/agropipe-b-bootstrap
```

Bootstrap повторяемый. Он проверяет Ubuntu 24.04 и Python 3.12, ставит только
Server B OS packages, создаёт non-login пользователя `agropipe-b` и formal
layout. У пользователя нет home, sudo и дополнительных групп.

Проверить:

```bash
id agropipe-b
getent passwd agropipe-b
python3 --version
timedatectl status
```

## 5. Установить точный release

```bash
sudo ./install_release.sh \
  --archive "/secure-transfer/agropipe-server-b-$expected_commit.tar.gz" \
  --manifest "/secure-transfer/agropipe-server-b-$expected_commit.manifest.json" \
  --expected-commit "$expected_commit"
```

Результат:

```text
/opt/agropipe/server-b/releases/<full-sha>/
  .venv/
  installed-freeze.txt
  release-manifest.json
/opt/agropipe/server-b/current -> releases/<full-sha>
```

`pip check` обязан пройти. `requirements-server-b.txt` содержит только pinned
Server B dependencies. Не ставить root requirements, ffmpeg, WeasyPrint,
whisper, provider SDK или Server A packages.

## 6. Сгенерировать staging TLS вне A и B

На доверенной операторской машине создать новый закрытый каталог:

```bash
umask 077
python3 deploy/server-b/create_staging_pki.py \
  --output /secure/agropipe-p1-1-pki \
  --server-name server-b.staging.internal \
  --server-ip 10.77.0.2 \
  --days 90
```

`ca/ca.key` остаётся только у оператора. На B передать:

* `server-b/server.crt`;
* `server-b/server.key`;
* `server-b/server-ca.crt`;
* `server-b/client-ca.crt`;
* временные `preflight-client.crt` и `preflight-client.key`.

На A передать:

* `server-a/a-client.crt`;
* `server-a/a-client.key`;
* `server-a/server-ca.crt`.

Production A private key никогда не копировать на B.

## 7. Установить TLS material на B

Файлы сначала попадают в закрытый transfer directory, затем:

```bash
sudo install -o root -g agropipe-b -m 0644 server.crt \
  /etc/agropipe/server-b/tls/server.crt
sudo install -o root -g agropipe-b -m 0640 server.key \
  /etc/agropipe/server-b/tls/server.key
sudo install -o root -g agropipe-b -m 0644 server-ca.crt \
  /etc/agropipe/server-b/tls/server-ca.crt
sudo install -o root -g agropipe-b -m 0644 client-ca.crt \
  /etc/agropipe/server-b/tls/client-ca.crt
sudo install -o agropipe-b -g agropipe-b -m 0600 preflight-client.crt \
  /etc/agropipe/server-b/tls/preflight-client.crt
sudo install -o agropipe-b -g agropipe-b -m 0600 preflight-client.key \
  /etc/agropipe/server-b/tls/preflight-client.key
```

Не выводить private key, fingerprint secret file или environment content в
тикет и логи.

## 8. Проверить TLS semantics и локальный mTLS

До старта сервиса:

```bash
cd /opt/agropipe/server-b/current
sudo -u agropipe-b .venv/bin/python \
  -m server_boundary.tls_preflight handshake \
  --certificate /etc/agropipe/server-b/tls/server.crt \
  --private-key /etc/agropipe/server-b/tls/server.key \
  --ca /etc/agropipe/server-b/tls/server-ca.crt \
  --server-name server-b.staging.internal \
  --client-certificate /etc/agropipe/server-b/tls/preflight-client.crt \
  --client-private-key /etc/agropipe/server-b/tls/preflight-client.key \
  --client-ca /etc/agropipe/server-b/tls/client-ca.crt
```

Команда проверяет parse, key pair, notBefore, notAfter, critical expiry,
mandatory serverAuth/clientAuth EKU, CA trust, configured SAN и реальный обмен
байтами через temporary local mutual TLS server.

После успешного preflight удалить временный client key с B. Он не используется
service runtime и не заменяет реальный A certificate.

На A отдельно выполнить `tls_preflight client` для `a-client.crt/key` и
`tls_preflight server` для публичного B certificate. Audit output содержит
subject, SAN, validity и days remaining, но не private material.

## 9. Сгенерировать раздельные HMAC keyrings

На доверенной операторской машине:

```bash
umask 077
python3 -m server_boundary.manage_keys generate \
  --server-a-output /secure/agropipe-p1-1/a-hmac.env \
  --server-b-output /secure/agropipe-p1-1/b-hmac.env
```

Helper генерирует два разных 256-bit secrets и уникальные key IDs. Он печатает
только IDs, не secrets. B-файл установить:

```bash
sudo install -o root -g agropipe-b -m 0640 b-hmac.env \
  /etc/agropipe/server-b/hmac.env
sudo -u agropipe-b /opt/agropipe/server-b/current/.venv/bin/python \
  -m server_boundary.manage_keys validate \
  --input /etc/agropipe/server-b/hmac.env
```

A-файл остаётся только на A в закрытом каталоге acceptance runner.

## 10. HMAC rotation bootstrap

Полной автоматической rotation в P1.1 нет. Ручной порядок:

1. Сгенерировать новый directional pair.
2. Добавить новый verify key рядом с предыдущим на обеих сторонах.
3. Проверить overlap через health и synthetic job.
4. Переключить active signing key сначала на отправителе.
5. Подождать envelope TTL, clock skew и завершение reconciliation window.
6. Удалить previous verify key.

Не использовать один secret в обоих направлениях. Не удалять previous до
истечения TTL и разбора ambiguous jobs.

## 11. Настроить primary private route через WireGuard

Templates:

* `deploy/server-b/wireguard/server-a-wg0.conf.example`;
* `deploy/server-b/wireguard/server-b-wg0.conf.example`.

На каждой стороне с `umask 077` создать private key в закрытом файле через
`wg genkey`, а public key получить через stdin `wg pubkey`. Не передавать private
key второй стороне и не коммитить готовые configs.

После установки configs:

```bash
sudo wg-quick up wg0
sudo wg show
ip -4 address show dev wg0
ping -c 3 10.77.0.2
```

B обязан реально иметь `10.77.0.2` на interface до `check-config`. Runtime
проверяет это bind probe и запрещает IPv6, wildcard, public IPv4, unassigned
private IP и loopback без отдельного staging flag.

## 12. Direct mTLS fallback

Fallback допустим только если provider public IP реализован NAT и внутри VM есть
отдельный назначенный private IPv4. Тогда B всё равно bind только private IPv4,
provider firewall разрешает public service mapping лишь от одного A public `/32`,
а mTLS и HMAC сохраняются.

Если public IPv4 назначен непосредственно interface B и private bind отсутствует,
runtime намеренно откажется стартовать. Не ослаблять gate. Поднять WireGuard.

Обфускация, обход адресных блокировок и public wildcard listener не входят в
этот проект.

## 13. Подготовить firewall plan

Сначала записать admin CIDR, A private `/32`, B private IP, SSH port и service
port. Оставить текущую SSH-сессию открытой и проверить provider console.

```bash
python3 deploy/server-b/render_firewall.py \
  --b-address 10.77.0.2 \
  --a-source 10.77.0.1/32 \
  --admin-source REPLACE_WITH_ADMIN_CIDR \
  --wireguard-source REPLACE_WITH_SERVER_A_PUBLIC_CIDR \
  --wireguard-port 51820 \
  --service-port 8443 \
  --ssh-port 22 \
  --output /secure-transfer/agropipe-server-b.nft
sudo nft -c -f /secure-transfer/agropipe-server-b.nft
```

Renderer ничего не применяет. Просмотреть весь файл. Только при открытой
резервной SSH-сессии и доступной console применить его через `nft -f`, затем
немедленно открыть вторую SSH-сессию. Для persistence установить проверенный
файл в boot firewall configuration выбранного VPS.

Проверить с постороннего source, что 8443 закрыт, и с A private peer, что доступен.

## 14. Установить runtime config

```bash
sudo install -o root -g agropipe-b -m 0640 \
  /opt/agropipe/server-b/current/deploy/server-b/server-b.env.example \
  /etc/agropipe/server-b/server-b.env
sudoedit /etc/agropipe/server-b/server-b.env
```

Заменить только:

* `AGROPIPE_B_HOST=10.77.0.2`;
* `AGROPIPE_B_TLS_SERVER_NAME`;
* `AGROPIPE_B_EXPECTED_RELEASE_SHA=<full-sha>`.

Оставить:

* `AGROPIPE_B_PROVIDER=mock`;
* `AGROPIPE_B_ALLOW_LOOPBACK=0`;
* `AGROPIPE_B_REQUIRE_NTP_SYNC=1`.

Не добавлять provider credential или endpoint.

## 15. Выполнить check-config и установить systemd

`install_release.sh` уже установил unit. Запустить preflight в тех же environment
files и под тем же пользователем проще всего через service:

```bash
sudo systemctl start agropipe-server-b.service
sudo systemctl enable agropipe-server-b.service
sudo systemctl status agropipe-server-b.service --no-pager
sudo journalctl -u agropipe-server-b.service -n 50 --no-pager
```

`ExecStartPre` fail closed проверяет exact release, TLS, HMAC shape, bind/interface,
permissions и parents, NTP, disk, SQLite WAL/FULL/quick_check/schema и provider.

Проверить hardening:

```bash
sudo systemd-analyze verify /etc/systemd/system/agropipe-server-b.service
sudo systemd-analyze security agropipe-server-b.service
```

Не снижать hardening только ради score. Отдельно записать совместимость
`MemoryDenyWriteExecute`, `RestrictAddressFamilies=AF_UNIX AF_INET`,
`ProtectSystem=strict`, `PrivateTmp` и `StateDirectory` на Ubuntu 24.04.

## 16. Проверить health и release identity

Health доступен только через тот же private mTLS listener.

На A:

```bash
curl --fail --silent --show-error \
  --resolve server-b.staging.internal:8443:10.77.0.2 \
  --cacert /secure/server-a/server-ca.crt \
  --cert /secure/server-a/a-client.crt \
  --key /secure/server-a/a-client.key \
  https://server-b.staging.internal:8443/health/live

curl --fail --silent --show-error \
  --resolve server-b.staging.internal:8443:10.77.0.2 \
  --cacert /secure/server-a/server-ca.crt \
  --cert /secure/server-a/a-client.crt \
  --key /secure/server-a/a-client.key \
  https://server-b.staging.internal:8443/health/ready
```

`live` показывает process, exact release и protocol/privacy versions. `ready`
добавляет provider, DB quick_check, WAL, FULL, schema, directories и free bytes.
Ответ не содержит paths, env values, HMAC или payload.

## 17. Проверить часы A и B

Обе стороны должны показывать synchronized NTP. Записать UTC epoch на A и B
почти одновременно. Разница не должна превышать допустимые wire 60 секунд.
Если превышает, остановить acceptance и исправить `systemd-timesyncd` или chrony.

## 18. Выполнить physical Mock acceptance

Runner запускается на A из exact release. Создать новый пустой work root вне
`cases/`. Передать заполненный jurisdiction record и закрытый `a-hmac.env`:

Из корня точной release-копии на A:

```bash
PYTHONPATH=. .venv/bin/python \
  deploy/server-b/p1_1_acceptance.py initial \
  --host 10.77.0.2 \
  --port 8443 \
  --server-name server-b.staging.internal \
  --server-ca /secure/server-a/server-ca.crt \
  --client-ca /secure/server-a/server-ca.crt \
  --client-certificate /secure/server-a/a-client.crt \
  --client-private-key /secure/server-a/a-client.key \
  --hmac-file /secure/agropipe-p1-1/a-hmac.env \
  --expected-release "$expected_commit" \
  --work-root /secure/agropipe-p1-1/acceptance-run-001 \
  --jurisdiction-record /secure/agropipe-p1-1/jurisdiction.json
```

Runner сам создаёт синтетические images/text и отказывается работать под
repository `cases/`. Он проверяет:

* ready, exact release и `provider=mock`;
* extraction и reasoning;
* exact duplicate без второго execution;
* conflicting replay rejection;
* preemptive cancellation без provider execution;
* expired job rejection;
* подготовку sanitized reconcile evidence.

External provider calls должны остаться равны нулю.

## 19. Lost response и reconciliation

Initial phase сознательно сохраняет exact sanitized signed envelope и hash
результата. Это имитирует потерянный ответ без повторной обработки. После restart
runner вызывает `/reconcile` и требует те же result bytes.

Ambiguous job никогда не отправлять автоматически повторно. Решение принимает
оператор по durable A/B evidence.

## 20. Restart service

```bash
sudo systemctl restart agropipe-server-b.service
sudo systemctl is-active agropipe-server-b.service
```

Затем повторить runner с теми же аргументами и phase `after-restart`. Он обязан
получить старый completed result через reconciliation. После этого initial phase
в новом пустом work root должна выполнить новый Mock job.

## 21. Reboot host

```bash
sudo reboot
```

После возврата host проверить:

* WireGuard/private route;
* firewall rules;
* `systemctl is-enabled` и `is-active`;
* `/health/ready`;
* phase `after-restart` для старого job;
* новый initial run в новом work root.

Без настоящего reboot этот пункт имеет статус NOT VERIFIED.

## 22. Privacy wire inspection

Снимать только controlled synthetic P1.1 run. Проверить encrypted packet flow,
destination и объём. После расшифрованного test capture в доверенной test среде
искать отсутствие:

* local case directory name;
* MAX user/chat/message identifiers;
* хозяйства и ФИО;
* coordinates и local paths;
* HMAC/private key;
* raw unsanitized media metadata.

Не включать реальные client cases и не прикладывать payload к тикету.

## 23. Проверить persistence и temporary cleanup

На B:

```bash
sudo -u agropipe-b sqlite3 /var/lib/agropipe-server-b/jobs.sqlite3 \
  'PRAGMA quick_check; PRAGMA journal_mode; PRAGMA synchronous; PRAGMA user_version;'
sudo find /run/agropipe-server-b/jobs -mindepth 1 -maxdepth 1 -print
```

Ожидаются `ok`, `wal`, `2`, schema `1` и пустой temporary job root после success
и failure. Не выводить signed result BLOB или payload.

## 24. Проверить rollback

Установить два совместимых test release. Затем:

```bash
sudo /opt/agropipe/server-b/current/deploy/server-b/rollback_release.sh \
  REPLACE_WITH_PREVIOUS_FULL_COMMIT_SHA
```

Script откажется при несовпадении SQLite schema. Он не откатывает DB, сохраняет
state/secrets, переключает atomic `current`, перезапускает service и возвращает
предыдущий symlink при неудачном start. После rollback повторить health и
reconciliation. Protocol versions обоих manifests сравнить до операции.

## 25. Reinstall, backup decision и recovery

Reinstall того же release:

1. Остановить service.
2. Сохранить `/var/lib/agropipe-server-b` и `/etc/agropipe/server-b`.
3. Удалить только проверенный path
   `/opt/agropipe/server-b/releases/<exact-full-sha>`.
4. Повторить `install_release.sh` с теми же archive, manifest и SHA.
5. Запустить service и reconcile старый job.

Автоматического destructive uninstall нет. Full reset staging state выполняется
только отдельным owner-approved действием с точным path. По умолчанию secrets и
state не удаляются.

B не является backup клиентских cases. Для P1.1 допустим рекомендованный
encrypted SQLite snapshot, созданный SQLite backup API. Он содержит только
opaque reconciliation/idempotency evidence. При полной потере B:

1. Provision новый Ubuntu host.
2. Установить exact approved release.
3. Выпустить новые TLS/HMAC либо восстановить по утверждённой key policy.
4. Восстановить только совместимый encrypted B SQLite snapshot, если он есть.
5. Запустить A reconciliation.
6. Оставить ambiguous jobs под контролем оператора.

Если B state потерян, A не делает blind resend ambiguous jobs.

## 26. Собрать acceptance evidence

Сохранить без секретов и payload:

* jurisdiction record;
* Ubuntu version, kernel, Python, pip и OpenSSL;
* release manifest и archive SHA;
* `installed-freeze.txt`;
* redacted `check-config` JSON;
* TLS subject/SAN/notBefore/notAfter/days remaining;
* WireGuard peer/route status без private keys;
* firewall rules и source CIDRs;
* `systemd-analyze verify/security`;
* live/ready responses;
* initial, restart и reboot acceptance JSON;
* SQLite PRAGMA result;
* rollback result;
* proof external provider calls = 0;
* confirmation production Server A routing unchanged.

P1.1 PASS не включает OpenAI. После evidence review отдельной задачей может
начаться P1.2 adapter contract.

## Deployment artifact inventory

* bootstrap: `deploy/server-b/bootstrap_ubuntu_24_04.sh`;
* release build/verify/install: `release_tool.py`, `install_release.sh`;
* systemd: `agropipe-server-b.service`;
* config: `server-b.env.example`, `hmac.env.example`;
* TLS: `create_staging_pki.py`, `server_boundary.tls_preflight`;
* HMAC: `server_boundary.manage_keys`;
* firewall: `render_firewall.py`;
* private route: two `wireguard/*.example` files;
* health/status: `/health/live`, `/health/ready`, `check-config`;
* acceptance: `p1_1_acceptance.py`;
* rollback: `rollback_release.sh`;
* provenance: generated archive and manifest;
* recovery/reinstall: sections 24 and 25 этого runbook.

Manual остаются только provider-specific VPS creation, secure file transfer,
WireGuard endpoint/public keys, firewall activation with recovery access, reboot
и evidence review. Архитектурных решений во время deployment принимать не нужно.
