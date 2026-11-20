# Milestone 7 authorized live canary — NO-GO / BLOCKED

Date: 2026-11-20 (Asia/Yekaterinburg). Source baseline `30ab536`, branch
`feature/agroscan-v7`. The working tree was clean before this read-only preflight.
This report records a stopped preflight, **not a successful execution**.

## Owner authorization acknowledged

The latest instruction explicitly authorizes the prepared case, four photographs,
ProxyAPI `qwen/qwen4-max`, no more than two dispatch attempts and a **70 RUB local
limit**, with no retries, additional cases or MAX delivery. No repeated permission
request is needed for that same scope. The owner reports configuring budget and
model restrictions on the key. This is owner-reported evidence, not independent
machine verification and not proof of a guaranteed external maximum charge.

The owner confirmed in this turn that the key remains only in their terminal.
The agent process has no AGROSCAN_V7_QWEN_API_KEY, provider or endpoint environment
variables. No secret was printed, searched in unrelated storage or copied to git.

## Pre-dispatch checklist

| Requirement | Status | Evidence / limitation |
|---|---|---|
| Branch/baseline/initial clean tree | PASS | feature/agroscan-v7, 30ab536, no source differences |
| Complete regression suite | PASS | 142 tests, 7.790 s; existing Starlette/httpx warning only |
| Prepared provider/model/currency | PASS | ProxyAPI / qwen/qwen4-max / RUB in pinned proposal |
| Agent execution environment/key | FAIL | Credential absent; owner confirms key only in their terminal |
| Key restrictions | OWNER-REPORTED / UNVERIFIED | Owner confirms configured budget and model restriction; authenticated metadata unavailable to this process |
| Public tariff | PASS | 300 RUB/1M input, 900 RUB/1M output, checked 2026-11-20 |
| Case identity and isolation | PASS | Exactly one case 51599d8b05ab495085aa426aa0f39451, RECEIVED |
| Photos and permission | PASS | Four readable images; original hashes match; prior explicit transfer permission |
| Crop/context integrity | PASS | UNKNOWN; no invented crop or missing context |
| Config/request/template binding | PASS | All hashes still match original proposal |
| Local arithmetic/old exposure | PASS | 61.8612 RUB plan ≤70; 70 +10 unresolved =80 allocation ceiling |
| Exact authority representability | FAIL | Existing schema requires maximum_exposure_verified=true; current instruction distinguishes local approval from verified provider cap |
| Existing submission / duplicate authority | PASS | 0 calls, dispatch receipts and authorities; no previous live submission of this case |
| At-most-two/no retries/fencing | PASS | Existing immutable receipt and job gates; HTTP retries disabled; regression suite passes |
| Actual live-canary backup | PASS | Real case backup and four attachment hashes match; stored isolated restore verification passes |
| Financial / delivery HOLD | PASS | No installed grant; maximum_exposure_verified=false; delivery_hold=1 |
| Local inference pause | OBSERVED | inference_hold=0; separate from the closed financial gate |
| Production/Server B isolation | PASS for this work | No production access, deploy, service changes, webhook changes or Server B operations; remote running-service state not independently queried |

