# P0.6 crash and recovery semantics

## Durable store

Server B uses SQLite in WAL mode with `synchronous=FULL`, foreign keys and one
immediate transaction per critical transition. The database is local to B and
is not authoritative case storage.

The `jobs` table stores:

* job ID and unique idempotency key;
* request checksum and stage;
* state and execution owner;
* attempt reference;
* result checksum, immutable result payload and its original signed envelope;
* created, updated and expiry timestamps;
* normalized failure category.

The `attempts` table stores the B attempt reference, job relationship, state,
start and finish timestamps and result checksum. The signed result is committed
before any successful HTTP response is written.

## State transitions

```text
new authenticated job
    ↓
accepted
    ├─ cancelled
    ├─ expired
    └─ running
         ├─ succeeded with durable signed result
         ├─ failed with durable signed result
         └─ ambiguous
              ├─ with durable signed provider outcome
              └─ without result after restart, outer timeout or worker loss
```

Only an atomic compare from `accepted` can claim execution. A second delivery
sees `running` or a terminal state and cannot claim another attempt. A
completed duplicate returns the stored immutable result. While the original
envelope is fresh its exact bytes are reused; late reconciliation receives a
new transport signature over the same payload and checksum. Reusing a job ID
or idempotency key with a different request checksum is rejected.

## Restart rules

On B startup, all `running` rows become `ambiguous` before the listener starts.
They are never automatically run again. This is deliberately conservative:
the provider might have completed even when B did not persist the response.

An `accepted` row proves execution was not claimed, so the identical job may
resume after restart. A `succeeded`, `failed`, or result-bearing `ambiguous`
row already has an exact durable result and returns it without another
provider call. Ambiguous rows are excluded from normal terminal cleanup.

If the process stops after provider completion but before the durable result
transaction, the row was already `running`; restart therefore yields
`ambiguous`. An operator or future provider idempotency policy must resolve it.
P0.6 never silently repeats it.

## A recovery

A persists the immutable remote job beside its local request, the expected B
input-manifest hash, and an A-only local↔canonical media mapping before send.
No original local filename crosses the boundary. After a network failure A
records `unknown_ambiguous`; a restarted A loads the exact job and calls
authenticated reconciliation.

Reconciliation outcomes:

* unknown – B has no durable row, so A may safely send the same unexpired job;
* accepted – wait or send the identical job so B can claim it;
* running – wait and reconcile again;
* succeeded, failed or result-bearing ambiguous – validate the request-bound
  provenance and accept the exact immutable result disposition;
* ambiguous – stop automatic execution and require policy or operator action;
* cancelled or expired – do not publish.

A acceptance is also crash tolerant. The accepted provider-facing result is
written before the authoritative stage artifact. Extraction frame references
are translated deterministically through the persisted A-only mapping, and a
separate binding records canonical and authoritative output hashes. If A stops
between those writes, a duplicate result republishes only the already accepted
checksum. If the output already exists, no second publication is created.

## Required crash scenarios

1. B stops after acceptance and before claim – restart keeps `accepted`, then
   one execution succeeds.
2. B stops with `running` – startup converts it to `ambiguous`; no automatic
   provider call occurs.
3. B stops after durable result and before response – restart returns the same
   immutable result (with a fresh envelope when required) and zero extra
   provider calls.
4. A loses the connection after send – A records `unknown_ambiguous`.
5. A repeats the identical job – B returns pending state or the exact result;
   it does not execute twice.
6. A restarts between send and receive – it reloads `remote_job.json` and
   reconciles.
7. A receives the result again after restart – matching checksum is accepted
   idempotently and never published twice.

These scenarios are deterministic integration tests. The durable database,
temporary B files and A outputs all live under disposable test roots.

Normal request exit removes its isolated temporary directory. After a hard B
crash, startup removes only entries with the internal `remote_job_` prefix from
the dedicated B temporary root before accepting traffic. Other entries are
left untouched. The deployment must give one B instance exclusive ownership of
that root.

## Cancellation boundary

A cancellation is immediately authoritative for publication. A signed job may
arrive at `/cancel` before `/execute`; B validates and durably registers it as
`accepted`, then atomically changes it to `cancelled` without provider execution.
B also cancels an existing `accepted` job, but it cannot forcibly terminate a
provider call already in progress. A late result for a locally cancelled job is
rejected. This is the minimal safe behavior without a distributed cancellation
engine.
