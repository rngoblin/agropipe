# First MAX case identity binding

The live MAX intake assigns a physical case ID in `YYYY-MM-DD_NNN` form inside
`intake.assemble_case`, after durable webhook acceptance. That ID names the case
directory, assembly index, dashboard card, local A job state, generated PDFs,
approval markers and MAX delivery target. It is never renamed. The signed A/B
job ID and idempotency key derive from the physical case operation and request;
the route store binds that job ID to a release-specific route. MAX delivery reads
the originating `max_user_id` from the physical case's `intake.md` after an
explicit dashboard approval and send request.

The existing B budget ledger has a different, fixed logical identity:
`2026-10-16_tuymazy_wheat_001` and
`corr_06bcbf622346b90f92bde09f690fa80c`. It is **never** renamed,
reinitialized or copied. For the first real MAX submission, an operator must
inspect the newly committed case while owner workflow is paused, then create
exactly one `first-case-binding.json` in the canonical A `.state` directory.
The command requires the actual generated case ID and the independently checked
SHA256 of its committed `assembly.json`. It verifies the trusted owner ID in
both assembly and intake, exactly five original photos, media provenance and
absence of provider job history. Exclusive file creation, mode 0600 and fsync
make a competing or interrupted claim fail closed. There is no update or reset
command. The binding records the physical ID, original assembly identity/hash,
trusted owner and fixed ledger case/correlation.

The owner workflow considers only the bound physical case. Before each A
provider job, the orchestration and `ServerAClient` re-read the binding and
verify its immutable intake evidence. They also reject a fixed-budget job found
under another physical case, so preserved A job history fences a later
attempt to repoint the binding after dispatch. A sends the fixed ledger correlation to
B while retaining the generated physical ID in its local request, dashboard
and delivery records. B's existing SQLite budget gate permits one reservation
per stage; an ambiguous result or duplicate stage cannot be dispatched again.
The exact legacy fixed-ID path remains supported for regression compatibility,
but MAX intake never generates it.

## Controlled operational sequence

1. Deploy the successor A/B release and release-bound route projection using
   the separate deployment manifest. Keep owner workflow paused. Do not modify
   the existing ledger, B:8443 or R08. Confirm B pricing validity and routed
   budget readiness before any live submission.
2. With workflow paused, have the verified owner submit exactly five original
   field photos and the description through MAX once. Confirm webhook ingress
   is processed and identify the **generated** case ID from the committed
   assembly. Verify the sender, five photos, context, duplicate status and no
   unrelated eligible case. Do not infer the case ID from message text.
3. As the A bot service user, in the successor checkout with canonical path
   overrides and `AGROPIPE_OWNER_WORKFLOW_ENABLED=0`, run
   `python -B -m first_case_binding ACTUAL_CASE_ID --assembly-sha256 HASH`.
   This command must be run exactly once. If the binding file exists, is
   incomplete, or disagrees with evidence, stop for review; never delete or
   replace it to obtain another allowance.
4. Recheck the existing B ledger: same inode, fixed correlation/calculation,
   $10 allowance, zero stages before first dispatch, not stopped, valid pricing
   date. Verify A/B route compatibility and the binding after process restart.
   Only then enable the single-case workflow. Stop on any ambiguous provider
   outcome; never retry a paid stage.
5. Review the PDF under the generated case in dashboard. Delivery uses that
   case's trusted MAX sender only after explicit approval and send request.

Rollback before dispatch disables workflow and returns A/B route/service
configuration to their verified backups. Preserve the binding as an audit
artifact; it must not be reused for another case. After dispatch, preserve
the binding, A/B jobs, route bindings and ledger history. Do not restore old
jobs or budget snapshots or automatically retry.

The binding is an A-side authorization record, not a second budget ledger. The
operational boundary still requires manual confirmation that the intended
agronomic case, rather than another owner submission, is the one selected.
