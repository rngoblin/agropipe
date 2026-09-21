# AUDIT · изменения после отсутствия владельца

Дата аудита: 2026-09-15. Режим: только чтение. Код, промпты, кейсы и история не
менялись; единственный записанный в репозиторий файл – этот. Рендеры и прогоны
проверок выполнялись во временных каталогах, защитный снимок гейта подтвердил:
рабочее дерево, `cases/` и прод-состояние не изменились (`SAFETY PASS` ×3).

## Граница (шаг 1)

**Все 277 коммитов подписаны одной git-идентичностью** (`rngob1in`), поэтому
по автору границу не провести. Она восстановлена по трём независимым признакам,
которые меняются в одной точке:

:- | до границы | после границы
:- | :- | :-
язык сообщений | русский, «Очередь N, задача M», «Блок N (AUDIT4)» | английский conventional commits (`fix:`, `feat:`, `docs:`)
трейлер `Co-Authored-By: Claude Sonnet 5` | у большинства коммитов | ни у одного
ассистент | Claude Code | судя по worktree `~/Documents/Codex/2026-09-13/.../p1_2b_r7/source` – Codex

- **Последний коммит владельца:** `1647df2` · 2026-09-06 13:19 · «Merge feature/outcome-and-health».
- **Первый коммит второго участника:** `8faad85` · 2026-09-06 17:19 · «fix: add hermetic gate and unify survey dates».
- **После границы:** 105 коммитов на `main` (2026-09-06 … 2026-09-14, последний `039d774`), из них 3 merge. Всё запушено: `origin/main` = `main`.
- **Объём:** 384 файла, +76 202 / −2 071 строк; 332 добавлено, 50 изменено, 2 удалено (`template/TEMPLATE_MAX.pdf`, `template/TEMPLATE_MIN.pdf`).
  - код, конфиги, шаблоны, промпты: 171 файл, +35 380 / −2 071;
  - `docs/` + `tests/` + `fixtures/`: 213 файлов, +40 822.
- **Новые подсистемы:** `server_boundary/` (7,8 тыс. строк), `llm_execution/` (2,7 тыс., в т.ч. `openai_provider.py`), `evals/` (2,4 тыс., в т.ч. `live_openai.py`), `dashboard/` (+5,8 тыс.: auth, privacy, lifecycle), `deploy/server-a`, `deploy/server-b`, `artifact_contracts.py`, `case_state.py`, `state_atomicity.py`, `webhook_ingress.py`, `owner_test_e2e.py`, `owner_workflow.py`, `offhost_backup*.py`, `media_retention.py`, `.github/workflows/regression-gate.yml`, `PROJECT_CONTEXT.md`, `PROJECT_HANDOFF.md`.
- **Изменены ключевые файлы владельца:** `extraction/EXTRACTION_2.0.md`, `reasoning/REASONING_2.0.md`, `extraction/CHECK_EXTRACTION.py`, `reasoning/CHECK_REASONING.py`, `reasoning/SCORE.py`, `template/case_schema.py`, `template/render.py`, `template/zakluchenie.html.j2` (+429 / −978, заменён целиком), `build_case.py`, `intake.py` (+1262), `bot.py` (+677), `CLAUDE.md`, `RUNBOOK.md`, `i18n/ru.yaml`, `i18n/en.yaml`, `bot_config.yaml`.
- **Не тронуты:** `refbook/`, `TAILS.md` (за 105 коммитов ни одной записи), `CROPCALC`-логика почти не менялась.
- Несмёрженные ветки `deploy/template-v2`, `experiments/visual-v2`, `feature/clean-service-text` – владельца, от 2026-09-04, к аудиту не относятся.

# Находки

Сортировка: критично → важно → косметика. Внутри – по убыванию риска.

## Критично

### К1. Прод-шаблон выделяет основную версию при разрыве < 15 п.п. и ведущей < 50 %

- **Где:** `template/render.py:303-308` и `:374-375` (`_canonical_report_view` берёт `objects[0].versions[0]` без проверки 50 % и 15 п.п.); `template/zakluchenie.html.j2:259-265` (карточка «Основная диагностическая версия» на первой странице). Внесено в `8a13555` (замена шаблона на «canonical v2»).
- **Что не так:** старый шаблон печатал `verdict.diagnosis` («не установлен») и `o.note` («разрыв V1/V2 = N п.п., основная версия не выделяется»). Новый не печатает `o.note` вообще, а `verdict.diagnosis` – только когда объектов нет (`zakluchenie.html.j2:372`). Показывается только первый объект.
- **Доказательство:** рендер эталона `kurgan_sunflower` (объект A: 35 / 25 / 20 / 20, разрыв 10 п.п.) через штатный `template/render.py` → на стр. 1 крупно «ОСНОВНАЯ ДИАГНОСТИЧЕСКАЯ ВЕРСИЯ … 35%»; фраза «основная версия не выделяется» – 0 вхождений.
- **Усиление:** после правки REASONING (см. В2) строка `не определено` может стоять выше других версий, тогда в карточку попадёт «Основная диагностическая версия: не определено».
- **Чем грозит:** клиент получает вердикт, который правило 4 выдавать запрещает. Ни одна проверка это не ловит: `CHECK_REASONING.py` проверяет JSON, а не PDF; `CHECK_artifacts.py` ищет служебный текст. Лист решения (`list.html.j2` через `_object_summary`, `render.py:581-596`) по-прежнему корректен – расходятся два документа одного кейса.

### К2. Модель уже вызывается у внешнего провайдера на реальном приёме, автозапуск включён, а документы владельца утверждают обратное

- **Провайдер и модель:** OpenAI, `gpt-5.6-sol`, Responses API, reasoning effort `medium`, `store=false`. Вызов один: `llm_execution/openai_provider.py:306-313` (клиент) и `:767` (`client.responses.create`). Модель жёстко зашита в `server_boundary/b_service.py:275`, `owner_test_e2e.py:1007`, `evals/live_openai.py:60`.
- **Ключ:** `OPENAI_API_KEY` из окружения Server B. `server_boundary/b_service.py:216` (служба), `evals/live_openai.py:807` (живой прогон эталонов). Файл `/etc/agropipe/server-b/openai-eval.env` (root:agropipe-b 0640) создаётся `deploy/server-b/provision_openai_eval_key.sh:31`. SDK `openai==3.8.0` только в `requirements-server-b-openai.txt`; на Server A SDK нет, `api.openai.com` у A в запрещающем egress-списке (`deploy/server-a/openai-provider-hosts.conf:4`) – это сделано правильно.
- **Факт живого вызова:** `PROJECT_HANDOFF.md:13, 88-97` фиксирует 2026-09-14 полный путь «MAX → Server A → redaction → WireGuard/mTLS → Server B → OpenAI → … → PDF → MAX» на **реальном входящем приёме из MAX** (owner-only, класс TEST).
- **Автозапуск:** `bot_config.yaml:57-61` – `owner_workflow.enabled: true`; `bot.py:213-220` поднимает цикл при старте бота. Каждый новый приём от владельца уходит в OpenAI без отдельной авторизации, хотя `PROJECT_HANDOFF.md:218` говорит «следующий live OpenAI case требует новой отдельной authorization».
- **Что утверждают документы:** `CLAUDE.md:20-23` – «Физический Server B ещё не развёрнут… production analysis остаётся manual workflow»; `RUNBOOK.md:515` – «Physical Server B пока не развёрнут, real provider не подключён».
- **Чем грозит:** смена провайдера (у владельца было «прогон – Sonnet, разработка – Opus», строка удалена из `CLAUDE.md:86-87`) и вывоз фото с полей к зарубежному провайдеру произошли без явного решения владельца, а его рабочие документы описывают другую реальность. Вопрос трансграничной передачи и договора с хозяйствами остаётся открытым. Клиентский маршрут (CLIENT routing) по записям не включался.

### К3. Кадры уходят к провайдеру целиком, включая «БУМАЖКУ» с номером поля

- **Где:** `server_boundary/privacy.py:1163-1202` (`sanitize_image_with_info`: переупаковка JPEG, снятие EXIF/XMP/ICC) и `:1287-1304` (все кадры в пакет). Слот определён в `extraction/EXTRACTION_2.0.md:87` и `bot.py:139`: «БУМАЖКА – листок с датой и номером поля в кадре».
- **Что не так:** очищаются только метаданные, содержимое изображения не проверяется. Защита от рукописного текста – одна фраза в промпте (`EXTRACTION_2.0.md:27-31, 308-312`): «не переписывай OCR-подобный текст». Промпт не граница данных: модель текст уже видела.
- **Чем грозит:** номер/название поля, хозяйство, ФИО на листке, лица, госномера техники в кадре попадают к внешнему провайдеру. Прямо противоречит требованию шага 6 «данные хозяйства уходить не должны».

### К4. Содержимое справочника уходит во внешний вызов

- **Где:** `llm_execution/stages.py:173-183` добавляет `refbook/<культура>.yaml` в REASONING как артефакт `ArtifactScope.REPOSITORY`; `server_boundary/privacy.py:1265-1269` пропускает текст без изменений после проверки на персональные данные.
- **Что не так:** требование шага 6 прямо запрещает вывоз справочника. При этом архитектура владельца (`CLAUDE.md`, схема: «REASONING ← extraction.json + score.json + refbook») предполагает, что второй проход читает справочник, так что при внешнем провайдере это неустранимо без решения владельца.
- **Чем грозит:** справочник – накопленный актив проекта; при каждом кейсе он целиком передаётся провайдеру.

## Важно

### В1. Граница данных построена на чёрном списке, а не на белом; площадь и контекст хозяйства уходят

- `server_boundary/privacy.py:1093-1134` (`_sanitize_extraction_json`) зануляет только `field_context.farm`, `field_context.field` и огрубляет регион до области. `area_ha`, `sowing_date`, `predecessor`, `treatments`, все свободные тексты наблюдений остаются.
- `outbound_config.yaml` владельца запрещает `площадь` (`forbidden_intake_keys`) и декларирует принцип «белый список, не чёрный». Белые списки `weather_pass_through` / `cropcalc_pass_through` применяются только в старом `outbound.py:405, 422`; новый путь копирует `score.json` и `cropcalc.json` целиком (`privacy.py:1144`), проверяя лишь запрещённые ключи (`privacy.py:140-182`) и регулярки.
- Комментарий и расшифровка голосового редактируются регулярками и точной заменой известных строк только для `хозяйство` и `поле` (`outbound_config.yaml`, `redact_known_fields`). Площадь, ФИО без шаблонного оформления, названия соседних хозяйств в голосовом – проходят, если регулярка их не узнала.
- Уходит в REASONING: `extraction.json` (после зачистки выше), `score.json` (веса, даты съёмки/обращения, лаг), `cropcalc.json` (урожайность, вегетация, погодные суммы), справочник. В EXTRACTION: `intake.md` (белый список полей из `outbound_config.yaml` + огрублённый регион + отредактированный свободный хвост), `voice.txt` (отредактированный), кадры. Не уходят: `max_user_id`, `geo.json`, `photo_exif.json`, `weather.json` в сыром виде, координаты – это сделано.
- **Чем грозит:** площадь поля и история обработок – данные хозяйства; утечка через голосовое не ловится детерминированно.

