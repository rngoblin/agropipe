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

# Route rollback uses route_cli switch --rollback, never this binary rollback.
# This legacy script cannot coordinate scoped env SHA, sockets and SDK runtimes.
for unit in agropipe-server-b-openai-test agropipe-server-b-anthropic-test agropipe-server-b-routes; do
  if systemctl is-active --quiet "$unit.socket" || systemctl is-enabled --quiet "$unit.socket" || systemctl is-active --quiet "$unit.service"; then
    echo "Binary rollback refused: scoped/routed runtime requires a compatible coordinated release plan." >&2
    exit 1
  fi
done
# Inspect every installed scoped job database before any activation. Never downgrade.
for scoped_db in /var/lib/agropipe-server-b-openai-test/jobs.sqlite3 /var/lib/agropipe-server-b-anthropic-test/jobs.sqlite3 /var/lib/agropipe-server-b-routes/jobs.sqlite3; do
  if [ -f "$scoped_db" ]; then
    scoped_schema="$(sqlite3 "$scoped_db" 'PRAGMA user_version;')"
    target_schema="$(cd "$target" && "$target/.venv/bin/python" -c 'from server_boundary.durable_store import SQLiteBJobStore; print(SQLiteBJobStore.SCHEMA_VERSION)')"
    # SQLite version alone does not prove routed wire/telemetry compatibility.
    if [ "$scoped_db" = /var/lib/agropipe-server-b-routes/jobs.sqlite3 ]; then
      if ! (cd "$target" && "$target/.venv/bin/python" -c 'from server_boundary.route_contracts import Compatibility; from server_boundary.contracts import parse_remote_job, parse_remote_result; from llm_execution.evidence import RoutedTelemetry; assert Compatibility().model_dump() == {"job_protocol":"1.2","result_protocol":"1.1","database_schema":2,"route_contract":"1.0","execution_profile":"1.0","telemetry":"1.1"}'); then
        echo "Binary rollback refused: routed contracts unsupported." >&2
        exit 1
      fi
    fi
    if [ "$scoped_schema" != "$target_schema" ]; then
      echo "Binary rollback refused: scoped database schema incompatible." >&2
      exit 1
    fi
  fi
done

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
