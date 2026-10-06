# Server B mock staging deployment files

This directory is intentionally limited to P1.1 physical mock staging readiness.

* `agropipe-server-b.service` is the hardened systemd unit.
* `server-b.env.example` is a non-secret fail-closed configuration template.
* `hmac.env.example` documents the separate secret file format.
* `release_tool.py` builds, verifies and safely installs a commit-bound archive.
* `bootstrap_ubuntu_24_04.sh` prepares only the Server B operating system profile.
* `install_release.sh` has two modes. Without `--activate` it only **unpacks**
  a release into `/opt/agropipe/server-b/releases/<sha>` and makes it fully
  ready: the default venv and the venv of every installed owner-test profile
  are built and pass `pip check`, so it can be activated later; it never
  touches `current`, expected SHAs, units or services. With `--activate` it
  unpacks first if needed (an unpacked release is only verified: runtimes
  present and `pip check`, never rebuilt), then atomically switches `current`,
  expected SHAs and units, starts the default service and returns the
  previously enabled owner-test profile (see «Owner-test provider profiles»).
  `releases/<sha>` is never overwritten: repeating the same SHA with the same
  manifest is a no-op, a different manifest is refused. The first activation
  on a clean host (no `current`, no units) is the same `--activate`.
* `rollback_release.sh` – **do not run** (see «Rollback: temporary rule»).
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

## Rollback: temporary rule

Until part 2в of `TASK_owner_test_path.md` is implemented:

* **do not run `rollback_release.sh`**: it switches `current` without restoring
  `AGROPIPE_B_EXPECTED_RELEASE_SHA`, so the default service does not start;
* a rollback is `install_release.sh --activate` for the previous SHA with the
  **archive and manifest of the previous release**; keep the archives and
  manifests of the last two releases on the server, do not delete them;
* if an owner-test profile is enabled that the previous release does not have
  (no `agropipe-server-b-<name>-test.socket` in its `deploy/server-b/`), first
  disable that socket, then roll back. The activation does not disable anything
  itself.

The commands are in `docs/server_b_staging/P1_1_PHYSICAL_DEPLOYMENT_RUNBOOK.md`,
step 24.

## Owner-test provider profiles

Server B carries one owner-test profile per provider: `openai` and
`anthropic`. The rule that governs them does not change as providers are
added:

* every profile listens on the same owner-test address (`10.77.0.2:8444`), so
  the firewall and the Server A route (host, port, certificates) never change
  when the provider does; only the values Server A expects in B readiness do
  (`AGROPIPE_OWNER_TEST_EXPECTED_*` and `AGROPIPE_OWNER_TEST_EXECUTION_PROFILE`
  in `owner-test.env`, taken from the B profile being switched to). The
  sockets are therefore mutually exclusive, and **switching is an operator
  action**: disable one socket, then install/enable the other. No unit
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

A profile is *installed* when its environment file
`/etc/agropipe/server-b/<name>-test.env` exists. The first installation of a
profile and switching to it are done by its own installer:

```bash
sudo ./deploy/server-b/provision_anthropic_eval_key.sh
sudo ./deploy/server-b/install_anthropic_test_profile.sh FULL_RELEASE_SHA
```

After that, `install_release.sh` carries every installed profile through the
release transaction; nothing has to be re-run after a release. The rule:

* the profile list is derived from the release units
  `agropipe-server-b-<name>-test.socket`, not from a list in the script; every
  installed profile gets `.venv-<name>`, its units and the new expected SHA;
* a profile is enabled when its socket is enabled or active; `--activate`
  prints `до активации: <profile | ни одного>` and re-enables exactly that
  profile, or none if none was; a disabled profile is never enabled;
* activation refuses before any change when a socket is in a mixed state
  (enabled without active or active without enabled), when more than one
  owner-test socket is enabled or active, when an enabled socket belongs to a
  profile without `<name>-test.env`, or when the enabled profile has no
  `<name>-eval.env`; a disabled profile needs no credential;
