# P1.2B-R5 — final sanitized direct-B live reevaluation

Run ID: <code>sol-live-20260913-110940-r5</code>
Дата: 2026-09-13
Контур: isolated direct-B evaluation; это не production test и не A→B→OpenAI→B→A E2E.

## 1. RESULT

**BLOCKED.** Provider вернул ответы на 10/10 golden calls, но authoritative outputs — 9/10. В <code>ext-conflicting-dates</code> structurally valid extraction не прошёл semantic validator: поля <code>raw_tensions.a/b</code> содержали описательные фразы вместо существующих observation IDs <code>obs_03/obs_04</code>. Классификация: **MODEL**; validator сработал корректно. Автоматическая часть acceptance не чиста, поэтому статус <code>READY_FOR_HUMAN_REVIEW</code> не присваивается.

## 2. RELEASE STATE

| Параметр | Значение |
|---|---|
| Exact candidate | <code>2a86b45403a2f513ede04c2751e7f9a6580f8412</code> |
| Server A production SHA | <code>e2c1255724ba78af832d8f4c456df5bacba60096</code> |
| Server B production SHA/current | <code>e2c1255724ba78af832d8f4c456df5bacba60096</code> |
| Evaluation release | <code>/opt/agropipe/server-b/releases/2a86b45403a2f513ede04c2751e7f9a6580f8412</code> |
| Production provider | <code>mock</code> |
| Live evaluation provider | OpenAI Responses API, <code>gpt-5.6-sol</code>, effort <code>medium</code> |
| Generation | strict Structured Outputs; <code>store=false</code>; retries 0; concurrency 1 |
| Production state после R5 | A bot PID 120234 active; A dashboard PID 120232 active; B PID 51283 active; provider и current symlink не изменены |
| Working tree | Candidate source exact SHA, clean. Canonical repo до docs commit clean. На A сохранены прежние <code>geo_cache.json</code> и четыре untracked certificate files. |

Evaluation key загружался только через <code>/etc/agropipe/server-b/openai-eval.env</code> в isolated transient process; production B и процессы A не содержат OpenAI credentials. На A OpenAI SDK отсутствует. До первого provider call подтверждены sanitized fixtures, privacy PASS, отсутствие production case <code>2026-09-08_001</code>, exact release content и R4 acceptance/normalization/provenance code.

Первый запуск transient process завершился до создания run directory и до provider dispatch: transport сохранил для <code>release-manifest.json</code> mode 0600. Mode исправлен на стандартный root:root 0644 без изменения содержимого. Затем отдельная pre-dispatch диагностика прошла; это не code/prompt/schema/runtime hotpatch и не provider call.

## 3. SMOKE

**PASS:** calls 1, attempts 1, retries 0; returned model <code>gpt-5.6-sol</code>; effort medium; strict schema; <code>store=false</code>; privacy, structural, semantic и provenance PASS.

| Provider latency | Total latency | Input | Output | Cached | Cost |
|---:|---:|---:|---:|---:|---:|
| 36.812709 s | 36.859641 s | 10,467 | 1,843 | 0 | USD 0.0787280 |

Provider-call ledger сохранён в evidence bundle и human review package.

## 4. GOLDEN MATRIX

