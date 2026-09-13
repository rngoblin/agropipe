# Инвентаризация проверок P0.1

Дата фиксации: 2026-09-06.

## Подключённые проверки

| Проверка | Группа | Что покрывает | Побочные эффекты | Внешняя сеть | Зависимости | Режим в gate |
|---|---|---|---|---|---|---|
| `CHECK_CROPCALC.py` | fast | Расчёт норм внесения и инварианты CropCalc | Нет | Нет | Python, YAML | Запускается на репозиторных JSON-фикстурах |
| `extraction/CHECK_EXTRACTION.py` | fast | Схема и ожидаемые поля извлечения | Нет | Нет | Python | Запускается на трёх наборах фикстур |
| `reasoning/CHECK_REASONING.py` | fast | Формирование агрономического заключения | Нет | Нет | Python | Запускается на трёх наборах фикстур |
| `screening/CHECK_SCREENING.py` | fast | Русский screening и маршрутизация | Нет | Нет | Python | Запускается на фиксированном наборе |
| `i18n/CHECK_EN.py` | fast | Английская локализация reasoning | Нет | Нет | Python, YAML | Запускается на фиксированном наборе |
| `screening/CHECK_EN_SCREENING.py` | fast | Английский screening | Нет | Нет | Python | Запускается на фиксированном наборе |
| `SCORE.py` + `CROPCALC.py` | fast | Реальный офлайн-проход двух стадий | Только во временном каталоге | Нет | Python, YAML | Вход и выход размещаются в sandbox |
| `CHECK_bot_draft.py` | integration | Webhook, команды, очередь, вложения, guard путей | Только во временном каталоге | Нет, используется `FakeAPI` | FastAPI, Pillow | Лог, cases и state перенаправлены в sandbox |
| `CHECK_dashboard.py` | integration | API dashboard, превью и кеш миниатюр | Только во временном каталоге | Нет | FastAPI, Pillow | Cases и thumbnail cache перенаправлены в sandbox |
| `CHECK_outbound.py` | privacy | Сборка пакета, manifest, токен, privacy-маркеры | Только во временном каталоге | Нет | Pillow | Требует явный `AGROPIPE_CASES_DIR` |
| `CHECK_photo_exif.py` | privacy | Удаление EXIF после обработки изображений | Только во временном каталоге | Нет | Pillow | Использует синтетический JPEG с EXIF |
| `experiments/visual-v2/CHECK_fixtures.py` | render | Строгая схема визуальных фикстур | Нет | Нет | Pydantic | Читает только репозиторные фикстуры |
| `template/CHECK_executor.py` | render | Рендер cover/list, PDF, лимит list в одну страницу | Только во временном каталоге | Нет | WeasyPrint, Poppler | Выход размещается в sandbox |
| `template/CHECK_artifacts.py` | render | Полный комплект PDF/HTML и маркеры review | Только во временном каталоге | Нет | WeasyPrint, Poppler | Cases и изображения подготавливаются в sandbox |
| Проверка импорта и синтаксиса | fast | Импорт ключевых модулей и разбор Python-файлов | Нет | Нет | Python | Реализована в pytest-обвязке |
| `tests/test_date_resolution.py` | integration/render | EXIF-first timing contract, fallback, mismatch и согласованность downstream/report | Только во временном каталоге | Нет | Pydantic, WeasyPrint | Четыре обезличенные fixture-сценария |
| `tests/test_privacy_redaction_stage.py` | privacy | Детерминированная редакция организаций/лиц/контактов/локаций, AUTO_CLEAR/hold evidence, post-materialize scan, immutable originals и provenance chain | Только во временном каталоге | Нет | Pydantic, Pillow | Синтетический identity/agronomy corpus; historical replay только на созданной тестом копии |

## Проверки, не включённые как отдельные команды

| Объект | Причина | Что покрывает вместо него |
|---|---|---|
| `setup.sh` | Это provisioning: устанавливает пакеты, шрифты, обращается к сети и создаёт `_smoke` в `cases/` | Импорт, native dependency check и изолированные render-тесты |
| `experiments/visual-v2/render.py` | По умолчанию пишет в постоянный `experiments/visual-v2/out` | Его функции вызываются через `template/CHECK_executor.py` во временном каталоге |
| `experiments/visual-v2/compare.sh` | Ручная визуальная сверка существующих PDF, не детерминированный автоматический критерий | Строгая схема, PDF page count и artifact checks |
| Геокодирование, погода, транскрибация | Требуют внешней сети и не относятся к локальному P0.1 gate | Отложено за пределы P0.1 |
| OpenAI/Anthropic и `LLMExecutor` | Явно исключены из текущего этапа | Не вызываются и не подменяются скрытыми интеграциями |

## Канонические фикстуры

| Набор | Назначение | Статус для CI |
|---|---|---|
| `fixtures/extraction_*.json`, `score_*.json`, `cropcalc_*.json`, `reasoning_*.json` | Extraction, scoring, crop calculation, reasoning | Разрешены: структурированные репозиторные данные без секретов и контактных идентификаторов |
| `fixtures/screening_*.json` | RU/EN screening | Разрешены |
| `experiments/visual-v2/fixtures/*.json` | Проверка схемы и визуального рендера | Разрешены как существующие тестовые данные; устаревшие абсолютные URI изображений не используются |
| `fixtures/photos/*` | Проверка ссылочной целостности имён файлов | Разрешены, но это нулевые placeholders, не эталон реальных изображений |
| `fixtures/regression/outbound_case/intake.md` | Privacy/outbound сценарий | Разрешён: специально обезличенный синтетический intake |
| JPEG, создаваемые pytest во время запуска | EXIF, outbound и render | Разрешены: синтетические изображения создаются только внутри sandbox |
| Строки в `tests/test_privacy_redaction_stage.py` | Organization/person/mixed/false-positive/unresolved privacy | Разрешены: вымышленные имена, организации, контакты и credential sentinel; реальные case bytes не используются |

Gate не читает и не копирует содержимое реальных `cases/`. Для проверок, которым нужна структура дела, данные собираются из репозиторных фикстур в новом временном каталоге.

## Исправленные опасные места

- `CHECK_bot_draft.py` больше не создаёт пробный файл в реальном `cases/`.
- `bot.py` допускает перенаправление webhook-лога в sandbox, сохраняя прежнее production-значение по умолчанию.
- кеш dashboard перенаправляется через `AGROPIPE_THUMB_CACHE_DIR`.
- `CHECK_outbound.py` и `template/CHECK_artifacts.py` требуют явный тестовый `AGROPIPE_CASES_DIR`.
- `template/CHECK_executor.py` проверяет, что list PDF занимает ровно одну страницу.
