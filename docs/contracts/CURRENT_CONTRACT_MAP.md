# Карта текущих контрактов конвейера

Состояние до P0.3. Карта описывает фактический wire format, а не желаемую
архитектуру. `Required` означает, что поле ожидается действующим producer или
читается consumer без безопасного значения по умолчанию. `Optional` включает
исторические расширения и ветки, отсутствующие в части сохранённых artifacts.

## Поток

`intake.md + photos + voice.txt` → `extraction.json` → `geo.json` →
`weather.json` и `cropcalc.json` → `score.json` → `reasoning.json` →
`build_case.py` → `case.json` → `render.py` → PDF.

Параллельные ветки:

* `intake.md + photos + extraction.json + weather.json + cropcalc.json` →
  `outbound.build_package()` → outbound package;
* отправленный `case.json` + ответ пользователя → `outcome.json` → dashboard.

## Сводная карта

Формат строк: artifact → producer → consumers → current validation →
weaknesses до P0.3.

* `intake.md` → `intake.py` или оператор → extraction pass, `geo.py`,
  `outbound.py`, dashboard, `build_case.py` → парсер строк `ключ: значение`
  и локальные проверки intake → текстовый формат без общей структурной схемы,
  разные consumers читают разные подмножества.
* `extraction.json` → первый model pass по `EXTRACTION_2.0.md` →
  `CHECK_EXTRACTION.py`, `geo.py`, `SCORE.py`, `CROPCALC.py`, reasoning pass,
  `build_case.py`, `outbound.py` → semantic `CHECK_EXTRACTION.py` → до checker
  возможны `KeyError` и ошибки типов, неизвестная версия не блокируется,
  consumers повторно доверяют raw JSON.
* `geo.json` → `geo.py` → `weather.py`, `SCORE.py`, `CROPCALC.py`,
  `CHECK_CROPCALC.py`, `build_case.py` → `SurveyTimingV1` только для timing
  fields → coordinate envelope не имеет artifact schema, сохранённые старые
  файлы не имеют `timing_schema`.
* `weather.json` → `weather.py` → `CROPCALC.py`, `CHECK_CROPCALC.py`,
  `outbound.py` и cache reader самого `weather.py` → producer пишет
  `agro.weather/v1.0` → consumer не проверяет version, cache и daily rows.
* `cropcalc.json` → `CROPCALC.py` → reasoning pass, `CHECK_CROPCALC.py`,
  `CHECK_REASONING.py`, `outbound.py` → semantic `CHECK_CROPCALC.py` →
  структура yield и vegetation не проверяется до прямого доступа.
* `score.json` → `reasoning/SCORE.py` → reasoning pass,
  `CHECK_REASONING.py`, `build_case.py` → domain arithmetic внутри producer
  и timing через `SurveyTimingV1` → нет artifact version, formal cap и
  provenance metadata.
* `reasoning.json` → второй model pass по `REASONING_2.0.md` →
  `CHECK_REASONING.py`, `build_case.py`, i18n checks → semantic
  `CHECK_REASONING.py` → malformed nested version может дать `KeyError`,
  unknown version не блокируется.
* `case.json` → `build_case.py` → `template/render.py`, dashboard, outcome
  snapshot → `template/case_schema.py:Case` на выходе build и входе render →
  final contract уже formal, но `meta.version` имеет свободный type `str`.
* outbound package → `outbound.build_package()` → будущий transport второго
  сервера, сейчас privacy checker → whitelist и `CHECK_outbound.py` → нет
  Pydantic schema, а `date_survey` фактически является claimed date.
* `outcome.json` → `intake.finalize_outcome()` → `outcome.py`, dashboard,
  bot → модель `template.case_schema.Outcome` существует, но writer и loader
  её обходят → нет version, corrupted structure может выглядеть как no answer.

## `extraction.json`

Фактический version ID: `agro.extraction/v2.0`.

Required root:

* `schema`, `event_type`, `timing`, `identification`, `field_context`;
* `frames`, `observations`, `checked_absent`, `not_checked`, `raw_tensions`;
* `evidence_flags`, `gaps`, `followup_question`.

Compatibility fields:

* `counts` отсутствует в старом `extraction_nut_saratov.json`, действующий
  producer требует массив;
* `field_context.harvest_target` отсутствует в том же legacy artifact;
* `media_meta` присутствует в fixtures и реальных artifacts, хотя текущий
  prompt уже удалил его из canonical output. Это известное legacy extension,
  а не основание разрешить произвольные extra fields.

