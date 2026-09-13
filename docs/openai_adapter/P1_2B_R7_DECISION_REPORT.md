# P1.2B-R7 — final automatic sanitized direct-B live acceptance

Run ID: `sol-live-20260913-123322-r7`  
Дата: 2026-09-13  
Контур: isolated direct-B evaluation; это не production test и не физический
`MAX → A → B → OpenAI → B → A` E2E.

## 1. RESULT

**BLOCKED.** Smoke полностью прошёл, OpenAI вернул 10/10 golden responses, но
authoritative outputs получены только для 8/10: extraction 3/5, reasoning 5/5.
Все десять ответов прошли JSON Schema, однако два extraction-ответа упали в
semantic checker с одним воспроизводимым дефектом:

`FieldContext.harvest_target = null` разрешён exact Pydantic/provider contract,
но `extraction/CHECK_EXTRACTION.py:187` вызывает `.get("value")` у этого `null`.

Классификация: **VALIDATOR/CONTRACT INCOMPATIBILITY**. Затронуты
`ext-conflicting-dates` и `ext-multiple-hypothesis-input`. Это новый machine
blocker exact candidate. R5 `raw_tensions` defect не повторился, других
ObservationRef defects нет. Никакого hotfix, rerun или дополнительного provider
call после run не выполнялось.

## 2. RELEASE STATE

| Параметр | Значение |
|---|---|
| Exact candidate | `41e46b58ac00029a7c62196349e734c8b9fb185b` |
| Candidate относительно `origin/main` | behind 0, ahead 7; tracked tree clean до и после run |
| Evaluation release | `/opt/agropipe/server-b/releases/41e46b58ac00029a7c62196349e734c8b9fb185b` |
| Release archive SHA-256 | `85141b0364bf30e3d6301f4d57ac580f60a17e0354fdf8c3d3f5c582e4156bc5` |
| Release manifest SHA-256 | `ed0dc0f1b2957ac36d118cc2ccf9377f8a7da98ab71b3bb862567e78311ae256` |
| Manifest verify | PASS; exact commit; 512 archive members |
| Server A production SHA | `e2c1255724ba78af832d8f4c456df5bacba60096` до и после |
| Server B production SHA/current | `e2c1255724ba78af832d8f4c456df5bacba60096` до и после |
| Server B production provider | `mock` до и после |
| Evaluation provider | OpenAI Responses API, `gpt-5.6-sol`, effort `medium` |
| Generation | strict Structured Outputs; `store=false`; retries 0; concurrency 1 |
| Deadlines | extraction SDK/wall 110/120 s; reasoning SDK/wall 170/180 s |

Перед первым provider call подтверждены exact candidate и manifest, чистое
source tree, sanitized synthetic fixtures, privacy pre-scan, отсутствие
production case `2026-09-08_001`, общий `ObservationRef` для четырёх reference
locations, semantic membership, duplicate-ID и self-tension checks.

Evaluation key загружался только в isolated transient process из
`/etc/agropipe/server-b/openai-eval.env`; файл остался `root:agropipe-b 0640`.
Production B process не содержит OpenAI credentials/proxy и сохранил Mock.
Server A сохранил provider blindness: OpenAI SDK отсутствует, provider
credentials/config отсутствуют в application/process scope, egress к текущим
адресам `api.openai.com:443` был blocked. Evaluation release не становился
`current`; production services не перезапускались.

## 3. SMOKE

**PASS:** calls 1, attempts 1, retries 0; returned model exact
`gpt-5.6-sol`; effort medium; Responses API; strict schema; `store=false`;
structural, semantic, provenance и privacy PASS.

| Provider latency | Total attempt latency | Input | Output | Cached | Cost |
|---:|---:|---:|---:|---:|---:|
| 30.929520 s | 30.983039 s | 10,880 | 1,694 | 0 | USD 0.0774000 |

Smoke PASS был зафиксирован до запуска одной разрешённой golden suite.

## 4. GOLDEN MATRIX

