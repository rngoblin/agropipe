# Server B mock staging deployment files

This directory is intentionally limited to P1.1 physical mock staging readiness.

* `agropipe-server-b.service` is the hardened systemd unit.
* `server-b.env.example` is a non-secret fail-closed configuration template.
* `hmac.env.example` documents the separate secret file format.
* `release_tool.py` builds, verifies and safely installs a commit-bound archive.
* `bootstrap_ubuntu_24_04.sh` prepares only the Server B operating system profile.
* `install_release.sh` creates both immutable release-local venvs, runs both
  `pip check` gates, atomically binds both execution profiles to the exact SHA,
  verifies the default service and the scoped profile, then leaves the scoped
  credential-bearing service idle behind its active socket.
* `rollback_release.sh` switches only to a schema-compatible installed release.
* The service preflight is `python -m server_boundary.b_service check-config`.

The canonical operator sequence is
`docs/server_b_staging/P1_1_PHYSICAL_DEPLOYMENT_RUNBOOK.md`. Current rehearsal
evidence and the physical-only gap are recorded in
`docs/server_b_staging/P1_PRE_D_REHEARSAL.md`.

The examples cannot start unchanged. Real TLS keys, HMAC secrets, expected commit
and final private bind address are provisioned only on the staging host. Secret
files are `root:agropipe-b 0640` or `agropipe-b:agropipe-b 0600`; certificates and
release manifests are root-owned and not group/world writable.

Runtime layout:

* `/opt/agropipe/server-b/releases/<full-sha>` – immutable code and venv;
* `/opt/agropipe/server-b/current` – atomic symlink to the active release;
* `/etc/agropipe/server-b` – configuration and TLS material;
* `/var/lib/agropipe-server-b` – durable SQLite state;
* `/run/agropipe-server-b` – restart-clean temporary material.

P1.1 must stay on `AGROPIPE_B_PROVIDER=mock`. OpenAI is a separate gate after a
real host, mTLS, restart, reconciliation and deletion of temporary content have
all passed.

P1.2B adds a separate controlled live-evaluation runner without changing that
service default. See `docs/openai_adapter/P1_2B_SOL_LIVE_RUNBOOK.md`. The API key
is installed interactively by `provision_openai_eval_key.sh` into a B-only
evaluation environment file; it is never added to `server-b.env` or Server A.