* activation never disables or stops an owner-test socket; a failed activation
  restores the previous release, every expected SHA and the previous unit files
  byte for byte (a unit that did not exist is removed), then `daemon-reload`.
  The rollback tries every step even after one fails, always runs
  `daemon-reload` and names each failed step on stderr
  (`rollback step failed: <step>`).

Exit codes of `install_release.sh`:

* `0` – installed (and activated, with `--activate`);
* `1` – refused before any change, or a failed step whose rollback completed
  (the code of the failed command is kept, usually `1`);
* `2` – invalid invocation;
* `70` – **rollback incomplete**: at least one rollback step failed, listed in
  the stderr line `ROLLBACK INCOMPLETE: <steps>`, followed by the previous state
  (`previous current`, `previous expected SHAs`, `default service before
  activation`). The host is in a mixed state and needs manual repair.

Previous unit files are copied to `/var/lib/agropipe/server-b/rollback/<sha>/`
(mode `0700`) before new ones are installed. The copies are removed after a
successful activation or a complete rollback and kept after `70`. **While
`/var/lib/agropipe/server-b/rollback/` is not empty, every install and every
activation of any release is refused with `1`.**

Manual repair after `70`, one failed step at a time, with the values printed on
stderr (replace the `REPLACE_WITH_…` placeholders before running):

```bash
sudo ls -la /var/lib/agropipe/server-b/rollback/
```

`restore-unit:<unit>` – put the kept copy back:

```bash
sudo install -o root -g root -m 0644 /var/lib/agropipe/server-b/rollback/REPLACE_WITH_SHA/REPLACE_WITH_UNIT /etc/systemd/system/REPLACE_WITH_UNIT
```

`remove-unit:<unit>` – the unit did not exist before:

```bash
sudo rm -f /etc/systemd/system/REPLACE_WITH_UNIT
```

`restore-current` – point `current` back to the printed `previous current`:

```bash
sudo ln -sfn REPLACE_WITH_PREVIOUS_CURRENT /opt/agropipe/server-b/current.next
```

```bash
sudo mv -Tf /opt/agropipe/server-b/current.next /opt/agropipe/server-b/current
```

`remove-current` – there was no `current` before:

```bash
sudo rm -f /opt/agropipe/server-b/current
```

`restore-sha:<file>` – set `AGROPIPE_B_EXPECTED_RELEASE_SHA` back to the printed
value in that file:

```bash
sudoedit /etc/agropipe/server-b/REPLACE_WITH_ENV_FILE
```

`disable-default-service` / `stop-default-service` – the default service was
not enabled / not active before:

```bash
sudo systemctl disable --now agropipe-server-b.service
```

Then, whatever failed:

```bash
sudo systemctl daemon-reload
```

```bash
sudo systemctl restart agropipe-server-b.service
```

(only if `default service before activation` shows `active=yes`), check the
host, and only then remove the copies so that installs are allowed again:

```bash
sudo rm -rf /var/lib/agropipe/server-b/rollback
```

### Routed cold socket activation

Routed unit запускает один `server_boundary.b_service serve` без отдельного
`ExecStartPre check-config`. `serve` сам проверяет config, paths/TLS, release,
SQLite и route catalog до создания TLS listener. Второй Python/import/catalog
pass увеличивал cold startup примерно до границы A connect deadline 3 s.
Standalone `check-config` остаётся deployment preflight перед активацией, но
не повторяется отдельным процессом при каждом пробуждении socket.

Это оптимизация startup, не изменение transport/provider budget. Warm/cold
connect deadline остаётся 3 s; SDK/provider/execution timeout и retries не
меняются. Scoped idle shutdown остаётся 120 s, Restart=no; operator validation
должна включать холодные циклы, strict readiness, bounded failed activation и
проверку idle/restart без inference. Legacy service/profile units не меняются.
