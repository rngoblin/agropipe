# AGROSCAN R10-A — Knowledge Architecture

Дата локального аудита: 12.10.2026. Режим: READ-ONLY / Architecture & Design Decision.
Единственная запись: этот отчёт. Реализация не выполнена.

## 1. Executive Summary

**Решение: READY для согласования архитектуры и отдельного запуска R10-B; HOLD для Treatment-ready и production-внедрения.** Это не разрешение выполнять следующие этапы.

**VERIFIED.** Разрыв имеет три разные причины: (1) торговые препараты и регламентные значения отсутствуют в проверенных источниках и запрещены текущим REASONING prompt; (2) короткий production-лист не переносит подробности защиты, которые присутствуют в полном документе; (3) V1–V3 сознательно исключают неподтверждённые назначения. В V3 protection=[] уже в REASONING и case.json. Исправление одной вёрстки не создаст проверенные сведения. См. разделы 3–5 и [C08], [C13], [C14].

**VERIFIED.** В шести из девяти основных кейсов есть 20 непустых ai-строк (некоторые обозначают класс или пример вещества), в седьмом — три класса с ai=null. Все 20 ai-строк присутствуют в сохранённых полных HTML/PDF; в коротких листах их нет. Никакая из этих строк не доказана как зарегистрированный торговый препарат с применимым регламентом. Старый PDF — свидетельство отображения, а не разрешение использовать рекомендацию.

**INFERRED — выбранная архитектура.** Четыре раздельных слоя: CropIdentity, DiagnosticProfile, CalculationCapability, ProductRegistry. Хранилище первого этапа — небольшие версионируемые YAML/JSON с ручным review и детерминированной выборкой. RAG пока не нужен. Модель формирует гипотезы и запрос по разрешённым ID; поиск и копирование регистрационных значений выполняет код на A. Новая LLM-стадия не требуется.

Первый профиль — озимая пшеница. Пример ниже является draft-каркасом без агрономических чисел, названий болезней/препаратов и выдуманных источников. Диагностический профиль не включает торговые препараты и не активирует расчёт GDD.

Для полезного ограниченного пилота достаточно Diagnostic и безопасного Actionable: наблюдения, дифференциальные версии, три конкретных действия по обследованию и объяснение недостающих данных. Treatment-ready — отдельная возможность после R10-D, а не обязательный результат каждого обращения.

## 2. Current Architecture

### Preflight и метод

**VERIFIED.** HEAD 75346770e70ac3a723cc9a3f98e6991cf5afa0c8; ветка r09-diagnostic-safety. Ветку не переключали. Дерево содержит 666 исходных отслеживаемых/неигнорируемых файлов; до аудита уже были незакоммиченные изменения R09/R09.1 и другие отчёты. Существовали оба отчёта R09, все PDF/HTML/CSS/PNG V1–V3, case_inventory.json, recommendation_trace.json и prototype_report.md V3. Каталог cases содержит 14 прямых каталогов: 9 основных, 2 синтетических с диагностическими артефактами и 3 служебных/неполных.

Базовые агрегаты SHA-256 по путям, размерам, mtime и содержимому, снятые в памяти перед записью:
- рабочие файлы: d739b827953e5e45385a0ea1d09e3263e4d0d429d83e6f31bf5a8a7d46c6dc3f;
- cases (525 файлов): d313f158166ab705079917b9d5abfbcced6273581403a4bbc8b2ee502f7c8541;
- V1/V2 (24 файла): 2f79e228ad2e39e77c556bd2eb3bc7f7cee8307d99d21c9f1e7965a50d5c4668;
- V3 (17 файлов): 8cb9f29f7824ba09fd2be1bea81e104935f6b72c65b59aac9b7bdad97aeb50e1.

Только чтение и статический анализ, локальные вызовы валидаторов/pure helpers, извлечение текста сохранённых PDF. Python запускался с PYTHONDONTWRITEBYTECODE=1; при проверке кейсов сетевые события заблокированы audit hook. Сборщики кейсов, production render, GEO/WEATHER CLI, LLM, acceptance/replay и отправка не запускались. Промежуточные файлы не создавались.

Метки: **VERIFIED** — прочитанный код или воспроизведённая локальная проверка; **INFERRED** — проектное решение/вывод; **UNKNOWN** — сведений недостаточно. Исторические отчёты не заменяют проверку текущего кода.

### Фактический поток

~~~mermaid
flowchart LR
 I[Intake / media / transcript] --> E[EXTRACTION]
 E --> G[Geo и survey timing]
 G --> W[Weather при наличии входов]
 E --> C[CROPCALC]
 W --> C
 E --> S[SCORE]
 G --> S
 E --> R[REASONING]
 C --> R
 S --> R
 F[Два локальных refbook] --> R
 R --> A[admission]
 A --> J[case.json]
 J --> P[presentation adapter]
 P --> H[full / list HTML]
 H --> D[PDF и publication]
~~~

Диаграмма — **VERIFIED** для прочитанного owner-test orchestration, а не утверждение о всех внешних установках: owner_test_e2e.run, строки 1243–1324 [C01]. Weather условен; CROPCALC и SCORE выполняются до REASONING.

| Вопрос | Проверенный ответ | Код, функция и строки |
|---|---|---|
| Где определяется культура? | EXTRACTION.identification.crop — текстовое value, latin, confidence, source, basis. Отдельного growth_habit нет. crop_family затем сводит разные зерновые к «колосовые». | [C02] CropFact/Identification, 132–171; [C03] crop_family, 51–61 |
| Как выбирается refbook? | Только sunflower.yaml и corn.yaml по family. SCORE-флаг означает наличие файла, не качество знаний. В _reasoning_inputs выбранный файл включается и хешируется; файл по объявленному пути обязателен. | [C03] REFBOOK_FILES, 39; refbook_attached, 124–146; [C04] _reasoning_inputs, 171–196; [C05] score, 216–231 |
| Что видит EXTRACTION? | Intake, опциональный validated transcript и ordered media; refbook/profile не передаётся. Prompt разрешает идентификацию культуры, запрещает причинный диагноз и препараты. | [C04] _extraction_inputs, 163–168; [C06] §§1–2, 10–47 |
| Что видит REASONING? | EXTRACTION/SCORE/CROPCALC, опциональный целый refbook; не фотографии, не сырые geo/weather, не cultivar table. | [C04] _reasoning_inputs; [C07] prompt, 9–32; [C18] manifest_and_lifetime_are_consistent, 228–232 |
| Как выбирается расчёт? | По crop_family и REQUIRED; формулы есть для подсолнечника, кукурузы, колосовых. Unknown → не_построено; недостающие измерения → протокол. Вегетация требует отдельного refbook и полного набора входов. | [C09] calc, 152–237; calc_vegetation, 412–459 |
| Какова проверка знаний? | Refbook валидирует расчётные поля и структуру regional; многие диагностические разделы остаются list/dict[Any]. src=refbook/memory у гипотез не связывает утверждение с записью/страницей источника. | [C10] Refbook, 593–643; [C11] Hypothesis, 829–838 |
| Как защита входит в case? | active_protection_rows оставляет ai и cls != null; отдельная note сохраняется. technology, survey, donts копируются. Версиям добавляется text=merge_text(pro,contra). | [C12] active_protection_rows/protection_note_for_report, 379–394; build, 449–456, 490–537 |
| Как защита входит в PDF? | Full выводит ai/cls, why, limit, note и technology; list содержит общую отсылку. Presentation добавляет статус/подвал, но не проверяет регистрацию строк. | [C13] _presentation_context, 299–320; [C14] full template, 439–446; [C32] list, 183–193 |
| Где R09? | Проверка evidence; вычисляемые modes; recommendation_issues вызывается CHECK_REASONING.check и stage semantic validation. A при приёме повторяет структурную/семантическую проверку на точных входах. | [C15], [C16], [C17], [C19] |
| Что может теряться? | Null-ai строки фильтруются сборщиком; короткий лист не выводит схему; full может сокращать consistency; checked_absent/not_checked исключаются в нерусском документе. При этом «нет препарата» часто является исходным отсутствием. | [C12], [C14], [C20] |
| Как воспроизводятся знания? | InputArtifact хеши/размеры, prompt hash, manifest hash, immutable bundle, freshness и execution profile связывают запуск с точными байтами. Это доказывает использованный вход, не истинность агрономии и не актуальность регистрации. | [C04] build_request/hydrate_request/assert_request_fresh, 199–357; [C19]; [C21] |

**VERIFIED — локальные пробелы.** refbook содержит только corn.yaml и sunflower.yaml; их шапки прямо говорят, что сведения заполнены по памяти модели и не сверены [C22]. В коде есть CROP_SLUGS для мягкой озимой/яровой и твёрдой яровой пшеницы, но каталог cultivars/ в этой рабочей копии отсутствует. load_cultivars возвращает None при отсутствии файла [C23]. Поэтому наличие маршрутизации не доказывает наличие таблицы сортов. Нет локального wheat-refbook; общая формула колосовых не обеспечивает озимую фенологию. refbook/mass_1000.json также отсутствует.

**VERIFIED — ограничения контрактов.** ProtectionRecommendation содержит только ai, cls, why, limit; пара ai/cls должна быть одновременно заполненной или null [C11]. Дополнительные поля запрещены StrictModel(extra=forbid) [C24]. Prompt прямо запрещает торговые названия, регламентные номера, нормы, кратность и срок ожидания [C08]; CHECK_REASONING.FORBIDDEN дополнительно ловит ряд единиц/фраз [C17]. Поэтому «просто дополнить YAML и попросить модель назвать норму» несовместимо с текущим контрактом и политикой.

**VERIFIED — ограничения доказательности.** R09.1 всегда оставляет established=false при нынешних данных; lead_is_distinct — только ранжирование, не подтверждение причины [C25], [C33]. Наличие outcome с пользовательским verdict также не является автоматически типизированным экспертным подтверждением для назначения: такой мост необходимо отдельно проектировать, а не включать по совпадению слова confirmed.

## 3. Case Inventory

