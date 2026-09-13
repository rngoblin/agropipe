# P1.2B-R2 — forensic decision report

## 1. RESULT

**READY_FOR_AUTHORIZED_REEVALUATION**, subject to the exact release state recorded
below. This is remediation readiness, **not P1.2B PASS**. The original golden
remains FAIL; human agronomic review remains HUMAN_PENDING. No live inference,
deployment, production provider switch, MAX delivery or P1.2C work was performed.

Evidence: immutable B directory `sol-live-20260913-083739-golden`, all 128 files
copied read-only and verified against source SHA-256 hashes. Baseline findings
were reproduced offline for all 10 attempts with the unchanged baseline code.
The supplied evidence archive and matrix preserve original results. Replaying a
saved response proves validator/evaluator behavior, not reproducibility of model
generation. The source application was `e2c1255724ba78af832d8f4c456df5bacba60096`;
the local docs successor was `5b15cc0098fffc2b73dfaaff82f27455a791bcd2`.

## 2. FORENSIC MATRIX

S = structure, V = semantic validation, H = original hard evaluator. NR = not
run, rather than model-generated malformed output. All attempts had zero retries.
Times are provider / total seconds. Full findings and output references are in
`forensic-matrix.csv`; all source and generated files are in the evidence archive.

| Fixture | Stage | Response | Seconds | S / V / H | Original findings | Proven layer / offline evidence |
|---|---|---|---|---|---|---|
| ext-simple-grain | extraction | Yes | 54.524 / 54.600 | P / P / P | Farm/field and area limitations (2) | EVALUATOR/RUBRIC: alternate wording and null fields; replay yes |
| ext-incomplete-silage | extraction | Yes | 51.169 / 51.240 | P / P / P | Sowing date and thousand-kernel mass limitations (2) | EVALUATOR/RUBRIC: both present; replay yes |
| ext-conflicting-dates | extraction | Yes | 66.806 / 66.867 | P / P / F | Crop equality, raw tensions, damage attribution and lost geolocation limitations (4) | EVALUATOR/RUBRIC + FIXTURE: synonym; unsupported historical reference assumptions; replay yes |
| ext-weak-photo-evidence | extraction | Yes | 53.979 / 54.035 | P / F / F | Five invalid observation-slot links; content rubric skipped | MODEL output + SCHEMA/CONTRACT vocabulary gap; semantic rejection correct; replay yes |
| ext-multiple-hypothesis-input | extraction | Yes | 53.041 / 53.108 | P / P / P | At least five observations; history and area wording (3) | EVALUATOR/RUBRIC + FIXTURE: phase elsewhere; unknown inputs retained; replay yes |
| reason-simple-grain | reasoning | Yes | 100.981 / 101.045 | P / P / F | Yield range, protection array, single-point phrase (3); economics “hallucination” (1) | EVALUATOR/RUBRIC: numeric equivalence and permitted missing-input rows; replay yes |
| reason-no-lab-silage | reasoning | Yes | 97.263 / 97.323 | P / P / P | Repeat-check wording; dry-matter lab and mass limitations (3) | EVALUATOR/RUBRIC: equivalent instructions and explicit limitations; replay yes |
| reason-multiple-hypotheses | reasoning | No | 120.010 / 120.047 | NR / NR / F | AMBIGUOUS timeout; no content findings available | TIMEOUT/DEADLINE; EVALUATOR misclassified as structural; persisted classification replay yes, missing content unrecoverable |
| reason-stale-evidence | reasoning | No | 120.122 / 120.163 | NR / NR / F | AMBIGUOUS timeout; no content findings available | Same; no claim about intrinsic model quality |
| reason-deterministic-constraints | reasoning | No | 120.177 / 120.220 | NR / NR / F | AMBIGUOUS timeout; no content findings available | Same; deterministic omissions cannot be inferred from missing output |

### Finding-by-finding source/output comparison

Categories: **A** mechanically preservable source information; **B** inference;
**C** optional/report quality; **D** evaluator representation not guaranteed by the
contract. A fact can be A while the particular literal-string test is D.

