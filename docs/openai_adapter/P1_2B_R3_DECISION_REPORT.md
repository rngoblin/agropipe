# P1.2B-R3 — controlled GPT-5.6 Sol decision report

## 1. RESULT

**BLOCKED.** The exact candidate completed the authorized direct-B run without
timeout, ambiguity, retry, privacy failure or production impact. All ten golden
provider calls returned, but `reason-stale-evidence` failed semantic validation:
the probability rows for `Объект C · два имаго бабочек` were `40, 35, 10, 15`
instead of descending order. The response is therefore non-authoritative and
reasoning completion is 4/5. Formal P1.2B acceptance remains BLOCKED.

## 2. RELEASE

- Evaluated Git SHA: `a7e71d7c3a214447776983b45c54e3f9e2613a54`.
- Evaluation release: `/opt/agropipe/server-b/releases/a7e71d7c3a214447776983b45c54e3f9e2613a54`.
- Run: `/var/lib/agropipe-server-b/evals/sol-live-20260913-095649-r3`.
- Production B SHA/current: `e2c1255724ba78af832d8f4c456df5bacba60096`.
- Production provider: `mock`; service active/enabled; PID `51283` remained
  unchanged; production process had no OpenAI credential or proxy variables.
- Evaluation venv used `openai==3.8.0`; Server A still has no OpenAI SDK or
  process environment containing `OPENAI_*`. The evaluation key remained in the
  isolated B process and `/etc/agropipe/server-b/openai-eval.env`
  (`root:agropipe-b`, mode `0640`).
- Evaluation-time repository state: exact candidate, tracked tree clean,
  `main` ahead/behind `origin/main` = `1/0`.
- Installed archive SHA-256:
  `d608f135780e150b96c1b0b7e1a75f7f9907166b20e0861d37da2eb30e5ba1b4`;
  installed files matched the release archive.

## 3. SMOKE

| Item | Result |
|---|---|
| calls / attempts / retries | `1 / 1 / 0` |
| requested / returned model | `gpt-5.6-sol / gpt-5.6-sol` |
| API / persistence / output | Responses / `store=false` / strict JSON Schema |
| effort / concurrency | `medium / 1` |
| provider / total latency | `35.650 / 35.693 s` |
| input / output / cached tokens | `10,467 / 1,990 / 0` |
| estimated cost | `USD 0.081668` |
| structural / semantic | `PASS / PASS` |
| provenance / privacy | `PASS / PASS` |

The smoke used one sanitized synthetic JPEG, the exact release manifest and one
provider attempt. Its PASS was the only condition that allowed the golden suite
to start.

## 4. GOLDEN MATRIX

`Resp` means that OpenAI returned a response. `SDK/wall` is the configured
request/provider-attempt budget in seconds. `D` is deterministic/required-fact
preservation: `REVIEW` means only explicitly retained human-review mismatches;
`FAIL` means an omission or semantic failure. `UF` is an automated unsupported-
claim finding. All rows used one attempt and one provider call, with no
ambiguity or retry.

| Fixture | Stage | Resp | Provider / total s | SDK/wall | Tokens in/out/cached | Cost USD | Struct / semantic / hard | Unresolved findings | Provenance | D | UF | Amb | Att/calls |
|---|---|---|---:|---:|---:|---:|---|---|---|---|---:|---|---:|
| `ext-simple-grain` | extraction | yes | 54.340 / 54.419 | 110/120 | 16,202 / 3,128 / 9,178 | 0.0943272 | P / P / P | HR×2 | P | REVIEW | 0 | no | 1/1 |
| `ext-incomplete-silage` | extraction | yes | 65.284 / 65.371 | 110/120 | 16,200 / 3,855 / 9,178 | 0.1088592 | P / P / P | HR×2 | P | REVIEW | 0 | no | 1/1 |
| `ext-conflicting-dates` | extraction | yes | 61.296 / 61.372 | 110/120 | 13,892 / 3,658 / 9,178 | 0.0956872 | P / P / P | HR×3 | P | REVIEW | 0 | no | 1/1 |
| `ext-weak-photo-evidence` | extraction | yes | 65.596 / 65.673 | 110/120 | 13,892 / 3,950 / 13,889 | 0.0845676 | P / P / P | O×3 | P | FAIL | 0 | no | 1/1 |
| `ext-multiple-hypothesis-input` | extraction | yes | 59.425 / 59.497 | 110/120 | 13,892 / 3,595 / 13,889 | 0.0774676 | P / P / P | HR×3 | P | REVIEW | 0 | no | 1/1 |
| `reason-simple-grain` | reasoning | yes | 98.435 / 98.526 | 170/180 | 13,019 / 6,336 / 0 | 0.1787960 | P / P / P | HR×2 | P | PASS | 0 | no | 1/1 |
| `reason-no-lab-silage` | reasoning | yes | 97.607 / 97.666 | 170/180 | 13,053 / 6,598 / 8,080 | 0.1550840 | P / P / P | HR×3, UF×1 | P | PASS | 1 | no | 1/1 |
| `reason-multiple-hypotheses` | reasoning | yes | 132.630 / 132.686 | 170/180 | 12,376 / 8,162 / 8,080 | 0.1836560 | P / P / P | O×3 | P | FAIL | 0 | no | 1/1 |
| `reason-stale-evidence` | reasoning | yes | 136.900 / 136.945 | 170/180 | 12,376 / 7,829 / 12,373 | 0.1615412 | P / **F** / **F** | semantic×1 | P | FAIL | 0 | no | 1/1 |
| `reason-deterministic-constraints` | reasoning | yes | 91.634 / 91.694 | 170/180 | 13,019 / 5,916 / 13,016 | 0.1235384 | P / P / P | O×2 | P | PASS | 0 | no | 1/1 |

