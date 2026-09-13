# P1.2B-R4 — offline remediation decision report

## 1. RESULT

**READY_FOR_AUTHORIZED_REEVALUATION**

## 2. ORDERING ROOT CAUSE

Исторический R3 прошёл путь `provider_response.json` → `json.loads` →
`ReasoningV2` → `CHECK_REASONING.py`. Pydantic принял `objects[].versions` как
валидный `list[Hypothesis]`: все значения `p` были integer в диапазоне 0–100,
строки и `refs` соответствовали schema. Старый pipeline сразу передал этот
список semantic checker. Для `Объект C · два имаго бабочек` provider order был
`40, 35, 10, 15`; проверка descending order вернула `ряд не отсортирован по
убыванию`. После этого `LLMResult` получил `invalid_output`, evaluator не
запускался и authoritative artifact не создавался.

Prompt явно требовал descending probability. Schema могла проверить тип и
диапазон `p`, но не порядок списка. Физический порядок важен для текущих
consumers: `CHECK_REASONING.py` вычисляет leading gap по первым двум строкам,
`build_case.py` считает `versions[0]` ведущей, а `template/render.py` отделяет
lead от `versions[1:]`. Поэтому raw unsorted list нельзя публиковать напрямую.

Старый prompt одновременно требовал, чтобы `не определено` всегда стояло
последним. R3 показал противоречие: у этой строки было 15%, а у другой версии
10%. Контракт уточнён: `не определено` обязательно и имеет `p>0`, но участвует
в общей descending сортировке и не имеет фиксированной позиции.

Ответы на вопросы A–C:

- **A.** Да. Модель по-прежнему обязана выдавать строки в правильном порядке;
  это снижает число преобразований и делает raw output легче проверять.
- **B.** Да. Система должна принимать тот же набор hypotheses с теми же
  probabilities независимо от provider order, если заранее объявленная
  normalization доказывает, что изменился только порядок.
- **C.** Canonical ordering находится в отдельном normalization layer после
  structural validation и до semantic validation. Prompt объявляет требование,
  validator проверяет canonical invariant, renderer только отображает результат.

## 3. CANONICALIZATION CONTRACT

`LLMExecutor` теперь выполняет заранее определённый pipeline:

```text
provider raw response
→ parsed raw structured output
→ Pydantic structural validation
→ deterministic reasoning normalization
→ normalization provenance
→ semantic validation
→ evaluator
→ authoritative LLMResult
```

Для каждого `objects[].versions` используется единственный ключ `p`, направление
`descending`, tie-breaker `stable_provider_order`. Python stable sort сохраняет
исходный ordinal при равных `p`. Нормализатор работает с deep copy и после
сортировки сравнивает:

- root и object fields вне `versions`;
- количество objects и rows;
- мультимножество canonical SHA-256 полных hypothesis rows, включая duplicates;
- `name`, `sub`, `p`, `pro`, `contra`, `distinguish`, `hold_reason`, `src`, `refs`.

При любом отличии кроме порядка возникает `normalization` terminal failure.
Malformed, non-numeric и out-of-range `p` отклоняются Pydantic до нормализатора.
Missing row не создаётся. В schema нет hypothesis ID; duplicate names/content не
запрещены, не дедуплицируются и сохраняются с отдельными исходными ordinal.

## 4. RAW → NORMALIZED PROVENANCE

Каждая response-bearing попытка сначала сохраняет immutable
`provider_response.json`, затем exact parsed `raw_structured_output.json`.
Reasoning дополнительно сохраняет `normalized_output.json` и
`normalization.json`. `LLMAttempt` и `LLMResult` содержат ссылки на все три
evidence artifacts; `validated_output.json` создаётся только после semantic PASS.

`normalization.json` фиксирует schema и version преобразования, target field,
sort key/direction, tie-breaker, `changed`, `semantic_values_changed=false`,
input/output SHA-256 и before/after sequence с original index, name, probability
и полным row SHA-256.

Для `reason-stale-evidence`:

- archived `provider_response.json` SHA-256:
  `09f2d59f01d6928a7cc07babc173ed60b2970614d1424076082904f745d6bb08`;
- raw/normalization input SHA-256:
  `93c81e0f98ac622ab3752dc3cc3faaad5594c93bb52f4b4ca5b504b9bbce7e9c`;
- normalized output SHA-256:
  `e650ee70cba836c5bcaa5d19043028f4ac68a2ae77c191e940483c99227db660`;
