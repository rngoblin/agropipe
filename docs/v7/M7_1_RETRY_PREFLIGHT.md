# M7.1 controlled retry preflight

2026-11-20. Baseline e488d08. **OFFLINE PASS; STOP BEFORE PAID DISPATCH.**
No additional paid request has been authorized or made. Request separate owner
approval for the narrowly scoped OBSERVING-only candidate below. No reused grant.

## Scope and preserved evidence

Original case 51599d8b05ab495085aa426aa0f39451 and attempt
257dd84c2463497997807769bb545f12 remain UNKNOWN_PROVIDER_OUTCOME, one receipt,
one UNKNOWN settlement, no provider metadata. The original database and its
immutable authority/results were not changed. Dashboard evidence remains
request 5067973d-d528-4cc2-9f8e-6a711b411fb9, 6722/1024 tokens, **2.9382 RUB**.
That charge is evidence, not an authorized reconciliation or reserve release.

A new disabled candidate copies the same four-photo payload into dedicated storage:
`/Users/Ouroboros/.codex/agroscan-canaries/m71-retry-20261120/canary.sqlite`.
Candidate ID: `c6bd7434f19940bc92fe12fb97adbd28`.
Only intake/READY normalization exists. No authority installed, no provider calls.
`authority.proposal.json` has expires=0 and no risk/approval references; it cannot
execute. No final authorization.json or approval SHA has been minted. This is a
linked retry, not a new logical case used to reset cumulative case spending.
Both databases retain delivery HOLD. No production v6.6 files/services or MAX touched.

## Signals and terminal independence

New offline subprocess regression sends real OS SIGINT and SIGTERM while
MockTransport blocks before returning response headers. Both result in exactly
one reserved call, immediate UNKNOWN settlement and no redispatch. Network sockets
are prohibited in the fixture. SIGTERM now maps to the already-tested interruption
path in the canary CLI. SIGKILL/power loss still requires lease recovery; it cannot
persist a response never received. No attempt is retried after such recovery.

`agroscan_v7.canary_operator detach` starts a separate session with start_new_session=True,
stdin=/dev/null and private file stdout/stderr, close_fds=True. It has no controlling
terminal or parent pipe dependency; normal closure of the launching terminal does
not send it the shell's foreground-group interrupt/hangup. This is not protection
from OS shutdown, process managers killing the session or explicitly targeted signals.
No supervisor restart loop exists. The tests verify child session identity, launch
arguments, and real signal handling, not a macOS GUI terminal closure end-to-end.

A persistent O_EXCL launch marker blocks a second detached launch, including after
launcher failure; it is never automatically cleared. Existing SQLite atomic
reservations, one-use receipts and lease fencing remain the final dispatch guards.
No new key file is created: the detached process inherits the owner's exported key.
Arguments, marker and status contain no secret; log and marker permissions are 0600.
Closing the terminal after successful launch therefore does not remove the child's
inherited credential. Never delete the marker to force another attempt.

## HTTP timeout findings

