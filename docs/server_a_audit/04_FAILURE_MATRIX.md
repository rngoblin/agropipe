# Operational failure matrix

## 1. Bot process graceful termination

- Test: production SIGTERM, фактический KillSignal systemd.
- Detection: systemd увидел exit, `NRestarts` увеличился.
- Persistence: real и synthetic draft fingerprints не изменились.
- Retry: `Restart=always`, delay 5 s.
- Client impact: окно недоступности около 6,109 s.
- Data loss: в проверенной idle точке нет.
- Operator action: не требуется, если health вернулся.
- Severity остаточного риска: LOW.
- Result: PASS.

## 2. Bot process hard crash

- Test: production SIGKILL без active delivery.
- Detection: systemd restart и OnFailure oneshot.
- Persistence: draft fingerprints не изменились.
- Retry: новый PID и health за 5,885 s.
- Client impact: короткое окно 502; owner получил аварийный alert.
- Data loss: нет в проверенной idle точке; риск остаётся во время direct write.
- Operator action: проверить health и `STUCK`.
- Severity остаточного риска: HIGH из-за non atomic writes.
- Result: PASS для idle state, FAIL для гарантии mid write.

## 3. Host reboot или power loss

- Test: не выполнялся.
- Detection: services enabled, но external down alert не доказан.
- Persistence: ext4, no application fsync, mount `commit=30,nobarrier`.
- Retry: systemd предположительно autostart, не подтверждено фактом.
- Client impact: unknown downtime и возможная потеря последних writes.
- Data loss: возможна.
- Operator action: scheduled reboot test с console access.
- Severity: HIGH.
- Result: NOT TESTED.

## 4. Disk write failure

- Test: synthetic ENOSPC и permission error через actual webhook handler.
- Detection: exception попало только во внутренний log callback.
- Persistence: state не записан.
- Retry: upstream получил `200`, поэтому retry не гарантирован.
- Client impact: silent event loss.
- Data loss: да.
- Operator action: исправить ACK contract до production.
- Severity: CRITICAL.
- Result: FAIL.

## 5. Partial authoritative JSON

- Test: SIGKILL child process посередине direct `meta.json` write.
- Detection: intake получил `JSONDecodeError`; dashboard продолжил работу.
- Persistence: усечённый target file остался.
- Retry: quarantine и repair отсутствуют.
- Client impact: дальнейшее событие может получить false success ACK без обработки.
- Data loss: возможна потеря draft workflow metadata.
- Operator action: atomic write и quarantine.
- Severity: CRITICAL.
- Result: FAIL.

## 6. Malformed webhook

- Test: malformed JSON, wrong root type, missing fields, invalid attachment metadata без sender, oversized body.
- Detection: malformed JSON и array root дали 500; nginx дал 413 на body свыше 1 MiB.
- Persistence: cases hash не изменился.
- Retry: зависит от upstream; не проверено.
- Client impact: process survives, но error contract непоследователен.
- Data loss: для тестовых payload нет.
- Operator action: schema validation и controlled 4xx.
- Severity: MEDIUM.
- Result: PARTIAL.

## 7. Internal webhook handler exception

- Test: actual deployed app с patched synthetic handler, который поднял exception.
- Detection: application log получает `webhook_error`.
- Persistence: работа не выполнена.
- Retry: response `200 {"ok": true}` подавляет надёжный upstream retry.
- Client impact: silent event loss.
- Data loss: да.
- Operator action: durable accept before ACK и non 2xx на accept failure.
- Severity: CRITICAL.
- Result: FAIL.

## 8. Duplicate webhook

- Test: один public event ID отправлен дважды; synthetic recognized events повторены на disposable root.
- Detection: public log записал оба event, ingress dedupe нет.
- Persistence: image content dedupe оставил один файл; voice создал два файла; text записался дважды.
- Retry: нет общего idempotency key.
- Client impact: duplicate material, state transition или external action возможны.
- Data loss: не обязательно, но authoritative state и действие могут задвоиться.
- Operator action: durable event ledger и idempotent handlers.
- Severity: CRITICAL.
- Result: FAIL.

## 9. Bot unavailable за nginx

- Test: synthetic request в реальном restart window.
- Detection: nginx вернул 502 за 0,466 s.
- Persistence: request не появился в application log.
- Retry: MAX retry semantics не проверены и не предполагаются.
- Client impact: event требует upstream retry.
- Data loss: возможно, если MAX не повторяет 502.
- Operator action: подтвердить contract MAX и внедрить durable ingress.
- Severity: HIGH до подтверждения upstream behavior.
- Result: PASS для HTTP signaling, UNKNOWN для end to end retry.

