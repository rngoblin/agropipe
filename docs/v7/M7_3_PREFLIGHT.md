## Budget comparison correction — 2026-11-20

The owner supplied key settings showing limit70 RUB, balance-query permission
checked, and usage4.56 RUB (rounded display). Displayed remaining is approximately
65.44 RUB, enough for proposed new33.6954 RUB. These are owner-supplied screenshots,
not an authenticated GET result; GET still returns403 for an unresolved reason.
No external budget increase is needed based on this evidence.

Correct comparison: provider remaining allowance >= new reservation. Do not require
provider key limit >= local aggregate105.5566 RUB: retained local reserves are not
provider spending. Local aggregate authorization/reservation enforcement is unchanged,
including historical71.8612 RUB exposure. Inconsistent remaining > key limit still
fails closed. Screenshot evidence does not silently become authenticated evidence;
the automated authenticated check remains NO-GO after403. No new dispatch or grant.
A future owner-reviewed launch must explicitly accept the screenshot evidence level
and separately authorize the one new request; no repeated balance polling is needed.

# M7.3.1 current preflight — 2026-11-20

Baseline496e908. **PREFLIGHT NO-GO: active provider key budget/remaining allowance
still UNKNOWN.** No paid calls authorized, no automatic launch. Historical M7.3
text below is superseded where it lists max_tokens or missing second screenshot
as blockers. Owner-terminal credential access is the supported procedure, not a
requirement to copy the credential into the agent environment.

## Resolved checks

- Use max_completion_tokens=4096. Same family was accepted by previous real ProxyAPI
  requests at1024; offline4096 payload construction and strict validation pass.
  max_tokens is deliberately not introduced. No4096 live probe is claimed.
- reasoning_effort=minimal is the last confirmed request configuration and is
  documented by ProxyAPI. M7.1 returned242 reasoning tokens. Retained unchanged;
  exact internal allocation/effect of minimal is unverified, not silently disabled.
- New owner screenshot matches transport ID086fd5ce-d9d6-4eb5-a371-dc74ad529391.
  Charge1.62492 RUB is explained by2114 uncached input +4608 cache-read +1024 output.
  See updated billing worksheet. It is owner-supplied external dashboard evidence,
  not an independently authenticated export. No historical reserve is released.
- Prepared case41d0047f13554d3f8b54047ca19ad28e, four photos, original payload/request
  hashes, delivery HOLD and exact prepared-backup table equality rechecked. No
  installed authority, no provider calls, no dispatch receipts, no outbox.
- Existing exposure71.8612 RUB unchanged; proposed33.6954; aggregate105.5566.
  Provider key budget is a separate unknown and is not inferred from these numbers.
- Existing detached worker uses a new session, private output and an exclusive
  durable PID/launch marker. DB attempt/receipt provide durable dispatch identity.
  No automatic restart/retry, no REASONING, financial/delivery HOLD, v6.6 isolation.

## Operator action now: read-only budget verification

In the owner's terminal where the SAME intended API key is already exported:

```sh
cd /Users/Ouroboros/.codex/worktrees/agroscan-v7/AUTOMATIZATION
/Users/Ouroboros/AUTOMATIZATION/.venv/bin/python -m agroscan_v7.proxyapi_balance
```

