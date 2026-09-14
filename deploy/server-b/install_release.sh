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

# The scoped provider profile is part of the release transaction. A release
# is never made current while its credential-bearing runtime is absent or has
# inconsistent dependencies.
if [ ! -x "$release/.venv-openai/bin/python" ]; then
  python3 -m venv "$release/.venv-openai"
fi
"$release/.venv-openai/bin/python" -m pip install --disable-pip-version-check \
  --requirement "$release/requirements-server-b-openai.txt"
"$release/.venv-openai/bin/python" -m pip check
"$release/.venv-openai/bin/python" -m pip freeze > "$release/installed-freeze-openai.txt"

chown -R root:root "$release"
find "$release" -type d -exec chmod go-w {} +
find "$release" -type f -exec chmod go-w {} +
# The unprivileged service validates this root-owned public provenance file.
# secure-transfer may have supplied it as 0600, so normalize explicitly.
chmod 0644 "$release/release-manifest.json"
install -o root -g root -m 0644 \
  "$release/deploy/server-b/agropipe-server-b.service" \
  /etc/systemd/system/agropipe-server-b.service
install -o root -g root -m 0644 \
  "$release/deploy/server-b/agropipe-server-b-openai-test.service" \
  /etc/systemd/system/agropipe-server-b-openai-test.service
install -o root -g root -m 0644 \
  "$release/deploy/server-b/agropipe-server-b-openai-test.socket" \
  /etc/systemd/system/agropipe-server-b-openai-test.socket

set_expected_release() {
  local path="$1"
  local sha="$2"
  python3 - "$path" "$sha" <<'PY'
import os
import stat
import sys
import tempfile

path, sha = sys.argv[1:]
st = os.stat(path)
with open(path, encoding="utf-8") as stream:
    lines = stream.read().splitlines()
matches = [i for i, line in enumerate(lines) if line.startswith("AGROPIPE_B_EXPECTED_RELEASE_SHA=")]
if len(matches) != 1:
    raise SystemExit(f"{path}: expected exactly one AGROPIPE_B_EXPECTED_RELEASE_SHA")
lines[matches[0]] = "AGROPIPE_B_EXPECTED_RELEASE_SHA=" + sha
directory = os.path.dirname(path)
fd, temporary = tempfile.mkstemp(prefix=".expected-release-", dir=directory, text=True)
try:
    with os.fdopen(fd, "w", encoding="utf-8") as stream:
        stream.write("\n".join(lines) + "\n")
        stream.flush()
        os.fsync(stream.fileno())
    os.chmod(temporary, stat.S_IMODE(st.st_mode))
    os.chown(temporary, st.st_uid, st.st_gid)
    os.replace(temporary, path)
    directory_fd = os.open(directory, os.O_DIRECTORY)
    try:
        os.fsync(directory_fd)
    finally:
        os.close(directory_fd)
finally:
    if os.path.exists(temporary):
        os.unlink(temporary)
PY
}

previous_release="$(readlink -f /opt/agropipe/server-b/current 2>/dev/null || true)"
previous_default_sha="$(sed -n 's/^AGROPIPE_B_EXPECTED_RELEASE_SHA=//p' /etc/agropipe/server-b/server-b.env 2>/dev/null || true)"
previous_openai_sha="$(sed -n 's/^AGROPIPE_B_EXPECTED_RELEASE_SHA=//p' /etc/agropipe/server-b/openai-test.env 2>/dev/null || true)"
switched=0

rollback_activation() {
  local status="$?"
  trap - ERR
  if [ "$switched" -eq 1 ] && [ -n "$previous_release" ]; then
    ln -sfn "$previous_release" "$next_link"
    mv -Tf "$next_link" /opt/agropipe/server-b/current
  elif [ "$switched" -eq 1 ]; then
    rm -f /opt/agropipe/server-b/current
  fi
  [ -z "$previous_default_sha" ] || set_expected_release /etc/agropipe/server-b/server-b.env "$previous_default_sha"
  [ -z "$previous_openai_sha" ] || set_expected_release /etc/agropipe/server-b/openai-test.env "$previous_openai_sha"
  systemctl daemon-reload || true
  systemctl restart agropipe-server-b.service || true
  systemctl stop agropipe-server-b-openai-test.service || true
  systemctl start agropipe-server-b-openai-test.socket || true
  exit "$status"
}

next_link=/opt/agropipe/server-b/current.next
if [ "$activate" -eq 1 ]; then
  trap rollback_activation ERR
  set_expected_release /etc/agropipe/server-b/server-b.env "$expected_commit"
  set_expected_release /etc/agropipe/server-b/openai-test.env "$expected_commit"
fi
ln -sfn "releases/$expected_commit" "$next_link"
mv -Tf "$next_link" /opt/agropipe/server-b/current
switched=1
systemctl daemon-reload

if [ "$activate" -eq 1 ]; then
  systemctl enable agropipe-server-b.service
  systemctl restart agropipe-server-b.service
  systemctl disable --now agropipe-server-b-openai-test.service >/dev/null 2>&1 || true
  systemctl enable --now agropipe-server-b-openai-test.socket
  systemctl is-active --quiet agropipe-server-b.service
  systemctl is-active --quiet agropipe-server-b-openai-test.socket
  # Start once without a provider request. ExecStartPre validates the exact
  # release/profile; then return the credential-bearing service to idle.
  systemctl start agropipe-server-b-openai-test.service
  systemctl is-active --quiet agropipe-server-b-openai-test.service
  systemctl stop agropipe-server-b-openai-test.service
  systemctl is-active --quiet agropipe-server-b-openai-test.socket
  if systemctl is-active --quiet agropipe-server-b-openai-test.service; then
    echo "Scoped credential-bearing service must be idle after activation." >&2
    false
  fi
  trap - ERR
fi

echo "Installed Server B release $expected_commit"