Current config remains **30 seconds for connect/read/write/pool**, stream=false;
HTTP transport retries=0 and redirects disabled. External job lease is **60 seconds**
(timeout+30). Reservation checks remaining lease >35 seconds before dispatch.
Per [HTTPX timeout documentation](https://www.python-httpx.org/advanced/timeouts/),
read/write timeouts limit individual waits/chunks, not total wall-clock duration.
Connection, request upload and waiting for headers can therefore total >30 seconds;
slow progress can extend overall duration. No exact provider latency was measured
for the failed request. Its dashboard timestamp is not client elapsed time.

There is no hard total HTTP deadline or lease renewal during the exchange. If total
elapsed exceeds the 60-second lease, fencing can reject a late result; recovery
retains UNKNOWN without retry. This is a remaining operational risk, not grounds
to weaken fencing or silently expand timeouts. A 120-second read timeout is not
introduced without a corresponding lease/deadline design and new config binding.
The proposed retry retains 30/60 settings. Monitor elapsed time; do not assume the
provider stopped or charged nothing when a timeout/lease expiry occurs.

## Output budget assessment

Original pinned request uses max_completion_tokens=1024 (not max_tokens),
reasoning_effort=minimal, json_object and four photos. The prompt already contains
a compact observation-only schema, source references and uncertainty requirements;
it does not bound the number or length of findings. The original provider output
exactly hit 1024. This signals a risk but no body or finish_reason survives to prove
truncation. 1024 cannot be certified sufficient for four photos from this evidence.
4096 would provide useful headroom, but neither its necessity nor sufficiency is
validated. **No token, prompt, schema or reasoning configuration changed.**
The current proposal uses 1024 and explicitly accepts the risk of another invalid
or incomplete output; a future 4096 proposal requires separately reviewed scope.
See M7_OBSERVING_FAILURE.md for route-contract limits and reasoning accounting.

## Exposure: no double counting

Immutable carry-forward components:
- Historical synthetic probe unresolved exposure: 10.0000 RUB.
- Interrupted OBSERVING local reserve: 30.9306 RUB.
- Opening exposure for the new isolated retry: **40.9306 RUB**, counted once.

Do not also add dashboard charge 2.9382 to its 30.9306 reserve: the reserve already
covers that charge. Do not add the new ledger's opening exposure a second time when
aggregating the original ledgers. Original UNKNOWN blocks reuse of its database;
a future explicit linked-retry approval must acknowledge the carried UNKNOWN.
No new authority is issued merely because the arithmetic fits.

Rates: 300 RUB/M input and 900 RUB/M output, as verified in M7 investigation.
100000 input bound, 1024 requested output, reservation output 1034 (+10 existing
conservative cushion). Per-stage reserve **30.9306 RUB**. No external hard cap is
claimed. No exact expected charge can be promised; with the old measured usage it
would again be 2.9382, but that is only a comparison, not a forecast.

| Proposed path | New dispatches | New reserve | Including opening 40.9306 | Cumulative original case (excluding historical probe) |
|---|---:|---:|---:|---:|
| OBSERVING only, 1024 | 1 | 30.9306 | **71.8612** | **61.8612** |
| OBSERVING then REASONING, each 1024 | at most 2 | 61.8612 | **102.7912** | **92.7912** |
| Hypothetical OBSERVING 4096 only | 1 | 33.6954 | 74.6260 | 64.6260 |
| Hypothetical OBSERVING 4096 + REASONING 1024 | at most 2 | 64.6260 | 105.5566 | 95.5566 |
| Hypothetical both 4096 | at most 2 | 67.3908 | 108.3214 | 98.3214 |

OBSERVING-only fits the existing aggregate80 and cumulative case70 envelope,
but needs **separate approval for one additional attempt**. Candidate case_micro
is restricted to remaining case allowance 39.0694, opening40.9306, day/global80,
request35; two-stage paths do not fit and must not be launched under these limits.
A two-stage approval would need explicit expanded cumulative case/aggregate limits,
not just relabeling the retry as a new case. Success of OBSERVING alone does not
permit REASONING, reporting or delivery.

New immutable `observing_only=true` policy restricts provider reservation to
OBSERVING; its capacity precheck reserves one stage rather than two. Canary stops
after persisted valid observations. A queued REASONING job cannot obtain a paid
reservation under this policy even if another worker is invoked. Defaults preserve
existing two-stage enforcement. A regression verifies one call and no reasoning.
The legacy max_calls field remains two for compatibility; the immutable stage
restriction plus per-job unique receipt enforce **one actual permitted dispatch**.

## Read-only monitoring (safe now)

```sh
cd /Users/Ouroboros/.codex/worktrees/agroscan-v7/AUTOMATIZATION
/Users/Ouroboros/AUTOMATIZATION/.venv/bin/python -m agroscan_v7.canary_operator --database /Users/Ouroboros/.codex/agroscan-canaries/m71-retry-20261120/canary.sqlite status
```

Use the original database path instead to inspect the interrupted attempt. Status
uses SQLite mode=ro and query_only; no recover/claim/migration or provider calls.
It shows stages/job state, dispatch timestamp, elapsed wall time since dispatch,
lease deadline and latest recorded call/settlement. Elapsed is explicitly not
provider latency and continues after stop. A pending event means no response has
been durably recorded, not proof the server is idle. It never exposes payloads,
credentials or arbitrary provider error strings. Repeating status is read-only.

## Proposed detached invocation — NOT executable until separately approved

After separate approval only, create a fresh private authorization.json bound to
this candidate, observing_only=true, 40.9306 carry-forward and remaining39.0694 case
allowance; record explicit accepted risk, owner reference and <=24h expiration.
The command below expects that **currently absent file** and cannot grant authority:

```sh
cd /Users/Ouroboros/.codex/worktrees/agroscan-v7/AUTOMATIZATION
export AGROSCAN_V7_QWEN_PROVIDER=proxyapi
unset AGROSCAN_V7_QWEN_ENDPOINT
# Existing key must already be exported privately; never put it in this command.
AGROSCAN_RETRY_APPROVAL_SHA="$(shasum -a 256 /Users/Ouroboros/.codex/agroscan-canaries/m71-retry-20261120/authorization.json | awk '{print $1}')"
/Users/Ouroboros/AUTOMATIZATION/.venv/bin/python -m agroscan_v7.canary_operator --database /Users/Ouroboros/.codex/agroscan-canaries/m71-retry-20261120/canary.sqlite detach --authorization /Users/Ouroboros/.codex/agroscan-canaries/m71-retry-20261120/authorization.json --approval-sha256 "$AGROSCAN_RETRY_APPROVAL_SHA"
```

Do not substitute the old authorization or disabled proposal. Two-stage execution
uses the same launcher with a separately reviewed two-stage grant and expanded
budgets; no such file/command grant is prepared. Do not reuse the one-stage candidate
after an attempt. Monitor instead of pressing Ctrl+C. On any failure preserve DB,
WAL, marker and private output; inspect receipts before any recovery. Never restore
pre-dispatch backups over live history or manually requeue a paid job.

## Verification

159 offline tests PASS, 8.657s; Ruff F checks PASS. Added tests: actual SIGINT/SIGTERM
in detached subprocess at simulated header wait, immutable one-stage restriction,
read-only monitor bytes unchanged, detached launch settings and duplicate marker.
Existing tests cover stale fences, UNKNOWN, response loss and precommit crashes.
No paid call, output-limit change, reconciliation, reserve release or delivery.

```sh
/Users/Ouroboros/AUTOMATIZATION/.venv/bin/python -m unittest discover -s tests/v7 -q
uv tool run --from ruff ruff check agroscan_v7 tests/v7 --select F
```