This only performs GET https://api.proxyapi.ru/proxyapi/balance, documented in
[ProxyAPI balance documentation](https://proxyapi.ru/docs/balance). No model request,
no budget change, redirects/retries disabled,15s timeout,16KB response bound.
HTTP diagnostics suppressed; output contains only approved numeric budget fields
and fixed status messages. Existing environment key is neither printed nor written.
Agent did not execute the GET: its credential is absent. Mocked GET tests pass.

Minimal checklist:
1. Ensure the terminal uses the intended dedicated key, not another account/key.
2. Run the command and retain its sanitized output with timestamp. It must provide
   budget.limit/used and remaining balance; account balance alone does not identify
   a key restriction. The previous999.87 RUB dashboard is not key-budget evidence.
3. Correct gate: remaining >=33.6954 RUB, independently of local aggregate exposure. If smaller,
   report NO-GO; do not change budget. A PASS checks this proposal, not external cap.
4. On403/missing permission, inspect that key's budget settings in the cabinet and
   provide limit/used/remaining and timestamp (without the key); label these values
   owner-supplied. If authenticated checking is required, the owner must separately
   arrange balance permission. This task does not change permissions or limits.

A key with no budget in the GET response stays NO-GO pending explicit review;
we do not invent a numeric key ceiling from account balance. No API transaction
history endpoint is guessed. Existing cabinet transactions can be inspected without
inference. Full response logs were not enabled and cannot restore prior response.

## Future execution — only after budget review AND separate owner authorization

Do not run now. Existing private authority.proposal.json is expires0, and the final
authorization.json is absent. New authority must bind exactly this case/config,
observing_only=true, new33.6954 and opening71.8612, total105.5566; no previous grant.
The following invocation inherits the same exported credential without printing or
persisting it. It launches only on explicit invocation, independent of terminal:

```sh
cd /Users/Ouroboros/.codex/worktrees/agroscan-v7/AUTOMATIZATION
export AGROSCAN_V7_QWEN_PROVIDER=proxyapi
unset AGROSCAN_V7_QWEN_ENDPOINT
AGROSCAN_M731_APPROVAL_SHA="$(shasum -a 256 /Users/Ouroboros/.codex/agroscan-canaries/m73-preflight-20261120/authorization.json | awk '{print $1}')"
/Users/Ouroboros/AUTOMATIZATION/.venv/bin/python -m agroscan_v7.canary_operator --database /Users/Ouroboros/.codex/agroscan-canaries/m73-preflight-20261120/canary.sqlite --output-tokens 4096 detach --authorization /Users/Ouroboros/.codex/agroscan-canaries/m73-preflight-20261120/authorization.json --approval-sha256 "$AGROSCAN_M731_APPROVAL_SHA"
```

Read-only monitoring, safe without key and safe now:

```sh
/Users/Ouroboros/AUTOMATIZATION/.venv/bin/python -m agroscan_v7.canary_operator --database /Users/Ouroboros/.codex/agroscan-canaries/m73-preflight-20261120/canary.sqlite status
```

Never delete a launch marker or reuse an attempted grant. If interruption occurs,
preserve receipts, response diagnostics and reservations; inspect before recovery.

## Tests

Baseline171 tests PASS in9.378s. Extended174 tests PASS in9.233s; Ruff F PASS.
New tests verify GET-only fixed endpoint, numeric output filtering, missing key
without network, insufficient/missing key budget and denied access. Existing tests
cover4096 payload, unsupported reasoning rejection, interruption/restart, distinct
authorities, backup/restore and no REASONING. No paid API request or external key
budget modification. Reproduction commands remain below.

---

# M7.3 final OBSERVING preflight

2026-11-20; branch feature/agroscan-v7; baseline ce28f48, initially clean.
**PREFLIGHT NO-GO. No billable call authorized or executed.**

## Mandatory checks and blockers

| Check | Finding |
|---|---|
| Local durable budgets, isolation and old exposure | PASS;71.8612 RUB retained; no old grant reused |
| Four-photo identity and sanitized payload | PASS; original source hashes match verified manifest; JPEG metadata stripped |
| Prepared-case backup and isolated restoration | PASS; all tables match, integrity ok, temporary restored copy held and removed |
| Detached execution, signals, no redispatch, one-stage restriction | PASS in existing and new offline tests |
| Usage durability before domain validation | FIXED: fsynced receipt and bounded raw snapshot before JSON/schema validation |
| Key available to agent | NO: credential-related blocker |
| Current key limit/remaining balance | UNKNOWN: financial/credential blocker; cannot verify compatibility with105.5566 |
| Independent billing reconciliation | Missing exports: financial evidence blocker; worksheet prepared, no reserves released |
| Literal max_tokens=4096 on this route | NOT VERIFIED: provider-contract blocker if this exact alias is required |
| max_completion_tokens alternative | Existing route accepted1024; documented parameter, offline4096 request prepared; no new live validation |
| reasoning_effort=minimal | Documented and accepted by actual M7.1 route; numeric effect/disable guarantee not claimed |
| Separate new one-call authority | Not granted; proposal expires0, no authorization installed |

No external hard cap is inferred from a local reservation or an owner-reported key
setting. A provider budget below the required aggregate, or remaining funds below
the new reserve, returns NO-GO. Neither missing credentials nor financial evidence
is resolved by a successful offline test. Production remains NO-GO.

## Parameter contract

Endpoint https://api.proxyapi.ru/v1/chat/completions; model qwen/qwen4-max; RUB.
[Text-generation docs](https://proxyapi.ru/docs/text-generation) describe max_tokens,
but support of that literal4096 alias for Qwen4-Max was not proven by prior calls.
Actual requests used max_completion_tokens. [Cost docs](https://proxyapi.ru/docs/cost-of-request)
use that field as output bound; do not silently replace it with an unverified alias.
The proposed invocation uses max_completion_tokens=4096 and requires acceptance of
this explicit interpretation; no claim of a completed4096 live probe is made.

[Reasoning docs](https://proxyapi.ru/docs/reasoning) document minimal through high.
M7.1 accepted minimal and returned242 reasoning tokens within1024 completion usage.
Accounting includes them once. The numeric reasoning allocation and disabling
reasoning are not verified; no none/enable_thinking/undocumented parameter is added.
Unsupported parameters can be rejected or ignored by the upstream model according
to public docs, so accepting HTTP200 alone cannot establish parameter semantics.
Minimal is the compatible existing configuration, not an invented fallback.

[Current pricing](https://proxyapi.ru/models/qwen/qwen4-max):300 RUB/M input,
900 RUB/M output, verified from public documentation during this investigation.
No authenticated balance, history or metadata call occurred: credential absent.
Read-only budget access and missing evidence are detailed in the billing worksheet.

## Payload and output review

Private disabled candidate:
`/Users/Ouroboros/.codex/agroscan-canaries/m73-preflight-20261120/canary.sqlite`.
Case41d0047f13554d3f8b54047ca19ad28e, RECEIVED, no authority/call/receipt/outbox.
Payload hash5fe4873335a742af81dfc39787ce150d836c7c1a3886ec5911a74f832c20d433
matches both previous four-photo cases. Owner permission to transmit these photos
was explicit. Crop/context remain UNKNOWN, not silently winter_wheat.

| Photo | Sanitized dimensions | JPEG bytes | Source SHA-256 |
|---|---|---:|---|
| photo-1 |1200×1600|308986|976bfc013df92ffd32840fe8a6679787d2bbe17d87f1d01045c39d89d7b3987d|
| photo-2 |1280×960|566670|93afea7512b31a38990c3e52394cbb7ed5c0466b61ed3f013dac8ffd5e3e9dd3|
| photo-3 |1200×1600|329458|a3c66ad72cfbda7e17a0f5a7cceabe8adc4935fb060bc5ac85fc1a839391efe5|
| photo-4 |1280×960|469399|1dd1d56187949620d527fd3bbe81c63aec6bc3433de7b9770d10d4d61c1dd181|

Private verification.json also records sanitized SHA values; originals match the
M7 backup manifest, and decoded images have no EXIF. Visible watermarks/timestamps
are pixels, not removed metadata and not independently verified field context.
Expected evidence: plant overview, field close-up, root/base detail, field overview;
no expert diagnostic labels or precise disease expectations are fabricated.

Prompt observations-v1.txt is unchanged, SHA
da7db3f300f14ec40baa19c8e883649bcc3b15a71352d40b1de6540454b6fa0a.
Schema agro.v7.observations/v1 retains schema/crop/uncertainty/observations/
missing_evidence, with id/kind/text/source_refs per finding. Compact JSON and shared
uncertainty could reduce repetition, but no task/schema/prompt semantics changed.
M7.2 estimates4–12 concise findings at664–2414 visible tokens by a rough byte
heuristic; adding illustrative1024 reasoning headroom yields1688–3438. This supports
4096 as a candidate, not a guaranteed tokenizer bound or agronomic quality claim.

Request bytes2235705; heuristic input8941; financially reserved input100000.
New request hash5ddbcc52576532b71c05835930e9057d7053e66dfed58d6ab8d9c533c2a40c9a;
config hashe43a4221ac67ef6a4bca4a40544d78e052566dbe6a813b9637a842ec980a9d67.
Changed output config cannot reuse an old config-bound grant.

## Financial proposal (disabled)

Exactly one new OBSERVING, observing_only=true, no REASONING/retries/delivery.
100000 input allowance +4106 output reservation (4096 requested plus existing10
cushion):30 +3.6954 = **33.6954 RUB**. Existing71.8612 +new33.6954 =
**105.5566 RUB** aggregate. Cumulative linked agronomic case excluding unrelated
probe10 becomes95.5566, requiring explicit expanded cumulative scope.
No external cap is promised. Historical first2.9382 screenshot and second2.9382
usage calculation do not lower these reservations. New request/case proposal33.6954,
day/global105.5566, opening71.8612. Expiry0 and missing approvals make it disabled.

New provider_budget_review is a pure preflight helper: missing/owner-reported
values cannot pass the authenticated-evidence gate; insufficient limit or remaining
balance returns NO-GO. Currency/provider mismatches are rejected. It neither fetches
credentials nor authorizes spending nor changes external limits. Provenance must
come from a verified retrieval, not a caller merely labeling arbitrary JSON.

## Execution and diagnostic safety

Detached session, private output, exclusive launch marker and no restart loop stay
unchanged. SIGINT/SIGTERM leave UNKNOWN; SIGKILL/host loss relies on fenced recovery.
HTTP connect/read/write/pool timeout30s; lease60s. No hard total request deadline:
a long exchange can exceed lease and become UNKNOWN rather than overwrite results.

Technical correction: before domain parsing/validation, the pipeline now writes a
private fsynced attempt.receipt.json with validated provider usage/finish/status,
request hash and validation_outcome=PENDING. The redacted bounded body snapshot is
also written before validation, including potentially successful responses, so a
crash before domain validation need not lose received evidence. Final transactional
metadata records validation and receipt_status. Receipt never auto-settles billing
or authorizes redispatch on restart; immutable original outcomes remain untouched.
A failed receipt write is explicit PERSIST_FAILED and does not erase billing usage.

Raw body permission0600/dir0700,1MB/file and16MB total, same seven-day body deletion
policy and safe redaction as M7.2. Idempotent file reuse requires identical bytes;
conflicts never overwrite. Sanitized metadata receipts contain no content, persist
with the audit evidence (not deleted by raw-body TTL), and count toward quota.
This supersedes M7.2's failure-only snapshot statement: prevalidation capture is
needed for the crash boundary. Body/receipt quota failure does not enable retry.
No old missing body or historical metadata was fabricated.

Prepared-backup.sqlite exactly matches current candidate including embedded photos,
jobs and empty authority. Integrity/foreign keys verified; restored into an isolated
temporary location, all tables compared, then both holds set before removal. Prior
pre-dispatch M7.1 backup cannot stand in for post-dispatch state; fresh prior-1.sqlite
and prior-2.sqlite copies preserve the actual current old ledgers. No original
backup or source ledger changed.

## Exact proposed invocation — do not run

The final authorization.json and approval are deliberately absent. After blockers
are resolved and separate owner approval, use the new optional output flag (default
remains1024 for all existing scripts):

```sh
cd /Users/Ouroboros/.codex/worktrees/agroscan-v7/AUTOMATIZATION
export AGROSCAN_V7_QWEN_PROVIDER=proxyapi
unset AGROSCAN_V7_QWEN_ENDPOINT
AGROSCAN_M73_APPROVAL_SHA="$(shasum -a 256 /Users/Ouroboros/.codex/agroscan-canaries/m73-preflight-20261120/authorization.json | awk '{print $1}')"
/Users/Ouroboros/AUTOMATIZATION/.venv/bin/python -m agroscan_v7.canary_operator --database /Users/Ouroboros/.codex/agroscan-canaries/m73-preflight-20261120/canary.sqlite --output-tokens 4096 detach --authorization /Users/Ouroboros/.codex/agroscan-canaries/m73-preflight-20261120/authorization.json --approval-sha256 "$AGROSCAN_M73_APPROVAL_SHA"
```

Key must already be privately exported; do not put it in arguments/history/report.
No old authorization is valid for this new case/config. The command is a proposal,
not permission. Read-only status remains available without any credential.

## Regression evidence

Baseline167 tests PASS (8.835s). Extended suite tests prevalidation crash with
persisted usage/body and UNKNOWN/no retry, evidence-level/budget mismatch gate,
unsupported reasoning/alias refusal, and4096 configuration/request binding. Existing
reconciliation immutability, backup/restore, distinct authorities, signals, length,
raw-storage failure and one-stage-only tests are retained.

```sh
/Users/Ouroboros/AUTOMATIZATION/.venv/bin/python -m unittest discover -s tests/v7 -q
uv tool run --from ruff ruff check agroscan_v7 tests/v7 --select F
```

Final disposition: **PREFLIGHT NO-GO** for credentials, financial evidence and the
unverified literal max_tokens alias. Local technical fixes do not resolve these
external facts. Do not infer live compatibility, reconciled billing or agronomic
accuracy from offline tests. Global financial HOLD/delivery HOLD remain; v6.6 untouched.

Final checks: **171 tests PASS in 9.022s; Ruff F checks PASS**. Existing Starlette/httpx deprecation warning only. No historical ledger modifications or external paid requests.
