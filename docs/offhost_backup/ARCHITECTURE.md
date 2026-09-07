# P0.7D · архитектура off-host backup

## Цель и граница отказа

Потеря всей VM Server A и её диска не должна уничтожить authoritative state. Server A создаёт согласованный архив и шифрует его до передачи. Mac оператора самостоятельно забирает ciphertext в `/Users/Ouroboros/agropipe_backup/server_a_offhost`, расшифровывает только во временном каталоге, проверяет содержимое и сохраняет ciphertext вместе с квитанцией.

Mac и Server A находятся на разных физических хостах и в разных failure domain. Каталог `/home/nikita/backups` на Server A остаётся локальной быстрой копией, но disaster-safe не считается.

## Recovery set

В каждый снимок входят:

* `cases/` целиком, включая `_draft`, входные материалы, publication artifacts, approval и delivery markers;
* online snapshot `.state/webhook_ingress.sqlite3` через SQLite Backup API;
* `.state/dashboard_audit.jsonl` с проверенной hash chain;
* `payload/release/production.json` с точным Git commit и перечнем внешних секретов;
* `manifest.json` с файлами, размерами, SHA-256, состояниями кейсов, revision bindings, SQLite и scanner result.

Не входят `.env`, dashboard authentication environment, MAX credentials, SSH credentials и private encryption key. Обнаружение `.env`, `dashboard.env` или backup private key внутри `cases/` блокирует snapshot вместо скрытого включения секрета.

## Поток

1. Mac запускает `offhost_backup_pull.py`.
2. Через SSH Server A запускает `offhost_backup.py create`.
3. Server A берёт общий P0.7C case tree lock, отказывает при active mutation и копирует committed case tree.
4. SQLite создаёт online backup и выполняет `PRAGMA quick_check`.
5. Audit copy проходит полную проверку hash chain.
6. Checkout должен быть tracked-clean. Commit входит в manifest и receipt.
7. Plaintext bundle создаётся в закрытом temporary directory и шифруется CMS AES-256-GCM на публичный сертификат Mac.
8. Mac переносит ciphertext и receipt во временный каталог, сверяет размер и SHA-256, расшифровывает, проверяет manifest, все файлы, SQLite, audit и case scanner.
9. Только после PASS ciphertext и receipt публикуются атомарно в off-host destination.
10. Статус последнего verified backup атомарно сохраняется на Mac и передаётся в `.state/offhost_backup_status.json` Server A.
11. Retention применяется только после новой verified copy.

Plaintext bundle удаляется после проверки. Server A хранит не более трёх последних зашифрованных transfer objects как краткоживущий spool. Это не off-host storage.

## Отказоустойчивость

* overlap блокируется nonblocking file lock и завершается кодом `backup_already_running`;
* active case mutation блокирует snapshot;
* tracked-dirty production checkout блокирует snapshot;
* ошибка transfer, decrypt, checksum, manifest, SQLite, audit или scanner не обновляет `last_verified`;
* предыдущая verified copy не удаляется при неудачной попытке;
* dashboard показывает `OFF-HOST VERIFIED` только для существующего свежего verified status, иначе `LOCAL ONLY / NOT DISASTER SAFE`;
* status старше 26 часов считается stale.

## Команды

Создание на Server A:

```bash
.venv/bin/python offhost_backup.py create
```

Полный pull и verification на Mac:

```bash
.venv/bin/python offhost_backup_pull.py
```

Команды выводят только machine-readable результат и коды ошибок. Содержимое кейсов, ключи и SSH diagnostics в штатный лог не выводятся.

На Apple Silicon subprocess выбирает `/opt/homebrew/bin/openssl` до системного `/usr/bin/openssl`: встроенный LibreSSL не поддерживает необходимый CMS AES-256-GCM restore path. Путь можно явно задать через `AGROPIPE_OPENSSL`; на Linux используется доступный OpenSSL из `PATH`.
