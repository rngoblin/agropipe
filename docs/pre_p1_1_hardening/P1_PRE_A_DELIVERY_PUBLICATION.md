# P1-preA · delivery, approval и publication correctness

## Scope

Этот пакет закрывает только Server A correctness findings C-01, C-02, H-01,
H-02, H-04, H-05 и H-08. Он не разворачивает Server B и не меняет privacy,
off-host backup, ingress multiprocess locking, provisioning, resource limits
или audit retention.

## Findings closed

| Finding | Исправление |
|---|---|
| C-01 | Любой недоказанный результат после начала MAX send становится `DELIVERY_AMBIGUOUS`; автоматический повтор запрещён |
| C-02 | Старый blind retry заблокирован; разрешён только audited `MARK_DELIVERED` без новой отправки |
| H-01 | Новое approval требует CLIENT classification, точную committed publication, operator и audit action |
| H-02 | Approval history append-only; новая revision явно supersede старое approval и не наследует его |
| H-04 | Publication хранит content-addressed immutable artifacts; delivery делает долговечный approved spool и отправляет только его |
| H-05 | Build фиксирует и повторно проверяет хеши всех фактически читаемых inputs |
| H-08 | Accepted remote result повторно сверяется с request, schema, semantics и canonical output hash |

## Delivery ambiguity semantics

Delivery attempt создаётся до первого внешнего upload и содержит:

* `attempt_id`;
* approval ID;
* publication revision и case hash;
* имя и SHA-256 approved PDF;
* immutable delivery artifact;
* MAX recipient reference;
* время начала;
* audit action ID;
* append-only последовательность outcome events.

Нормализованные outcomes:

* `PRE_SEND_FAILURE` – доказано, что сообщение не могло быть принято MAX;
* `DELIVERY_AMBIGUOUS` – внешний send начался, но подтверждения нет;
* `DELIVERED_CONFIRMED` – MAX либо операторская внешняя сверка подтвердили доставку;
* `SENT_COMMIT_FAILED` – MAX подтвердил send, но локальный `SENT` не записан;
* `POLICY_REJECTED` – case classification или approval mode запрещают доставку;
* `STALE_BINDING` – revision или artifact hash изменились.

Автоматически retryable только `ConnectError`, `ConnectTimeout` и `PoolTimeout`,
которые возникают на установлении соединения до передачи request. Read timeout,
connection reset после write, HTTP 5xx, protocol error и неизвестное исключение
после входа в send считаются ambiguous. `SENDING`, `STUCK` и attempt history
сохраняются после restart.

`RESEND_AS_NEW_ATTEMPT` в P1-preA не разрешён. Это сознательно более строгая
политика. Dashboard предлагает только `MARK_DELIVERED`, когда оператор получил
внешнее подтверждение. Действие требует точные attempt ID, revision, PDF hash,
state token, reason и CSRF. Оно не вызывает MAX.

## Approval lifecycle

Единственный production-capable approval path проходит через
`dashboard.services.CaseCommandService.approve()` и canonical
`case_state.write_approval()`.

Новое approval возможно только если:

* classification равна `client`;
* publication полностью загружена и проверена;
* revision и PDF hash совпадают с form binding;
* нет активной case mutation;
* operator и audit action ID заданы;
* delivery mode равен `operator_hold`;
* нет integrity или manual-review blocker.

Каждое approval получает отдельный ID. Immutable event сохраняется в
`approval_history/`. При commit новой publication предыдущий active marker
удаляется только после записи supersession event. История старой revision
остаётся, новая revision требует нового ручного approval.

## Immutable approved artifact semantics

Publication commit копирует каждый PDF/HTML в content-addressed root-level
artifact `published_<sha256>_<role>.<suffix>`. `publication.json` указывает на
эти immutable bytes.

Перед delivery exact approved PDF дополнительно материализуется в долговечный
`delivery_<sha256>.pdf`. Upload читает только этот путь. Изменение обычного
текущего render filename не влияет на уже approved bytes. Несовпадение хеша
останавливает delivery до внешнего вызова.

Полная render операция сериализована per-case lock. Каждый attempt рендерит
PDF и HTML в отдельный private staging directory. Publication manifest меняется
только после готовности и проверки всего набора. Старый manifest остаётся
authoritative до commit нового полного набора.

## Build input snapshot

`build_case.py` фиксирует только реально читаемые inputs:

