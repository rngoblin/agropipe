# Состав публикации v7 и проверка безопасности — 02.12.2026

Этот файл фиксирует исходную передачу. Stage 1 добавляет независимый workflow `V7 offline gate` с сохранением общего `Regression gate`. Локальная приёмка Stage 1 не изменяет опубликованные ревизии или результаты GitHub Actions.

Назначение: приватный https://github.com/rngoblin/agropipe, существующий `origin`.
Ветки для передачи: `feature/agroscan-v7` (включает исходный `4ec2393` и handoff) и `codex/open-beta-hotfix` (`12b81869e832fc7e04408f7f6f72b7cae39ab59c`). Сохранены предки и история; main не изменяется. Push — обычный, без force и без всех refs/tags.

## Проверки

- До документального коммита: Gitleaks 8.30.1, вся достижимая история двух веток, **422 коммита**, ~11.32 MB текста изменений.
- 15 первоначальных срабатываний проверены: 9 SHA-256 исходных файлов в BASELINE_EVIDENCE (сверены с blob указанного source commit), 4 строки обнуления API переменных, 1 synthetic test secret, 1 REPLACE-шаблон. Это не действующие credentials. После исключения только этих точных fingerprints — 0 оставшихся срабатываний. Raw reports не добавлены в репозиторий.
- По именам всех достижимых объектов не обнаружено `.env`, runtime `.db/.sqlite`, private key/PEM/secret-directory. `.env.example` — шаблоны, не реальные env.
- Фотоматериалы tracked tree: синтетические eval fixtures с генератором, пустые legacy placeholder JPG, синтетические v7 PDF/image samples, публичный NASA test image с provenance. Runtime output, cases и приватные данные не добавлялись.
- Повторные проверки: v7 **226 unittest PASS**; legacy open_beta hotfix **6 pytest PASS**. Есть предупреждение Starlette/httpx, не test failure. Полная legacy suite и серверные тесты сейчас не запускались.
- Git diff whitespace check PASS. Усилен `.gitignore` для env/secrets/SQLite/keys; это дополнительная защита новых файлов, не замена проверки истории.

## Границы

Не включались незакоммиченные эксперименты другого checkout, runtime DB/env/фотографии клиентов. Не менялись production, webhook, Server B, бюджетная authority/HOLD. Новых paid calls и MAX sends — 0.
Сканер не является математическим доказательством отсутствия любого секрета; конкретные найденные совпадения проверены, опасные типы файлов отдельно исключены. Включение новых веток требует такой же проверки.

## Проверка результата push

Сравнить локальные SHA с GitHub (read-only):

```sh
git rev-parse feature/agroscan-v7 codex/open-beta-hotfix
git ls-remote --heads origin feature/agroscan-v7 codex/open-beta-hotfix
```

Ссылки на handoff: [состояние](V7_PARTNER_HANDOFF_2026-12-02.md), [backlog](V7_PARTNER_BACKLOG.md), [staging](V7_STAGING_RUNBOOK.md).
Доступ партнёру к private GitHub/SSH выдаётся отдельно его учётной записи; приглашения в этой задаче не отправлялись.

## Публичный Qwen Release Candidate — 03.12.2026

Репозиторий стал публичным после исходной передачи. У шести неопубликованных коммитов сохранены деревья и сообщения, у пяти удалены личные данные из метаданных автора и коммитера. Исходная цепочка сохранена локально. Публикуется только `feature/agroscan-v7` fast-forward. Пакет Stage 9 включает открытые изображения с атрибуцией и лицензиями. Сценарий закрытой приёмки и текущие блокеры описаны в [протоколе Qwen RC](V7_QWEN_RC_ACCEPTANCE.md).
