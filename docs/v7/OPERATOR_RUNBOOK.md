# v7 operator runbook — isolated offline operation

Production NO-GO. Use v7 paths and credentials only. Normal inference/delivery transports are mock-only; no control here enables live spending or MAX sending. Keep v6.6 running independently. Local maintenance CLI relies on OS access to private files, not a remote admin endpoint. Dashboard commands require role-bound bearer authentication and are audited.

## Normal processing

Initialize a fresh private disposable environment with `python -m agroscan_v7 --output-dir /absolute/private/new-demo`. This runs all three synthetic examples; it is not an empty production initializer. Synthetic access/financial authority expires after one hour. Reproduce later in a new directory; do not rewrite old authority rows. Production renewal/reconciliation is a separate unimplemented gate.

Run `python -m agroscan_v7.operator --directory /absolute/private/new-demo --port 8077` with a unique `AGROSCAN_V7_ADMIN_TOKEN` (32+ characters) in a protected environment, optionally a distinct operator token. Bind remains 127.0.0.1. Login → inspect case/photos/evidence → open PDF → approve or reject. Direct PDF link works where embedded preview is unsupported. Admin grants access for an exact MAX numeric identity, quota and expiry; client activates `/activate TOKEN` in the mock flow. Never paste tokens into case descriptions. Lost activation secret: revoke and issue anew. Repeated accepted ingress returns the original case and consumes no extra quota.

Inference HOLD pauses new inference reservations; delivery HOLD pauses new dispatch. Neither cancels already-started work or changes financial live HOLD. Approval can queue while delivery is held. Expired/revoked grants stay unsent and do not block other clients. If facts need changing, create a new case; rejection/revision only rerenders the same immutable evidence.

## Failure decisions

| Symptom | Operator action |
|---|---|
| Invalid/missing/corrupt photos | Correct the input and submit a new case. Never force validation success. |
| Local rendering failure/overflow | Inspect report/evidence, fix bounded local renderer cause. Use safe retry; attempt cap still applies. Do not shrink unreadably or delete attempts. |
| BLOCKED/FAILED | Read history in case diagnostics. Retry is allowed only for local jobs without provider dispatch records. Exhausted attempts need engineering review/new case. |
| Financial HOLD or expired synthetic authority | Pause inference, inspect budget/authorization. For repeat offline development create a new bounded demo environment; preserve old evidence. No SQL edits or automatic authority renewal. |
| Provider 429/5xx/auth/timeout | Inspect category and exposure. Do not retry dispatched calls. Missing usage leaves UNKNOWN even when HTTP appears rejected. Restore correct credentials only after separate review; that alone does not authorize a call. |
| Provider UNKNOWN/DISCREPANCY | Retain reservation and request identity. Run the read-only reconciliation comparison below; obtain genuine provider evidence separately. No supported operator action clears financial uncertainty or automatically resumes spending. Escalate; do not edit ledger. |
| Access problem | Verify exact identity, activation, quota, expiry and revocation in admin access view. Tokens cannot be recovered from hashes. Reissue only to the authorized identity. Accepted-case quota is not automatically refunded on failure. |
| Delivery UNKNOWN | Use reconcile only with positive mock-remote receipt matching recipient/report. If receipt absent, leave UNKNOWN. Never click repeated send or reset outbox. Real MAX reconciliation has not been implemented. |
| Worker stopped/stale lease | Keep holds on; inspect health and logs. Restart only the isolated v7 local process. Recovery scan fences old attempts; external intents become UNKNOWN. Inspect results before releasing offline holds. |
| Disk low/full | Stop intake and pause both holds if writable; stop v7 worker if not. Move verified backups to approved storage, provision capacity, retain all UNKNOWN evidence. Never delete WAL/DB or edit rows. Run health, backup and recovery after capacity returns. |

## Health, backup and restore — implemented commands

```sh
python -m agroscan_v7.maintenance --database /absolute/private/v7.sqlite health
python -m agroscan_v7.maintenance --database /absolute/private/v7.sqlite backup \
  --destination /absolute/private/new-backup.sqlite
python -m agroscan_v7.maintenance --database /absolute/private/new-backup.sqlite restore \
  --destination /absolute/private/new-restore.sqlite
```

Paths must be private, absolute, nonsymlinked; destination must not exist. Health returns code 2 for alerts (including absent/stale worker), 0 when clear. It reports DB/WAL bytes, free disk, integrity/FK checks, expired jobs, delivery uncertainty, worker age and financial exposure. Worker refuses to claim work below 256 MiB free; this is an emergency floor, not capacity planning or a full-disk guarantee. A failed error-heartbeat write no longer kills the worker. Intake still needs deployment-level admission/volume controls before live traffic.

