# P1-preD clean-host rehearsal report

Дата: 08.09.2026.

## Result

`PARTIAL – Ubuntu 24.04 physical/systemd execution is NOT VERIFIED on this host.`

Repository artifacts и hermetic behavior подготовлены и проверены. Текущая
машина является macOS arm64 и не имеет Docker, Podman, Lima или disposable Ubuntu
VM. macOS venv сознательно не объявляется эквивалентом clean Ubuntu 24.04.

## Проверенная среда

* host: Darwin 25.5.0 arm64;
* Python: repository `.venv`, 3.12;
* OpenSSL: 3.6.3;
* provider: Mock only;
* external provider calls: 0;
* SSH к physical B: не выполнялся;
* production Server A: не менялся.

## Что проверено hermetically

* release manifest требует полный approved commit;
* archive SHA и requirements SHA сверяются;
* unsafe archive path/link/device запрещены;
* versioned install идемпотентен;
* Server B dependency profile отделён;
* HMAC helper создаёт разные directional keys и два закрытых файла;
* IPv4 bind policy запрещает IPv6, wildcard, public и unassigned address;
* loopback требует отдельного staging flag;
* cert SAN, notBefore, notAfter, expiry threshold, EKU, CA и key pair проверяются;
* temporary real mTLS server требует client certificate и обменивается байтами;
* SQLite работает с WAL, synchronous FULL, quick_check и schema version `1`;
* future DB schema fail closed;
* live/ready endpoints доступны только внутри того же mTLS listener;
* readiness включает Mock provider, DB, dirs и free space;
* preemptive cancel, duplicate, replay, expiry и restart reconciliation покрыты;
* P1.1 harness отказывается от repository `cases/`;
* firewall renderer создаёт IPv4 allowlist policy и ничего не применяет.

## Targeted tests

На момент создания отчёта профильный набор:

```text
73 passed
```

Полный финальный regression результат записывается в итог P1-preD после всех
documentation changes.

Финальный полный запуск после functional и documentation changes:

```text
430 passed, 1 known Starlette deprecation warning
0 failed, 0 skipped
```

## Findings closure

| Finding | Статус | Evidence |
|---|---|---|
| H-06 IPv6 false support | CLOSED | IPv4-only parser, AF_INET unit, bind/interface tests |
| H-07 TLS preflight | CLOSED | SAN/EKU/validity/CA/key checks и real local mTLS test |
| H-09 release provenance | CLOSED | full SHA manifest, archive/requirements hashes, safe install |
| M-13 TLS/config ownership | CLOSED | service-readable 0600/0640 и full parent-chain gate |
| provisioning reproducibility | CLOSED | Ubuntu bootstrap, versioned install, isolated venv |
| health/readiness | CLOSED | release/protocol/provider/DB/dirs/disk diagnostics |
| rollback | CLOSED | atomic script и DB schema guard, physical execution pending |
| clean Ubuntu rehearsal | NOT VERIFIED | disposable Ubuntu/systemd environment отсутствует |

## Ubuntu/systemd rehearsal status

| Проверка | Статус | Причина |
|---|---|---|
| Ubuntu 24.04 OS gate | NOT VERIFIED | Ubuntu environment отсутствует |
| apt package bootstrap | NOT VERIFIED | не запускался вне disposable Ubuntu |
| Python 3.12 venv + pip check | PARTIAL | logic/test есть, Ubuntu wheels не установлены |
| real systemd start | NOT VERIFIED | macOS не имеет systemd |
| StateDirectory/RuntimeDirectory | NOT VERIFIED | нужен systemd host |
| MemoryDenyWriteExecute | NOT VERIFIED | нужен настоящий unit runtime |
| systemd-analyze security | NOT VERIFIED | нужен systemd host |
| WireGuard route | NOT VERIFIED | нужны физические A и B |
| nftables apply | NOT VERIFIED | применение до P1.1 запрещено |
| service restart persistence | PASS hermetic | process restart и SQLite проверены |
| host reboot persistence | NOT VERIFIED | нужен disposable Ubuntu VM или physical B |
| rollback under systemd | NOT VERIFIED | script/schema guard есть, нужен systemd host |

## Physical P1.1 acceptance blockers

До выполнения canonical runbook нужно предоставить только:

* B SSH alias/IP и sudo;
* Ubuntu 24.04 VPS;
* provider/region/jurisdiction record;
* WireGuard или provider private network;
* A peer/admin source CIDRs;
* B TLS identity;
* approved full release SHA.

Секреты TLS/HMAC создаются во время deployment. Ни OpenAI key, ни provider SDK
для P1.1 не нужны.

## Remaining physical-only evidence

* provider networking и реальный A↔B route;
* physical firewall и сохранение SSH access;
* Ubuntu package availability;
* systemd hardening compatibility;
* actual file ownership after secure transfer;
* host NTP/skew;
* real restart и reboot;
* physical latency;
* rollback с работающим unit;
* wire inspection на synthetic payload.

До этих проверок результат clean Ubuntu rehearsal остаётся `NOT VERIFIED`, а
физический P1.1 автоматически не начинается.
