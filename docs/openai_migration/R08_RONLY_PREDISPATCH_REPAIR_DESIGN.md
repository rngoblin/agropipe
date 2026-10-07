# R08-RONLY-PREDISPATCH-REPAIR

2026-10-07. Preparation only, zero provider calls, full guard ON. No production
authorization/job/binding/dispatch creation. Existing prepared identity is retained.

## Measured startup cause and minimal repair

Same B Python environment, cwd and named service account, fresh separate processes,
network denied: full guard install total 0.904–0.983 s; old narrow overlay
3.272–3.679 s. Narrow imports 1343 SDK modules; Responses cumulative import was
2.599 s in the first trace. Three alternating cycles reproduce the gap without
systemd ordering, DNS, provider access or changed environment. It explains why
narrow startup alone exceeded the unchanged 3-second TLS connect deadline.

Commit the operator guard as deployment source. Install its SDK interception at
`OpenAIProvider._client_for_request` and wrap the returned resource lazily, after
the existing exact provider scope check and durable provider-entry. Startup must
not import the SDK. Keep native SDK-intent publication before the original create,
endpoint/retry/payload checks, concurrency lock, restart refusal and no fallback.
No provider adapter/settings change. No additional startup process/ExecStartPre.
Measure the fixed install and prove several private cold cycles under the full
no-dispatch guard, including narrow initialization before full-guard denial.

## Provenance no-op

`record_outbound_derivatives` updates timestamp even when its derivative set did
not change. Return the existing object for a no-op. Opt into logical no-op
preservation in `atomic_update_json`, under its existing lock: compare validated
output against the original parsed bytes, preserving formatting, inode/mtime and
bytes when equal. Default atomic-update semantics remain unchanged for all other
callers. Real derivative additions still update timestamp and publish atomically;
validation/hash conflicts still fail. No concrete case special-case.

Observed production baseline is deliberately retained: media_provenance.json
SHA-256 6f014fa95b0dcc624c1b9f1f66aac7d404557b79aa316352b9c5d7923cf269bd,
updated_at 2026-10-07T10:01:55.165169+00:00. Its older timestamp is not restored.

## Existing CREATED identity: inspection now, supersession only by future protocol

Existing job job_9ff2fd314e8129d87da263a6d951bb11 and its signed authorization,
prepared pointer and binding remain immutable. Expiry is 2026-10-07T11:01:54Z.
No A dispatch-intent, B job, provider-entry or SDK-intent exists as of baseline.
A CREATED record does not automatically become safe to reuse or reset at expiry.

Add only read-only `inspect_prepared(driver, now)` assessment. It verifies the
old deployment/route, signed authorization at its historical issuance time,
immutable prepared pointer/job/binding and current A state. Historical-time
verification is for audit classification only, never an execution permission.
Current-time authorization checks in prepare/dispatch remain unchanged. Return
PREPARED_UNDISPATCHED or EXPIRED_UNDISPATCHED_CANDIDATE for CREATED without intent;
intent/non-CREATED remain CONSUMED_OR_UNSAFE. Every result explicitly denies
dispatch and supersession and requires independent fresh B/ledger/guard evidence.
This helper neither issues nor persists a capability or lifecycle event.

Future explicit operator supersession, if separately authorized and implemented,
must use an append-only authenticated abandonment/supersession record binding old
job, authorization and binding digests, old source/route/profile, case/provenance,
reason, signer/domain/version, verified A/B non-dispatch evidence and successor
scope. It must durably fence the old identity on both sides before permitting a
successor; cross-host partial completion stays HOLD. Old/new admission must share
a monotonic lineage fence so concurrent or restarted processes cannot admit both.
No evidence-by-absence alone after a possible dispatch, and no reset/delete,
backdating, identity reuse, intent removal or blind renewal. Any marker, sent state,
B record, uncertainty or missing proof blocks supersession. A successor needs a
fresh gate and separate permission; a fence is not a dispatch permit.

This stage implements no supersession/abandonment writer or production transition.
The expired record is retained as evidence, not silently relabeled/deleted. Before
future live work, that protocol needs its own design review, RED/GREEN crash and
race proof, source acceptance and explicit operator authorization. New deployment
alignment may inspect Call 1R but cannot prepare a replacement for the old job.

RED covers SDK-free installation, raw bytes/inode/mtime for media-free, unmatched
and duplicate recording, real-derivative updates, repeated Reasoning prepare, and
read-only prepared/expired assessment. GREEN must retain refusal to reauthorize an
expired immutable record and all at-most-once, clock and manifest regressions.
