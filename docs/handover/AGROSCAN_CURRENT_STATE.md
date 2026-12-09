# AGROSCAN — текущее состояние на 2026-10-13

Аудит выполнен локально и только на чтение. Метки: **VERIFIED** — проверено в рабочей копии или в указанном отчёте; **INFERRED** — вывод из проверенных признаков; **UNKNOWN** — не проверялось или недоказуемо без дополнительных разрешённых действий.

## 1. Executive summary

**VERIFIED.** Ветка `r09-diagnostic-safety`, HEAD `75346770e70ac3a723cc9a3f98e6991cf5afa0c8`. Рабочая копия содержит 31 modified, 0 staged, 42 untracked файла, 0 deleted. Upstream для ветки не задан. Есть существенные незакоммиченные результаты R09/R09.1, отчёт R10-A, тесты/fixtures и другие R08 отчёты; их нельзя терять при синхронизации.

**VERIFIED.** R09 остаётся HOLD как общая гарантия безопасности. R09.1 имеет локальный PASS по отчёту с результатом 1939 passed / 1 deselected; в этой передаче прогон не повторялся. R10-A — архитектурный baseline READY для отдельного R10-B, но HOLD для treatment-ready и production. Никакой следующий пакет не реализован этим аудитом.

**UNKNOWN.** Реальная доступность Dashboard не проверялась. Владелец ранее сообщил, что проблема решена; здесь сервис не запускался. Удаление/архивирование не выполнялось. Следующий пакет: **R10-H2 cleanup & Git sync**, только после отдельного разрешения и решения владельца по инвентарю.

## 2. Git и рабочее дерево

| Поле | Факт |
|---|---|
| Ветка / HEAD | **VERIFIED:** `r09-diagnostic-safety` / `75346770e70ac3a723cc9a3f98e6991cf5afa0c8` |
| Upstream | **VERIFIED:** отсутствует (`git rev-parse @{u}` сообщает, что upstream не настроен) |
| Изменения | **VERIFIED:** modified 31; staged 0; untracked 42; deleted 0 (файловый подсчёт `--untracked-files=all`) |
| Операции Git | **VERIFIED:** отсутствуют маркеры merge, cherry-pick, revert, rebase-merge и rebase-apply |
| Секреты | **VERIFIED, ограниченный поиск:** в путях изменений не найдено имён, похожих на `.env`, PEM/key, secret или token. Содержимое секретов не читалось; это не полный секрет-скан. |
| Удалённая актуальность | **UNKNOWN:** fetch запрещён заданием, поэтому refs remote не сверялись с сервером |

**VERIFIED.** Ветка без upstream не доказывает, что её HEAD является актуальным удалённым базисом. Локальная ветка `codex/r08-ronly-successor` указывает на тот же HEAD и отображает tracking ref `origin/codex/r08-ronly-successor`; `main` и `feature/dashboard` также имеют локальные tracking refs. Это только локальные refs, не свежесть remote. Назначение веток читается по именам и заголовкам коммитов; не все локальные ветки имеют upstream.

**VERIFIED.** Важные незакоммиченные результаты, которые нужно сохранить: `diagnostic_policy.py`, `diagnostic_evidence.py`, `diagnostic_presentation.py`; изменения `build_case.py`, `gaps.py`, `version_rows.py`, EXTRACTION/REASONING/SCORE и PDF templates; R09/R09.1 отчёты и tests; fixtures `fixtures/r09/`, `fixtures/r09_1/`, `fixtures/eval/r09/`; `AGROSCAN_ARCHITECTURE_AUDIT.md`; R08 отчёты в `docs/openai_migration/`. Подробный перечень даёт `git status --short --untracked-files=all` на этом baseline. Новые handover-файлы ниже создаются этим заданием.

## 3. Архитектура и существенные дельты

