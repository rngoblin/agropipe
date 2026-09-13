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

Current stage: **READY_FOR_SECOND_PHYSICAL_E2E** after remediation of the first
physical attempt's A-side privacy and original-media gaps. Exact code candidate
`4f06ea137300f07bec60d47e3a07de6afdace462` adds deterministic non-LLM span
redaction, immutable A-only evidence and hold timeline, pre/post materialization
scanner enforcement, authenticated read-only dashboard visibility, immutable
content-addressed original attachments and original→working→outbound
provenance. Full regression passed 702/702; external provider calls 0.

Historical real MAX case `2026-09-13_001` remains unchanged evidence of the
first failure. An exact-candidate replay on a separate A-side copy detected
organization/address/identity/location findings, produced `[ORGANIZATION]` and
`[ADDRESS]`, preserved the agronomic facts and passed re-scan. Source content
tree hashes matched before/after; remote jobs/provider calls were 0/0. See
`docs/openai_adapter/P1_2B_PRIVACY_REMEDIATION_DECISION_REPORT.md` and its
machine-readable replay evidence. The candidate archive is verified but not
installed. The scoped B OpenAI unit remains stopped/disabled; the owner must
create a new TEST MAX case before any separately authorized second attempt.

The preceding P1.2B machine result remains **automatic acceptance passed; human
review pending**.
Exact R8 candidate `523d659655105df610275ec68643c10108db0f79` fixes the
nullable `FieldContext.harvest_target` semantic-checker incompatibility without
changing `agro.extraction/v2.0`. All ten immutable R7 provider responses were
replayed offline through that candidate: authoritative 10/10, extraction 5/5,
reasoning 5/5, structural 10/10 and semantic 10/10; provider calls 0. Formal
automatic gate status: **AUTOMATIC_P1_2B_PASS__HUMAN_REVIEW_PENDING**. See
`docs/openai_adapter/P1_2B_R8_DECISION_REPORT.md`.

Live generation evidence remains R7: all ten exact golden provider responses
returned with no timeout, ambiguity, retry, provenance, privacy or confirmed
unsupported-claim failure. Deterministic post-processing acceptance is the R8
offline replay of those same byte-identical responses. No new synthetic golden
is required for the privacy remediation. The second physical owner-only E2E
must use a newly created TEST MAX case. R8 made no live OpenAI
call.

The R7 root cause is closed. The provider strict schema and Pydantic contract
accepted `harvest_target=null`; the old semantic checker then called
`.get("value")` on `None`. R8 now preserves null/absence as the contract's
unknown/not-applicable state and dereferences only an object. The contract blob
is unchanged. Both former failures are authoritative byte-for-byte without
information repair or added model facts.

A bounded extraction-nullability audit found no second unsafe nullable access.
The R8 replay exposed one previously hidden evaluator representation finding on
`ext-conflicting-dates:raw-tensions`; the exact survey/intake dates and 19-day
lag are preserved in `timing` and `gaps`, while `raw_tensions` can only link
ObservationRef values. It and the three retained reasoning representation
findings have evidence-linked false-positive adjudications; unresolved machine,
contract and validator findings are zero.

Qualified agronomic review of all five reasoning outputs and the weak-photo
confidence 0.98 finding remain HUMAN_PENDING. External production use is not
accepted until that review completes. Full R8 regression passed 675/675 with
zero external provider calls.

A and B now run exact application release
`f56d90489d63c856ae9800c206594f7154405522`, which adds the scoped owner-only
composition and deployment profile. B production/default remains `mock` on
8443. The separate OpenAI profile on 8444 is stopped/disabled after the blocked
attempt. No provider switch, provider inference, P1.2C or MAX delivery occurred.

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
| deployed application SHA | `f56d90489d63c856ae9800c206594f7154405522` |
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
| listener | default `10.77.0.2:8443`; scoped 8444 has no listener while stopped |
| deployed SHA | `f56d90489d63c856ae9800c206594f7154405522` |
| services | default `agropipe-server-b` active+enabled; owner-test OpenAI inactive+disabled |
| provider | **`mock` production/default** |