## 5. COMPLETION & TIMEOUTS

- Attempted/provider responses: `10/10`; authoritative successful outputs:
  `9/10`.
- Extraction: `5/5` successful; reasoning: `4/5` successful plus one
  response-bearing `invalid_output`.
- Timeouts `0`; ambiguous `0`; retries `0`; unexpected calls `0`.
- Structural: `10/10`; semantic: `9/10`.
- Hard evaluator state: extraction `5/5`, reasoning `4/5`, total `9/10`.
- Unresolved machine findings: `25` = 15 human-review, 8 omissions,
  1 unsupported-claim/hallucination classification and 1 semantic failure.

The historical three reasoning timeouts disappeared under the experimental
180/170-second wall/SDK budgets. The missing authoritative output is a semantic
completion failure, not an agronomic score of zero.

## 6. QUALITY

- **Provenance:** PASS. All 11 attempt/request/provider-response references
  exist; all ten accepted outputs including smoke match their recorded SHA-256.
  The invalid reasoning attempt correctly has no accepted artifact.
- **Observation frames:** PASS. The five extraction outputs pass the existing
  bidirectional frame checker. `Observation.frames` contains only `ImageSlot`
  values; canonical filenames remain in `frames[].file`.
- **Yield:** PASS for the exercised valid conversion. `7,509–10,160 т/га` was
  accepted as equivalent to the deterministic bounds. The 640-test suite still
  rejects changed, partial or absent ranges.
- **Evaluator wording:** selected synonym/representation differences now remain
  visible as HUMAN_PENDING instead of becoming silent PASS or hard failure.
  The evaluator is therefore less brittle without becoming permissive.
- **Economics:** missing-input explanations with empty rows were not classified
  as hallucinated economics. The hermetic regression still leaves an invented
  numeric economics row unresolved.
- **Unsupported claim concern:** `reason-no-lab-silage:no-protection` remains
  unresolved. The output supplied a null protection row and explicitly said
  chemical protection was unsupported; this looks like an exact-shape false
  positive rather than an invented treatment, but no human/reviewer
  adjudication was supplied, so the gate does not clear it.
- **Material omissions:** three in `ext-weak-photo-evidence`, three in
  `reason-multiple-hypotheses`, and two in
  `reason-deterministic-constraints`.
- **New blocking defect:** the provider produced a structurally valid but
  semantically unsorted probability row in `reason-stale-evidence`.

Full hermetic regression on the exact candidate after the run:
`640 passed, 0 failed` in `47.79 s`, with one existing Starlette deprecation
warning and no provider calls.

## 7. R1 → R3 COMPARISON

| Metric | R1 golden | R3 golden |
|---|---:|---:|
| extraction provider responses | 5/5 | 5/5 |
| extraction authoritative completion | 5/5 | 5/5 |
| reasoning provider responses | 2/5 | 5/5 |
| reasoning authoritative completion | 2/5 | 4/5 |
| timeout / ambiguous | 3 | 0 |
| structural pass | 7/10 | 10/10 |
| semantic pass | 6/10 | 9/10 |
| hard pass | 4/10 | 9/10 |
| provenance failures | 5 bad observation/image links | 0 |
| omissions | 17 | 8 |
| hallucination/unsupported flags | 1 | 1 unresolved representation-sensitive flag |
| unresolved findings | historical hard/omission findings | 25 retained; 1 semantic blocker |
| mean extraction total latency | ~55.970 s | 61.266 s |
| reasoning response latency | ~97–101 s, n=2 | 91.694–136.945 s, mean 111.503 s, n=5 |
| known golden cost | USD 0.7302688 + 3 unknown timeout costs | USD 1.2635244, complete usage |

