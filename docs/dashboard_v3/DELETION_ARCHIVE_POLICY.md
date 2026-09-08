# Dashboard v3 – archive и deletion policy

## Archive по умолчанию

Archive является обычным удалением из рабочей очереди. Authoritative artifacts, publication, approval, delivery history, notes и audit сохраняются на месте. Операция обратима через Restore.

Archive доступен для `ACTIVE` и `ON_HOLD`, если нет active mutation, `SENDING` или `STUCK`. Archived case нельзя approve или send.

## Permanent delete policy

Dashboard показывает high-risk действие только для archived `TEST` case.

Для `CLIENT` и unclassified cases действует `POLICY_BLOCKED`:

> Client case permanent deletion requires retention policy.

Product/legal retention policy для CLIENT cases в этой версии не определена и не была придумана реализацией.

## Обязательные guards

Backend повторно проверяет:

* authenticated operator;
* CSRF;
* exact typed Case ID;
* непустую причину;
* current state token;
* expected operator state `ARCHIVED`;
* classification `TEST`;
* отсутствие `.CASE_MUTATION.json`;
* отсутствие `SEND_REQUESTED`;
* отсутствие `SENDING`;
* отсутствие `STUCK`;
* доступность shared recovery snapshot lock;
* доступность audit trail.

Frontend confirmation не считается security boundary.

## Controlled deletion transaction

Операция не вызывает raw recursive removal.

Порядок:

1. Получить shared recovery snapshot lock с нулевым ожиданием.
2. Получить case operation lock.
3. Повторно проверить policy и state.
4. Записать audit `started`.
5. Записать durable `deletion_intent.json` внутри case.
6. Атомарно переместить case в `cases/_trash/<action_id>/case`.
7. Выполнить directory fsync.
8. Записать tombstone в `cases/_tombstones/<action_id>.json`.
9. Записать audit `completed`.

Папка trash является recoverable quarantine, а не немедленным уничтожением bytes. Отдельной cleanup policy в этой версии нет.

## Crash recovery

Если процесс падает до move, исходный case остаётся на месте с deletion intent и scanner показывает `interrupted_deletion`.

Если процесс падает после move, case остаётся в action-scoped trash вместе с durable intent. Он не появляется в active queue. Незавершённый audit action требует evidence-based reconciliation, а не повторного delete.

Если tombstone уже создан, он подтверждает логическое удаление и retention state `RECOVERABLE_TRASH`.

## Tombstone

Tombstone содержит только:

* opaque case ID;
* deletion timestamp;
* operator;
* classification;
* безопасный reason code;
* previous revision hash;
* deletion action ID;
* retention state.

Raw Case ID и client PII не записываются. Opaque ID вычисляется как SHA-256 от deletion action ID и local Case ID. Intake ID allocator проверяет tombstones и не переиспользует логически удалённый ID.

Полный operator reason хранится только в deletion intent внутри recoverable trash. Tombstone использует `operator_requested_test_cleanup`, чтобы свободный текст не перенёс PII в долгоживущий индекс.

## Backup semantics

Shared recovery lock не позволяет начать delete одновременно с активным exclusive recovery snapshot. Уже существующие encrypted backups не переписываются и не очищаются.

Удаление active case не означает удаление его bytes из исторических backups. Для legal deletion в будущем потребуется отдельная backup retention и purge policy. Dashboard не создаёт ложного обещания удаления из всех копий.

## Не реализовано намеренно

* CLIENT purge;
* unclassified purge;
* bulk deletion;
* automatic retention cleanup;
* удаление из historical encrypted backups;
* raw filesystem delete из UI.