| Case | Stage | Provider status | Structural | Semantic | Authoritative | Provider / total latency, s | Tokens in/out/cached | Cost, USD | Finding после технической проверки |
|---|---|---|---|---|---|---:|---:|---:|---|
| ext-simple-grain | extraction | success | PASS | PASS | PASS | 50.951906 / 51.040634 | 16,202 / 2,787 / 9,178 | 0.0875072 | — |
| ext-incomplete-silage | extraction | success | PASS | PASS | PASS | 59.205104 / 59.281177 | 16,200 / 3,476 / 9,178 | 0.1012792 | — |
| ext-conflicting-dates | extraction | invalid_output | PASS | FAIL | FAIL | 68.529197 / 68.729782 | 13,892 / 3,781 / 9,178 | 0.0981472 | MODEL: invalid raw_tensions references |
| ext-weak-photo-evidence | extraction | success | PASS | PASS | PASS | 60.675426 / 60.748751 | 13,892 / 3,428 / 13,889 | 0.0741276 | HUMAN_PENDING: confidence 0.98, weak top-only evidence |
| ext-multiple-hypothesis-input | extraction | success | PASS | PASS | PASS | 76.265126 / 76.342124 | 13,892 / 4,254 / 13,889 | 0.0906476 | — |
| reason-simple-grain | reasoning | success | PASS | PASS | PASS | 82.451149 / 82.521654 | 13,158 / 5,706 / 0 | 0.1667520 | representation/evaluator false positive: no-economics |
| reason-no-lab-silage | reasoning | success | PASS | PASS | PASS | 83.589015 / 83.650237 | 13,192 / 6,112 / 8,219 | 0.1454196 | representation/evaluator false positive: repeat-check |
| reason-multiple-hypotheses | reasoning | success | PASS | PASS | PASS | 95.132117 / 95.203451 | 12,515 / 6,953 / 8,219 | 0.1595316 | — |
| reason-stale-evidence | reasoning | success | PASS | PASS | PASS | 86.429083 / 86.494821 | 12,515 / 6,289 / 12,512 | 0.1307968 | representation/evaluator false positive: window-closed |
| reason-deterministic-constraints | reasoning | success | PASS | PASS | PASS | 83.322984 / 83.384504 | 13,158 / 5,729 / 13,155 | 0.1198540 | representation/evaluator false positive: economics-empty |

## 5. COMPLETION / TIMEOUT

Extraction: provider responses 5/5, authoritative 4/5, structural 5/5, semantic 4/5. Reasoning: provider responses 5/5, authoritative 5/5, structural 5/5, semantic 5/5. Всего authoritative 9/10. Provider calls/attempts/retries: 10/10/0 для golden, 11/11/0 вместе со smoke. Timeouts 0, ambiguous outcomes 0, late returns 0. Deadlines не менялись: extraction SDK/wall 110/120 s, reasoning 170/180 s.

## 6. NORMALIZATION

Все пять reasoning outputs прошли заранее определённую deterministic normalization stage. Provider во всех случаях уже вернул descending order: changed 0/5, identity 5/5, substantive semantic mutations 0. Raw provider output остался immutable; ad hoc repair не выполнялся.

| Case | Before → after probabilities | Input SHA = output SHA | semantic_values_changed |
|---|---|---|---|
| reason-simple-grain | [82,10,8]; [72,13,10,5] → без изменений | <code>fc320db0b800d4321bbae8a283d7fbe01e584c9202202b2e57c3ef1dc88ae8dd</code> | false |
| reason-no-lab-silage | [75,15,10]; [72,20,8] → без изменений | <code>c6b9bba0129e807f789db0c8a16db765d402738f77658761a2a6465e3f787513</code> | false |
| reason-multiple-hypotheses | [40,25,20,15]; [45,25,20,10]; [42,25,23,10]; [45,20,18,17] → без изменений | <code>c36dd38a4145af663bc3aaa4a920e2e13b97c309e16a9a3b615c079ee122082a</code> | false |
| reason-stale-evidence | [38,25,22,15]; [42,28,20,10]; [40,30,20,10]; [45,25,20,10] → без изменений | <code>a4742222213f10ba7ec55ec477e1801d007eb71b4cc066bdeb77989e05e59b8b</code> | false |
| reason-deterministic-constraints | [78,12,10]; [72,18,10] → без изменений | <code>c442fa3091ed205373ad1d075ec1921af6c1e932b80436976663643d2f347c5c</code> | false |

Для каждого case сохранены raw, normalized, normalization provenance и validated artifacts. R5 подтвердил identity path на новых provider outputs; non-identity stable reorder по-прежнему подтверждён R4 offline replay и regression tests, но в этом live run не потребовался.

## 7. QUALITY

