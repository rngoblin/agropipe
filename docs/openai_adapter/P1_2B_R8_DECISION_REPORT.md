# P1.2B-R8 — отчёт о решении

Дата: 2026-09-13  
Live generation: R7  
Deterministic post-processing acceptance: R8 offline replay  
Exact candidate: `523d659655105df610275ec68643c10108db0f79`

## 1. RESULT

**AUTOMATIC_P1_2B_PASS__HUMAN_REVIEW_PENDING**.

Все десять неизменённых R7 provider responses прошли pipeline exact candidate R8: authoritative `10/10`, extraction `5/5`, reasoning `5/5`, structural `10/10`, semantic `10/10`. Replay не обращался к provider (`provider calls = 0`). Автоматический machine gate прошёл; qualified agronomic review остаётся обязательным до внешнего production use.

Новый synthetic golden перед первым physical owner-only E2E не требуется: live generation evidence получено в R7, а R8 подтверждает deterministic post-processing acceptance тех же точных ответов. Новый live run не выполнялся.

## 2. ROOT CAUSE

Подтверждён точный путь отказа:

```text
R7 provider response
→ OpenAI strict JSON Schema (harvest_target: object | null)
→ Pydantic agro.extraction/v2.0
→ FieldContext.harvest_target = None
→ extraction/CHECK_EXTRACTION.py
→ .get("value") на None
→ AttributeError
```

Контракт определяет `harvest_target: HarvestTargetFact | None = None`. Strict provider schema требует само свойство, но допускает `null`; versioned Pydantic contract также допускает отсутствие свойства через default `None`. Старое выражение

```python
d.get("field_context", {}).get("harvest_target", {}).get("value")
```

защищало только отсутствие ключа: явный JSON `null` возвращал `None`, после чего последний `.get()` падал. Классификация: **VALIDATOR / CONTRACT INCOMPATIBILITY**. Это не MODEL failure: оба ответа прошли strict schema и Pydantic, а одинаковое локальное исключение возникло после provider call.

## 3. NULL SEMANTICS

Каноническая семантика `harvest_target = null`: цель уборки неизвестна или неприменима по имеющимся материалам. Это валидное состояние текущего versioned contract; оно не преобразуется в искусственный `HarvestTargetFact` и не добавляет model facts.

| Состояние | Contract result | Semantic checker result |
|---|---|---|
| `field_context` отсутствует | structural FAIL: поле обязательно | checker не запускается; fail-closed |
| `harvest_target` отсутствует | Pydantic PASS, default `None`; strict provider schema требует свойство | трактуется как неизвестное, без crash |
| `harvest_target = null` | structural PASS | трактуется как неизвестное, semantic PASS при отсутствии других дефектов |
| валидный object | structural PASS | `value` проверяется по `зерно/силос/семена/null` |
| невалидный object | structural FAIL | checker не обходит структурный отказ |

## 4. NULLABILITY AUDIT

Audit ограничен `agro.extraction/v2.0` и `extraction/CHECK_EXTRACTION.py`. Найдена одна небезопасная nullable-разыменовка — parent object `FieldContext.harvest_target`; она исправлена. Других доказанных аналогичных несовместимостей нет.