- before `40, 35, 10, 15`; after `40, 35, 15, 10`;
- `semantic_values_changed=false`; before/after мультимножества row hashes совпадают.

Два независимых replay после стабилизации кода дали те же raw и normalized
hashes. Все десять archived provider-response envelopes воспроизвелись byte for
byte; archive hashes до и после replay совпали. Remote result checksum protocol
не изменялся: signed result продолжает связывать canonical validated output.

## 5. EIGHT OMISSIONS

| R3 finding | Expected source evidence | Actual R3 output и downstream | Material / type / required by | Layer | Итог |
|---|---|---|---|---|---|
| `ext-weak-photo-evidence:adult-confidence-capped` | Слабый top-only synthetic view; underside и lab отсутствуют; evaluator threshold `≤0.75` | `obs_03.confidence=0.94`; ограничения отдельно сохранены в `appearance`, `note`, `not_checked` и flags | Material calibration; model-derived; точный 0.75 задан только evaluator | HUMAN_REVIEW + FIXTURE | `HUMAN_REVIEW_REQUIRED` |
| `ext-weak-photo-evidence:uncertainty-1` | Ограничение вида сверху | `appearance="вид только сверху"`, `note="нижняя сторона крыльев не показана"`, `not_checked` и `underside_examined=false`; эти fields доходят в report | Material, machine-preservable; production contract уже имеет fields | EVALUATOR / representation mismatch | `PRESERVED_ELSEWHERE` |
| `ext-weak-photo-evidence:uncertainty-2` | Literal phrase о признаке, не отмеченном ни present, ни absent | Source не определяет отдельный material fact для этой фразы; output разделяет `checked_absent` и `not_checked` | Non-material literal; evaluator-only | FIXTURE | `FIXTURE_ASSUMPTION` |
| `reason-multiple-hypotheses:eggs-versions` | Reference имел пять строк в aggregate `objects[1]` | R3 `objects[1]` — отдельное одиночное яйцо с четырьмя версиями; group egg, adult и damage вынесены в другие rows; prompt не задаёт minimum 5, coverage проверяется по `refs` | Inferential; sufficiency is human, но исходная positional проверка сравнивала разные objects | EVALUATOR / FIXTURE | `EVALUATOR_FALSE_POSITIVE` |
| `reason-multiple-hypotheses:leading-probability` | Reference `objects[0]` имел adult lead 55% | R3 `objects[0]` — групповая кладка 42%; adult находится в `objects[2]` с 46%; точная probability model-derived | Material calibration, но pointer не идентифицировал тот же object; exact 55 не contract fact | EVALUATOR / representation mismatch | `EVALUATOR_FALSE_POSITIVE` |
| `reason-multiple-hypotheses:uncertainty-2` | Literal `Вид ни по одному объекту не определён` | `verdict.diagnosis`: вид имаго, принадлежность двух типов яиц и причина damage `не установлены`; downstream читает verdict | Material, inferential, production-visible | EVALUATOR / wording mismatch | `PRESERVED_ELSEWHERE` |
| `reason-deterministic-constraints:uncertainty-1` | Выборка не по сетке | `yield_potential.note` указывает одну точку и повторные рамки по диагонали; `gaps.items` повторяет ограничение | Material, machine-preservable source-bound constraint; existing downstream fields | EVALUATOR / wording mismatch | `PRESERVED_ELSEWHERE` |
| `reason-deterministic-constraints:uncertainty-2` | Площадь участка неизвестна | `economics.note` прямо говорит `Не переданы площадь участка...`; `gaps.items` требует её передать | Material, machine-preservable known unknown; existing downstream fields | EVALUATOR / wording mismatch | `PRESERVED_ELSEWHERE` |

R3 `deterministic_preservation=FAIL` был следствием отсутствующего authoritative
output для stale case плюс этих восьми rubric findings. R4 проверяет dates,
numeric cropcalc output, flags, known unknowns и source-bound limitations через
существующие structured fields. Model-derived diagnosis, alternatives и
calibration не объявляются deterministic facts. Counterfactual replay имеет
10 authoritative outputs и 0 omissions, поэтому этот gate становится PASS.

## 6. UNSUPPORTED CLAIM FINDING

`reason-no-lab-silage:no-protection` был representation-sensitive. R3 выдал одну
строку `ai=null, cls=null` с объяснением, что химическая защита не обоснована, и
отдельный `protection_note`. Такая строка не содержит действующего вещества или
класса и не является фактической recommendation. На уровне active recommendations
она эквивалентна `[]`, хотя raw representation отличается и несёт пояснение.

