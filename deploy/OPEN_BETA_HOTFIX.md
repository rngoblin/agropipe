# OPEN_BETA compatibility hotfix — preparation only

Base: `1464c6c41cf5f3d59a03164ae2320263962eba87`; branch `codex/open-beta-hotfix`.
Production inspected 2026-11-23: `agropipe-bot.service`, PID 167202, working directory
`/home/nikita/agropipe-r10/releases/1464c6c41cf5f3d59a03164ae2320263962eba87`.
No deployment, restart, inference, MAX send, policy change or webhook registration performed.
The independent v7 checkout remains at `c7ca99a`.

## Change and limits

Set `AGROSCAN_ACCESS_MODE=open_beta` in the bot's service environment to enable.
Absent configuration defaults to `invite_only`; invalid values fail closed.
New and historical users receive access by validated MAX user ID. Registration uses
an atomic transaction and the existing entitlement/admission tables; no migration.
Internal expired grant rows satisfy existing foreign keys; they are not redeemable
invitations. Old invitations and entitlements are untouched. Beta removes personal
quota/expiry/invitation checks, including the daily submission quota. `/start`,
bot-start and old `/activate` commands show beta onboarding. Existing menu contains
only new-case/how-to-shoot actions. No invitation button is added.

Webhook authentication, ingress persistence/dedup, image validation, queue controls,
admin authentication, financial ledger, approval and delivery remain unchanged.
Every beta case still needs a client admission, including an owner's case: beta
cannot reclassify client work as a financially privileged pilot. No historical
reservations or grants are deleted. Returning to invite_only rejects beta grants.

**Access is not financial authority.** The active environment has financial HOLD=1,
closed-beta=1, premium=1 and production-v1 cost accounting. Its OpenAI policy is
owner-only and bound to the OLD release. This patch deliberately leaves it intact.
A new release therefore cannot use that old financial authority. All users can
submit cases, but this patch does NOT enable public paid inference. Reauthorizing
an appropriate financial route is a separate decision; no provider/Server B changes
are included. Do not advertise unrestricted automated diagnosis after this install.

## Files and verification

Runtime changes: `client_access.py`, `intake.py`, `bot.py`.
Tests: `tests/test_open_beta_hotfix.py`, `tests/test_client_access_e2e.py`.
The new tests cover expired users, registration, repeated submissions beyond quota,
idempotency, case identity binding, default/rollback mode, forged webhooks, old
activation commands, real case assembly with mock photos, and financial HOLD.
Existing regression tests cover invitation/premium compatibility, global budget,
ingress recovery, image validation and dashboard authentication.

Final result: **141 passed**, 1 dependency deprecation warning, 170.51 seconds.
The safety guard confirmed unchanged real cases and production state. Earlier
attempts failed because the shared Python lacked OpenCV/models; one intermediate
run also detected an edited test file. The final run used complete isolated
dependencies with no concurrent source edits.

Reproducible selected suite (from this checkout; dependencies from requirements):

```sh
AGROPIPE_PIXEL_MODELS=/Users/Ouroboros/.codex/agroscan-hotfix/open-beta-20261123/privacy_models \
/Users/Ouroboros/.codex/agroscan-hotfix/open-beta-20261123/test-venv/bin/python -m pytest -q --tb=short \
 tests/test_open_beta_hotfix.py tests/test_client_access.py tests/test_client_access_e2e.py \
 tests/test_premium_v66.py tests/test_closed_beta_access.py tests/test_closed_beta_budget.py \
 tests/test_webhook_ingress.py tests/test_fresh_intake.py tests/test_dashboard_control_plane.py
```

The isolated test environment uses OpenCV 4.13.0.92 / NumPy 2.5.5 and the baseline's
hash-checked privacy models copied read-only from Server A. Shared development
Python dependencies were not modified. Detailed results are kept outside git in
`/Users/Ouroboros/.codex/agroscan-hotfix/open-beta-20261123/`.

## Backup evidence and remaining prerequisite

Prepared on Server A:
`/home/nikita/agropipe-backups/open-beta-20261123T142220Z` (0700; files 0600).
36 readable configuration files and a SQLite online backup of the exact active
`/home/nikita/agropipe/.state/webhook_ingress.sqlite3` are saved. A temporary restored
copy passed integrity_check and foreign_key_check: 117 ingress events, 2 invites,
0 entitlements, 0 admissions. Manifest contains source paths and SHA-256 hashes.
The patch modifies no photo/case files; these remain in existing storage.