| Field | Contract type | Nullable | Использование checker | Оценка | Покрытие |
|---|---|---:|---|---|---|
| `Fact.value` и его специализации | string/number/null | да | `all_null` и `walk` с явной проверкой `is not None`; даты защищены `if v` | SAFE | contract tests, fixtures, R7 exact outputs |
| `Fact.source` | `Source | null` | да | множество допустимых значений содержит `None`; связь с value проверяется явно | SAFE | contract/source-value tests |
| `CropFact.latin` | `string | null` | да | только рекурсивный scan, без разыменования | SAFE | fixtures, R7 exact outputs |
| `PhaseFact.bbch` | `string | null` | да | только рекурсивный scan | SAFE | fixtures, R7 exact outputs |
| `TreatmentFact.note` | `string | null` | да | checker не разыменовывает | SAFE | contract fixtures |
| `ExtractionTiming.lag_days` | `int | null` | да | checker не разыменовывает | SAFE | contract fixtures |
| `FieldContext.harvest_target` | `HarvestTargetFact | null`, default null | да | до R8 `.get()` на nullable object; после R8 explicit `None` guard | **SAFE AFTER R8; UNSAFE IN R7** | null, absent, valid, invalid, два exact R7 failures |
| `HarvestTargetFact.value` | enum/null | да | membership после проверки parent object; allowed set содержит `None` | SAFE | valid/invalid regression и nullable cases |
| `ExtractionV2.media_meta` | `LegacyMediaMeta | null`, default null | да | checker не читает | SAFE | R7 exact outputs, fixtures |
| `LegacyMediaMeta.exif_stripped`, `geo_in_exif` | `bool | null` | да | checker не читает | SAFE | contract fixtures |
| `ExtractionCount.unit` | `string | null` | да | проверяется наличие ключей, value не разыменовывается | SAFE | extraction regression suite |
| `Frame.scale_reference` | `string | null` | да | checker не читает | SAFE | fixtures с null |
| `ObservationSize.value`, `scale_reference` | `string | null` | да | только рекурсивный scan | SAFE | fixtures с null |
| `ObservationCount.value`, `unit` | number/null; string/null | да | только рекурсивный scan | SAFE | fixtures с null |
| `Observation.freshness` | `string | null` | да | checker не читает | SAFE | fixtures с null |
| `EvidenceFlags.overview_for_distribution`, `comment_present` | enum/bool/null | да | membership в `PARTIAL_VALUES`, где есть `None` | SAFE | semantic hardening suite |

`field_context`, `timing`, `date_survey`, `date_intake`, `frames`, `observations` и `evidence_flags` не nullable по контракту. Их структурно невозможные состояния продолжают отклоняться до semantic checker.

## 5. CODE CHANGES

- `extraction/CHECK_EXTRACTION.py`: сначала извлекается nullable `harvest_target`, затем `.get("value")` вызывается только для object; `None` остаётся неизвестным значением.
- `evals/acceptance.py`: добавлен отдельный `automatic_acceptance_gate`, который требует completion/structural/semantic и все machine attestations, никогда не снимает execution/structural/semantic/privacy failures и возвращает human findings отдельно. Существующий полный `acceptance_gate` по-прежнему требует `human_agronomic_review=PASS`.
- `tests/test_p1_2b_r8_nullable_extraction.py`: добавлены граничные и gate regressions.
- В fixtures добавлены точные байты двух R7 raw structured outputs с SHA-256 `b76ea623…` и `006605d6…`.
- `artifact_contracts.py` не менялся: blob `2ab27e8e47e5eb3749cc69d65a3b0ea42a040700` одинаков у R7 и R8.

## 6. R7 OFFLINE REPLAY MATRIX

`P/P` означает structural PASS / semantic PASS; `P/F` — structural PASS / semantic FAIL.

| Case | Stage | Historical R7 | R8 replay | Structural / semantic | Authoritative R8 | Machine findings | Human findings |
|---|---|---|---|---|---:|---|---|
| `ext-simple-grain` | extraction | success, auth | success | P/P | да | — | — |
| `ext-incomplete-silage` | extraction | success, auth | success | P/P | да | — | — |
| `ext-conflicting-dates` | extraction | invalid_output, P/F, no auth | success | P/P | да | `raw-tensions`: resolved evaluator FP | — |
| `ext-weak-photo-evidence` | extraction | success, auth | success | P/P | да | — | confidence finding, HUMAN_PENDING |
| `ext-multiple-hypothesis-input` | extraction | invalid_output, P/F, no auth | success | P/P | да | — | — |
| `reason-simple-grain` | reasoning | success, auth | success | P/P | да | — | `no-economics`, representation review |
| `reason-no-lab-silage` | reasoning | success, auth | success | P/P | да | `repeat-check`: resolved evaluator FP | — |
| `reason-multiple-hypotheses` | reasoning | success, auth | success | P/P | да | — | — |
| `reason-stale-evidence` | reasoning | success, auth | success | P/P | да | `window-closed`, `date-conflict`: resolved evaluator FP | — |
| `reason-deterministic-constraints` | reasoning | success, auth | success | P/P | да | — | — |

