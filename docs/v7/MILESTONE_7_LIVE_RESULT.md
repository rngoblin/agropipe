> Superseded by [OBSERVING failure investigation](M7_OBSERVING_FAILURE.md).
> The owner subsequently launched the canary and interrupted its first request.
> One consumed dispatch, UNKNOWN result, dashboard charge 2.9382 RUB. No retries
> authorized; the launcher below must not be run again. Remaining text records
> the historical pre-execution state, not current readiness.

# M7 authorization correction — READY FOR OWNER TERMINAL

2026-11-20. Branch `feature/agroscan-v7`; source baseline `5e2a28a`.
Owner authorization remains valid. No repeated authorization is requested.
No paid inference executed: the credential exists only in the owner's terminal.
Production remains NO-GO; this readiness applies only to the isolated canary.

## Financial semantics

| Field | Meaning / evidence |
|---|---|
| LOCAL_AUTHORIZATION_LIMIT | 70 RUB, enforced by case_micro; local application authority |
| PROVIDER_KEY_BUDGET | OWNER_REPORTED configured; exact amount and independent verification unavailable |
| PROVIDER_HARD_SPEND_CAP | NOT_VERIFIED; no external spending guarantee claimed |
| External overspend risk | Explicitly accepted in scoped v2 authority with owner-reference |

The new `agro.v7.case-authority/v2` requires explicit financial terms and risk
acceptance, exact case/database/configuration/request/template bindings, expiry,
privacy permission and owner approval. The legacy verified-exposure path remains
validated; v1 cannot smuggle the new exception. Normal workers remain mock-only.
No global bypass or removal of default financial HOLD was added.

Public [ProxyAPI tariff](https://proxyapi.ru/models/qwen/qwen4-max), checked
2026-11-20: model qwen/qwen4-max, 300 RUB/M input, 900 RUB/M output.
For each stage: 100000 input allowance and 1024 requested output tokens plus 10
conservative allowance = 30.9306 RUB. Reasoning tokens belong within output usage,
not an additional duplicate charge. Both stages: 61.8612 RUB <=70 local authority.
Request ceiling 35 RUB; case 70; daily/aggregate 80. Previous unresolved probe
exposure 10 RUB remains charged to aggregate/day allocation, never released by
this authorization. Planned combined retained exposure is 71.8612 RUB <=80.
Exact future cost is unknown until usage arrives; bounds are conservative local
estimates, not an external guarantee. Public modality labeling remains text-only;
the previous synthetic visual probe is limited empirical evidence, not agronomic
validation or a guarantee for this four-image case.

Atomic reservations, two-stage capacity check, currency isolation, fenced leases,
immutable dispatch receipts, UNKNOWN/discrepancy stop, and zero automatic retries
remain unchanged. One provider dispatch per stage; REASONING only follows validated
persisted observations. Failed/ambiguous outcomes cannot cause paid redispatch.
Both successful checkpoints and internal PDF remain durable, with delivery HOLD.

## Verified state

Real case: `51599d8b05ab495085aa426aa0f39451`, four images, RECEIVED.
Private database: `/Users/Ouroboros/.codex/agroscan-canaries/m6-winter-20261119/canary.sqlite`.
All source tables match the verified real-case backup (including pending jobs and
empty authority/call/receipt/report/outbox tables); integrity and foreign keys pass.
Backup: `/Users/Ouroboros/.codex/agroscan-canaries/m7-preflight/backup-20261119-211056`.
Backup DB SHA and all four redundant attachment SHA values rechecked. Original
image bytes are also embedded in the database. Prior isolated restoration evidence
is in verification.json. No mock-case backup was substituted.

The owner explicitly permitted image transfer through ProxyAPI. Crop remains
UNKNOWN with owner text “озимые”; no expert labels invented. Provider retention,
key budget enforcement and full-case quality remain independently unverified.
Financial gate currently closed (no installed grant), delivery_hold=1. Local
inference_hold=0 is a separate processing switch, not financial permission.
No production files/services, deployments, MAX or Server B were accessed/changed.

## Secure execution

Run once in the terminal where AGROSCAN_V7_QWEN_API_KEY is already exported:

```sh
bash /Users/Ouroboros/.codex/agroscan-canaries/m6-winter-20261119/run-authorized-canary.sh
```

The launcher checks key presence without printing it, disables shell tracing,
selects ProxyAPI and its fixed default endpoint, and invokes the existing canary
command with the exact database, private authorization-v2.json and SHA pin:
`49450cfd7535ec7fff4fcd6c864fefe9b31aa1761fdaba603c560549f3f1c777`.
It inherits the terminal environment; no key enters arguments, shell history,
source, reports or artifacts. Authorization file mode 0600; launcher 0700.
Expires **2026-11-21 08:22:42 +05:00**. Expiry refuses dispatch; do not edit the
file/hash or create a second grant to bypass the refusal. The scoped authority is
prepared, not installed; only the owner-terminal execution imports it.

HTTP retries=0, redirects disabled, transport diagnostics suppressed during v7
calls. Existing credential-echo rejection, bounded identifiers, safe errors and
redaction regression tests remain active. No secret was searched or disclosed.

## Recovery and evidence

After any interruption, preserve the live database, WAL and outputs. Do not restore
an old backup over dispatch history, delete reservations, reset jobs or retry a
paid stage. Inspect immutable receipts/checkpoints and accounting offline first;
uncertain in-flight outcomes retain UNKNOWN exposure. A valid observation checkpoint
survives failure of reasoning. Local recovery must respect consumed receipts and
expiry; no extra dispatch is authorized. Backup restoration is for an isolated
inspection location with both holds, never a means of replaying spent authority.

Current live stage status: OBSERVING NOT_DISPATCHED; REASONING NOT_DISPATCHED.
New actual calls/cost/reservations: 0. No latency, live schema result, actual usage
or live PDF exists yet. Prior 10 RUB exposure remains UNRECONCILED. Future reported
usage-derived cost is not external billing reconciliation. Successful API/schema
results never establish agronomic accuracy; expert assessment remains necessary.

## Regression verification

```sh
cd /Users/Ouroboros/.codex/worktrees/agroscan-v7/AUTOMATIZATION
/Users/Ouroboros/AUTOMATIZATION/.venv/bin/python -m unittest discover -s tests/v7 -q
uv tool run --from ruff ruff check agroscan_v7 tests/v7 --select F
```

149 offline tests pass, including successful two-stage/PDF mock, rejected false
verification claims, missing risk acceptance, v1/v2 distinction, offline-scope
refusal, budget exhaustion before HTTP, and timeout with no redispatch. Existing
security, image/schema validation, recovery, stale lease and UNKNOWN tests pass.
Only the existing Starlette/httpx deprecation warning appears. Operational files
and photos remain outside git; this commit contains code, tests and documentation.
