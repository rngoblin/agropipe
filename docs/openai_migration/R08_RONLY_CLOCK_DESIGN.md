# R08-RONLY-CLOCK — receipt clock and named service identity

2026-10-07. Zero-provider-call correction of the two pre-dispatch blockers.
The earlier live authorization for `e3814fe…` is revoked and never transfers to
this release. Production Reasoning authorization/job/binding remain absent.

## Receipt boundary

`ServerAClient.run_remote` previously reused its dispatch `now` when validating
the response. B signs after completion; a response arriving more than 60 seconds
later could therefore fail the unchanged future-envelope check.

`now` now controls dispatch/signing only. Immediately after `transport.send`
returns, A samples an aware UTC receipt timestamp and uses it for receipt events
and `accept_result`. An optional `receipt_clock` callback permits deterministic
tests without tying receipt to dispatch. `ReasoningOnlyDriver.dispatch` forwards
that callback; its authorization checks and durable pre-send intent are unchanged.
Without a callback, production samples `datetime.now(timezone.utc)` after receipt.
Naive injected timestamps fail closed. Transport failure does not sample a
receipt timestamp because there is no returned response.

HMAC, integrity, envelope expiry, 60-second future tolerance, replay checks and B
signing semantics are unchanged. No provider, prompt, schema, generation, SDK or
retry setting changes. The RONLY latch still forbids any second send after intent,
including timeout, process death, an ambiguous result or acceptance failure.
Generic reconciliation is outside the RONLY driver and is not enabled by this work.

Tests cover signed synthetic responses at delays 60/61/120/900 seconds, default
and injected clock sampling, +60/+61 second future-skew boundary, expiry at
300/301 seconds, valid duplicate versus stale replay, signature tampering, naive
receipt clocks, and the RONLY bridge with one consumed intent. Existing crash,
concurrency, orphan-state and Extraction refusal tests remain required.

## Staging identity

`deploy/server-b/service_identity.py` resolves the named service with
`pwd.getpwnam`; UID/GID never come from hardcoded operator constants. Its scoped
directory helper verifies canonical non-symlink path, owner/group/mode 0700 and
actual read/write/fsync/unlink access through `runuser` under that named account.
The probe creates only its own exclusive random file and removes it afterwards.

Wrong metadata on an existing directory fails unless the operator explicitly
requests repair of an empty inactive directory. Nonempty or symlink repairs fail
closed. The caller must inventory/hash existing artifacts and prove inactivity
before repair. No unit activation or ownership changes outside that directory are
performed by the helper. Tests cover lookup-derived identity, explicit repair,
nonempty/symlink refusal, missing account and service-user access failure.

## Deployment acceptance

After RED/GREEN/full regression, commit once and require successful CI for the
exact SHA. Install its immutable source in isolated A/B only. Recompute the actual
B profiles and retain `r08-cost-profile-1` with Reasoning digest
`sha256:08711712520a133a24be602ed60fe6fa76e825cba05f48145af4e1cfbaef37e0`
only on complete equality. Create a new release-specific R06 route and signed
deployment acceptance manifest; never modify the old route bodies/bindings.

Repair the previously inventoried empty inactive staging directory via the new
helper and prove access under actual `agropipe-b` before activation. Keep the
no-dispatch guard ON, preserve old guarded runtime for rollback, and verify real
Call 1R inspect, compatibility, cold/warm mTLS readiness and rollback/recovery.
Do not issue a live authorization/job/binding or run Extraction/Reasoning.

Final production evidence and decision report are recorded after deployment,
outside the immutable source commit. STOP after guarded PASS. A future live call
requires a fresh cost-gate applicability check and separate explicit permission
for the newly accepted release/route.
