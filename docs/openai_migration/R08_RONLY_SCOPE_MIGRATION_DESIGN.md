# R08-RONLY-SCOPE-MIGRATION

Explicit operator-only deployment resolution over immutable complete supersession.
No provider, authorization, job, binding, successor issuance, slot consumption or
dispatch permission. Existing A/B fences remain closed, including for successors.

The semantic root is the authenticated old authorization plus complete A-begin /
B-fence / A-complete. It pins Reasoning-only, isolated scope, exact profile identity
and digest, A/B input manifests, absolute case identity, historical Extraction job
and provenance digest. No deployment migration can modify this capability.

Deployment resolution pins a separately signed deployment acceptance manifest:
exact committed release/source inventory, full route/body/digest, profile and
compatibility. Source contains verification rules, not the next deployment SHA.
A final source commit is required before sealing target deployment material.

Each operator action names its previous scope digest and previous resolution
material digest (the root chain digest for migration 1). A prepares a signed
proposal; B signs accept; A signs commit; B signs resolved; A mirrors the exact B
resolved record. Records use separate HMAC domain agro.r08-scope-migration/v1 NUL,
role-specific signers, version and UTC time. Every record attests slot unconsumed.
Files are exclusive append-only canonical JSON, with fsynced publication. Numbered
sequences are contiguous; duplicate sequence/action conflicts are HOLD. A second
migration extends the completed first resolution, not the historical root scope.

Joint resolution requires matching complete A/B views. Neither cached local latest
record alone grants resolution. Operators exchange signed, nonce-bound fresh
observations (60-second maximum); mismatched nonce, future/stale observation, missing
proof, conflicting branch, unknown file/directory or partial transcript is HOLD.
A replayed older B view cannot roll back a newer local A transcript. A newly signed
observation is read-only evidence and grants no dispatch capability.

Production factories verify local roots and unconsumed state under the same A
RONLY lock / B admission lock used by fencing. A checks the pinned immutable case
inventory, exact old operator launch files, current driver source/manifest and real
Call 1R provenance/inputs. B checks old positive empty provider-ledger evidence,
all pinned database table hashes, full no-dispatch systemd/runtime policy, exact
catalog/body, deployed source bytes and recomputes the actual ExecutionProfile with
api_key=None and no SDK client. Unknown issuance or slot markers are rejected.
Migration records live beneath existing supersession roots, outside immutable old
records. The low-level transcript engine is internal operator infrastructure;
production operations use store_a / store_b with these mandatory state verifiers.

Crashes after a published record may resume only the same action and identity.
Crash after directory creation with no authenticated record stays HOLD. Until all
five durable steps agree, joint resolution stays HOLD. No reset/delete/backdating
or automatic expiry cleanup exists. Duplicate successful action returns the same
resolved record; no additional record is written. Consumption winning the shared
lock blocks migration. A future consumer must use these exact locks, reject partial
migration and require joint latest resolution before its irreversible slot marker.
The consumer and successor admission are deliberately not implemented here.

All original job/auth/binding/provenance and supersession records remain immutable.
Root scope continues to describe the first resolved deployment, while authenticated
migration records select the latest exact deployment for the unchanged capability.
Rollback is only guarded runtime rollback: it never rolls back lineage resolution
or enables an older deployment for successor issuance. A future rollback deployment
for issuance would itself require a new explicit append-only resolution.
