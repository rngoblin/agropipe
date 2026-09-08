# Dashboard v3 – workflow оператора

## Рабочая очередь

Cases открывается в представлении `Active`. Archived cases скрыты до явного выбора фильтра. Доступны views:

* Active
* Needs Attention
* Ready to Send
* Awaiting Privacy
* Awaiting Approval
* Sending
* Delivery Problem
* Sent
* On Hold
* Archived
* Test
* All

Безопасный поиск использует только Case ID, культуру и регион. Глобальный поиск по raw client PII не выполняется.

Сортировка по умолчанию: Needs Attention, затем Ready to Send, затем остальные active cases. Также доступны newest, oldest waiting, last activity и stage. На одной странице показывается не более 50 cases.

Overview и Cases выполняют read-only browser refresh раз в 7 секунд. Refresh является GET, не повторяет POST и после истечения session отправляет оператора на login.

## Case command center

Header показывает classification, derived technical stage, operator state и attention. Primary action area выводит только следующее допустимое действие:

* privacy review;
* exact current report approval;
* operator send;
* delivery reconciliation;
* resume;
* restore from archive;
* ожидание artifacts или завершения delivery.

Technical status нельзя выбрать из dropdown. Изменения выполняются semantic commands.

## Обычный путь CLIENT case

1. Убедиться, что classification равна `CLIENT`.
2. Проверить current publication и открыть exact PDF.
3. Завершить report privacy review, если она требуется.
4. Проверить Server B bundle отдельно, если current remote bundle уже существует.
5. Approve current report. Approval связывается с exact revision и PDF hash.
6. Убедиться, что Dashboard вычислил `READY_TO_SEND`.
7. Нажать `Send exact report` и подтвердить recipient, revision и PDF hash.
8. Не повторять send при `SENDING`, `STUCK` или ambiguity.

Если publication меняется, прежний approval superseded. Оператор должен просмотреть и одобрить новую exact publication.

## Hold и resume

`Put on hold` требует короткую причину. Hold сохраняет все artifacts, approval и history, но запрещает новую отправку.

`Resume` требует причину и возвращает `ACTIVE`. После resume Dashboard заново вычисляет technical stage. Если publication, approval и остальные contracts всё ещё current, case снова становится `READY_TO_SEND` без ручного назначения технического статуса.

## Archive и restore

`Archive case` является стандартным способом убрать case из active queue. Archive не удаляет данные и не скрывает audit history.

`Restore from archive` возвращает case в `ACTIVE`, после чего derived state вычисляется заново.

Активная или ambiguous delivery блокирует archive. Archived case нельзя approve или send.

## Privacy

Report privacy review подтверждается отдельной audited командой, которая использует canonical `outbound.clear_review()` и сохраняет signature проверенного текста.

Server B privacy bundles открываются через существующий Privacy view. Human clearance привязан к exact bundle hash, policy version и source revision. Stale bundle требует создания и новой проверки current bundle.

## Delivery ambiguity

Blind retry отсутствует. Для разрешённых P1-preA categories доступен только `MARK_DELIVERED` после внешней сверки. Оператор вводит evidence reason. Команда не выполняет новую отправку.

Для иной ambiguity category Dashboard показывает блокировку и направляет к ручному разбору evidence.

## Notes

Operator notes append-only. Каждая заметка хранится отдельным immutable JSON record с timestamp, operator и audit action ID. Note не является скрытым workflow state и не влияет на readiness.

## Ingress, drafts и system

Active drafts показывают количество сообщений, media, last activity, assembly state и errors. Raw discard production drafts отсутствует.

Ingress продолжает использовать существующий legal-state `Requeue` с auth, CSRF, CAS и audit.

System показывает bot, dashboard, ingress, scanner, backup, disk, release и Server B. До physical P1.1 Server B отображается как `NOT_CONFIGURED`, а не как error. Сетевых health calls к Server B нет.

## Safety invariants

Каждая mutation требует authenticated session, CSRF, explicit confirmation, current state token и audit start до изменения. GET routes read-only. Stale form получает HTTP 409. Audit start failure означает отсутствие mutation. Audit completion failure после state change запрещает повтор действия и требует reconciliation.

Bulk send, bulk approve и bulk delete отсутствуют.
