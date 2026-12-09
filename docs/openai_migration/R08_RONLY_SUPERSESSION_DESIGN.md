# R08-RONLY-SUPERSESSION design

Bounded explicit abandonment of one verified expired, CREATED, never-dispatched
Reasoning identity. No successor issuance or dispatch capability in this stage.
All provider protections stay ON. Historical records remain immutable.

A uses the existing RONLY .lock, shared with authorize/prepare/dispatch. It checks
signed old deployment, authorization, job/binding, provenance and exact accepted
file inventories; operator launch directory must contain only the two accepted
preparation records. B checks its authoritative SQLite job/attempt/telemetry state,
exact accepted inactive operator scope inventory and the existing empty provider
ledger. Missing paths, extra files, unsafe states, intent/entry or mismatched
signatures/hashes are HOLD. No negative evidence inferred from a missing directory.

Records use a separate HMAC domain, role, version and signer. The explicit operator
plan pins old identity, immutable inventories, operator action/time and successor
scope. B observation is signed and short-lived. A begin is append-only, durable,
and permanently blocks old issuance/prepare/transport even if completion fails.
B repeats local non-dispatch checks under the same lock as its operator admission
boundary, then durably writes its permanent fence/receipt. A verifies that receipt,
rechecks old immutable state, and appends complete. No cross-host atomicity claim:
any partial state stays HOLD; resume only the same authenticated action. An empty
or corrupt fence directory also blocks. No record is overwritten or deleted.

The old driver can be loaded from its frozen accepted source for audit only; the
new operator code does not change its source/manifest. Runtime rollback is allowed
only with full no-dispatch protection. Expired historical authorizations are never
backdated/renewed. The accepted new A driver and generic A transport boundary check
the local fence. The B operator guard checks the durable lineage root and holds its
admission lock across execution. This stage rejects all subsequent R08 admission
for a fenced lineage, including successors: a complete certificate records the
bounded successor scope but does not issue a successor authorization/job or permit.
A future successor admission implementation must verify complete A/B certificates
and preserve the permanent old-job exclusion; it requires separate acceptance.

Durable order: authenticated A begin -> authenticated B fence -> authenticated A
complete. Crash after any step leaves old blocked and successor forbidden. Duplicate
same-action calls return the same bytes; a different action or scope conflicts.
Source RED/GREEN covers all unsafe predicates, corrupt/missing evidence, lock races,
crash/restart at each durable step and permanent rejection after completion.

B observations additionally require the exact new guarded unit/source policy,
loaded systemd network restrictions, process argv when active, and unchanged hashes
of jobs, attempts, telemetry, tombstones and nonce tables. A validates complete B
proof structure even when its HMAC is correct. Guard checks cover HTTP admission,
provider execution and native SDK entry using one reentrant per-thread admission
context over the interprocess B lock. Generic A execute/reconcile/cancel transport
boundaries share the RONLY lock and reject fences. The driver publishes its intent
before releasing its lock to enter generic transport; supersession then sees intent
and cannot win the gap. No retry behavior, receipt clock or B signing semantics change.

Fence records use the existing canonical append-only storage encoding (including
its newline); noncanonical rewritten records are corruption/HOLD. Directory creation
is fsynced before publication. A crash with only an empty fence directory stays HOLD,
without synthesizing a missing authenticated begin. Later durable-step crashes can
resume the same authenticated action idempotently. Signing keys never leave A/B.

Completeness checks are positive: mandatory signed systemd fields and exact config/
catalog hashes must be present. Empty unknown launch/state/job/scope directories
are not negative evidence. Expected operator inventories are flat and exact; extra
job identities or a Reasoning result block abandonment. The permanent fence is
separate from provider-entry/SDK-intent/native-terminal: it never fabricates a
provider-call marker or rewrites historical usage evidence.
