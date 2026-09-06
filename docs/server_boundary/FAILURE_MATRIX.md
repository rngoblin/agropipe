# Server boundary failure matrix

The A-side state history is append-only. A duplicate identical delivery does
not create a second logical result. A retry with uncertain delivery reuses the
same signed job and `idempotency_key`.

## A. Server A stops before send

Observable state – `created`; no B log exists.

Safe retry – send the same persisted job.

Idempotency – the same job and key identify one logical execution.

Operator action – retry automatically or inspect a job that remains `created`
beyond its local scheduling threshold.

## B. A sent but did not receive acknowledgement

Observable state – `sent` or `unknown_ambiguous`; B may have no record, a
running record or a cached result.

Safe retry – resend the identical signed job while it is not expired.

Idempotency – B compares key and request checksum. An identical job returns the
cached result. Reusing the key with different content is rejected.

Operator action – retry with bounded backoff. Investigate only after expiry or
repeated transport failure.

## C. B receives a job twice

Observable state – first receipt shows `accepted_by_b`, `running` and a terminal
status. Duplicate receipt adds a metadata-only `duplicate_delivery` log.

Safe retry – yes, with exactly the same serialized job.

Idempotency – provider execution occurs once in the P0.5 service lifetime and
the exact cached signed result is returned.

Operator action – none unless the same key arrives with another checksum.

## D. B stops before execution

Observable state – A remains `sent` or `unknown_ambiguous`. B may have only an
accepted metadata event.

Safe retry – resend the same job. A future production B must use a durable
short-retention idempotency record to survive a process restart.

Idempotency – current P0.5 cache is process-local. Durable crash recovery is a
blocker before production networking.

Operator action – restart B, then retry unexpired jobs.

## E. B stops after LLM success but before response

Observable state – A is `unknown_ambiguous`; B may have a completed temporary
attempt but A has no authenticated result.

Safe retry – resend the same job.

Idempotency – a production B must persist the result checksum and signed result
before acknowledging success. P0.5 proves the in-process duplicate behavior but
does not claim restart durability.

Operator action – retry after B recovery. Never reconstruct success from logs.

## F. A receives a result twice

Observable state – one `succeeded` event and one accepted immutable result.

Safe retry – duplicate delivery is safe.

Idempotency – the same result checksum returns the existing authoritative
artifact. A different result for an accepted job is rejected.

Operator action – none for an identical duplicate. Investigate a checksum
conflict.

## G. Local revision changes while B works

Observable state – A appends `rejected`; no new artifact is published.

Safe retry – build a new P0.4 request and a new remote job from the new revision.

Idempotency – the old result remains bound to the old request checksum and may
not be rebound.

Operator action – review the local change and submit the current revision.

## H. Result is damaged or altered

Observable state – envelope authentication, payload hash, result checksum or
output hash fails. No publication occurs.

Safe retry – fetch or resend the exact original signed result. Do not repair the
payload in transit.

Idempotency – acceptance is keyed by exact result checksum.

Operator action – investigate transport, storage and signing-key handling.

## I. Job is damaged or altered

Observable state – B records only a normalized rejection when a trustworthy job
identity can be parsed. The provider is not called.

Safe retry – resend the original authenticated bytes.

Idempotency – damaged content never creates a cache entry or execution.

Operator action – investigate transport or serialization integrity.

## J. Protocol or schema version is unsupported

Observable state – `rejected`; no provider call and no A publication.

Safe retry – not with the unsupported version. Negotiate or deploy a supported
application release first.

Idempotency – unsupported content does not consume a valid execution key.

Operator action – align A and B protocol, prompt registry and output schema
releases.

## K. Job expires

Observable state – B logs `expired`, or A appends `expired` if a late result
arrives. No provider call after B-side expiry and no publication after A-side
expiry.

Safe retry – create a new job from a freshly verified local revision.

Idempotency – an expired key is not revived.

Operator action – inspect queue latency and create a new job when appropriate.

## Cancellation

A cancellation is authoritative. A rejects a later result even if B completed
successfully. Production transport should add an authenticated cancellation
message, but A-side refusal to publish is already mandatory and tested.
