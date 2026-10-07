# R08 Reasoning-only successor issuer

An explicit bounded operator API implements one successor of an authenticated
expired-undispatched lineage. Migration remains deployment resolution, not live
permission. Deployment itself never calls issuance APIs.

The existing RONLY `.lock` and B lineage `.lock` serialize all relevant operations.
`AIssuer.authorization` explicitly signs fresh operator permission in memory only.
It binds the latest mirrored resolution; `consume` separately requires a fresh
nonce-bound B observation and full joint resolution under lock. It verifies the
current deployment, original immutable history, semantic capability and the
canonical existing outbound bundle and clearance before signing any job plan.

Identity is a domain-separated hash of the original authenticated lineage root,
fixed ordinal 1, immutable semantic request, profile/input/provenance capability
and persisted bundle. Both roles compare the request (apart from fresh creation time)
with the immutable original authorization and compare exact canonical bundle/clearance
bytes with the authenticated root inventory. A re-signed permission cannot select
different semantic material. It excludes authorization action, operator, times and cost
cap, and cannot be selected by an arbitrary job-ID parameter. The resulting
v1.2 job, mapping and request are planned without generic create_job or DB writes.

`AIssuer.consume` exclusively publishes and fsyncs `successor-consume.json` under
the original A supersession directory. This is the irreversible linearization
point. A record, including a partial/corrupt record, is never cleared or replaced.
Its exact authorization, timestamps, target, root/views and complete job plan are
frozen. Subsequent retries may only resume that plan while its permission remains
valid; another authorization is rejected, even if it names the same semantic job.
Expiry grants no reset or renewal. Inspection of expired records does not confer
execution authority.

`BIssuer.reserve` verifies the A consume against its current complete migration
view and guarded production state, then exclusively publishes a signed
`successor-ack.json`. A B reservation is not a B execution job or permission to
execute. `AIssuer.publish` verifies this exact agreement, publishes authorization,
R06 binding, strict immutable job snapshots/CREATED event and local binding, and
finally `successor-complete.json`. Publications are idempotent by exact canonical
bytes. Existing records are re-fsynced with their containing directory before a
recovery acknowledgement; reading an audit record alone is not that acknowledgement. Partial known publications resume the recorded plan; unknown/corrupt state
HOLDs. No automatic quarantine, deletion or recreation is used by this issuer.

All issuer records use HMAC domain `agro.r08-successor/v1\0`, schema
`agro.r08-successor/v1`, role signer/key and explicit record kind. Original
supersession and migration records remain unchanged. Both roles reject migration
after consumption/reservation. The frozen historical transcript remains readable
for issuance verification. Current executable source inventories include this
issuer and its boundaries; historical signed v1 deployment evidence retains the
original v1 inventory floor and is never used as current runtime acceptance.

`ReasoningOnlyDriver.dispatch_successor` is the driver entry. It verifies complete
issuance and live permission, CREATED status and enough TTL for 900 seconds plus
60 seconds. It exclusively persists intent, then enters a single-use in-process
launch context. Generic A transport must acquire the same lineage lock, match
that exact context and persist an exclusive transport-launch record before send.
A disk intent/SENT event alone never reconstructs an in-process launch capability.
Process death, timeout or uncertainty cannot trigger another send. Receipt-time
validation remains the existing post-transport clock path.

Generic A create_job/store creation stays closed on the fenced case. Generic
transport is closed without the exact live context; reconcile/cancel remain
closed. The old job never receives an exception. On isolated B, generic service
entry requires an authenticated exact-successor request context. The one-job
guard verifies complete issuance, local reservation, frozen migration, actual
source and exact scope before entering that context. HTTP/provider/native SDK
boundaries retain job, stage, checksum, profile, payload, retry and durable-entry
checks. Context creation itself verifies complete authenticated state; a job alone
is insufficient. Extraction is rejected at each boundary. No issuer API imports
an SDK, creates a transport, sends a request or relaxes the full no-dispatch guard.

The A issuer runs as the case-owning service identity; the B issuer runs as the
named `agropipe-b` account, resolved by system account lookup. Exclusive records
retain mode 0600 and must be accessible to the actual service user before use.

The operator API sequence is authorization → fresh peer observation → A consume
→ B reserve → A publish; recovery calls A resume to verify and re-fsync the
existing consume, then repeats only B reserve/A publish with the exact recorded permission and plan. No generic expiry
cleanup or two-phase dispatch-permit protocol is introduced. Cross-host filesystem
atomicity is not claimed: irreversible A consumption plus fail-closed partial
states makes at most one successor possible, and only complete agreement makes
that successor eligible for the separately authorized driver ceremony.

The final source release contains the full mechanism without its own final SHA,
route ID, authorization or job constants. After exact-SHA CI, deployment acceptance
and a new immutable R06 route are signed as external data. While the slot is
unconsumed, existing scope-migration sequence 2 resolves that deployment. Future
issuance supplies fresh runtime permission to these committed APIs; it requires
no source change to insert the future identity. A new defect or drift still HOLDs.

All acceptance is scratch/fake authority and transport. Production preparation
must retain no successor authorization/job/binding, no consumed slot, full guard,
OpenAI total 1 / Anthropic 0 / Reasoning 0. Subsequent live work requires a fresh
cost-gate applicability check and separate explicit operator permission.
