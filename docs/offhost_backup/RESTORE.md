# P0.7D · процедура восстановления

## Предварительные условия

Нужны независимо доступные:

1. ciphertext `agropipe_<timestamp>_<id>.tar.gz.cms` с Mac или recovered off-host storage;
2. парный `agropipe_<timestamp>_<id>.receipt.json`;
3. private key и recipient certificate этого поколения;
4. checkout исходного кода, содержащий `offhost_backup.py` и зависимости;
5. Python 3.12 virtual environment и OpenSSL с CMS AES-256-GCM.

Никогда не выполнять первый restore поверх production. Сначала используется новый пустой каталог на доверенном диске.

## Проверка и isolated restore

```bash
mkdir -m 700 /tmp/agropipe-restore-drill
.venv/bin/python offhost_backup.py verify \
  --cipher /path/to/agropipe_<id>.tar.gz.cms \
  --receipt /path/to/agropipe_<id>.receipt.json \
  --private-key ~/.config/agropipe/offhost-backup-private.pem \
  --recipient-certificate ~/.config/agropipe/offhost-backup-public.pem \
  --restore-root /tmp/agropipe-restore-drill
```

PASS требует в JSON result:

* `sqlite_quick_check: ok`;
* `audit_chain: valid`;
* `scanner.ok: true`;
* совпавшие `backup_id`, `server_commit`, `cipher_sha256`, `manifest_sha256`;
* ожидаемые `file_count`, RPO и measured approximate RTO.

Восстановленные данные находятся в `/tmp/agropipe-restore-drill/restored/payload/`. Source для drill только off-host ciphertext. Production `cases/` не используется.

## Восстановление после потери VM

1. Создать новую Server A VM по deployment docs и закрыть dashboard на loopback.
2. Восстановить точный Git release из origin или recovery Git bundle.
3. На отдельной trusted workstation расшифровать и проверить backup командой выше.
4. Остановить новые webhook writes до завершения authoritative restore.
5. Скопировать проверенные `payload/cases/`, ingress SQLite и dashboard audit на новую VM с владельцем service user и режимами `0700/0600`.
6. Восстановить секреты отдельно из approved secret source. Не брать их из data backup.
7. Установить systemd/nginx units по deployment docs.
8. Выполнить scanner, SQLite `quick_check`, audit verification и fingerprint до старта public webhook.
9. Запустить dashboard loopback-only, затем bot. Проверить отсутствие `SENDING`, active mutation и duplicate process.
10. Выполнить synthetic ingress smoke и новый off-host backup.

## Fail-closed

Изменённый или усечённый ciphertext, неверный certificate/private key, несовпавший manifest, лишний файл, повреждённый SQLite, audit chain или case contract завершают restore ненулевым кодом. При неуспехе указанный restore root очищается от недоверенного plaintext.

Нельзя обходить проверку ручной распаковкой и считать такой результат восстановлением.
