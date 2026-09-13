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

Current stage: **P1.2B-R2 release candidate prepared for authorized reevaluation**.
Connectivity passed; the immutable golden remains FAIL. All 10 finding lists
were reproduced offline. Proven schema/evaluator/deadline defects are remediated;
see `docs/openai_adapter/P1_2B_R2_FORENSIC_AUDIT.md` for the matrix and acceptance
gate. Human agronomic review is HUMAN_PENDING (2 outputs; 3 NO_OUTPUT).
B production/default provider remains `mock`. No deployment or live call occurred.
P1.2C and production OpenAI are not ready or authorized.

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
remain deterministic A inputs. JSON parsing, Pydantic structure, stage semantic
checks and provenance all gate acceptance. Providers: Mock and OpenAI.

## 9. OpenAI adapter

- B-only optional `openai==3.8.0`; Responses API only.
- P1.2B model `gpt-5.6-sol`, effort `medium`.
- Strict JSON Schema Structured Outputs; `store=false`, `stream=false`.
- Truncation disabled; SDK retries 0; evaluation timeout 120 s.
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
`/var/lib/agropipe-server-b/evals/sol-live-20260913-082908-smoke1`.

- Exact release; synthetic fixture privacy PASS; production case unused.
- Calls/attempts/retries 1/1/0; Responses; strict schema; `store=false`.
- Exact returned `gpt-5.6-sol`; effort medium.
- Structural, semantic, image mapping, provenance and leak scan: PASS.
- Tokens: input 10,257; output 1,675; cached 0.
- Provider/total latency: 33.430/33.486 s.
- Estimated cost: USD 0.074528.

This proves connectivity/adapter behavior, not production agronomic quality.

## 13. P1.2B golden evaluation

**RESULT: FAIL; evaluation completed; no systemic infrastructure blocker.**
B evidence: `/var/lib/agropipe-server-b/evals/sol-live-20260913-083739-golden`.

Controls: exact release; sanitized synthetic direct-B fixtures; 5 extraction +
5 reasoning; 10/10 calls; 10 attempts; retries 0; concurrency 1; hard budget 10;
Responses, strict schema, `store=false`; privacy/leak scan PASS; production paths
absent; production case unused; B production provider remained Mock.

### Extraction

| hard | structural | semantic | hallucinations | omissions | mean total | mean cost |
|---:|---:|---:|---:|---:|---:|---:|
| 3/5 | 5/5 | 4/5 | 0 | 11 | 55.970 s | USD 0.085298 |

Mean provider latency was 55.904 s; privacy findings 0.
`ext-conflicting-dates` was structure/semantic-valid but hard-failed: required
crop/conflict preservation and two limitations were missing.
`ext-weak-photo-evidence` structurally passed but semantically failed because
observation and reverse image-slot links were inconsistent. The three hard
passes still accumulated seven omissions.

### Reasoning

| hard | structural | semantic | timeouts | hallucinations | omissions | known mean cost |
|---:|---:|---:|---:|---:|---:|---:|
| 1/5 | 2/5 | 2/5 | 3/5 | 1 | 6 | USD 0.151890, n=2 |

Three requests became ambiguous at about 120 s with no output/retry. The two
completed outputs took about 97.3–101.0 s. Therefore 1/5 is not a clean measure
of intrinsic Sol quality; three cases never reached review. Still, one completed
output hard-failed with a hallucination/rubric finding and omissions, while the
sole hard pass also had three omissions. Privacy findings were 0.

## 14. Cost picture

Known full-case projection (one extraction + one reasoning): min USD 0.2020,
mean 0.2372, max 0.2751 — roughly USD 0.24–0.28. It excludes unknown usage/cost
of three ambiguous timeouts. At a report price from 5,000 RUB, cost is not the
current blocker; quality, completion reliability and reviewability are.

## 15. Timeout finding

The 120 s provider timeout is too close to normal observed Sol Medium reasoning:
completed outputs took 97–101 s and three hit the deadline. Do not blindly raise
one number. Design measured, bounded layers for SDK call, provider attempt,
executor, B outer deadline, A read/reconciliation and operator SLO while
preserving durable ambiguity and zero blind retry.

## 16. Human review

**CREATED / PENDING.** Worksheets on B:
`/var/lib/agropipe-server-b/evals/sol-live-20260913-083739-golden/human_review.md`
and the adjacent `human_review.csv`.
Five reasoning rows exist; only 2/5 have outputs. A qualified reviewer must score
grounding, omissions, alternatives, limitations, confidence and field safety.
Automated evaluation is not human agronomic review.

