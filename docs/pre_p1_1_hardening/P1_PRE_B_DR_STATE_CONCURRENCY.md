# P1-preB – DR / State / Concurrency Hardening

## Результат

Этап закрывает C-03, H-03, M-01, M-02, M-03, M-04, M-07 и M-14. M-16 закрыт для operational stores и остаётся PARTIAL для реальных клиентских кейсов: автоматическое удаление client data сознательно не введено до отдельного product/legal решения.

Server A остаётся provider-blind. Server B остаётся Mock-only. Внешние LLM и физический Server B в этом этапе не использовались.

## Closure matrix

| Finding | Статус | Evidence |
|---|---|---|
| C-03 | CLOSED | recovery barrier, recovery epoch, независимые ingress effect markers, restore verification |
| H-03 | CLOSED | canonical transition matrix, per-job `flock`, последовательная проверяемая нумерация |
| M-01 | CLOSED | один in-flight event на user в SQLite и межпроцессный user lock |
| M-02 | CLOSED | attachment manifest с hashes, position state, artifact reference и resume |
| M-03 | CLOSED | стабильный assembly identity, staging marker, case/index mapping и restart recovery |
| M-04 | CLOSED | `.jobbuild-*`, fsync, atomic directory rename, quarantine/recreate |
| M-07 | CLOSED | controlled `reconcile_audit_action`, exact state token и authoritative action evidence |
| M-14 | CLOSED | `expire_due_jobs(now)` и deterministic service maintenance hook |
| M-16 | PARTIAL | B/replay/ingress operational retention bounded; client-case deletion deferred |

## Snapshot model

`.state/recovery_snapshot.lock` является application-level barrier:

1. ingress business processing и dashboard case actions берут shared lock;
2. off-host backup берёт exclusive lock и ждёт завершения активных mutations;
3. committed cases копируются целиком;
4. audit JSONL и checkpoint копируются под audit lock;
5. ingress SQLite снимается последним штатным SQLite backup API;
6. публикуется `recovery_epoch.json` со статусом `complete`;
7. только после этого строятся manifest и архив.

HTTP durable acceptance не требует recovery barrier. Поэтому событие, принятое во время паузы до ingress high-water, попадает в snapshot как pending. Событие после high-water относится к следующему recovery point и не может быть ошибочно объявлено processed в текущем snapshot.

Каждый новый processed ingress event сначала публикует независимый marker в `cases/_ingress_effects/`, затем в одной SQLite transaction фиксируются effect ledger и `processed`. Backup и restore отвергают `SNAPSHOT_INCONSISTENT`, если ledger требует effect, а marker отсутствует или не совпадает по event key и payload hash.

Recovery epoch содержит:

* snapshot ID и timestamps;
* ingress high-water, state counts и required effect count;
* fingerprint полного case tree;
* audit entry count и last hash;
* source commit;
* перечень durable datasets.

Неполный snapshot без complete epoch, с несовпадающим fingerprint, ingress position или audit position не проходит restore verification.

## Recovery set P1-preA

Cases копируются как единое дерево, поэтому recovery set сохраняет approval history, immutable delivery PDF, delivery attempt history, SENT/STUCK/SENDING evidence, publication manifest, build input manifest, accepted remote result, publication conflict evidence и operator metadata. Audit checkpoint копируется вместе с JSONL. Assembly mappings из `.state/case-assembly/` копируются отдельно.

Thumbnails и иные явно derived cache не являются recovery dependency и могут быть построены повторно.

## Ingress multiprocess locking

`ingress_events.serialization_key` хранит user scope. `claim_next()` не выдаёт второй event, пока event того же пользователя находится в `processing`. Это сохраняет ledger order между независимыми workers.

После claim worker берёт kernel-released `flock` для user scope. Lock имеет bounded wait, не использует stale ownership metadata и освобождается ядром после process crash. Глобальный bot lock не вводился, поэтому разные пользователи обрабатываются параллельно.

## Attachment semantics

Для durable message event создаются:

* attachment-set manifest с immutable descriptor hash;
* строка на каждую position;
* content SHA-256, size и extension после download;
* `committed`, `duplicate` либо явный terminal rejection;
* relative artifact reference и SHA-256 опубликованного файла.

Выбрана модель staged download плюс resumable immutable commits. До успешной загрузки всего допустимого набора business files не публикуются. Если process прекращается во время commit, уже committed positions проверяются по artifact hash и не создаются повторно, остальные positions продолжаются. Повреждённый partial artifact сбрасывается в pending вместе с его content reservation.

Photo и voice используют source content hashes. Повторная доставка тех же bytes не создаёт второй logical artifact. Для нескольких отдельных voice positions в одном update сохраняется position identity, что совместимо с историческим intake поведением.

Event получает `processed` только после complete attachment set и durable business effect marker.

## Case assembly

Assembly identity вычисляется из user identity, заявленных полей и hashes immutable draft material. Staging directory имеет детерминированное имя и `assembly.json`.