| Component | Expected | Actual | Status | Evidence |
|---|---|---|---|---|
| Diagnostic admission | Evidence-aware режим и запрет неподтверждённых назначений | Реализованы локальные проверки в `diagnostic_evidence.py`, `diagnostic_policy.py`, `reasoning/CHECK_REASONING.py`; отчёт сохраняет ограничения свободного текста и HOLD | VERIFIED; общий R09 HOLD | `docs/diagnostic/R09_DIAGNOSTIC_SAFETY_REPORT.md`, §§ «Реализованная политика», «Известные ограничения» |
| Diagnostic presentation | Вес версии не должен превращаться в установленный диагноз | R09.1 описывает единое правило и исправленный renderer gap; локальный отчёт PASS и 1939 passed / 1 deselected | VERIFIED по отчёту, тесты не повторялись | `diagnostic_presentation.py`, `version_rows.py`, `template/CHECK_lead_version.py`, `docs/diagnostic/R09_1_PRESENTATION_CONSISTENCY_REPORT.md` |
| Knowledge architecture | Разделение CropIdentity, DiagnosticProfile, CalculationCapability, ProductRegistry; deterministic resolver | Только архитектурный документ, без R10-B loader/resolver и активных профилей | VERIFIED: design-only | `docs/diagnostic/R10_A_KNOWLEDGE_ARCHITECTURE.md`, §§ 1, 16, 19 |
| Product registry / treatment | Проверенные источники, applicability и отдельный treatment contract | Локальный подтверждённый набор регистрационных применений не найден при прошлой ограниченной проверке R10-A/V2/V3; реестр и подтверждения отсутствуют | VERIFIED в пределах локальной проверки; market-wide наличие UNKNOWN | `docs/diagnostic/R10_A_KNOWLEDGE_ARCHITECTURE.md` §§ 13, 18–19; V2/V3 reports |
| One-page renderer | Prototype only; не production integration | V1/V2/V3 лежат в ignored `build/`; их отчёты фиксируют локальную компоновку. Production renderer и contracts этими прототипами не заменены | VERIFIED | `build/one_page_prototype/prototype_report*.md`, `build/one_page_prototype_v3/prototype_report.md`, R10-A § 6 |

**VERIFIED.** R10-A исследовал существующие кейсы, справочники, pipeline и прототипы; этот handover не пересматривает архитектуру. В отчёте R10-A предложен R10-B как локальный knowledge foundation без новых RAG/DB/LLM стадий. Это предложение не означает разрешение на реализацию.

## 4. Реестр статусов R09–R12

| Пакет | Проектирование | Локальная реализация / тесты | Принятие / deploy |
|---|---|---|---|
| R09 | Ограничения описаны | Реализованы локально; отчёт перечисляет тесты и воспроизводимые ограничения | **HOLD** как полная гарантия; production acceptance/deploy не заявлены |
| R09.1 | Presentation rule описано | Исправление локально; отчёт фиксирует 1939 passed, 1 deselected и 15 тестов R09.1 | **PASS** только для локального пакета; production transition не заявлен |
| R10-A | Завершён архитектурный аудит | Документация только; новых runtime-компонентов нет | **READY** для отдельного согласования R10-B; treatment/production **HOLD** |
| R10-B | Спецификация в R10-A | Не начат: проверенных локальных новых knowledge contracts/loader/resolver не найдено | Не принят, не deployed |
| R10-C | План зимней пшеницы есть | Не начат как пакет реализации | Не принят, не deployed |
| R10-D | План Product Registry / treatment есть | Не начат как пакет реализации; verified product dataset отсутствует | Не принят, не deployed |
| R11 / V4 | R10-A и handover описывают report view; V1–V3 — отдельные прототипы | V4 не реализован; production one-page report не подтверждён | Не принят как production-пакет, не deployed |
| R12 | План SLA/измерений есть | Реализация пакета не подтверждена | Не принят, не deployed |

Последние две колонки означают состояние по проверенным локальным документам и признакам, а не независимую проверку production.

## 5. Dashboard

**VERIFIED.** Код находится в `dashboard/` (включая `dashboard/app.py`, auth, lifecycle, services, templates). `RUNBOOK.md:874–892` рекомендует локальную изолированную проверку через `.venv/bin/python CHECK_dashboard.py` и объясняет запуск uvicorn через `python -m`; установка зависимостей на сервере описана в `docs/dashboard_v2/DEPLOYMENT.md` через `requirements-server-a.txt`. Сервис и сеть не запускались.

**UNKNOWN.** Реальная доступность Dashboard. Учтено сообщение владельца, что прежняя проблема решена; новый инцидент не заявляется. В незакоммиченных изменениях присутствует `tests/test_dashboard_privacy_clearance.py`; его связь с текущей R09/R10 работой и включение в конкретный пакет не выводятся по одному факту изменения.

## 6. Cleanup inventory — только кандидаты

Размеры ниже — локальный `du -sh` для групп. `build/` игнорируется Git по `.gitignore:18`; это не означает, что артефакты ненужны. Внешние/удалённые ссылки не проверялись.

