# Восстановление после crash

## Автоматический startup scan

При startup `bot.lifespan` вызывает read-only `startup_recovery_scan` до
запуска delivery loop. В `webhook.log` записываются counts по severity и code.
Scanner ничего не удаляет, не продвигает temp и не меняет workflow markers.

Ручной запуск:

```bash
.venv/bin/python scan_case_state.py cases summary
.venv/bin/python scan_case_state.py cases
```

Первая команда даёт counts, вторая полный перечень с operator action.

## Решения оператора

* Final valid и abandoned atomic temp: final продолжает использоваться.
  Оператор сравнивает hashes, затем явно помещает temp в quarantine.
* Final отсутствует, temp valid, provenance не доказан: temp не публикуется.
  Оператор сверяет operation log и source, затем повторяет штатный writer либо
  помещает temp в quarantine.
* `.casebuild`: directory не считается case. Оператор сравнивает его с source
  draft, затем явно удаляет после сохранения evidence либо повторяет assembly.
* `.CASE_MUTATION.json`: approval и backup этого case заблокированы. Оператор
  определяет затронутые inputs, повторяет весь transition или восстанавливает
  его из evidence.
* Corrupt authoritative JSON: reader сообщает corrupt, а не default. Оператор
  помещает exact artifact в quarantine и восстанавливает validated copy из
  исходника или backup.
* Publication hash mismatch: approval и delivery заблокированы. Оператор
  перерендеривает обе пары и создаёт новый manifest.
* Approval binding mismatch: delivery не начинается. Оператор проверяет
  актуальный PDF и заново подтверждает approval.
* Existing `SENDING` после restart: automatic resend запрещён, создаётся bound
  `STUCK`. Оператор спрашивает получателя, затем вручную фиксирует результат
  либо явно разрешает retry.
* `SENT` вместе с `SENDING`: resend не происходит. Оператор проверяет
  одинаковый attempt id, затем удаляет только residue `SENDING`.

## После SIGKILL

1. Запустить scanner.
2. Не удалять найденный temp до фиксации имени, hash и final status.
3. Проверить `publication.json` и workflow binding.
4. Для delivery сначала исключить фактическую доставку клиенту.
5. Использовать quarantine для corrupt evidence.
6. После ручного исправления повторно запустить scanner.

## Запрещённое recovery

Нельзя дописывать обрезанный JSON, выбирать поля по эвристике, автоматически
переименовывать найденный temp в final, сбрасывать corrupt attempts в zero или
снимать ambiguous `SENDING` только ради зелёного dashboard.