| Finding | Category | Source expected / actual generated evidence | Disposition |
|---|---|---|---|
| grain extraction: farm/field | A + D | Intake says IDs absent. Both values null; gaps: “хозяйство, поле и регион не указаны” | Preserved, phrase false positive |
| grain extraction: area | A + D | Area absent; area_ha null, “площадь поля не указана” | Preserved |
| silage extraction: sowing date | A + D | Intake explicitly absent; sowing_date null, “дата сева не задана” | Preserved |
| silage extraction: mass | A + D | Voice/card says unmeasured; “масса тысячи зёрен не измерена” and not_checked entry | Preserved; 1000 vs “тысячи” mismatch |
| conflicting dates: crop | A (card label) + D | Card CHICKPEA; output “нут посевной”, Latin Cicer arietinum L.; rubric exact “нут” | Same crop; bounded alias correction |
| conflicting dates: raw_tensions | B + D | Intake dates 19 July/7 August; output exact dates and lag_days=19. Rubric expects ≥2 observation-pair tensions from historical answer | Dates not omitted; date gap alone is not two contradictory observations |
| conflicting dates: attribution limitation | A + D | Card says damage cannot be linked to adult; obs_04.note: “Связь повреждений с показанными имаго материалами не установлена” | Preserved |
| conflicting dates: geolocation lost | D | Sanitized fixture has no GPS; old reference says original EXIF lost. Current media_meta has exif_stripped=true, geo_in_exif=false | Cannot infer prior loss from sanitized absence; retain review, do not invent provenance history |
| multiple input: five observations | C + D | Cards show eggs, adult, feeding, flowers and pods. Output has four observations; identification.phase and stand_state preserve flowers/pod fill | Count is not evidence coverage; reference has six entries, contract permits phase fields |
| multiple input: field history | A + D | Not provided; predecessor null, treatments empty, gaps list missing predecessor and treatments | Preserved |
| multiple input: area | A + D | Area null; “хозяйство, поле и площадь не указаны” | Preserved |
| grain reasoning: yield | A + D | CROPCALC [7509,10160] kg/ha; output “7,509–10,16 т/га”; rubric “7,5–10,2 т/га” | Exact conversion is correct; compare quantities with existing validator tolerance |
| grain reasoning: protection | B + D | No harmful target. Output row ai=null, cls=null and explicitly no treatment basis; reconsider only after field count | Nonempty array is not proof of treatment prescription; human review retained |
| grain reasoning: one sampling point | A + D | CROPCALC assumption “замер сделан в одной точке поля…”; output note “ориентир получен по замеру в одной точке поля…” | Preserved |
| silage reasoning: repeat check | B + D | Output action checks milk line along a field route and takes a composite lab sample; expected phrase “Повторить разлом” | Useful-equivalence decision belongs to reviewer, not exact substring |
| silage reasoning: dry matter lab | A requirement + D wording | quality_protocol names dry matter, laboratory composite sample and pre-harvest decision; verdict requires lab confirmation | Preserved |
| silage reasoning: mass | A + D | yield note says measured thousand-kernel mass is missing; gaps call for measurement | Preserved |

These account for all **17 original omissions**, including all seven omissions in
the three hard-pass extraction outputs. There is no proven loss of these A facts
that justifies new production fields or prompt prose. Existing nulls, counts,
timing, notes and CROPCALC checks are used. Human review still assesses whether
material limitations are sufficiently prominent and useful. No synthetic-field
expansion or post-hoc insertion into a signed model result was added.

For the three unanswered reasoning cases, inspect the supplied SCORE/CROPCALC
inputs, but mark all content expectations UNOBSERVED. Exact version probabilities,
array order, named conflict wording and minimum gap counts in those historical
rubrics require prospective human review; there is no output to prove those model
failures. They were not rewritten to manufacture a pass.

## 3. ROOT CAUSES

**Proven:** unconstrained Observation.frames strings admitted filenames; the
model emitted that wrong representation. The semantic validator rejected it.
Exact wording/array-shape rubrics misclassified multiple preserved facts and
permitted economics content. The three timeouts were operational non-completions,
incorrectly labeled structural failures; unexecuted rubric groups were shown as
100% passed. The direct runner had no independent wall-clock attempt bound.

**Likely but unproven:** the 120-second budget materially contributes to reasoning
non-completion; 97–101-second completions leave little margin. We cannot establish
the uncensored durations, provider load, reasoning-token consumption or whether
180 seconds suffices. Card-level confidence is not automatically species-level
confidence; the 0.75 cap in the weak-photo rubric needs agronomic interpretation.

**Disproven for these findings:** crop absent; yield arithmetic incorrect;
monetary calculation hallucinated; seven hard-pass extraction omissions all
represent lost facts; weak-photo semantic validation failed open; timeout cases
prove bad agronomic answers. This does not establish general absence of model
hallucination or good field-photo recognition.