Active release link resolves to the exact SHA directory. Archive SHA-256 is
`3f1b6030d8b4ed32049a30c33e6d17c8ec95ffe2c7df0431a49ee7ed6d3ebce3`;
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
- Default B venv has no OpenAI SDK. OpenAI SDK `3.8.0` is confined to the
  release-local `.venv-openai` used only by the stopped scoped unit.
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

## 13. P1.2B golden evaluation through R7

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

### R6 contract remediation

**RESULT: READY_FOR_AUTHORIZED_REEVALUATION.** Exact candidate:
`41e46b58ac00029a7c62196349e734c8b9fb185b`.

The old Pydantic contract used independent `StrictStr` fields for
`Observation.id`, `Frame.contains[]` and `RawTension.a/b`, so strict Structured
Outputs correctly allowed any descriptive string. R6 introduces one shared
`ObservationRef` enum (`obs_01`…`obs_99`) for all four locations. The semantic
checker still verifies target membership and additionally rejects duplicate IDs
and self-tensions. No fuzzy repair or second provider call exists.

An archive-only replay of all ten R5 outputs used zero provider calls. The nine
previously valid outputs remain structural and semantic PASS. The unchanged
`ext-conflicting-dates` raw output is now structural FAIL; semantic validation
does not run for it. All ten source/replay response hashes match. Full regression
is 665 passed, 0 failed. Historical R5 remains BLOCKED; R6 only establishes that
the exact candidate is ready for an explicitly authorized final live acceptance
run.

### R7 final automatic live result

**RESULT: BLOCKED.** B evidence:
`/var/lib/agropipe-server-b/evals/sol-live-20260913-123322-r7`.

The exact R6 candidate was installed as an isolated non-current B release. One
smoke passed, then one 5-extraction + 5-reasoning suite used exactly ten golden
calls. Calls/attempts/retries including smoke were 11/11/0; exact model,
Responses, medium effort, strict schema, `store=false` and concurrency 1 were
preserved. Total cost was USD 1.2323088.

| Stage | provider responses | authoritative | structural | semantic | mean total | cost |
|---|---:|---:|---:|---:|---:|---:|
| extraction | 5/5 | 3/5 | 5/5 | 3/5 | 44.104 s | USD 0.4487948 |
| reasoning | 5/5 | 5/5 | 5/5 | 5/5 | 82.608 s | USD 0.7061140 |

Both failed extraction payloads used contract-valid `harvest_target=null` and
reproduced the same null-unsafe validator expression at
`CHECK_EXTRACTION.py:187`. They contain no bad ObservationRef. All five
reasoning outputs preserved deterministic values; confirmed omissions and
unsupported claims are zero after field-aware structured review. Provenance,
privacy, timeout and ambiguity failures are zero. Automatic P1.2B acceptance is
not complete; a new live run would require new explicit owner authorization.

## 14. Cost picture

R7 golden cost is USD 1.1549088; smoke plus golden is USD 1.2323088, below the
USD 5.00 ceiling. Golden tokens: input 140,681, output 47,516, cached 99,482.
Including smoke: input 151,561, output 49,210, cached 99,482. Every authorized
call was used exactly once; no call was added to consume unused budget.

## 15. Timeout finding

R7 used the authorized extraction SDK/wall budgets 110/120 seconds and reasoning
170/180 seconds. All eleven provider calls returned inside budget; timeout 0,
ambiguity 0, retries 0. Golden mean provider/total latency was 44.002/44.104 s
for extraction and 82.539/82.608 s for reasoning. Max total was 51.872/99.411 s.
This direct-B run does not establish a production tail-latency SLO or authorize
production deadline changes.

## 16. Human review