* explicit reasoning JSON;
* explicit score JSON;
* `extraction.json`;
* optional `geo.json`;
* optional `intake.md`;
* используемые extraction photo paths;
* `refbook/VERSION`;
* выбранный `i18n/<lang>.yaml`.

`weather.json` и `cropcalc.json` напрямую build не читает, поэтому они не
выдаются за непосредственные зависимости. Их вывод уже входит в score и
reasoning contracts.

Для каждого input сохраняются logical ID, scope, required flag, existence,
schema и SHA-256. После построения candidate все fingerprints проверяются
снова. Любое изменение означает stale build, и `case.json` не публикуется.
Успешный build записывает `build_input_manifest.json`; publication сохраняет
его SHA-256 в revision provenance.

## Remote result recovery

Durable accepted result не считается опубликованным только из-за наличия
target filename. Server A повторно проверяет:

* job, correlation, request checksum и output schema binding;
* local request ID, case revision и input manifest;
* свежесть исходных stage inputs;
* structural schema;
* A-side semantic validation;
* canonical output SHA-256.

Отсутствующий target публикуется normal exclusive path. Exact same target даёт
idempotent success. Отличающийся или malformed target не перезаписывается.
Его bytes и hash сохраняются рядом с accepted result в
`remote_jobs/<job>/publication_conflict/`, после чего операция fail closed.

## Legacy mutation path inventory

| Path | P1-preA status |
|---|---|
| `dashboard.services.CaseCommandService.approve` | Canonical audited approval service |
| `case_state.write_approval` | Canonical domain guard, требует classification и audit provenance |
| `intake.approve_case` | Deprecated, fail closed, только сообщение использовать dashboard |
| Bot callback `approve:<id>` | Не меняет состояние, сообщает использовать dashboard |
| `dashboard.services.CaseCommandService.request_send` | Canonical guarded send request |
| `intake._deliver_once` | Единственный delivery executor, использует immutable attempt artifact |
| `intake.retry_stuck_case` | Deprecated, fail closed, evidence не удаляет |
| Bot callback и текстовая команда `retry` | Не меняют состояние, blind retry невозможен |
| `dashboard.services.CaseCommandService.mark_delivered` | Единственная разрешённая reconciliation mutation |
| `template.render.render_publication` | Per-case serialized complete publication writer |
| `case_state.write_publication_manifest` | Canonical content-addressed commit для тестов и внутренних callers |
| `server_boundary.store.AJobStore.publish_output` | Exclusive remote output writer с recovery verification на Server A |

## State validator

Read-only scanner дополнительно обнаруживает:

* `SENT` вместе с `SENDING`;
* `SENT` вместе с unresolved `STUCK`;
* delivery binding, отличный от approval/publication;
* active attempt старого approval;
* TEST/unclassified case с send request;
* несколько active attempts одной logical delivery;
* отсутствующий или изменённый immutable delivery artifact;
* active history без `SENDING`;
* active `SENDING` без durable attempt history.

Scanner ничего не исправляет автоматически.

## Tests

`tests/test_pre_p1_a_hardening.py` содержит fault scenarios для:

* MAX accepted then timeout, reset, 5xx и generic exception;
* proven pre-send connection failure;
* local `SENT` commit failure после подтверждённой внешней доставки;
* авария между durable `SENDING` и attempt history;
* restart и повторного вызова delivery loop;
* заблокированного blind retry;
* audited mark delivered и double submit;
* TEST, unclassified и legacy approval;
* approval supersession;
* immutable approved bytes и publication commit во время send;
* concurrent render attempts;
* reasoning, score, optional intake и optional geo mutation во время build;
* input manifest provenance;
* impossible delivery states.

`tests/test_server_boundary.py` дополнен recovery scenarios: missing, exact,
foreign, malformed и concurrently-created target, а также stale case revision.
Dashboard suite проверяет auth, CSRF, stale form, double submit, отсутствие
Resend и audit trail.

## Deferred

Этот пакет намеренно не закрывает и не изменяет задачи P1-preB, P1-preC и
P1-preD. В частности, здесь не исправляются:

* Server A event journal concurrency;
* privacy/DLP и durable media clearance;
* off-host snapshot consistency;
* Server B deployment, certificates, IPv6 и provisioning;
* ingress multiprocess locking;
* media CPU/RAM limits;
* audit rotation и external anchor;
* Server B backup/retention;
* реальный OpenAI provider.