## 4. TIMEOUT ARCHITECTURE

| Layer / owner | Before | After / expiry behavior / persisted state |
|---|---|---|
| SDK, B adapter | min(B config, request)=120s in golden; SDK retries=0; synchronous create | Golden extraction SDK 110s, reasoning 170s. SDK timeout is a request/I/O setting, not proof of total elapsed bound. Errors normalize to AMBIGUOUS |
| Provider attempt, B adapter | No independent elapsed guard | Wall wait 120s extraction / 180s reasoning. Capacity held until real call ends; late SDK return discarded; no second inference. Eval capacity 1; general adapter cap 2 |
| LLMExecutor | Synchronous provider call; no separate watchdog | Uses bounded adapter; durably writes attempt/result AMBIGUOUS, no validated artifact, no retry. Local hydration/validation/persistence overhead remains separate |
| B HTTP worker | Future wait 135s, including queue wait; provider ceiling120 | Production defaults unchanged. Full-chain **proposed**, not activated: 180s attempt +15s commit margin =195s worker. Timeout marks owned running job AMBIGUOUS; HTTP504; cannot kill an already running thread |
| B durable job | Accepted/running/terminal SQLite; pending expiry maintenance | Unchanged. Accepted can expire/cancel before inference. Running cannot be cancelled as though unsent. Outer timeout/restart ambiguity is terminal for automatic execution |
| A→B transport | Connect3s; socket response150s; exact payload persisted before send | Unchanged production. Proposed response210s for 195s worker; connect3s separately. Uncertain transport persists UNKNOWN_AMBIGUOUS on A; no new logical job |
| Reconciliation / A | Exact-job result lookup; job TTL600s | Same. If only transport response was lost and B committed success, exact signed result can reconcile before TTL. After B committed AMBIGUOUS, late thread success cannot overwrite it. After provider timeout, no guaranteed provider retrieval exists with current stateless path |
| Cancellation / expiry / publication | Cancellation requires B confirmation; A rejects result after local expiry | Unchanged. A cancellation/expiry blocks authoritative publication. B running work may finish after TTL; A still rejects it. Expiry is not proof provider never executed |
| Operator | Durable ambiguity is visible in execution evidence; dashboard B card is static | No new automatic scheduler/UI SLO claimed. Proposed review/triage at210s, exact-job reconciliation before600s, then blocked publication and explicit operator review |

The 180-second reasoning ceiling is an experimental allowance (about 1.78× the
observed completed maximum), not a measured p95. The sample is two completions and
three right-censored attempts. Production defaults remain 120/135/150; the new
195/210/600 model is validated as a budget but must be explicitly selected in a
later separately authorized full-chain test. Direct-B evaluation bypasses those
HTTP layers and is now bounded inside the adapter itself.

A permanently stuck SDK thread consumes bounded capacity until it ends or the
process restarts. It does not spawn unlimited workers; local capacity rejection
is terminal, pre-dispatch, and not counted as a provider call. It does not settle
the earlier ambiguous inference. No uncertain outcome becomes retry-safe.

## 5. QUALITY REMEDIATION

**Provenance:** the five errors were obs_01/obs_02→img_01.jpg,
obs_03→img_03.jpg and img_04.jpg, obs_04→img_03.jpg. Observation.frames means
slots; Frame.file means canonical filenames. The prompt already shows slots and
requires bidirectional links (§11.3). The Pydantic contract had list[str] for
Observation.frames, while Frame.slot was a closed Literal vocabulary.

1. The schema can prevent filenames in slots: both now share ImageSlot. It cannot
   generically enforce cross-array joins; semantic validation must still do that.
2. The semantic validator should deterministically reject inconsistency and
   already rejected every golden bad link. Regression also rejects a valid slot
   lacking the reverse link.
3. The weak-photo evaluator relayed a genuine contract violation, not an invented
   assumption. The executed request used canonical synthetic names; local-media
   mapping did not create this error. A's exact canonical/local translation was
   not exercised by direct-B golden and was not changed.
4. No prompt modification is required or justified by this mechanism.

**Evaluator:** retain immutable v1 scores. The release candidate accepts only the
bounded chickpea synonym and numerically equivalent yield units. Selected proven
wording/representation mismatches become HUMAN_PENDING findings with their
original expectation and pointer retained. They do not become automatic PASS;
quality credit is withheld (legacy numeric score 0 is a pending sentinel, not a
human score). The acceptance gate requires explicit finding adjudication.