### В2. REASONING: строка «не определено» больше не обязана быть последней

- **Где:** `reasoning/REASONING_2.0.md:84-86`, коммит `3c736dc`.
- **Что не так:** противоречит правилу 4 `CLAUDE.md` («последняя строка `не определено` с ненулевым весом»). Проверка позицию не требовала и до границы; второй участник подогнал промпт под проверку, а не проверку под правило. В сочетании с К1 даёт «не определено» как основную версию.

### В3. EXTRACTION: хозяйство и поле всегда пусты, связь с весом `farm_field_identified` потеряна

- **Где:** `extraction/EXTRACTION_2.0.md:308-312` (правило 0); контракт `artifact_contracts.py:109-114, 167-168` (`SuppressedIdentityFact`).
- **Что ломается ниже:** `build_case.py:169-183` берёт хозяйство и поле только из `extraction.json` – обратного присоединения идентичности на стороне A нет, раздел «Хозяйство и поле» теряет строки. Флаг `farm_field_identified` (6 баллов, `reasoning/SCORE.py:38`) ничем не связан с данными: либо модель ставит `true` и кейс получает 6 баллов при пустых полях, либо ставит `false` и кейс навсегда теряет 6 баллов, а лестница `gaps.py:35` просит хозяйство «позвонить», хотя оно всё указало.
- Промпт общий для автоматического пути и ручного ПРОГОНА, так что меняется и текущий ручной режим.

### В4. Защита: из прод-шаблона пропала пометка «ТРЕБУЕТ СВЕРКИ», заголовок раздела искажает смысл

- `template/zakluchenie.html.j2:432`: таблица защиты – «Действующее вещество / Основание / Ограничение», колонки или пометки регламента нет. В шаблоне на границе была `t.subject_to_verification_flag` (`1647df2:template/zakluchenie.html.j2:875`). Надпись «Требует нормативной проверки» (`:433`) выводится только при непустом `protection_note`. Правило 3 («в поле регламента ровно `ТРЕБУЕТ СВЕРКИ`») теперь держится только на том, что модель сама впишет эти слова в `limit`.
- `template/zakluchenie.html.j2:431`: в заголовке раздела защиты безусловно печатается «для следующего сева» (`i18n/ru.yaml:318`), даже когда обработка относится к текущему сезону.
- `artifact_contracts.py:605-615` и `REASONING_2.0.md:214-218` разрешают строку защиты с `ai: null, cls: null`; `build_case.py:388-403` такие строки отфильтровывает – в документ они не попадают, это корректно.

### В5. Дрейф схем ломает исторические кейсы

Подробно – в разделе «Дрейф схемы». Итог на реальных папках `cases/`: 5 из 10 не проходят текущие `CHECK_EXTRACTION.py` / `CHECK_REASONING.py`, из них 4 – из-за новых структурных контрактов (`kurgan_sunflower`, `test_02`, `_synthetic_exif`, `_synthetic_exif_mismatch`; `nut_saratov` – старый хвост с утраченными кадрами). `build_case.py:95, 440` грузит артефакты через те же контракты, так что пересобрать и перерендерить эти кейсы штатной цепочкой нельзя.

### В6. Проверка исполнителя не покрывает прод-шаблон, RUNBOOK утверждает обратное

- `template/CHECK_executor.py:74-92` рендерит `experiments/visual-v2/render.py`: `render_v1` → `template/zakluchenie_v1.html.j2`, `render_v2` → `experiments/visual-v2/zakluchenie_v2.html.j2`. Текущий прод `template/zakluchenie.html.j2` через `render()` в проверку не входит; в `tests/` строк исполнителя нет.
- `RUNBOOK.md:459-461`: «`CHECK_executor.py`, `CHECK_artifacts.py` … используют тот же production renderer» – для `CHECK_executor.py` неверно.
- Сейчас вывод верный: `render.py:248-262` принудительно подставляет `t["executor_name"]`, рендер прод-шаблона даёт «ООО «ЕвроАгроКемикалс»» в тексте и в `Author` PDF. Но защита от регресса отсутствует.

### В7. Архитектурный принцип владельца переписан в CLAUDE.md

- `CLAUDE.md:19-23`: «Второй видит версии и не видит кадров. Разделение физическое, не стилистическое: оно не даёт модели подгонять описание под уже придуманный диагноз» заменено на «Второй видит validated extraction и не видит client identity».
- В коде инвариант пока держится: `llm_execution/stages.py:184` не передаёт медиа во второй проход. Но обоснование удалено из конституции проекта, и следующая правка его не увидит.

### В8. Хардкод исполнителя в приветствии бота (до границы)

- `bot.py:127`: «ООО «ЕвроАгроКемикалс»» строкой в `GREETING`, мимо `i18n executor_name`. Коммит `80bd530` владельца, до границы, но это нарушение правила «только из i18n». При смене исполнителя бот продолжит здороваться старым именем.
- Остальные вхождения допустимы: `template/CHECK_executor.py:29` (эталон проверки), `i18n/CHECK_EN.py:24` (разрешённая кириллица), `template/case_sample.json:11` и фикстуры (данные, при рендере перекрываются).

### В9. Атрибуция и журнал

- 105 коммитов неотличимы от коммитов владельца в `git log` и `git blame`. Граница восстановлена эвристикой.
- `TAILS.md` за период не обновлялся, хотя найденные хвосты (например, в `PROJECT_HANDOFF.md:227`) там должны быть по правилу проекта.

## Косметика

- **Кс1.** Латинский слаг кейса вернулся в документ: `template/zakluchenie.html.j2:5` (`<title>` и заголовок PDF) и `:252` (шапка стр. 1). Владелец убирал его как техническую метку (`template/render.py:265-270`, BRIEF_v3_2 §3).
- **Кс2.** «ООО «Пестициды РУ»» в отслеживаемых файлах: `experiments/visual-v2/fixtures/synthetic_harvest_readiness.json:12`, `synthetic_vegetation.json:12`, `synthetic_yield_potential.json:12` (владельца, до границы; при рендере перекрывается, в вывод не попадает – подтверждено выводом `CHECK_executor.py`), `docs/archive/tasks/2026-09/TASK_english_version.md:171-177`, `TASK_executor_change.md:4` (перенесены вторым участником в `8a13555` из корня). В коде, шаблонах, i18n и промптах – ноль.
- **Кс3.** Правило «только короткое тире»: 389 добавленных строк с длинным тире, почти всё в `docs/`; в коде – `intake.py` (1), `evals/live_openai.py` (2), `PROJECT_HANDOFF.md` (3). Длинные тире в `CLAUDE.md:117, 130` – от владельца.
- **Кс4.** Новые документы и комментарии в основном на английском (`PROJECT_CONTEXT.md`, `docs/`, docstrings), в `CLAUDE.md` и `RUNBOOK.md` появились смешанные фразы («provider-blind», «validated extraction»). Для владельца, который учится по ходу, это дорого.
- **Кс5.** Модель зашита строкой в трёх местах (К2), хотя `CLAUDE.md:86` говорит «Provider и модель выбираются оператором». Смена модели потребует правки кода.
- **Кс6.** Все зелёные проверки гейта идут на эталонах; `CHECK_outbound.py` в гейте реально проверяет 1 синтетический кейс и пропускает 10. Реальные кейсы при этом падают (В5).

# Проверка жёстких правил (шаг 2)

:- | статус | основание
:- | :- | :-
Исполнитель только из `i18n executor_name` | **частично** | шаблоны и сборка – да: `build_case.py:509`, `screening/build_screening.py:65`, `template/render.py:248-262`; хардкод – `bot.py:127` (В8). Имя исполнителя удалено вторым участником из обоих промптов (`EXTRACTION_2.0.md:3`, `REASONING_2.0.md:3`) – это в плюс, модели имя не нужно. Проверка не покрывает прод-шаблон (В6).
«ООО «Пестициды РУ»» не упоминается | **в выводе – да, в репозитории – нет** | см. Кс2. В коде, шаблонах, i18n, промптах – ноль.
«ООО «АгроЭксперт»» не упоминается нигде | **да** | ноль вхождений в рабочем дереве и во всей истории всех веток (поиск по «АгроЭксперт», «Агро Эксперт», «Agro Expert»).
Рег. номера, нормы расхода, торговые наименования | **да, с оговоркой** | в промптах только запреты (`EXTRACTION_2.0.md:23`, `REASONING_2.0.md:209-211, 416`); в шаблонах, i18n, `refbook/` – нет; список `FORBIDDEN` в `CHECK_REASONING.py:26-27` не ослаблен; поиск единиц «мл/л/г/кг на га», «рег. №» и распространённых торговых марок по всем отслеживаемым файлам – пусто. Оговорка: пропала пометка регламента в шаблоне (В4).
Три состояния признака | **да** | `artifact_contracts.py:350-352` разводит `observations` / `checked_absent` / `not_checked`; пересечение ловит `CHECK_EXTRACTION.py:264-267` (не менялось). Правило «осмотрена часть – значит `not_checked`» кодом не проверяется ни до, ни после границы.
Разрыв < 15 п.п. – лидер не выделяется | **нет** | JSON-проверка цела (`CHECK_REASONING.py:275-278`), лист решения корректен, полное заключение нарушает (К1).

# Дрейф схемы (шаг 3)

`template/case_schema.py` менялся в `8faad85` и `139e8f6`. Сравнение с `1647df2`:

:- | было | стало | что ломает ниже по потоку
:- | :- | :- | :-
`Meta.version` (`:44`) | `str` | `Literal["0.1"]` | любая версия документа кроме «0.1» (переиздание после правки агронома) отвергается в `render.py` на `_validate_case`. Версионирование документов фактически заморожено.
`Applicability` (`:59`) | `Strict` с 5 полями дат | наследник `SurveyTimingV1` (`survey_timing.py:26-65`) | см. строки ниже
`Applicability.timing_schema` | нет | новое, `Literal["agro.survey_timing/v1.0"]`, по умолчанию | при `extra="forbid"` старый читатель не примет новый `case.json`; для текущего кода безопасно.
`Applicability.date_survey` | `Optional[str]` | `date \| None` | принимает только ISO; «03.09.2026» падает.
`Applicability.date_survey_source` | `Optional[str]` | `Literal["exif","text"] \| None` | совпадает со значениями `geo.py`, для текущих данных безопасно.
`Applicability.date_mismatch` | `Optional[bool]` | `bool = False` | `null` больше не принимается.
`Applicability.date_spread_days` | `Optional[int]` | `int ≥ 0 = 0` | `null` больше не принимается.
`Applicability` семантика | нет | валидатор: у разрешённой даты обязателен источник; расхождение только при EXIF и разнице > 1 сут.; текстовый источник обязан совпадать с заявленной датой | ранее принимаемые противоречивые сочетания теперь роняют сборку и рендер.
`Outcome.schema` | нет | новое, alias `schema`, по умолчанию `agro.outcome/v1.0` | старые `outcome.json` проходят за счёт умолчания.
`Outcome.verdict` | `str` | `Literal["confirmed","different","partial","unknown"]` | совпадает с `outcome.py:22-28`; иное значение из старых записей отвергается.
`Outcome.verification_method` | `Optional[str]` | `Literal["field","dissection","lab","agronomist","other"] \| None` | то же.
`Outcome.responder_user_id` | `int` (с приведением) | `StrictInt` | `"123"` строкой раньше принималось, теперь нет.
`Outcome.leading_version_probability` | `Optional[int]` | `StrictInt` 0…100 | вне диапазона отвергается.
импорт | только pydantic | `from survey_timing import SurveyTimingV1` | `template/case_schema.py` не импортируется без корня репозитория в `sys.path` (`render.py:61` его добавляет).

