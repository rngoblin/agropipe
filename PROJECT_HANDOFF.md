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

Current stage: **P1.2B-R5 BLOCKED**. The one authorized sanitized direct-B live
reevaluation of exact candidate
`2a86b45403a2f513ede04c2751e7f9a6580f8412` is complete. Smoke passed; the
golden suite returned 10/10 provider responses with zero timeout, ambiguity and
retry, but only 9/10 outputs became authoritative. `ext-conflicting-dates`
was structurally valid and semantically rejected because `raw_tensions.a/b`
used descriptive phrases instead of existing observation IDs. Five of five
reasoning outputs are structurally and semantically valid, R4 normalization was
identity on all five, provenance failures are zero and unsupported active
recommendations are zero. A full blank human agronomic review package is ready,
but it cannot clear the machine blocker. See
`docs/openai_adapter/P1_2B_R5_DECISION_REPORT.md`.

Production remained unchanged: A and B stay on
`e2c1255724ba78af832d8f4c456df5bacba60096`; B production/default provider
is `mock`. No production inference, provider switch, deployment, full-chain
provider E2E, P1.2C or MAX delivery occurred. The R5 authorization is consumed;
any further live provider call requires new explicit owner authorization.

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

## 12. P1.2B R3 connectivity smoke (historical)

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

## 13. P1.2B golden evaluation, R4 replay and R5 reevaluation

Historical R3 remains BLOCKED: 10/10 provider responses, 9/10 authoritative
outputs, with one non-descending reasoning hypothesis list rejected. The R4
exact candidate replayed all ten immutable R3 responses without provider calls
and produced 10/10 structural, semantic and authoritative outputs; it proved the
stable descending normalization and evaluator/no-treatment remediation against
saved evidence.

### R5 live result

**RESULT: BLOCKED.** B evidence:
`/var/lib/agropipe-server-b/evals/sol-live-20260913-110940-r5`.

Controls: exact isolated release; sanitized synthetic direct-B fixtures; one
smoke followed by 5 extraction + 5 reasoning calls; 11 calls and attempts total;
retries 0; concurrency 1; Responses API; exact returned
`gpt-5.6-sol`; effort medium; strict schema; `store=false`;
privacy/leak PASS. B production provider remained Mock.

| Stage | provider responses | authoritative | structural | semantic | mean total | cost |
|---|---:|---:|---:|---:|---:|---:|
| extraction | 5/5 | 4/5 | 5/5 | 4/5 | 63.228 s | USD 0.4517088 |
| reasoning | 5/5 | 5/5 | 5/5 | 5/5 | 86.251 s | USD 0.7223540 |

`ext-conflicting-dates` used descriptions in `raw_tensions.a/b` where
the semantic contract requires existing observation IDs; classification MODEL,
confirmed blocking. Four reasoning evaluator findings were verified in their
actual downstream structured fields and classified as representation/evaluator
false positives. Confirmed omissions and unsupported active recommendations are
zero. All five protection arrays are empty.

Normalization artifacts exist for all five reasoning outputs: changed 0,
identity 5, semantic mutations 0. Provenance failures are zero on all ten golden
calls. Timeouts and ambiguous outcomes are zero. The formal 11-gate result is
BLOCKED because completion, semantic validity and run-level deterministic
preservation fail; human agronomy remains HUMAN_PENDING.

## 14. Cost picture

R5 golden cost is USD 1.1740628; smoke plus golden is USD 1.2527908, below the
USD 5.00 ceiling. Golden tokens: input 138,616, output 48,515, cached 97,417.
Including smoke: input 149,083, output 50,358, cached 97,417. Every authorized
call was used exactly once; no call was added to consume unused budget.

## 15. Timeout finding

R5 used the authorized extraction SDK/wall budgets 110/120 seconds and reasoning
170/180 seconds. All eleven provider calls returned inside budget; timeout 0,
ambiguity 0, retries 0. Golden mean provider/total latency was 63.125/63.228 s
for extraction and 86.185/86.251 s for reasoning. This direct-B run does not
establish a production tail-latency SLO or authorize production deadline
changes.

## 16. Human review

**INCOMPLETE / HUMAN_PENDING.** All five R5 reasoning outputs are valid, so the
full qualified agronomic review package was prepared with exact input
extraction, sanitized intake/media evidence, SCORE, CROPCALC, relevant refbook,
deterministic assumptions, raw/normalized/validated output, findings and
provenance hashes. All seven score dimensions and reviewer decisions remain
blank.

The package also keeps a separate extraction-level question:
`ext-weak-photo-evidence:adult-confidence-capped`. R5 returned confidence
0.98 on weak top-only evidence without underside or lab evidence. A qualified
reviewer must adjudicate it. Human review may proceed, but cannot remove the
independent `ext-conflicting-dates` machine blocker.

## 17. Evaluator and evidence limitations

- Synthetic evidence cards do not establish broad field-photo recognition.
- Direct-B golden is not full physical provider E2E.
- Structural/semantic validation and the evaluator do not replace a qualified
  human agronomic reviewer.
- R5 exercised only identity normalization; non-identity stable reorder remains
  established by R4 replay and regression tests, not by a new live output.
- The new raw-tensions defect is one observed MODEL output; its recurrence rate
  is unknown, and no rerun is authorized.