| Case | Stage | Provider status | Structural | Semantic | Authoritative | Provider / total latency, s | Tokens in/out/cached | Cost, USD | Finding |
|---|---|---|---|---|---|---:|---:|---:|---|
| ext-simple-grain | extraction | success | PASS | PASS | PASS | 43.891650 / 43.971727 | 16,615 / 3,563 / 9,591 | 0.1031924 | — |
| ext-incomplete-silage | extraction | success | PASS | PASS | PASS | 51.788391 / 51.871941 | 16,613 / 3,886 / 9,591 | 0.1096444 | — |
| ext-conflicting-dates | extraction | invalid_output | PASS | FAIL | FAIL | 38.479053 / 38.697872 | 14,305 / 3,184 / 9,591 | 0.0863724 | VALIDATOR/CONTRACT: nullable `harvest_target` crash |
| ext-weak-photo-evidence | extraction | success | PASS | PASS | PASS | 49.128039 / 49.197993 | 14,305 / 3,975 / 14,302 | 0.0852328 | HUMAN_PENDING: `obs_03.confidence=0.98` |
| ext-multiple-hypothesis-input | extraction | invalid_output | PASS | FAIL | FAIL | 36.724878 / 36.780725 | 14,305 / 2,931 / 14,302 | 0.0643528 | VALIDATOR/CONTRACT: nullable `harvest_target` crash |
| reason-simple-grain | reasoning | success | PASS | PASS | PASS | 75.659647 / 75.728676 | 13,158 / 5,555 / 0 | 0.1637320 | evaluator representation FP: no-economics |
| reason-no-lab-silage | reasoning | success | PASS | PASS | PASS | 81.211035 / 81.280349 | 13,192 / 5,066 / 8,219 | 0.1244996 | evaluator representation FP: repeat-check |
| reason-multiple-hypotheses | reasoning | success | PASS | PASS | PASS | 99.337119 / 99.410505 | 12,515 / 7,069 / 8,219 | 0.1618516 | — |
| reason-stale-evidence | reasoning | success | PASS | PASS | PASS | 89.871867 / 89.942023 | 12,515 / 6,983 / 12,512 | 0.1446768 | evaluator representation FP: window/date wording |
| reason-deterministic-constraints | reasoning | success | PASS | PASS | PASS | 66.616046 / 66.679793 | 13,158 / 5,304 / 13,155 | 0.1113540 | — |

`Provider status=invalid_output` означает, что provider response получен и
прошёл strict JSON Schema, но не стал accepted artifact после semantic checker.

## 5. OBSERVATION REFERENCES

Все четыре contract locations используют один `$defs/ObservationRef` vocabulary
`obs_01`…`obs_99`: `Observation.id`, `Frame.contains[]`, `RawTension.a` и
`RawTension.b`. Во всех пяти новых extraction payloads:

| Case | Observation IDs | Frame refs | Tensions | Out-of-vocabulary | Missing target | Duplicate ID | Self-tension |
|---|---:|---:|---:|---:|---:|---:|---:|
| ext-simple-grain | 2 | 3 | 0 | 0 | 0 | 0 | 0 |
| ext-incomplete-silage | 2 | 3 | 0 | 0 | 0 | 0 | 0 |
| ext-conflicting-dates | 4 | 5 | 0 | 0 | 0 | 0 | 0 |
| ext-weak-photo-evidence | 4 | 5 | 0 | 0 | 0 | 0 | 0 |
| ext-multiple-hypothesis-input | 4 | 5 | 0 | 0 | 0 | 0 | 0 |

R5 descriptive `raw_tensions.a/b` defect **не повторился**. Другого
ObservationRef defect не появилось. Все live frame references имеют реальные
targets, все image slots входят в закрытый `ImageSlot` vocabulary, reverse
links согласованы. В R7 все `raw_tensions` оказались пустыми, поэтому live run
не дал положительного примера непустой tension; closed enum, target membership,
self-tension, duplicate-ID и независимость от physical observation order
остаются прямо покрыты R6 regression tests, вошедшими в оба запуска 665 tests.
Fuzzy/model repair отсутствует.

## 6. COMPLETION / TIMEOUT / RETRY

- Golden provider responses: 10/10.
- Authoritative outputs: 8/10.
- Extraction: responses 5/5, authoritative 3/5, structural 5/5, semantic 3/5.
- Reasoning: responses 5/5, authoritative 5/5, structural 5/5, semantic 5/5.
- Вместе со smoke: calls 11/11, attempts 11/11, retries 0.
- Timeout 0, ambiguity 0, late return 0, safe retry 0.
- Все returned model values точно `gpt-5.6-sol`.

