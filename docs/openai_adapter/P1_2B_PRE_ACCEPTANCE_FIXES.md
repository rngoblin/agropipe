# P1.2B pre-acceptance blocker closure

Date: 2026-09-09

This change set starts from independently re-verified `main`
`28b1c8ec1a69c614892c69611dc0a2527e2f9758`. The exact fixed release SHA is
assigned only by the final commit. This document does not authorize or record
an OpenAI request, a smoke run, a golden run, a production case run, or P1.2C.

No prompt, ExtractionV2/ReasoningV2 domain contract, evaluator score, or
provider default is changed. The Server B service default remains `mock`.

Physical command output is sensitive operational evidence and is not committed.
The controlled deployment stores redacted evidence under the ignored local root
`build/audits/p1_2b_pre_acceptance_fixes/` and binds it to the exact pushed and
deployed SHA. A finding is not physically closed merely because its repository
row below is green.

## Closure matrix

| Astra finding | Repository status | Code and deterministic test evidence | Required physical evidence |
| --- | --- | --- | --- |
| A-01 direct provider path from A | implemented; physical gate required | `deploy/server-a/egress_policy.py`, controlled installer/units, `tests/test_server_a_egress.py` | owned nft table active; every current A/AAAA provider address rejects TCP/UDP 443; MAX/Open-Meteo/A→B, bot, dashboard, nginx, SSH administration and NTP remain healthy |
| BND-01 filename privacy multi-match | closed in code | recursive all-match and JSON-key scan in `server_boundary/privacy.py`; adversarial A and coherently signed B paths in `tests/test_boundary_astra_fixes.py` | Mock boundary request remains privacy-clean; no original filename appears in wire/log evidence |
| BND-02 canonical/local filenames | closed in code | immutable A-only ordered/hash-bound mapping and separate canonical/authoritative output hashes; six-numeric-photo restart roundtrip test | physical A→B→A Mock extraction with normal numeric media names; authoritative A result accepted, wire contains canonical names only |
| PRV-01 returned model substitution | closed in code | raw-safe returned model required, exact match required, requested/returned/match evidence stored; missing, malformed and different model tests | next separately authorized smoke must show exact returned `gpt-5.6-sol`; no call is made in this task |
| EA-01 hard call budget | closed in code | explicit provider/smoke/golden/retry limits and pre-dispatch wrapper in `evals/live_openai.py`; no-retry and exhaustion tests | next separately authorized run must use 11 total, one smoke attempt, ten golden calls, safe retry disabled |
| BND-03 ambiguity collapse | closed in code | signed `unknown_ambiguous`, durable B `AMBIGUOUS`, A `UNKNOWN_AMBIGUOUS`, non-purge and no-retry tests including timeout/reset/5xx and process death/restart/reconciliation | physical Mock restart/reconciliation retains ambiguity and makes zero provider re-executions |
| BND-04 expired cached envelope | closed in code | immutable inner result/checksum plus freshly signed reconciliation transport envelope; late reconciliation test | physical Mock restart/reconciliation accepts the immutable result without another provider execution |
| BND-05 A request provenance | closed in code | A verifies prompt ID/version/hash, schema, expected B input-manifest hash, attempt and durable job binding; signed mismatch matrix | physical Mock result accepted only for the exact persisted A job |
| PRV-02 usage-bearing 429 | closed in code | generation evidence makes rate-limit outcome ambiguous/non-retry; pre-inference 429 remains policy-controlled; quota remains terminal | no live provider test in this task; next authorized runner must keep safe retry disabled |
| EA-06 final leak scan | closed in code | scan status is absent until the post-run scan completes and is finalized on success and every created-run failure path | next authorized live evidence must contain final scan status; failure/unknown cannot be reported as pass |
| EA-07 opaque `912` flake | closed in test | assertions target full sensitive values/patterns; deterministic opaque IDs containing `912` remain valid | full physical post-deploy regression green |
| PRV-03 image evidence consistency | closed for explicit flag consistency | photos-present requires frames, frames must belong to the exact materialized media manifest, counts-present requires meaningful structured counts; targeted tests | human reviewer still judges whether optional observations are complete and agronomically adequate |
| EA-02 unsupported qualitative facts | improved; human review remains mandatory | narrow deterministic guards cover asserted lab results, frost observations and field fungal observations without turning recommendations into assertions | independent agronomic factuality worksheet is mandatory before any P1.2C decision |
| EA-03 vision benchmark validity | documented limitation | current fixtures remain synthetic/OCR-like and are not evidence of real field-photo recognition | a separately authorized, privacy-cleared vision benchmark is required for a broad quality claim |
| EA-04 full-chain terminology | documented and future step prepared below | direct-B golden, physical A→B→A Mock and future provider full-chain are named separately | provider full-chain is permitted only after the live golden gate and separate operator approval |
| EA-05 latency label | documented limitation | current `validation_ms` is interpreted as local post-provider attempt overhead, not pure validator or network latency | future evidence reports provider, local post-provider and transport timings separately |