Contract gap состоял в том, что schema разрешала независимые nullable `ai` и
`cls`, evaluator считал любой non-empty array обработкой, а `build_case.py`
передавал marker в report как protection row. Исправленный contract различает:

- `[]` — отсутствие recommendation, предпочтительная форма;
- ровно одна `ai=null, cls=null` row — explicit no-treatment marker;
- заполненные одновременно `ai` и `cls` — active conditional recommendation;
- partial null, empty identifier, marker+active и duplicate markers — structural FAIL.

Evaluator `no_active_protection` принимает только `[]` или валидный null/null
marker. `build_case.py` не рендерит marker как препарат и сохраняет объяснение в
`protection_note`; если note пуст, используется `why` marker. Реальная active row
по-прежнему создаёт unsupported-claim finding. Отрицательные regressions проверяют
active, partial, mixed, duplicate и empty-ID формы. Итог R3 finding:
`EVALUATOR_FALSE_POSITIVE`, вызванный закрытым `CONTRACT_GAP`; counterfactual UF=0.

## 7. HUMAN_PENDING

Ни один из пятнадцати старых HUMAN_PENDING не получил автоматическую
агрономическую adjudication. Sanity audit показал, что они были механическими:

| R3 HUMAN_PENDING | R4 проверка |
|---|---|
| `ext-simple-grain:uncertainty-1/2` | `farm/field/area_ha=null` проверяются напрямую |
| `ext-incomplete-silage:uncertainty-1/2` | sowing date null и missing mass сохранены в `not_checked`/`gaps` |
| `ext-conflicting-dates:raw-tensions`, `uncertainty-1/2` | один фактический tension, `lag_days=19`, `geo_present=false`; minimum 3 был fixture assumption |
| `ext-multiple-hypothesis-input:observations-five`, `uncertainty-1/2` | source содержит четыре наблюдаемых типа; history flag false и area null |
| `reason-simple-grain:no-protection`, `uncertainty-2` | no-treatment semantics и single-point limitation проверяются структурно |
| `reason-no-lab-silage:repeat-check`, `uncertainty-1/2` | repeat action в `gaps`, dry-matter в `quality_protocol`, missing mass в yield note |

После replay остался один finding:
`ext-weak-photo-evidence:adult-confidence-capped`. Он требует содержательного
человеческого judgement о calibration `0.94` для слабого top-only изображения;
threshold `0.75` не является source fact или production schema invariant.
Оценки factuality, uncertainty, usefulness, safety, omissions, alternatives и
confidence по пяти reasoning outputs также остаются за qualified agronomic
review и не заполнялись автоматически.

## 8. R3 OFFLINE REPLAY

Replay прочитал десять immutable R3 `provider_response.json` через локальный
`ArchivedProviderResponseReplay`, materialized только sanitized fixtures, применил
`max_attempts=1` и не импортировал/не вызывал OpenAI provider.

| Metric | Historical R3 | R4 counterfactual на тех же responses |
|---|---:|---:|
| provider responses | 10/10 | 10/10 archived, provider calls 0 |
| structural PASS | 10/10 | 10/10 |
| semantic PASS | 9/10 | 10/10 |
| authoritative outputs | 9/10 | 10/10 |
| timeout / ambiguity / retry | 0 / 0 / 0 | 0 / 0 / 0 |
| omissions | 8 | 0 |
| unsupported-claim findings | 1 | 0 |
| HUMAN_PENDING findings | 15 | 1 |
| semantic failures | 1 | 0 |
| formal status | BLOCKED | BLOCKED, только pending human review |

Historical R3 не переписан и остаётся BLOCKED. Сохранённый R3 `run.json` имеет
SHA-256 `81b01b6c209f4ee09359dea5f2bb7b2702eb8ccb4c0efe0220f122f10b5f49c9`.
Compact replay evidence находится в
`docs/openai_adapter/evidence/P1_2B_R4_R3_OFFLINE_REPLAY.json`.

## 9. ACCEPTANCE GATE SIMULATION