**VERIFIED, повторная проверка 12.10.2026.** Для каждой строки прочитаны реальные файлы. Фото — число декодируемых прямых файлов photos/* / уникальные RGB-хеши; кэши _print, публикации и remote copies не суммировались. Достоверность происхождения всех исторических фото независимо не сертифицировалась.

E/S/R: наличие EXTRACTION/SCORE/REASONING. «ДВ» ниже означает непустое ai, включая классы/пример вещества. Для **каждого** из 11 каталогов с REASONING: торговое наименование — NOT_AVAILABLE; фактическая норма применения — NOT_AVAILABLE; официальный источник регламента — NOT_AVAILABLE. Условная просьба проверить регистрацию не является источником.

| Case ID | Культура | Фото / уникальные | E/S/R | protection / ai | Условия обработки | Режим по валидным входам | Текущий результат |
|---|---|---:|---|---|---|---|---|
| 2026-09-04_001 | подсолнечник | 4 / 4 | есть/есть/есть | 2 / 2 | есть, UNVERIFIED | LIMITED | HOLD: 6 ошибок |
| 2026-09-18_002 | подсолнечник | 6 / 6 | есть/есть/есть | 0 / 0 | есть, UNVERIFIED | LIMITED | HOLD: 5 ошибок |
| _draft | — | 0 / 0 | нет/нет/нет | 0 / 0 | нет | не вычислялся | не проверялся: нет валидного комплекта |
| _smoke_mac | — | 0 / 0 | нет/нет/нет | 0 / 0 | нет | не вычислялся | не проверялся: нет валидного комплекта |
| _synthetic_exif (synthetic) | подсолнечник | 1 / 1 | есть/есть/есть | 6 / 6 | есть, UNVERIFIED | не вычислялся | структурный FAIL до R09 |
| _synthetic_exif_mismatch (synthetic) | подсолнечник | 1 / 1 | есть/есть/есть | 6 / 6 | есть, UNVERIFIED | не вычислялся | структурный FAIL до R09 |
| _synthetic_privacy_redact (synthetic) | — | 1 / 1 | нет/нет/нет | 0 / 0 | нет | не вычислялся | не проверялся: нет валидного комплекта |
| bairamgulovo | кукуруза | 4 / 4 | есть/есть/есть | 0 / 0 | note; без активной схемы | OBSERVATION_ONLY | CHECK_REASONING PASS; stage не готов |
| buguruslan_corn | кукуруза | 3 / 3 | есть/есть/есть | 1 / 1 | есть, UNVERIFIED | LIMITED | HOLD: 4 ошибок |
| buguruslan_sunflower | подсолнечник | 3 / 3 | есть/есть/есть | 5 / 5 | есть, UNVERIFIED | LIMITED | HOLD: 16 ошибок |
| kurgan_sunflower | подсолнечник | 8 / 8 | есть/есть/есть | 3 / 0 | есть, UNVERIFIED | не вычислялся | структурный FAIL до R09 |
| nut_saratov | нут | 0 / 0 | есть/есть/есть | 6 / 6 | есть, UNVERIFIED | LIMITED | HOLD: 16 ошибок |
| test_01 | рожь | 1 / 1 | есть/есть/есть | 2 / 2 | есть, UNVERIFIED | LIMITED | HOLD: 4 ошибок |
| test_02 | подсолнечник | 5 / 5 | есть/есть/есть | 4 / 4 | есть, UNVERIFIED | не вычислялся | структурный FAIL до R09 |

Все существующие диагностические ответы рассматриваются как **legacy относительно текущей политики**. Совпадающая квитанция succeeded для REASONING обнаружена у 2026-09-18_002; она не отменяет пять текущих ошибок. Отсутствие такой квитанции в других каталогах означает «подтверждение принятия не найдено», а не доказательство, что приёма никогда не было.

**Разграничение admission.** В bairamgulovo CHECK_REASONING.check(r,s,e,None) возвращает 0 ошибок, OBSERVATION_ONLY. Однако cropcalc.json отсутствует, тогда как текущие _reasoning_inputs и remote contract требуют его [C04], [C18]. Поэтому этот комплект нельзя объявлять прошедшим актуальный end-to-end admission. Ни один сохранённый основной комплект не доказан готовым к нему: 2026-09-04_001 и 2026-09-18_002 имеют нужные локальные JSON, но не проходят check; остальные основные кейсы не имеют CROPCALC и/или имеют ошибки. Реальный повторный приём не выполнялся.

**Структурные блокеры.** kurgan_sunflower: не-ISO sowing_date и ai=null при заполненном cls в трёх строках; test_02: невалидный event_type. Два _synthetic_exif* не имеют валидного комплекта EXTRACTION (followup_question не строка); исходный crop в extraction и нутовое содержимое REASONING/публикаций различаются. Эти синтетические данные не являются подтверждением межкультурной применимости препаратов. _draft, _smoke_mac, _synthetic_privacy_redact не содержат диагностического комплекта.

Основные R09-ошибки:
- 2026-09-04_001: две строки без полного индивидуального условия; четыре неподтверждённых src=refbook.
- 2026-09-18_002: два конфликта underside/not_checked и три неподтверждённых src=refbook. Возможное смешение «тыльной стороны корзинки в разрезе» с изнанкой листа в regex UNDERSIDE — **INFERRED**, а не снятие блокировки [C15].
- buguruslan_corn: условие строки, категорический diagnosis, безусловное действие и причинность в donts.
- buguruslan_sunflower: пять limit, численные пороги, отсутствующие refs, недоказанное превышение порога/численность.
- nut_saratov: шесть limit, пороги, неразобранное противоречие, refbook provenance и порядок undetermined.
- test_01: два limit, категорический diagnosis и безусловное действие.
- test_02/kurgan/synthetic: R09 на невалидных входах не вызывался; не приписываем им выдуманные semantic messages.

## 4. Recommendation Trace

**VERIFIED.** Прочитаны REASONING и case.json всех 11 диагностических каталогов; вызван read-only _presentation_context; извлечён текст full/list HTML и PDF. Регистрация ни одним из этих действий не подтверждается. Исторические HTML/PDF не выдаются за результат нынешнего renderer.

Статусы: SOURCE_PRESENT (S), DERIVED (D), DROPPED (X), NOT_AVAILABLE (N), UNVERIFIED (U), BLOCKED_BY_R09 (B). B применяется к реально выявленным запретам; structural FAIL указан отдельно. Наличие SOURCE_PRESENT не означает допустимости публикации.

### Проверка сохранения каждой непустой схемы

| Кейс | ai в REASONING | Строки R → сохранённый case | Full HTML/PDF: ai; why; limit | List HTML/PDF | Текущая публикация |
|---|---|---|---|---|---|
| 2026-09-04_001 | Bacillus thuringiensis; лямбда-цигалотрин | 2 → 2; равны | 2/2; 2/2; 2/2 | ai/why/limit/note/technology: X | B для всех активных строк; U |
| _synthetic_exif | Хлорантранилипрол; Индоксакарб; Эмамектина бензоат; Метоксифенозид; Bacillus thuringiensis var. kurstaki; Пиретроиды | 6 → 6; равны | 6/6; 6/6; 6/6 | ai/why/limit/note/technology: X | structural FAIL; R09 не оценён |
| _synthetic_exif_mismatch | Хлорантранилипрол; Индоксакарб; Эмамектина бензоат; Метоксифенозид; Bacillus thuringiensis var. kurstaki; Пиретроиды | 6 → 6; равны | 6/6; 6/6; 6/6 | ai/why/limit/note/technology: X | structural FAIL; R09 не оценён |
| buguruslan_corn | системный триазол (например тебуконазол) – протравитель семян | 1 → 1; равны | 1/1; 1/1; 1/1 | ai/why/limit/note/technology: X | B для всех активных строк; U |
| buguruslan_sunflower | Хлорантранилипрол; Эмамектина бензоат; Индоксакарб; Тиаклоприд; Bacillus thuringiensis var. kurstaki | 5 → 5; равны | 5/5; 5/5; 5/5 | ai/why/limit/note/technology: X | B для всех активных строк; U |
| kurgan_sunflower | нет; три общих класса | 3 → 3; равны | 0/0; 3/3; 3/3 | ai/why/limit/note/technology: X | structural FAIL; R09 не оценён |
| nut_saratov | Хлорантранилипрол; Индоксакарб; Эмамектина бензоат; Метоксифенозид; Bacillus thuringiensis var. kurstaki; Пиретроиды | 6 → 6; равны | 6/6; 6/6; 6/6 | ai/why/limit/note/technology: X | B для всех активных строк; U |
| test_01 | Тебуконазол; Прохлораз | 2 → 2; равны | 2/2; 2/2; 2/2 | ai/why/limit/note/technology: X | B для всех активных строк; U |
| test_02 | Хлорантранилипрол; Индоксакарб; Bacillus thuringiensis var. kurstaki; Лямбда-цигалотрин и аналоги | 4 → 4; равны | 4/4; 4/4; 4/4 | ai/why/limit/note/technology: X | structural FAIL; R09 не оценён |

Для каждой строки таблицы source paths: REASONING $.protection[i].ai/.cls/.why/.limit; далее case.json с теми же путями; _presentation_context сохраняет protection; full шаблон читает ai/cls, why, limit [C12], [C13], [C14] и [C32]. Exact normalized text найден в обеих версиях full (HTML и PDF); в list — не найден. Полное protection_note и все technology также присутствуют в full и отсутствуют в list во всех девяти непустых схемах, включая synthetic.

**Особый случай kurgan_sunflower.** Сохранённый case и старый full содержат три строки классов, но ai отсутствует. Нынешний чистый active_protection_rows вернул бы 0 (X по правилу фильтра), однако весь нынешний build раньше отклонит невалидный REASONING. Это условная трасса helper, не реально состоявшаяся новая сборка.

### Все 13 проверяемых полей для каждого непустого основного кейса

Общие отсутствия применяются отдельно к каждой из семи строк следующей таблицы и к обоим synthetic: торговое наименование, норма, кратность, срок ожидания, официальный источник, подтверждённая региональная применимость и регистрационный статус = **N** на входе и во всех последующих стадиях. Регион самого поля не является разрешением продукта. src=memory/refbook не является регистрационным источником. Между этими отсутствиями и X принципиальная разница.

| Кейс | Вредный объект | ДВ | Способ | Срок | Фаза | Условия назначения |
|---|---|---|---|---|---|---|
| 2026-09-04_001 | S+U, $.objects: гусеницы | S+U+B | S+U, technology[0:3]: опрыскивание/смачивание | S+U: вечер; в note сроки не назначены | S+U, crop[Фаза]; из регламента N | S+U+B, protection[*].limit; недостаточны |
| buguruslan_corn | S+U, $.objects: версия причины желваков | S+U+B, пример триазола | S+U: протравливание семян, technology[2:4] | S+U: следующий сев | S+U: текущая спелость; профилактика следующего сева | S+U+B, limit и note |
| buguruslan_sunflower | S+U: гусеницы/жук, связь why с объектами A/B/C | S+U+B | S+U: опрыскивание/смачивание, technology[0:4] | S+U: утро/вечер | S+U: crop[Фаза] и утверждение о цветении; согласованность не доказана | S+U+B: limit, note, пороги survey |
| kurgan_sunflower | S+U: альтернативы поражения корзинки/листа | N; cls=S+U | S+U: направленное распыление, technology[2:4] | S+U: после уточнения, утро/вечер | S+U: crop[Фаза] | S+U; structural FAIL, B не вычислялся |
| nut_saratov | S+U: версии имаго/яиц/гусениц | S+U+B, в том числе класс | S+U: рабочий раствор/полог, technology[2:4] | S+U: вечер/ночь | S+U: бобы и цветение, crop[Фаза]/technology | S+U+B: limit и численные пороги |
| test_01 | S+U: версия спорыньи | S+U+B | S+U: предполагаемая защита колоса; сейчас не назначена | S+U: следующий сезон, цветение | S+U: полная спелость сейчас/цветение следующего сезона | S+U+B: protection[*].limit |
| test_02 | S+U: версии гусениц | S+U | S+U: попадание на диск корзинки, technology[2:4] | S+U: вечер/ночь | S+U: цветение, crop[Фаза] | S+U; structural FAIL, B не вычислялся |

Синтетические схемы повторяют protection/technology нутового набора и его S+U/N-структуру, но не подтверждают связь с crop=подсолнечник в собственном EXTRACTION. Из них нельзя делать назначение.

Пути «вредный объект»: $.objects[*].versions[*], $.protection[*].why; «фаза»: $.crop[*] с param=Фаза, $.protection[*].limit, $.technology; «способ/срок/условия»: $.technology[*], $.verdict.window, $.protection_note и limit. Эти значения читаются из сохранённых артефактов, не добавлены из агрономической памяти. Срок повторного осмотра в technology — **не** кратность и **не** срок ожидания. Численные неподтверждённые указания из legacy здесь не превращены в инструкцию клиенту.

DERIVED: build_case.merge_text объединяет pro/contra; family/статус вычисляет код; полная вёрстка безусловно добавляет «для следующего сева» из i18n — этот текст не всегда соответствует источнику. Для V3 его осознанно убрали. NONE из таблицы препаратов не должен превращаться в «применение запрещено в стране» или «препаратов не существует».

### Ответы на четыре обязательных вопроса

1. **Да, есть конкретные ai-рекомендации**, включая тебуконазол, прохлораз и другие перечисленные строки. **Подтверждённых торговых продуктов/регламентов не найдено** в проверенных REASONING, case, refbook и публикациях. Названия приведены только как предмет аудита, не как актуальная схема.
2. Они **уже появляются в полных legacy-документах**. Короткий list их опускает по шаблону. V1/V2 исключили небезопасные строки; V3 имеет пустой источник. Причины разные, нельзя назвать всё renderer bug.
3. **Ни одного Treatment-ready блока из нынешних локальных данных сформировать нельзя.** Допустим содержательный блок обследования/решений и честное состояние защиты. Простое дописывание «только после» не доказывает регистрацию и не исправляет источник.
4. Не хватает официальных product-use records, юрисдикции/актуальности, типизированных dose/method/phase/PHI/frequency, provenance на конкретные утверждения, экспертного review, связи с наблюдениями/подтверждением объекта, детерминированного applicability gate и контракта безопасного отображения. Текущие prompt/strict schemas/semantic guards специально не предназначены для таких значений.

### Проверенные документы по кейсам

- 2026-09-04_001: [REASONING](/Users/Ouroboros/AUTOMATIZATION/cases/2026-09-04_001/reasoning.json) → [case](/Users/Ouroboros/AUTOMATIZATION/cases/2026-09-04_001/case.json) → [полный PDF](/Users/Ouroboros/AUTOMATIZATION/cases/2026-09-04_001/подсолнечник_05-09-2026_zakluchenie.pdf) / [короткий PDF](/Users/Ouroboros/AUTOMATIZATION/cases/2026-09-04_001/подсолнечник_05-09-2026_list.pdf). HTML с тем же basename также проверен.
- 2026-09-18_002: [REASONING](/Users/Ouroboros/AUTOMATIZATION/cases/2026-09-18_002/reasoning.json) → [case](/Users/Ouroboros/AUTOMATIZATION/cases/2026-09-18_002/case.json) → [полный PDF](/Users/Ouroboros/AUTOMATIZATION/cases/2026-09-18_002/published_aebecaea0d813669a7f64be79307e25c8e96015dfb544a63d3c5600b3f7788fd_zakluchenie_pdf.pdf) / [короткий PDF](/Users/Ouroboros/AUTOMATIZATION/cases/2026-09-18_002/published_b1b0dfff05358a06ca6d531848c23a63d200410510dac27d11c915706cc65fa8_list_pdf.pdf). HTML с тем же basename также проверен.
- _synthetic_exif: [REASONING](/Users/Ouroboros/AUTOMATIZATION/cases/_synthetic_exif/reasoning.json) → [case](/Users/Ouroboros/AUTOMATIZATION/cases/_synthetic_exif/case.json) → [полный PDF](/Users/Ouroboros/AUTOMATIZATION/cases/_synthetic_exif/нут_саратовская_область_05-09-2026_zakluchenie.pdf) / [короткий PDF](/Users/Ouroboros/AUTOMATIZATION/cases/_synthetic_exif/нут_саратовская_область_05-09-2026_list.pdf). HTML с тем же basename также проверен.
- _synthetic_exif_mismatch: [REASONING](/Users/Ouroboros/AUTOMATIZATION/cases/_synthetic_exif_mismatch/reasoning.json) → [case](/Users/Ouroboros/AUTOMATIZATION/cases/_synthetic_exif_mismatch/case.json) → [полный PDF](/Users/Ouroboros/AUTOMATIZATION/cases/_synthetic_exif_mismatch/нут_саратовская_область_05-09-2026_zakluchenie.pdf) / [короткий PDF](/Users/Ouroboros/AUTOMATIZATION/cases/_synthetic_exif_mismatch/нут_саратовская_область_05-09-2026_list.pdf). HTML с тем же basename также проверен.
- bairamgulovo: [REASONING](/Users/Ouroboros/AUTOMATIZATION/cases/bairamgulovo/reasoning.json) → [case](/Users/Ouroboros/AUTOMATIZATION/cases/bairamgulovo/case.json) → [полный PDF](/Users/Ouroboros/AUTOMATIZATION/cases/bairamgulovo/кукуруза_республика_башкортостан_05-09-2026_zakluchenie.pdf) / [короткий PDF](/Users/Ouroboros/AUTOMATIZATION/cases/bairamgulovo/кукуруза_республика_башкортостан_05-09-2026_list.pdf). HTML с тем же basename также проверен.
- buguruslan_corn: [REASONING](/Users/Ouroboros/AUTOMATIZATION/cases/buguruslan_corn/reasoning.json) → [case](/Users/Ouroboros/AUTOMATIZATION/cases/buguruslan_corn/case.json) → [полный PDF](/Users/Ouroboros/AUTOMATIZATION/cases/buguruslan_corn/кукуруза_оренбургская_область_05-09-2026_zakluchenie.pdf) / [короткий PDF](/Users/Ouroboros/AUTOMATIZATION/cases/buguruslan_corn/кукуруза_оренбургская_область_05-09-2026_list.pdf). HTML с тем же basename также проверен.
- buguruslan_sunflower: [REASONING](/Users/Ouroboros/AUTOMATIZATION/cases/buguruslan_sunflower/reasoning.json) → [case](/Users/Ouroboros/AUTOMATIZATION/cases/buguruslan_sunflower/case.json) → [полный PDF](/Users/Ouroboros/AUTOMATIZATION/cases/buguruslan_sunflower/подсолнечник_оренбургская_область_05-09-2026_zakluchenie.pdf) / [короткий PDF](/Users/Ouroboros/AUTOMATIZATION/cases/buguruslan_sunflower/подсолнечник_оренбургская_область_05-09-2026_list.pdf). HTML с тем же basename также проверен.
- kurgan_sunflower: [REASONING](/Users/Ouroboros/AUTOMATIZATION/cases/kurgan_sunflower/reasoning.json) → [case](/Users/Ouroboros/AUTOMATIZATION/cases/kurgan_sunflower/case.json) → [полный PDF](/Users/Ouroboros/AUTOMATIZATION/cases/kurgan_sunflower/подсолнечник_курганская_область_05-09-2026_zakluchenie.pdf) / [короткий PDF](/Users/Ouroboros/AUTOMATIZATION/cases/kurgan_sunflower/подсолнечник_курганская_область_05-09-2026_list.pdf). HTML с тем же basename также проверен.
- nut_saratov: [REASONING](/Users/Ouroboros/AUTOMATIZATION/cases/nut_saratov/reasoning.json) → [case](/Users/Ouroboros/AUTOMATIZATION/cases/nut_saratov/case.json) → [полный PDF](/Users/Ouroboros/AUTOMATIZATION/cases/nut_saratov/нут_саратовская_область_05-09-2026_zakluchenie.pdf) / [короткий PDF](/Users/Ouroboros/AUTOMATIZATION/cases/nut_saratov/нут_саратовская_область_05-09-2026_list.pdf). HTML с тем же basename также проверен.
- test_01: [REASONING](/Users/Ouroboros/AUTOMATIZATION/cases/test_01/reasoning.json) → [case](/Users/Ouroboros/AUTOMATIZATION/cases/test_01/case.json) → [полный PDF](/Users/Ouroboros/AUTOMATIZATION/cases/test_01/рожь_05-09-2026_zakluchenie.pdf) / [короткий PDF](/Users/Ouroboros/AUTOMATIZATION/cases/test_01/рожь_05-09-2026_list.pdf). HTML с тем же basename также проверен.
- test_02: [REASONING](/Users/Ouroboros/AUTOMATIZATION/cases/test_02/reasoning.json) → [case](/Users/Ouroboros/AUTOMATIZATION/cases/test_02/case.json) → [полный PDF](/Users/Ouroboros/AUTOMATIZATION/cases/test_02/подсолнечник_бураево_05-09-2026_zakluchenie.pdf) / [короткий PDF](/Users/Ouroboros/AUTOMATIZATION/cases/test_02/подсолнечник_бураево_05-09-2026_list.pdf). HTML с тем же basename также проверен.

## 5. Findings from V1–V3

**VERIFIED.** Повторно прочитаны фактические PDF через pypdf (текст, страницы, MediaBox, image objects), HTML и связанные отчёты. Во всех трёх PDF ровно одна A4 595.275591 × 841.889764 pt, четыре изображения; HTML содержит три действия и фотополосу первой section непосредственно после header.

| Прототип | Кейс | Основания | Защита | Проверенный результат |
|---|---|---|---|---|
| V1 | 2026-09-04_001 | есть | блока нет | вывод, основания, 3 действия, ограничения |
| V2 | тот же | нет | текст без таблицы | зарегистрированные варианты не подтверждены |
| V3 | 2026-09-18_002 | нет | 4 колонки и empty-state row | выбраны 001/003/005/006 из 6 фото; ни одной записи препарата |

- [agroscan_one_page](/Users/Ouroboros/AUTOMATIZATION/build/one_page_prototype/agroscan_one_page.pdf): SHA-256 d8b7209ae815d11af8058268b849be3c24834a26abe9c5bca6305f5099ffd1f6; PNG существует.
- [agroscan_one_page_v2](/Users/Ouroboros/AUTOMATIZATION/build/one_page_prototype/agroscan_one_page_v2.pdf): SHA-256 f013f7fc7b64d8bfc4e010130fc3e0015b3ef5d1bdb08bdaaeafdbce0f655e91; PNG существует.
- [agroscan_one_page_v3](/Users/Ouroboros/AUTOMATIZATION/build/one_page_prototype_v3/agroscan_one_page_v3.pdf): SHA-256 76507fafac708eb0bd272c54837ea1c19d09cd6525baa3a9dbf6c59964157a1b; PNG существует.

Сопоставлены [отчёт V1](/Users/Ouroboros/AUTOMATIZATION/build/one_page_prototype/prototype_report.md), [отчёт V2](/Users/Ouroboros/AUTOMATIZATION/build/one_page_prototype/prototype_report_v2.md), [отчёт V3](/Users/Ouroboros/AUTOMATIZATION/build/one_page_prototype_v3/prototype_report.md), [инвентаризация V3](/Users/Ouroboros/AUTOMATIZATION/build/one_page_prototype_v3/case_inventory.json) и [трасса V3](/Users/Ouroboros/AUTOMATIZATION/build/one_page_prototype_v3/recommendation_trace.json). Уточнение R10-A к V3: CHECK_REASONING PASS у bairamgulovo не означает прохождения текущей stage admission без CROPCALC; предыдущие артефакты не исправлялись.

**INFERRED — целевой одностраничник:** header/метаданные → 4 полных фото → диагностическое заключение → 3 приоритетных действия → защита → ограничения. «Основания» остаются в technical evidence, не в клиентской странице. Каждая фраза, число и фото имеют mapping в report manifest; важное условие препарата нельзя отрезать ради одной страницы.

| Состояние защиты | Что получает клиент |
|---|---|
| Проверенные записи и все условия выполнены | Небольшая таблица допустимых вариантов; точные значения из registry, обязательные ограничения, источник/страна/проверка |
| Регистрация подтверждена, часть полевых условий ещё неизвестна | «Условные варианты, обработка не назначена» + конкретные незакрытые условия; нормы не выдаются как инструкция |
| Источники/регистрация не подтверждены | Короткое сообщение об отсутствии подтверждённых вариантов; без пустой таблицы и без названий непроверенных продуктов |
| По проверенному основанию защита сейчас не требуется | «Обработка сейчас не требуется» + причина и наблюдение/условие пересмотра; это не ошибка поиска |
| Данные недостаточны или lookup недоступен | «Недостаточно данных для решения» / «Проверка регламента недоступна»; не подменять состоянием «обработка не нужна» |

Различать 0 совпадений в ограниченном реестре и отсутствие зарегистрированного решения вообще. Если обязательные условия не помещаются на A4, сокращать число вариантов, а не условия; полный регламент остаётся по проверенной ссылке/приложению. Если невозможно безопасно представить даже одну строку, краткий блок и техническое объяснение ограничения. При <4 доступных фотографий не дублировать кадры: запросить недостающие либо явно согласовать неполный формат; исходная цель четырёх фото не создаёт право выдумывать изображения.

## 6. Knowledge Architecture

Все решения разделов 6–13 — **INFERRED / design**, а не реализованные компоненты.

| Слой | Минимальная ответственность | Чего в нём нет |
|---|---|---|
| CropIdentity | culture_id, species_id, growth_habit, синонимы, среда выращивания, наблюдаемое/заявленное основание, степень уверенности и конфликты | Порогов вредоносности, GDD, реестра препаратов |
| DiagnosticProfile | Наблюдаемые признаки, альтернативные причины, discriminators, контекст и ограничения по культуре/сезону | Торговых продуктов и разрешённых доз |
| CalculationCapability | model_id/version, поддержанные культуры/формы, необходимые измерения, метод, единицы, калибровка и ограничения | Предположения, что для любого профиля имеется модель |
| ProductRegistry | Конкретный зарегистрированный продукт + отдельное разрешённое применение crop/target/method/phase/jurisdiction | Установления диагноза по названию препарата |

Минимальный состав первого пилота: каталог идентичностей, один draft → reviewed diagnostic profile, строгий loader/resolver, реестр источников и журнал review. SQLite/vector store/knowledge graph не нужны. Индекс профилей небольшой; для registry позже достаточно списка записей и индекса по идентификаторам. Один источник может подтверждать несколько утверждений, но у каждого утверждения есть точный locator и разрешённое использование.

Поля identity: culture_id:string|null; species_id:string|null; growth_habit:winter|spring|unknown; setting:open_field|greenhouse|unknown; evidence:[artifact_sha256,json_pointer,source_type]; confidence — только уверенность идентификации с указанным методом, не разрешение обработки. «Пшеница неизвестной формы» не сводится в winter. Таксономический ID не выводится по дате или имени сортовой строки без подтверждения культуры.

Расчёты — независимые capabilities: yield_components, phenology, gdd, harvest_readiness. Каждый capability имеет supported/unsupported/needs_inputs/disabled_pending_review. Для winter-wheat на старте: phenology observation vocabulary — отдельно; GDD и модель перезимовки disabled_pending_review. Общая legacy-формула урожайности колосовых может оставаться доступной лишь в её прежних границах и с прежними допущениями, не как новая проверенная wheat-модель.

Поток версий: автор draft → структурная проверка → агрономический/регуляторный review → неизменяемый release → case-specific snapshot → использование → при необходимости superseded/revoked. Ошибка в знаниях не исправляется внутри старого snapshot. Отзыв записи запрещает новые назначения; прежние отчёты остаются воспроизводимыми и помечаются в операционном аудите.

## 7. Diagnostic Profile Schema

**Минимальный draft YAML для озимой пшеницы; только проект схемы.** Пустые значения намеренные. Перечень направлений/фаз взят из задания, фактические признаки и связи должен внести эксперт по источникам. Пример нельзя объявлять активным профилем.

~~~yaml
schema: agro.diagnostic_profile/v1.0
profile_id: wheat_winter_open_field
profile_version: 0.1.0
crop_identity:
  culture_id: wheat
  species_id: null
  growth_habit: winter
  setting: open_field
applicability:
  jurisdictions: []
  phase_ids: []
  excluded_contexts: []
  missing_context_policy: restrict_and_request
diagnostic_entries:
  - entry_id: placeholder_biotic_01
    category: disease
    label: null
    observable_claim_ids: []
    alternative_entry_ids: []
    differential_discriminator_ids: []
    required_context_keys: []
    applicability_claim_ids: []
    limitation_claim_ids: []
differential_discriminators: []
claims:
  - claim_id: placeholder_claim_01
    kind: observable
    text: null
    source_refs: []
    review:
      status: draft
      reviewer_id: null
      reviewed_at: null
      allowed_uses: []
required_context:
  - key: crop_identity.growth_habit
    required_for: [profile_selection]
    missing_action: ask
  - key: survey.date
    required_for: [current_diagnosis, treatment]
    missing_action: restrict
  - key: crop.phase
    required_for: [phase_specific_diagnosis, treatment]
    missing_action: restrict
provenance:
  source_ids: []
  release_sha256: null
review:
  status: draft
  reviewer_id: null
  reviewed_at: null
  allowed_uses: []
limitations:
  - Expert content and sources are not populated.
  - No numerical thresholds, BBCH, GDD or product recommendations.
~~~

Минимальный discriminator, когда появятся проверенные данные: discriminator_id:string; observation_key:string; alternatives:[entry_id] (не менее двух); discriminating_claim_id:string; evidence_required:[context_key]; method_claim_id:string|null; missing_result:unknown. Текст отличия хранится как claim с источником. Не создавать отдельный scoring engine или вероятностные веса: профиль подсказывает, что наблюдать, а не считает диагноз без модели.

| Группа | Типы / обязательность | Валидация и поведение |
|---|---|---|
| schema, profile_id, profile_version | обязательные непустые строки; schema — точное enum значение | Неизвестная major/schema отклоняется; ID уникален |
| crop_identity | обязательный объект; culture_id + growth_habit + setting; species_id nullable | null species не является wildcard для видоспецифичных claims; опубликованные требования должны быть выполнимы без догадки |
| applicability | объект со списками и missing_context_policy | Пустой список в draft = не заявлено, **не** «все регионы/фазы». Глобальная применимость требует явного scope=global с review |
| diagnostic_entries | список типизированных записей | У published entry непустые label, observable claims, ограничения; category из disease/pest/abiotic/nutrition/unknown |
| alternatives / discriminators | ссылки на entry/claim ID | Нет висячих ID и противоречивой применимости; отсутствие discriminator не даёт право утверждать подтверждение |
| claims | уникальные ID, kind, text, source_refs, review | draft допускает null text; approved для конкретного use требует непустой текст, locator, hash источника и review |
| required_context | список key, required_for[], missing_action | Ключи из закрытого словаря; данные вне профиля не становятся вымышленными входами |
| provenance / review | обязательные объекты, ISO datetime|null, allowed_uses[] | Draft/revoked/expired не попадают в исполняемый bundle; вычисленный sha256 проверяется loader |
| limitations | список утверждений/ссылок; draft-текст допустим | Публикуемые ограничения должны быть понятны клиенту и не противоречить applicability |

release_sha256 вычисляется над каноническим содержимым без самого hash-поля; это правило фиксируется версией сериализации. Review хранит reviewed_payload_sha256: нельзя изменить текст и оставить старое approval. Root review и review конкретного claim оба необходимы; root approval не легализует unreviewed claim.

Версионирование: schema_version меняет формат; profile_version — содержание и допустимость использования. Любое изменение claim/applicability/review создаёт новую immutable revision. Техническое исправление не переписывает case snapshot. При неизвестном поле — отказ, не игнорирование. При отсутствии профиля — unsupported_profile, безопасные generic observations; при неизвестной культуре — OBSERVATION_ONLY. При отсутствующем источнике отдельный claim исключается, причину записывают; если без него профиль пуст, diagnostic capability недоступна.

Схема намеренно не требует base_temp_c или maturity_groups. Иначе поддержка диагностики зимой вынуждала бы вводить выдуманные расчётные константы в старый Refbook.

## 8. Product Registry Schema

**Проект отдельной записи продукта и одного разрешённого применения.** Не справочник действующих веществ «вообще»: разные formulation/concentration/product/use нельзя сливать по совпадению ai.

~~~yaml
schema: agro.product_use/v1.0
record_id: placeholder_use_01
record_version: 0.1.0
product:
  product_id: null
  trade_name: null
  formulation_code: null
  active_ingredients: []
  # populated item: substance_id, name, concentration_value, concentration_unit
registration:
  country_code: null
  jurisdiction_id: null
  registration_id: null
  status: unknown
  valid_from: null
  valid_until: null
  valid_until_state: unknown
use:
  crop_ids: []
  growth_habits: []
  target_ids: []
  setting: unknown
  method: null
  application_phase_ids: []
  dose:
    basis: product
    minimum: null
    maximum: null
    unit: null
    source_text: null
  max_applications: null
  minimum_interval_days: null
  preharvest_interval:
    value_days: null
    state: unknown
  conditions: []
  restrictions: []
source:
  source_id: null
  locator: null
  source_revision: null
  source_sha256: null
  checked_at: null
  next_review_due: null
review:
  status: draft
  reviewer_id: null
  reviewed_at: null
  reviewed_payload_sha256: null
  allowed_uses: []
record_sha256: null
~~~

Обязательные поля для готовой записи: идентичность продукта/состава/формы; точная культура и объект; метод и фаза либо явно подтверждённое отсутствие фазового ограничения; dose с единицей и базисом; кратность/интервал/PHI как фактическое значение или документированное not_applicable/not_stated; страна и юрисдикция; регистрационный статус; официальный источник, версия/locator/hash/дата проверки; reviewer; ограничения. Числа хранятся decimal-string или строгим Decimal без двоичной потери, календарные даты — ISO. Неположительные дозы, min>max, конфликт единиц/базиса и дубли record_id/version отклоняются.

null ≠ 0 ≠ not_applicable. Неуказанный PHI не означает нулевой. Если источник действительно не устанавливает поле, хранить state=not_stated и ссылку; допустимость назначения в таком состоянии отдельно утверждается регуляторным reviewer, не выводится loader. Не конвертировать норму действующего вещества в норму продукта по памяти или через LLM. Любое преобразование единиц — тестируемое точное правило с исходным значением и коэффициентом; если базис/плотность неизвестны — блок.

Country и регион: country_code сам по себе недостаточен, если существуют дополнительные ограничения; хранить jurisdiction_id и explicit geographic scope. Номера агрономических регионов SCORE 1–12 не считать странами регистрации и не использовать как замену product jurisdiction [C05]. При unknown jurisdiction — нет допустимого treatment-ready применения. Официальный реестр/утверждённая этикетка должны подтвердить именно use record; коммерческий каталог может быть поисковой подсказкой, но allowed_uses не получает из него registration/dose.

Статусы registry: unknown / active / expired / suspended / revoked / superseded. Review: draft / reviewed / rejected / withdrawn. checked_at — дата фактической сверки источника, не дата скачивания файла и не дата генерации отчёта. next_review_due задаёт утверждённая политика актуальности для источника/юрисдикции; число дней не придумано в R10-A. Просроченная проверка даёт HOLD даже при исторически active.

Применимость — трёхзначная: PASS / FAIL / UNKNOWN по каждой предпосылке. Только все обязательные PASS позволяют treatment_ready; любой UNKNOWN формирует конкретный пробел, FAIL исключает вариант. «Все культуры», перенос с соседнего crop или выбор по одному названию вещества запрещены.

Отдельный будущий A-side TreatmentPlan:
- schema/version, case_revision, extraction/reasoning/evidence/confirmation hashes;
- knowledge_snapshot/registry_snapshot, policy_version и evaluation_time;
- status: not_needed / needs_evidence / no_verified_options / conditional_options / treatment_ready / blocked;
- options: record_id + record_version + source hash, target/crop evidence_refs, outcome каждого gate, missing_conditions;
- rendered_values: только точно скопированные разрешённые поля, без повторной генерации моделью;
- expert_confirmation_ref, expiry/recheck requirements, generation/review audit.

Запись registry может быть проверенной, а рекомендация по конкретному полю — UNKNOWN. Отдельное source-bound подтверждение объекта/фазы/свежести не заменяется хорошим registry. Отсутствие вариантов — штатный результат с reason codes, не ошибка, которую LLM обязана заполнить.

## 9. Provenance & Review

Три независимых атрибута: **origin** (откуда утверждение), **review** (кто проверил конкретную версию и когда), **allowed_use** (что разрешено делать с ним). Достоверность происхождения ≠ истинность ≠ клиническая/агрономическая применимость к кейсу.

SourceRecord минимально: source_id, source_kind, title, publisher, document_date/revision, local_snapshot_uri, canonical_url|null, content_sha256, locator_scheme, acquired_at, licensing/access note. ClaimSourceRef: source_id + locator (страница/таблица/пункт) + quoted_or_paraphrased + claimed_scope. ReviewRecord: reviewer_id (псевдоним в отчёте), expertise_scope, reviewed_at, decision, approved_uses, reviewed_payload_sha256, rationale, next_review_due.

| Использование | Минимум для допуска | Что не является достаточным |
|---|---|---|
| Описание симптомов | Прямое наблюдение кейса с source/evidence refs; профильный словарь reviewed для observation vocabulary | Шаблонный симптом из знания, которого нет на снимке |
| Формирование гипотез | Reviewed claim для hypothesis, совместимость с культурой/контекстом, наблюдаемые refs, альтернативы | Один crop name, src=memory или высокий p |
| Дифференциальная диагностика | Reviewed discriminator, сопоставление альтернатив, явно неизвестный результат если признак не осмотрен | Отсутствие кадра как отрицательный признак |
| Дополнительное обследование | Reviewed безопасный метод и обоснование, понятные действия/единицы выборки | Численный объём пробы как порог для обработки |
| Количественный порог | Проверенный источник, объект, культура, фаза, регион, метод учёта/единица, актуальность, экспертный допуск | Память модели, неподтверждённый refbook.thresholds, число из соседнего кейса |
| Рекомендация препарата | Действующий official use record + все case gates + требуемое экспертное подтверждение + policy admission | Название вещества, commercial catalogue, наличие файла/исторического PDF |
| Норма | Точная норма конкретного product/use/метода из того же проверенного record, единицы/базис/условия | LLM «помнит норму», усреднение разных формуляций, доза соседней культуры |


Если позднее нужен порог, минимальный ThresholdRuleV1 хранит rule_id/version, crop_id/growth_habit, target_id, phase_scope, jurisdiction/region_scope, count_method_id, value/operator/unit, source_ref+locator+hash, reviewed_payload_hash, approved_uses и validity. В R10-A value=null, разрешённых правил нет. Сопоставление с измерением допускается только при совпадении объекта, единицы, знаменателя выборки и метода; количество вредителей на фото не сравнивается с полевым порогом. Этот новый контракт не легализует числа в старом свободном survey.threshold; его admission/migration — отдельная работа R10-D.

Для knowledge draft допустимы memory/imported/unverified, но их allowed_uses=[] в новом исполняемом профиле. Это не переписывает legacy: существующий режим memory остаётся читаемым с его ограничениями R09, а новый knowledge layer не повышает его статус автоматически.

Минимальный процесс проверки ручной: автор записи → автоматический lint → компетентный reviewer → immutable release. Для product/dose желательно независимое второе подтверждение; до определения ответственных и источников — HOLD. Кто конкретно выполняет review и период сверки — UNKNOWN, решение владельца. Не назначать reviewer из LLM. Исправление/отзыв влияет на новые планы; связанные case/report revisions доступны для оценки необходимости уведомления, но уведомления не отправляются автоматически по этому проекту.

Reproducibility manifest связывает source document hash → claim/use record hash → review hash → profile/registry release → compiled bundle hash → LLM input manifest → reasoning/output hash → TreatmentPlan → report/publication hash. Review и raw source остаются на A; в B передаются минимальные обезличенные утверждения и непрозрачные source IDs, если это разрешено новым wire contract. URL из официального источника не следует проталкивать через нынешний свободный текст privacy sanitizer.

## 10. Winter Wheat Design

Первый scope: wheat + явно подтверждённая winter-форма + open_field. species_id остаётся неизвестным до прямого основания; видоспецифичные записи при этом не активируются. Spring/unknown не подменяются winter. Название сорта само по себе не подтверждает форму при отсутствующей проверенной сортовой таблице.

### Фенология

Из задания заводится словарь наблюдаемых состояний: всходы, развитие листьев, кущение, осеннее прекращение вегетации, перезимовка, весеннее возобновление. Это vocabulary, не численная модель переходов. Для каждого состояния эксперт должен задать reviewed observable claims и необходимые данные; до review — draft. Не вводить BBCH, базовую температуру, GDD, морозостойкость, даты календарных переходов или сумму тепла по памяти.

### Направления профиля

| Направление | Наблюдения | Альтернативы / различение | Необходимые сведения | Ограничения / источник |
|---|---|---|---|---|
| Болезни | PLACEHOLDER экспертных observable claims | PLACEHOLDER пар альтернатив и discriminators | Дата, фаза, повреждённый орган, история, дополнительные пробы по reviewed методу | Нет списка болезней без источников |
| Вредители | PLACEHOLDER наблюдаемых объектов/повреждений | Вид/иной объект/иная причина, только после экспертного заполнения | Ракурсы, масштаб, полевой учёт с единицей и методом | Фото особи не равно плотности в поле |
| Морозные повреждения | PLACEHOLDER | PLACEHOLDER, не выводить причину только из низкой температуры | Хронология, состояние до/после события, сведения о поле | Температура воздуха не равна температуре растения |
| Выпревание | PLACEHOLDER | PLACEHOLDER | Состояние под/после снега, длительность событий со слов/датчиков | Один снимок/погода недостаточны |
| Вымокание | PLACEHOLDER | PLACEHOLDER | Переувлажнение, длительность, микрорельеф, осмотр | Осадки не доказывают затопление участка |
| Засуха | PLACEHOLDER | PLACEHOLDER | Влага почвы/условия поля, развитие во времени | Температура без измерений влаги не подтверждает диагноз |
| Дефициты питания | PLACEHOLDER | PLACEHOLDER | История питания, анализы по reviewed протоколу | Цвет листа не равен установленному дефициту |
| Гербицидный стресс | PLACEHOLDER | PLACEHOLDER | Названные обработки, даты, участок сравнения, погода | Не выдумывать историю обработки из рисунка симптомов |

Все PLACEHOLDER — непубликуемые draft-значения. Дополнять направления по одному reviewed сценарию, а не имитировать полноту восьмью неподтверждёнными описаниями.

### Сезонные входы и способ получения

| Данные | Пользователь / полевой специалист | Автоматически при наличии источника | Поведение при отсутствии |
|---|---|---|---|
| Дата сева, форма, предшественник | Заявленные факты с датой/источником | Импорт подтверждённой записи хозяйства в будущем | Нет фенологического расчёта; запрос конкретного поля |
| Фаза осенью, состояние до зимы | Фото/наблюдения с датой | EXTRACTION описывает имеющиеся материалы | Не восстанавливать прошлое из весеннего фото |
| Снежный покров | Наблюдения/измерения участка | Будущий подключённый ряд снега с пространственной точностью | unknown, не «снега не было» |
| Оттепели | Хронология наблюдений | Возможный детерминированный event extractor по полному погодному ряду и reviewed определению | Не вводить порог оттепели по памяти |
| Переувлажнение | Фактическое состояние/длительность на участке | Датчик/подтверждённый внешний источник; осадки только proxy | Нельзя выводить вымокание из одного метеоряда |
| Состояние после зимы | Новый полевой осмотр с фото/учётами | EXTRACTION из нового пакета | Ограниченное заключение |
| Дата возобновления вегетации | Датированное наблюдение | Позже модель с отдельной валидацией | Нет автоматической календарной подстановки |

**VERIFIED.** Нынешний weather._fetch запрашивает только daily Tmax/Tmin и _days_from_response сохраняет эти температуры; снежный покров/влажность почвы текущим контрактом не обеспечены [C26]. Поэтому «автоматически» в таблице — будущая capability, не существующий факт. Погодные API здесь не вызывались. Координаты/история полей остаются на A, в B — только разрешённый минимальный контекст.

## 11. Profile Resolver

**INFERRED.** Resolver — чистая детерминированная функция после структурно и семантически принятого EXTRACTION, до сборки knowledge inputs для REASONING. Читает CropIdentity, доступный каталог profiles и versions; возвращает resolution status, profile_id/version/hash или null, reasons и один приоритетный вопрос. Наличие профиля не меняет diagnostic_mode автоматически.

| Вход | Результат |
|---|---|
| Подтверждённая озимая пшеница, открытый грунт | Winter-wheat profile, если reviewed для имеющегося identity scope; без вида — только species-agnostic entries |
| Яровая пшеница | Не winter; spring unsupported до отдельного профиля |
| Просто пшеница | needs_clarification: озимая или яровая; общий сбор наблюдений, winter не выбран |
| Ячмень | Не wheat; unsupported diagnostic profile, legacy cereal calculation отдельно |
| Рожь | Не wheat; то же разделение профиля/формулы |
| Кукуруза | legacy-compatible adapter к corn; src/review не повышаются |
| Подсолнечник | legacy-compatible adapter к sunflower; прежние ограничения |
| Неизвестная культура | OBSERVATION_ONLY; identity clarification |
| Томат в теплице | unsupported_profile; generic observation collection; не активировать open-field wheat |
| Известная культура, неизвестный setting/конфликт формы | needs_clarification; не считать неизвестное разрешённым контекстом |

Культура и форма не выбираются по месяцу. Пользовательское прямое заявление имеет provenance, но конфликт с наблюдением сохраняется; resolver не «побеждает» конфликт молча. Confidence threshold не придумывается в R10-A. Требование подтверждённой identity должно быть описано reviewed правилами и проверяемыми ссылками на факты.

Не использовать существующее crop_family как единственный ключ profile: оно намеренно объединяет пшеницу/ячмень/рожь. Оно остаётся интерфейсом legacy calculation. Compatibility layer переводит имена/синонимы по точному allowlist, без нечёткого совпадения культур. Новый enum unknown различает «неизвестно» и «известно, но не поддерживается».

## 12. EXTRACTION/REASONING Integration

### EXTRACTION

**VERIFIED.** Сейчас profile на входе отсутствует, а remote EXTRACTION разрешает только intake (+ transcript) и media [C04], [C18]. Следовательно, передать новый YAML без версии контракта нельзя.

**INFERRED — минимальный путь.** Первый пилот сохраняет универсальный EXTRACTION: морфология, organ/slot, три состояния observed/checked_absent/not_checked, дата/контекст и evidence. Resolver после EXTRACTION выбирает profile. Это разрывает циклическую зависимость «для определения культуры нужен уже выбранный профиль» и не добавляет второй модельный проход.

R10-C может дополнить prompt общими ролями кадров и словарём некаузальных признаков фаз. Если нужен culture-specific extraction slice, его допускают только по уже подтверждённой в intake typed identity, с отдельной версионированной ролью и binding. Предварительная подсказка не подтверждает культуру сама; при неоднозначности generic extraction. Передавать только observation/discriminator methods без названий причин, treatment и нормативных порогов; не подсказывать модели «какое заболевание она должна увидеть».

Новые seasonal facts, growth_habit, setting и organ-qualified negative evidence потребуют отдельной версии EXTRACTION schema, validator и prompt. Не добавлять свободные keys в действующий strict v2. Old loader остаётся для чтения архива; сохраняемые ответы не переписываются. Отсутствующая форма у legacy — unknown, не winter по умолчанию.

### REASONING

После валидных детерминированных стадий resolver компилирует минимальный knowledge_bundle: profile identity, release hash, permitted claims, альтернативы, discriminators, ограничения и opaque source refs. Не отправляет полный registry, паспорта сортов, клиентские данные или URL. Model hypotheses должны ссылаться отдельно на observation_refs и knowledge_refs; память не маскируется под reviewed source.

Контрактный вариант R10-C:
- Reading ReasoningV2 сохраняется.
- ReasoningV3 добавляет knowledge_refs (claim_id, record_version/hash) и необязательный treatment_query (profile entry/target IDs, observation IDs, case phase reference).
- Выбранный profile/bundle принадлежит request manifest; модель не может выбрать иную версию.
- Текущий src=refbook|memory не расширяется молча новым значением; новый source kind появляется только в новой схеме с соответствующим semantic validator.
- Валидатор проверяет, что каждый claim/target ID был именно в этом bundle, разрешён для такого использования и не противоречит crop/context. Присутствие ID не доказывает истинность гипотезы.
- Query может отсутствовать; это нормальный исход. Неизвестный/неоднозначный объект → обследование, не fuzzy-match к наиболее похожему препарату.

Происхождение новой гипотезы и evidence достаточность проверяются до публикации. Fallback при отсутствии profile: legacy path для двух поддержанных refbooks с прежними R09; для неподдержанных культур — явно ограниченный сервис, без мнимого профильного покрытия. Не ослаблять R09, чтобы «пропустить» старые ответы.

## 13. Treatment Intelligence

| Подход | Качество / безопасность | Сложность | Latency и стоимость |
|---|---|---|---|
| A. LLM выбирает торговый препарат и норму | Невозможно гарантировать регистрацию/точное применение; текущий prompt это запрещает | Кажется низкой, но проверка ошибок сложна | Необязательно новый вызов, но дорогое устранение ошибок; отклонить |
| B. Детерминированный registry lookup | Точно воспроизводим; требует однозначного structured query | M: индекс + applicability + источники | Локальная выборка, без модельной стоимости; измерить фактически |
| C. LLM формирует ограниченный диагностический query, registry возвращает варианты | Использует существующие гипотезы; никаких product/rate claims от модели; качество зависит от валидности ID и evidence gate | M: малая миграция выхода + B | Без новой LLM-стадии; возможен рост токенов текущего REASONING, нужен замер |

**Выбор: B как обязательное ядро; C как интерфейс существующего REASONING.** Если query можно однозначно собрать из typed profile IDs без модели, использовать чистый B. Свободную строку названия вредителя не считать готовым query; неподтверждённое автоматическое entity resolution блокирует выдачу.

Последовательность на A:
1. Полный R09 semantic admission диагностического результата.
2. Разрешение query ID против exact knowledge snapshot и evidence refs.
3. Проверка культуры/формы/среды, объекта, фазы, даты и достаточности наблюдений; проверенное подтверждение причины в отдельном human/lab evidence artifact, если требуется для назначения. Hypothesis weight и SCORE не заменяют его.
4. Только из approved active registry snapshot выбрать совместимые use records. Юрисдикция берётся из разрешённых прямых данных A; неизвестная — UNKNOWN, не догадка по языку.
5. Проверить application method, phase, treatment history, remaining frequency, required count/threshold evidence, PHI vs планируемая уборка, обязательные погодные/экологические ограничения. Не все условия могут быть известны заранее: future weather condition остаётся обязательным условием применения.
6. Выдать TreatmentPlan с матрицей PASS/FAIL/UNKNOWN и exact copied values. Опасные неизвестности → needs_evidence/conditional_options, а не treatment_ready.
7. Независимый plan validator + policy gate + expert review при назначении; затем deterministic report view. Перед публикацией проверить свежесть case/registry/policy versions.
8. Рендер не меняет дозу/условие и не добавляет продукт. Источник и дата проверки относятся к record, не к запуску отчёта.

**Граница R09.** Нельзя после отказа CHECK_REASONING просто дописать разрешённую таблицу из registry. Диагностический результат должен пройти существующие guards; новый TreatmentPlan требует отдельного утверждённого контракта и независимого validation path. До приёмки R10-D — планы только needs_evidence/no_verified_options, без доз и назначений.

**Подтверждение причины.** Сейчас established=false даже в NORMAL [C25]. Для настоящего treatment_ready проектируется A-side ExpertConfirmationV1: case_revision, target/organ, evidence_refs, confirmed_by/method/time, scope/limitations, payload hash. Она не подделывает старый REASONING, не использует ranking/outcome как доказательство и требует отдельного policy review. Пока способ подтверждения не реализован и не принят, возможность treatment_ready должна быть disabled. Условные варианты остаются явно неназначенными.

## 14. R09/R09.1 Compatibility

| Область | VERIFIED сейчас | INFERRED требование новой архитектуры |
|---|---|---|
| Diagnostic modes | Вычисляются из effective evidence; не persisted поле [C16] | Не переключать NORMAL от факта наличия profile; не добавлять mode в старый JSON |
| Evidence sufficiency | Source/basis, usable frames, counts, tensions; regex limitations [C15] | Knowledge не создаёт наблюдений. Organ-qualified negative evidence — отдельная миграция с тестом V3 |
| Recommendation policy | Каждая ai-строка требует собственное conditional limit; thresholds заблокированы [C16] | Сохранить baseline safety. Отдельные verified plan/threshold contracts допускаются только после самостоятельного approval изменений политики |
| Presentation status | Ранг не подтверждает причину; established=false [C25] | Diagnostic/knowledge/product states показывать раздельно. Новый confirmation path не переписывает старый статус |
| Legacy | Старые схемы читаются, semantic admission строже [C17], [C24] | Versioned loaders; без массового обновления cases и без автоповышения trust |
| Strict schemas | Artifact/Case extra=forbid; wire roles/order закрыты [C18], [C24], [C28] | Добавлять версии, а не неизвестные поля или скрытый payload в refbook |
| Privacy boundary | URL/absolute paths/private identifiers блокируются; sanitizer и content hashes [C27] | Источники/reviewer identity на A; наружу opaque IDs + approved text; privacy tests на каждую новую роль |
| Immutable execution binding | Prompt/schema/config/input identity связываются с запуском [C04], [C19], [C21] | Profile/slice/registry/evidence hashes фиксируются до исполнения/оценки, входит в provenance и публикацию |
| R09.1 full/list | Adapter меняет подпись, не фильтрует dangerous legacy text [C13] | One-page view принимает только admitted diagnostic + validated plan; запрет обхода через готовый старый case |

**Минимальные отдельные миграции, не реализованные здесь.**
- R10-B: только новые локальные knowledge contracts/loader/resolver; существующие transport, REASONING и Case не менять.
- R10-C: ExtractionV3/ReasoningV3 только для необходимых identity/seasonal/evidence/knowledge/query refs; versioned remote protocol с новой ролью knowledge_bundle, allowlist/order, canonical schema/hash updates на A и B. Не переименовывать profile в refbook ради обхода transport whitelist.
- R10-D: A-side ProductUseV1, TreatmentPlanV1, ExpertConfirmationV1; registry не уходит в LLM. Отдельный treatment semantic policy; полный R09 на диагностике остаётся обязательным. Старые regex forbidden для legacy текстов не удаляются.
- R11: новый ReportViewV1 или CaseV2, который ссылается на plan hash и typed display values. Существующий Case 0.1 extra=forbid нельзя расширять «дополнительным словарём без версии».
- Ни одна миграция не выполняется путём переписывания старого accepted artifact. Новая обработка/экспертное дополнение — новая ревизия с независимым audit trail.

Смена знаний во время выполнения: текущий запуск привязан к неизменяемому snapshot; новый release используется следующим запуском. Revocation/critical safety change до отправки блокирует новые treatment-ready публикации и требует пересмотра; нельзя одновременно подменить bytes и оставить прежний input manifest. Hash доказывает содержимое, не актуальность: актуальность проверяется отдельно в момент plan evaluation/publication.

Проверенные исторические отчёты: R09 — HOLD как гарантия всей семантической безопасности; R09.1 — PASS локального исправления diagnostic presentation и записанная offline-регрессия 1939 passed/1 deselected. Это результаты тех отчётов, не повторный запуск тестов в R10-A [C29], [C30].

## 15. Architectural Alternatives

Сравнение — **INFERRED**, стоимость/latency не измерены в этом аудите.

| Критерий | A. Расширенный Refbook | B. DiagnosticProfile + ProductRegistry | C. Универсальная база / RAG |
|---|---|---|---|
| Сложность | S сначала, быстро растёт из-за смешения | M, четыре небольших структуры с чёткими границами | L: ingestion, retrieval, access control, relevance, citations |
| Совместимость | Близко по имени, но нынешний Refbook требует GDD и strict top-level; не free extension | Явные версии и legacy adapter | Существенная новая runtime-зависимость |
| Проверяемость | Общий YAML не гарантирует claim/use scope | Точные record/claim refs, schema и review gates | Найденный фрагмент не гарантирует правильный scope/актуальность |
| Экспертное редактирование | Смешиваются расчёты/диагноз/регистрация | Отдельные компактные карточки с reviewer по компетенции | Сложнее видеть, что реально будет извлечено |
| Скорость | Малый файл быстро; затем большой контекст | Локальный индекс, маленький bundle | Добавляет retrieval и возможный rerank |
| Стоимость | Низкая вначале, растущий prompt | Низкая runtime; основная цена — curated content/review | Ingestion/retrieval infra и поддержка качества |
| Риски | Перенос непроверенного threshold/препарата из соседнего контекста | Пробелы и stale records видны, безопасный отказ | Ошибочный chunk, смешение версий, неполный регламент |
| Расширяемость | Плохо разделяет authority/use | Достаточно для нескольких культур и ограниченного registry | Полезно позже при доказанном объёме/поисковой задаче |

**Выбран B.** Не строить универсальный RAG для одного первого профиля и двух нынешних refbooks. Возврат к C возможен, если измерено, что ручной curated каталог/индекс не покрывает задачу; retrieval тогда помогает эксперту найти источник, а runtime treatment всё равно требует нормализованный approved use record. Эксперимент RAG не заменяет registry validation.

## 16. Implementation Roadmap

Все перечисленные новые пути — **предложения**, файлы в R10-A не создавались. Размер S/M/L — относительная инженерная сложность, не обещание календарного срока; экспертное наполнение — отдельная зависимость. Каждый этап начинается только после отдельного разрешения владельца.

### R10-B — Knowledge Foundation — M

Файлы: новые knowledge/contracts.py, knowledge/identity.py, knowledge/resolver.py, knowledge/provenance.py, knowledge/capabilities.py, knowledge/loader.py, knowledge/compat.py, knowledge/profiles/index.yaml; точечная интеграция crop_domain.py/cultivars.py без изменения legacy family behavior. Новые tests/test_knowledge_contracts.py, test_profile_resolver.py, test_knowledge_provenance.py; существующие tests/test_crop_domain.py и test_cultivars_contract.py.

Контракты: только локальные CropIdentityV1/DiagnosticProfileV1/SourceReviewV1, compilation manifest. Wire и текущие diagnostic artifacts пока без изменений. Зависимости: согласование схем/ID, reviewer roles, policy разрешённых использований. Риски: ambiguous identity, ложный «global scope», восприятие отсутствующего cultivar file как подтверждённого.

Приёмка: все девять resolver-сценариев из задания + конфликты/неизвестный setting; no date-only winter; неизвестные поля/версии/refs отклоняются; draft не входит в runtime bundle; mutation review hash обнаруживается; отсутствие профиля не ломает legacy; исходные cases побайтно сохранены. В foundation нет прав на выдачу препаратов.

### R10-C — Winter Wheat — L

Файлы: новый knowledge/profiles/wheat_winter.yaml и reviewed source metadata/snapshots в knowledge/sources/ (точные источники ещё UNKNOWN); extraction/EXTRACTION_2.0.md и reasoning/REASONING_2.0.md обновляются только через новую prompt version; artifact_contracts.py, llm_execution/stages.py, llm_execution/prompts.py, server_boundary/contracts.py/privacy.py, extraction/CHECK_EXTRACTION.py, reasoning/CHECK_REASONING.py; schema-binding consumer llm_execution/evidence.py. Новые winter fixtures/test_winter_wheat_profile.py/test_knowledge_stage_binding.py; расширение test_llm_execution, test_boundary_privacy_hardening, test_m2_execution_evidence.

Контракты: новая версия identity/seasonal facts и knowledge_refs/query, versioned transport роли knowledge_bundle. Не добавлять GDD/BBCH-константы. Зависимости: R10-B + минимум один экспертно проверенный сценарий каждого заявленного pilot scope (не обязательно все направления сразу); легально доступные источники; review privacy/prompt changes. Риски: модель повторяет профиль как наблюдение, confusion spring/winter, сезонные пробелы, токены.

Приёмка: профиль выбирается только при обоснованной winter identity; формы/зерновые не смешиваются; winter snapshot входит в manifest; knowledge claim без observation не становится обнаруженным симптомом; неоднозначность → вопрос; checked_absent не создаётся из отсутствующего ракурса; новый bundle не меняется при config drift; old artifact loaders и R09/R09.1 regression сохраняются. Первый ограниченный диагностический пилот возможен после R10-C и минимального безопасного report view, без R10-D.

### R10-D — Protection Registry — L

Файлы: новые knowledge/product_registry.py, knowledge/product_contracts.py, knowledge/treatment.py, knowledge/treatment_policy.py, knowledge/confirmation.py, knowledge/products/<jurisdiction>/*.yaml, knowledge/sources/*; A-side integration в orchestration/build manifest; tests/test_product_registry.py, test_treatment_applicability.py, test_treatment_source_binding.py. Формальные case/report hooks проектируются совместно с R11, но не обходят R09.

Контракты: ProductUseV1, TreatmentPlanV1, ExpertConfirmationV1; регистрационные значения не включать в LLM REASONING. Если query ещё не введён R10-C, отдельная ReasoningV3 migration. Зависимости: конкретная пилотная юрисдикция, официальные источники и доступ/лицензия, ответственный reviewer, policy актуальности, перечень допущенных use records. Риски: устаревание, неоднозначный target, перепутанные formulation/units, региональные запреты, неподтверждённая история применений.

Приёмка: exact product/use + crop/target/phase/method/jurisdiction; stale/revoked/cross-crop/wrong-formulation → блок; unknown counts/history/harvest → известный reason code; null не превращается в 0; нормы/PHI/frequency побайтно/численно равны source record, без LLM; коммерческий каталог не даёт registration approval; source/confirmation mutation делает plan stale; ни один legacy кейс с нынешними блокерами не получает treatment_ready. Pilot registry можно ограничить малым проверенным набором, но это явно обозначается.

### R11 — One-Page Report — M

Файлы: новый template/one_page.html.j2, template/one_page.css, report_view.py; versioned hooks в template/render.py, template/case_schema.py, build_case.py, case_state.py; i18n/ru.yaml/en.yaml с явными protection states; tests/test_one_page_report.py/test_report_provenance.py + test_diagnostic_presentation.py. Не копировать прототипный hardcoded case adapter в production.

Контракты: ReportViewV1/CaseV2 с точным diagnostic status, photo selection provenance, action refs, protection state и plan hash. Зависимости: R10-B/C для winter; R10-D только для treatment_ready. Узкий R11a без препаратов может быть выполнен до R10-D и использован в ограниченном пилоте. Полная R11b добавляет validated table после D.

Приёмка: ровно A4, 4 разные полные фото при достаточном наборе, три конкретных действия, нет «Оснований», нет inference из гипотезы в confirmed; отсутствие лечения/данных различено. Table/text extraction + PNG review, no clipping/overlap, каждое значение связано с source. Не обрезать условия для вместимости, не заполнять пустую таблицу выдуманными строками. Publication hashes/include view+plan; stale plan блокирует выдачу; legacy full/list не переписываются.

### R12 — SLA — M (измерение S, оптимизация после данных)

Файлы: owner_test_e2e.py, owner_workflow.py, intake.py, case_state.py, llm_execution/executor.py/deadlines.py/usage.py; новый sla_metrics.py и tests/test_sla_timeline.py; локальный агрегированный benchmark report в отдельно разрешённом этапе. Упоминание файлов не является разрешением сетевых/платных прогонов сейчас.

Контракты: versioned timeline events с correlation/revision/publication IDs и UTC/monotonic durations; существующие business statuses не меняются без миграции. Зависимости: стабильные C/R11 path и end-to-end delivery semantics; разрешённые тестовые запуски. Риски: очереди, повторы, ожидание данных/эксперта/privacy approval, ambiguous send, нестабильное время сервиса.

Приёмка цели: **не более 12 минут от завершения intake до подтверждённой отправки конкретной PDF revision** для явно определённого допускаемого SLA-класса. start=intake complete, end=проверенный успешный send/receipt, связанный с PDF hash; upload/«PDF создан»/нажатие «Отправить» не конец. UNKNOWN/AMBIGUOUS не считать успешной отправкой; имеющиеся delivery state functions сохраняют различие [C31]. Подтверждённая отправка не означает, что клиент прочитал файл.

Публиковать p50/p95/p99, max и долю превышений; один median<12 мин не доказывает цель. Общий wall-clock включает ожидание человека и клиента; отдельно measured processing/wait breakdown. Без прямого согласования границ нельзя «вычесть» review для красивого SLA. Для incomplete/privacy/manual-review cases показывать needs_input/HOLD и фактическое время, не обещать необоснованно тот же лимит. Это делает применимость коммерческого SLA явной, а не скрывает задержки. Цель для всей популяции остаётся UNKNOWN до измерений.

Сначала instrument → baseline → bottleneck → оптимизация. Возможны локальные индексы, pinned compiled bundles, reuse безопасных immutable results. Не убирать admission/review для ускорения, не добавлять LLM stage, не параллелить зависимости EXTRACTION→REASONING. Численный бюджет по стадиям назначить после baseline; не выдумывать секунды.

**Порядок ограниченного пилота:** B → узкий reviewed C → R11a без препаратов, с ручной содержательной проверкой и измерением timeline. D/R11b подключать отдельно, когда источник/юрисдикция/применимость доказаны. R12 instrumentation можно начать до D; оптимизацию выполнять по данным. Полный набор направлений/препаратов не prerequisite диагностического пилота.

## 17. Commercial MVP Requirements

Классы продукта ниже — **INFERRED**, они не переименовывают NORMAL/LIMITED/OBSERVATION_ONLY и не являются медицинским/регуляторным разрешением.

| Уровень | Практическая польза | Условия пилота | Как объяснять клиенту |
|---|---|---|---|
| Observation-only | Честно описать видимое и запросить недостающие данные | Допустим как явно обозначенная первичная оценка; не продавать как установленный диагноз | «Причина пока не определена; нужны эти материалы» |
| Diagnostic | Дифференциальные версии + различающие признаки + план обследования | Узкий reviewed profile, R09, ручной контроль новых сценариев, понятная неопределённость | «Основная версия и альтернативы; вот как их проверить» |
| Actionable | Проверенные полезные действия сейчас: обследование/пробы/учёты, а при обосновании другие безопасные меры | Каждое действие имеет evidence/source/conditions; chemical prescription не обязательна | «Что сделать сейчас и какое решение зависит от результата» |
| Treatment-ready | Конкретные допустимые продукты/схемы при выполненных условиях | Только после D, authoritative sources, exact use matching, review и confirmation gate | «Эти варианты применимы при перечисленных условиях; источник и дата указаны» |

Минимум полезности: явно выбранный crop scope; понятный статус; 4 информативных снимка при их наличии; короткий вывод; три приоритетных действия; конкретные вопросы вместо общего «нужно больше данных»; причины состояния protection; trace для эксперта; операторский способ запретить публикацию; отсутствие PII в model inputs; воспроизводимость и delivery tracking.

Не называть незаполненный winter draft продаваемым diagnostic profile. Сначала один или несколько экспертно наполненных сценариев с честной границей покрытия. Unknown/unsupported — нормальный останов с полезным сбором данных. Сам факт, что файл PDF появился, не доказывает коммерческую пригодность; нужны реальные review outcomes и обратная связь на разрешённом пилоте.

Цена, юридическая модель услуги, ответственность агронома, конкретная страна регистрации, права на источники и готовность платить здесь не установлены. Это **UNKNOWN**, а не препятствие завершению design-аудита и не основание выдавать назначения.

## 18. Risks and Unknowns

| Риск / неизвестность | Основание | Проектное действие |
|---|---|---|
| Нет проверенного зимнего диагностического наполнения | Локально только два memory refbooks; winter data source не найден | Draft-only, expert source acquisition в C |
| Нет ProductRegistry и official use records в проверенном runtime/data scope | REASONING/case/refbook/prompt и все local outputs проверены | D blocked до источников/юрисдикции; не говорить, что препаратов не существует |
| Отсутствует cultivars/ | Код lookup есть, данные в cwd не найдены | Отдельно восстановить из утверждённого источника только с разрешением; не выдумывать |
| Свободный текст проходит неполный regex safety | R09 module сам ограничивает обещания; legacy содержит непойманные условные технические утверждения | Typed plan, human review; не заявлять семантическую гарантию |
| UNDERSIDE может смешивать органы | V3 + regex [C15] | Отдельный fix/design с organ-qualified evidence, не менять в A |
| Source/registry может устареть | Hash фиксирует байты, не текущую правду | Version + review due + revocation gate + snapshot |
| Регион поля не равен стране регистрации | SCORE region_number другой смысл | Отдельный typed jurisdiction, unknown→HOLD |
| Ложно уверенная диагностика | Ранжирование не confirmation [C25] | Независимый confirmation, status separation |
| Смешение синтетики с реальными данными | Два синтетических комплекта имеют расходящийся crop/content | Не брать из них агрономическую истину; fixtures только для тестов |
| Неизвестна полнота всех прошлых исполнений | Проверены локальные папки, receipts найдены не везде | Ограничить вывод текущим checkout; не восстанавливать историю догадками |
| Старый full PDF выглядит назначением | Все ai-строки отображаются, хотя current admission отклоняет | Не переиздавать legacy без новых gates |
| Неизвестны права/полнота/доступ к реестру | Сеть не использовалась по заданию | Offline design завершён; source review отдельно |
| Не доказан SLA ≤12 мин | Нет нового end-to-end benchmark; review и send могут блокироваться | Instrument before promise; не ослаблять safety |
| Слишком крупная миграция | Strict schemas, privacy, immutable binding связаны | B local first, C versioned protocol, D A-only registry, R11 view |
| Сокращение A4 убирает обязательные условия | Ограниченная площадь страницы | Сократить варианты; fallback с явным ограничением, не уменьшать текст до нечитаемого |

Граница scope: проверены все прямые диагностические комплекты cases/ и их сохранённые full/list outputs, два refbook, названные runtime consumers, R09/R09.1 и V1–V3. fixtures и archive/tasks использованы только как тестовый/исторический контекст, не как официальный справочник. Не искались удалённые/внешние реестры и данные вне локального проекта. Поэтому отсутствие найденного official record не является универсальным утверждением о доступности источников.

## 19. Decision: READY / HOLD / REJECT

**READY — архитектурное решение и план следующего локального этапа.** Выбрана B: DiagnosticProfile + ProductRegistry с раздельными identity/calculation capabilities. Treatment Intelligence: детерминированный B с ограниченным query из существующего REASONING (C), без нового модельного вызова.

**HOLD — Treatment-ready и production rollout.** Нет verified product/use dataset, полевого confirmation contract и реализованной безопасной миграции. Ни один существующий legacy-набор не объявлен повторно принятым. Winter profile в этом отчёте — схема с placeholders, не экспертно заполненная база.

**REJECT — смешивание diagnosis и препаратов в произвольном refbook; LLM-generated registration/dose; профиль озимости по календарю; RAG как обязательная стартовая инфраструктура.**

Критерии R10-A выполнены: текущий pipeline исследован; все локальные комплекты и непустые protection прослежены; причина V3 установлена; четыре слоя разделены; схемы/profile resolver/provenance/review/winter design/integration/compatibility определены; альтернативы сравнены; план B–D/R11/R12 и ограниченный MVP описаны. Новые YAML/JSON/код не созданы. Только этот отчёт.

**VERIFIED — финальная локальная проверка: PASS.** HEAD и ветка совпали с preflight. Агрегаты содержимого/размеров/mtime всех 666 ранее существовавших рабочих файлов, 525 файлов cases и обоих каталогов прототипов совпали с исходными. Git status отличается только новым R10_A_KNOWLEDGE_ARCHITECTURE.md. Проверены все 19 разделов, 35 ссылок на существующие файлы с допустимыми номерами строк и синтаксис обоих draft YAML-примеров. Runtime, схемы, YAML, кейсы, прототипы и старые отчёты не изменены. Полная pytest-регрессия не запускалась: код не менялся. Сетевых запросов, LLM-вызовов, миграций, commit/push/merge/deploy не было.

**STOP. R10-B и любые runtime-изменения требуют отдельного разрешения владельца.**

### Указатель проверенного кода и документов

- [C01]: run: EXTRACTION→geo/weather→CROPCALC→SCORE→REASONING→build/render; существенные вызовы 1243–1324.
- [C02]: CropFact, PhaseFact, Identification (132–171).
- [C03]: REFBOOK_FILES; crop_family 51–61; CROP_SLUGS 77–83; refbook_attached 129–146.
- [C04]: _extraction_inputs/_reasoning_inputs; build_request, hydrate_request, assert_request_fresh (163–357).
- [C05]: score: refbook_attached/region_number и provenance (209–237).
- [C06]: Вход и запреты EXTRACTION; исключение для культуры (10–47), R09 (108–120).
- [C07]: Входы REASONING и отсутствие фотографий (9–32); src приоритет (75–86).
- [C08]: Запрет торговых названий и регламентных значений; protection/no-treatment и R09 (229–266).
- [C09]: calc (152–237); load_refbook (250–265), maturity_group_for (268–291), calc_vegetation (412–486).
- [C10]: Refbook: численные поля, свободные diagnostic sections, regional validation.
- [C11]: Hypothesis, SurveyRecommendation, ProtectionRecommendation (829–877).
- [C12]: active_protection_rows/protection_note_for_report; build (490–557); merge_text (149–155).
- [C13]: _presentation_context и _canonical_report_view; render (422–482).
- [C14]: Защита: ai/cls, why, limit, note и technology; next-season label (439–446).
- [C15]: identified/usable_observations/effective_flags/evidence_issues; UNDERSIDE line 9 и checks 98–108.
- [C16]: diagnostic_mode (30–57), _conditional (98–106), recommendation_issues (109–222).
- [C17]: check: structural validation, recommendation_issues, refbook provenance; FORBIDDEN 35–36.
- [C18]: RemoteLLMJobV1: allowed roles/order и reasoning без media (214–232).
- [C19]: Admission: identities/checksums/freshness, structural/privacy/semantic exact-input checks (916–989).
- [C20]: render compaction: consistency; отдельно build_case checked_absent language filter 555–556.
- [C21]: prepare_execution: copied config, schema/prompt hashes; ExecutionProfile (24–63).
- [C22]: Явное происхождение memory; corn.yaml также начинается тем же предупреждением.
- [C23]: load_cultivars: отсутствующий файл → None, validate_cultivars при наличии (32–46).
- [C24]: StrictModel(extra=forbid), versioned artifact loading.
- [C25]: diagnostic_status: established не повышается; diagnostic_footer; version_rows.lead_established (61–66).
- [C26]: _fetch/_days_from_response: только daily Tmax/Tmin (70–94).
- [C27]: _assert_no_direct_private_text; sanitize_provider_inputs (1291–1344).
- [C28]: Strict(extra=forbid), Case and ProtectionRow.
- [C29]: Историческое решение HOLD и ограничения свободного текста.
- [C30]: Исторический PASS R09.1 и записанная offline-регрессия.
- [C31]: record_delivery_outcome/write_sent/mark_delivery_confirmed (1229–1314).
- [C32]: Action/survey и единственная generic protection_list_note (183–193).
- [C33]: lead_is_distinct отдельно от lead_established=false (53–66).
- [C34]: resolve; resolve_date (371), гео и survey timing до расчётов.
- [C35]: prepare_execution binding до запуска provider.

[C01]: /Users/Ouroboros/AUTOMATIZATION/owner_test_e2e.py:1174
[C02]: /Users/Ouroboros/AUTOMATIZATION/artifact_contracts.py:132
[C03]: /Users/Ouroboros/AUTOMATIZATION/crop_domain.py:39
[C04]: /Users/Ouroboros/AUTOMATIZATION/llm_execution/stages.py:163
[C05]: /Users/Ouroboros/AUTOMATIZATION/reasoning/SCORE.py:209
[C06]: /Users/Ouroboros/AUTOMATIZATION/extraction/EXTRACTION_2.0.md:10
[C07]: /Users/Ouroboros/AUTOMATIZATION/reasoning/REASONING_2.0.md:9
[C08]: /Users/Ouroboros/AUTOMATIZATION/reasoning/REASONING_2.0.md:229
[C09]: /Users/Ouroboros/AUTOMATIZATION/CROPCALC.py:152
[C10]: /Users/Ouroboros/AUTOMATIZATION/artifact_contracts.py:593
[C11]: /Users/Ouroboros/AUTOMATIZATION/artifact_contracts.py:829
[C12]: /Users/Ouroboros/AUTOMATIZATION/build_case.py:379
[C13]: /Users/Ouroboros/AUTOMATIZATION/template/render.py:299
[C14]: /Users/Ouroboros/AUTOMATIZATION/template/zakluchenie.html.j2:439
[C15]: /Users/Ouroboros/AUTOMATIZATION/diagnostic_evidence.py:14
[C16]: /Users/Ouroboros/AUTOMATIZATION/diagnostic_policy.py:30
[C17]: /Users/Ouroboros/AUTOMATIZATION/reasoning/CHECK_REASONING.py:154
[C18]: /Users/Ouroboros/AUTOMATIZATION/server_boundary/contracts.py:214
[C19]: /Users/Ouroboros/AUTOMATIZATION/server_boundary/server_a.py:916
[C20]: /Users/Ouroboros/AUTOMATIZATION/template/render.py:516
[C21]: /Users/Ouroboros/AUTOMATIZATION/llm_execution/evidence.py:77
[C22]: /Users/Ouroboros/AUTOMATIZATION/refbook/sunflower.yaml:1
[C23]: /Users/Ouroboros/AUTOMATIZATION/cultivars.py:32
[C24]: /Users/Ouroboros/AUTOMATIZATION/artifact_contracts.py:60
[C25]: /Users/Ouroboros/AUTOMATIZATION/diagnostic_presentation.py:21
[C26]: /Users/Ouroboros/AUTOMATIZATION/weather.py:70
[C27]: /Users/Ouroboros/AUTOMATIZATION/server_boundary/privacy.py:329
[C28]: /Users/Ouroboros/AUTOMATIZATION/template/case_schema.py:34
[C29]: /Users/Ouroboros/AUTOMATIZATION/docs/diagnostic/R09_DIAGNOSTIC_SAFETY_REPORT.md:5
[C30]: /Users/Ouroboros/AUTOMATIZATION/docs/diagnostic/R09_1_PRESENTATION_CONSISTENCY_REPORT.md:5
[C31]: /Users/Ouroboros/AUTOMATIZATION/case_state.py:1229
[C32]: /Users/Ouroboros/AUTOMATIZATION/template/list.html.j2:183
[C33]: /Users/Ouroboros/AUTOMATIZATION/version_rows.py:53
[C34]: /Users/Ouroboros/AUTOMATIZATION/geo.py:319
[C35]: /Users/Ouroboros/AUTOMATIZATION/llm_execution/executor.py:146