## Server A provider-blindness invariant

Provider blindness is enforced only when all three statements are independently
true for the same deployed release:

1. the provider SDK is absent from the Server A runtime environment;
2. provider credentials and provider configuration are absent from Server A
   service/process environments and allowed configuration scope;
3. provider API network egress is denied by the active version-controlled
   policy.

The policy owns only `table inet agropipe_a_egress`. Its OUTPUT chain defaults
to accept and rejects only TCP and UDP port 443 to all currently resolved A/AAAA
addresses of configured provider API hosts. It does not flush or take ownership
of the host firewall. DNS refresh keeps one preceding answer generation and
last-known-good state. Install and refresh failures restore the preceding owned
table and cache. The detailed legitimate-egress inventory and rollback procedure
are in `deploy/server-a/README.md`.

Jurisdiction placement remains an operator evidence question, not an inference
from timezone, hostname or IP. Use
`docs/openai_adapter/P1_2B_PLACEMENT_EVIDENCE_CHECKLIST.md`.

## Evidence and review semantics

The provider-facing extraction is retained with canonical `media_NNN.jpg` or
approved slot names. A translates only `frames[].file` through the exact
persisted A-only mapping after verifying the signed result against the durable
request. The canonical provider output hash is never relabelled as the
authoritative local output hash; both are bound in additive A-side evidence.

An ambiguous outcome is not a normal failure. It is never automatically
retried or removed by normal failed-result retention. A result-bearing
ambiguity may be replayed in a fresh signed transport envelope, but its inner
result and checksum remain immutable. A worker-loss ambiguity without a result
requires explicit operator resolution.

Automated structural, semantic and scoring checks do not replace human
agronomic review. Before a P1.2C decision, a reviewer must compare every
observation, diagnosis and recommendation with the supplied synthetic/live
evidence and explicitly score factual grounding, material omissions,
alternative hypotheses, limitations and confidence.

## Future physical provider full-chain step — not authorized here

This step is prepared for a separate task after a live smoke and direct-B golden
suite both pass. It must not be run from this document alone.

1. Keep the production Server B service on `mock`, port 8443, and its production
   SQLite database untouched.
2. Start an exact-release, transient B acceptance instance on a separate private
   port, isolated temporary root and isolated SQLite database. Bind it to
   WireGuard, allow only Server A, use concurrency one, and load the evaluation
   credential only into that instance.
3. On A create a synthetic normal-MAX-shaped case outside repository/production
   `cases/`, with six generated numeric-named JPEGs and no client data. Bind a
   human privacy clearance to the exact bytes.
4. Enforce a hard total budget of two provider dispatches: one extraction and,
   only after its complete A-side acceptance and deterministic SCORE/CropCalc,
   one reasoning request. Disable safe retry. Stop on any ambiguity or failed
   validation.
5. Verify A sanitize→B canonicalize→OpenAI→B durable result→A provenance check,
   canonical/local translation, deterministic stages, and reasoning acceptance.
   Do not render, approve or deliver a client report.
6. Stop and remove only the transient instance and its isolated work/database;
   retain sanitized metadata evidence, then prove production A cases/ingress/
   delivery and production B jobs are fingerprint-identical to their baselines.
7. Confirm the production B service is still `mock` and Server A still satisfies
   all three provider-blindness controls.

This future step is a physical provider full-chain acceptance. The existing
golden suite remains a direct-B model evaluation and must never be described as
full-chain E2E.

## Physical no-provider closure evidence — 2026-09-13

The repository blocker implementation was committed and pushed as
`79b1936b94926b65116f393809bf22e0a41bd831`. Before deployment the current
working copy passed 202 targeted tests in 11.88 seconds and the full hermetic
gate passed 619 tests in 49.07 seconds. The only warning was the already known
Starlette `TestClient` dependency deprecation. No smoke, golden evaluation,
production-case model execution or external provider request was made.