Nullable:

* factual triplets допускают `value: null` только вместе с `source: null`;
* даты, latin, BBCH, size, count, freshness и scale reference могут быть `null`;
* `timing.lag_days` может быть `null`;
* два partial evidence flags допускают `null`, остальные фактические flags
  являются boolean, кроме integer `angles_count`.

Текущие предположения:

* все даты в extraction имеют ISO format;
* `frames.contains`, `observations.frames`, `raw_tensions` и evidence refs
  согласованы;
* `confidence` находится в диапазоне от 0 до 1;
* source относится к закрытому набору;
* отсутствующее значение не получает provenance.

Direct indexing до P0.3 встречается в `CHECK_EXTRACTION.py`, `SCORE.py`,
`CROPCALC.py`, `build_case.py` и reasoning checker. Семантический checker
частично защищает это только при соблюдении ручного порядка RUNBOOK.

## `geo.json` и SurveyTiming

Artifact envelope до P0.3 не имеет version ID. Canonical timing contract:
`agro.survey_timing/v1.0`.

Required coordinate fields:

* `lat`, `lon`, `precision`, `source`, `note`;
* optional `matched_name` только для geocode result.

Required timing fields по `SurveyTimingV1`:

* `timing_schema`, `date_survey`, `date_survey_source`;
* `date_survey_claimed`, `date_mismatch`, `date_spread_days`.

Nullable:

* `lat`, `lon`, `source`, resolved date, source даты и claimed date;
* `matched_name` может отсутствовать или быть `null`.

Текущие предположения:

* `date_survey` означает только resolved date;
* `date_survey_claimed` никогда не заменяет resolved downstream;
* `precision: нет` означает обе координаты `null` и `source: null`;
* `date_mismatch` допустим только для EXIF against claimed date.

Сохранённые десять real `geo.json` созданы до P0.2 и не имеют
`timing_schema`, хотя несут остальные timing fields. Новые outputs получают
`timing_schema` через `SurveyTimingV1`.

## `weather.json`

Фактический version ID: `agro.weather/v1.0`.

Required:

* `schema`, `lat`, `lon`, `start_date`, `end_date`, `complete`;
* `days`, `days_by_source`, `errors`;
* `attribution`, `license_note`, `requested_at`.

Каждый daily row требует `date`, `tmax_c`, `tmin_c`, `source`, `model`.
Текущий producer не создаёт nullable daily values: строки с `null`
отбрасываются. `errors` остаётся массивом строк, `complete: false` явно
фиксирует неполноту.

Cache hit определяется совпадением coordinates и date range вместе с
`complete: true`. До P0.3 cached body не проходит schema validation.

## `cropcalc.json`

Фактический version ID: `agro.cropcalc/v1.0`. Вложенная vegetation schema:
`agro.vegetation/v1.0`.

Required root: `schema`, `crop_family`, `yield`, `vegetation`.

Yield требует status, nullable range, components, missing, assumptions,
nullable formula и note. Component требует machine metric, human label,
numeric value, nullable unit и source.

Vegetation требует version, status, nullable GDD, maturity group, maturity
range, temperature limitation, harvest window, boolean limited, assumptions,
missing и note. Temperature limitation при наличии требует date,
`years_used`, `years_requested`, incomplete years и note.

Текущие предположения и cross checks остаются в `CHECK_CROPCALC.py`:
GDD prerequisites, maturity range, climate years, coordinate precision,
canonical weather end date и воспроизводимость harvest window.

## `score.json`

До P0.3 artifact version отсутствует. Required root: `confidence` и
`applicability`.

Confidence требует numeric score, band, fourteen factor rows и
`conditional_only`. Каждый factor row требует name, weight, got, basis;
`flag` отсутствует в части старых real artifacts.

Applicability требует level, nullable lag, mobile и note. Новые outputs после
P0.2 также несут полный `SurveyTimingV1`; старые fixtures и часть real files
timing-полей не имеют.

Score caps применяются кодом, но не записываются отдельным полем:

* без определённой культуры maximum 40;
* без определённой фазы maximum 55.

Producer provenance также не сериализуется. Это два явных metadata gaps,
которые P0.3 может закрыть без изменения арифметики.

## `reasoning.json`

Фактический version ID: `agro.reasoning/v2.0`.

Required current root:

* `schema`, `verdict`, `crop`, `observed`, `objects`, `conflicts`;
* `consistency`, `survey`, `protection`, `protection_note`, `technology`;
* `donts`, `gaps`, `economics`, `client_note`, `not_damage`.

