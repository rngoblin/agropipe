# P0.7D · результаты проверки

Дата: 07.09.2026.

## Локальная реализация

Целевой набор `tests/test_offhost_backup.py` и dashboard control-plane tests проверяет:

* настоящий OpenSSL CMS AES-256-GCM encrypt/decrypt;
* полный recovery set и отсутствие repository secrets;
* SQLite online snapshot и `quick_check`;
* audit hash chain и case scanner;
* active mutation и secret material fail-closed;
* modified ciphertext и truncated ciphertext fail-closed;
* GCM authentication при переписанном внешнем receipt hash;
* wrong private key и wrong recipient certificate fail-closed;
* сохранение прошлого `last_verified` после ошибки;
* retention;
* dashboard states `LOCAL ONLY / NOT DISASTER SAFE`, `OFF-HOST VERIFIED` и stale.

Результат целевого запуска до production deployment: `20 passed`, одно известное Starlette deprecation warning.

Первая production attempt завершилась fail-closed до transfer. Она выявила два дефекта: temporary transfer directory создавался вне разрешённого destination, а общий `atomic_publish_generated` не применял заявленный file mode к output внешнего генератора. В production ciphertext был `0664` вместо `0600`. Temporary directory перенесён внутрь destination, примитив теперь делает `fchmod` до fsync, добавлен regression test на mode. Неуспешная попытка не создала off-host copy и не обновила `last_verified`.

После всех исправлений полный hermetic regression gate: `248 passed`, одно известное Starlette deprecation warning, 34,90 секунды. Safety report: Git tree, реальные `cases/` и production state не изменились.

## Production backup и restore drill

Server A checkout: `3fafd56026f679a21fe3bf27ef08d57b4ea1bc97`, tracked-clean.

Первая полностью успешная copy:

* backup ID: `agropipe_20260907T073844Z_4bc19854`;
* destination: `operator_mac_off_host`, `/Users/Ouroboros/agropipe_backup/server_a_offhost`;
* encrypted size: 44 224 bytes;
* Server A snapshot/encryption: 2,250 секунды;
* off-host transfer: 6,399 секунды;
* decrypt and full verification: 0,049 секунды;
* полный scheduled-path цикл: 11,080 секунды;
* RPO при первой verification: 6,230 секунды;
* SQLite: `quick_check=ok`;
* audit chain: valid;
* scanner: clean;
* file count: 12;
* local ciphertext, receipt и status: `0600`;
* private key files на Server A: 0.

Isolated restore выполнен из этого off-host ciphertext в disposable `/private/tmp` root. Production `cases/` источником не использовался. Повторная проверка дала: 12 files, SQLite `ok`, audit valid, scanner clean, expected TEST case и `_draft` present, RPO на момент drill 50,966 секунды, verification RTO 0,020 секунды, wall time 0,12 секунды. Disposable plaintext root после фиксации результата перенесён в закрытую Корзину текущего пользователя.

На копиях production object:

* modified ciphertext: `cipher_hash_mismatch`, RC 1;
* truncated ciphertext: `cipher_size_mismatch`, RC 1;
* wrong private key при правильном certificate: `decrypt_failed`, RC 1.

До и после backup fingerprints production `cases/` и `_draft` совпали: `b968a581...b1486e` и `bd9d62ec...00a9d`. `SENDING=0`, `STUCK=0`, active mutation 0. Изменился только ожидаемый `.state/offhost_backup_status.json` и encrypted spool.

После добавления точного `compressed_size` создана финальная copy на production commit `c3383373dbf08a7e4b9a57f53d26978291f96add`:

* backup ID: `agropipe_20260907T074409Z_55de2aed`;
* compressed size: 43 653 bytes;
* encrypted size: 44 214 bytes;
* Server A snapshot/encryption: 2,354 секунды;
* off-host transfer: 6,040 секунды;
* decrypt and full verification: 0,043 секунды;
* полный цикл: 10,676 секунды;
* RPO при verification: 5,870 секунды;
* SQLite, audit, scanner: PASS;
* retention после публикации: 2 verified copies сохранены, 0 удалено.

## Automation и independent recovery path

Hourly LaunchAgent и encrypted iCloud key recovery export установлены интерактивно через `deploy/mac/install_offhost_backup.sh`, без передачи passphrase автоматизированному процессу.

Первый интерактивный install создал и проверил encrypted recovery key, но остановился на Git bundle: raw commit не является export ref для `git bundle create`. Resumable installer сохраняет существующий key, проверяет его повторно и создаёт bundle из `refs/heads/main`. Второй install подтвердил bundle `b899175ec9dd325958e30b12dba086c467d793d7`, public certificate и encrypted key в iCloud, все файлы `0600`, plist valid и hourly LaunchAgent зарегистрирован.

Первый `RunAtLoad` получил SIGTERM из-за немедленного повторного `kickstart -k`. Установщик исправлен: `RunAtLoad` остаётся единственным стартом после bootstrap. Следующая принудительная попытка честно сохранила прежний `last_verified`, но завершилась `decrypt_failed`: минимальное launchd environment выбрало системный LibreSSL 3.3.6 вместо Homebrew OpenSSL 3.6.3. Backup runtime теперь выбирает поддерживаемый Homebrew OpenSSL на macOS независимо от `PATH`.

Контрольный automatic run после исправления:

* LaunchAgent: registered, interval 3600 seconds, runs 3, last exit code 0;
* backup ID: `agropipe_20260907T075621Z_d96f6f89`;
* Server A commit: `a2608253feb98c52dad9e84913405e04a95706c9`;
* compressed size: 43 650 bytes;
* encrypted size: 44 211 bytes;
* snapshot/encryption: 2,547 секунды;
* transfer: 5,902 секунды;
* verification RTO: 0,133 секунды;
* полный цикл: 10,683 секунды;
* observed RPO: 5,706 секунды;
* SQLite, audit, scanner: PASS;
* retention: 3 verified copies, 0 deleted;
* dashboard parser: `verified`, `safe=True`, destination `operator_mac_off_host`;
* production `cases/` и `_draft` fingerprints неизменны;
* pending ingress, `SENDING`, `STUCK`, active mutation: 0;
* private key files на Server A: 0.

P0.7D Definition of Done: PASS. Server B и OpenAI не использовались.
