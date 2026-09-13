# P0.6 server boundary failure matrix

The A state history is append-only. B state is durable SQLite. Every transport
retry reuses the identical signed job and can claim at most one logical B
execution.

Each entry states the durable observation, automatic action and publication
rule.

* A stops before send – A has `created` and B has no row. Reload and send the
  persisted job. Nothing is published before an authenticated result.
* Connection is refused before B receives – A records `unknown_ambiguous` and
  B has no row. Use bounded retry, then reconcile or resend the same job.
* A sends but loses the response – B may be `accepted`, `running` or terminal.
  Reconcile with the same signed job and publish only a correlated signed
  terminal result.
* B stops after durable acceptance – B remains `accepted`. Restart and allow
  one claim. Nothing is published until completion.
* B stops during execution – startup changes `running` to `ambiguous`. Do not
  retry execution automatically or publish.
* Provider completes before result commit and B stops – B is `running`, then
  `ambiguous`. Operator or future provider policy is required.
* Result commits before B stops – B is terminal with an immutable result and
  checksum. An immediate duplicate returns the cached signed bytes. A late
  reconciliation may receive a freshly signed transport envelope around the
  identical result payload; it never re-executes the provider. A accepts the
  checksum once.
* Identical duplicate reaches B – the key, job ID and checksum match. Return
  pending state or the cached immutable result without duplicate publication.
* Conflicting duplicate reaches B – the key or job ID conflicts with the
  checksum. Reject it as an integrity failure.
* A stops before accepting a response – B has a terminal result and A may be
  ambiguous. Restart A, reload the job and reconcile. Accept once.
* Duplicate result reaches A – the accepted result checksum already exists.
  Revalidate the request provenance and A-only media mapping, then return the
  existing authoritative artifact without a second publication.
* Different result follows acceptance – reject the checksum conflict and keep
  the existing artifact.
* Local case revision changes – A freshness check fails. Create a new request
  and job after review; reject the old result.
* A cancels before B claim – A is `cancelled`, and B becomes `cancelled` if it
  knows the job. Do not execute or publish.
* A cancels while B runs – B may finish, but A never publishes the late result.
* Job expires before claim – B becomes `expired`. Create a fresh job if still
  needed and reject any expired result.
* Request exceeds a limit – reject before execution with HTTP 413 or a protocol
  failure. Reduce or split only an approved input.
* Response is oversized, truncated or malformed – A raises a normalized
  transport or protocol failure. Reconcile exact bytes and do not repair them.
* mTLS peer is untrusted – the TLS connection fails before application data is
  accepted. Repair certificates or the trust bundle.
* HMAC is invalid or its key ID is unknown – B returns HTTP 401 and creates no
  durable job. Repair key deployment.
* B capacity is full – B returns HTTP 503. A may use bounded retry, and B
  creates no extra worker.
* B execution deadline expires – the job becomes `ambiguous` and B returns
  HTTP 504. Reconcile, then use operator policy. A late worker cannot commit.
* B worker fails after claim – the job becomes `ambiguous` and B returns HTTP
  500. Reconcile and investigate, with no silent rerun.
* Durable store is unavailable – readiness fails or the request returns a
  failure. Restart or restore storage; B must not report ready.

## Retry ceiling

The default transport ceiling is two deliveries of one signed job. The default
P0.4 executor ceiling is one provider attempt. Durable claim prevents transport
delivery from multiplying execution, so one logical job causes at most one
Mock provider execution in P0.6. A future provider SDK retry count must be
disabled or included in the application-owned P0.4 policy.

## Ambiguous state

`ambiguous` means execution might have reached the provider and no safe retry
is proven. It can hold either a signed ambiguous provider outcome or only the
durable running-attempt evidence left by a worker loss. It is an intentional
non-purgeable stop state, not a retryable failure. This prevents a restart from
silently billing or publishing a second execution.
