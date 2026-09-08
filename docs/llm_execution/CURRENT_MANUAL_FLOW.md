# Ручной LLM flow – fallback и историческая основа

> Этот документ описывает manual flow, от которого был выведен P0.4 execution
> contract. Текущий machine contract находится в `EXECUTION_CONTRACT.md`, а
> межсерверное выполнение – в `../server_boundary/`. Пока physical Server B и
> real provider не подключены, описанная ручная последовательность остаётся
> допустимым fallback, но утверждения «до P0.4» ниже являются историческими.

## Граница наблюдения

Этот документ фиксирует фактический поддерживаемый процесс до P0.4 по
`RUNBOOK.md`, `CLAUDE.md`, prompts и checkers. Команды оператора `/clear`,
`/compact` и выбор Sonnet или Opus относятся к конкретному интерактивному
инструменту того периода. Они не являются текущим domain contract, provider
requirement или частью программного execution layer.

До P0.4 LLM runtime в коде отсутствует. Интерактивный assistant читает файлы,
человек или assistant записывает JSON в папку кейса, затем отдельная команда
проверяет уже записанный файл. Provider, model, prompt hash, точный input
manifest, latency и история повторных попыток не сохраняются.

## Extraction

### Порядок

1. Кадры попадают в `cases/<id>/photos/`, EXIF извлекается и удаляется до
   LLM‑прохода, изображения уменьшаются до рабочего размера.
2. Голосовые локально расшифровываются. Поддерживаемый LLM‑вход – единый
   `voice.txt`, если голосовое было.
3. Оператор заполняет `intake.md` по словам человека, не по изображениям.
4. Оператор читает `extraction/EXTRACTION_2.0.md`, передаёт prompt,
   `intake.md`, `voice.txt` при наличии и все поддерживаемые изображения.
5. Ответ вручную записывается как `extraction.json`.
6. `extraction/CHECK_EXTRACTION.py` проверяет файл.
7. Оператор отдельно выполняет визуальную проверку из RUNBOOK.

### Входные artifacts

* Intake/context – обязательный `intake.md` с заявленными датами, типом
  события, культурой, хозяйством, полем и комментарием.
* Transcript – опциональный `voice.txt`, единая расшифровка в исходном
  порядке.
* Media – минимум один пригодный файл в `photos/*`, источник наблюдаемой
  морфологии и состояния посева.
* Prompt – обязательный `extraction/EXTRACTION_2.0.md`, domain‑правила
  extraction v2.0.

`photo_exif.json`, `geo.json`, погода, score, cropcalc и refbook этому проходу
не передаются.

### Порядок изображений

Ручной flow требует передать папку с кадрами целиком, но не определяет
машинно проверяемый порядок файлов. Имена слотов в RUNBOOK перечислены как
`paper`, `field`, `row`, `plant`, `close`, `back`, `split`, `ruler`, `frame`.
P0.4 впервые формализует их в этом порядке, а прочие поддерживаемые имена
ставит после них лексикографически. Все файлы JPG, JPEG, PNG и WebP остаются
в manifest, выборка или сокращение не выполняются.

### Output contract и validation

Ожидаемый artifact – `extraction.json` со schema
`agro.extraction/v2.0`. P0.3 structural validator –
`artifact_contracts.validate_extraction`. Существующий semantic checker –
`extraction/CHECK_EXTRACTION.py`.

До P0.4 semantic checker запускался после записи рабочего файла. P0.4
проверяет candidate до публикации, но сам checker и его агрономические правила
не меняет.

### Downstream consumers

`geo.py`, `reasoning/SCORE.py`, `CROPCALC.py`, reasoning‑проход,
`build_case.py`, `outbound.py` и соответствующие validators.

## Reasoning

### Порядок

1. После extraction детерминированный код создаёт `geo.json`, при доступных
   данных `weather.json`, затем всегда `cropcalc.json` и `score.json`.
2. Оператор очищает интерактивный контекст. Кадры второму проходу не
   передаются.
3. Оператор читает `reasoning/REASONING_2.0.md` и передаёт
   `extraction.json`, `score.json`, `cropcalc.json`.
4. Prompt также объявляет входом полный refbook культуры, когда культура
   определена и соответствующий файл существует. RUNBOOK не повторяет этот
   вход в операторской команде. Это существующее расхождение документации,
   не новая domain‑логика P0.4.
5. Ответ вручную записывается как `reasoning.json`.
6. `reasoning/CHECK_REASONING.py` получает reasoning, score, extraction и
   cropcalc, затем выполняется визуальная проверка RUNBOOK.

### Входные artifacts

* Observation protocol – обязательный `extraction.json`, единственный
  источник наблюдений.
* Deterministic confidence – обязательный `score.json` с достоверностью и
  применимостью.
* Deterministic calculations – обязательный `cropcalc.json` с урожайностью,
  вегетацией и protocol status.
* Reference data – `refbook/corn.yaml` или `refbook/sunflower.yaml` при
  поддерживаемой культуре. Содержит фазы, thresholds, quality parameters и
  вредные объекты.
* Prompt – обязательный `reasoning/REASONING_2.0.md`, domain‑правила
  reasoning v2.0.

Погода и geo не передаются второму проходу напрямую. Их разрешённые эффекты
уже находятся в score и cropcalc. Фото не передаются никогда.

### Output contract и validation

Ожидаемый artifact – `reasoning.json` со schema
`agro.reasoning/v2.0`. P0.3 structural validator –
`artifact_contracts.validate_reasoning`. Существующий semantic checker –
`reasoning/CHECK_REASONING.py` с exact input snapshots score, extraction и
cropcalc.

### Downstream consumers

`build_case.py`, проверки английской версии, сборка `case.json`, renderer и
PDF‑delivery flow.

## Смежные поддерживаемые LLM flows

Screening – отдельный вход до основного конвейера. Он читает
`screening/SCREENING_1.0.md` и кадры без обязательного intake, пишет
`screening.json`, затем выполняются `CHECK_SCREENING.py` и
`build_screening.py`.

Translation запускается только при явно запрошенной английской версии.
`i18n/TRANSLATE_2.0.md` преобразует `reasoning.json` в `reasoning_en.json`
с обязательным `i18n/glossary.yaml`; `screening/TRANSLATE_SCREENING.md`
делает аналогичное для screening. Числа и структура не меняются, проверки
выполняют `i18n/CHECK_EN.py` и `screening/CHECK_EN_SCREENING.py`.

P0.4 программно поддерживает только extraction и reasoning. Screening и
translation не получают отдельные adapters и не встраиваются ради общей
абстракции. Их можно добавить следующими stage definitions поверх того же
executor после формализации их application‑owned schemas.