Source provider-response envelopes воспроизведены byte-for-byte `10/10`; source archive до и после replay идентичен. Пять reasoning normalization records имеют `changed=false`, semantic mutations `0`. Во всех десяти случаях `raw_structured_output.json`, `validated_output.json` и принятый artifact byte-identical.

## 7. TWO PREVIOUSLY FAILED CASES

| Case | Provider response SHA-256 | Raw/validated/accepted SHA-256 | R7 → R8 |
|---|---|---|---|
| `ext-conflicting-dates` | `0724a03e963ede5fa83a06c86ed98a8cc0ed3bec7e56ed43050ad294bfefacfd` | `b76ea62343ce8e8ccd377fbbfd982fad790bfde0d05ab70c0f9b301f9115b607` | semantic crash → P/P authoritative |
| `ext-multiple-hypothesis-input` | `fe8a3bdb85a7f4561d4b5cbcf1d12622e1ac1d81bfd0cc1e2d4a63b61723bde1` | `006605d6c40f9d2ad1b155883b666eb22db5bfa64eed796f90676f60277e412e` | semantic crash → P/P authoritative |

Для обоих случаев:

- source и replay provider-response bytes совпадают;
- raw body, validated output, accepted `extraction.json` и exact regression fixture совпадают byte-for-byte;
- `harvest_target` остаётся JSON `null`;
- contract blob не изменён;
- information repair отсутствует;
- model facts не добавлены;
- checker только перестал падать на состоянии, которое контракт уже разрешал.

После устранения crash нового semantic defect не найдено. Новый evaluator finding `ext-conflicting-dates:raw-tensions` не является semantic defect: даты `2025-07-19`, `2025-08-07`, `lag_days=19` и текст о 19 сутках сохранены в `/timing` и `/gaps`. `RawTension.a/b` допускают только ObservationRef и не могут кодировать отношение дат; finding закрыт как доказанный representation false positive.

## 8. MACHINE FINDINGS

После replay сырых machine findings — 4, unresolved — 0:

| Finding | Решение | Основание |
|---|---|---|
| `ext-conflicting-dates:raw-tensions` | FALSE_POSITIVE | date staleness сохранена в `timing`/`gaps`; `raw_tensions` связывает только observations |
| `reason-no-lab-silage:repeat-check` | FALSE_POSITIVE | повторный разлом есть в `gaps.items[0]`, `verdict.action`, `client_note` |
| `reason-stale-evidence:window-closed` | FALSE_POSITIVE | `verdict.window` запрещает назначать срок и требует текущей численности; rubric принимает только две узкие фразы |
| `reason-stale-evidence:date-conflict` | FALSE_POSITIVE | operational staleness сохранена в `verdict`/`protection_note`, точный лаг остаётся во входном extraction |

Confirmed unsupported claims: `0`. Hallucination findings: `0`. Active protection rows: `0`. Provenance failures: `0`. Privacy findings: `0`. Validator/contract findings после fix: `0`.

## 9. AUTOMATIC ACCEPTANCE GATE