**Шире `case_schema.py`:** `139e8f6` ввёл `artifact_contracts.py` (979 строк) – строгие схемы `extraction/geo/score/reasoning/cropcalc/outcome/outbound` с `extra="forbid"`, и все проверки и `build_case.py` теперь грузят артефакты через них. `score.json` получил поля `schema`, `provenance`, `confidence.caps` (`SCORE.py:106-124, 190-199`).

**Замер на реальных данных** (валидация всех артефактов `cases/*` текущими контрактами, только чтение):

- все 10 `case.json` проходят и `artifact_contracts.load_case`, и `case_schema.Case`;
- не проходят:
  - `kurgan_sunflower/extraction.json` – `field_context.sowing_date.value` не ISO;
  - `kurgan_sunflower/reasoning.json` – `protection.0-2`: `ai` пустое при заполненном `cls`;
  - `test_02/extraction.json` – `event_type` вне словаря;
  - `_synthetic_exif/extraction.json` и `_synthetic_exif_mismatch/extraction.json` – `followup_question: null`;
- `outcome.json` в `cases/` нет ни одного – ломку `Outcome` на данных проверить не на чем.

# Промпты (шаг 4)

Изменения внесены в `87b6436`, `3c736dc`, `9c06d4e`, `7c94484`. Все формулировки дословно.

## `extraction/EXTRACTION_2.0.md`

**Строка 3.** Было:
> Первый проход агрономического конвейера. Исполнитель – ООО «ЕвроАгроКемикалс».

Стало:
> Первый проход агрономического конвейера.

**Раздел запретов, после «персональные данные людей, попавших в кадр;» (строки 27-35).** Было: ничего. Стало (добавлено):
> - названия организаций и хозяйств, ФИО, адреса и населённые пункты точнее
>   уровня области, контакты, номера или названия полей, внутренние идентификаторы;
> - текст с бумажек, этикеток и других объектов в кадре, если это имя, адрес,
>   контакт, организация, хозяйство или идентификатор; не переписывай OCR-подобный
>   текст и не пытайся восстановить скрытую или удалённую личность;
> - входные маркеры в квадратных скобках (`[FARM]`, `[FIELD]`, `[PERSON]`,
>   `[ORGANIZATION]`, `[CONTACT]` и другие). Они нужны только для безопасной
>   передачи входа. В выходе используй нейтральные слова `хозяйство`, `поле`,
>   `растение` или `объект`, если без существительного нельзя сохранить смысл;

**Пример схемы, `frames[].file` (строка 234).** Было: `"file": "photo_close.jpg",` Стало: `"file": "close.jpg",`

**Раздел 11, новое правило 0 (строки 308-312).** Было: ничего. Стало:
> 0. **`field_context.farm` и `field_context.field` всегда пусты.** Их форма
>    фиксирована: `{"value": null, "confidence": 0, "source": null}`. Даже если
>    вход содержит безопасный маркер или текст на бумажке, не копируй его. Название
>    хозяйства, номер поля и связанные с ними идентификаторы не нужны для агрономического
>    вывода. Все свободные формулировки должны оставаться обезличенными.

## `reasoning/REASONING_2.0.md`

**Строка 3.** Было:
> Второй проход агрономического конвейера. Исполнитель – ООО «ЕвроАгроКемикалс».

Стало:
> Второй проход агрономического конвейера.

**Правила ряда, пункт 2 (строки 84-86).** Было:
> 2. Последняя строка ряда всегда `не определено`, вероятность строго больше нуля.
>    Ты обязан назначить вес незнанию.

Стало:
> 2. Строка `не определено` всегда присутствует, её вероятность строго больше нуля.
>    Ты обязан назначить вес незнанию. Она участвует в общей сортировке по вероятности
>    и потому не обязана быть последней, если её вес выше другой версии.

**Защита, после «Регистрация на смежной культуре не переносится.» (строки 214-218).** Было: ничего. Стало:
> - Строка защиты с заполненными `ai` и `cls` означает реальную условную рекомендацию.
>   Если обработка не показана, предпочтительная форма – `protection: []`, а причина
>   пишется в `protection_note`. Для обратной совместимости допустима ровно одна
>   explicit no-treatment строка с `ai: null` и `cls: null`; она не является
>   рекомендацией и не смешивается со строками, где `ai` и `cls` заполнены.

**После «Второе юридическое лицо не упоминается…» (строки 226-233).** Было: ничего. Стало:
> - Не выводи имена людей и организаций, контакты, пользовательские идентификаторы,
>   названия хозяйств и полей, адреса, OCR-подобные подписи, URL, локальные пути,
>   исходные имена файлов, EXIF/GPS или точные координаты. Не восстанавливай
>   удалённую личность по контексту.
>   Входные маркеры в квадратных скобках (`[FARM]`, `[FIELD]`, `[PERSON]`,
>   `[ORGANIZATION]`, `[CONTACT]` и другие) никогда не повторяй. При необходимости
>   используй только нейтральные слова `хозяйство`, `поле`, `растение`, `объект`.
>   Технические имена входных JSON-файлов также не должны попадать в текст полей.

`screening/`, `i18n/TRANSLATE_2.0.md` – без изменений. Новых проверок в `CHECK_*.py` под добавленные правила промпта (кроме утверждений о лаборатории, заморозках и полевом осмотре в `CHECK_REASONING.py:47-72, 339-363`) не появилось; обезличивание проверяется в `server_boundary/privacy.py`, а не в `CHECK_*.py`.

# Провайдер и секреты (шаг 5)

- **Места вызова LLM:** одно – `llm_execution/openai_provider.py:767` (`responses.create`). Его используют служба Server B (`server_boundary/b_service.py:206-231, 285-290`) и живой прогон эталонов (`evals/live_openai.py:807`). Провайдер `mock` – `server_boundary/b_service.py:286-287`, без сети.
- **Провайдер/модель:** OpenAI `gpt-5.6-sol`, `medium`, `max_output_tokens` 16 000; профиль owner-test требует ровно эти значения (`b_service.py:273-282`).
- **Ключ:** только из окружения Server B (`OPENAI_API_KEY`), файл заводится интерактивно скриптом; в `*.env.example` ключа нет.
- **Anthropic:** SDK, ключей и вызовов нет.
- **Секреты в истории git** (все ветки, полный `git log -p`):
  - шаблоны `sk-…`, `sk-proj-…`, `sk-ant-…`, `ghp_…`, `github_pat_…`, `AKIA…`, `AIza…`, `BEGIN … PRIVATE KEY` – реальных совпадений нет; два синтетических значения в тестах (`sk-synthetic-never-a-real-key-…`, `sk-synthetic-preexisting-evidence-…`) и `MAX_WEBHOOK_SECRET: regression-webhook-secret`;
  - файлы `.env`, `*.pem`, `*.key`, `*.crt`, `*.sqlite`, `webhook.log` в истории никогда не добавлялись; `.env` в `.gitignore:1`, локальный `.env` (права 0600) не отслеживается; отслеживаются только `deploy/server-b/hmac.env.example` и конфиги без секретов;
  - `88beb0e` описывает удаление временных копий HMAC и приватных ключей из `/root/agropipe-transfer` на сервере – в репозиторий они не попадали.
  - Ограничение: формат токена MAX неизвестен, поэтому отдельно искались присваивания `token/secret/api_key/password` с длинными значениями – реальных не найдено.

# Граница данных (шаг 6)

Сводка того, что уходит к провайдеру. Подробности и риски – в К3, К4, В1.

:- | EXTRACTION | REASONING
:- | :- | :-
текст анкеты | `тип`, `съёмка`, `обращение`; культура, гибрид/сорт, фаза, дата сева, предшественник, обработки сезона, норма высева, цель уборки, подсчёты; регион до области; свободный хвост после regex-редакции | –
голосовое | расшифровка после regex-редакции | –
кадры | **все, целиком**, без EXIF, имена `paper.jpg`, `close.jpg` и т.п. | нет (`stages.py:184`)
`extraction.json` | – | всё, кроме занулённых `farm`/`field` и огрублённого региона; `area_ha`, обработки, наблюдения уходят
`score.json` | – | целиком (даты, лаг, веса)
`cropcalc.json` | – | целиком
справочник | – | **`refbook/<культура>.yaml` целиком**
не уходит | `max_user_id`, хозяйство, поле, площадь из анкеты, координаты, EXIF, `geo.json`, сырой `weather.json` | то же

# Прогон проверок (шаг 7)

## Как запускалось

13 файлов `CHECK_*.py`, 18 запусков, с аргументами из `tests/test_regression_gate.py` и штатным герметичным окружением гейта (`tests/conftest.py`: одноразовые `AGROPIPE_CASES_DIR`, state, log). Запуск: `MAX_BOT_TOKEN=regression-fake-token OWNER_USER_ID=900000099 PYTHONPATH=tests .venv/bin/python -m pytest -p conftest -s -q -o addopts="" <временный раннер>`. Итог: все 18 с кодом 0; `SAFETY PASS: git_tree_unchanged`, `real_cases_unchanged`, `production_state_unchanged`.

Дополнительно, так как рунбук гоняет проверки по реальным кейсам: `CHECK_EXTRACTION.py` и `CHECK_REASONING.py` по каждой папке `cases/*` (обе проверки только читают). Здесь есть падения.

## Вывод герметичного прогона как есть

