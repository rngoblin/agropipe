# AGROSCAN R09.1 — Diagnostic Presentation Consistency

Дата: 12.10.2026. Controlled local implementation.

## Решение

**PASS для локального R09.1.** Воспроизводимый renderer gap устранён.
Полная допустимая offline-регрессия: **1939 passed, 1 deselected**, 375.52 s.
Все три safety-check — PASS: git tree, реальные cases и production-state не
изменились во время тестов. Вероятности больше не устанавливают диагноз в
клиентском представлении. Отсутствие подтверждающего поля контракта обработано
консервативным fallback; общие ограничения R09 остаются.

## Preflight

- HEAD: `75346770e70ac3a723cc9a3f98e6991cf5afa0c8`.
- Ветка: `r09-diagnostic-safety`; HEAD и ветка не менялись.
- Дерево содержит незакоммиченные изменения R09 и ранее созданные отчёты.
  Все 32 implementation hashes и 26 preexisting hashes из evidence R09 совпали.
- Прочитан `docs/diagnostic/R09_DIAGNOSTIC_SAFETY_REPORT.md`; исходный HOLD учтён.
- До правок сохранён SHA-256-снимок всех tracked/untracked файлов в
  `build/r09-1-presentation/baseline.json`.
- Сохранённый gap воспроизведён: ведущая версия 80, остаток 20,
  CHECK_REASONING = `[]`, mode = LIMITED, verdict = «Не установлен…»,
  `lead_established = true`, footer = «вид определён не по всем объектам».
  Доказательство: `build/r09-1-presentation/before.json`.

## Root cause и consumers

`version_rows.lead_established()` определял отделимость ведущей гипотезы по
существующим порогам 50 / 15 п.п. Это значение использовалось как установленность
диагноза. Ни прямое отрицание в verdict, ни достаточность исходных данных в этом
расчёте не участвовали.

| Consumer | Поведение после R09.1 |
|---|---|
| `version_rows.py` | Порядок и веса сохранены; прежнее правило ранга называется `lead_is_distinct`. Совместимый `lead_established` не подтверждает диагноз по весам |
| `reasoning/CHECK_REASONING.py` | Существующие проверки порядка, разрыва и admission сохранены без изменений |
| `llm_execution/normalization.py` | Использует прежний `canonical_order`; изменений нет |
| `build_case.build_footer` | Общий helper, никакого вывода «вид определён» из вероятностей |
| `template.render._canonical_report_view` | Общий статус, false для established и каждого objects_established |
| `_object_summary` / краткий лист | Ведущие названия и проценты сохранены; все гипотезы помечены как неустановленные |
| Полный HTML/PDF v2 | Карточка выводит общий статус; рамка подтверждённой версии не назначается по весам |
| Legacy v1 | Тот же статус в verdict и пересобранный footer, исходный дизайн сохранён |
| Dashboard | Собственного вычисления установленности нет: технические JSON-артефакты и ссылки на PDF точной публикации |
| `render_publication` | Вызывает исправленные full/list adapters; отдельной диагностической семантики нет |
| `llm_execution/evidence.py` | Упоминает `version_rows.py` в перечне исходников provenance; не вычисляет диагноз, не изменён |
| Screening | Отдельный преддиагностический контракт, нет объекта версий/lead_established; не изменён |

## Единое правило

`diagnostic_presentation.diagnostic_status()` — общий helper для presentation.
Он принимает валидированные данные, использует существующий `diagnostic_mode`
и возвращает временное значение. Новых persisted fields нет.

1. В действующем контракте нет надёжного признака подтверждённой причины,
   связанного с проверяемым основанием. Поэтому `established` всегда false.
   Наличие справочника, высокий SCORE, NORMAL, проценты и свободная фраза
   «подтверждено» не создают такой признак.
2. OBSERVATION_ONLY → «Недостаточно данных. Диагноз не установлен».
   Явное «недостаточно данных/наблюдений/материалов» также даёт этот статус,
   даже при высоком SCORE. Поддержаны соответствующие EN-фразы.
3. LIMITED → «Ограниченное заключение. Диагноз не установлен».
4. NORMAL с явным отрицанием или без отделимой ведущей версии →
   «Диагноз не установлен».