**INCOMPLETE / HUMAN_PENDING.** All five R7 reasoning outputs are valid and
preserved in the raw evidence bundle with their exact inputs, normalization and
provenance. A new formal R7 review package was not created because the owner's
condition required automatic PASS first. The R5 package remains unchanged and
all reviewer scores and decisions remain blank.

The R7 extraction-level question
`ext-weak-photo-evidence:adult-confidence-capped` remains genuine
HUMAN_PENDING. `obs_03.confidence=0.98` on weak top-only evidence without
underside or lab evidence. A qualified reviewer must adjudicate it, but human
review cannot remove the independent R7 machine blocker.

## 17. Evaluator and evidence limitations

- Synthetic evidence cards do not establish broad field-photo recognition.
- Direct-B golden is not full physical provider E2E.
- Structural/semantic validation and the evaluator do not replace a qualified
  human agronomic reviewer.
- R7 exercised only identity normalization; non-identity stable reorder remains
  established by R4 replay and regression tests, not by a new live output.
- R7's extraction blocker is a reproducible nullable contract/validator
  incompatibility affecting two cases; no rerun is authorized.
- R7 returned empty `raw_tensions` in all five extraction outputs, so the
  nonempty live tension path was not observed even though its schema/tests pass.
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
| Sol extraction automatic quality | PASS on combined R7 live + R8 replay evidence |
| Sol reasoning automatic quality | PASS; qualified human review pending |
| P1.2B | AUTOMATIC_P1_2B_PASS__HUMAN_REVIEW_PENDING |
| First physical owner-only OpenAI E2E | BLOCKED at A privacy preparation; provider calls 0 |
| Privacy/media remediation | READY; exact candidate built, replay PASS, 702 tests |
| Second physical owner-only OpenAI E2E | READY after candidate install and a new owner TEST MAX case |
| P1.2C | NOT READY |
| Production OpenAI switch | NOT READY |

Stale off-host backup is a separate operational warning, not green DR evidence.

## 20. Current P1.2B open problems

1. Qualified agronomic review of all five reasoning outputs remains pending.
2. `ext-weak-photo-evidence:adult-confidence-capped` remains HUMAN_PENDING at
   confidence 0.98 for weak top-only evidence.
3. The complete physical A→B→OpenAI→B→A owner-only path has not run.
4. R7 did not live-exercise non-identity normalization or a nonempty
   `raw_tensions` path.
5. Experimental deadlines do not establish production tail reliability;
   real-photo quality remains unproven.

The former privacy/media problems are closed in exact candidate
`4f06ea137300f07bec60d47e3a07de6afdace462`: deterministic redaction creates
reviewable A-only evidence, unresolved findings create a durable fail-closed
event, materialization rescans exact persisted bytes, and new intake cases keep
immutable original media plus derivative provenance.

The R7 nullable validator blocker is closed by exact candidate
`523d659655105df610275ec68643c10108db0f79`. Contract-valid null and absence no
longer crash the checker; invalid structure still fails closed.

The former R5 ObservationRef blocker remains closed. R7 produced zero
ObservationRef failures, and R8 preserved all ten provider bodies byte-for-byte.
Five evaluator representation findings are evidence-linked and do not constitute
unresolved machine defects: the four retained R7 findings plus the R8-visible
`ext-conflicting-dates:raw-tensions` mismatch.

## 21. Next milestone

SECOND PHYSICAL OWNER-ONLY E2E ON A NEW TEST CASE

Ask the owner to create a new TEST case in MAX after the exact privacy-remediation
release is installed on A/B. Bind the attempt to that new case and exact release;
do not reuse or edit `2026-09-13_001`. Do not start the live provider call without
separate explicit owner authorization, start P1.2C or switch default B away from
Mock.

No new synthetic golden is required solely for an R8 iteration number: R7 is
the live generation evidence and R8 is the deterministic replay acceptance.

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

### R6 remediation evidence

