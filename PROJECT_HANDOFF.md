# AUTOMATIZATION — canonical project handoff

Snapshot date: 2026-09-13. This is the canonical current-state entry point for
a new orchestrator, not a history. Recheck runtime before deployments,
destructive actions, live provider calls, approvals or delivery.

## 1. Executive summary

AUTOMATIZATION accepts agronomic materials from MAX, keeps identity and
authoritative state on Server A, performs deterministic processing and report
publication, and delegates only privacy-cleared LLM work to Server B.

Working now: durable authenticated ingress; immutable/atomic case state;
geo/weather/SCORE/CROPCALC; HTML/PDF publication; exact approval/delivery;
owner-bound TEST flow; physical WireGuard+mTLS+HMAC A↔B transport; durable B
execution; provider-neutral Mock/OpenAI executor; controlled Sol evaluation.

Current stage: **P1.2B-R4 remediation is
READY_FOR_AUTHORIZED_REEVALUATION**. Exact candidate
`2a86b45403a2f513ede04c2751e7f9a6580f8412` adds predeclared deterministic
hypothesis ordering, raw/normalized transformation provenance, corrected
no-treatment semantics and evidence-based evaluator rules. Offline replay of
all ten immutable R3 provider responses produced 10/10 structural, 10/10
semantic and 10/10 authoritative outputs, with zero omissions, zero unsupported
claim findings and one HUMAN_PENDING confidence-calibration question. Historical
R3 remains BLOCKED; counterfactual acceptance also remains BLOCKED until human
review. See `docs/openai_adapter/P1_2B_R4_DECISION_REPORT.md`. No live call,
production inference, provider switch, deployment or full-chain provider E2E
occurred. B production/default provider remains `mock`; P1.2C and production
OpenAI are not ready or authorized.

## 2. Current architecture

```text
MAX
  → Server A (RF): durable ingress, identity, original media, case state
  → deterministic geo/weather/SCORE/CROPCALC
  → privacy clearance and sanitization
  → WireGuard → mTLS HTTPS → directional HMAC
  → Server B (Armenia): durable provider-neutral execution
  → Mock OR explicitly authorized OpenAI provider
  → structural + semantic validation + provenance
  → signed result → Server A authoritative publication
  → operator review → exact approval → operator-triggered delivery
```

Do not confuse the planes: production B is on Mock; live Sol evaluation used an
isolated direct-B runner and sanitized synthetic fixtures. It was not a full
A→B→OpenAI→B→A provider E2E. Dashboard does not switch providers automatically.

## 3. Server A — authoritative application plane

| Fact | Current value |
|---|---|
| jurisdiction | operator-confirmed RF |
| deployed application SHA | `e2c1255724ba78af832d8f4c456df5bacba60096` |
| OS/resources | Ubuntu 26.04.1 LTS, x86-64, 4 vCPU, 7.7 GiB RAM |
| disk/time | 77 GiB root, about 72 GiB free; UTC; NTP synchronized |
| WireGuard | `10.77.0.1/32` |
| services | bot, dashboard, nginx and `wg-quick@wg0`: active + enabled |
| local health | bot HTTP 200; dashboard HTTP 303 auth redirect, expected |
| delivery loop | heartbeat fresh; mutation/SENDING/STUCK all 0 |

### Ingress and case state

- Ingress SQLite: schema 2, WAL, synchronous 2 (`FULL`).
- Events: accepted total 7, processed 7, pending/processing 0/0.
- Failures 0/0; duplicates/conflicts/requeues 0/0/0.
- Scanner: PASS; cases 1, drafts 0, findings 0.
- External ACK occurs only after authenticated SQLite commit.

### Dashboard and delivery

Authenticated dashboard supports queue views, safe search, case/artifact
inspection, report/bundle privacy review, exact approval, CLIENT send,
`TEST_OWNER_ONLY`, hold/resume, archive/restore, notes, ambiguity reconciliation
and system diagnostics. Mutations require auth, CSRF, confirmation, current
state token and audit-start-before-change; stale commands conflict. Bulk
approve/send/delete is absent.