5. NORMAL с отделимой гипотезой и без явного отрицания →
   «Ведущая гипотеза. Диагноз не подтверждён». Это также консервативная обработка
   структурно читаемых legacy-данных; действующий admission R09 требует явную
   неопределённость для дифференциальных рядов.
6. При чтении case.json renderer пробует валидировать соседние extraction/score.
   Отсутствующие или невалидные файлы не дают разрешения повысить статус:
   нет extraction → недостаточно данных; нет SCORE → LIMITED при пригодных
   наблюдениях. Legacy case.json остаётся читаемым.

Вероятности, наблюдения, SCORE, принятый REASONING и case.json на диске не меняются.
Presentation adapter добавляет пояснение в копию verdict и пересобирает footer,
включая старые footer с небезопасной фразой. Ведущая гипотеза остаётся видимой в
таблицах с исходным весом. Старые пороги используются только для различения
рангов; новых порогов нет.

## Проверенная матрица

| Сценарий | Проверка | Ожидаемый вывод |
|---|---|---|
| Сохранённый R09 gap, 80% | CHECK_REASONING, build, view, footer, full/list HTML и извлечённый PDF-текст; RU/EN | LIMITED, диагноз не установлен |
| Тот же fixture, 95% | Та же цепочка, RU/EN | Высокий вес не подтверждает диагноз |
| Два объекта: первый 80/95, второй 33/22/15/10 | Общий view и краткий лист | Ни один объект не объявляется установленным |
| Близкие версии 45/40 | NORMAL evidence, структурный legacy case, full/list | Диагноз не установлен |
| Явно недостаточно наблюдений, гипотеза 80 | NORMAL evidence, full/list | Недостаточно данных |
| Нет SCORE / невалидный SCORE | Full/list с пригодным EXTRACTION | Ограниченное заключение |
| OBSERVATION_ONLY: непригодные кадры | CHECK_REASONING с cropcalc, full/list | Недостаточно данных |
| NORMAL с корректным принятым ответом | CHECK_REASONING с cropcalc, full/list | Никакого автоматического подтверждения |
| NORMAL с ведущей гипотезой 80 без отрицания | Структурно читаемый legacy case, full/list | Гипотеза, диагноз не подтверждён |
| Свободное утверждение «подтверждена лабораторией» | Legacy fallback, full/list | Presentation не присваивает confirmed |
| Legacy case без соседних артефактов и с утвердительным footer | Full/list и неизменность файла | Читается, footer пересобран консервативно |
| V1 fallback | Full/list HTML/PDF | Ограниченное заключение, без «вид определён» |
| Dashboard | In-process HTTP: страница кейса + скачивание обоих exact PDFs | JSON-значения сохранены, скачанные bytes совпадают с проверенными PDF |

Dashboard технически показывает JSON через `tojson` с Unicode escapes. Проверка
декодирует именно HTML-блок case.json и сверяет его поля. Клиентские диагнозы
доступны в тех же PDF; отдельной карточки диагностического статуса в dashboard нет.

## HTML/PDF и дизайн

- Новые regression tests создают реальные локальные PDF и проверяют текст через
  `pdftotext`, а не только возвращаемое значение helper.
- Во всех сценариях проверены обе формы. Для gap проверены RU и EN, 80 и 95.
- Осмотрены PNG всех шести страниц полного RU-примера и краткий лист;
  дополнительно первая страница полного EN-примера и краткий EN-лист.
- Gap RU: полный документ 6 страниц, краткий 1; EN: полный 5, краткий 1.
  Разница связана с имеющимся языковым представлением; перевод исходного REASONING
  не выполнялся. EN-проверки касаются локализованных статусов и шаблона.
- Фотографии в тесте — одноцветные синтетические заглушки. Production-фото не
  читались для новых probes. Размеры и размещение фото, CSS, page rules,
  размеры страниц и общий дизайн не изменены. В full-template заменено ровно
  одно выражение вывода текста; его manifest hash обновлён.
- На осмотренных страницах новые строки читаемы, обрезаний и наложений не выявлено.

## Проверки и воспроизводимость

Целевой набор до расширения матрицы: **54 passed**. Затем добавлены явная
недостаточность и HTTP-проверка dashboard. Итоговый полный прогон: **1939 passed, 1 deselected, 1 warning**
за 375.52 s, включая все **15 тестов R09.1**. Единственное предупреждение —
существующий StarletteDeprecationWarning о TestClient/httpx. Safety:

