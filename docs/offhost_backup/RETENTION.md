# P0.7D · retention и schedule

## Расписание

Mac LaunchAgent `com.agropipe.offhost-backup` запускает pull при загрузке пользовательской сессии и каждые 3600 секунд. Один процесс имеет внутренние timeout:

* создание на Server A: 360 секунд;
* transfer: 300 секунд;
* status sync: 60 секунд.

Lock `~/.local/state/agropipe/offhost_backup_pull.lock` запрещает overlap. При занятом lock новая попытка завершается явно и не меняет `last_verified`. После ошибки повтор происходит при следующем hourly запуске. Ручной безопасный retry допустим той же командой после завершения прежнего процесса.

Установка:

```bash
mkdir -p ~/Library/Logs
cp deploy/mac/com.agropipe.offhost-backup.plist ~/Library/LaunchAgents/
launchctl bootout gui/$(id -u) ~/Library/LaunchAgents/com.agropipe.offhost-backup.plist 2>/dev/null || true
launchctl bootstrap gui/$(id -u) ~/Library/LaunchAgents/com.agropipe.offhost-backup.plist
launchctl kickstart -k gui/$(id -u)/com.agropipe.offhost-backup
```

## Политика хранения

Retention применяется только после публикации и полной проверки новой копии:

* все hourly copies за последние 24 часа;
* одна copy в сутки за последующие 14 суток;
* одна copy в ISO week за последующие 8 недель;
* одна copy в месяц до 12 месяцев;
* объекты старше 365 суток удаляются.

Самая новая verified copy сохраняется всегда. Ciphertext и соответствующий `receipt.json` удаляются только парой. Неизвестные или повреждённые файлы автоматически не удаляются, чтобы не уничтожать потенциальное evidence.

Server A spool хранит три последних encrypted objects для повторного transfer. Он не участвует в disaster recovery claim.

## Ёмкость и контроль

Текущий recovery set мал, поэтому hourly history экономически приемлема. При росте объёма сначала измеряется фактический compressed/encrypted size и доступное место, затем меняется policy вместе с тестом retention. Автоматическое удаление единственной good copy запрещено.