Current prompt также требует `quality_protocol`, `yield_potential`,
`vegetation`, `harvest_readiness`. Старый `reasoning_nut_saratov.json`
создан до этих веток и их не имеет. Compatibility должна быть точечной.

Nullable:

* crop value и src;
* protection active ingredient и class только вместе: оба заполнены для
  recommendation либо оба `null` в единственной explicit no-treatment строке;
* harvest target, ready и window;
* numeric vegetation fields;
* весь legacy cropcalc-derived section может быть `null` в старых cases.

Probabilities, evidence refs, safety conditions и cropcalc transfer проверяет
`CHECK_REASONING.py`. Score не копируется в reasoning body: он является
отдельным входом checker и build. Cropcalc provenance выражен передачей
`cropcalc.json` в checker и дословной сверкой yield и vegetation.

Перед semantic checker `LLMExecutor` стабильно сортирует каждый
`objects[].versions` по integer `p` убыванию. При равенстве сохраняется provider
order. Raw structured output, canonical output и transformation provenance с
row hashes хранятся раздельно; `build_case.py` использует только canonical
порядок. No-treatment строка не попадает в `case.json` как protection row, а её
объяснение сохраняется через `protection_note`.

## `case.json`

Version находится в `meta.version`, текущее значение `0.1`. Producer и
renderer используют authoritative `template/case_schema.py:Case`.

`build_case.py` собирает поля из validated domain artifacts, но до P0.3 сам
получает reasoning, score, extraction и geo как raw dict. Renderer уже
выполняет structural validation до чтения template values. Семантика final
case и renderer является стабильной границей и в P0.3 не меняется.

## Outbound package

До P0.3 version отсутствует. Package содержит pseudonymous `case_id`,
whitelisted intake facts, region only at oblast level, claimed survey date,
intake date, redacted free text, optional extraction counts, weather summary,
cropcalc summary и photo descriptors.

Все nullable input facts сериализуются как `null`. `photos` всегда массив.
`weather`, `cropcalc` и `counts_extraction` могут быть `null`.

Поле `date_survey` берётся из строки `съёмка` в `intake.md`, поэтому это
claimed date, а не canonical resolved date из `geo.json`. Название поля до
P0.3 неоднозначно. Dashboard отдельно продолжает показывать raw claimed date
из intake, это UI behavior и не является outbound contract.

## `outcome.json`

До P0.3 version отсутствует. Существующая authoritative модель:
`template.case_schema.Outcome`.

Required: verdict, responder user ID и response timestamp. Nullable:
actual diagnosis, verification method, comment, leading version и её
probability. Writer строит dict и сразу пишет его. Loader подавляет JSON
ошибку и возвращает `None`, а dashboard трактует это как отсутствие outcome.

## Аудит critical direct trust

* `geo.resolve()` и `geo.resolve_date()` raw load extraction. Риск: malformed
  nested identification или timing не получает общего controlled error.
* `weather._auto_params()` raw load geo и extraction. Риск: coordinate или
  date type error возникает после частичного consumption.
* `weather.resolve()` доверяет cached weather. Риск: повреждённый cache может
  пройти как complete.
* `SCORE.score()` принимает extraction dict и raw loads geo. Риск: wrong flag
  type или malformed timing может попасть в arithmetic.
* `CROPCALC.py` raw loads extraction, weather и geo. Риск: direct numeric
  access может дать `KeyError` или `TypeError`.
* `CHECK_REASONING.py` raw loads все четыре artifacts. Риск: semantic checker
  может упасть до формирования списка нарушений.
* `build_case.build()` получает raw reasoning и score, затем raw loads
  extraction и geo. Риск: final schema ловит последствия после consumption.
* `outbound.py` raw loads extraction, weather и cropcalc. Риск: privacy
  envelope проверяется, structural integrity источников нет.
* `outcome.load_outcome()` возвращает raw dict. Риск: extra fields и invalid
  scalar types доходят до dashboard.
* `template/render.py` raw loads, затем вызывает `Case.model_validate`. Это
  уже корректная structural boundary, миграция не нужна.

## Целевая последовательность P0.3

Для каждого critical JSON boundary:

`raw JSON` → `version check` → `Pydantic structural validation` →
`existing semantic checker или domain consumer` → `accepted artifact`.

P0.3 не заменяет semantic checkers и не переносит в Pydantic agronomic
правила, вероятностные суммы, privacy heuristics или crop calculations.