`AUTO SEND = DISABLED`. Send readiness is derived, never edited. The Server B
card is currently static and may show `NOT_CONFIGURED`; B's private mTLS
readiness endpoint, not that UI label, is authoritative.

### Backup

- Local cases backup: healthy, about 0.2 h old at snapshot.
- Off-host encrypted recovery: **STALE/unsafe**, about 119 h old.
- Destination class: `operator_mac_off_host`.

Refresh off-host verification before calling disaster-recovery freshness green.
Runtime secrets remain a separate recovery input.

### Provider blindness and required egress

All three controls were rechecked: OpenAI SDK absent from A venv; OpenAI
credentials/config absent from bot/dashboard application scope and process
environments; TCP/443 rejected for all four current `api.openai.com` answers.
Zero provider addresses were unexpectedly reachable.

Current application checks returned HTTP 200 for authenticated read-only MAX
`GET /me`, Open-Meteo geocoder, archive weather and historical forecast.
A→B private mTLS readiness passed. No OpenAI request was made in this audit.

### Checkout caveat

A is on `main` at the exact deployed SHA but has pre-existing runtime-local
changes: modified tracked `geo_cache.json` plus four untracked public
certificate files. Preserve them and never use `git add .` on A.

## 4. Server B — isolated execution plane

| Fact | Current value |
|---|---|
| jurisdiction | operator/provider-confirmed Armenia |
| host | KVM VPS; Ubuntu 24.04.4 LTS; x86-64 |
| resources | 4 vCPU, 5.8 GiB RAM, 69 GiB disk, about 61 GiB free |
| time/network | Asia/Yerevan, NTP synchronized; WG `10.77.0.2/32` |
| listener | only `10.77.0.2:8443` |
| deployed SHA | `e2c1255724ba78af832d8f4c456df5bacba60096` |
| services | `agropipe-server-b` and `wg-quick@wg0`: active + enabled |
| provider | **`mock` production/default** |

Active release link resolves to the exact SHA directory. Archive SHA-256 is
`497e019aecbf4bd2b20de0eea844b490e76a1888b02b18af77528ba00dad2c91`;
base B requirements SHA-256 is
`1bd1ae072872375cde7ba9544d219b6fb99fb41f176d623b87b39ed360065d27`.
Observed WG handshake age was 36 s; B journal had no warning-or-higher entry in
the last hour.

### Security and readiness

- WireGuard + TLS 1.2+ mutual authentication + directional HMAC.
- Service runs non-root as `agropipe-b`.
- Server key/HMAC: restricted `root:agropipe-b 0640`.
- Evaluation key: `/etc/agropipe/server-b/openai-eval.env`, same restricted
  ownership/mode; not loaded into production service.
- Production process has no OpenAI credential or proxy.
- OpenAI SDK `3.8.0` is confined to the B release-local optional environment.
- `/health/ready`: ready, exact release, provider Mock.
- SQLite: `quick_check=ok`, WAL, FULL, schema 1.
- Protocols: job 1.1, result 1.0, envelope 1.0, privacy `agro.privacy/v1.0`.

Production B DB: 43 jobs (25 succeeded, 2 ambiguous, 9 cancelled, 7 expired),
27 attempts (25 succeeded, 2 ambiguous), 5 nonces, 0 tombstones. The isolated
direct-B golden runner did not use this DB. B is not authoritative case storage.

Provider selection is explicit and fail-closed; no silent Mock/OpenAI fallback.
Live evaluation loads the key into its separate process only.

## 5. Privacy and jurisdiction invariants

Remain on A: MAX/chat/delivery identifiers; client/farm/field/operator identity;
local case ID/paths; credentials; original names/media/EXIF/GPS/precise
coordinates; A-only media mapping; authoritative case/publication/approval/
delivery state.

May cross A→B only after exact privacy clearance: opaque job identity;
allowlisted agronomic intake and coarse place/date; redacted transcript;
stage-required validated extraction/SCORE/CROPCALC/refbook; re-encoded JPEGs;
prompt/schema/revision/integrity evidence.

