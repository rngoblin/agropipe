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

Полный hermetic regression gate: `246 passed`, одно известное Starlette deprecation warning, 33,87 секунды. Safety report: Git tree, реальные `cases/` и production state не изменились.

Фактический production backup, off-host restore drill, RPO/RTO и негативные production-copy tests фиксируются в этом файле после выполнения. До этого P0.7D не считается закрытым.