Publication выполняется atomic directory rename. Затем committed marker записывается в case, а mapping – в `.state/case-assembly/`. При restart система ищет уже опубликованный case по assembly identity, достраивает mapping, удаляет исходный draft и восстанавливает last-case link. Повторный запуск не создаёт второй case.

Scanner классифицирует orphan staging и broken mapping как `INCOMPLETE_ASSEMBLY`.

## A job journal

`LEGAL_A_TRANSITIONS` является единственным canonical allow-list переходов. Terminal states не имеют исходящих transitions. Одинаковый повтор последнего event идемпотентен только при совпадающем result checksum.

Append сериализуется межпроцессным per-job `flock`. Sequence назначается после чтения и полной проверки journal под этим lock; запись публикуется exclusive create. Scanner проверяет contiguous sequence, job identity и transition legality.

Job initialization строится в `.jobbuild-<job>-<token>`, выполняет fsync и публикуется atomic rename. Abandoned staging quarantined. Неполный final job directory не перезаписывается: он переносится в quarantine, после чего тот же logical job может быть создан заново.

## Audit reconciliation

`AuditLog.unresolved_actions()` показывает actions со `started`, но без доказанного terminal record или reconciliation.

Controlled action `reconcile_audit_action` доступен service API и dashboard endpoint. Он:

1. проверяет целостность audit chain;
2. находит исходный unresolved action;
3. проверяет case ID и exact current state token;
4. находит `operation_action_id` в authoritative case artifacts;
5. не повторяет business mutation;
6. append-only добавляет собственную audited reconciliation запись.

Повтор той же reconciliation возвращает уже существующий результат. State mismatch, отсутствие evidence и повреждённая chain блокируют действие.

## B expiry и retention

`expire_due_jobs(now)` одной transaction переводит только overdue `accepted` jobs в `expired`. `running`, terminal и `ambiguous` автоматически не истекают.

`ServerBService.maintenance()` вызывается на startup и перед handle/reconcile/cancel. По умолчанию terminal jobs и attempts/results сохраняются 30 дней, затем заменяются idempotency tombstone. Tombstone сохраняется 90 дней. `ambiguous` автоматически не удаляется. Replay nonce очищается только после signed-envelope expiry с clock skew.

Настройки Server B:

* `AGROPIPE_B_TERMINAL_RETENTION_DAYS`;
* `AGROPIPE_B_TOMBSTONE_RETENTION_DAYS`.

## Retention inventory

Read-only machine-readable отчёт:

```text
.venv/bin/python state_retention.py report --repo-root /path/to/AUTOMATIZATION
```

Для подготовленной B SQLite можно добавить `--b-database /path/to/b.sqlite3`.

Explicit cleanup затрагивает только processed ingress payloads, B terminal jobs/tombstones и replay nonce:

```text
.venv/bin/python state_retention.py cleanup-operational --repo-root /path/to/AUTOMATIZATION --b-database /path/to/b.sqlite3
```

Client cases, drafts, audit evidence, ambiguous delivery state и off-host recovery generations этой командой не удаляются.

## Lock hierarchy

Canonical порядок:

1. recovery snapshot barrier;
2. user, case-operation или per-job logical lock;
3. cases-state atomic publication lock либо audit append lock;
4. короткая SQLite transaction.

Backup держит exclusive recovery barrier и последовательно, не одновременно, использует case-tree, audit и SQLite snapshot locks. Network calls не выполняются под recovery barrier. Delivery держит barrier только на коротких local transitions до внешнего вызова и после его результата. Cleanup ingress state использует shared barrier, поэтому cleanup и snapshot не пересекаются.

Обратного пути от atomic publication lock к recovery barrier нет.

## Scanner

Read-only scanner дополнительно обнаруживает:

* orphan `.casebuild` и broken assembly mapping;
* incomplete A job и abandoned `.jobbuild`;
* illegal A journal transition;
* unresolved audit action;
* incomplete attachment set;
* overdue ingress payload retention;
* recovery epoch mismatch.

Scanner ничего не исправляет автоматически.

## Tests

`tests/test_pre_p1_b_hardening.py` содержит deterministic checks для recovery epoch и event interleaving, processed-without-effect rejection, multiprocess user lock, one-in-flight per user, assembly crash checkpoints, multiprocess A journal append, interrupted A initialization, audit reconciliation, B expiry/tombstone и scanner/retention inventory.

Существующие suites продолжают проверять attachment retry, SQLite durability, delivery ambiguity, remote result recovery, replay, mTLS loopback и off-host encrypted restore.

## Deferred

* physical Server B deployment и scheduler;
* OpenAI/Anthropic adapters;
* privacy enforcement P1-preC;
* TLS/network provisioning P1-preD;
* product/legal retention и deletion workflow для реальных client cases;
* audit archival policy, которая должна сохранять tamper-evident continuity.