Media is bounded and JPEG-reencoded with EXIF/GPS removed. Provider filenames
are fixed safe slots or `img_NN.jpg` / `media_NNN.jpg`; local names never cross.
A translates returned frames only through its persisted exact mapping.
Provider requests enforce `store=false`. The OpenAI key is B-only.

## 6. Persistence, recovery and ambiguity invariants

- Ingress is durable before ACK; exact duplicates do not duplicate intake.
- Case writes are atomic and locked; business mutations use CAS.
- `publication.json` binds `case.json` and every rendered artifact hash.
- Approval binds exact revision and PDF SHA; new publication supersedes it.
- Delivery uses immutable spool and one bound attempt; no blind ambiguous retry.
- Provider timeout/reset/ambiguous 5xx becomes `AMBIGUOUS`, never auto-retried.
- B commits the signed result before success; exact duplicate returns durable
  pending/result state, conflicting reuse is rejected.
- B restart converts orphaned `running` to `ambiguous`, not a new inference.
- A persists the exact remote job and reconciles uncertain transport.
- A accepts only matching prompt/schema/revision/manifest/attempt/job/checksum
  and canonical/local mapping provenance.
- Cancellation/expiry prevents authoritative publication.

## 7. Dashboard delivery policy

- CLIENT: exact current publication, operator approval, explicit send.
- TEST: classification TEST, `TEST_OWNER_ONLY`, trusted owner/admin, exact
  originating owner chat, exact revision/PDF and explicit confirmation.
- TEST cannot use CLIENT delivery or arbitrary recipient; CLIENT cannot use TEST.
- Neither policy auto-sends; ambiguity or prior SENT blocks blind resubmission.

## 8. LLM execution architecture

`LLMExecutor` is provider-neutral. `LLMRequest` binds stage, inputs, prompt,
schema and generation; `LLMAttempt` records one provider interaction;
`LLMResult` records validated output, usage and provenance; human correction is
separate append-only evidence.

Extraction uses intake, optional transcript and sanitized JPEGs. Reasoning uses
validated extraction, SCORE, CROPCALC and optional refbook. Geo/weather/timing
remain deterministic A inputs. JSON parsing, Pydantic structure, deterministic
reasoning normalization, stage semantic checks and provenance all gate
acceptance. Reasoning keeps immutable raw structured output, canonical output
and transformation evidence separately. Hypothesis rows sort by descending `p`;
equal values retain provider order, and any non-order mutation fails closed.
Providers: Mock and OpenAI.

## 9. OpenAI adapter

- B-only optional `openai==3.8.0`; Responses API only.
- P1.2B model `gpt-5.6-sol`, effort `medium`.
- Strict JSON Schema Structured Outputs; `store=false`, `stream=false`.
- Truncation disabled; SDK retries 0. R3 evaluation budgets were extraction
  wall/SDK `120/110 s` and reasoning wall/SDK `180/170 s`.
- Exact returned model required; safe scalar IDs/usage retained as provenance.
- No SDK objects, provider bodies, prompts or raw errors in logs.
- No invented provider idempotency; ambiguous outcomes remain ambiguous.

## 10. P1.1 status

**PASS — physical Server B Mock staging accepted.** Physical transport,
validation, duplicate/replay, cancellation/expiry, lost response, restart,
worker-loss ambiguity, reboot, rollback and backpressure were exercised. Current
readiness reconfirms exact release and Mock.

## 11. P1.2A status

**PASS — OpenAI adapter implemented and accepted.** It is isolated to B, reuses
existing executor/contracts/validators and preserves structured output,
statelessness, exact-model evidence, zero SDK retry and ambiguity semantics.

## 12. P1.2B connectivity smoke

**PASS.** B evidence:
`/var/lib/agropipe-server-b/evals/sol-live-20260913-095649-r3`.

- Exact R2 candidate; synthetic fixture privacy PASS; production case unused.
- Calls/attempts/retries 1/1/0; Responses; strict schema; `store=false`.
- Exact returned `gpt-5.6-sol`; effort medium.
- Structural, semantic, image mapping, provenance and leak scan: PASS.
- Tokens: input 10,467; output 1,990; cached 0.
- Provider/total latency: 35.650/35.693 s.
- Estimated cost: USD 0.081668.