Six protected files could not be copied with the available SSH identity. sudo
requires interactive authentication. Before installation an administrator must
complete this backup (no secrets printed):

```sh
sudo bash -eu <<'ROOT'
umask 077
backup=/home/nikita/agropipe-backups/open-beta-20261123T142220Z
for path in \
 /etc/agropipe/hotfix-40e35bf/A-and-dashboard.env \
 /etc/agropipe/v63-c164395273bd/A-and-dashboard.env \
 /etc/systemd/system/agropipe-bot.service.d/zzzzz-v63-access.conf \
 /etc/systemd/system/agropipe-bot.service.d/zzzzzz-hotfix-40e35bf.conf \
 /etc/systemd/system/agropipe-dashboard.service.d/zzzzz-v63-access.conf \
 /etc/systemd/system/agropipe-dashboard.service.d/zzzzzz-hotfix-40e35bf.conf
do
 install -D -m 600 "$path" "$backup/root-config$path"
done
find "$backup/root-config" -type f -exec sha256sum {} + > "$backup/root-config-sha256.txt"
sha256sum -c "$backup/root-config-sha256.txt" >/dev/null
ROOT
```

Refresh the online DB backup immediately before activation. Do not restore an old
DB as ordinary rollback: that would discard messages received after backup.

## Installation plan — ONLY after owner approval

1. Complete protected backup above. Confirm bot's current working directory still
   equals the exact base and no new activation/deployment occurred.
2. From the clean hotfix checkout, build the provenance-bound archive using the
   existing tool (its historical name says server-b; use it for packaging only):

```sh
hotfix_sha=$(git rev-parse HEAD)
python deploy/server-b/release_tool.py build --repository "$PWD" \
 --output /Users/Ouroboros/.codex/agroscan-hotfix/open-beta-20261123/release \
 --expected-commit "$hotfix_sha"
```

3. Transfer the archive and generated manifest to a private Server A staging
   directory. Run the existing `release_tool.py install --archive FILE --manifest
   FILE --expected-commit FULL_SHA --release-root /home/nikita/agropipe-r10/releases`.
   This unpacks/validates files only. **Do not run install_release.sh** (Server B).
   Verify `release_identity.startup_release_sha(new_directory)` equals FULL_SHA.
   Preserve all existing environment files, state and cases paths. No pip install
   or database migration is required on Server A.
4. Add ONE new bot drop-in, sorted after the current final drop-in:
   `/etc/systemd/system/agropipe-bot.service.d/zzzzzzzzzzz-open-beta.conf`:

```ini
[Service]
WorkingDirectory=/home/nikita/agropipe-r10/releases/FULL_HOTFIX_SHA
Environment=AGROSCAN_ACCESS_MODE=open_beta
```

   Substitute the reviewed full hotfix commit. No financial environment or route
   overrides. Restart only `agropipe-bot.service` after daemon-reload. Dashboard,
   Server B, nginx and MAX subscription are unchanged. Brief bot downtime queues
   provider webhook retries; persisted ingress is recovered by the existing worker.
5. Check `systemctl is-active agropipe-bot.service`, local `/health/release`,
   `/health/workflow`, effective access-mode/financial-HOLD flags, and protected
   logs for startup failures. Do not send a client test or run inference as part
   of installation. First interactive test requires its own agreed scope.

## Exact rollback (Server A administrator)

Only after verifying that this new drop-in is the one just installed:

```sh
sudo rm -- /etc/systemd/system/agropipe-bot.service.d/zzzzzzzzzzz-open-beta.conf
sudo systemctl daemon-reload
sudo systemctl restart agropipe-bot.service
systemctl show agropipe-bot.service -p WorkingDirectory -p MainPID
curl --fail --silent http://127.0.0.1:8000/health/release
```

This restores the previous working-directory configuration and default invite-only
mode. Do not delete beta rows or replace the live DB. Historical invite data is
preserved. The old release sees beta internal grants as expired; unresolved new
cases remain retained for operator review, not silently discarded.