## 10. Delivery ambiguity

- Test: synthetic `APPROVED` plus preexisting `SENDING`, затем новый process.
- Detection: создан `STUCK`, `SENDING` сохранён.
- Persistence: case readable.
- Retry: automatic send запрещён, network calls 0.
- Client impact: задержка до ручной сверки, без автоматического дубля.
- Data loss: нет.
- Operator action: спросить получателя, затем отметить `SENT` или снять markers для retry.
- Severity: MEDIUM operational, controlled by design.
- Result: PASS.

## 11. Dashboard process failure

- Test: production SIGTERM.
- Detection: systemd restart.
- Persistence: dashboard не пишет `cases` в проверенных routes.
- Retry: новый PID и HTTP 200 за 5,905 s.
- Client impact: только временная потеря operator view.
- Data loss: нет.
- Operator action: не требуется при восстановлении health.
- Severity: LOW.
- Result: PASS.

## 12. Malformed case для dashboard

- Test: truncated `case.json`, `delivery_attempts.json`, `outcome.json` и draft meta в disposable root.
- Detection: JSON artifacts стали parse error или отсутствующим outcome.
- Persistence: исходные malformed files не переписывались.
- Retry: нет.
- Client impact: operator видит неполные данные, dashboard process не падает.
- Data loss: dashboard не создаёт дополнительной потери.
- Operator action: найти и восстановить artifact.
- Severity: MEDIUM.
- Result: PASS для isolation, но recovery отсутствует.

## 13. Два writer process

- Test: два synthetic process одновременно изменили один draft.
- Detection: автоматической проверки invariant нет.
- Persistence: две text lines, counter 1.
- Retry: отсутствует.
- Client impact: неполный или неверный summary, дальнейшая логика limits может ошибиться.
- Data loss: metadata update потерян.
- Operator action: строго один worker до появления shared transaction store.
- Severity: HIGH.
- Result: FAIL при multi process, PASS только для текущего single process invariant.

## 14. Backup во время изменения case

- Test: artifact изменён между tar и manifest.
- Detection: restore verification обнаружила checksum mismatch.
- Persistence: несогласованный archive уже создан.
- Retry: следующий cron может создать хороший snapshot, automatic immediate retry нет.
- Client impact: последний archive временно непригоден.
- Data loss: возможно при совпавшем отказе live disk до следующего run.
- Operator action: alert, удалить bad snapshot только после сохранения evidence, повторить backup.
- Severity: HIGH.
- Result: PARTIAL, detection работает, snapshot isolation нет.

## 15. Backup destination failure

- Test: direct destination outage не вводился на production.
- Detection: code возвращает nonzero, пишет `backup_failed`, после threshold уведомляет owner.
- Persistence: default destination только одна.
- Retry: следующий hourly cron или immediate after SENT.
- Client impact: сокращение recovery coverage.
- Data loss: при последующем отказе единственного disk возможна полная потеря.
- Operator action: second destination и внешний monitor.
- Severity: CRITICAL как архитектура, UNKNOWN как реальный outage test.
- Result: SOURCE VERIFIED, FAULT NOT TESTED.

## 16. PDF generation failure

- Test: успешный synthetic render двух PDF; fault injection рендера отдельно не выполнялся.
- Detection: renderer exit code и pipeline checks.
- Persistence: intermediate HTML или partial output возможен вне общей transaction.
- Retry: manual pipeline rerun.
- Client impact: задержка, delivery без approved PDF не начинается.
- Data loss: исходный case сохраняется.
- Operator action: исправить source artifact или renderer и повторить.
- Severity: MEDIUM.
- Result: SUCCESS PATH PASS, FAILURE PATH NOT TESTED.

## 17. Proxy unavailable

- Test: nginx process не останавливался.
- Detection: внешний monitor `/health` может увидеть outage, но независимый alert channel не доказан.
- Persistence: bot state не зависит от nginx.
- Retry: systemd nginx enabled, restart policy и failure recovery отдельно не проверены.
- Client impact: весь public ingress недоступен.
- Data loss: зависит от MAX retry.
- Operator action: monitoring и scheduled proxy fault test.
- Severity: HIGH.
- Result: NOT TESTED.