Public sources: [model/tariff](https://proxyapi.ru/models/qwen/qwen4-max),
[key restrictions](https://proxyapi.ru/docs/api-keys). Public documentation does not
prove the configuration of a particular key. No authenticated metadata call or
exploratory paid request was attempted without a credential. We do not claim the
provider has no read-only interface; its availability to this account is unverified.

## Blocking authorization-model mismatch

`BudgetPolicy.validate()` rejects canary scope whenever
`maximum_exposure_verified` is false; `authorize_canary()` invokes that validation.
The pending proposal also has expires=0 and no installed authority, as intended
before import. A new expiration alone cannot resolve the exposure gate.

The instruction now approves a local 70 RUB allocation and expressly says not to
represent it as a guaranteed provider charge ceiling. Therefore simply changing
maximum_exposure_verified to true would misstate the evidence. Deleting/skipping
the existing validation would bypass a safety gate. Neither was done.

The assignment explicitly says to stop if the existing mechanism cannot represent
this scope without weakening controls. This report follows that stop condition;
no new authority file was minted or imported. The missing key is a second concrete
execution blocker, not a request to approve spending again.

A subsequent implementation decision must represent owner-authorized local exposure
and owner-reported provider limits separately from independently verified external
limits, retaining the exact case/model/currency/call-count/expiration/budget checks,
immutable accounting, old exposure and global HOLD. That change is not simulated
by a false boolean in this run. Execution must then use the owner's terminal with
its existing key, or a separately provisioned secure v7 configuration.

## Financial result: no new spending

| Item | OBSERVING | REASONING |
|---|---:|---:|
| Status | NOT DISPATCHED | NOT DISPATCHED |
| Planned input bound | 100000 | 100000 |
| Requested output / allowance | 1024 / 1034 | 1024 / 1034 |
| Planned allowance cost | 30.9306 RUB | 30.9306 RUB |
| Actual input/output/reasoning tokens | Not available | Not available |
| Provider / attempt identity | None | None |
| New reserve | 0 RUB | 0 RUB |
| Usage-derived charge for this run | 0 RUB | 0 RUB |
| Latency | Not measured | Not measured |

Paid dispatch count: **0/2**. New usage-derived total: **0 RUB**. Owner-authorized
local amount remains unused: **70 RUB**, not an installed or provider-reserved
balance. Historical unresolved retained exposure: **10 RUB**, unchanged, from the
REPORTED/UNRECONCILED synthetic probe. Combined allocation ceiling is 80 RUB;
actual persisted retained exposure has not been fabricated as 80 RUB.

The 61.8612 RUB estimate assumes configured input/output bounds and rates; it is
not an exact future charge. Reasoning is counted within output, not added twice.
No new billing record exists. Previous dashboard charge confirmation remains
owner-reported; authenticated reconciliation remains unverified.

## State and backup evidence

Private source:
`/Users/Ouroboros/.codex/agroscan-canaries/m6-winter-20261119/canary.sqlite`.
Integrity ok, zero foreign-key violations, one expected case, 0 authority/calls/
dispatch_receipts/outbox/reports. All four source hashes match; case payload hash
`5fe4873335a742af81dfc39787ce150d836c7c1a3886ec5911a74f832c20d433`.

Backup:
`/Users/Ouroboros/.codex/agroscan-canaries/m7-preflight/backup-20261119-211056`.
Rechecked backup DB hash and all four exported attachment hashes against its
verification.json. The stored restore verification confirms case, jobs, authority
and accounting identity, integrity and both holds in the isolated restored copy.
This is the real-canary backup, not offline-restored.sqlite from the mock exercise.
Neither original case nor backup was changed in this preflight.

## Stage analysis, PDF and final state

There are no real OBSERVING or REASONING outputs to evaluate. Per-photo detections,
semantic evidence grounding, hypothesis calibration and agronomic correctness
cannot be inferred from mocked tests or the previous shapes probe.
[Sanitized stage status](MILESTONE_7_STAGE_STATUS.json) explicitly records both as
NOT_DISPATCHED, not empty successful answers.

Final case state: **RECEIVED**. No live PDF generated; the earlier
OFFLINE_LAYOUT_ONLY.pdf is not a canary result. No schema/latency/accuracy PASS
is claimed. Delivery HOLD remains active, global financial HOLD remains effective,
no MAX/client message was sent, v6.6 and Server B were untouched.

## Reproduction and recovery

```sh
cd /Users/Ouroboros/.codex/worktrees/agroscan-v7/AUTOMATIZATION
/Users/Ouroboros/AUTOMATIZATION/.venv/bin/python -m unittest discover -s tests/v7 -q
```

There is no failed paid attempt to recover or retry. Keep the existing DB and
backup. Do not reset history, repurpose the old probe grant, flip the exposure
verification flag or run the existing execute command against an invented grant.
After the authorization-model mismatch is correctly resolved and credentials are
available to the actual isolated process, recheck hashes/state and use the same
already granted case/70 RUB/two-attempt scope; do not ask redundant permission.
Any changed case, additional call or expanded budget is outside that scope.