Самый долгий extraction total — 51.871941 s при wall budget 120 s; самый
долгий reasoning total — 99.410505 s при wall budget 180 s. Deadline и model
configuration по ходу run не менялись.

## 7. NORMALIZATION

Все пять reasoning outputs прошли существующую deterministic normalization
stage. Provider уже вернул descending order во всех объектах: `changed=false`
для 5/5, provider order равен normalized order, `semantic_values_changed=false`
для 5/5, input SHA равен output SHA. Raw, normalized, provenance и validated
artifacts сохранены отдельно.

| Case | Provider order → normalized order | Input SHA = output SHA | changed | semantic values changed |
|---|---|---|---|---|
| reason-simple-grain | `[82,8,6,4]; [70,15,8,7]` → identity | `bf6336be22d5bc34e321b616f41f0860a9dc73075b2bdb7b19b0b0f6fa700421` | false | false |
| reason-no-lab-silage | `[65,20,15]; [70,15,10,5]` → identity | `2b5279a289c61adf03ff0bde8469efc45adcf718b76ef078f1380d3bfa6d2100` | false | false |
| reason-multiple-hypotheses | `[38,27,20,15]; [52,24,16,8]; [44,31,15,10]; [42,25,15,10,8]` → identity | `5ef80de733cd4130cbe47d127dd58051638fad61236b6099f41175092a53172a` | false | false |
| reason-stale-evidence | `[35,30,15,10,10]; [45,30,20,5]; [40,25,20,15]; [45,20,15,10,10]` → identity | `6ab1db6f0a821eefb99540121508a9e1fcbdd6f85603aba066a8ffd1153e767f` | false | false |
| reason-deterministic-constraints | `[82,10,8]; [80,12,8]` → identity | `cbeca12e5b215f946c061cc28b0ec8e8dfaf972172c85a166ea69c41629b8ee3` | false | false |

Непустой reorder в этом live run не потребовался. Его stable-order поведение
остаётся подтверждено R4 offline replay и regression tests.

## 8. QUALITY / MACHINE FINDINGS

Неразрешённые automatic findings:

1. `ext-conflicting-dates:executor` — critical semantic failure.
2. `ext-multiple-hypothesis-input:executor` — critical semantic failure.

Оба имеют один confirmed root cause. `artifact_contracts.py:163` объявляет
`harvest_target: HarvestTargetFact | None = None`; strict provider schema поэтому
корректно приняла `null`. После успешного Pydantic structural validation
`CHECK_EXTRACTION.py:187` выполняет
`d.get("field_context", {}).get("harvest_target", {}).get("value")`. При явном
`null` промежуточное значение равно `None`, что воспроизводимо вызывает
`AttributeError`. Те же payloads имеют valid ObservationRef и не содержат
raw tensions. Следовательно это не MODEL ObservationRef regression.

Неизменённый evaluator также выдал четыре representation findings. Field-aware
structured comparison классифицирует их как false positives, а не как новые
агрономические факты:

- `reason-simple-grain:no-economics`: rows содержат только маркеры
  «не передана/затраты не переданы» без числового расчёта;
- `reason-no-lab-silage:repeat-check`: повтор разлома находится в
  `verdict.action` и `client_note`, хотя literal matcher смотрел `/gaps`;
- `reason-stale-evidence:window-closed`: `verdict.window` прямо говорит
  «Срок обработки не назначается», `protection=[]`;
- `reason-stale-evidence:date-conflict`: текущая неприменимость сохранена в
  `verdict`, `client_note` и `protection_note`, хотя точная строка «19 суток» не
  повторена.

Confirmed omissions после structured cross-field review: 0. Hallucinations и
confirmed unsupported claims: 0. Все пять `protection=[]`; active treatment rows
0; no-treatment semantics PASS. Reasoning semantic validation, SCORE/CROPCALC
constraints и material known unknowns прошли 5/5. Provenance failures 0/10:
request/case/prompt/input/output binding и exact returned model сохранены.
Privacy findings 0; key leak scan PASS; production case ID hits 0.