This proves connectivity/adapter behavior, not production agronomic quality.

## 13. P1.2B golden evaluation and R4 replay

**RESULT: BLOCKED; infrastructure completed, one semantic output failure.**
B evidence: `/var/lib/agropipe-server-b/evals/sol-live-20260913-095649-r3`.

Controls: exact release; sanitized synthetic direct-B fixtures; 5 extraction +
5 reasoning; 10/10 calls; 10 attempts; retries 0; concurrency 1; hard budget 10;
Responses, strict schema, `store=false`; privacy/leak scan PASS; production paths
absent; production case unused; B production provider remained Mock.

### Extraction

| hard | structural | semantic | hallucinations | omissions | mean total | mean cost |
|---:|---:|---:|---:|---:|---:|---:|
| 5/5 | 5/5 | 5/5 | 0 | 3 | 61.266 s | USD 0.092182 |

Mean provider latency was 61.188 s; privacy findings 0. All five extraction
artifacts pass the bidirectional frame checker, and no `Observation.frames`
contains a canonical filename. Three omissions remain in
`ext-weak-photo-evidence`; ten other wording/representation mismatches remain
HUMAN_PENDING rather than being silently accepted.

### Reasoning

| hard | structural | semantic | timeouts | hallucinations | omissions | known mean cost |
|---:|---:|---:|---:|---:|---:|---:|
| 4/5 | 5/5 | 4/5 | 0/5 | 1 | 5 | USD 0.160523, n=5 |

All five provider responses returned within 180 seconds, with no ambiguity or
retry. Four became authoritative. `reason-stale-evidence` was structurally
valid but semantic validation rejected the Object C probabilities `40, 35, 10,
15` because they were not descending. Five omissions remain across two accepted
outputs. `reason-no-lab-silage:no-protection` is still an unresolved automated
unsupported-claim finding; it appears representation-sensitive but has no
reviewer adjudication.

### R4 offline counterfactual

The exact R4 candidate replayed all ten immutable R3 provider responses without
OpenAI calls. Result: 10/10 structural, 10/10 semantic, 10/10 authoritative,
zero omissions and zero unsupported-claim findings. `reason-stale-evidence`
was canonically transformed from `40,35,10,15` to `40,35,15,10`; full row
content and probabilities were preserved and input/output hashes recorded.
Only `ext-weak-photo-evidence:adult-confidence-capped` remains HUMAN_PENDING.
Formal replay status is BLOCKED solely because qualified human review is not
complete. This does not change the historical R3 result.

## 14. Cost picture

Golden estimated cost is USD 1.2635244. Smoke plus golden is USD 1.3451924,
below the authorized USD 5.00 operational ceiling. One sequential extraction +
reasoning pair projects to min/mean/max USD 0.201006/0.252705/0.292515. All R3
usage is known; there are no unknown timeout costs.

## 15. Timeout finding

The experimental reasoning wall/SDK budgets of 180/170 seconds removed all three
historical timeouts. R3 reasoning responses took 91.694–136.945 seconds, mean
111.503 seconds. This ten-case run demonstrates completion under the experiment;
it does not establish a production tail-latency SLO or authorize production
deadline changes.

## 16. Human review

**INCOMPLETE / PENDING.** Worksheets on B are inside the R3 run directory.
Five reasoning rows exist; 4/5 have accepted outputs and
`reason-stale-evidence` is correctly `NO_OUTPUT`, not score zero. A qualified
reviewer cannot complete the five-output review until a future authorized run
produces the missing valid output. No agronomic score was assigned.

## 17. Evaluator and evidence limitations

- Synthetic evidence cards do not establish broad field-photo recognition.
- Direct-B golden is not full physical provider E2E.
- Hallucination detector/rubric does not replace a human.
- Omission causes must be proven before prompt/schema/validator/evaluator edits.
- R4 offline replay has one HUMAN_PENDING confidence-calibration finding; a
  qualified reviewer has not scored the five reasoning outputs.
