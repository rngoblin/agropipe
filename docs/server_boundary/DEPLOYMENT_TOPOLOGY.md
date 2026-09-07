# Server A and Server B deployment topology

## Target topology

```text
CLIENT / MAX
    |
    v
SERVER A – RF
    identity, intake, authoritative case state
    media preprocessing and privacy approval
    geo, weather, cropcalc and SCORE
    A-side validation, final report and delivery
    |
    | sanitized authenticated job only
    v
SERVER B – permitted provider jurisdiction
    no client identity
    temporary materialization
    existing LLMExecutor
    provider adapter selected by B deployment
    |
    v
EXTERNAL LLM PROVIDER

EXTERNAL LLM PROVIDER
    |
    v
SERVER B – normalized response and validation
    |
    | authenticated structured result only
    v
SERVER A – correlation, fresh-revision validation and publication
```

P1.1 stops at `A → mTLS → B → MockLLMProvider → mTLS → A`.
There is no external provider SDK, key, endpoint or network call in this stage.

## Runtime separation

Server A imports `server_boundary.server_a`, the byte-only mTLS network client,
privacy, contracts, security, storage and the existing domain validators. It
has no provider adapter, provider SDK or provider credential.

Server B imports `server_boundary.server_b`, the same versioned contracts and
the existing P0.4 execution layer. A future provider adapter belongs only in the
B deployment profile.

The regression gate rejects provider imports, endpoints and key-variable
references on A. It also imports the A runtime while provider SDK imports are
blocked and inspects the separate deployment profiles.

## Machine authentication and integrity

P0.5 uses standard-library HMAC-SHA256 with at least 256-bit secrets and
constant-time signature comparison. A→B and B→A use different keys. A `key_id`
selects a key from an injected keyring so old and new keys may overlap during a
bounded rotation. Secrets are never stored in source, wire query parameters or
job content.

The signature covers direction, payload type, key ID, nonce, issue time,
envelope expiry, payload hash and complete payload. Independent SHA-256 values
protect the full payload, input body, logical request, structured output and
logical result. Both peers reject mismatches.

Production recommendation:

* place B behind a private network or tightly restricted VPN route;
* require mTLS at the transport layer for workload identity;
* retain application HMAC as message-level authentication and integrity;
* retrieve rotating secrets or short-lived signing material from a secret
  manager at process start;
* never put credentials in URL query strings;
* restrict ingress by source identity and rate limits.

mTLS alone protects a live connection but does not make a stored job
self-authenticating. VPN alone is network isolation, not application identity.
A single permanent bearer token gives weaker replay and rotation properties.
That is why the P0.5 application contract uses directional signed messages,
while mTLS and private routing remain required production layers.

## Prompt distribution

The application release owns the prompt registry. A declares prompt ID,
version and hash. B uses its locally installed immutable prompt copy only when
all three match. B does not accept a changed prompt silently and does not need
raw prompt content in transport or logs.

Deployment must publish matching A and B application releases before new jobs
use a new prompt revision. A mismatch is a non-retryable protocol rejection
until releases are aligned.

## Server B durable and temporary state

During one request B stores decoded text, images, P0.4 attempts and provider
response only inside an isolated temporary directory. The directory is deleted
on success or failure when request handling exits.

P0.6 keeps these durable items in SQLite:

* idempotency key;
* request checksum;
* exact signed result bytes;
* metadata-only logs.

SQLite uses WAL and full synchronous commits. A restart preserves a terminal
result, while a `running` row becomes `ambiguous` and is not automatically
executed again. B remains a temporary execution plane, not the authoritative
case archive. Production retention and backup access must follow the approved
short retry and audit window.

Longer-lived operational records may contain job ID, stage, status, timing,
schema IDs, hashes and normalized failure category. They must not contain
images, intake, transcript, prompt body, structured client content, PII,
temporary paths, raw provider response or secrets.

## Network contract

The network adapter accepts and returns the exact signed JSON bytes used by the
hermetic transport. It adds mTLS HTTPS, separate timeouts and bounded retry but
does not expose local case metadata or bypass application authentication,
integrity, expiry, privacy, correlation or idempotency checks.

No public unauthenticated endpoint is acceptable. A transport acknowledgement
is not an LLM result and must not cause A to publish an artifact.
