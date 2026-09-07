#!/usr/bin/env bash
set -euo pipefail

target_commit="${1:-}"
case "$target_commit" in
  *[!0-9a-f]*|'') echo "Pass the exact 40-character rollback commit." >&2; exit 2 ;;
esac
if [ "${#target_commit}" -ne 40 ] || [ "$(id -u)" -ne 0 ]; then
  echo "Rollback requires root and an exact 40-character commit." >&2
  exit 2
fi

root=/opt/agropipe/server-b
target="$root/releases/$target_commit"
if [ ! -x "$target/.venv/bin/python" ] || [ ! -f "$target/release-manifest.json" ]; then
  echo "Target release is not installed completely." >&2
  exit 2
fi

database=/var/lib/agropipe-server-b/jobs.sqlite3
if [ -f "$database" ]; then
  db_schema="$(sqlite3 "$database" 'PRAGMA user_version;')"
  runtime_schema="$(cd "$target" && "$target/.venv/bin/python" -c 'from server_boundary.durable_store import SQLiteBJobStore; print(SQLiteBJobStore.SCHEMA_VERSION)')"
  if [ "$db_schema" != "$runtime_schema" ]; then
    echo "Rollback refused: target runtime cannot read the current DB schema." >&2
    exit 1
  fi
fi

previous="$(readlink "$root/current")"
systemctl stop agropipe-server-b.service
ln -sfn "releases/$target_commit" "$root/current.next"
mv -Tf "$root/current.next" "$root/current"
if systemctl start agropipe-server-b.service; then
  systemctl is-active --quiet agropipe-server-b.service
  echo "Rolled back Server B to $target_commit"
  exit 0
fi

ln -sfn "$previous" "$root/current.next"
mv -Tf "$root/current.next" "$root/current"
systemctl start agropipe-server-b.service
echo "Rollback failed; previous release was restored." >&2
exit 1