- Structural/semantic PASS does not guarantee report usefulness.

## 18. Production TEST case `2026-09-08_001`

- Classification TEST; scanner issues none; publication COMMITTED.
- Revision: `83ec4b3160048607de061fcbb28581e1b566afc087432f22864cff0574e5412b`.
- PDF SHA-256: `6333823f491bb77e9f37f07c6933c088b035337bbd28328299b033bd2090210e`.
- Approval CURRENT, exact revision/PDF, policy `TEST_OWNER_ONLY`.
- Destination is bound to originating owner chat; identifier omitted here.
- Derived state `READY_TO_SEND_TEST`; delivery attempts 0.
- SEND_REQUESTED/SENDING/SENT/STUCK all absent; PDF not delivered.
- Case was not used in smoke/golden.

This handoff authorizes no case action. Delivery still needs a separate explicit
operator action on the exact approved PDF.

## 19. Current readiness matrix

| Area | Status |
|---|---|
| Server A foundation | READY |
| A↔B transport | READY |
| Privacy/jurisdiction | READY for sanitized evaluation |
| OpenAI adapter connectivity | READY |
| Sol extraction production quality | NOT READY |
| Sol reasoning production quality | NOT READY |
| P1.2B | R4 READY_FOR_AUTHORIZED_REEVALUATION; historical acceptance BLOCKED |
| P1.2C | NOT READY |
| Production OpenAI switch | NOT READY |

Stale off-host backup is a separate operational warning, not green DR evidence.

## 20. Current P1.2B open problems

1. A new authorized live run has not evaluated R4 model behavior; offline replay
   proves contract behavior only for the ten saved R3 responses.
2. `ext-weak-photo-evidence:adult-confidence-capped` remains HUMAN_PENDING:
   `confidence=0.94` for top-only evidence requires expert calibration review.
3. Qualified five-output agronomic review and all seven score dimensions remain
   pending; offline replay never fills them automatically.
4. The experimental 180/170-second reasoning budgets passed R3 but do not
   establish production tail reliability.
5. Real-photo quality and full physical provider E2E remain unproven.

R4 closes the proven ordering, evaluator representation and no-treatment
contract mechanisms on immutable evidence. Closed R2/R3 findings are not
reopened without new contradictory evidence.

## 21. Next milestone

R4 exact candidate is
`2a86b45403a2f513ede04c2751e7f9a6580f8412`. Full hermetic regression:
**656 passed, 0 failed in 48.12s**, one existing Starlette deprecation warning.
Final offline replay: 10/10 structural, 10/10 semantic, 10/10 authoritative,
provider calls 0, source archive unchanged. No production release changed.

Next: request owner authorization for one P1.2B-R5 sanitized live reevaluation.
Do not run it without that separate authorization. The 180s ceiling remains
experimental. Production deadlines remain 120/135/150s; 195/210/600s is only a
proposed full-chain worker/read/TTL model.

P1.2B PASS requires all eleven conjunctive gates in the forensic report, including
all ten completed valid outputs, evidence integrity, deterministic preservation,
no unsupported claims, qualified human review, privacy and no ambiguous retries.
A machine hard-pass rate alone is insufficient; new runs write acceptance.json
as BLOCKED until reviewed attestations are supplied.

### R3 retained evidence

- Server B run: `/var/lib/agropipe-server-b/evals/sol-live-20260913-095649-r3`.
- Sanitized bundle SHA-256:
  `016c07b2958da7c01c86bcf934a89fd3ac390d359d9e0cc1d89c61c953e6fa80`.
- Decision matrix: `docs/openai_adapter/P1_2B_R3_DECISION_REPORT.md`.
- Calls: exact 1 smoke + 10 golden, zero retry; do not rerun this evaluation.
- Out of scope remains production-case inference, provider switch, live
  full-chain E2E, delivery and P1.2C unless separately authorized.

### R4 retained evidence