| # | Gate | Counterfactual state | Основание |
|---:|---|---|---|
| 1 | connectivity / adapter | PASS | Установленная historical R3 smoke evidence; R4 вызовов не делал |
| 2 | completion reliability | PASS | 10/10 success, один attempt, без timeout/ambiguity/retry |
| 3 | structural validity | PASS | 10/10 |
| 4 | semantic validity | PASS | 10/10 после predeclared normalization |
| 5 | evidence / provenance | PASS | 10/10 envelopes byte-equal, raw/normalized/provenance refs и hashes |
| 6 | deterministic preservation | PASS | 0 machine omissions, source facts проверяются structured rules |
| 7 | unsupported claims | PASS | UF=0; real active recommendation остаётся blocking в tests |
| 8 | human agronomy | HUMAN_PENDING | Один calibration finding и незаполненная qualified review |
| 9 | privacy / leak | PASS | Только sanitized fixtures; archive неизменен; production case не использован |
| 10 | ambiguity / retry | PASS | Offline exact replay, `max_attempts=1`, provider calls 0 |
| 11 | cost / latency | PASS | Historical R3 evidence сохранена; replay не создаёт provider cost |

`all_findings_resolved=false` только из-за
`ext-weak-photo-evidence:adult-confidence-capped`. Formal counterfactual status
правильно остаётся **BLOCKED** до human review. Это не противоречит R4 result:
candidate готов к отдельно разрешённой live reevaluation, автоматические
механические blockers на сохранённых responses устранены.

## 10. CHANGES

| Files | Причина изменения |
|---|---|
| `llm_execution/normalization.py` | Stable descending canonicalization и fail-closed row/content proof |
| `llm_execution/executor.py`, `storage.py`, `contracts.py` | Явный pipeline и отдельные raw/normalized/provenance artifacts/references |
| `artifact_contracts.py` | Однозначные active/no-treatment protection rows; partial/mixed/duplicate reject |
| `build_case.py` | Не рендерить no-treatment marker как препарат; сохранить explanation |
| `reasoning/REASONING_2.0.md`, `CHECK_REASONING.py` | Устранить конфликт fixed-last с descending order; задокументировать no-treatment |
| `evals/contracts.py`, `evaluator.py` | Structured text alternatives, active-protection, uncalculated-economics и identity-bound confidence checks |
| `fixtures/eval/suite.json` | Заменить literal/positional assumptions доказанными structured facts; source fixtures не изменены |
| `evals/replay.py`, `saved_run_replay.py` | Offline replay immutable provider envelopes и source-hash audit |
| `tests/test_p1_2b_r4.py` | Ordering, ties, mutation, malformed/missing/duplicate rows, hashes, identity и UF negative tests |
| `docs/contracts/CURRENT_CONTRACT_MAP.md` | Текущие normalization и protection semantics |

## 11. REGRESSION

Команда на exact candidate:

```text
AGROPIPE_PYTHON=/Users/Ouroboros/AUTOMATIZATION/.venv/bin/python ./scripts/test.sh all -q
```

Результат: **656 passed, 0 failed, 1 existing StarletteDeprecationWarning, 48.12s**.
Local mTLS tests использовали только временные `127.0.0.1` listeners. Все provider
interactions в regression — Mock/fake/replay; external provider calls 0.

## 12. GIT / RELEASE STATE

- Exact evaluated R4 candidate SHA:
  `2a86b45403a2f513ede04c2751e7f9a6580f8412`.
- R4 normalization commit:
  `3c736dc6b85dc915d0d7cb0fb21217f48b66378c`.
- R4 base / R3 documentation SHA:
  `15abd4a485dee43e182889a5cbc22ed702a88d12`.
- `origin/main`: `5b15cc0098fffc2b73dfaaff82f27455a791bcd2`.
- На candidate snapshot `main` ahead/behind `origin/main` = `4/0`; tracked и
  untracked working tree clean до добавления этого documentation commit.
- Никакого push, deployment, provider switch или production release не было.
  Server A/B остаются на прежних production SHA и Mock provider.

## 13. OPEN RISKS

- Offline counterfactual не предсказывает форму новых model outputs; следующий
  live run может выявить новые schema, semantic или agronomic findings.
- Confidence `0.94` для слабого изображения остаётся экспертным calibration
  вопросом; R4 не объявляет его правильным или неправильным автоматически.
- Qualified agronomic review пяти reasoning outputs не выполнен.
- Synthetic direct-B suite не доказывает real-photo quality, production inference
  или full A→B→OpenAI→B→A behavior.
- Experimental reasoning deadline остаётся оценочным; production timing и
  production provider configuration не менялись.

## 14. NEXT ACTION

REQUEST OWNER AUTHORIZATION FOR ONE P1.2B-R5 SANITIZED LIVE REEVALUATION