```
### extraction/CHECK_EXTRACTION.py extraction_kukuruza_silos
$ .venv/bin/python extraction/CHECK_EXTRACTION.py fixtures/extraction_kukuruza_silos.json
exit=0
stdout:
OK · /Users/Ouroboros/AUTOMATIZATION/fixtures/extraction_kukuruza_silos.json
stderr:

### extraction/CHECK_EXTRACTION.py extraction_kukuruza_zerno
$ .venv/bin/python extraction/CHECK_EXTRACTION.py fixtures/extraction_kukuruza_zerno.json
exit=0
stdout:
OK · /Users/Ouroboros/AUTOMATIZATION/fixtures/extraction_kukuruza_zerno.json
stderr:

### extraction/CHECK_EXTRACTION.py extraction_nut_saratov
$ .venv/bin/python extraction/CHECK_EXTRACTION.py fixtures/extraction_nut_saratov.json
exit=0
stdout:
OK · /Users/Ouroboros/AUTOMATIZATION/fixtures/extraction_nut_saratov.json
stderr:

### reasoning/CHECK_REASONING.py kukuruza_silos
$ .venv/bin/python reasoning/CHECK_REASONING.py fixtures/reasoning_kukuruza_silos.json fixtures/score_kukuruza_silos.json fixtures/extraction_kukuruza_silos.json fixtures/cropcalc_kukuruza_silos.json
exit=0
stdout:
OK
stderr:

### reasoning/CHECK_REASONING.py kukuruza_zerno
$ .venv/bin/python reasoning/CHECK_REASONING.py fixtures/reasoning_kukuruza_zerno.json fixtures/score_kukuruza_zerno.json fixtures/extraction_kukuruza_zerno.json fixtures/cropcalc_kukuruza_zerno.json
exit=0
stdout:
OK
stderr:

### reasoning/CHECK_REASONING.py nut_saratov
$ .venv/bin/python reasoning/CHECK_REASONING.py fixtures/reasoning_nut_saratov.json fixtures/score_nut_saratov.json fixtures/extraction_nut_saratov.json
exit=0
stdout:
OK
stderr:

### CHECK_CROPCALC.py kukuruza_silos
$ .venv/bin/python CHECK_CROPCALC.py fixtures/cropcalc_kukuruza_silos.json fixtures/extraction_kukuruza_silos.json
exit=0
stdout:
OK
stderr:

### CHECK_CROPCALC.py kukuruza_zerno
$ .venv/bin/python CHECK_CROPCALC.py fixtures/cropcalc_kukuruza_zerno.json fixtures/extraction_kukuruza_zerno.json
exit=0
stdout:
OK
stderr:

### screening/CHECK_SCREENING.py
$ .venv/bin/python screening/CHECK_SCREENING.py fixtures/screening_sample.json
exit=0
stdout:
OK · /Users/Ouroboros/AUTOMATIZATION/fixtures/screening_sample.json
stderr:

### i18n/CHECK_EN.py
$ .venv/bin/python i18n/CHECK_EN.py fixtures/reasoning_kukuruza_zerno_en.json fixtures/reasoning_kukuruza_zerno.json
exit=0
stdout:
OK
stderr:

### screening/CHECK_EN_SCREENING.py
$ .venv/bin/python screening/CHECK_EN_SCREENING.py fixtures/screening_sample_en.json fixtures/screening_sample.json
exit=0
stdout:
OK
stderr:

### CHECK_bot_draft.py
$ .venv/bin/python CHECK_bot_draft.py
exit=0
stdout:
! кадр 001.jpg: EXIF пуст или нечитаем
! кадр 002.jpg: EXIF пуст или нечитаем
! кадр 003.jpg: EXIF пуст или нечитаем
! кадр 001.jpg: EXIF пуст или нечитаем
! кадр 002.jpg: EXIF пуст или нечитаем
! кадр 003.jpg: EXIF пуст или нечитаем
! кадр 001.jpg: EXIF пуст или нечитаем
! кадр 002.jpg: EXIF пуст или нечитаем
! кадр 003.jpg: EXIF пуст или нечитаем
OK
stderr:
/Users/Ouroboros/AUTOMATIZATION/.venv/lib/python3.12/site-packages/fastapi/testclient.py:1: StarletteDeprecationWarning: Using `httpx` with `starlette.testclient` is deprecated; install `httpx2` instead.
  from starlette.testclient import TestClient as TestClient  # noqa
уведомление подавлено (дедупликация, длящийся сбой)
OWNER_USER_ID не задан, уведомление не отправлено

### CHECK_dashboard.py
$ .venv/bin/python CHECK_dashboard.py
exit=0
stdout:
OK: authenticated media, стадии и защита пути работают в sandbox
stderr:
/Users/Ouroboros/AUTOMATIZATION/.venv/lib/python3.12/site-packages/fastapi/testclient.py:1: StarletteDeprecationWarning: Using `httpx` with `starlette.testclient` is deprecated; install `httpx2` instead.
  from starlette.testclient import TestClient as TestClient  # noqa

### CHECK_outbound.py
$ .venv/bin/python CHECK_outbound.py
exit=0
stdout:
SKIP  10 кейс(ов) не найдено в cases/ (папки нет): 2026-09-04_001, bairamgulovo, buguruslan_corn, buguruslan_sunflower, kurgan_sunflower, nut_saratov, test_02, _synthetic_exif, _synthetic_exif_mismatch, _synthetic_privacy_redact
OK: 1 кейсов проверено (10 пропущено, папки нет), пакет чист, намеренная порча поймана в пяти сценариях
stderr:

### CHECK_photo_exif.py
$ .venv/bin/python CHECK_photo_exif.py /private/var/folders/7d/845br9ns0tbf9r8n0xbbn7_c0000gn/T/pytest-of-Ouroboros/pytest-123/agropipe-regression0/audit_exif/cases/synthetic_exif
exit=0
stdout:
OK: EXIF не найден ни в одном кадре (1 папок photos/ проверено)
stderr:

### experiments/visual-v2/CHECK_fixtures.py
$ .venv/bin/python experiments/visual-v2/CHECK_fixtures.py
exit=0
stdout:
OK
stderr:

### template/CHECK_executor.py
$ .venv/bin/python template/CHECK_executor.py
exit=0
stdout:
! meta.executor фикстуры 'zakluchenie_synthetic_harvest_readiness_v1' = 'ООО «Пестициды РУ»' расходится с константой 'ООО «ЕвроАгроКемикалс»' – используется константа
! meta.executor фикстуры 'zakluchenie_synthetic_harvest_readiness_v2' = 'ООО «Пестициды РУ»' расходится с константой 'ООО «ЕвроАгроКемикалс»' – используется константа
! meta.executor фикстуры 'zakluchenie_synthetic_vegetation_v1' = 'ООО «Пестициды РУ»' расходится с константой 'ООО «ЕвроАгроКемикалс»' – используется константа
! meta.executor фикстуры 'zakluchenie_synthetic_vegetation_v2' = 'ООО «Пестициды РУ»' расходится с константой 'ООО «ЕвроАгроКемикалс»' – используется константа
! meta.executor фикстуры 'zakluchenie_synthetic_yield_potential_v1' = 'ООО «Пестициды РУ»' расходится с константой 'ООО «ЕвроАгроКемикалс»' – используется константа
! meta.executor фикстуры 'zakluchenie_synthetic_yield_potential_v2' = 'ООО «Пестициды РУ»' расходится с константой 'ООО «ЕвроАгроКемикалс»' – используется константа
! meta.executor кейса 'buguruslan_corn' = 'ООО «Совершенно Другое Юрлицо»' расходится с константой 'ООО «ЕвроАгроКемикалс»' – используется константа
OK: 1 стр. -> /var/folders/7d/845br9ns0tbf9r8n0xbbn7_c0000gn/T/tmpem120_8p/list.pdf
! meta.executor кейса 'check_executor_screening' = 'ООО «Совершенно Другое Юрлицо»' расходится с константой 'ООО «ЕвроАгроКемикалс»' – используется константа
OK: 1 стр. -> /var/folders/7d/845br9ns0tbf9r8n0xbbn7_c0000gn/T/tmpem120_8p/screening.pdf
OK
stderr:

### template/CHECK_artifacts.py
$ .venv/bin/python template/CHECK_artifacts.py
exit=0
stdout:
OK: 4 стр. -> /var/folders/7d/845br9ns0tbf9r8n0xbbn7_c0000gn/T/tmpqu9lukeq/fixtures_bairamgulovo_v2.pdf
OK: 4 стр. -> /var/folders/7d/845br9ns0tbf9r8n0xbbn7_c0000gn/T/tmpqu9lukeq/fixtures_buguruslan_corn_v2.pdf
! шаг «сжать фотополосу» неприменимо для v2 (photo_h_mm не читается новым шаблоном) – пропущен
! шаг «уменьшить кегль» неприменимо для v2 (base_font_pt не читается новым шаблоном) – пропущен
7 стр., усечение исчерпано, содержание сохранено
! шаг «сжать фотополосу» неприменимо для v2 (photo_h_mm не читается новым шаблоном) – пропущен
! шаг «уменьшить кегль» неприменимо для v2 (base_font_pt не читается новым шаблоном) – пропущен
7 стр., усечение исчерпано, содержание сохранено
! meta.executor кейса 'synthetic_harvest_readiness' = 'ООО «Пестициды РУ»' расходится с константой 'ООО «ЕвроАгроКемикалс»' – используется константа
OK: 5 стр. -> /var/folders/7d/845br9ns0tbf9r8n0xbbn7_c0000gn/T/tmpqu9lukeq/fixtures_synthetic_harvest_readiness_v2.pdf
! meta.executor кейса 'synthetic_vegetation' = 'ООО «Пестициды РУ»' расходится с константой 'ООО «ЕвроАгроКемикалс»' – используется константа
OK: 6 стр. -> /var/folders/7d/845br9ns0tbf9r8n0xbbn7_c0000gn/T/tmpqu9lukeq/fixtures_synthetic_vegetation_v2.pdf
! meta.executor кейса 'synthetic_yield_potential' = 'ООО «Пестициды РУ»' расходится с константой 'ООО «ЕвроАгроКемикалс»' – используется константа
OK: 5 стр. -> /var/folders/7d/845br9ns0tbf9r8n0xbbn7_c0000gn/T/tmpqu9lukeq/fixtures_synthetic_yield_potential_v2.pdf
OK: 4 стр. -> /var/folders/7d/845br9ns0tbf9r8n0xbbn7_c0000gn/T/tmpqu9lukeq/fixtures_test_01_v2.pdf
OK: 4 стр. -> /var/folders/7d/845br9ns0tbf9r8n0xbbn7_c0000gn/T/tmpqu9lukeq/buguruslan_corn_case_v2.pdf
! шаг «сжать фотополосу» неприменимо для v2 (photo_h_mm не читается новым шаблоном) – пропущен
! шаг «уменьшить кегль» неприменимо для v2 (base_font_pt не читается новым шаблоном) – пропущен
7 стр., усечение исчерпано, содержание сохранено
! кадр 'img_01.jpg' упомянут в extraction.json, но отсутствует в /private/var/folders/7d/845br9ns0tbf9r8n0xbbn7_c0000gn/T/pytest-of-Ouroboros/pytest-123/agropipe-regression0/artifacts/cases/nut_saratov/photos
! кадр 'img_02.jpg' упомянут в extraction.json, но отсутствует в /private/var/folders/7d/845br9ns0tbf9r8n0xbbn7_c0000gn/T/pytest-of-Ouroboros/pytest-123/agropipe-regression0/artifacts/cases/nut_saratov/photos
! кадр 'img_03.jpg' упомянут в extraction.json, но отсутствует в /private/var/folders/7d/845br9ns0tbf9r8n0xbbn7_c0000gn/T/pytest-of-Ouroboros/pytest-123/agropipe-regression0/artifacts/cases/nut_saratov/photos
! кадр 'img_04.jpg' упомянут в extraction.json, но отсутствует в /private/var/folders/7d/845br9ns0tbf9r8n0xbbn7_c0000gn/T/pytest-of-Ouroboros/pytest-123/agropipe-regression0/artifacts/cases/nut_saratov/photos
! 4 кадр(ов) отсутствуют в photos/ – /private/var/folders/7d/845br9ns0tbf9r8n0xbbn7_c0000gn/T/pytest-of-Ouroboros/pytest-123/agropipe-regression0/artifacts/cases/nut_saratov/NEEDS_REVIEW создан, на доставку клиенту кейс не уйдёт
! 1 кадр(ов) из case.json отсутствуют на диске: ghost.jpg – /var/folders/7d/845br9ns0tbf9r8n0xbbn7_c0000gn/T/tmpqu9lukeq/cases/needs_review_probe/NEEDS_REVIEW создан, на доставку клиенту кейс не уйдёт
OK
stderr:

SAFETY PASS: git_tree_unchanged
SAFETY PASS: real_cases_unchanged
SAFETY PASS: production_state_unchanged
1 passed in 27.63s
```