**Economics:** the three rows are missing area, price and costs. The note says
calculation is impossible. REASONING_2.0 §8 explicitly allows a reason plus a list
of missing quantities. This is an EVALUATOR/RUBRIC false positive, not unsupported
factual assertion, overconfident inference or misuse of deterministic inputs.
Regression also sends an invented numeric economics row to unresolved review;
no rule automatically clears it. No human agronomic score was supplied.

**Deliberately unchanged:** prompts, source fixtures/images, SCORE/CROPCALC inputs,
privacy boundary, mapping rules, authoritative publication, cancellation and
expiry logic, production defaults and deployed releases. Free-text completeness
was not replaced by a brittle language parser or more prompt instructions.

## 6. HUMAN REVIEW STATUS

Two reasoning outputs: **HUMAN_PENDING**. Three others: **NO_OUTPUT**. The original
MD/CSV worksheets remain immutable. A new review copy links exact validated
outputs and source inputs; all seven scores are blank.

Dimensions: grounding/factuality, omissions, alternatives, limitations/uncertainty,
confidence calibration, usefulness, field safety/restraint. Anchored 1–5 scale;
each dimension must be ≥4, with a qualified named reviewer and source references.
Any score below4 requires claim, evidence, consequence and correction comments.
No averaging away failures; no unresolved material issue. Averages and fluent
prose cannot override a safety failure. FALSE_POSITIVE rubric adjudication is
separate from agronomic scoring.

## 7. P1.2B ACCEPTANCE GATE

All conditions are conjunctive. `evals.acceptance.acceptance_gate` emits BLOCKED
until evidence-backed attestations and every finding adjudication are supplied.
New automatic runs write a BLOCKED acceptance.json; infrastructure success cannot
silently become P1.2B PASS. No automatic human-score importer was introduced.

| Gate | Required evidence / pass condition |
|---|---|
| 1 Connectivity / adapter | Exact authorized release/model/effort, Responses strict schema, store=false, SDK retries0, sanitized smoke pass, correct call ledger |
| 2 Completion reliability | All10 golden attempts completed, 5 per stage, exactly1 attempt each, zero timeout/ambiguity/retry; report denominators and no claim of population reliability |
| 3 Structural validity | 10/10 pass on exact release schema; absent output is NR and fails completion |
| 4 Semantic validity | 10/10 pass, including all source-bound deterministic checks |
| 5 Evidence/provenance | Zero bad filenames, slots, observation links, manifest/revision/prompt/checksum or canonical/local provenance findings; direct-B scope clearly stated |
| 6 Deterministic preservation | Source-to-output inventory for dates/lag, counts, targets, unknowns, applicable yield/vegetation numbers and material assumptions; zero material loss or alteration; valid unit conversion accepted |
| 7 Unsupported claims | Zero confirmed unsupported claims; each automated or manual concern resolved with cited source and reviewer; unresolved blocks |
| 8 Human agronomy | Five available reasoning outputs reviewed; all7 dimensions≥4; no field-safety blocker; named reviewer, hashes, citations and failure comments |
| 9 Privacy/leak | Sanitized fixture and final artifact/log/process-scope scans pass; no production case; SDK/key/access remain B-only; recheck at authorized execution |
| 10 Ambiguity/retry | Hermetic deadline, late return, lost transport, restart, cancellation/expiry and no-retry tests pass; actual live ledger zero retries; ambiguity never cleared by elapsed time |
| 11 Cost/latency | Complete per-attempt usage/cost and latency, no unknown timeout cost in accepted run; stage budgets120/180s, SDK110/170s; proposed observed golden cost≤USD5; owner approves execution budget separately |

Original known golden cost is **USD0.7302688** across seven response-bearing
attempts; three ambiguous costs remain unknown. The separate smoke cost was
USD0.074528. These are recorded snapshot estimates, not newly verified prices.

For the next authorized direct-B run: one smoke plus at most10 golden calls,
concurrency1, safe retry off, max_output_tokens16000, gpt-5.6-sol medium,
store=false. A failed smoke stops golden. A missing output fails this gate; it is
not removed from denominators. USD5 is a proposed acceptance ceiling, not a
provider-enforced spend cap; the runner enforces call/token bounds. Ten successful
cases still do not prove production reliability or real-photo recognition.

A physical provider E2E and any production switch remain separately authorized
work. This report does not authorize either or start P1.2C.