- `git_tree_unchanged: true`
- `real_cases_unchanged: true`
- `production_state_unchanged: true`

Первый targeted run выявил две ошибки тестового сравнения EN: `pdftotext -layout`
перемешивает соседние колонки в строке; обычный порядок чтения сохранил фразу.
Один повторный run аварийно завершился в native WeasyPrint/GC после серии рендеров
в одном интерпретаторе. Тесты переведены на отдельный процесс для каждой пары PDF;
production renderer и зависимости не менялись. Один предварительный full run
остановлен, чтобы добавить обнаруженную границу явной недостаточности; он не
используется как итоговое доказательство. Логи сохранены.

Запуск:

```sh
PYTHONPATH="$PWD:$PWD/build/r09-1-presentation/offline" \
R09_1_EVIDENCE_DIR="$PWD/build/r09-1-presentation" \
.venv/bin/python -m pytest -q \
  --ignore=tests/test_server_boundary_network.py \
  --ignore=tests/test_openai_live_eval.py \
  --ignore=tests/native_sdk \
  -k 'not test_tls_semantics_and_real_local_mtls_handshake' \
  --junitxml=build/r09-1-presentation/full.xml
```

`sitecustomize.py` запрещает socket.connect, socket.bind и getaddrinfo, в том числе
в дочерних Python-процессах. Исключены network/live/native-SDK проверки и реальный
локальный mTLS handshake. In-process TestClient не открывает сетевой сокет.

Evidence находится в `build/r09-1-presentation/`: baseline, before/after, implementation, verification,
targeted/full logs и JUnit XML, PDF/HTML/text probes, PNG visual QA и safety report.
Каталог ignored, в git не добавлялся.

## Изменённые файлы относительно начала R09.1

- `diagnostic_presentation.py` — единая клиентская семантика и footer.
- `version_rows.py` — отделение ранга гипотезы от подтверждения.
- `build_case.py` — footer через общий helper; ранее сделанные изменения R09 сохранены.
- `template/render.py` — evidence fallback и общие adapters full/list/v1.
- `template/zakluchenie.html.j2` — одно выражение диагностического текста.
- `template/canonical_template.json` — актуальный hash изменённого template.
- `i18n/ru.yaml`, `i18n/en.yaml` — три локализованных статуса.
- `fixtures/r09_1/reasoning_nut_80.json` — сохранённый R09 gap как отдельный fixture.
- `tests/test_diagnostic_presentation.py` — 15 regression-сценариев.
- `tests/test_footer_species.py`, `tests/test_undetermined_row.py`,
  `template/CHECK_lead_version.py` — прежние ожидания ранга отделены от статуса.
- `docs/diagnostic/R09_1_PRESENTATION_CONSISTENCY_REPORT.md` — этот отчёт.

## Совместимость и оставшиеся ограничения

1. REASONING, EXTRACTION, SCORE и Case schemas не менялись; legacy-файлы читаются.
   Проверки рангов и каноническая сортировка сохранены. Поведение старого helper
   `lead_established` намеренно стало консервативным; все repository consumers найдены.
2. Отдельного достоверного статуса по объекту нет: при разных весах нескольких
   объектов документ не может подтвердить ни один. Добавление source-bound
   confirmation contract требует отдельного задания.
3. Свободный текст legacy-артефакта сохраняется. Presentation не проверяет истинность
   его утверждений и не заменяет admission R09; ранее принятая категоричная фраза
   может остаться рядом с консервативной отметкой. Это не подтверждение helper.
4. Соседние evidence-артефакты уточняют ограниченность, но не дают права подтвердить
   диагноз. Если их нет или они невалидны, статус только ослабляется.
5. Уже сохранённые production PDF и исторические publication manifests не
   перегенерировались. Исправление действует при новой локальной сборке/рендере.
6. Общие ограничения R09 по свободному тексту, проверке источников и достоверности
   EXTRACTION остаются. PASS этой задачи не равен снятию всех ограничений R09.
7. WeasyPrint native crash сохранён в evidence; изоляция тестовых рендеров устраняет
   накопление native-состояния в pytest. Исправление native runtime вне R09.1.

A/B contracts и transport, provider routing, модели, production, веса SCORE
и наблюдения не менялись.
Paid LLM calls, commit, push, merge и deploy не выполнялись. После локальной
проверки работа останавливается.
