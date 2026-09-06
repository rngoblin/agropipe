# Карта LLM stages

## Extraction

* Prompt – `extraction.v2`, файл `extraction/EXTRACTION_2.0.md`.
* Input order – `intake.md`, затем `voice.txt` при наличии.
* Media – все JPG, JPEG, PNG и WebP: `paper`, `field`, `row`, `plant`,
  `close`, `back`, `split`, `ruler`, `frame`, затем остальные имена
  лексикографически.
* Output schema – `agro.extraction/v2.0`, модель `ExtractionV2`.
* Semantic checker – `extraction/CHECK_EXTRACTION.py`.
* Accepted artifact – `extraction.json`.

## Reasoning

* Prompt – `reasoning.v2`, файл `reasoning/REASONING_2.0.md`.
* Input order – `extraction.json`, `score.json`, `cropcalc.json`, затем
  refbook поддерживаемой культуры при наличии.
* Media – нет.
* Output schema – `agro.reasoning/v2.0`, модель `ReasoningV2`.
* Semantic checker – `reasoning/CHECK_REASONING.py` с exact score,
  extraction и cropcalc snapshots.
* Accepted artifact – `reasoning.json`.

## Input builders

Extraction builder не читает geo, weather, score, cropcalc, reasoning или
refbook. Он не сокращает изображения и не меняет bytes. Отсутствие intake,
photos directory или поддерживаемого изображения блокирует request
construction.

Reasoning builder сначала structural‑валидирует extraction, score и cropcalc.
Культура определяется существующей функцией `CROPCALC.crop_family`, а имя
refbook – существующей картой `CROPCALC.REFBOOK_FILES`. Фото этому stage не
попадают.

## Prompt identity

Registry хранит stable ID, version, repository path и expected schema. При
каждом request prompt читается как bytes и получает SHA‑256. Hash включается
в request, exact attempt snapshot, result provenance и общий input manifest
hash. Изменившийся prompt не может тихо исполнить уже созданный request.

## Scope P0.4

Screening и translation остаются описанными ручными flows. Добавлять их как
формальные stages можно после появления versioned application‑owned output
schemas и contract tests. Mega‑agent framework, tools, memory, planning и
multi‑stage autonomy не создаются.
