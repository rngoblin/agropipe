# Milestone 5 — keyless preparation complete; live verification blocked

Baseline `744f0d3`, branch `feature/agroscan-v7`, application `7.0.0.dev5`, 2026-11-19. The owner explicitly confirmed that API access is not yet available and requested finishing work without a key. All safe offline preparation is complete; **single-probe decision: NO-GO** until credentials/workspace, privacy clearance and separate exact owner authorization exist. No billable request, real MAX message, customer-data transmission, production access/restart/deployment or v6.6 change occurred.

## Four evidence levels

| Level | Actual evidence |
|---|---|
| Offline simulation | PASS: original 89-test baseline, hardened probe/metadata tests and full three-crop mock pipeline |
| Real provider connectivity | NOT TESTED: missing selected endpoint/key; no authenticated metadata or TLS/API request |
| Successful billable multimodal inference | NOT TESTED: zero real dispatches; financial HOLD unchanged |
| Authenticated provider billing reconciliation | NOT VERIFIED: no invoice/account access or billing record |

More mocked tests do not advance the last three levels. Public documentation is not evidence of account access. No provider balance, actual latency, invoice charge or diagnostic accuracy is claimed.

## Implemented

- Reviewed official model/region/HTTP/multimodal/JSON/thinking/token/pricing/privacy documentation and audited every request-capable code path. [QWEN_API_COMPATIBILITY.md](QWEN_API_COMPATIBILITY.md).
- Exportable exact synthetic request, JPEG, expected visual facts, strict local JSON schema and public machine preflight; prompt version `visual-probe-v2.txt` is separate from code. Task text uses agronomic intake-calibration framing, reveals no answer and prohibits diagnosis/treatment. Image visually inspected. [QWEN_LIVE_PREFLIGHT.md](QWEN_LIVE_PREFLIGHT.md).
- v2 probe authorization pins request/config/prompt/expected hashes, named experimental budget and reviewed scope. One exclusive private ledger, one immutable authority, one immutable attempt, append-only outcome and read-only state view. Reservation precedes dispatch; no reusable approval or automatic retry. Existing v1 documents are refused rather than silently upgraded.
- HTTP status, safe completion/header identity, matching model, optional reasoning tokens, latency and response hashes retained. Allowlisted provider error codes replace raw errors; credential echoes cannot be logged as IDs. Missing usage can preserve valid response identity while retaining UNKNOWN. Known usage does not imply invoice reconciliation.
- Validated synthetic structured results retained for visual review; malformed outputs retained only by hash. Mock result records explicitly say offline_simulation. Billing remains UNRECONCILED, with max(reserved, usage-valued actual) retained even after successful response.
- Probe-specific read-only billing statement comparison validates attempt/request identity, compares usage-valued amount with submitted charge and preserves greater exposure. It cannot authenticate a local invoice file, clear UNKNOWN, release funds or enable another dispatch.

## Files

Changed `probe.py`, `provider.py`, version file and the existing readiness authorization fixture. Added `probe_billing.py`, versioned visual prompt/schema/expected facts, `test_live_preflight.py`, reviewable artifacts under `docs/v7/preflight`, this report and API/preflight reports. Billing/readiness/runbook/provider documentation updated. No new dependency, production service or change to case database schema 3. The separate disposable probe ledger now has application identity and schema version 2; older ledgers remain untouched and must be retained as historical evidence.

## Test evidence and reproduction

Actual interpreter `/Users/Ouroboros/AUTOMATIZATION/.venv/bin/python`, Python 3.12.14; dependencies unchanged. Baseline **89 tests passed** before edits. Final suite **99 tests pass** (observed 5.784 seconds), lint and compile pass. Existing Starlette TestClient deprecation warning remains. No test calls a live transport: probe tests replace it with MockTransport and prohibit socket connection.

```sh
python -m unittest discover -s tests/v7 -v
uv tool run --from ruff ruff check agroscan_v7 tests/v7 --select F
python -m compileall -q agroscan_v7
python -m agroscan_v7.probe
python -m agroscan_v7.probe --export /absolute/private/new-review-directory
python -m agroscan_v7 --output-dir /absolute/private/new-m5-demo
```

Ten new tests cover exact exported bytes/no secrets/no dispatch, immutable authority/attempt/outcome, concurrent one-shot dispatch, old/tampered authorization and budget refusal, absent credentials, sanitized errors, identity with missing usage, malformed structured output versus known billing, read-only statement discrepancy handling, and credential-echo redaction. All previous concurrency, global caps, timeout/crash, lease fencing, PDF/approval/MAX and backup/restart tests pass. Existing authorization fixtures were updated to the deliberately incompatible v2 schema; their original failure/concurrency assertions are retained.

Fresh full demo: three crop cases SENT using mock transports, six mock inference responses, three fake remote messages, restored database verified, live_hold=true, actual external calls zero. Synthetic usage arithmetic remains 14,400 micro-USD; not an external charge. Local environment check found endpoint/key absent, six pinned libraries installed, OpenSSL 3.6.3 and approximately 274 GB free disk. No production environment inference is made from these local measurements.

## Financial and security boundaries

Planning ceiling $10 is not authorization. Proposed first request reserve is $0.032349 under reviewed rates/input-output bounds. Provider-side hard ceiling is unverified; tokenization/overhead, price changes or provider behavior can exceed a local estimate. Single-ledger one-use enforcement does not establish account-wide aggregate enforcement across separately issued approvals. Multiple experiments, new ledgers and any unresolved previous exposure require fresh owner review; no multi-probe program is authorized.

Pinned authorization is an application/OS-trust gate, not a cryptographic owner-signature system. Trusted local code could call the internal HTTP helper or modify files; normal commands, Dashboard and workers cannot lift HOLD or invoke live pipeline inference. The approved small probe, when eventually authorized, remains separate from both live inference stages and cannot trigger a full case or client delivery.

After access becomes available: inspect only dedicated secure configuration, regenerate the exact proposal, review privacy and budget uncertainty, then obtain explicit approval before the first billable request. That gate comes directly from this milestone's instruction: “STOP and request explicit owner authorization before the first billable API call.” No authorization is requested or inferred for an unknown account/endpoint now. Remaining live evidence must be collected separately, never simulated into PASS.