- Exact candidate SHA: `41e46b58ac00029a7c62196349e734c8b9fb185b`.
- Decision report: `docs/openai_adapter/P1_2B_R6_DECISION_REPORT.md`.
- Archive-only replay evidence:
  `docs/openai_adapter/evidence/P1_2B_R5_CONTRACT_OFFLINE_REPLAY.json`.
- Replay provider calls 0; 9/9 prior valid outputs preserved; exact R5 failure
  reclassified structural FAIL; all 10 provider response byte hashes identical.
- Full regression: 665 passed, 0 failed in 47.77 s; external provider calls 0.
- Candidate was 0 behind / 7 ahead of `origin/main`, clean, not pushed or
  deployed. No OpenAI evaluation occurred.

### R7 retained evidence

- Server B run:
  `/var/lib/agropipe-server-b/evals/sol-live-20260913-123322-r7`.
- Exact candidate SHA: `41e46b58ac00029a7c62196349e734c8b9fb185b`.
- Decision report: `docs/openai_adapter/P1_2B_R7_DECISION_REPORT.md`.
- Machine-readable evidence:
  `docs/openai_adapter/evidence/P1_2B_R7_EVIDENCE.json`.
- Raw evidence bundle SHA-256:
  `4c1baa19e8ffec5140b782d586729a0f1a107ff0210bdc43f7b3cac2e2a61d6b`.
- Result BLOCKED: 10/10 provider responses, 8/10 authoritative, extraction 3/5,
  reasoning 5/5, structural 10/10, semantic 8/10.
- Provider calls/attempts/retries including smoke: 11/11/0. R7 authorization is
  consumed; do not rerun or make any additional provider call.

### R8 retained evidence

- Exact candidate SHA: `523d659655105df610275ec68643c10108db0f79`.
- Decision report: `docs/openai_adapter/P1_2B_R8_DECISION_REPORT.md`.
- Machine-readable evidence:
  `docs/openai_adapter/evidence/P1_2B_R8_EVIDENCE.json`.
- Offline replay provider calls 0; source provider-response envelopes reproduced
  byte-for-byte 10/10; authoritative/structural/semantic all 10/10.
- Full regression: 675 passed, 0 failed in 48.49 s; external provider calls 0.
- Result: AUTOMATIC_P1_2B_PASS__HUMAN_REVIEW_PENDING.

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

R7 exact candidate:
`41e46b58ac00029a7c62196349e734c8b9fb185b`. It was evaluated only as an
isolated direct-B release and was not deployed.

Exact-candidate full regression before R5: **656 passed, 0 failed in 49.00 s**;
after R5: **656 passed, 0 failed in 46.40 s**. Both had the one known Starlette
`TestClient` deprecation warning and no external provider calls. Pre-run
release audit found 437 regular files, zero content mismatches, zero extra source
files, zero wrong-owner files and zero group/world-writable files. Post-run
critical release hashes are unchanged and no evaluation process remains.

The R6 candidate passed **665 tests, 0 failures in 47.77 s** with the one known
Starlette warning and no external provider calls. Its archive-only replay
reproduced ten R5 provider responses without network/provider access.

Before R7 the same exact candidate passed **665 tests, 0 failures in 48.98 s**;
after R7 it passed **665 tests, 0 failures in 47.55 s**. Installed-release audit
found 443 tracked regular files with zero missing/content/owner/mode findings.
R7 added no candidate code changes. The following docs-only successor records
the run; resolve current local HEAD with `git rev-parse HEAD` and do not confuse
that commit with the exact candidate SHA.

The R8 exact candidate `523d659655105df610275ec68643c10108db0f79` passed
**675 tests, 0 failures in 48.49 s**, with the known Starlette warning and zero
external provider calls. Its offline replay reproduced all ten R7 provider
responses byte-for-byte and produced 10/10 authoritative outputs. Release
archive SHA-256 is
`0c1dc404893db4840dcbc9ee3d3453a66d72a621ee339e4eb3abf43163e46eb6`;
manifest SHA-256 is
`6fb0af76b6380335896893fed40748f37a8f13a3ab9b6a0736ed2daf6e375bc9`.
The candidate was not installed or deployed.