- Candidate SHA: `2a86b45403a2f513ede04c2751e7f9a6580f8412`.
- Decision report: `docs/openai_adapter/P1_2B_R4_DECISION_REPORT.md`.
- Compact replay evidence:
  `docs/openai_adapter/evidence/P1_2B_R4_R3_OFFLINE_REPLAY.json`.
- Saved R3 replay used zero provider calls and did not modify the source archive.

## 22. Do-not-regress list

- No OpenAI SDK/key/config/call on A; no raw identity or original media metadata
  on B/provider; no privacy-clearance bypass.
- No blind retry of ambiguous inference/delivery and no arbitrary TEST recipient.
- No provider switch or live call without explicit owner authorization.
- No automatic send or direct MAX API bypass; preserve exact artifact binding.
- No hotpatch outside Git/exact release; never sweep A runtime files into Git.
- Never use production case `2026-09-08_001` as evaluation fixture.
- No P1.2C before renewed P1.2B acceptance.

## 23. Deployed baseline and regression history

Deployed application baseline, unchanged by the evaluated R4 candidate:

- evaluated local candidate:
  `2a86b45403a2f513ede04c2751e7f9a6580f8412`;
- candidate-time ahead/behind `4 0`; tracked tree clean before the docs commit;
- A deployed SHA and B production SHA:
  `e2c1255724ba78af832d8f4c456df5bacba60096`.

Full hermetic regression on the candidate:
`./scripts/test.sh all -q` → **656 passed, 0 failed in 48.12 s**, with one
known Starlette `TestClient` deprecation warning and no external provider calls.

The R4 candidate remains undeployed as production. A docs-only successor records
this R4 result; resolve current local HEAD with `git rev-parse HEAD` and
do not confuse it with the evaluated release SHA. A/B stay on the application
SHA above until separately authorized deployment; do not deploy only to align a
documentation commit.

## 24. Canonical documents

1. `PROJECT_HANDOFF.md` — current status/decision boundary.
2. `RUNBOOK.md` — manual pipeline mechanics; old status prose is noncanonical.
3. `docs/server_boundary/DATA_OWNERSHIP.md`.
4. `docs/server_boundary/DEPLOYMENT_TOPOLOGY.md`.
5. `docs/server_boundary/TRANSPORT.md`.
6. `docs/server_boundary/RECOVERY.md`.
7. `docs/server_b_staging/P1_1_PHYSICAL_DEPLOYMENT_RUNBOOK.md`.
8. `docs/llm_execution/EXECUTION_CONTRACT.md`.
9. `docs/openai_adapter/P1_2A_ADAPTER.md`.
10. `docs/openai_adapter/P1_2B_SOL_LIVE_RUNBOOK.md`.
11. `docs/openai_adapter/P1_2B_R2_FORENSIC_AUDIT.md`.
12. `docs/openai_adapter/P1_2B_R3_DECISION_REPORT.md`.
13. `docs/openai_adapter/P1_2B_R4_DECISION_REPORT.md`.
14. `docs/state_atomicity/STATE_MODEL.md`.
15. `docs/dashboard_v3/CASE_CONTROL_MODEL.md`.
16. `docs/webhook_ingress/ACK_CONTRACT.md`.
17. `docs/offhost_backup/DISASTER_RECOVERY.md` and
    `docs/regression_gate/README.md`.

Old task/context files and `P1_2B_ASTRA_AUDIT.md` /
`P1_2B_SOL_EVALUATION.md` are archive/reference only; they do not override this
snapshot or runtime.

## 25. Instructions for next orchestrator

- Treat this handoff as current snapshot, then verify runtime before action.
- Do not reopen accepted stages without a reproduced defect.
- Distinguish hermetic tests, physical Mock acceptance, direct-B provider
  evaluation and full provider E2E; never report one as another.
- Treat evaluator output as evidence, not human agronomic judgment.
- Preserve privacy, exact artifact binding and ambiguity guarantees.
- Live OpenAI calls and MAX delivery require explicit owner authorization.
- Next action: request separate owner authorization for one P1.2B-R5 sanitized
  live reevaluation; do not execute it autonomously.
- Do not start P1.2C.