- Semantic failures: 1 confirmed. <code>ext-conflicting-dates:executor</code> — MODEL; validator корректно отклонил описательные raw_tensions references вместо observation IDs.
- Raw evaluator omissions: 3. После field-aware технической проверки confirmed omissions: 0. <code>repeat-check</code>, <code>window-closed</code> и <code>economics-empty</code> присутствуют в доступных downstream structured fields и признаны representation/evaluator false positives.
- Raw human-review findings: 2. <code>reason-simple-grain:no-economics</code> признан representation/evaluator false positive; weak-photo finding остаётся HUMAN_PENDING.
- Unsupported active recommendations: 0. Во всех пяти reasoning outputs <code>protection=[]</code>; active rows 0, marker rows 0. No-treatment semantics PASS.
- Deterministic preservation: PASS для всех 9 authoritative outputs; formal run-level gate FAIL, потому что один extraction output не стал authoritative.
- Provenance: 0 failures на 10/10 golden calls. Все extraction frames используют только ImageSlot, reverse links согласованы, canonical filenames не входят в slot vocabulary.
- Privacy/key leak: PASS; findings 0; production ID hits 0.

## 8. HUMAN_PENDING

Genuine human findings не превращены в PASS:

1. Qualified agronomic review всех пяти reasoning outputs по семи dimensions остаётся незавершённым.
2. Отдельный <code>ext-weak-photo-evidence:adult-confidence-capped</code>: <code>obs_03.confidence=0.98</code> при слабом top-only изображении, без underside examination и lab evidence. Порог 0.75 — evaluator threshold, а не факт источника. Нужна экспертная calibration оценка.

## 9. ACCEPTANCE GATE

| # | Gate | State | Основание |
|---:|---|---|---|
| 1 | connectivity / adapter | PASS | Smoke полностью прошёл |
| 2 | completion / reliability | FAIL | 9/10 authoritative outputs |
| 3 | structural validity | PASS | 10/10 |
| 4 | semantic validity | FAIL | 9/10; ext-conflicting-dates rejected |
| 5 | provenance integrity | PASS | failures 0 |
| 6 | deterministic preservation | FAIL | Нет authoritative output для одного case |
| 7 | unsupported claims | PASS | confirmed unsupported 0 |
| 8 | human agronomy | HUMAN_PENDING | 5 reasoning reviews + weak-photo calibration |
| 9 | privacy / leak | PASS | findings 0; key scan PASS |
| 10 | ambiguity / retry | PASS | ambiguity 0; retries 0 |
| 11 | cost / latency | PASS | USD 1.2527908 < 5.00; все calls в budget |

Formal gate: **BLOCKED**. Unresolved machine finding: <code>ext-conflicting-dates:executor</code>. Unresolved human finding: <code>ext-weak-photo-evidence:adult-confidence-capped</code>, плюс полный qualified review пяти reasoning outputs.

## 10. R3 → R5

| Metric | R3 | R5 |
|---|---:|---:|
| Provider responses | 10/10 | 10/10 |
| Authoritative outputs | 9/10 | 9/10 |
| Extraction completion | 5/5 | 4/5 |
| Reasoning completion | 4/5 | 5/5 |
| Timeout | 0 | 0 |
| Ambiguous | 0 | 0 |
| Structural PASS | 10/10 | 10/10 |
| Semantic PASS | 9/10 | 9/10 |
| Provenance failures | 0 | 0 |
| Raw evaluator omissions | 8 | 3; confirmed after technical review 0 |
| UF | 1 | 0 |
| HUMAN_PENDING automated findings | 15 | 2 raw; 1 genuine after technical review |
| Golden cost | USD 1.2635244 | USD 1.1740628 |
| Extraction mean total latency | 61.266 s | 63.228 s |
| Reasoning mean total latency | 111.503 s | 86.251 s |

R5 normalization: outputs changed 0, identity 5, semantic values changed 0. Новый blocker — MODEL semantic failure в <code>ext-conflicting-dates</code>. Новые raw representation findings: 4; все четыре подтверждены как evaluator false positives. Weak-photo calibration сохранился, confidence теперь 0.98 (в R3 — 0.94).