Server B was installed from a locally built and independently reverified
commit-bound archive (`sha256:e2b5344e12a2f3d2f7cd5ae34669d9f1cfa3f1e24a1d8ec42cf14f20560283a2`).
The active manifest and configured expected release both matched the commit.
Readiness reported `provider=mock`, SQLite `quick_check=ok`, WAL/FULL and schema
version 1. The optional OpenAI 3.8.0 dependency remained confined to the B
release-local virtual environment; the production service environment did not
contain an OpenAI credential or proxy variable. Existing TLS/HMAC/evaluation
credential files retained their restricted ownership and modes.

Server A was fast-forwarded to the same commit. Its pre-existing modified
`geo_cache.json` and four untracked public certificate files were preserved.
Bot, dashboard, nginx and WireGuard remained active. The controlled installer
created the owned `inet agropipe_a_egress` table and enabled its refresh timer.
The oneshot service correctly returns to `inactive/dead` after a successful
run; `Result=success`, `ExecMainStatus=0`, the timer remains active, and the nft
table remains installed. This is intentional because `RemainAfterExit=yes`
would prevent timer-driven refreshes.

All four current `api.openai.com` addresses (two A and two AAAA answers) were
tested by direct TCP connect and rejected. No HTTP request was sent to OpenAI.
After enforcement, authenticated read-only MAX `GET /me`, geocoding, archive
weather and historical-forecast checks each returned HTTP 200. A-to-B mTLS
readiness, DNS, NTP, SSH administration and local bot/dashboard health also
passed. OpenAI SDK absence, OpenAI credential/config absence and provider
network denial were independently verified on A; process environments had no
OpenAI or HTTP(S)/ALL proxy variables.

Sanitized physical Mock acceptance passed both before and after the A firewall
rollout. Numeric local media names were translated to canonical B names and
back to authoritative A names; signed result integrity, request provenance,
duplicate/replay/cancellation/expiry guards, B restart, durable result reuse,
fresh reconciliation envelope and zero provider re-execution all passed. A
separate process-loss probe confirmed B `running` before restart, durable B
`ambiguous/restart_during_execution` after restart, A
`unknown_ambiguous`, and unchanged ambiguity after reconciliation with no
retry. An earlier orchestration probe was stopped too late and completed as a
normal synthetic success; it is retained in the synthetic-job accounting and
is not represented as ambiguity evidence.

Production isolation fingerprints were identical before and after deployment:

* entire A `cases/`: 53 files, 4,890,186 bytes,
  `a9168f0e6a247ffa05ea415f3e423afec874452f4048eb87e621ef5e000b4a26`;
* exact `2026-09-08_001`: 42 files, 4,887,676 bytes,
  `1fd024f3455187025a8693960d8223c2ca13143b32789b1c18b4c77bc06935a8`;
* publication manifest:
  `9f65c5d69a1dd13341a25b5450f44ab4c3e5a19a861bfbcf797099f120b9312e`;
* dashboard audit:
  `d5faf66d4606fbd9ef3373005315b5c7f9b58b6b0d010fa23948272f883d89fd`;
* active mutation, `SEND_REQUESTED`, `SENDING`, `STUCK` and `SENT`: zero;
* every ingress table count, state distribution and logical digest: unchanged;
* scanner: one case, zero drafts, zero findings.

The B database changed only by the physical synthetic acceptance evidence:
33 to 43 jobs, 21 to 27 attempts and zero to six accepted envelope nonces.
The ten new jobs were five succeeded, two cancelled, two expired and one
ambiguous; none has a production-case binding. B temporary materialization was
empty after the runs. Metadata-only journal scanning found zero occurrences of
provider-key, authorization, base64-image, MAX-token or A client-path patterns.
External OpenAI calls for this blocker package remained exactly zero.

## Release gate

Repository closure requires targeted tests, `./scripts/test.sh all -q`, clean
tracked state, one exact commit and `main == origin/main`. Operational closure
additionally requires exact deployment to A and B, physical no-provider Mock
acceptance, active A egress denial, healthy legitimate routes, provider `mock`,
and unchanged production fingerprints. Smoke, golden and P1.2C remain separate
operator-authorized tasks.