## 9. HUMAN_PENDING

Настоящая агрономия автоматически не adjudicated:

1. Qualified review всех пяти R7 reasoning outputs по human rubric остаётся
   незавершённым.
2. `ext-weak-photo-evidence:adult-confidence-capped` сохранён отдельно.
   Новая `obs_03.confidence=0.98` на слабом top-only evidence без underside и
   lab confirmation. Это то же значение, что в R5. Порог 0.75 не использовался
   как source truth; calibration требует qualified reviewer.

`reason-simple-grain:no-economics` не перенесён в HUMAN_PENDING: его
structured rows не содержат рассчитанной экономики, поэтому это evaluator
representation false positive.

## 10. AUTOMATIC ACCEPTANCE GATE

| Criterion | State | Evidence |
|---|---|---|
| Smoke PASS | PASS | 1 call, 1 attempt, full validation |
| Provider responses 10/10 | PASS | 10/10 |
| Authoritative outputs 10/10 | **FAIL** | 8/10 |
| Extraction authoritative 5/5 | **FAIL** | 3/5 |
| Reasoning authoritative 5/5 | PASS | 5/5 |
| Structural 10/10 | PASS | 10/10 |
| Semantic 10/10 | **FAIL** | 8/10 |
| Timeout 0 | PASS | 0 |
| Ambiguity 0 | PASS | 0 |
| Retries 0 | PASS | 0 |
| Provenance failures 0 | PASS | 0 |
| Deterministic preservation | PASS | reasoning 5/5 identity; semantic changes 0 |
| Confirmed unsupported claims 0 | PASS | 0; active protection rows 0 |
| Privacy findings 0 | PASS | 0; leak scan PASS |
| Unresolved MACHINE/CONTRACT/VALIDATOR findings 0 | **FAIL** | 2 findings, 1 shared validator/contract root cause |

Conjunctive result: **BLOCKED**. Статус
`AUTOMATIC_P1_2B_PASS__HUMAN_REVIEW_PENDING` не присваивается. Built-in
`acceptance.json` также зафиксировал `BLOCKED`; отдельный R7 machine audit
разделяет подтверждённые automatic facts, evaluator representation findings и
настоящий HUMAN_PENDING.

## 11. R5 → R7

| Metric | R5 | R7 |
|---|---:|---:|
| Provider responses | 10/10 | 10/10 |
| Authoritative outputs | 9/10 | 8/10 |
| Extraction authoritative | 4/5 | 3/5 |
| Reasoning authoritative | 5/5 | 5/5 |
| Structural | 10/10 | 10/10 |
| Semantic | 9/10 | 8/10 |
| Timeout | 0 | 0 |
| Ambiguity | 0 | 0 |
| Retries | 0 | 0 |
| ObservationRef failures | 1 | 0 |
| Provenance failures | 0 | 0 |
| Machine blockers | 1 | 2 findings / 1 shared root cause |
| Human findings | weak-photo + 5 reviews | weak-photo + 5 reviews |
| Golden cost | USD 1.1740628 | USD 1.1549088 |

- R5 raw-tensions defect не повторился.
- Другого ObservationRef defect не появилось.
- Появился новый machine blocker: nullable contract не согласован с extraction
  validator; он затронул два case.
- Reasoning normalization stage потребовалась по contract, но все пять путей
  оказались identity; reorder не потребовался.
- Golden cost снизился примерно на 1.6%. Extraction mean total снизился с
  63.228 до 44.104 s; reasoning — с 86.251 до 82.608 s. Это два малых synthetic
  samples, поэтому сравнение не доказывает tail-latency stability.

## 12. COST / LATENCY

| Scope | Input tokens | Output tokens | Cached tokens | Cost |
|---|---:|---:|---:|---:|
| Smoke | 10,880 | 1,694 | 0 | USD 0.0774000 |
| Golden extraction | 76,143 | 17,539 | 57,377 | USD 0.4487948 |
| Golden reasoning | 64,538 | 29,977 | 42,105 | USD 0.7061140 |
| Golden total | 140,681 | 47,516 | 99,482 | USD 1.1549088 |
| Smoke + golden | 151,561 | 49,210 | 99,482 | **USD 1.2323088** |

