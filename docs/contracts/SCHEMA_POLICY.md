# Политика структурных контрактов

## Имена и версии

Идентификатор application-owned artifact имеет форму
`agro.<artifact>/v<major>.<minor>` и хранится в root field `schema`.

Текущие идентификаторы:

* `agro.extraction/v2.0`;
* `agro.geo/v1.0`;
* `agro.survey_timing/v1.0`;
* `agro.weather/v1.0`;
* `agro.cropcalc/v1.0`;
* `agro.vegetation/v1.0`;
* `agro.score/v1.0`;
* `agro.reasoning/v2.0`;
* `agro.outbound/v1.0`;
* `agro.outcome/v1.0`.

Final `case.json` сохраняет исторический `meta.version: 0.1` и authoritative
model `template.case_schema.Case`. P0.3 не переименовывает этот контракт.

Major меняется при несовместимом изменении required fields, типов или
семантики существующего field. Minor предназначен для заранее совместимого
расширения, но текущий loader всё равно принимает только явно реализованный
полный version ID. Поддержка новой minor version требует изменения model и
тестов, она не включается автоматически.

## Поведение version boundary

Version проверяется до Pydantic structural validation. Явно указанный
unknown или unsupported version всегда даёт `UnsupportedArtifactVersion` с
именем artifact, фактическим и поддерживаемым ID. Consumer не пытается
угадать форму по ключам и не продолжает domain processing.

Отсутствующий version является structural error, кроме трёх evidence-based
legacy adapters ниже. Новый producer обязан всегда сериализовать version.

## Strictness

Все модели из `artifact_contracts.py` используют `extra="forbid"`.
Неизвестное поле не отбрасывается молча. Добавление поля требует осознанного
изменения schema version или документированного compatible extension.

Critical scalar fields используют strict types: строка `"true"` не становится
boolean, object не становится list, boolean не становится integer. Nullable
объявляется только через явный `| None`. Optional означает, что ключ может
отсутствовать; nullable означает, что присутствующий ключ может иметь JSON
`null`. Эти состояния не считаются взаимозаменяемыми автоматически.

Разрешённые compatibility fields перечисляются как именованные model fields и
поэтому не открывают произвольные extra values. Пример: deprecated
`extraction.media_meta` принимается только в известной исторической форме.

## Жизненный цикл artifact

1. Producer формирует JSON object и записывает текущий version ID.
2. Loader разбирает bytes как JSON и требует object на root.
3. Version boundary проверяет supported ID.
4. Pydantic model проверяет required, optional, null, extra и nested types.
5. Существующий semantic checker проверяет domain invariants.
6. Только после двух уровней validation artifact считается accepted и может
   использоваться downstream consumer.
7. Final case снова проверяется authoritative `Case` model до записи и до
   render.

Структурная ошибка содержит путь до field. Она не должна проявляться как
`KeyError`, traceback из arithmetic или частично построенный report.

## Pydantic и semantic checkers

Pydantic отвечает за форму, version, типы и локальные conditional relations:

* наличие nested fields;
* list against object;
* numeric bounds probability и score;
* SurveyTiming consistency;
* coordinate envelope;
* weather completeness envelope;
* unambiguous outbound claimed date.

Existing semantic checkers остаются источником domain rules:

* `extraction/CHECK_EXTRACTION.py` проверяет vocabulary, refs, evidence flags,
  vacuous input и запрещённые inference patterns;
* `CHECK_CROPCALC.py` проверяет prerequisites, date alignment, climate
  provenance и воспроизводимость harvest window;
* `reasoning/CHECK_REASONING.py` проверяет сумму и порядок probabilities,
  evidence coverage, safety limitations, class C, cropcalc transfer и
  applicability;
* `CHECK_outbound.py` проверяет privacy whitelist, redaction и EXIF removal;
* `template.case_schema.Case` остаётся final render contract.

Pydantic не заменяет эти проверки и не переносит в schema agronomic formulas.

## Compatibility policy

Compatibility допускается только по фактическим artifacts и не применяется к
явно неизвестной версии.

Три missing-version adapters:

* старые `score.json` fixtures и десять real score artifacts не имеют root
  `schema`; loader рассматривает их как `agro.score/v1.0` только в памяти;
* десять real `geo.json` созданы до P0.2 без root `schema` и
  `timing_schema`; loader добавляет оба текущих ID только в памяти;
* historical `outcome.json` мог быть создан до version field; loader допускает
  missing root ID при соответствии существующей Outcome shape.

Ни один adapter не переписывает файл. Если `schema` или `timing_schema`
присутствует с другим значением, validation fails closed.

Known shape incompatibilities не маскируются:

* `template/case_sample.json` не соответствует authoritative final Case:
  отсутствует required `not_damage`, присутствует obsolete extra `checks`;
* `cases/kurgan_sunflower/extraction.json` содержит non-ISO sowing date;
* два synthetic extraction artifacts имеют `followup_question: null`;
* `cases/test_02/extraction.json` имеет `event_type: null`;
* historical reasoning может иметь nullable `harvest_readiness.basis`, когда
  harvest target отсутствует; current conditional model принимает это состояние.

Эти files не меняются в P0.3. Они фиксируются как legacy incompatibility и
должны исправляться отдельной migration или regeneration задачей, а не
расширением current contract.

## Outbound date semantics

Outbound schema не содержит ambiguous `date_survey`. Поля:

* `date_survey_claimed` получает строку `съёмка` из `intake.md`;
* `date_survey_source` имеет значение `intake` при наличии claimed date.
* `date_survey_resolved` и `date_survey_resolved_source` получают canonical
  timing из validated `geo.json`, если файл уже существует;
* `date_survey_mismatch` явно переносит mismatch state.

Если `geo.json` ещё не создан, resolved fields имеют `null`, а mismatch равен
`false`. P0.3 не реализует transport и не меняет dashboard UI, который
по-прежнему может показывать raw intake date.

## Изменение контракта

Любое изменение требует одновременно:

* model update;
* positive fixture или producer test;
* negative test для новой boundary;
* обновление `ARTIFACT_SCHEMAS.md`;
* проверку existing semantic checker;
* полный `./scripts/test.sh`.

Migration framework, schema registry service, database и transport в эту
политику не входят.
