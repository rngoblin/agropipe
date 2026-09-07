# Server B mock staging deployment files

This directory is intentionally limited to P1.0 mock staging.

* `agropipe-server-b.service` is the hardened systemd unit.
* `server-b.env.example` is a non-secret fail-closed configuration template.
* The service preflight is `python -m server_boundary.b_service check-config`.

The example cannot start unchanged because HMAC placeholders are invalid. Real
TLS keys, HMAC secrets and the final private bind address are provisioned only on
the staging host. Mode for `/etc/agropipe/server-b.env` and the TLS private key
must be `0600`.

P1.0 must stay on `AGROPIPE_B_PROVIDER=mock`. OpenAI is a separate gate after a
real host, mTLS, restart, reconciliation and deletion of temporary content have
all passed.