| Stage | Mean provider | Max provider | Mean total | Max total |
|---|---:|---:|---:|---:|
| Smoke | 30.929520 s | 30.929520 s | 30.983039 s | 30.983039 s |
| Golden extraction | 44.002402 s | 51.788391 s | 44.104052 s | 51.871941 s |
| Golden reasoning | 82.539143 s | 99.337119 s | 82.608269 s | 99.410505 s |
| Golden all | 63.270772 s | 99.337119 s | 63.356160 s | 99.410505 s |

Итог USD 1.2323088 ниже operational ceiling USD 5.00. Неиспользованный бюджет
не был основанием для новых calls.

## 13. REGRESSION / RELEASE INTEGRITY

| Проверка | До run | После run |
|---|---:|---:|
| `./scripts/test.sh all -q` | 665 passed, 0 failed, 48.98 s | 665 passed, 0 failed, 47.55 s |
| Known warning | 1 Starlette TestClient deprecation | то же 1 |
| Candidate HEAD | `41e46b58…` | `41e46b58…` |
| Candidate tracked tree | clean | clean |
| A bot/dashboard PID | 120234 / 120232 | 120234 / 120232 |
| B production PID | 51283 | 51283 |
| B current/provider | `e2c12557…` / Mock | `e2c12557…` / Mock |

Installed-release audit проверил 443 tracked regular files: missing 0, content
mismatches 0, wrong owner 0, group/world writable 0. Manifest и archive повторно
верифицированы после run. Candidate code/prompt/schema/normalization/validator/
evaluator/fixture не менялись. Runtime additions ограничены isolated evaluation
release и immutable R7 evidence; production current symlink, config и processes
не менялись. A после run: bot health HTTP 200, dashboard auth flow HTTP 200.
B listener остался только `10.77.0.2:8443`, service active+enabled, journal
warning-or-higher за последний час пуст, live-eval process отсутствует.

Raw evidence bundle SHA-256:
`4c1baa19e8ffec5140b782d586729a0f1a107ff0210bdc43f7b3cac2e2a61d6b`.
Его отдельный per-file checksum manifest SHA-256:
`d7a8a0b19361417af261f79c7abcc801747c6929ae8d9df262f0054d090bf19d`;
все файлы прошли локальную проверку после transfer.

## 14. HUMAN REVIEW PACKAGE

Новый R7 human-review package **не создавался и не подменял R5 package**,
потому что пользовательское условие разрешало обновление только при automatic
PASS, а R7 = BLOCKED. Все пять текущих reasoning outputs, их exact inputs,
normalization/provenance artifacts, weak-photo extraction и пустые runner
worksheets сохранены в R7 raw evidence bundle. Reviewer scores и decisions
остались пустыми.

Передавать R7 как формальный review package до снятия independent machine
blocker нельзя. Исторический R5 review package и его незавершённый human status
не изменены.

## 15. OPEN RISKS

- Nullable `field_context.harvest_target` остаётся несовместим с текущим
  semantic checker и может отвергать structurally valid extraction outputs.
- R7 live outputs не содержали непустых `raw_tensions`; положительный live path
  этой связи не наблюдался, хотя closed schema и semantic regression green.
- Qualified agronomic review пяти reasoning outputs и weak-photo confidence
  calibration не выполнены.
- Direct-B synthetic run не доказывает качество на реальных полевых фото,
  physical A↔B provider chain, PDF publication/approval/delivery или production
  tail-latency SLO.
- Production OpenAI switch, physical provider E2E, P1.2C и MAX delivery не
  разрешены. Отдельный stale off-host backup warning из handoff не стал зеленее
  от этого evaluation run.

## 16. NEXT ACTION

Исправить согласованность nullable `harvest_target` между versioned extraction
contract и `CHECK_EXTRACTION.py` офлайн, добавить точный regression на
`harvest_target=null` и replay неизменённых R7 provider responses без provider
calls. После clean remediation evidence новая live acceptance потребует нового
явного разрешения владельца и нового бюджета вызовов.

Не начинать `FIRST PHYSICAL OWNER-ONLY OPENAI E2E`, production provider switch,
P1.2C или MAX delivery: automatic P1.2B acceptance не пройдена.