## Вывод по реальным кейсам как есть

```
### cases/2026-09-04_001
$ .venv/bin/python extraction/CHECK_EXTRACTION.py cases/2026-09-04_001/extraction.json
OK · cases/2026-09-04_001/extraction.json
exit=0
$ .venv/bin/python reasoning/CHECK_REASONING.py cases/2026-09-04_001/reasoning.json cases/2026-09-04_001/score.json cases/2026-09-04_001/extraction.json cases/2026-09-04_001/cropcalc.json
OK
exit=0

### cases/_synthetic_exif
$ .venv/bin/python extraction/CHECK_EXTRACTION.py cases/_synthetic_exif/extraction.json
FAIL  structural contract: extraction cases/_synthetic_exif/extraction.json does not match agro.extraction/v2.0: followup_question: Input should be a valid string
exit=1
$ .venv/bin/python reasoning/CHECK_REASONING.py cases/_synthetic_exif/reasoning.json cases/_synthetic_exif/score.json cases/_synthetic_exif/extraction.json cases/_synthetic_exif/cropcalc.json
structural contract error: extraction cases/_synthetic_exif/extraction.json does not match agro.extraction/v2.0: followup_question: Input should be a valid string
exit=1

### cases/_synthetic_exif_mismatch
$ .venv/bin/python extraction/CHECK_EXTRACTION.py cases/_synthetic_exif_mismatch/extraction.json
FAIL  structural contract: extraction cases/_synthetic_exif_mismatch/extraction.json does not match agro.extraction/v2.0: followup_question: Input should be a valid string
exit=1
$ .venv/bin/python reasoning/CHECK_REASONING.py cases/_synthetic_exif_mismatch/reasoning.json cases/_synthetic_exif_mismatch/score.json cases/_synthetic_exif_mismatch/extraction.json cases/_synthetic_exif_mismatch/cropcalc.json
structural contract error: extraction cases/_synthetic_exif_mismatch/extraction.json does not match agro.extraction/v2.0: followup_question: Input should be a valid string
exit=1

### cases/bairamgulovo
$ .venv/bin/python extraction/CHECK_EXTRACTION.py cases/bairamgulovo/extraction.json
OK · cases/bairamgulovo/extraction.json
exit=0
$ .venv/bin/python reasoning/CHECK_REASONING.py cases/bairamgulovo/reasoning.json cases/bairamgulovo/score.json cases/bairamgulovo/extraction.json
OK
exit=0

### cases/buguruslan_corn
$ .venv/bin/python extraction/CHECK_EXTRACTION.py cases/buguruslan_corn/extraction.json
OK · cases/buguruslan_corn/extraction.json
exit=0
$ .venv/bin/python reasoning/CHECK_REASONING.py cases/buguruslan_corn/reasoning.json cases/buguruslan_corn/score.json cases/buguruslan_corn/extraction.json
OK
exit=0

### cases/buguruslan_sunflower
$ .venv/bin/python extraction/CHECK_EXTRACTION.py cases/buguruslan_sunflower/extraction.json
OK · cases/buguruslan_sunflower/extraction.json
exit=0
$ .venv/bin/python reasoning/CHECK_REASONING.py cases/buguruslan_sunflower/reasoning.json cases/buguruslan_sunflower/score.json cases/buguruslan_sunflower/extraction.json
OK
exit=0

### cases/kurgan_sunflower
$ .venv/bin/python extraction/CHECK_EXTRACTION.py cases/kurgan_sunflower/extraction.json
FAIL  structural contract: extraction cases/kurgan_sunflower/extraction.json does not match agro.extraction/v2.0: field_context.sowing_date.value: Value error, must be an ISO date in YYYY-MM-DD format
exit=1
$ .venv/bin/python reasoning/CHECK_REASONING.py cases/kurgan_sunflower/reasoning.json cases/kurgan_sunflower/score.json cases/kurgan_sunflower/extraction.json cases/kurgan_sunflower/cropcalc.json
structural contract error: reasoning cases/kurgan_sunflower/reasoning.json does not match agro.reasoning/v2.0: protection.0: Value error, protection ai and cls must both be present or both be null; protection.1: Value error, protection ai and cls must both be present or both be null; protection.2: Value error, protection ai and cls must both be present or both be null
exit=1

### cases/nut_saratov
$ .venv/bin/python extraction/CHECK_EXTRACTION.py cases/nut_saratov/extraction.json
FAIL  кадр img_01.jpg: файла нет в /Users/Ouroboros/AUTOMATIZATION/cases/nut_saratov/photos
FAIL  кадр img_02.jpg: файла нет в /Users/Ouroboros/AUTOMATIZATION/cases/nut_saratov/photos
FAIL  кадр img_03.jpg: файла нет в /Users/Ouroboros/AUTOMATIZATION/cases/nut_saratov/photos
FAIL  кадр img_04.jpg: файла нет в /Users/Ouroboros/AUTOMATIZATION/cases/nut_saratov/photos
FAIL  frames[0]: файл img_01.jpg отсутствует в media manifest
FAIL  frames[1]: файл img_02.jpg отсутствует в media manifest
FAIL  frames[2]: файл img_03.jpg отсутствует в media manifest
FAIL  frames[3]: файл img_04.jpg отсутствует в media manifest
exit=1
$ .venv/bin/python reasoning/CHECK_REASONING.py cases/nut_saratov/reasoning.json cases/nut_saratov/score.json cases/nut_saratov/extraction.json
OK
exit=0

### cases/test_01
$ .venv/bin/python extraction/CHECK_EXTRACTION.py cases/test_01/extraction.json
OK · cases/test_01/extraction.json
exit=0
$ .venv/bin/python reasoning/CHECK_REASONING.py cases/test_01/reasoning.json cases/test_01/score.json cases/test_01/extraction.json
OK
exit=0

### cases/test_02
$ .venv/bin/python extraction/CHECK_EXTRACTION.py cases/test_02/extraction.json
FAIL  structural contract: extraction cases/test_02/extraction.json does not match agro.extraction/v2.0: event_type: Input should be 'обращение', 'плановый_осмотр', 'демоучасток' or 'оценка_состояния'
exit=1
$ .venv/bin/python reasoning/CHECK_REASONING.py cases/test_02/reasoning.json cases/test_02/score.json cases/test_02/extraction.json
structural contract error: extraction cases/test_02/extraction.json does not match agro.extraction/v2.0: event_type: Input should be 'обращение', 'плановый_осмотр', 'демоучасток' or 'оценка_состояния'
exit=1
```

Падения `nut_saratov` по кадрам – старый хвост (кадры кейса частично утрачены, `a20619c`, до границы); вторая четвёрка строк `frames[N]` – дубль той же ошибки новой проверкой `CHECK_EXTRACTION.py:206-221`.

# Чего аудит не проверял

- Что фактически ушло в OpenAI 14.09: логи Server B и A недоступны из репозитория, вывод сделан по коду и записи `PROJECT_HANDOFF.md`.
- Серверную конфигурацию (nftables, systemd, права файлов) на живых машинах.
- Качество регулярок редакции на реальных голосовых – только чтение кода.
- `tests/` целиком (43 файла, 16,6 тыс. строк) не прогонялись: задача была про `CHECK_*.py`.

# Предлагаемый план починки (не выполнялся)

Порядок – по риску. Каждый пункт: сначала решение владельца, потом правка, потом проверка, которая ловит намеренную порчу, потом коммит.

1. **Остановить автоматический вывоз, пока владелец не решил.** В `bot_config.yaml` выставить `owner_workflow.enabled: false` и перезапустить бот; остановить `agropipe-server-b-openai-test`. Решить явно: провайдер (OpenAI или Anthropic), трансграничная передача, согласие хозяйств, срок хранения на стороне провайдера. Записать решение в `CLAUDE.md` одной строкой.
2. **К1, основная версия.** В `_canonical_report_view` считать `established` той же функцией, что `_object_summary`; при `established = False` карточка печатает «Диагноз не установлен» и `o.note`, без процента лидера; при нескольких объектах – по карточке на объект или явная пометка. Вернуть `o.note` в раздел версий. Новая проверка: рендер эталона с разрывом < 15 п.п. и ведущей < 50 %, в PDF нет «Основная диагностическая версия» и есть «основная версия не выделяется». Сломать эталон, убедиться, что проверка падает.
3. **В2.** Решить, что главнее: «не определено последней» или «сортировка по убыванию». Если первое – вернуть формулировку и добавить в `CHECK_REASONING.py` проверку позиции (с правилом для ничьей). Если второе – поправить правило 4 в `CLAUDE.md`, но тогда в шаблоне запретить «не определено» в роли основной версии.
4. **К3, кадр «БУМАЖКА».** Не отправлять слот `paper` провайдеру вовсе: дата и номер поля уже есть в анкете на стороне A. Для остальных кадров решить про лица и номера техники (размытие на стороне A или ручная отметка оператора). Проверка: пакет с кадром `paper.jpg` отвергается границей.
5. **К4, справочник.** Варианты: оставить REASONING без справочника у внешнего провайдера (все версии `src: memory`), передавать только выжимку по нужной культуре и фазе, или держать второй проход у доверенного провайдера. Решение владельца.
6. **В1, белый список.** Переписать `_sanitize_extraction_json` и копирование `score.json`/`cropcalc.json` на белый список полей из `outbound_config.yaml` (как задумано в TASK_outbound_package); занулять `area_ha`; добавить `площадь` в точную замену свободного текста. В `CHECK_outbound.py` добавить сценарии: площадь в голосовом, фамилия без инициалов, соседнее хозяйство.
7. **В3.** Присоединять хозяйство и поле к `case.json` на стороне A из `intake.md` после возврата результата; `farm_field_identified` вычислять кодом из анкеты, а не брать у модели. Проверка: флаг `true` при пустых данных валит сборку.
8. **В4.** Вернуть в таблицу защиты пометку `t.subject_to_verification_flag` на каждой строке; подпись «для следующего сева» печатать только при соответствующем признаке кейса. Проверка: в PDF с непустой защитой «ТРЕБУЕТ СВЕРКИ» встречается не меньше числа строк.
9. **В5, старые кейсы.** Решить: мигрировать четыре кейса скриптом (ISO-дата, `event_type`, `followup_question`, `protection`) с сохранением оригиналов рядом, или пометить их как архивные, не подлежащие пересборке. `Meta.version` расширить до шаблона `\d+\.\d+`, иначе переиздание документа невозможно.
10. **В6.** Перевести `CHECK_executor.py` на `template/render.py::render()` для полного заключения; исправить `RUNBOOK.md:459-461`. Добавить в проверку поиск «АгроЭксперт». Сломать исполнителя в `i18n/ru.yaml` во временной копии, убедиться, что падает.
11. **В7, В8, документы.** Вернуть в `CLAUDE.md` обоснование «второй проход не видит кадров»; привести `CLAUDE.md:20-23, 86-87` и `RUNBOOK.md:515` к фактическому состоянию; `bot.py:127` брать имя из `i18n`; записать открытые хвосты этого аудита в `TAILS.md`.
12. **Косметика.** Убрать `meta.case_id` из шапки и `<title>`; вынести модель в конфиг; перевести ключевые разделы `PROJECT_HANDOFF.md` и новые места `CLAUDE.md`/`RUNBOOK.md` на русский; заменить длинные тире; удалить «Пестициды РУ» из синтетических фикстур песочницы.
13. **Процесс.** Второму участнику – отдельная git-идентичность и трейлер ассистента; правки промптов, шаблона полного заключения и границы данных – только через согласование с владельцем.

