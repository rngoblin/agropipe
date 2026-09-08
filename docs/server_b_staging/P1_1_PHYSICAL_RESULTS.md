# P1.1 Physical Server B Mock Staging — результаты

Дата: 08.09.2026.

## Result

`PASS`

Physical Server A → WireGuard → mTLS → directional HMAC → physical Server B
(Armenia) → durable SQLite → `MockLLMProvider` → signed result → Server A
проверен на реальных хостах. OpenAI и Anthropic не подключались. В тестах
использовались только созданные runner-ом synthetic fixtures; production case и
медиа на B не передавались.

Проверенный application release:

```text
d7d52f5421af6cfd855d165ca297c49fb2f38792
```

На момент завершения functional acceptance, до отдельного post-run evidence
commit, Server A checkout, local `main` и `origin/main` совпадали с этим SHA
(`0 0`).

## Physical hosts

### Server A

* host: существующий production Server A;
* WireGuard: `10.77.0.1/32`;
* bot, dashboard и nginx: `active`;
* dashboard loopback и nginx health: HTTP 200;
* ingress: SQLite WAL, synchronous `2`, schema `2`, pending `0`, duplicates `0`;
* cases: `1`, drafts: `0`, scanner issues: `0`;
* active mutation: `0`, `SENDING`: `0`, `STUCK`: `0`;
* bot/dashboard перезапущены на current checkout после последнего functional
  commit.

Существовавшие до P1.1 изменения `geo_cache.json` и четыре untracked certificate
files сохранены без добавления в commit и без изменения их содержимого.

### Server B

* jurisdiction: Armenia;
* provider/tariff: `Pro [AM]`;
* public IPv4: `88.218.94.179`;
* OS: Ubuntu 24.04.4 LTS, kernel `6.8.0-111-generic`, x86-64/KVM;
* resources: 4 vCPU, 5.8 GiB RAM, 69 GiB root disk;
* systemd: 255;
* runtime user: `agropipe-b`, system/no-login/no-sudo;
* WireGuard: `10.77.0.2/32`;
* application listener: only `10.77.0.2:8443`;
* application port on public IPv4: closed;
* NTP: synchronized;
* `agropipe-server-b`, `wg-quick@wg0` and `nftables`: enabled and active after
  real reboot.

## Release provenance

```text
commit SHA:       d7d52f5421af6cfd855d165ca297c49fb2f38792
archive SHA-256:  4cf0b445021a425f7c315fe3a1e23e2ffef86ded29f335fac515fb63cc94b488
requirements SHA: 1bd1ae072872375cde7ba9544d219b6fb99fb41f176d623b87b39ed360065d27
archive members:  439
Python profile:   3.12
```

Archive был собран из clean tracked tree, повторно verified до передачи и
установлен в `/opt/agropipe/server-b/releases/<full-sha>`. Release-local `pip
check` прошёл. На B установлены только зависимости `requirements-server-b.txt`.

## Network and firewall

WireGuard использует только peer routes:

```text
A: 10.77.0.1/32 → B: 10.77.0.2/32
```

Default routes хостов не менялись, full tunnel и forwarding не включались.
Firewall B имеет default-drop input/forward и разрешает только:

* loopback и established/related;
* admin SSH/22 от зафиксированного operator source CIDR;
* WireGuard UDP/51820 от public address Server A;
* TCP/8443 от `10.77.0.1` к `10.77.0.2`.

Ruleset сохранился после двух реальных reboot. Публичный TCP/8443 фактически
недоступен, private mTLS health с A доступен. ICMP через tunnel намеренно не
разрешён firewall policy; до применения default-drop physical WireGuard RTT был
примерно 32.9 ms. Fresh handshake после reboot устанавливается автоматически по
keepalive; первый private health может ждать следующий keepalive interval.

## TLS and directional HMAC

Workload CA создана на операторской машине; CA private key не передавался на A
или B.

Server certificate:

* subject: `CN=server-b.staging.internal`;
* SAN: `DNS:server-b.staging.internal`, `IP:10.77.0.2`;
* EKU: TLS Web Server Authentication;
* validity: 08.09.2026 12:24:58 UTC — 07.12.2026 12:24:58 UTC.

Client certificate:

* subject: `CN=agropipe-server-a-staging`;
* EKU: TLS Web Client Authentication;
* та же validity window и CA.

B private key/config/HMAC имеют `root:agropipe-b 0640`; A client key и HMAC —
`nikita:nikita 0600`; B SQLite files — `agropipe-b:agropipe-b 0600`.

После final inventory из `/root/agropipe-transfer` удалены четыре временных
дубликата: B HMAC, server private key, preflight client key и preflight client
certificate. HMAC и server key перед удалением побайтно сверены с рабочими
установленными копиями; одноразовая preflight identity намеренно не сохранялась.

Directional key IDs:

```text
A→B: a-20260908T122459Z-69346a68
B→A: b-20260908T122459Z-86ab4d79
```

Secrets разные, 256-bit и в вывод/документацию не попадали.

## systemd and health

Canonical unit из repository запущен non-root с `UMask=0077`, пустым capability
set, `NoNewPrivileges`, `ProtectSystem=strict`, `ProtectHome`, `PrivateTmp`,
`PrivateDevices`, `MemoryDenyWriteExecute`, ограниченными address families и
записью только в StateDirectory/RuntimeDirectory.

`systemd-analyze security`:

```text
Overall exposure level: 3.3 OK :-)
```

Final `/health/ready`:

* release: exact `d7d52f5421af6cfd855d165ca297c49fb2f38792`;
* provider: `mock`;
* mock delay: `0` в final config;
* SQLite: `quick_check=ok`, WAL, synchronous FULL, schema `1`;
* protocols: remote job `1.1`, result `1.0`, signed envelope `1.0`, privacy
  `agro.privacy/v1.0`.

## Physical E2E

| Scenario | Result | Physical evidence |
|---|---|---|
| route/TCP/mTLS/HMAC | PASS | health и signed transport только через `10.77.0.2:8443` |
| Mock extraction | PASS | validated signed result accepted by A |
| Mock reasoning | PASS | validated signed result accepted by A |
| exact duplicate | PASS | те же result bytes, один attempt |
| conflicting replay | PASS | HTTP 409 / fail closed |
| pre-execution cancellation | PASS | durable `cancelled`, provider call отсутствует |
| expiry | PASS | durable `expired`, provider call отсутствует |
| lost response | PASS | A `unknown_ambiguous` → reconcile → `succeeded`; exact response hash match; B attempts `1` |
| service restart | PASS | completed result retained; new jobs accepted |
| kill during running | PASS | A `unknown_ambiguous`, B `ambiguous`, attempts осталось `1`, no retry |
| real reboot | PASS | new boot IDs, SSH/WG/nft/service/DB recovered; completed result retained; new job works |
| rollback | PASS | schema-compatible `d7d52f5 → 7f4fe33 → d7d52f5`; result reconciled, attempts осталось `1` |
| backpressure | PASS | 8 concurrent: 6 succeeded, 2 capacity, 0 other errors, 0 persisted capacity IDs |

Canonical acceptance runs `run-002`, `run-003`, `run-004`, `run-005` and
`run-006` использовали новые isolated roots вне repository `cases/`.
`provider_calls_external=0` во всех acceptance JSON.

Первая kill-попытка с 5-second delay успела штатно завершиться и не засчитана.
Повтор с bounded 30-second Mock-only delay был убит после durable `running` и
дал требуемый ambiguous result. После fault/backpressure probes delay возвращён
в `0`.

Первая delayed reboot-reconcile попытка для `run-003` была отклонена потому, что
сохранённый envelope уже истёк (`expires_at=14:18:59Z`, проверка после 14:37Z).
Это ожидаемый fail-closed authentication result. Зачётный `run-004` был создан
свежим, затем выполнен второй реальный reboot и immediate reconciliation PASS.

## Recovery matrix