- The 180/170-second reasoning budgets remain experimental.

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
| Sol reasoning production quality | NOT READY; human review pending |
| P1.2B | R5 BLOCKED: 9/10 authoritative, one MODEL semantic failure |
| P1.2C | NOT READY |
| Production OpenAI switch | NOT READY |

Stale off-host backup is a separate operational warning, not green DR evidence.

## 20. Current P1.2B open problems

1. `ext-conflicting-dates:executor` is a confirmed blocking MODEL semantic
   finding: `raw_tensions.a/b` did not reference existing observation IDs.
2. Qualified agronomic review of all five reasoning outputs remains pending.
3. `ext-weak-photo-evidence:adult-confidence-capped` remains HUMAN_PENDING
   at confidence 0.98 for weak top-only evidence.
4. R5 did not live-exercise non-identity normalization.
5. Experimental deadlines do not establish production tail reliability;
   real-photo quality and full physical provider E2E remain unproven.

Four other R5 evaluator findings were technically closed as representation false
positives based on available downstream structured fields. Closed R4 findings
stay closed unless new contradictory evidence reproduces them.

## 21. Next milestone

Investigate and remediate `ext-conflicting-dates:executor` without changing
or rewriting immutable R5 evidence. Do not run a new live reevaluation until the
owner separately authorizes its exact scope and call budget. Qualified human
agronomic review may use the completed package, but its result does not clear the
machine blocker.

Do not start production deployment, provider switch, full provider E2E, P1.2C or
MAX delivery. P1.2B acceptance still requires all eleven conjunctive gates,
including 10/10 authoritative outputs and completed qualified human review.

### R3 retained evidence

- Server B run: `/var/lib/agropipe-server-b/evals/sol-live-20260913-095649-r3`.
- Decision report: `docs/openai_adapter/P1_2B_R3_DECISION_REPORT.md`.
- Historical result remains BLOCKED; do not rerun it.

### R4 retained evidence

- Candidate SHA: `2a86b45403a2f513ede04c2751e7f9a6580f8412`.
- Decision report: `docs/openai_adapter/P1_2B_R4_DECISION_REPORT.md`.
- Compact replay evidence:
  `docs/openai_adapter/evidence/P1_2B_R4_R3_OFFLINE_REPLAY.json`.
- Saved R3 replay used zero provider calls and did not modify the source archive.

### R5 retained evidence

- Server B run: `/var/lib/agropipe-server-b/evals/sol-live-20260913-110940-r5`.
- Decision report: `docs/openai_adapter/P1_2B_R5_DECISION_REPORT.md`.
- Compact sanitized evidence:
  `docs/openai_adapter/evidence/P1_2B_R5_EVIDENCE.json`.
- Evidence bundle SHA-256:
  `cda099d871ca4c2a37667b98a6167b69b17f275ac1d364de88222b70d5a4bdee`.
- Human review package SHA-256:
  `e1f5b87e35c47c399eefd0e6d4ea77e79cc99003fcb62fe3712a405f7e416e46`.
- The exact one-smoke plus ten-golden authorization is consumed; do not rerun.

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

Evaluated R5 candidate:
`2a86b45403a2f513ede04c2751e7f9a6580f8412`. A and B production application
SHA remains `e2c1255724ba78af832d8f4c456df5bacba60096`.

Exact-candidate full regression before R5: **656 passed, 0 failed in 49.00 s**;
after R5: **656 passed, 0 failed in 46.40 s**. Both had the one known Starlette
`TestClient` deprecation warning and no external provider calls. Pre-run
release audit found 437 regular files, zero content mismatches, zero extra source
files, zero wrong-owner files and zero group/world-writable files. Post-run
critical release hashes are unchanged and no evaluation process remains.

The R5 candidate remains undeployed in production. The following docs-only
successor records the evaluation; resolve current local HEAD with
`git rev-parse HEAD` and do not confuse that commit with the evaluated
release SHA.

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
14. `docs/openai_adapter/P1_2B_R5_DECISION_REPORT.md`.
15. `docs/openai_adapter/evidence/P1_2B_R5_EVIDENCE.json`.
16. `docs/state_atomicity/STATE_MODEL.md`.
17. `docs/dashboard_v3/CASE_CONTROL_MODEL.md`.
18. `docs/webhook_ingress/ACK_CONTRACT.md`.
19. `docs/offhost_backup/DISASTER_RECOVERY.md` and
    `docs/regression_gate/README.md`.

Old task/context files and `P1_2B_ASTRA_AUDIT.md` /
`P1_2B_SOL_EVALUATION.md` are archive/reference only; they do not override
this snapshot or runtime.

## 25. Instructions for next orchestrator

- Treat this handoff as current snapshot, then verify runtime before action.
- Preserve R5 raw/provider/normalization/acceptance artifacts as immutable.
- Do not reopen accepted stages or the four representation adjudications without
  reproduced contradictory evidence.
- Distinguish hermetic tests, physical Mock acceptance, direct-B provider
  evaluation and full provider E2E; never report one as another.
- Treat evaluator output as evidence, not human agronomic judgment.
- Preserve privacy, exact artifact binding and ambiguity guarantees.
- Any new live OpenAI call and any MAX delivery require explicit owner
  authorization; the R5 call allowance is exhausted.
- Next engineering action: investigate and remediate
  `ext-conflicting-dates:executor`; no autonomous rerun.
- Do not start P1.2C.