| Path | Type | Size | Tracked/Untracked | References | Recommendation | Reason |
|---|---|---:|---|---|---|---|
| `build/one_page_prototype/` (V1/V2, `_work*`, исходники и previews) | исторические прототипы и QA | 24M | ignored, не tracked | Прямые ссылки из R10-A §§ 6/указателя и собственных `prototype_report*.md` | **ARCHIVE** после решения владельца и принятия V4 | Историческая база сравнения и воспроизводимые скрипты; не удалять сейчас |
| `build/one_page_prototype_v3/` и `_work/` | последний локальный прототип, audit/trace | 14M | ignored, не tracked | `docs/diagnostic/R10_A_KNOWLEDGE_ARCHITECTURE.md`; собственный отчёт, inventory, trace | **KEEP** | Самый свежий прототип и доказательства выбора кейса/ограничений |
| `docs/diagnostic/R09*`, `R10_A*` | результаты аудитов | 176K суммарно | untracked | Ссылаются друг на друга и на implementation; handover и backlog | **KEEP** | Единственная подробная фиксация решений и приёмки; обязательный baseline |
| `fixtures/r09/`, `fixtures/r09_1/`, `fixtures/eval/r09/` | тестовые regression fixtures | 56K суммарно | untracked | R09/R09.1 отчёты и `tests/test_diagnostic_*.py` | **KEEP** | Нужны для воспроизводимости локальных safety/presentation checks |
| `docs/openai_migration/*R08*` и соседние новые audit/decision reports | незакоммиченная история R08 | размер отдельно не измерялся | untracked (42 untracked-файла всего в рабочей копии, включая иные пути) | По выборочному текстовому поиску часть ссылается друг на друга; полный граф зависимостей не строился | **UNKNOWN** | Не архивировать по возрасту/имени: требуется определить владельца и связь с незавершёнными R08 результатами |

Распределение по строкам inventory: **KEEP 3; ARCHIVE 1; DELETE_CANDIDATE 0; UNKNOWN 1**. Не обнаружено основания безопасно рекомендовать удаление. Архивирование — только рекомендация, никакие файлы не перемещались.

## 7. Спецификация будущего V4, без реализации

**VERIFIED — требования handover и R10-A.** V4 должен занимать ровно одну страницу A4 и содержать ровно четыре реальные фотографии сразу под заголовком. Диагностический статус и неопределённость должны следовать R09/R09.1; показать основные наблюдения и три приоритетных действия. Раздел «Основания» не выводить. Блок «Препараты и схема защиты» должен различать отсутствие назначения, недостаточность данных и отсутствие проверенных вариантов. При отсутствии подтверждённого registry record показать корректное сообщение, а не пустую таблицу. Любой вариант должен иметь проверяемые источник, юрисдикцию регистрации, дату проверки и условия применимости; он не является назначением обработки.

Не выдумывать диагнозы, торговые названия, действующие вещества, нормы, сроки ожидания или регистрационный статус. Не трактовать legacy `ai` строки и коммерческие каталоги как доказательство регистрации. Сохранять существенные ограничения; не дублировать отсутствующие фотографии и не сжимать текст до нечитаемости ради одной страницы. Проверить PDF фактическим извлечением текста, число/геометрию страниц и фотографий, а также визуальный PNG preview. Минимальный будущий шаг — отдельная спецификация и review view-model/template, только после отдельного разрешения; renderer, contracts и production здесь не изменялись.

## 8. Риски и блокеры

- **VERIFIED:** отсутствующий upstream мешает определить базис безопасного sync; remote-состояние неизвестно.
- **VERIFIED:** 73 файловых изменений (31 modified + 42 untracked); потенциальная потеря локальных материалов — главный риск.
- **VERIFIED:** R09 общий safety HOLD; локальные тесты не доказывают семантическую безопасность произвольного текста.
- **VERIFIED:** нет подтверждённого локального Product Registry; country of registration и актуальный официальный регламент для кейсов не установлены.
- **UNKNOWN:** актуальность remote refs и доступность Dashboard.
- **VERIFIED:** V1–V3 — build-прототипы, не production acceptance.

## 9. Предлагаемая безопасная синхронизация Git (не выполнялась)

1. Владелец сначала просматривает полный status и решает судьбу каждого изменения и группы cleanup inventory; никаких автоматических discard/cleanup.
2. После отдельного разрешения создать внешний проверяемый snapshot всех modified/untracked материалов и зафиксировать его контрольные суммы; не полагаться только на stash.
3. Отдельным разрешением получить свежие remote refs, поскольку upstream текущей ветки отсутствует; определить целевую ветку и сравнить merge-base и коммиты локально. До этого не выбирать merge/rebase.
4. Владелец утверждает конкретное направление и способ синхронизации. Выполнить только его на отдельной ветке/копии, без reset/clean и без потери snapshot.
5. Сверить diff/status с исходным снимком, выполнить только согласованные проверки, проверить R09/R09.1/R10-A и остановиться на review checkpoint до commit/push.

На этом аудите ни один пункт не выполнялся; сеть и Git write-команды не использовались.
