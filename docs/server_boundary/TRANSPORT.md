# P0.6 network transport

## Chosen transport

Server A sends the exact P0.5 signed JSON envelope through HTTPS with mutual
TLS. Server B requires a trusted client certificate, and Server A verifies the
B certificate against an explicitly configured CA. TLS is restricted to
version 1.2 or newer.

Application HMAC remains mandatory inside TLS. mTLS authenticates the live
machines and encrypts the connection. Directional HMAC authenticates stored
messages, protects their complete content and allows independent key rotation.

Production routing must use a private provider network or WireGuard path when
available. Public plain HTTP is not supported. If B has a public address, its
firewall must admit only the private route or the known A egress address, and
mTLS remains required.

## Layering

```text
Server A domain pipeline
    ↓
ServerAClient privacy, signing, correlation and publication
    ↓
HTTPSRemoteTransport bytes only
    ↓  mTLS HTTPS
BoundaryRequestHandler size and HTTP checks
    ↓
ServerBService P0.5 verification and execution
```

No transport class understands extraction or reasoning fields. The network
adapter accepts and returns bytes. P1-preC advances the job contract because
bundle and clearance evidence are mandatory:

* `agro.remote_llm.signed_envelope/v1.0`
* `agro.remote_llm.job/v1.1`
* `agro.remote_llm.result/v1.0`
* `agro.remote_llm.a_mapping/v1.0`

## Endpoints

* `POST /v1/jobs/execute` – submit the exact signed job.
* `POST /v1/jobs/reconcile` – retrieve the existing signed result or durable
  state using the same authenticated job identity.
* `POST /v1/jobs/cancel` – cancel only a job that is still `accepted`.
* `GET /health/live` – process and HTTP listener are alive.
* `GET /health/ready` – durable storage is usable and worker configuration is
  valid. It never calls a provider.

The execute and reconcile success body is the exact signed P0.5 result.
Relevant normalized HTTP outcomes are 202 for a known nonterminal job, 400 for
a rejected application message, 401 for failed application authentication,
404 for an unknown job, 413 for request size, 503 for capacity and 504 for the
B execution deadline.

## Bounded failure behavior

Default A deadlines:

* connection – 3 seconds;
* response read – 150 seconds.

Default B deadlines:

* provider abstraction – 120 seconds declared in the provider-neutral request;
* complete B execution – 135 seconds.

The future provider adapter must enforce the provider deadline. The outer B
deadline already prevents an HTTP request from waiting without a bound. If it
fires, durable state becomes `ambiguous`; a late worker cannot overwrite that
state.

A makes at most two transport deliveries by default and always reuses the
identical signed bytes. It retries only a timeout, connection failure, capacity
response or temporary gateway failure. Durable claim on B ensures that this
does not multiply logical execution. P0.4 owns execution retries and defaults
to one attempt. A future provider SDK retry must be disabled or explicitly
included in that one policy.

## Payload and capacity limits

The current repository has 13 real case directories. Running eligible cases
through the actual request builder and sanitizer measured a largest signed job
of 1,887,613 bytes, at most 8 transmitted images, a largest sanitized image of
323,814 bytes and a largest sanitized text or JSON artifact of 9,592 bytes.
Defaults retain measured and encoding headroom:

* request – 12 MiB;
* response – 4 MiB;
* images – 12;
* one sanitized image – 512 KiB;
* one sanitized text or JSON artifact – 256 KiB;
* simultaneous jobs – 2;
* pending jobs – 4.

Limits are configurable through the B environment described in
`DEPLOYMENT.md`. Request bytes are checked before JSON parsing, and declared
artifact limits are checked before execution. The privacy verifier then
decodes and verifies actual byte sizes and hashes. The client also rejects an
oversized declared or received response.

When active plus pending capacity is exhausted, B returns a retryable 503. It
does not create an unbounded worker or connection thread.

## HTTP privacy evidence

The integration gate captures a real mTLS HTTP request at the receiving
handler. It verifies that the body is exactly the signed sanitized envelope
and that it has no local case ID or path, original source filename, MAX
identity, coordinate label or secret. It also rejects unintended identity and
credential headers. Separate two-process E2E tests inspect B logs and confirm
that sanitized temporary directories are empty after both stages.

B logs metadata only: opaque job ID, stage, state, schema ID, hashes, attempt
number, B attempt reference, duration, byte count and normalized failure. It
does not log images, base64, transcript, intake, prompt body, signature secret
or local paths.