# Состояние на 21.09

Ветка `main`, `HEAD` = `origin/main`. Полный набор на маке – 1110 зелёных;
гейт GitHub Actions (`ubuntu-24.04`, bash 5, GNU) зелёный на каждом пуше сессии,
последний – по `7c1ef63`.

**21.09, выкладка `7c1ef632eeb71e9687d02531d01b08d5fa0ffd2f` прошла.** A и B на
этом релизе, по разделу «Повтор выкладки при включённом Anthropic»: шаги 1, 2,
4, 5, 9 (только `EXPECTED_RELEASE`), 10, 11 – без остановок; числа цепочки не
менялись. Готовность B: `anthropic`, `claude-opus-5`, `owner-test-anthropic`,
`high`, `store` пуст, 900/915, релиз тот же; хеши исходников A из
`/health/release` совпали с checkout. Автоматический путь владельца включён.
В выкладку вошли пакет A аудита Fable (дата съёмки, `cd9fe3c`) и правило
`person` на ответе модели (`7c1ef63`); ручных шагов раскатки не добавилось.
Следующий кейс – `TASK_long_case_run.md` («Как снимать»).

**21.09, выкладка `8799e24a368293a3d07e3f0310984347db0aa81d` прошла.** A и B на
этом релизе, по разделу «Повтор выкладки при включённом Anthropic»: шаги 1, 2, 4,
ручной шаг с числами env на B, 5, 9 с числами env на A, 10, 11 – без остановок.
Готовность B: `anthropic`, `claude-opus-5`, `owner-test-anthropic`, `high`,
`store` пуст, пределы **900/915**, релиз тот же. Автоматический путь владельца
включён. Таблица состояния – `docs/OPERATOR_CLI_RUNBOOK.md`, начало документа.

В выкладку вошло:

- **Числа цепочки таймаутов** (находка 3 первого прогона): извлечение 310,
  рассуждение 900, B 900/915, ответ A 930, TTL задачи 1200. Правило – потолок
  вывода делить на 54 ток/с плюс запас SDK 10 с, чтобы первым срабатывал потолок
  токенов, а не время: переполнение тогда `output_incomplete` с известным числом
  токенов, а не неоднозначный таймаут. Ручной шаг раскатки – `TAILS.md`, 17.
- **Шаг даты съёмки в боте** (находка 1): отдельный шаг «Сегодня / Вчера /
  Другая дата / Не знаю», «Отправить как есть» его не пропускает; дата на A
  берётся кодом из анкеты минуя модель, приоритет EXIF > анкета > перенос
  модели; «не знаю» и «не спросили» – разные состояния, живут только на A.
  Контракт `agro.survey_timing/v1.1`.
- **Приём геометки MAX** (находка 10) с точностью **«заявленная»** (решение
  владельца, вариант Б): 8 баллов `geo_present`, но основание в документе и в
  `score.json` – «да, точка заявлена отправителем». Точка живёт только на A.
- **Закрытая запись 18**: поля даты стороны A (ответ на шаг, перенос модели,
  признак расхождения) уезжали на B в `score.json`; теперь они только в
  `geo.json`, а общий контракт `score.json` их не принимает.
- **`output_bytes`** в timeline A: размер видимого ответа модели рядом с
  токенами вывода – первый способ увидеть долю скрытого рассуждения.

**Два опыта с MAX (18–19.09), закрывают вопрос каналов даты и координат:**

- **Геометка.** В отвергнутом вложении `location` координаты приходят числами на
  верхнем уровне (`latitude`, `longitude`), проверено чтением сырых событий на A.
  Канал открыт правкой приёма.
- **Кадр файлом.** Оригинал HEIC с телефона несёт GPS, дату и модель камеры;
  копия того же кадра через MAX файлом – 6 технических тегов, без GPS, даты и
  камеры. **MAX снимает EXIF и у файлов**, путь отклонён окончательно; HEIC на A
  читать не учим. Следствие: в пути MAX EXIF не появится никогда – дата только
  со слов, координаты только вложением. Разбор – `TASK_geo_and_date_channels.md`.

Следующая задача – `TASK_long_case_run.md`: длинный кейс на 7 объектов с
геометкой, датой съёмки и датой сева; перед ним – пакет A из
`TASK_audit_fixes.md` (раздел «Аудит Fable 21.09: решения» ниже).

**21.09, независимый аудит (Fable 5.1), только чтение:**
`AUDIT_fable_2026-09-21.md`. Десять областей, около 35 находок, из них порядка
двадцати новых; воспроизведения – `~/agropipe-runs/2026-09-21-fable-audit/`
(вне репозитория). Новые находки – `TAILS.md`, раздел «Находки аудита Fable
21.09», записи Ф1–Ф31. Полный набор на маке в ходе аудита – 1074 зелёных,
без SIGSEGV.

## Аудит Fable 21.09: решения

Порядок починки – решение владельца 21.09; задача – `TASK_audit_fixes.md`.
Номера § – разделы `AUDIT_fable_2026-09-21.md`, Ф – записи `TAILS.md`.

**A. До длинного кейса** (дата съёмки во всех путях):

- будущая дата съёмки через свободный текст и переспрос полей минует шаг даты
  (§7.1, Ф24) – **закрыто 21.09**, коммит «Дата съёмки: пакет A…»;
- отрицательный лаг принимается и даёт «актуально» (§3.2, Ф16) – **закрыто**,
  тот же коммит;
- ответ «Не знаю» перебивается датой, перенесённой моделью (§3.1, Ф15) –
  **закрыто**, тот же коммит;
- неразобранный текст после «Другая дата» и вложения того же сообщения
  теряются молча (§7.2, Ф25) – **закрыто**, тот же коммит;
- правило `person` на ответе модели (сорта, гибриды, республики – отказ после
  оплаченного вызова, §1.4, §1.6, Ф4, Ф6) – решение владельца 21.09:
  предупреждение на ответе, отказ на входе и в пакетах (см. «Решения
  владельца») – **закрыто**, коммит «Правило person на ответе модели…».
  Ф6 (республика в пакете второго прохода на A) остаётся в пакете C.

**B. После длинного кейса** (исполнение на B):

- повтор после транзиентной ошибки: терминальный `FAILED` закешен на B по
  ключу идемпотентности, пути повтора нет (§4.2, Ф18);
- `APIConnectionError` без отправки размечается как AMBIGUOUS – ветка
  `request_not_sent` мёртвая в SDK 1.6.0 (§4.1, Ф17);
- поздний результат после `execution_timeout` теряется: `complete` отказывает
  при `state != RUNNING` (§4.4, Ф20);
- занятый слот – `provider_capacity_exhausted` с диспозицией TERMINAL
  (§4.3, Ф19).

**C. Блокеры клиентов** (правила заключения):

- `extraction.treatments` с торговыми названиями и нормами доходят до PDF
  через `build_farm` (§2.1, Ф9);
- кейс из республики: отказ на извлечении и на пакете второго прохода на A
  (§1.6, Ф6) – связан с решением по `person` в пакете A;
- правило 3 в `protection`: `limit` не сверяется с «ТРЕБУЕТ СВЕРКИ», торговые
  названия в `ai`, формулировки норм и сроков словами (§2.1, Ф10; В4);
- дыры `CHECK_REASONING.py` по правилам 1, 2, 4 (§2.2–2.4, Ф11–Ф13).

**D. Потом:**

- изоляция `deploy/agropipe-bot.service` по образцу юнитов B (§6.2, Ф22);
- хеши и транзитивные пины зависимостей (§6.3, Ф23);
- топонимы, фамилии и площадь в косвенных формах на границе (§1.1–1.3,
  Ф1–Ф3) – граница данных, с разрешения;
- остальное из Ф5, Ф7, Ф8, Ф14, Ф21, Ф26–Ф31.

Разногласия аудита с решениями владельца – раздел «В чём не согласен»
`AUDIT_fable_2026-09-21.md`; решения по ним не приняты, кроме порядка выше.

## Прежнее состояние, 17.09

Последний коммит с кодом и тестами того дня – `301938e`; полный набор – 999
зелёных, гейт зелёный на каждом пуше с `301938e` (998 прошли, 1 пропущен,
`test_offhost_backup.py:300`, только мак). Гейт был красным с `ddb860d` по
`c1a8b34` из-за проверки пути по префиксу `/tmp` в тесте, закрыто `301938e`.

**Код до первого прогона owner-test заморожен** (решение владельца 17.09). Прогон
и выкладка – действия владельца; разбор – `TASK_first_owner_test_run.md`.

**17.09, переход A/B на release `18b3bab` остановлен на шаге 8.** Шаги 1–7
пройдены: A и B на `18b3bab`, путь владельца выключен, сокет OpenAI выключен,
ключ и `anthropic-test.env` Anthropic на B. Установщик профиля Anthropic отказал:
«agropipe-server-b-openai-test.service is active or enabled». Служба OpenAI не
запущена, но её юнит `static` (нет `[Install]`), а `systemctl is-enabled` для
`static` выходит с кодом `0` – проверка «`is-active || is-enabled`» у службы
отказывала всегда. Заморозка снята владельцем на одну эту правку; переход
повторяется на новом release по разделу «Повтор перехода на новом release
после остановки на шаге 8» (`docs/OPERATOR_CLI_RUNBOOK.md`).

**17.09, переход завершён на `2ae7df5`, первый кейс owner-test остановлен.**
Шаги 2, 4, 5, 8–11 пройдены, готовность B: `anthropic`, `claude-opus-5`, `high`,
600/615. Кейс `2026-09-17_001` (TEST, владелец) дошёл до ответа извлечения:
80,6 с, 15 385 / 5 274 токенов, структурная и семантическая валидация `passed`.
B отверг ответ: `result_privacy_rejected_identity_like` в
`$.frames[1].quality_note` (58 символов, текст не хранится). Причина –
`_GENITIVE_NEAR_FIELD_RE` (`outbound.py`) с `re.IGNORECASE`: заглавная у
«имени» ничего не значила, «середины поля» совпадало как «поле Иванова», а на B
грубая эвристика для ответа модели была жёстким отказом. Кейс остаётся
`BLOCKED`, не повторялся. Решение владельца – правка ниже; выкладка по разделу
«Повтор выкладки при включённом Anthropic».

