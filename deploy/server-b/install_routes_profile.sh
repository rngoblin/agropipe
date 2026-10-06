#!/usr/bin/env bash
# Initial provisioning only. Normal switching uses the A route transaction.
set -euo pipefail
expected="${1:-}"
if [ "$(id -u)" -ne 0 ] || [[ ! "$expected" =~ ^[0-9a-f]{40}$ ]]; then
  echo "Root and exact release SHA required." >&2; exit 2
fi
release="/opt/agropipe/server-b/releases/$expected"
if [ "$(readlink -f /opt/agropipe/server-b/current)" != "$release" ]; then
  echo "Installed release mismatch." >&2; exit 1
fi
for unit in agropipe-server-b-openai-test agropipe-server-b-anthropic-test; do
  if systemctl is-active --quiet "$unit.socket" || systemctl is-enabled --quiet "$unit.socket" || systemctl is-active --quiet "$unit.service"; then
    echo "Legacy owner-test profile owns port; explicit deployment drain required." >&2; exit 1
  fi
done
# Environment, credentials, catalog and both pinned SDKs must be provisioned
# separately. Installation never downloads packages or rewrites environment SHA.
if [ ! -x "$release/.venv-routes/bin/python" ] || [ ! -f /etc/agropipe/server-b/routes.env ]; then
  echo "Prepared routed runtime/configuration required." >&2; exit 1
fi
install -o root -g root -m 0644 "$release/deploy/server-b/agropipe-server-b-routes.service" /etc/systemd/system/
install -o root -g root -m 0644 "$release/deploy/server-b/agropipe-server-b-routes.socket" /etc/systemd/system/
systemctl daemon-reload
# Deliberately does not activate the new runtime; deployment has its own review.
echo "Routed unit templates installed, not activated. Verify check-config before deployment."
