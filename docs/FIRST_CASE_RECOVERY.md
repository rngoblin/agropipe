# First-case extraction recovery (preparation only)

This release combines the R10.3 extraction contract correction with the
one-time budget recovery for MAX case `2026-10-20_001`. The original
authorization, failed A/B jobs, attempt, and $0.222650 debit remain durable.
The only allowed new extraction job is the SHA-derived ID in the signed A
continuation record and signed B recovery decision. The automatic owner
workflow excludes any case with a continuation record; it remains disabled.

The owner decision authorizes one additional paid extraction for the existing
case and correlation, without another allowance. Its canonical fields are
`first_case_continuation.OWNER_DECISION`; the SHA256 returned by that module is
the exact approval evidence accepted by preparation. No operator-supplied
approval hash can broaden the case, job, correlation, or allowance.

Preparation, under a separately approved deployment, must first prove the
old A job/result is terminal `structural_validation`, the old A authorization
is intact, no extraction has been accepted, B has no active or ambiguous job,
and the bound MAX case still belongs to the owner. Both A and B must run the
same new release and route. Obtain fresh Models API and official pricing
evidence without Messages calls. The existing B ledger is expired; the B
recovery operation validates fresh pricing and extends validity **in the same
atomic ledger transaction** that records the one-time recovery. It keeps the
inode, allowance, old debit, old stage, and prior audits. Never run ordinary
`extend-validity` on the stopped recovery ledger.

The A `prepare` command writes a protected 0600, signed
`first_case_continuation.json` beside the original case. It preserves the old
authorization file. It records the exact prepared request timestamp, privacy
bundle, new signed owner authorization, new deterministic job ID, and B
decision. Repeating preparation with identical inputs returns the same record;
changed inputs fail. `export-decision` verifies the record and writes the B
decision to a new absolute 0600 file. On B, the supported
`server_boundary.first_case_recovery` command checks the signed decision,
terminal old B attempt, original debit, pricing, and absence of conflicting
jobs before one atomic transaction. It fails closed on any mismatch.

**Dispatch is a separate explicit operation.** Keep the owner workflow paused
and run only `python -B -m first_case_continuation run` for the bound case.
Before dispatch, A verifies B routed readiness and the matching recovery proof.
The A case transition `BLOCKED → RUNNING` is atomic and retains the old job in
`continuation.old_job_id`. The new job ID is checked before transport. An A
job in SENT, RUNNING, FAILED, or UNKNOWN_AMBIGUOUS cannot be resent. A process
lock excludes concurrent manual runs. B's durable recovery-stage reservation
blocks a second paid extraction after restart or timeout. A successful
extraction is the only route to reasoning admission, which includes both the
old debit and the new extraction debit. No provider response bytes are retained
on B beyond existing privacy-safe metadata.

Stop immediately on any ambiguous outcome. Preserve A/B job state, route
bindings, the existing ledger, case data, and the recovery audit. Never restore
pre-dispatch DB snapshots, clear BLOCKED by hand, reuse the old job, reset the
allowance, or enable the automatic workflow to process this case. PDF review
and delivery remain separate owner-controlled steps.
