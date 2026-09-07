# Server B deployment contract

Canonical physical Mock procedure:
`docs/server_b_staging/P1_1_PHYSICAL_DEPLOYMENT_RUNBOOK.md`.

## Process boundary

Server A is the existing RF application process. It builds a
`RemoteLLMJobV1`, persists the A mapping, and calls `HTTPSRemoteTransport`.
Server B is a standalone service started with:

```text
.venv/bin/python -m server_boundary.b_service
```

The regression gate also launches A and B as two real operating system
processes with separate temporary roots, environment configuration, TLS
identities, TCP port and durable B database. Extraction and reasoning both run
through the real mTLS socket and Mock provider.

## Dependency profiles

Install A from `requirements-server-a.txt` and B from
`requirements-server-b.txt` into different virtual environments or machine
images. The B profile contains only Pillow, Pydantic and PyYAML at P0.6. Neither
profile contains OpenAI or Anthropic.

Provider SDKs and provider credentials are forbidden on A. A permanent
architecture test scans both the runtime imports and dependency profiles, then
imports the A client while imports of those SDKs are actively blocked. A future
provider adapter and its dependency belong only in the B profile.

## Required B environment

* `AGROPIPE_B_DB` – absolute path to the writable SQLite database.
* `AGROPIPE_B_TEMP` – writable temporary materialization root.
* `AGROPIPE_B_TLS_CERT` – B certificate chain.
* `AGROPIPE_B_TLS_KEY` – B private key.
* `AGROPIPE_B_TLS_SERVER_CA` – CA trusted for the B server certificate.
* `AGROPIPE_B_TLS_CLIENT_CA` – CA bundle trusted for A client certificates.
* `AGROPIPE_B_TLS_SERVER_NAME` – exact DNS or IP identity required in B SAN.
* `AGROPIPE_B_ENV_FILE` – restricted non-secret runtime configuration file.
* `AGROPIPE_B_HMAC_FILE` – restricted directional HMAC file.
* `AGROPIPE_A_HMAC_KEYS` – JSON object from accepted A key IDs to hex secrets.
* `AGROPIPE_B_SIGNING_KEY_ID` – current B result-signing key ID.
* `AGROPIPE_B_SIGNING_SECRET_HEX` – current B HMAC secret in hex.
* `AGROPIPE_B_RELEASE_MANIFEST` – manifest inside the installed release.
* `AGROPIPE_B_EXPECTED_RELEASE_SHA` – operator-approved full commit SHA.

Optional B environment:

* `AGROPIPE_B_HOST`, default `127.0.0.1` but loopback requires explicit approval;
* `AGROPIPE_B_ALLOW_LOOPBACK`, default `0`;
* `AGROPIPE_B_PORT`, default `8443`;
* `AGROPIPE_B_REQUIRE_NTP_SYNC`, production template `1`;
* `AGROPIPE_B_MIN_FREE_MIB`, default `256`;
* `AGROPIPE_B_CERT_WARNING_DAYS`, default `30`;
* `AGROPIPE_B_CERT_CRITICAL_DAYS`, default `7`;
* `AGROPIPE_B_MAX_REQUEST_MIB`, default `12`;
* `AGROPIPE_B_MAX_RESPONSE_MIB`, default `4`;
* `AGROPIPE_B_MAX_IMAGES`, default `12`;
* `AGROPIPE_B_MAX_IMAGE_KIB`, default `512`;
* `AGROPIPE_B_MAX_TEXT_KIB`, default `256`;
* `AGROPIPE_B_PROVIDER_TIMEOUT`, default `120`;
* `AGROPIPE_B_EXECUTION_TIMEOUT`, default `135`;
* `AGROPIPE_B_MAX_CONCURRENT`, default `2`;
* `AGROPIPE_B_MAX_PENDING`, default `4`.

All secret values and private keys are injected by the service manager at
runtime. They must not be stored in the repository, command history, unit file
text readable by ordinary users or logs. Restrict key and database file access
to the B service account.

## Server A configuration

A needs the private B host and port, its client certificate and key, the B CA,
one active A HMAC signing key and the accepted B verification keyring. These
values are injected into the existing application composition root. The
transport constructor separately configures connection and response deadlines.

A contains no provider hostname, SDK or provider credential. Its only new
outbound route is the configured B endpoint.

## Staging sequence

1. Create separate service accounts, virtual environments and writable roots.
2. Provision the private route and firewall so only A reaches the B service
   port.
3. Issue distinct server and client certificates from the workload CA.
4. Inject TLS paths and directional HMAC keyrings.
5. Start B and require successful liveness and readiness.
6. Start the isolated A-side acceptance runner with B endpoint and client identity.
7. Run one sanitized extraction and reasoning canary.
8. Verify SQLite terminal rows, metadata-only logs and empty B temporary root.
9. Exercise an A reconciliation after deliberately dropping one response.

The service manager restarts B on failure, sets a file descriptor limit,
send logs to protected structured storage and alert on readiness failure,
repeated 503, 504 or `ambiguous` state. No container orchestrator or distributed
broker is required for P0.6.

## Durable database operations

Place SQLite and its WAL files on reliable local storage. Backup them as one
consistent SQLite database, not by copying only the main file while B is
writing. Preserve the database across process and host-service restarts.

The database stores only opaque metadata and the exact sanitized signed result
needed for reconciliation. It is not a case archive. Access, backup retention
and deletion must follow the approved short retry and audit window before
client production data is enabled.

## Current provider state

P0.6 starts `MockLLMProvider`. No provider SDK, endpoint or API credential is
configured, and no external provider call occurs. Provider rollout is a later
stage and must not alter the A deployment boundary.
