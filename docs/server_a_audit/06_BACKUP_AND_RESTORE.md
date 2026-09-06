# Backup и restore Server A

## Фактический backup flow

Команда: `/home/nikita/agropipe/.venv/bin/python backup_cases.py` из repo root.

Scheduler: user crontab, minute 0 каждого часа по UTC. `cron.service` active и enabled.

Дополнительный trigger: после успешной записи `SENT` delivery loop запускает `backup_cases.run_once` в background thread.

Source: `/home/nikita/agropipe/cases`.

Destination: `/home/nikita/backups/agropipe_cases`.

`backup_config.yaml` на Server A отсутствует. Работает default local destination, второго назначения нет.

Формат snapshot:

1. `cases_<timestamp>.tar.gz`.
2. SHA256 manifest каждого файла.
3. Exclusion sidecar в snapshots новой версии.

Rotation policy из code:

- все hourly snapshots моложе 24 h;
- один earliest snapshot на calendar day от 1 до 14 days;
- старше 14 days удаляются.

На финальной проверке было 28 archives и 28 manifests. У 26 был exclusion sidecar; два oldest archive созданы до добавления sidecar. Общий directory size около 185 MiB.

## История успехов

До тестов `backup_cases.log` содержал 35 `backup_ok`, 0 `backup_failed` и 0 manifest mismatch. Последний scheduled snapshot на baseline был `cases_2026-09-06_180001.tar.gz`, возраст около 11 min.

Аудит вручную создал `cases_2026-09-06_182036.tar.gz`:

- snapshot и internal verify: 0,12 s;
- peak RSS: 24 816 KiB;
- source state после backup имел тот же content hash.

Во время оформления отчёта cron самостоятельно создал `cases_2026-09-06_190001.tar.gz`. Он стал последним подтверждённым backup.

Финальная проверка latest snapshot:

- timestamp: 6 сентября 2026, 19:00:01 UTC;
- archive readable;
- 3 files restored;
- manifest match;
- verification time: 0,10 s;
- peak RSS: 23 480 KiB;
- live `cases` manifest совпадает с snapshot manifest.

## Реальный restore test

`verify_backup.py` действительно создаёт отдельный temporary directory, извлекает archive через safe tar data filter, строит новый manifest из восстановленного `cases` и сравнивает его с snapshot manifest.

Дополнительная schema probe на snapshot 18:20:

- extracted в отдельный disposable directory;
- 3 files и 156 bytes прочитаны;
- 1 JSON parsed без error;
- draft meta содержит все обязательные keys;
- каждый restored file readable;
- elapsed 0,19 s;
- peak RSS 14 500 KiB;
- temporary directory автоматически удалён;
- production state не заменялся.

Это настоящий restore data test, но не полный host disaster recovery.

## RPO

Фактический schedule даёт worst case около 1 h для draft или manual artifact, если hourly cron работает. Для успешно доставленного case intended RPO меньше благодаря immediate after SENT trigger.

Observed RPO на финале: latest backup отставал от проверки на 9 min 39 s и точно совпадал с live state. Это сильнее общего schedule только для данного момента.

RPO после полной потери host фактически бесконечен, потому что live state и все backups находятся на одном `/dev/sda1`. Local backup защищает от accidental deletion или application corruption, но не от loss VM, disk или account.

## RTO

Доказанный data extraction и checksum RTO для текущих 3 files: 0,10 s. Schema plus readability probe: 0,19 s.

Не доказаны:

- полное восстановление 185 MiB исторических snapshots;
- provisioning новой VM;
- установка OS dependencies;
- восстановление nginx, systemd, SSH, cron и certificates;
- replacement production `cases`;
- bot restart и public traffic после disaster restore.

Поэтому нельзя объявлять общий production RTO равным 0,10 s. Это только measured archive validation time.

## Consistency under concurrent write

Backup не использует filesystem snapshot или application lock. Tar создаётся раньше manifest. В deterministic disposable test artifact был изменён между этими операциями. `verify_backup` обнаружил mismatch и отказал, что является правильным fail detection.

Ограничение: inconsistent archive уже копируется в destination до verify. Latest selection может указывать на него до следующего успешного run. Нужны staging destination, verify до atomic publish и retry.

## Encryption и permissions

Archives являются обычными gzip tar без encryption. Directory mode 775, archive files 664, owner `nikita:nikita`. `/home/nikita` mode 750 ограничивает других users, но любой compromise user `nikita` получает и live state, и backups.

Backup не защищён отдельными credentials или immutable retention. Ransomware или ошибочная команда от `nikita` может удалить обе copies.

## Проверенная ручная команда

```text
cd /home/nikita/agropipe
.venv/bin/python verify_backup.py
```

Ожидаемый success contract: exit code 0, archive name, file count и сообщение о совпавшем manifest.

## Production restore procedure

Полная замена production state в аудите не выполнялась. Безопасная процедура:

1. Остановить новые webhook events через maintenance boundary или authenticated ingress gate.
2. Проверить отсутствие active delivery и сохранить hash повреждённого live state.
3. Не удалять evidence; переместить текущий `cases` в timestamped quarantine на том же filesystem.
4. Запустить `verify_backup.py` для выбранного exact archive.
5. Извлечь archive в новый sibling directory.
6. Проверить manifest, JSON schemas, ownership и permissions.
7. Выполнить atomic directory switch только после проверки.
8. Запустить bot и dashboard, проверить единственный writer, public health и case readability.
9. Сразу создать новый backup в независимое destination.

Шаги 3 и 7 требуют отдельного approved maintenance action и root operator при изменении ownership. Нельзя распаковывать archive поверх live directory.

## Обязательные улучшения

1. Добавить encrypted off host destination на другом failure domain.
2. Проверять remote copy чтением обратно, как уже умеет `verify_backup.py` для rsync destination.
3. Публиковать snapshot в destination только после verify staging copy.
4. Добавить shared snapshot lock или consistent state database transaction.
5. Вынести backup credentials в отдельный least privilege account.
6. Поднять внешний alert, который не зависит от того же bot и MAX token.
7. Регулярно выполнять full restore drill на disposable VM и измерять полный RTO.
