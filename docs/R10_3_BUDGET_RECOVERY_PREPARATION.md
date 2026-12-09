# R10.3 first-case budget recovery — offline design

**HOLD.** This candidate has not been installed on A or B. It does not authorize a
second Anthropic call. The existing R10.3 release `6735aefaef4c72b01785fb15101f5ce5e3eb705a`
remains immutable. Do not run an administrative recovery until the A-side case
continuation blocker below has its own reviewed implementation and the owner
has approved the exact new paid extraction.

## Read-only incident baseline (B local date 2026-10-21)

- Ledger: `/var/lib/agropipe-server-b-anthropic-test/r10-budget-5975d0d633c1.sqlite3`;
  correlation `corr_06bcbf622346b90f92bde09f690fa80c`, calculation
  `dc67219cf820eaee8a1ee4175d47651b7f3c4d42c371acc0ffdd8a55f639efb1`;
  original allowance 10,000,000 micro-USD; valid through 2026-10-20;
  stopped for `unaccepted_or_ambiguous_result`.
- The sole extraction stage is `accounted`, not accepted. Its old job
  `job_3861940a6e264c02ce4c39124abb95c6`, attempt
  `batt_6919c2123c62422d982e5bb79953db8a`, usage 18,085 input / 5,289
  output, and debit **222,650 micro-USD ($0.22265)** must remain untouched.
  Its B jobs record is terminal `failed/structural_validation`; no accepted
  extraction exists. Original validity audit remains in the same ledger.
- Actual MAX case `2026-10-20_001` remains bound to authorized case
  `2026-10-16_tuymazy_wheat_001`. A workflow is paused and the case is BLOCKED.
  No second paid request was observed during read-only inspection.
- The public [Claude Opus 5 model page](https://platform.claude.com/docs/en/models/opus-5/overview)
  still lists 1M input context, 128K output maximum, and standard $5/$25 per
  million input/output tokens. This public check is **not** the required fresh
  workspace-specific Models API/pricing evidence for a future ledger operation.

## Candidate B mechanism

`first_case_recovery.recover_budget` accepts a **new** job ID and a signed,
single-use decision. The decision contains the exact original job and result
checksum, case/intake/correlation/calculation IDs, new job ID, previous and
new validity dates, and SHA256 of separately recorded explicit owner approval.
It is signed with the existing isolated A HMAC identity. A fresh, matching
Models/pricing observation is checked using the frozen R10 price policy; its
hash is stored without credentials. An operator must independently verify the
owner approval and derive the new job ID from the reviewed R10.3 request.

The operation locks the B jobs DB and existing ledger, verifies the terminal
structural result, unique failed attempt, accounted usage/debit, absence of
active/ambiguous jobs, absence of any other result for this correlation, and
absence of the new job/tombstone. It then uses one `BEGIN IMMEDIATE` ledger
transaction to add a one-row recovery authorization, a separate extraction
slot, an audit record, and an explicit stopped-state/validity transition.
No old stage, allowance, validity audit, job, attempt, or case binding is
deleted or rewritten. The existing ledger inode is checked before and after.
An identical repetition returns `already_applied`; a different repetition
fails. A crash before commit leaves no partial authorization.

At the SDK boundary, only the signed new extraction job can claim the new
slot. Reservation is durable before dispatch. The old job cannot claim again;
the new job cannot be dispatched twice, including after restart or timeout.
Reasoning admission includes **both** extraction debits and the full model
context risk allowance. The existing $10 cap and model/provider/generation
policy are unchanged. No raw provider response is read into an audit record
or retained by this mechanism.

The signature is an operator-held technical authorization; it is not proof
that the human owner approved a charge. The reviewed owner approval record
and its hash are required separately. A narrow CLI exists at
`python -B -m server_boundary.first_case_recovery` with required database,
jobs-database, authorization, pricing-evidence, and existing B HMAC-file
paths. It accepts no secret in command arguments and prints only operation
metadata. The signed authorization must be prepared and reviewed on A; no
production signing workflow has been approved. Do not improvise one.

## Mandatory A-side blocker

The real case is `BLOCKED`, so `owner_workflow.eligible_cases` skips it. Its
existing A authorization is bound to the old release/prompt, and
`owner_test_e2e.authorize` rejects a new authorization after remote-job state
exists. The existing `run` also requires the old authorization to match the
current release and prompt. Therefore B recovery alone **cannot** safely
resume this case. A separately reviewed, durable, one-time A continuation
must preserve the old authorization/job evidence, bind the exact new R10.3
job to the same MAX case and correlation, and prevent unrelated or second
cases. Do not edit/delete the old authorization or clear BLOCKED manually.

## Conditional deployment and recovery order (not authorized here)

1. Finish and test the A continuation in a new immutable successor. Obtain
   explicit owner approval of **one new paid extraction** for the existing
   case, including the already spent $0.22265 and the new release/job ID.
2. Freshly verify B local date, model access and unchanged pricing without
   Messages API. Prepare signed recovery decision and pricing evidence files
   in private 0600 storage. Recheck A/B release, route, case/binding,
   target job history, jobs/ledger SQLite integrity, and paused workflow.
3. Create exclusive backups. Keep the immutable release inactive; install
   only SHA-verified A/B artifacts. Fence B:8444 before the transaction so
   no concurrent provider work can start. Keep A workflow paused.
4. Run the reviewed administrative CLI from the successor B code as
   the ledger/jobs owner, passing only absolute private input-file paths.
   It must use `recover_budget`, not ad-hoc SQL or
   ledger init. Verify same ledger inode, old debit/job/attempt/audits,
   exactly one matching recovery audit, new validity, no recovery stage yet,
   remaining 9,777,350 micro-USD, and SQLite integrity. Do not restore an
   old ledger snapshot after this point.
5. Activate B:8444 only after budget readiness passes; then A bot only after
   its path preflight and continuation preflight pass. Verify successor
   routed readiness, release-bound route digest, paused workflow, original
   case/binding, zero new jobs and zero Messages calls. Switch the route only
   after real readiness. Stop before paid inference pending separate GO.
6. Under a later explicit GO, admit exactly the new extraction job. Verify
   durable reservation before dispatch, then actual usage/debit and accepted
   structural result before reasoning. Ambiguous outcome is STOP; never
   retry or restore old jobs/ledger snapshots. Keep approval and MAX delivery
   separate.

If any pre-transaction check fails, leave the ledger and services unchanged.
If the transaction commits but later activation fails, preserve the ledger
and audit; rollback only release/configuration activation as reviewed, with
workflow paused. Never reinitialize, reset, or silently re-extend validity.
