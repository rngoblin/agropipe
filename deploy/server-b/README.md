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

## Owner-test provider profiles

Server B carries one owner-test profile per provider: `openai` and
`anthropic`. The rule that governs them does not change as providers are
added:

* every profile listens on the same owner-test address (`10.77.0.2:8444`), so
  the firewall and the Server A route (host, port, certificates) never change
  when the provider does; only the values Server A expects in B readiness do
  (`AGROPIPE_OWNER_TEST_EXPECTED_*` and `AGROPIPE_OWNER_TEST_EXECUTION_PROFILE`
  in `owner-test.env`, taken from the B profile being switched to). The sockets are therefore mutually exclusive, and **switching is an
  operator action**: disable one socket, then install/enable the other. No unit
  carries `Conflicts=`, and no installer disables another provider's socket for
  you – the Anthropic installer refuses to run while the OpenAI socket is
  active or enabled;
* the HMAC file is shared (`openai-test-hmac.env`), so Server A keys do not
  change on a switch; the provider name in that file name is historical;
* each profile has its own environment file, state and runtime directories,
  virtual environment and credential file. A credential is written only by its
  interactive `provision_<provider>_eval_key.sh` as `root:agropipe-b 0640` and
  reaches the process only through `EnvironmentFile=`, never through a command
  line argument;
* each unit keeps `UMask=0077`: `check-config` creates `jobs.sqlite3` with the
  process umask and the service then requires `0600`;
* the synchronous A → B path is one chain of timeouts shared by every profile:
  A stage timeout ≤ `AGROPIPE_B_PROVIDER_TIMEOUT` < `AGROPIPE_B_EXECUTION_TIMEOUT`
  < A response timeout < A job TTL, each step at least 5 s. B reports its two
  numbers in readiness and Server A refuses the job before any provider call
  when the order is broken, so a number is changed together with the next one,
  on both sides.

**Manual step after rolling out the timeout chain (commit introducing
`AGROPIPE_OWNER_TEST_TIMEOUT_*`).** Real configs are not touched by the release:
on Server A add the new `AGROPIPE_OWNER_TEST_*` rows from
`deploy/server-a/owner-test.env.example` to
`~/.config/agropipe-owner-test/owner-test.env` (there are no code defaults: A
stops at loading the config without them); on Server B raise
`AGROPIPE_B_PROVIDER_TIMEOUT`/`AGROPIPE_B_EXECUTION_TIMEOUT` in
`/etc/agropipe/server-b/openai-test.env` and `anthropic-test.env` as in the
examples.

Anthropic is installed outside the release transaction:

```bash
sudo ./deploy/server-b/provision_anthropic_eval_key.sh
sudo ./deploy/server-b/install_anthropic_test_profile.sh FULL_RELEASE_SHA
```

`install_release.sh` knows only the OpenAI profile. After **every** release
install, re-run `install_anthropic_test_profile.sh` with the new SHA; until
then the Anthropic service stops at `check-config` (release mismatch) – closed,
not silent. While Anthropic owns the port, `install_release.sh --activate`
cannot enable the OpenAI socket and rolls the activation back; with the
Anthropic socket disabled, activation silently re-enables OpenAI. Switch back to
OpenAI before activating a release, then switch forward again.