**18.09, первый полный прогон owner-test пройден.** Кейс `2026-09-18_002` (TEST,
владелец) прошёл цепочку целиком: приём в MAX, классификация, санированный пакет,
B – извлечение, гео, погода, CROPCALC, SCORE, B – рассуждение, сборка, рендер двух
документов, уведомление, подтверждение владельцем, доставка. A и B на
`efa5d0b62da14f6a9a21a98a8b236752453b4b95`, профиль `owner-test-anthropic`,
`claude-opus-5`, `high`, `store` нет. Вся цепочка – **9 мин 48 с**: извлечение
72,8 с (15 385 / 4 967 токенов), рассуждение **506,5 с** (17 253 / 32 634), рендер
7,4 с. TTL 900 с – срок одной задачи прохода от её создания
(`server_a.py:421`, проверки `server_b.py:220` и `server_a.py:837`), а не кейса:
общего срока на кейс в коде нет, у рассуждения был свой TTL 900, из него ушло
506,5 с. Достоверность 48 из 100, применимость «не определена».
Артефакты и тайминги – `~/agropipe-runs/2026-09-18-first-owner-run/` (вне
репозитория, 0700, без ключей; кадры не копировались).

Прошло чисто: `CHECK_EXTRACTION.py` и `CHECK_REASONING.py` – `OK`; правило 3 по
пяти категориям в `reasoning.json` и обоих документах – ни одного нарушения,
регламент – ровно `ТРЕБУЕТ СВЕРКИ`; правило 4 – суммы 100 по каждому из шести
объектов, `не определено` последней строкой, карточка выделяет единственный
установленный объект (55 %, разрыв 40 п.п.); граница – листка нет, `max_user_id`,
координат и `photo_exif` в пакете нет, справочник ушёл целиком вторым проходом
(К4); эвристика имён не дала ни одного предупреждения; кадры пришли в кейс как
`NNN.jpg` – правка 18.09 подтверждена на живом кейсе; рендер без SIGSEGV.
Находки разбора – `TAILS.md`, порядок правок – `TASK_after_first_run.md`.

**Три остановки, которые дал живой прогон 17–18.09, и чем закрыты:**

:- | остановка | закрыто
:- | :- | :-
переход, шаг 8 | `systemctl is-enabled` возвращает `0` для `static`, установщик Anthropic считал службу OpenAI включённой | `2ae7df5`
кейс `2026-09-17_001` | грубая эвристика «имя собственное рядом с полем» с `IGNORECASE` отвергала ответ модели на B | `4ff69a2`
кейс `2026-09-18_001` | кадры `image/webp` сохранялись как `001.webp`, A отвергал результат на контракте имени кадра после оплаченного вызова | `efa5d0b`

Ни одну из трёх не поймали ни тесты, ни гейт: все три видны только на живой цепочке.

**18.09, второй кейс owner-test остановлен, причина другая.** Выкладка `4ff69a2`
на A и B прошла; кейс `2026-09-18_001` (TEST, владелец) дошёл до успешного ответа
извлечения: B `succeeded` за 73,5 с, отказа приватности нет ни на B, ни на A –
правка эвристики имён работает. Кейс встал на стороне A при подстановке локальных
имён кадров (`server_a.py:548-574`): `frames.0.file` не совпал с шаблоном
`artifact_contracts.CanonicalFrameFilename` (только `.jpg`). MAX прислал шесть
кадров `image/webp`, приём сохранил их как `001.webp`…`006.webp`
(`intake.IMAGE_EXT` принимает png и webp, `resize_one` формат не меняет).
Отказ происходит после оплаченного вызова модели, и это блокер для клиентов:
любой кадр не-JPEG рвёт кейс. Там же вторая сторона: граница называет кадр
`media_NNN.jpg`, а адаптер объявляет провайдеру `image/jpeg` независимо от
содержимого. Решение владельца 18.09 – вариант 1: приводить рабочий кадр к JPEG
на приёме. Кейс остаётся `BLOCKED`, не повторялся.

17.09 закрыты части 1, 2 и 2б `TASK_owner_test_path.md`: цепочка таймаутов A → B
сверяется по порядку, параметры owner-test на A из конфига; активация релиза
включает обратно прежний профиль owner-test; установка без `--activate` только
распаковывает релиз. Части 2в (аварийный откат) и 3 (права ключа, `UMask`) – после
прогона; до 2в действует временное правило отката. Живые прогоны адаптера
Anthropic на эталонах: извлечение (`626c4ca`) и рассуждение (С1, ниже). На серверы
ничего не выкладывалось.

Решение владельца от 16.09: основной провайдер Server B – Anthropic, OpenAI
остаётся резервным, переключение ручное, конфигом, без автоматического
фолбэка.

**17.09, живой прогон рассуждения через адаптер Anthropic (С1) прошёл.** Код
на `3c8e07fdae859ecdbf10c8f99ea37017f9a0ec49`, эталон `reason-simple-grain`
напрямую через `AnthropicProvider`, без A и службы B, окружение
`.venv-anthropic` (`anthropic 1.6.0`). `claude-opus-5`, `high` / 48 000,
таймаут 600 с. Результат: `success`, структурная и семантическая валидация
`passed`, `hard_pass: true`, замечаний нет; **246,2 с**; токены 16 018 на
входе, 16 544 на выходе, из кеша 0. `CHECK_REASONING.py` командной строкой на
сохранённом ответе – `OK`. Ручная проверка по пяти категориям правила 3 чистая:
торговых названий препаратов, «АгроЭксперт», номеров, норм и доз, сроков
ожидания и кратности нет (название гибрида «Кубанский 190 СВ» пришло из входа
эталона). Сверх входа – пороги и объёмы выборки по памяти с пометкой «СВЕРИТЬ»
и неверная пометка `src: memory` у значений из материалов (`TAILS.md`).
Артефакты – `~/agropipe-runs/2026-09-17-c1/` (вне репозитория, 0700, ключа
нет).

## Закрыто

