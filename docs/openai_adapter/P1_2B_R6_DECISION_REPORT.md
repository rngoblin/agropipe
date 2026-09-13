# P1.2B-R6 — remediation decision report

Дата: 2026-09-13
Точный candidate SHA: `41e46b58ac00029a7c62196349e734c8b9fb185b`
Исторический R5 run: `sol-live-20260913-110940-r5`
Live OpenAI calls в этой работе: **0**

## 1. RESULT

**READY_FOR_AUTHORIZED_REEVALUATION**

Подтверждённый machine blocker R5 `ext-conflicting-dates:executor` закрыт на
уровне extraction contract. Descriptive strings больше не проходят structural
validation как observation references. Semantic membership validation сохранён
и усилен проверками уникальности ID и запретом self-tension. Полный regression:
665 passed, 0 failed. Candidate точный, локально чистый, не отправлен и не
развёрнут.

Исторический результат R5 остаётся **BLOCKED**. Этот отчёт не переписывает R5 и
не является новой live acceptance evaluation.

## 2. ROOT CAUSE

Точный путь был таким:

`OpenAI provider schema → ExtractionV2 Pydantic schema → Observation.id /
RawTension.a,b → CHECK_EXTRACTION semantic membership check`.

До исправления `Observation.id`, `RawTension.a` и `RawTension.b` независимо
имели тип `pydantic.StrictStr`. Поэтому сгенерированная JSON Schema задавала для
каждого из них только `type: string`. Strict Structured Outputs строго выполнил
именно этот контракт: строки «крылатые объекты в верхней части полога» и
«неровные следы выедания листьев» были допустимыми структурными значениями.

Semantic validator затем строил множество `ids` из `observations[].id` и для
каждого `raw_tensions[].a/b` проверял membership. Обе descriptive strings
отсутствовали в множестве `obs_01`…`obs_04`, поэтому output был корректно
отвергнут. Ошибка находилась в структурной типизации reference fields, а не в
semantic validator.

## 3. OLD CONTRACT

| Поле | Старый Pydantic type | Старое JSON Schema ограничение | Последствие |
|---|---|---|---|
| `Observation.id` | `StrictStr` | `type: string` | произвольная строка |
| `Frame.contains[]` | `StrictStr` | `type: string` | произвольная строка |
| `RawTension.a` | `StrictStr` | `type: string` | произвольная строка |
| `RawTension.b` | `StrictStr` | `type: string` | произвольная строка |

Общий reference vocabulary отсутствовал. Strict mode не выводит отношения между
полями из prompt или семантики приложения; он ограничивает ответ только реально
сгенерированной JSON Schema.

## 4. NEW OBSERVATION REFERENCE CONTRACT

Введён единый именованный `ObservationRef` на базе `TypeAliasType` и `Literal`.
Его закрытый vocabulary содержит 99 значений: `obs_01`…`obs_99`. Один и тот же
`$defs/ObservationRef` используется для:

- `Observation.id`;
- каждого элемента `Frame.contains`;
- `RawTension.a`;
- `RawTension.b`.

Pydantic и provider JSON Schema теперь выражают общий ограниченный vocabulary
непосредственно. Значение вроде «поврежденный лист» не входит в enum и получает
structural FAIL. Никакого fuzzy, substring или semantic matching, model repair
pass и второго provider call не добавлено.

## 5. STRUCTURAL VS SEMANTIC ENFORCEMENT

Structural layer проверяет, что значение принадлежит `obs_01`…`obs_99`.
Semantic layer независимо проверяет текущий output:

- каждый `RawTension.a/b` существует в `observations[].id`;
- каждый `Frame.contains[]` существует в `observations[].id`;
- observation IDs уникальны;
- `RawTension.a` и `RawTension.b` различны;
- порядок элементов `observations` не меняет смысл ID-ссылок.

Поэтому синтаксически допустимый `obs_09` проходит schema, но fail closed, если
такого observation нет. Self-tension запрещён: отношение tension должно
соединять два разных наблюдения, а ссылка объекта на самого себя не выражает
конфликт между observations.

## 6. CROSS-REFERENCE AUDIT

| Категория | Поля | Решение |
|---|---|---|
| Уже constrained | `Frame.slot`, `Observation.frames[]` | общий `ImageSlot`; reverse link проверяется semantic validator |
| Реальный аналогичный gap | `Observation.id`, `Frame.contains[]`, `RawTension.a/b` | переведены на общий `ObservationRef`; membership остаётся semantic |
| Динамическая ссылка | `Frame.file` | остаётся строкой, потому что vocabulary задаёт media manifest конкретного request; существование и provenance уже проверяются semantic/media binding |
| Только syntactic без semantic проверки после fix | нет | все object cross-references имеют нужную membership/reverse проверку |