R2 removed the three deadline failures and the five bad provenance links. The
wider sample also exposed a new ordering failure at 136.945 seconds. Wording
mismatches are now reviewable findings, while genuine omissions and invented
economics remain uncleared; the evaluator became more precise but still has at
least one null-row representation concern.

## 8. COST & LATENCY

- Golden tokens: input `137,921`, output `53,027`, cached input `96,861`.
- Golden estimated cost: `USD 1.2635244`.
- Smoke + golden tokens: input `148,388`, output `55,017`, cached input
  `96,861`; estimated cost `USD 1.3451924`, below the `USD 5.00` operational
  ceiling.
- Extraction mean provider/total latency: `61.188 / 61.266 s`; range total
  `54.419–65.673 s`.
- Reasoning mean provider/total latency across all five returned responses:
  `111.441 / 111.503 s`; range total `91.694–136.945 s`.
- The four successful reasoning outputs averaged `105.143 s`; the invalid
  response consumed `136.945 s`.
- Total provider/attempt time including smoke: `898.796 / 899.541 s`.

Costs use the evaluated snapshot `USD 4.00/M` input, `0.40/M` cached input and
`20.00/M` output, verified against the official GPT-5.6 Sol model page.

## 9. ACCEPTANCE GATE

The formal `evals.acceptance.acceptance_gate` was run with evidence references
and without adjudications or a human-score bypass.

| # | Gate | State | Evidence / reason |
|---:|---|---|---|
| 1 | connectivity / adapter | PASS | exact smoke, returned model, ledger and settings |
| 2 | completion reliability | **FAIL** | one golden `invalid_output`; 9/10 authoritative |
| 3 | structural validity | PASS | 10/10 |
| 4 | semantic validity | **FAIL** | 9/10; unsorted probability row |
| 5 | evidence / provenance | PASS | reference and SHA audit; frame checker 5/5 |
| 6 | deterministic preservation | **FAIL** | no authoritative output for one reasoning case; omissions remain |
| 7 | unsupported claims | **HUMAN_PENDING** | one unresolved automated finding |
| 8 | human agronomy | **HUMAN_PENDING** | four outputs; one NO_OUTPUT; no scores |
| 9 | privacy / leak | PASS | pre-scan and final scan PASS; no client/production case |
| 10 | ambiguity / retry | PASS | 0 ambiguity, 0 retry, exactly 11 calls with smoke |
| 11 | cost / latency | PASS | complete usage; USD 1.3451924; no timeout |

The additional `all_findings_resolved` guard is FAIL with all 25 findings still
visible. Formal status: **BLOCKED**.

## 10. HUMAN REVIEW PACKAGE

A complete five-output package cannot be created because
`reason-stale-evidence` has `NO_OUTPUT`. The generated `human_review.md` and
`human_review.csv` correctly leave all seven score dimensions blank, expose
exact output/evidence paths for the other four reasoning cases, and mark the
failed case `NO_OUTPUT — not scorable`. The complete sanitized run bundle is
`sol-live-20260913-095649-r3.tar.gz`; its SHA-256 is
`016c07b2958da7c01c86bcf934a89fd3ac390d359d9e0cc1d89c61c953e6fa80`.

## 11. OPEN RISKS

- A structurally valid Sol response can violate the required descending
  probability ordering and become non-authoritative after a long provider call.
- Eight detected omissions and one representation-sensitive unsupported-claim
  finding remain unresolved.
- Qualified agronomic review cannot cover all five reasoning cases because one
  has no accepted output.
- This run used sanitized synthetic fixtures directly on B; it does not prove
  real-photo quality or full A→B→OpenAI→B→A behavior.
- The maximum observed reasoning latency was 136.945 seconds. It fits the
  experimental 180-second budget but leaves limited evidence about tail
  reliability beyond ten golden calls.

## 12. NEXT ACTION

Prepare one new remediation candidate that provenance-records and
deterministically canonicalizes each hypothesis list by descending probability
without changing values or ties, with regressions that continue to reject bad
sums, values and references; do not run another live evaluation until the owner
separately authorizes it.