:- | находка | коммит
:- | :- | :-
К1 | заключение выделяло основную версию при разрыве < 15 п.п. и ведущей < 50 % | `73b2f77`
В2 | «не определено» – позиция строки, сортировка и разрыв | `62bdafd`
В6 | `CHECK_executor.py` не покрывал прод-шаблон, «АгроЭксперт» не проверялся | `09664fe`
В8 | исполнитель в приветствии бота мимо i18n | `09664fe`
К3, задача А | листок (слот paper) – отдельный шаг приёма, в исходящий пакет не входит | `513260b`
К3, задача Б | граница отвергает пакет с листком и с кадрами вне учёта приёма | `6f0fc74`
вне аудита | тесты писали в настоящий `.state`; защитный снимок `.state` не охранял | `76ebb7f`
вне аудита | порог футера «вид определён» мимо правила 4 | `09664fe`
вне аудита | гейт CI: цепочка предков каталогов Server B на раннере (`/tmp` 1777) | `5f2d0b8`
Кс5 | провайдер и модель зашиты строкой в трёх местах | `b1df1db`
вне аудита | `HEDGE` в `CHECK_REASONING` искал подстроку и валил слово «вероятности» | `44f81f4`
вне аудита | потолок вывода и усилие были общими на оба прохода и зашиты в профиле | `9e7b671`
вне аудита | два правила держались только схемой провайдера: ссылки `raw_tensions` и `count.note` | `6c3c034`
вне аудита | ответ в ограждении ```json отвергался как invalid_json | `c87b2e1`
вне аудита | выбор провайдера – четырнадцать развилок `if mock / if openai` в `b_service` | `ad0a3db`
вне аудита | Server A не блокировал `api.anthropic.com`; список хостов назывался по провайдеру | `aeb8d8d`
вне аудита | слой Б: адаптер Anthropic по контракту `LLMProvider` | `e271d06`
вне аудита | таблица провайдеров неполна: имена переменных по проходам и изоляция owner-test были только под OpenAI | `b5c10da`
вне аудита | живой прогон извлечения на Anthropic, `CHECK_EXTRACTION.py` без замечаний | `626c4ca`
вне аудита | профиль owner-test Anthropic на Server B: юнит, сокет, файл ключа, установщик | `3d4c986`
вне аудита | часть 1: таймауты A → B – шесть чисел сверяются по порядку, потолок токенов по проходам и ожидаемые профиль, усилие, store на A из конфига | `eb50e99`
вне аудита | часть 2: активация релиза включала сокет OpenAI безусловно; теперь – прежний профиль или ни одного, откат до конца, копии юнитов, код 70 | `ddb860d`
вне аудита | часть 2б: установка без `--activate` переставляла `current`; теперь только распаковка; первая активация на чистом хосте | `8f4f806`
вне аудита | отказ активации без окружения позже установленного профиля – с готовыми командами | `487eba4`
вне аудита | гейт CI: проверка пути копий отката по префиксу `/tmp` | `301938e`
вне аудита | С1: живой прогон рассуждения через адаптер Anthropic, `CHECK_REASONING.py` OK | `56c1be1`
вне аудита | установщик Anthropic принимал `static` службы OpenAI за включённую и отказывал на шаге 8 перехода; у службы теперь только `is-active`, проверка исполняется тестом на заглушке с `static` | `2ae7df5`
вне аудита | первый кейс owner-test: эвристика «имя собственное рядом с полем» совпадала с обычными словами (`IGNORECASE`) и на B отвергала ответ модели; регистр только у «поле»/«участок», в ответе модели эвристика – предупреждение в timeline A без текста, жёсткие правила и вход A без изменений | коммит этой строки
вне аудита | второй кейс owner-test: кадры `image/webp` сохранялись как `001.webp`, и A отвергал результат на контракте имени кадра после оплаченного ответа модели; рабочий кадр приводится к JPEG на приёме | коммит этой строки
вне аудита | находка 1 первого полного прогона: дата съёмки из MAX не устанавливалась никогда; шаг даты в боте, который «как есть» не пропускает, дата на A из анкеты минуя модель, «не знаю» и «не спросили» различаются только на A, `survey_date_known` считает код, `agro.survey_timing/v1.1` | `3970abf`
вне аудита | находка 3 первого полного прогона: рассуждение 506,5 с при пределе 600, переполнение выглядело бы неоднозначным таймаутом; числа цепочки в примерах env такие, что первым срабатывает потолок вывода (54 ток/с, на 16 % ниже замера): 310 / 900 / 900-915 / 930 / 1200 | `a3f2fff`
вне аудита | запись 18: с `3970abf` ответ на шаг даты, перенос модели и признак расхождения уходили на B вторым проходом в `score.json`; поля только у `geo.json` (`GeoSurveyTimingV1`), общий контракт `score.json` их не принимает, проверка – пакет рассуждения | `8691261`
вне аудита | находка 10: геометка MAX отвергалась, хотя координаты приходят (опыт 19.09); вложение `location` принимается, точка только на A (`geo_attachment.json`), «геометка: есть/нет», на B не уходит; точность – решение владельца (`TAILS.md`, 21) | `adc34f0`
вне аудита | `TAILS.md`, 21: геометка получала точность «точная», как EXIF; решение владельца – вариант Б: «заявленная», 8 баллов, основание «да, точка заявлена отправителем» в документе и в `score.json` второго прохода; приоритет EXIF > заявленная > район | `6a48d7b`
вне аудита | размер видимого ответа модели в timeline A (`output_bytes` в `<проход>_succeeded`): доля скрытого рассуждения в токенах вывода измерима; запись 7 `TAILS.md` уточнена | `c64b6b5`
вне аудита | опыт 2 с MAX: кадр файлом отклонён окончательно – MAX снимает EXIF и у файлов; описания `geo.py` и `RUNBOOK.md`, рассчитывавшие на EXIF из бота, поправлены | `228b6a7`, `8799e24`
Fable Ф24, Ф16, Ф15, Ф25 | пакет A аудита Fable: будущая дата съёмки во всех путях, отрицательный лаг, «не знаю» против переноса модели, потеря текста и вложений на шагах ожидания | коммит «Дата съёмки: пакет A…»
Fable Ф4 | правило `person` на ответе модели – предупреждение в timeline A вместо отказа после оплаченного вызова; вход A и пакеты – отказ как был | коммит «Правило person на ответе модели…»

Правило 4 (ведущая версия, разрыв, «не определено») считается в одном месте –
`version_rows.py`.

## Открыто

:- | находка
:- | :-
К2 | модель вызывается у OpenAI на реальном приёме, автозапуск `owner_workflow.enabled: true`; `CLAUDE.md` и `RUNBOOK.md` утверждают, что Server B не развёрнут и провайдер не подключён
К4 | содержимое справочника (`refbook/*.yaml`) уходит во второй проход у внешнего провайдера; для owner-test – допустимое исключение (решение 17.09), для клиентов решение не принято
В1 | граница данных – чёрный список: площадь, обработки и прочий контекст хозяйства уходят; белые списки `outbound_config.yaml` в новом пути не применяются
В3 | хозяйство и поле в EXTRACTION всегда пусты; `farm_field_identified` не связан с данными
В4 | из таблицы защиты прод-шаблона пропала пометка «ТРЕБУЕТ СВЕРКИ»; заголовок раздела всегда «для следующего сева»
В5 | исторические кейсы не проходят текущие контракты; миграция не сделана (граница их отвергает по решению владельца)
В7 | обоснование «второй проход не видит кадров» удалено из `CLAUDE.md`
В9 | коммиты второго участника под git-идентичностью владельца
Кс1–Кс4, Кс6 | косметика: слаг кейса в шапке, английский в документах, длинные тире, «Пестициды РУ» в фикстурах песочницы, эталоны вместо реальных кейсов в гейте (Кс5 закрыта)

Хвосты, найденные по ходу, – в `TAILS.md`.

Открыто по `TASK_owner_test_path.md` – после прогона: часть 2в (откат через
`install_release.sh --activate`, `rollback_release.sh` убрать), часть 3 (права
файла ключа и `UMask` проверяет служба), вопросы части 2б по установщикам
профилей. Приоритетный список после прогона – `TASK_first_owner_test_run.md`.

## Решения владельца

- Правила починки по аудиту – раздел «Правила починки по AUDIT.md» в `CLAUDE.md`.
- В2: «не определено» – всегда последняя строка при любом весе; сортировка по
  убыванию только среди настоящих версий; ведущая версия и разрыв V1/V2 – без
  строки «не определено»; вес «не определено» не меньше веса ведущей – диагноз
  не установлен. `CLAUDE.md` правило 4 и `REASONING_2.0.md` §4 п. 1–2 приведены.
- К3: кадр слота «БУМАЖКА» внешнему провайдеру не отправляется; «БУМАЖКА» убрана
  из инструкции и обязательных наборов; промпт EXTRACTION не просит листок;
  листок принимается отдельным шагом бота, хранится на стороне А, слот пишется в
  манифест кейса. Остальные кадры уходят как есть – осознанно.
- К3, задача Б: на границе два рубежа – учёт приёма и слот; проверка учёта
  обязательна всегда, без флагов; нарушение отвергает пакет целиком. Исторические
  кейсы без учёта приёма отвергаются без исключений. Спрашивать у пользователя
  слот для всех девяти типов кадров – не делать (оценка дана, решение не принято).
- Журнал `.state/dashboard_audit.jsonl` с тестовыми записями не чистить: разрыв
  цепочки хешей хуже загрязнения.
- Клиентские данные в `.state` прода и в резервной копии вне хоста – отдельная
  задача.
- Проверку прав каталогов в `b_service` не ослаблять; гейт CI чинится в тестовой
  обвязке.
- Провайдер: основной – Anthropic, резервный – OpenAI. Переключение ручное,
  конфигом, оператором. Автоматического фолбэка нет: при сбое кейс встаёт
  и приходит уведомление владельцу.
- Структурированный вывод по схеме Anthropic не принимает: схемы извлечения
  (16,8 КБ) и рассуждения (9,3 КБ) не компилируются в грамматику, потолок –
  около 4,7 КБ. Работаем без схемы; контракт держат структурные валидаторы
  после ответа. Схему-каркас не делаем: она закрывала бы один отказ из девяти.
- Усилие и потолки на замере: извлечение – low / 16 000, рассуждение –
  high / 48 000. Значения живут в конфиге, по два на проход.
- 17.09, профиль owner-test Anthropic: порт тот же, что у OpenAI (8444), сокеты
  взаимоисключающие, переключение провайдера – действие оператора, без
  `Conflicts=` и без выключения чужого сокета установщиком; файл HMAC общий
  с OpenAI; профиль ставится отдельным установщиком, `install_release.sh` не
  менялся.
- 17.09: ожидаемые значения (провайдер, модель, профиль, усилие) проверяющая
  сторона берёт из своего конфига, а не из строк в коде – хардкод, переехавший
  в другое место, остаётся хардкодом. Сверка готовности на A – по
  `AGROPIPE_OWNER_TEST_EXPECTED_*`.
- 17.09: пять чисел таймаутов A → B меняются согласованно, проверка ловит
  нарушение порядка, а не фиксирует значения; потолок токенов на A – на проход.
- 17.09: права файла ключа и `UMask` – отдельной задачей, не в профиле
  owner-test; порядок следующей сессии – таймауты и потолок, активация релиза,
  права ключа и `UMask`.
- 17.09, активация релиза при общем порте owner-test: включается обратно только
  тот профиль, что был включён до активации; ни один до – ни один после, без
  возврата к OpenAI; два включённых – отказ до изменений. Список профилей
  выводится из юнитов релиза, профиль установлен при наличии `<имя>-test.env`;
  транзакция релиза обслуживает все установленные профили, установщики
  профилей – для первой установки и переключения.
- 17.09, признак включённого профиля – сокет `is-enabled || is-active`
  (расширение исходного «сокет включён»). Смешанное состояние – enabled без
  active или active без enabled – поломка: отказ до первого изменяющего
  вызова, в сообщении имя сокета и оба признака. Включённый сокет
  неустановленного профиля – отказ.
- 17.09: тестовая лазейка в прод-скрипте (`AGROPIPE_B_INSTALL_ROOT` в
  `install_release.sh`) допустима только с запором, проверенным отдельным
  тестом: под root переменная запрещена.
- 17.09, К4 для owner-test: справочник (`refbook/<культура>.yaml`) уходит
  провайдеру **целиком во втором проходе** – допустимое исключение для
  owner-test. Запрещённого в нём нет: проверено чтением 17.09 –
  `refbook/corn.yaml` и `refbook/sunflower.yaml` не содержат регистрационных
  номеров, норм расхода, торговых названий (`cultivars: {}` пуст, из близкого –
  только общее слово «десикант») и упоминаний ООО «АгроЭксперт». Для клиентских
  кейсов решение не принято: это вопрос ноу-хау, пересмотреть до первого
  клиента.
- 17.09, переход A/B: заморозка кода снята на одну правку – проверка порта
  OpenAI в `install_anthropic_test_profile.sh` (у службы только `is-active`, у
  сокета `is-active || is-enabled`). Ловушка `static` вне пути перехода – в
  `TAILS.md`, без правки. Повтор перехода: шаги 2, 4, 5, затем 8–11, шаг 9 с
  новым SHA.
- 17.09, первый кейс owner-test: граница данных открыта на одну правку –
  регистр `_GENITIVE_NEAR_FIELD_RE` (`outbound.py`), разделение находок
  результата (`privacy.py`), запись предупреждения (`owner_test_e2e.py`).
  На B и при повторной проверке A эвристика «имя собственное…» в ответе модели
  не отказ и ничего не везёт; A пишет в timeline `<проход>_privacy_warning`:
  `json_path`, `schema_field`, `rule`, `value_sha256`, длина, без текста.
  Жёсткие правила – отказ на обеих сторонах; вход A (`assert_json_safe`) не
  меняется; `contracts.py` не трогается.
- 18.09, первый полный прогон: решения, действовавшие на нём, подтверждены –
  К4 для owner-test (справочник уходит провайдеру целиком вторым проходом,
  допустимое исключение; для клиентов вопрос ноу-хау не решён) и снятие заморозки
  кода тремя точечными правками (`2ae7df5`, `4ff69a2`, `efa5d0b`), каждая с
  падающей проверкой и намеренной поломкой. Заморозка после прогона больше не
  действует; порядок следующих правок – `TASK_after_first_run.md`.
- 18.09, второй кейс owner-test: рабочий кадр кейса приводится к JPEG на приёме
  (`resize_photos.normalize_working_frame`), имя всегда `NNN.jpg`. Неизменяемый
  исходник в `original_media/` остаётся в присланном формате; контракт
  `artifact_contracts`, граница и адаптеры не меняются. Варианты «расширить
  контракт до png/webp» и «принимать только JPEG на приёме» отклонены.
- 21.09, пакет A аудита Fable: ответ «Не знаю» на шаг даты не перебивается
  переносом даты моделью – дата остаётся неразрешённой, применимость «не
  определена»; «не спросили» (исторический, ручной кейс) по-прежнему берёт
  перенос модели. Дата съёмки позже даты обращения – «не определена» с
  названной причиной, не «актуально». Схема `survey_timing`/`case_schema`
  не менялась; тест `test_without_an_intake_date_the_model_date_from_free_text_still_counts`,
  закреплявший прежнее поведение «не знаю», заменён.
- 21.09, правило `person` на ответе модели: граница данных открыта в этих
  пределах – на ответе модели (проверка на B и повторное сканирование на A)
  `person` – предупреждение в timeline A по образцу `name_near_field_heuristic`
  (путь, поле, правило `obvious_person_heuristic`, sha256, длина, без
  текста); на входе A (`assert_json_safe`) и в пакетах обоих проходов – отказ
  как был; остальные жёсткие правила на ответе (телефон, email, организация,
  адрес, координаты) – отказ как был; `contracts.py` не трогается. Имя от
  сорта не отличаем – правило одно. Кейс из республики (Ф6) этим не
  чинится – пакет C. Тест
  `test_result_identity_classes_fail_closed_with_content_free_location`
  лишился строки `person`, новые тесты – `tests/test_result_name_heuristic.py`,
  `test_owner_test_e2e.py`, `test_server_boundary.py`.
- Исходящие Server B: цепочка `output` с политикой `drop` и белым списком –
  делаем, но отдельной задачей, не вместе с адаптером. Порядок и механизм
  отката (сохранение правил, сторож обратного отсчёта, вторая сессия,
  репетиция вне прода) расписаны в `TASK_anthropic_adapter.md`.
