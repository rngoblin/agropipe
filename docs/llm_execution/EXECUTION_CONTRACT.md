# LLM execution contract

## Назначение

P0.4 вводит внутреннюю границу между domain pipeline и будущими LLM
providers. Все persistent objects принадлежат приложению, сериализуются в
JSON и не содержат SDK‑типов. Текущая реализация выполняется полностью без
сети через `MockLLMProvider`.

## Основные объекты

### `LLMRequest` – `agro.llm.request/v1.0`

Immutable snapshot одного запроса содержит:

* `request_id`, `case_id`, content‑addressed `case_revision`;
* stage и `attempt_number`;
* prompt ID, version, repository path и SHA‑256;
* ordered input artifact manifest;
* ordered media manifest с position, MIME, size, hash и revision;
* общий `input_manifest_hash`, включающий prompt hash;
* ожидаемый P0.3 output schema;
* provider‑neutral generation requirements;
* timezone‑aware creation timestamp.

`revision` каждого файла на filesystem‑этапе равна его content hash. Это
минимальная безопасная revision model до появления канонической state machine
или БД. Request не хранит provider SDK object и остаётся пригодным для
будущего транспортного envelope, но сам сетевой protocol в P0.4 отсутствует.

### `LLMAttempt` – `agro.llm.attempt/v1.0`

Каждый фактический вызов получает новый `attempt_id` и отдельную immutable
папку. Attempt сохраняет status, provider, model, начало, завершение, latency,
нормализованный usage, failure category, ссылку на сохранённый provider
response, ссылку на output и оба результата validation. Nested provenance
дублирует prompt ID, version и hash, input manifest hash, case revision и
ссылку на exact attempt request snapshot.

Response-bearing attempt также связывает exact parsed
`raw_structured_output.json`. Reasoning attempt связывает отдельные
`normalized_output.json` и `normalization.json`; raw provider order никогда не
перезаписывается.

### `LLMResult` – `agro.llm.result/v1.0`

Result связывает request и attempt, сообщает status и ожидаемый output schema.
Validated structured output и его hash присутствуют только при `success`.
Provenance всегда содержит provider, model, prompt identity, prompt hash,
input manifest hash, case revision, attempt number и completion time.
`output_artifact_reference` указывает на immutable `validated_output.json`,
а `accepted_artifact_reference` – на активный рабочий artifact кейса. Отдельные
references на raw structured output, normalized output и transformation
provenance сохраняются и при последующем semantic failure.

### `HumanCorrection` – `agro.llm.human_correction/v1.0`

Correction ссылается на точные machine request и attempt, actor, время,
причину, исходный и исправленный hashes. До переключения активного artifact
сохраняются отдельные machine source и corrected output. Исправление не
выдаётся за первоначальный ответ модели.

## Статусы

* `pending` – request создан, вызов ещё не начат.
* `running` – attempt выполняется.
* `success` – обе проверки пройдены, artifact опубликован.
* `timeout` – provider не завершил вызов в срок.
* `rate_limited` – provider ограничил частоту или квоту.
* `provider_error` – transport или provider завершился ошибкой.
* `invalid_output` – JSON, structural schema или semantic rules не прошли.
* `refusal` – provider явно отказался выполнять запрос.
* `truncated` – provider сообщил об обрезанном output.
* `cancelled` – executor остановил публикацию, например из‑за stale
  revision или существующего artifact.

Failure category различает `invalid_json`, `structural_validation`,
`normalization`, `semantic_validation`, `stale_case_revision`, `artifact_conflict`, timeout,
rate limit, refusal, truncation и generic provider failure.

## Execution flow

`case revision → LLMRequest → один provider → ProviderResponse → JSON parse → raw structured evidence → P0.3 structural validation → deterministic normalization → normalization evidence → semantic checker → LLMResult → accepted artifact`

Последовательность fail‑closed:

1. Executor проверяет hashes и гидратирует ровно manifest request.
2. Один выбранный provider возвращает normalized `ProviderResponse`.
3. Provider text разбирается как JSON object.
4. Parsed object сохраняется отдельно, затем `ExtractionV2` или `ReasoningV2`
   проверяет shape, types и schema ID.
   В extraction единый `ObservationRef` ограничивает `Observation.id`,
   `Frame.contains` и `RawTension.a/b` закрытым словарём `obs_01`…`obs_99`.
   Descriptive text в этих reference fields является structural failure.
   Следующий semantic checker независимо проверяет существование каждого ID в
   текущем `observations`, уникальность observation IDs и запрещает tension с
   самим собой. Порядок массива `observations` на смысл ID-ссылок не влияет.
5. Для reasoning stable normalization сортирует `objects[].versions` по `p`
   убыванию. Equal probabilities сохраняют provider order. Row count, full row
   hashes и все non-order fields должны остаться идентичными, иначе fail closed.
6. Raw/canonical hashes и before/after ordering сохраняются в
   `normalization.json` до semantic checker.
7. Только после normalization запускается существующий domain checker.
8. Перед публикацией manifest пересчитывается повторно.
9. Validated canonical output сохраняется в immutable attempt history.
10. Рабочий `extraction.json` или `reasoning.json` создаётся только если его
   ещё нет. Существующий artifact не перезаписывается молча.

Invalid, stale и conflicting output остаётся в диагностической истории, но
не становится accepted artifact.

## Filesystem layout

```text
<case>/
  llm_attempts/
    <request_id>/
      request.json
      attempts/
        0001_<attempt_id>/
          request.json
          attempt_started.json
          provider_response.json
          raw_structured_output.json
          normalized_output.json        # reasoning only
          normalization.json            # reasoning only
          validated_output.json
          result.json
          attempt.json
    corrections/
      <stage>/
        <correction_id>/
          machine_source.json
          corrected_output.json
          correction.json
```

`attempt_started.json` фиксирует running до вызова provider и остаётся при
аварийном завершении процесса. `raw_structured_output.json` появляется после
JSON parse, normalization artifacts — после structural pass, а
`validated_output.json` — только после semantic pass. Каждая запись использует
exclusive create. Retry не обновляет старый attempt.

## Retry semantics

`RetryPolicy` ограничен от одной до пяти попыток. По умолчанию одна попытка.
Автоматически retryable только `timeout`, `rate_limited` и
`provider_error`. Invalid output, semantic rejection, refusal, truncation,
cancelled и success не повторяются автоматически. Расширить retry set можно
только явной policy для конкретного запуска.

Executor принимает ровно один provider. Переключения на другой provider и
silent fallback нет. Каждая retry‑попытка получает новый `attempt_id`, но
сохраняет общий `request_id`, case revision и prompt hash.

## Human correction semantics

Correction проходит те же structural и semantic validators. Перед
публикацией проверяется, что активный artifact всё ещё совпадает с hash
machine result. Затем создаётся новая correction revision и только после
этого обновляется активный файл. Machine attempt, response и validated output
не удаляются и не изменяются.

UI, роли пользователей и approval workflow в P0.4 не реализуются.

## CLI

Позиционная форма не смешивает stage options с provider configuration:

```text
.venv/bin/python -m llm_execution extraction <case-path-or-id> mock success 1
.venv/bin/python -m llm_execution reasoning <case-path-or-id> mock success 1
```

Последние три значения – provider, mock scenario и maximum attempts. Они
опциональны, defaults: `mock`, `success`, `1`. Failure возвращает ненулевой
exit code. CLI не заменяет RUNBOOK и не запускает geo, weather, SCORE,
CROPCALC, build или render.