## 8. CHANGES

| Files | Defect / evidence / invariant / regression |
|---|---|
| artifact_contracts.py | Golden filenames admitted into slots; shared ImageSlot prevents wrong vocabulary. Existing reverse-link checker retained. Two provenance regressions |
| llm_execution/deadlines.py; llm_execution/openai_provider.py | Direct SDK call had no independent wall wait. Bounded calls retain occupied capacity after deadline; ambiguous result never replaced. Deadline/capacity/timely-result/no-retry tests |
| evals/live_openai.py | Stage-specific measured experiment budgets, SDK margin, true pre-dispatch capacity accounting; review availability and source-linked worksheet |
| evals/contracts.py; evals/evaluator.py; fixtures/eval/suite.json | Proven alias/units, operational timeout classification, unexecuted metrics and wording/shape false positives. Explicit review findings retain acceptance blockers; no fixture source changed |
| evals/acceptance.py | Missing formal composite gate. Infrastructure-only, missing human review, ambiguity and unresolved findings cannot accept |
| docs/evals/HUMAN_RUBRIC.md | Blank worksheets lacked explicit seven-dimension decision protocol and NO_OUTPUT interpretation |
| docs/openai_adapter/P1_2B_R2_FORENSIC_AUDIT.md; P1_2B_SOL_LIVE_RUNBOOK.md; PROJECT_HANDOFF.md | Current decision boundary, evidence/classification, exact candidate and updated evaluation-only budget |
| tests/test_p1_2b_r2.py | Focused hermetic reproductions of each implemented defect mechanism and acceptance behavior |

New tests include filename-vs-slot rejection, valid-slot/reverse-link rejection,
three equivalent yield representations, four invalid/missing yield cases,
bounded crop aliases, retained late-call capacity, provider timeout with max3
executor attempts still making1 call, stage budgets, three invalid budgets,
timely result with SDK170/retries0, economics missing-input and invented-number
review blockers, infrastructure-only acceptance rejection, and provider-call
accounting for a capacity rejection. Existing physical Mock regression tests
cover lost response/reconciliation, restart ambiguity and expiry/cancellation.

## 9. REGRESSION

**640 passed, 0 failed, one existing Starlette deprecation warning, in 47.26s.**
Final release identifiers are recorded in the supplied RELEASE_STATE.json.
Command: `AGROPIPE_PYTHON=/Users/Ouroboros/AUTOMATIZATION/.venv/bin/python
./scripts/test.sh all -q` in the isolated candidate checkout. All provider
interactions in tests use fakes/replays; network integration uses local Mock
transport. No live provider or external service evaluation was run.

Baseline replay reproduced all10 original finding lists. Tests additionally prove
negative outcomes remain blocked. They do not establish Sol's future quality or
that the new reasoning ceiling will complete all cases.

## 10. GIT / RELEASE STATE

See RELEASE_STATE.json for exact commit SHA, parent, ahead/behind and clean-tree
verification after the full suite. The original remote main was verified as
5b15cc0098fffc2b73dfaaff82f27455a791bcd2. A release bundle and patch are supplied;
raw golden bodies, local runtime artifacts, credentials and test outputs are not
committed. No history rewrite, push, deployment or remote host modification.

## 11. OPEN RISKS

- Human agronomic review remains pending; this audit is not a qualified agronomic score.
- 180 seconds is a bounded experiment; completion distribution and timeout cost remain unknown.
- A late provider result after attempt ambiguity is discarded; remote computation/cost may continue. Bounded local capacity is not remote cancellation.
- The B outer timeout marks active owned work ambiguous. Queued cancellation and races retain existing behavior; direct-B evidence cannot establish full-chain timing.
- Legacy score/aggregate fields remain backward-compatible; NR/pending interpretation must use per-metric state and acceptance.json, never hard-pass rate alone.
- Some unobserved timeout-case rubric assumptions remain review candidates; do not treat their exact language/probability expectations as agronomic truth.
- Real-photo recognition, full provider E2E and production readiness are unproven. Stale off-host recovery freshness is a separate existing risk, not repaired here.

## 12. NEXT ACTION

**Request owner authorization for one new sanitized direct-B golden evaluation**
of this exact candidate, including one connectivity smoke and at most10 golden
calls, the documented stage budgets and zero retries. Separately authorize
installation of the exact candidate in an isolated B evaluation release if needed;
production B remains Mock. Do not execute based on this report alone.
