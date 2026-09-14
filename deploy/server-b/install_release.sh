#!/usr/bin/env bash
set -euo pipefail

usage() {
  echo "Usage: $0 --archive FILE --manifest FILE --expected-commit SHA [--activate]" >&2
}

archive=""
manifest=""
expected_commit=""
activate=0
while [ "$#" -gt 0 ]; do
  case "$1" in
    --archive) archive="$2"; shift 2 ;;
    --manifest) manifest="$2"; shift 2 ;;
    --expected-commit) expected_commit="$2"; shift 2 ;;
    --activate) activate=1; shift ;;
    *) usage; exit 2 ;;
  esac
done

if [ "$(id -u)" -ne 0 ] || [ ! -f "$archive" ] || [ ! -f "$manifest" ]; then
  usage
  exit 2
fi
case "$expected_commit" in
  *[!0-9a-f]*|'') echo "Expected commit must be a full lowercase SHA." >&2; exit 2 ;;
esac
if [ "${#expected_commit}" -ne 40 ]; then
  echo "Expected commit must be a full lowercase SHA." >&2
  exit 2
fi

script_dir="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
release_root=/opt/agropipe/server-b/releases
python3 "$script_dir/release_tool.py" install \
  --archive "$archive" \
  --manifest "$manifest" \
  --expected-commit "$expected_commit" \
  --release-root "$release_root"

release="$release_root/$expected_commit"
if [ ! -x "$release/.venv/bin/python" ]; then
  python3 -m venv "$release/.venv"
fi
"$release/.venv/bin/python" -m pip install --disable-pip-version-check \
  --requirement "$release/requirements-server-b.txt"
"$release/.venv/bin/python" -m pip check
"$release/.venv/bin/python" -m pip freeze > "$release/installed-freeze.txt"

chown -R root:root "$release"
find "$release" -type d -exec chmod go-w {} +
find "$release" -type f -exec chmod go-w {} +
# The unprivileged service validates this root-owned public provenance file.
# secure-transfer may have supplied it as 0600, so normalize explicitly.
chmod 0644 "$release/release-manifest.json"
install -o root -g root -m 0644 \
  "$release/deploy/server-b/agropipe-server-b.service" \
  /etc/systemd/system/agropipe-server-b.service

next_link=/opt/agropipe/server-b/current.next
ln -sfn "releases/$expected_commit" "$next_link"
mv -Tf "$next_link" /opt/agropipe/server-b/current
systemctl daemon-reload

if [ "$activate" -eq 1 ]; then
  systemctl enable --now agropipe-server-b.service
fi

echo "Installed Server B release $expected_commit"