SQLite online backup includes evidence, immutable PDF bytes, accounting and outbox. Restore prepares both HOLDs in a private staging copy and publishes the destination only after they commit. Failure can leave a hidden `.restore-*` copy for inspection; never start it as the application DB. Final restore cannot overwrite an existing file. Do not copy only the main DB while its WAL is active. Keep the remote/mock receipt store independent: rolling back application data cannot undo a provider send. Recovery after restoration may produce UNKNOWN, requiring independent evidence.

Suggested isolated-test policy: backups daily and before code/config change; retain seven daily and four weekly copies on separately approved storage; verify restore weekly; no automatic retention deletion is shipped. Schedule and offhost transfer require deployment authorization. Current maximum growth depends on original plus normalized inline photos, attempt JSON and PDF revisions. Inspect actual bytes per workload and alert well before the emergency floor (suggest 20% free or less than two full backup sizes). Hash/verify exports; encrypt and restrict access if ever handling authorized personal data.

## Read-only billing comparison

```sh
python -m agroscan_v7.maintenance --database /absolute/private/v7.sqlite reconcile \
  --evidence /absolute/private/billing-evidence.json
```

Manifest: `schema=agro.v7.billing-evidence/v1`, nonempty `attested_by`, `entries` array with exactly `job_id`, `provider_id`, nonnegative integer `billed_micro`, `evidence_sha256` for each charge. Use an independently obtained statement and retain its original privately. The command compares IDs/usage-valued amounts, reports conservative exposure and review flags; it never alters the ledger, clears UNKNOWN or treats the local file as authenticated external billing. Duplicate/unknown jobs are rejected. `externally_verified=false` is intentional. See BILLING_REVIEW.md.

## Logging and alerting

Default web access logs are disabled; store only fixed error categories and opaque IDs, not raw provider errors, bearer/activation tokens, signed URLs or images. Dashboard shows worker phase and durable history. The maintenance health exit code can feed a separately authorized scheduler/monitor. Alert transport, on-call routing, log rotation and watchdog installation are not shipped or activated. In production design, page on UNKNOWN/discrepancy, stale worker beyond 180 seconds, integrity errors, repeated storage errors and queue latency. Do not interpret a running process as successful case processing.

## Planned Server A deployment and rollback — DO NOT EXECUTE NOW

Use a separate unprivileged v7 account, release root `/opt/agroscan-v7/releases/<commit>`, private `/var/lib/agroscan-v7` and `/etc/agroscan-v7`; do not reuse v6 env files, DBs, webhook, ports or service names. Pin Python 3.12 and requirements-v7.txt in its own venv; install native WeasyPrint/Pango/font dependencies and include the two bundled IBM Plex WOFF assets. Preflight port 8077, storage capacity, DB identity and current effective configuration. Validate the exact release archive hash, run all offline tests and a fresh demo before any approved service installation.

A future unit should run only the v7 operator/worker, loopback binding, UMask=0077, NoNewPrivileges, ProtectSystem=strict, ReadWritePaths limited to v7 state, restart on failure with bounded delay. Stage a separate authenticated TLS reverse proxy only after review; current API lacks production rate limiting/session lifecycle. Proposed 1 worker initially; measure CPU/RSS/latency under decoded worst-case images before setting cgroup caps. Do not activate a unit or proxy in this milestone.

Before an approved upgrade: hold both offline controls, stop only v7, make verified backup, record release/config hashes and switch to the tested release. Schema remains 3 in M4. Configuration hash changes because the output reservation now includes ten-token slack: M3 synthetic authority intentionally fails scope matching; do not modify it in place. New bounded offline environment is the tested migration path. Production financial renewal remains blocked.

Rollback: stop only v7, retain current DB and uncertain intents, restore a verified backup to a **new path with both holds**, select the previous compatible release, inspect pending/UNKNOWN operations before any resume. Do not blindly rewind external history or reopen already-dispatched jobs. Do not restart/change v6.6; it remains the independent fallback. A deployment GO, supervised service, backup schedule, live egress, test-bot registration and any paid probe each need separate authorization.

Server A evidence used here is the earlier read-only inventory in AUDIT_V66.md (4 logical CPUs, 7,934 MiB RAM, 63,545 MiB free disk at that inspection). No fresh SSH/production inspection occurred in M4; current headroom and co-resident workload remain unverified. Local macOS three-crop mock demo measured 0.72s wall time and 124,731,392-byte maximum RSS; DB 704,512 bytes including 188,806 PDF bytes. This small synthetic run is not a Server A load test or production SLA. Worst-case decoded 16M-pixel RGB input alone is ~48 MB before decoder copies; one worker and strict image limits are necessary but not a capacity proof. Server B is not imported or contacted by v7.

## M5 probe preparation update

API access is not yet available. Use `python -m agroscan_v7.probe --export /absolute/private/new-review` for a private exact-payload/expected-facts/preflight bundle with no network or reservation. Current decision is NO-GO. Follow QWEN_LIVE_PREFLIGHT.md after secure v7 account configuration and separate explicit owner approval; old v1 authorization documents are refused. The new standalone probe ledger is immutable schema 2, distinct from unchanged case DB schema 3. Do not migrate/delete old probe evidence. Probe billing comparison is available via `python -m agroscan_v7.probe_billing`; it cannot authenticate statements or release exposure. A successful probe is never permission to start a full live case.

