#!/usr/bin/env bash
set -euo pipefail

if [ "$(id -u)" -ne 0 ] || [ "$#" -ne 1 ]; then
  echo "Usage: $0 EXACT_RELEASE_SHA" >&2
  exit 2
fi

expected="$1"
case "$expected" in
  *[!0-9a-f]*|'') echo "Release SHA must be lowercase hex." >&2; exit 2 ;;
esac
if [ "${#expected}" -ne 40 ]; then
  echo "Release SHA must contain 40 characters." >&2
  exit 2
fi

# Routed runtime exclusively owns the owner-test port.
if systemctl is-active --quiet agropipe-server-b-routes.socket || systemctl is-enabled --quiet agropipe-server-b-routes.socket; then
  echo "Routed service owns the owner-test port; use route_cli switch." >&2
  exit 1
fi
if systemctl is-active --quiet agropipe-server-b-anthropic-test.socket || systemctl is-enabled --quiet agropipe-server-b-anthropic-test.socket || systemctl is-active --quiet agropipe-server-b-anthropic-test.service; then
  echo "Anthropic profile owns the owner-test port." >&2
  exit 1
fi

release="/opt/agropipe/server-b/releases/$expected"
if [ "$(readlink -f /opt/agropipe/server-b/current)" != "$release" ]; then
  echo "Current Server B release does not match the requested SHA." >&2
  exit 1
fi

python3 - "$release/release-manifest.json" "$expected" <<'PY'
import json, sys
path, expected = sys.argv[1:]
value = json.load(open(path, encoding="utf-8"))
if value.get("commit_sha") != expected:
    raise SystemExit("release manifest does not match the requested SHA")
PY

if [ ! -x "$release/.venv-openai/bin/python" ]; then
  python3 -m venv "$release/.venv-openai"
fi
"$release/.venv-openai/bin/python" -m pip install --disable-pip-version-check \
  --requirement "$release/requirements-server-b-openai.txt"
"$release/.venv-openai/bin/python" -m pip check
"$release/.venv-openai/bin/python" -m pip freeze > "$release/installed-freeze-openai.txt"

chown -R root:root "$release/.venv-openai" "$release/installed-freeze-openai.txt"
find "$release/.venv-openai" -type d -exec chmod go-w {} +
find "$release/.venv-openai" -type f -exec chmod go-w {} +
chmod 0644 "$release/installed-freeze-openai.txt"
install -o root -g root -m 0644 \
  "$release/deploy/server-b/agropipe-server-b-openai-test.service" \
  /etc/systemd/system/agropipe-server-b-openai-test.service
install -o root -g root -m 0644 \
  "$release/deploy/server-b/agropipe-server-b-openai-test.socket" \
  /etc/systemd/system/agropipe-server-b-openai-test.socket
systemctl daemon-reload
systemctl disable --now agropipe-server-b-openai-test.service >/dev/null 2>&1 || true
systemctl enable --now agropipe-server-b-openai-test.socket
systemctl is-active --quiet agropipe-server-b-openai-test.socket
systemctl is-enabled --quiet agropipe-server-b-openai-test.socket
systemctl is-active --quiet agropipe-server-b.service
if systemctl is-active --quiet agropipe-server-b-openai-test.service; then
  echo "Scoped credential-bearing service must be idle after installation." >&2
  exit 1
fi
echo "Installed scoped OpenAI activation for $expected; credential-bearing service is idle."
