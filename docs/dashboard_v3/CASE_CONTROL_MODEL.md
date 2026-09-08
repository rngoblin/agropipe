# Dashboard v3 – единая модель управления кейсом

## Назначение

Dashboard показывает один вычисляемый view model поверх существующих authoritative artifacts. Он не создаёт второй workflow truth и не хранит редактируемый общий `status`.

View model состоит из пяти независимых измерений:

| Измерение | Источник | Редактируется оператором |
|---|---|---|
| `technical_stage` | Файлы pipeline, publication, approval, privacy и delivery contracts | Нет |
| `operator_state` | `operator_state.json` | Только semantic actions |
| `attention_state` | Scanner findings и блокирующие признаки | Нет |
| `delivery_state` | Exact delivery markers и history | Нет |
| `classification` | `operator_metadata.json` | Да, отдельной audited командой |

## Derived technical state

Допустимые состояния:

* `INTAKE_READY`
* `ANALYSIS_PENDING`
* `ANALYSIS_READY`
* `REPORT_PENDING`
* `REPORT_READY`
* `PRIVACY_REVIEW_REQUIRED`
* `APPROVAL_REQUIRED`
* `READY_TO_SEND`
* `SENDING`
* `SENT`
* `DELIVERY_AMBIGUOUS`
* `ERROR`

Стадия вычисляется функцией `derive_case_lifecycle()` при чтении и повторно перед внешним delivery side effect. Файла `technical_status.json` нет. Route для назначения `READY_TO_SEND`, `SENT` или произвольного технического состояния отсутствует.

Приоритет финальных признаков: exact `SENT`, затем `STUCK`, затем активный `SENDING` или `SEND_REQUESTED`, затем derived readiness, затем blocking error, затем стадия artifacts.

## Operator state

Допустимы только:

* `ACTIVE`
* `ON_HOLD`
* `ARCHIVED`

Legacy case без `operator_state.json` читается как `ACTIVE`. Изменение выполняет `transition_operator_state()` под case lock, CAS и audit action. В одном atomic JSON хранится текущий state и append-only history переходов.

Разрешённые переходы:

* `ACTIVE` → `ON_HOLD`
* `ACTIVE` → `ARCHIVED`
* `ON_HOLD` → `ACTIVE`
* `ON_HOLD` → `ARCHIVED`
* `ARCHIVED` → `ACTIVE`

`ON_HOLD` не удаляет publication, artifacts или approval. Он блокирует readiness и новую отправку. `ARCHIVED` исключает кейс из active queue и блокирует approval/send, но остаётся обратимым.

## READY_TO_SEND

`READY_TO_SEND` является derived, а не mutable. Все predicates должны быть истинны одновременно:

1. `classification_client` – case явно классифицирован как `client`.
2. `publication_committed` – current publication существует, committed, case hash и PDF hash проверены.
3. `approval_exact` – active approval относится к exact current publication и не superseded.
4. `privacy_clear` – report privacy marker снят canonical review, а существующий current Server B outbound bundle имеет exact human clearance.
5. `manual_review_clear` – marker `NEEDS_REVIEW` отсутствует.
6. `mutation_clear` – active `.CASE_MUTATION.json` отсутствует.
7. `operator_active` – operator state равен `ACTIVE`.
8. `recipient_present` – в intake существует допустимый MAX recipient.
9. `delivery_idle` – нет `SEND_REQUESTED`, `SENDING`, `STUCK` или `SENT` для current binding.
10. `scanner_clear` – scanner не сообщает `CRITICAL` или `HIGH`.

Backend команды send не доверяют отображённому badge. Они повторно вычисляют весь набор predicates после state-token CAS и проверяют exact revision и PDF SHA-256.

## Privacy jurisdiction

Есть два разных контракта:

* report delivery privacy marker `PRIVACY_REVIEW_REQUIRED` относится к исходящему клиентскому пакету Server A;
* `remote_bundles/*/privacy_clearance.json` относится к exact sanitized input bundle для будущего Server B processing.

Dashboard показывает их раздельно. Ни один clearance не подменяет другой. Если remote bundles отсутствуют, состояние равно `NOT_REQUIRED`. Если они существуют, readiness требует current source revision и human-reviewed exact clearance. Stale historical bundle не становится workflow truth.

## Delivery state

Отображаются:

* `NOT_READY`
* `READY_TO_SEND`
* `SENDING`
* `SENT`
* `AMBIGUOUS`
* `CONFIRMED_MANUALLY`

`CONFIRMED_MANUALLY` выводится только из canonical `SENT.confirmation_method = operator_reconciliation`. При ambiguity blind retry отсутствует.

## Attention state

`NEEDS_ATTENTION` вычисляется из corruption, blocking scanner findings, privacy/manual review, delivery ambiguity и unresolved audit action для данного case. Hold сам по себе не считается ошибкой. Unresolved action остаётся видимым и в tamper-evident Audit view и требует reconciliation по существующей процедуре.

## Structured command outcomes

Service layer возвращает `SUCCESS`, `STALE`, `POLICY_BLOCKED`, `STATE_CONFLICT`, `NOT_FOUND`, `AUDIT_REQUIRED` или `INVALID`. UI показывает безопасное объяснение без raw exception и stack trace.

## Automatic sending

Текущая политика: `OPERATOR_SEND_REQUIRED`.

Полностью автоматическая отправка клиенту: `DISABLED`.

Dashboard может автоматически дойти только до derived `READY_TO_SEND`. Отдельного environment switch для случайного включения auto-send нет.
