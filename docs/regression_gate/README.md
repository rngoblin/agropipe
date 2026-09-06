# Hermetic regression gate P0.1

Gate объединяет существующие проверки проекта в один pytest-runner и запускает их без доступа к production cases, state и внешним API.

## Быстрый старт

Из корня проекта:

```bash
.venv/bin/python -m pip install -r requirements-dev.txt
./scripts/test.sh
```

Команда возвращает ненулевой код при падении теста или при обнаружении изменения защищённых production-путей.

## Группы

```bash
./scripts/test.sh fast
./scripts/test.sh integration
./scripts/test.sh render
./scripts/test.sh privacy
./scripts/test.sh all
```

- `fast` – синтаксис, imports, extraction, reasoning, screening, i18n, scoring и crop calculation.
- `integration` – bot и dashboard с fake API и временным state.
- `render` – fixture schema, WeasyPrint, PDF artifacts и page-count инварианты.
- `privacy` – outbound package и удаление EXIF.

`all` является значением по умолчанию. Дополнительные аргументы pytest можно передать после имени группы, например:

```bash
./scripts/test.sh fast -x
```

## Изоляция и safety guard

Каждый тест, которому нужны записи, получает disposable workspace pytest. Через переменные окружения туда перенаправляются:

- `cases`;
- webhook log и временный state;
- dashboard thumbnail cache;
- heartbeat и другие тестовые маркеры.

Перед сессией и после неё gate сравнивает:

- полный `git status`, включая untracked-файлы;
- fingerprint содержимого и metadata всех tracked и видимых Git untracked-файлов;
- рекурсивный fingerprint реального `cases/`;
- `.env`, backup config, CA bundle, heartbeat/failure/disk/backup markers, geo cache, webhook log и dashboard cache.

Результат проверки записывается в `build/test-results/safety.json`. JUnit-отчёт записывается в `build/test-results/junit.xml`. Каталог `build/` исключён из Git.

## Зависимости

- Python 3.10 или новее;
- зависимости из `requirements-dev.txt`;
- для render-группы: системные библиотеки WeasyPrint и утилиты Poppler `pdfinfo`/`pdftotext`.

Если render-зависимость отсутствует, тест завершается явной ошибкой с именем отсутствующего компонента. CI устанавливает эти зависимости перед запуском.

## Сеть и внешние сервисы

Gate не вызывает OpenAI, Anthropic, Telegram, геокодирование, погоду или другие внешние сервисы. Bot-сценарии используют локальный `FakeAPI`. Сетевой доступ не является условием тестового запуска.

## Политика фикстур

- Канонические входы хранятся в `fixtures/` и `experiments/visual-v2/fixtures/`.
- Новые фикстуры должны быть синтетическими или обезличенными и не должны содержать токены, контакты, реальные вложения или данные клиента.
- Бинарные фотографии для EXIF/render/outbound создаются во время теста в sandbox.
- Реальные `cases/` запрещено использовать как источник или test workspace.
- Существующие `fixtures/photos/` являются пустыми placeholders и пригодны только для проверок имён и ссылок.

Подробная карта проверок находится в [TEST_INVENTORY.md](TEST_INVENTORY.md).

## CI

Workflow `.github/workflows/regression-gate.yml` выполняет тот же `./scripts/test.sh` на каждом push и pull request и сохраняет JUnit и safety reports как artifacts.

## Границы P0.1

В gate намеренно не входят API OpenAI/Anthropic, `LLMExecutor`, Server B, распределённое хранение/state, intake refactor и изменения промптов или предметной логики. Provisioning из `setup.sh` и ручной pixel-diff также не запускаются внутри hermetic gate.