## OPEN_BETA — offline implementation, production not enabled (2026-11-23)

Set `AGROSCAN_ACCESS_MODE=open_beta` in the **v7 ingress and worker process
 environments**. Default is `invite_only`; any other value fails closed. This is
not a global financial authorization or a delivery permit. Do not put the setting
into production and expect the currently running legacy handler to understand it.

Implemented v7 behavior:

- Register one additive `open-beta:<MAX user ID>` access row at first contact.
  Zero quota/expiry in this special row are sentinels, never finite allowances.
  `grant_for` does not count admissions or check trial/expiry in open beta.
- `/start`, `bot_started` and obsolete `/activate...` return the beta welcome;
  invalid/expired/revoked old invitations do not block registration or diagnosis.
  Old tokens/clients/admissions are not rewritten. Deep-link/activation secrets are
  not stored. Free-form photo descriptions use crop UNKNOWN, never an inferred crop.
- Existing clients' pending approved reports are not blocked by old invitation
  expiry/revocation in open beta. Approval, recipient binding, report integrity,
  delivery HOLD, scoped live permit and UNKNOWN fencing still apply.
- Switching back to invite_only restores invite checks. Beta sentinel rows do not
  satisfy invite-only admission/delivery; historical valid invitations still work.
- No daily or per-user case count limit was added. The existing serialized worker,
  fenced leases, financial reservations, no-retry rules and image/body limits remain.
- Public access never makes Dashboard administrative APIs public. Webhook secret
  verification remains mandatory. Financial HOLD produces a clear intake message;
  invalid photos produce instructions. These are adapter response texts; connecting
  outbound welcome/status messages to real MAX still requires an approved production
  integration, not treating a webhook JSON ACK as a visible chat message.

Official `bot_started` shape checked against
[Update](https://dev.max.ru/docs-api/objects/Update/). Tests:
`python -m unittest discover -s tests/v7 -q` (206 passing at this change).

### Active bot and minimal production change plan — NOT EXECUTED

Read-only systemd inspection confirmed `agropipe-bot.service`, PID 167202, working
release `/home/nikita/agropipe-r10/releases/1464c6c41cf5f3d59a03164ae2320263962eba87`.
The literal activation error is in that release's `bot.py:1240`, in the
`_agroscan_access` branch. That is the legacy route, not the v7 adapter.
`bot.py:1242` also gates non-owner intake via `client_access.store().can_start`.
`intake.py` checks access again at assembly. `bot.py:1158` additionally enforces
`intake.daily_case_budget`; merely removing activation does NOT remove that limit.

Smallest route-preserving production option is an explicitly reviewed legacy
compatibility patch, not changing the webhook or swapping all traffic to v7:

1. Build a separate release from the **active** revision. Add the same two-value
   access-mode policy to `client_access.py`; add new beta identity/entitlement rows
   without editing historical invites. Its legacy FK/schema differs from v7: reuse
   existing admission binding while making beta grants quota/expiry independent.
   Retain case classification, reserve/begin_execution/check_case/consume binding;
   do NOT simply set `AGROPIPE_CLIENT_ACCESS_ENABLED=0` or reuse premium activation.
2. In `bot.py` handle `/start`, bot_started and `_agroscan_access` with the welcome
   and idempotent beta registration before activation validation. In open beta skip
   only the personal daily-case rejection at submit; do not raise its numeric limit.
   In `intake.py` retain photo bounds, durable assembly, MAX user binding and global
   scheduling/budget checks. Match the welcome's four-photo promise at real intake.
3. Before deployment, run that release's legacy acceptance tests for new/old users,
   no quotas, assembly recovery, admin auth and global paid-processing HOLD. The
   v7 tests do not prove this compatibility patch. Keep automatic paid execution
   disabled; open access is not authorization for OpenAI or Qwen charges.
4. After separate owner approval: consistent backup of the active ingress/client DB
   and service config, stage the reviewed release, add `AGROSCAN_ACCESS_MODE=open_beta`
   consistently to bot/worker environment, restart only the approved services.
   Keep the existing MAX subscription URL and secret. Smoke-test `/start` and one
   accepted case with paid processing held. Enable shared inference budget only
   under a separate explicit financial authorization.
5. Roll back mode to invite_only plus the prior release if smoke tests fail; preserve
   added client/case rows and all accounting. Do not roll back a DB over new cases.

No legacy compatibility patch was applied, no service restarted and no production
configuration changed here. The single-user MAX delivery pilot allowlist is a
separate routing safety scope and is NOT removed by open_beta. A full v7 cutover is
an alternative later deployment, not implied by this setting.