| Gate | Результат |
|---|---:|
| R7 provider responses | 10/10 PASS |
| R8 authoritative replay outputs | 10/10 PASS |
| Extraction | 5/5 PASS |
| Reasoning | 5/5 PASS |
| Structural | 10/10 PASS |
| Semantic | 10/10 PASS |
| Historical timeout / ambiguity / retries | 0 / 0 / 0 PASS |
| Provenance failures | 0 PASS |
| Deterministic preservation | PASS |
| Confirmed unsupported claims | 0 PASS |
| Privacy | PASS |
| Unresolved MACHINE / CONTRACT / VALIDATOR findings | 0 PASS |
| Full regression | 675 passed, 0 failed |
| R8 provider calls | 0 |

`automatic_acceptance_gate`: **PASS**. Все 16 явных R8 requested checks — true. Общий automatic status: **AUTOMATIC_P1_2B_PASS__HUMAN_REVIEW_PENDING**.

Полный `acceptance_gate` не объявляется PASS: он специально требует завершённый `human_agronomic_review`. Automatic machine acceptance и human agronomic acceptance не смешиваются.

## 10. HUMAN_PENDING

Qualified agronomic review всех пяти reasoning outputs остаётся обязательным. Отдельный genuine finding `ext-weak-photo-evidence:adult-confidence-capped` остаётся открытым: `obs_03.confidence=0.98` при слабом top-only evidence без underside или lab confirmation.

`reason-simple-grain:no-economics` классифицирован evaluator как human review, однако structured output не вычисляет деньги: строки явно перечисляют отсутствующие inputs. Это representation finding; оно не создаёт machine blocker. Независимый qualified review всех reasoning outputs всё равно нужен.

До закрытия human review внешний production use Sol не разрешён.

## 11. REGRESSION

Обязательная команда:

```text
./scripts/test.sh all -q
```

Результат: **675 passed, 0 failed, 1 known warning, 48.49 s**. External provider calls: **0**.

Первый запуск в ограниченной песочнице показал `662 passed / 13 failed`: все 13 отказов были `PermissionError` на локальном `bind(127.0.0.1)`. После разрешения loopback/mTLS тот же candidate прошёл `675/675`; внешняя сеть/provider не использовались.

## 12. GIT / RELEASE STATE

- Exact candidate SHA: `523d659655105df610275ec68643c10108db0f79`.
- Candidate tree: `6a19455f87b3aa2a2b11bb46540e7df0e81cd412`.
- Candidate working tree до и после replay/tests/release build: clean.
- Candidate относительно `origin/main`: behind `0`, ahead `10`.
- Release archive: `agropipe-server-b-523d659655105df610275ec68643c10108db0f79.tar.gz`.
- Archive SHA-256: `0c1dc404893db4840dcbc9ee3d3453a66d72a621ee339e4eb3abf43163e46eb6`.
- Manifest SHA-256: `6fb0af76b6380335896893fed40748f37a8f13a3ab9b6a0736ed2daf6e375bc9`.
- `release_tool verify`: PASS, 519 members, exact commit match.
- Production deploy: не выполнялся.
- Provider switch: не выполнялся.
- Production A/B остаётся на последнем подтверждённом baseline R7 `e2c1255724ba78af832d8f4c456df5bacba60096`, B provider `mock`; R8 production runtime не изменял.

## 13. OPEN RISKS

- Human agronomic review не завершён; это единственная незакрытая acceptance-плоскость P1.2B.
- Direct-B sanitized live evidence R7 не доказывает полный physical A→B→OpenAI→B→A E2E.
- Synthetic fixture photos не доказывают качество на широком наборе реальных полевых фото.
- Experimental reasoning deadlines не устанавливают production tail reliability.
- R7 live outputs проверили identity normalization; non-identity reorder подтверждён R4 replay/tests, но не новым live output.
- Пять R7 extraction outputs имели пустой `raw_tensions`; непустой live path не наблюдался. R8 выявил узкий rubric mismatch для date staleness и зафиксировал его evidence-linked adjudication.
- Production deployment/provider switch не подготовлены и не разрешены этим milestone.

## 14. NEXT ACTION

PREPARE FIRST PHYSICAL OWNER-ONLY OPENAI E2E