## 17. Evaluator and evidence limitations

- Synthetic evidence cards do not establish broad field-photo recognition.
- Direct-B golden is not full physical provider E2E.
- Hallucination detector/rubric does not replace a human.
- Omission causes must be proven before prompt/schema/validator/evaluator edits.
- Timeout cost is unknown; known suite cost is a lower bound.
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
| P1.2B | FAIL — remediation required |
| P1.2C | NOT READY |
| Production OpenAI switch | NOT READY |

Stale off-host backup is a separate operational warning, not green DR evidence.

## 20. Current P1.2B open problems

1. New 180s reasoning completion budget remains unvalidated by live evidence.
2. Qualified human review of two old outputs and all outputs of the next run.
3. Unresolved/prospective rubric adjudication; no automatic agronomic scoring.
4. Unknown cost and content of three historical ambiguous attempts.
5. Real-photo quality and full physical provider E2E remain unproven.

R2 closed the proven slot-vocabulary and evaluator classification defects and
added bounded provider waiting. It did not turn the historical golden into PASS.
Closed Astra findings are not reopened without new contradictory evidence.

## 21. Next milestone

R2 implementation is complete in this candidate. Resolve its exact SHA with
`git rev-parse HEAD`; this file cannot contain its own commit SHA. Full hermetic
regression: **640 passed, 0 failed in 47.26s**, one existing Starlette deprecation
warning. The source baseline had 619 tests; R2 adds 21 offline regressions. The original golden findings
above remain historical, not rewritten acceptance statistics.

Next: explicit owner authorization for one sanitized direct-B reevaluation,
with one smoke and at most ten golden calls, zero retries, extraction120/SDK110s,
reasoning180/SDK170s. No command should run merely because this candidate exists.
The 180s ceiling is experimental, not a measured p95. Production deadlines remain
120/135/150s; 195/210/600s is a proposed full-chain worker/read/TTL model only.

P1.2B PASS requires all eleven conjunctive gates in the forensic report, including
all ten completed valid outputs, evidence integrity, deterministic preservation,
no unsupported claims, qualified human review, privacy and no ambiguous retries.
A machine hard-pass rate alone is insufficient; new runs write acceptance.json
as BLOCKED until reviewed attestations are supplied.

### Audit scope and retained human-review follow-up


### P1.2B-R2 — Sol Quality & Timeout Remediation

1. Forensically review all 10 immutable golden outcomes.
2. Complete human review of the two available reasoning outputs.
3. Classify each finding as model/prompt/schema/validator/evaluator/fixture/
   timeout, allowing multiple proven contributors.
4. Reproduce validator/evaluator findings offline where possible.
5. Design measured layered timeouts with unchanged ambiguity semantics.
6. Change prompt/evaluator/fixture only after proving the respective defect.
7. Add hermetic regression for each proven code/contract defect.
8. Run full regression and prepare an exact clean release candidate.
9. Request separate authorization before another sanitized live evaluation.

Out of scope: production-case inference, provider switch, live full-chain E2E,
delivery and P1.2C unless separately authorized.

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

Historical deployed application baseline, unchanged by the R2 candidate:

- local HEAD/main/origin/main:
  `e2c1255724ba78af832d8f4c456df5bacba60096`;
- ahead/behind `0 0`; local tracked tree clean;
- A deployed SHA and B deployed SHA: exact same application release.

Full hermetic regression rerun on that tree: `./scripts/test.sh all -q` →
**619 passed, 0 failed in 46.89 s**, with one known Starlette `TestClient`
deprecation warning and no provider/network calls.

The pre-R2 handoff was a docs-only successor. The R2 candidate changes code and
documentation but remains undeployed. Its containing commit cannot be embedded in
its own bytes; resolve it with `git log -1 --format=%H -- PROJECT_HANDOFF.md`.
A/B stay on the application SHA above until separately authorized deployment;
do not deploy only to align a documentation commit.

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
11. `docs/state_atomicity/STATE_MODEL.md`.
12. `docs/dashboard_v3/CASE_CONTROL_MODEL.md`.
13. `docs/webhook_ingress/ACK_CONTRACT.md`.
14. `docs/offhost_backup/DISASTER_RECOVERY.md` and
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
- Next action: request explicit owner authorization for the R2 sanitized reevaluation.
- Do not start P1.2C.