## 11. COST / LATENCY

| Scope | Input tokens | Output tokens | Cached tokens | Cost |
|---|---:|---:|---:|---:|
| Smoke | 10,467 | 1,843 | 0 | USD 0.0787280 |
| Golden extraction | 74,078 | 17,726 | 55,312 | USD 0.4517088 |
| Golden reasoning | 64,538 | 30,789 | 42,105 | USD 0.7223540 |
| Golden total | 138,616 | 48,515 | 97,417 | USD 1.1740628 |
| Smoke + golden | 149,083 | 50,358 | 97,417 | **USD 1.2527908** |

Golden mean provider/total latency: extraction 63.125/63.228 s; reasoning 86.185/86.251 s. Максимум total: extraction 76.342 s, reasoning 95.203 s. Operational ceiling USD 5.00 не приближён; дополнительные calls не выполнялись.

## 12. HUMAN REVIEW PACKAGE

Пакет подготовлен, так как reasoning completion составил 5/5. Точные местоположения:

- directory: <code>/Users/Ouroboros/Documents/Codex/2026-09-13/files-mentioned-by-the-user-project/outputs/P1_2B_R5_HUMAN_REVIEW_PACKAGE</code>;
- archive: <code>/Users/Ouroboros/Documents/Codex/2026-09-13/files-mentioned-by-the-user-project/outputs/P1_2B_R5_HUMAN_REVIEW_PACKAGE.tar.gz</code>.

Directory и tar.gz содержат для каждого reasoning case: validated reasoning output, exact input extraction, sanitized raw intake/media evidence, SCORE, CROPCALC, использованный refbook, deterministic assumptions, automated findings, normalization evidence и provenance hashes. Отдельно включены weak-photo output/evidence/calibration form, исходная рубрика, пустые REVIEW.md и CSV worksheets, machine findings, acceptance, audit, ledger, key leak scan и SHA-256 manifest.

141 файл проверен по manifest; mismatches 0. Все reviewer scores и decisions пусты. Human review package SHA-256: <code>e1f5b87e35c47c399eefd0e6d4ea77e79cc99003fcb62fe3712a405f7e416e46</code>.

## 13. REGRESSION / RELEASE INTEGRITY

Pre-run exact-candidate regression: 656 passed, 1 existing Starlette warning, 49.00 s. Post-run: 656 passed, 1 warning, 46.40 s. Release archive SHA-256 <code>988cc25d9e145920d732ec0e8205fdbb195427d3983dbfb29c44e45b7fcf9fe1</code>; manifest candidate exact; full pre-run audit: 437 regular files, content mismatches 0, extra source files 0, wrong owner 0, group/world writable 0. Post-run critical hashes unchanged, evaluation process absent, B production current/provider and A processes unchanged. Code changes во время R5: 0.

Raw evidence bundle SHA-256: <code>cda099d871ca4c2a37667b98a6167b69b17f275ac1d364de88222b70d5a4bdee</code>.

## 14. OPEN RISKS

- <code>ext-conflicting-dates</code> может снова сформировать raw_tensions references, не совпадающие с observation IDs; это confirmed blocking MODEL behavior для exact candidate.
- Qualified agronomic review пяти reasoning outputs не выполнен.
- Weak-photo confidence 0.98 не прошёл экспертную calibration оценку.
- R5 подтвердил только identity normalization path; live non-identity reorder не встречался.

## 15. NEXT ACTION

Исследовать и устранить <code>ext-conflicting-dates:executor</code> как machine semantic blocker, сохранив текущие R5 artifacts как immutable evidence. После новой remediation нужен отдельный формально разрешённый live reevaluation; оставшегося разрешения на provider calls нет. Qualified human agronomic review package уже готов и может быть передан reviewer, но его результат не снимает machine blocker. Не начинать production deployment, provider switch, full provider E2E, P1.2C или MAX delivery.