| Event | A state | B state | Retry behavior | Result |
|---|---|---|---|---|
| response lost after durable result | `unknown_ambiguous` → `succeeded` | `succeeded` | reconcile only | PASS |
| B process killed while provider running | `unknown_ambiguous` | `running` → `ambiguous` | no automatic retry | PASS |
| service restart | unchanged/controlled | completed retained | duplicate returns durable bytes | PASS |
| host reboot | A services remain healthy | DB/result retained | reconcile + new job | PASS |
| capacity exhausted | rejected calls remain ambiguous on A | capacity IDs not registered | no automatic retry | PASS |
| compatible rollback | unchanged/controlled | DB schema 1 retained | reconcile only | PASS |

## Privacy

Фактический wire envelope (8,439 bytes) был проверен с декодированием двух text
artifacts и шести re-encoded media objects без вывода содержимого:

```text
MAX/user/client/farm/field identity keys: 0
phone/email/social handles:               0
local case IDs/paths/original filenames:  0
GPS keys / EXIF:                          0 / 0
operator identity:                        0
provider credentials:                     0
```

На B:

* production `cases/` directory отсутствует;
* production case marker hits: `0`;
* temporary job entries: `0`;
* service logs содержат metadata/hashes/status/timing, payload marker hits: `0`;
* durable SQLite содержит только opaque synthetic P1.1 job/result evidence.

## Latency baseline

* WireGuard RTT до default-drop ICMP policy: около 32.9 ms;
* private TCP connect, 10 samples: mean около 32.5 ms;
* mTLS application connect: mean около 78.6 ms;
* ready request total: 143.7–150.1 ms, mean около 145.9 ms;
* canonical initial suite: 3 s;
* restart reconciliation phase: до 1 s;
* 8-job bounded backpressure smoke: 15.762 s с временной 5-second Mock delay;
* обе машины NTP synchronized; conservative simultaneous observed skew около
  1.15 s, внутри protocol tolerance.

## Findings and repository fixes

Physical deployment выявил пять воспроизводимых проблем/недостающих acceptance
mechanisms. Hotpatch на B не применялся; для каждой использован repository →
targeted tests → full regression → commit → push → verified release путь.

| Commit | Closure |
|---|---|
| `b1a67ca057188d37f2086fc145f77f331a59679b` | firewall сохраняет WireGuard UDP/51820 |
| `1895866d058df49ee20af16eebf65988b3105499` | fresh-host nftables использует idempotent table replacement |
| `c76437f0a22ba25a42989c7777b6dd126211a08c` | B-only import graph не требует Server A/httpx stack |
| `7f4fe33223059707ab51283f9f50d36400233ded` | expired acceptance job checksum канонизирован |
| `d7d52f5421af6cfd855d165ca297c49fb2f38792` | bounded Mock-only delay для physical kill/backpressure |

Targeted final gate:

```text
97 passed
```

Full regression перед final release:

```text
506 passed, 1 known Starlette deprecation warning
0 failed
```

## External providers

```text
OpenAI SDK/config/env/files:    absent
Anthropic SDK/config/env/files: absent
service established TCP:       0
external provider calls:       0
provider:                      mock
```

## Operational follow-ups

* certificate expiry: 07.12.2026; renewal/rotation must be scheduled before the
  warning window;
* SSH firewall allowlist привязан к текущему operator source CIDR; при его смене
  использовать provider console/recovery session и controlled ruleset update;
* staging host deletion/decommission date владельцем пока не задана;
* один synthetic `ambiguous` row сохранён как P1.1 evidence и не должен
  автоматически повторяться; retention/cleanup выполняется только штатной
  policy;
* первый tunnel request сразу после B reboot может ждать WireGuard keepalive;
* OpenAI adapter, API keys и реальные client cases остаются отдельным следующим
  этапом и этим P1.1 не разрешены.

## P1.1 complete

`YES`

Этот результат разрешает только evidence review и планирование следующего
этапа. OpenAI adapter автоматически не начинается.
