# R08-RONLY design

2026-10-07. Scope: source implementation and offline scratch acceptance only. No deployment, live authorization/job/binding, provider requests, guard removal or R09.

## Contract decision

Keep remote job/result protocols, B runtime, profiles and model schemas unchanged. Existing authorization is A-side: use a new, strictly typed Reasoning-only authorization and immutable signed A-side job binding. The binding lives inside the new job directory and includes the authorization hash, verified historical provenance, deterministic Reasoning manifest and exact new job checksum. This is the provenance reference for the new job; no invented field is added to B's wire protocol and B is not claimed to enforce this new A-side policy independently.

Pin accepted route id, full route digest, profile id, Reasoning profile digest and B release. Pin original Call 1R job and raw signed-envelope/output hashes. Verify historical HMAC at recorded issuance, integrity, durable accepted result, mapping/media binding and authoritative output. Never sign or write those historical artifacts. Current authorization has a separate expiry and signature domain.

Inspection deterministically computes geo/date, cropcalc and score in memory from accepted source inputs; weather must be inapplicable for this particular case. Require exact bytes of these derived files in the working case before preparing Reasoning. Rebuild/validate the request and privacy bundle without accepting a caller-supplied stage. Changes in source/provenance/derived bytes/manifest/route fail closed. Production installation of derived inputs is outside this stage.

## APIs and state

New `server_boundary.reasoning_only` module has no provider, SDK, HTTP transport factory, subprocess, owner workflow or Extraction execution dependency. An explicit operator function issues a domain-separated HMAC authorization after inspection. It grants one exact Reasoning request on one route, not a list of stage capabilities. Scratch tests use synthetic keys and entirely synthetic historical fixtures.

Per-case `r08_reasoning_only/authorization.json` is exclusive and immutable. Existing different authorization is a conflict, not a renewal/reset path. `prepare` validates it, rebuilds the exact request, uses the existing A client/create_job and RouteStore with the pinned authorized route, then writes an immutable signed provenance binding inside the new job and a durable prepared pointer. All operations hold one bounded case lock. Partial initialization can resume to the same job before dispatch; unknown/corrupt state fails closed. Existing history remains outside this directory.

`dispatch` loads its own prepared job; it accepts neither stage nor arbitrary job. It re-verifies authorization, history, manifest, route, job integrity and signed binding. Before invoking the supplied transport it durably writes an exclusive dispatch-intent latch. Any existing latch, terminal job or SENT/RUNNING/AMBIGUOUS state refuses send. No retry/force/reset branch. Crash after latch but before send conservatively consumes the permission, possibly producing zero calls. Crash after send, exception, response loss and concurrent/restarted invocation can never cause a second send through this driver. Recovery/reconciliation requires a separate design; availability is not traded for duplicate inference.

## RED / GREEN proof obligations

- Happy preparation, exact route/profile and immutable job→authorization→provenance chain.
- Repeat/concurrent preparation returns exact same job/binding; crash at route bind, job persistence, provenance binding and prepared pointer resumes without another identity.
- Signed but wrong stage/route/profile; input/history/signature tamper; expiry; corrupted/missing binding all rejected before transport.
- Explicit malicious Extraction request injection rejected before create_job; corrupted Extraction job rejected before transport. No call to owner_test_e2e.run.
- Durable intent exists when fake transport is entered. Crash before/after send, AMBIGUOUS, success/restart and concurrency result in at most one send. No real provider adapter executes.
- Real Call 1R read-only provenance and accepted profile checked separately from synthetic scratch issuance/dispatch simulations. Before/after production snapshots identical.

No authorization/job/binding will be installed on A/B. After offline acceptance: decision report, STOP.