Других extraction fields, семантически ссылающихся на observation по ID, не
обнаружено. Scope не расширялся на описательные agronomic fields.

## 7. R5 OFFLINE REPLAY

Все десять сохранённых R5 provider responses replayed archive-only через
`evals.saved_run_replay`. Provider calls: **0**. Все десять response byte streams
совпали с источником; provenance changed: **false**; source archive immutable:
**true**.

| Результат | Количество |
|---|---:|
| Ранее valid outputs без деградации | 9/9 |
| Structural PASS среди ранее valid | 9/9 |
| Semantic PASS среди ранее valid | 9/9 |
| `ext-conflicting-dates` по новому contract | structural FAIL, semantic not run |

Точный failing raw output имеет SHA-256
`0d3ba0cf8dd60ec57db9aa98da6eb4227ab95fe4471fae37553b202bd4d1913c`.
Он воспроизводит старые две membership errors при отдельной legacy-проверке
`StrictStr`, а новый contract детерминированно отвергает его структурно. Raw R5
artifact не изменялся. Evidence bundle по-прежнему имеет SHA-256
`cda099d871ca4c2a37667b98a6167b69b17f275ac1d364de88222b70d5a4bdee`.

Машиночитаемое evidence:
`docs/openai_adapter/evidence/P1_2B_R5_CONTRACT_OFFLINE_REPLAY.json`, SHA-256
`a560cca5ba31fb6d68ffe011444e25495f5cd26c4dddf92bdd877d88ccc824f8`.

## 8. TESTS

Добавлены герметичные тесты для valid references, descriptive tension ref,
descriptive `Frame.contains`, valid-shaped unknown ID, self-reference,
duplicate IDs, изменения порядка observations, единого provider schema `$ref` и
точного archived R5 failure.

Targeted command:

```text
.venv/bin/python -m pytest -q tests/test_p1_2b_r5_observation_refs.py tests/test_artifact_contracts.py tests/test_p1_2b_r2.py tests/test_openai_provider.py
```

Результат: **101 passed, 0 failed in 1.55 s**.

Prompt не менялся: противоречия с schema нет, существующий текст уже использует
observation IDs. SHA-256 `extraction/EXTRACTION_2.0.md` остался
`2ead65fddc46fd92787cb03e51ccb129357b9e7cb7b982e3057dc32a69f1c546`.

## 9. REGRESSION

Точная команда:

```text
./scripts/test.sh all -q
```

Итог: **665 passed, 0 failed in 47.77 s**. Есть одно известное предупреждение
Starlette `TestClient` deprecation. Для локальных mTLS/HTTP integration tests был
разрешён только loopback socket runtime. External provider calls: **0**.

## 10. GIT / RELEASE STATE

| Свойство | Значение |
|---|---|
| branch | `main` |
| exact candidate | `41e46b58ac00029a7c62196349e734c8b9fb185b` |
| candidate vs `origin/main` | behind 0, ahead 7 |
| candidate working tree | clean |
| push | не выполнялся |
| deploy | не выполнялся |
| OpenAI evaluation | не выполнялась |

Production A/B остаётся на ранее зафиксированном SHA
`e2c1255724ba78af832d8f4c456df5bacba60096`, production B provider остаётся
Mock. Последующий docs-only commit может сделать локальный HEAD новее candidate;
для reevaluation использовать именно указанный exact candidate SHA.

## 11. OPEN RISKS

- Новый contract ещё не проверен live provider response; повторяемость поведения
  модели можно установить только отдельно разрешённой reevaluation.
- `ObservationRef` намеренно ограничивает output 99 observation IDs; увеличение
  этого лимита потребует явного изменения versioned contract и тестов.
- Qualified agronomic review пяти reasoning outputs и weak-photo confidence 0.98
  остаются HUMAN_PENDING и по-прежнему нужны для полной P1.2B acceptance.
- Direct-B evaluation не доказывает full physical provider E2E или production
  tail-latency SLO; production switch не разрешён.

Эти риски не оставляют contract ambiguity и не нарушают готовность exact
candidate к отдельно разрешённой финальной acceptance reevaluation.

## 12. NEXT ACTION

REQUEST OWNER AUTHORIZATION FOR ONE FINAL P1.2B AUTOMATIC LIVE ACCEPTANCE RUN