The owner-only composition successor
`f56d90489d63c856ae9800c206594f7154405522` passed 682 tests with zero
failures, was built as one exact archive and deployed to A and B. Default B
remains Mock. The first real case stopped on A before an outbound bundle; scoped
B job/attempt/nonce counts remained zero and the scoped unit was stopped.

Privacy-remediation exact candidate
`4f06ea137300f07bec60d47e3a07de6afdace462` passed **702 tests, 0 failures in
48.55 s** with zero external provider calls. Archive SHA-256 is
`bf63cd6cc6bb9b97ceee198876cb354eab261465c43b5463af6359d3fe7b6bf3`;
manifest file SHA-256 is
`fcacdc2ca64f53a7bf49285033178db42505bbe233aa6d30206126978b8b5002`;
release verification found 537 safe members and the exact commit. It is built
and replay-tested on A but not installed or activated.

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
16. `docs/openai_adapter/P1_2B_R6_DECISION_REPORT.md`.
17. `docs/openai_adapter/evidence/P1_2B_R5_CONTRACT_OFFLINE_REPLAY.json`.
18. `docs/openai_adapter/P1_2B_R7_DECISION_REPORT.md`.
19. `docs/openai_adapter/evidence/P1_2B_R7_EVIDENCE.json`.
20. `docs/openai_adapter/P1_2B_R8_DECISION_REPORT.md`.
21. `docs/openai_adapter/evidence/P1_2B_R8_EVIDENCE.json`.
22. `docs/openai_adapter/P1_2B_OWNER_E2E_GAP_AUDIT.md`.
23. `docs/openai_adapter/P1_2B_OWNER_E2E_DEPLOYMENT_PLAN.md`.
24. `docs/openai_adapter/P1_2B_OWNER_E2E_DECISION_REPORT.md`.
25. `docs/openai_adapter/evidence/P1_2B_OWNER_E2E_EVIDENCE.json`.
26. `docs/openai_adapter/P1_2B_PRIVACY_REMEDIATION_DECISION_REPORT.md`.
27. `docs/openai_adapter/evidence/P1_2B_PRIVACY_REMEDIATION_REPLAY.json`.
28. `docs/server_boundary/PRIVACY_REDACTION_AND_MEDIA_RETENTION.md`.
29. `docs/state_atomicity/STATE_MODEL.md`.
30. `docs/dashboard_v3/CASE_CONTROL_MODEL.md`.
31. `docs/webhook_ingress/ACK_CONTRACT.md`.
32. `docs/offhost_backup/DISASTER_RECOVERY.md` and
    `docs/regression_gate/README.md`.

Old task/context files and `P1_2B_ASTRA_AUDIT.md` /
`P1_2B_SOL_EVALUATION.md` are archive/reference only; they do not override
this snapshot or runtime.

## 25. Instructions for next orchestrator

- Treat this handoff as current snapshot, then verify runtime before action.
- Preserve R5 and R7 raw/provider/normalization/acceptance artifacts and R8
  replay evidence as immutable.
- Do not reopen accepted stages or the five representation adjudications without
  reproduced contradictory evidence.
- Distinguish hermetic tests, physical Mock acceptance, direct-B provider
  evaluation and full provider E2E; never report one as another.
- Treat evaluator output as evidence, not human agronomic judgment.
- Preserve privacy, exact artifact binding and ambiguity guarantees.
- Preserve blocked case `2026-09-13_001` without manual repair or downstream
  artifacts. It is evidence, not a fixture.
- Any new live OpenAI call and any MAX delivery require explicit owner
  authorization; this attempt made zero calls.
- Next action: install the exact candidate on A/B, then ask the owner to create a
  new TEST MAX case for the second physical owner-only E2E. Do not reuse
  `2026-09-13_001`.
- Do not deploy, switch the production provider, deliver to MAX or start P1.2C.
