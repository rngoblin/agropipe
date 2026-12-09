#!/usr/bin/env bash
set -Eeuo pipefail
umask 077

base=/srv/agroscan-v7-closed/max-v7-invited-pilot
test "$#" = 4 && test "$(id -u)" = 0 && test "$(hostname -s)" = 8958299-jz770127
old=$1
sha=$2
manifest=$3
shell_sha=$4
[[ "$old" =~ ^[a-f0-9]{40}$ && "$sha" =~ ^[a-f0-9]{40}$ && "$old" != "$sha" ]]
[[ "$manifest" =~ ^[a-f0-9]{64}$ && "$shell_sha" =~ ^[a-f0-9]{64}$ ]]
test "$(stat -c '%u:%a' "$base")" = 0:700
exec 9>"$base/upgrade.lock"
flock -n 9
work=$(mktemp -d "$base/upgrade-$sha.XXXXXX")
archive=$work/release.tar.gz
candidate=$work/candidate
curl -fsS --proto '=https' --max-time 60 "https://codeload.github.com/rngoblin/agropipe/tar.gz/$sha" -o "$archive"
python3 - "$archive" "$candidate" "$sha" "$manifest" <<'PY'
import hashlib, sys, tarfile
from pathlib import Path, PurePosixPath

archive, dest = map(Path, sys.argv[1:3])
revision, expected = sys.argv[3:]
extra = {'transcribe.py', 'audio_safety.py', 'state_atomicity.py',
         'scripts/agroscan_v7_timeweb_pilot.py', 'scripts/agroscan_v7_timeweb_pilot.sh'}
lines = []
with tarfile.open(archive) as source:
    for member in source:
        parts = PurePosixPath(member.name).parts
        assert parts and parts[0] == 'agropipe-' + revision and '..' not in parts
        name = '/'.join(parts[1:])
        if member.isdir() or not (name.startswith(('agroscan_v7/', 'template/fonts/')) or name in extra):
            continue
        assert member.isfile() and member.size <= 2 * 1024 * 1024
        file = dest / name
        file.parent.mkdir(parents=True, exist_ok=True)
        with file.open('xb') as output:
            data = source.extractfile(member).read()
            output.write(data)
        lines.append(f'{hashlib.sha256(data).hexdigest()}  {name}\n')
assert hashlib.sha256(''.join(sorted(lines, key=lambda row: row.split('  ', 1)[1])).encode()).hexdigest() == expected
PY
test "$(sha256sum "$candidate/scripts/agroscan_v7_timeweb_pilot.sh" | cut -d' ' -f1)" = "$shell_sha"
find "$candidate" -type d -exec chmod 0755 '{}' +
find "$candidate" -type f -exec chmod 0644 '{}' +
# The extracted functions use the existing pilot paths and service identities.
source "$candidate/scripts/agroscan_v7_timeweb_pilot.sh"
test "$(cat "$state/release")" = "$old"
test -f "$marker" && test "$(cat "$marker")" -gt "$(date +%s)"
cmp -s "$drop" "$pilot/pilot-webhook.conf"
health_legacy && health_pilot "$old" 0
keyarg="LoadCredential=qwen:$pilot/proxyapi-pilot-key"
runtime_call balance -p "$keyarg" > "$work/balance-before.json"

held=0 stopped=0 moved=0 changed=0
restore_on_error() {
    local rc=$? current receipt
    trap - EXIT INT TERM
    if (( rc == 0 )); then return; fi
    if (( held )); then
        if (( moved )) && [[ ! -d "$pilot/runtime" ]]; then
            mv -T "$work/previous-runtime" "$pilot/runtime" || exit 90
            moved=0
        fi
        runtime_call hold || exit 91
        if (( changed )); then
            receipt=$(runtime_call upgrade-check) || exit 92
            read -r _ current _ <<< "$receipt"
            if [[ "$current" != "$previous_template" ]]; then
                rm -f -- "$state/commercial.json.new" "$state/release.upgrade"
                runtime_call rollback-bind -p "$keyarg" -E "PILOT_TARGET_RELEASE=$old" \
                    -E "PILOT_PREVIOUS_TEMPLATE=$previous_template" || exit 93
            fi
        fi
        if (( moved )); then
            systemctl stop "$unit"
            mv -T "$pilot/runtime" "$work/rejected"
            mv -T "$work/previous-runtime" "$pilot/runtime"
        fi
        if (( stopped )); then systemctl start "$unit"; fi
        health_pilot "$old" 1 && runtime_call balance -p "$keyarg" > "$work/balance-rollback.json" \
            && runtime_call arm && health_pilot "$old" 0 || exit 94
    fi
    systemctl start "$watch"
    echo PILOT_PREVIOUS_REVISION_RESTORED >&2
    exit "$rc"
}
trap restore_on_error EXIT
trap 'exit 130' INT
trap 'exit 143' TERM
systemctl stop "$watch"
for _ in {1..20}; do
    if ! systemctl is-active --quiet agroscan-v7-closed-pilot-watch.service; then break; fi
    sleep 1
done
! systemctl is-active --quiet agroscan-v7-closed-pilot-watch.service
health_pilot "$old" 0
held=1
runtime_call hold
receipt=$(PILOT_CODE="$candidate" runtime_call upgrade-check)
read -r tag previous_template expires billed calls <<< "$receipt"
[[ "$tag" == PILOT_UPGRADE_QUIESCENT && "$previous_template" =~ ^[a-f0-9]{64}$ ]]
test "$expires" = "$(cat "$marker")"
systemctl stop "$unit"
stopped=1
test "$(PILOT_CODE="$candidate" runtime_call upgrade-check)" = "$receipt"
python3 - "$state/data.sqlite" "$pilot/route/route.sqlite" "$work" <<'PY'
import sqlite3, sys
from contextlib import closing
from pathlib import Path
out = Path(sys.argv[3])
for arg, name in zip(sys.argv[1:3], ('pilot-backup.sqlite', 'route-backup.sqlite'), strict=True):
    source = Path(arg)
    assert source.is_file()
    with closing(sqlite3.connect(source.as_uri()+'?mode=ro', uri=True)) as live:
        with closing(sqlite3.connect(out/name)) as copy:
            live.backup(copy)
            assert copy.execute('PRAGMA integrity_check').fetchone() == ('ok',)
            assert copy.execute('PRAGMA foreign_key_check').fetchone() is None
print('PILOT_DATABASE_AND_ROUTE_BACKUPS_VERIFIED')
PY
mv -T "$pilot/runtime" "$work/previous-runtime"
moved=1
mv -T "$candidate" "$pilot/runtime"
changed=1
runtime_call rebind -p "$keyarg" -E "PILOT_TARGET_RELEASE=$sha" -E "PILOT_PREVIOUS_TEMPLATE=$previous_template"
cmp -s "$drop" "$pilot/pilot-webhook.conf"
test "$expires" = "$(cat "$marker")"
systemctl start "$unit"
health_pilot "$sha" 1
curl -fsS --noproxy '*' --max-time 5 http://127.0.0.1:8077/livez >/dev/null
health_legacy
runtime_call balance -p "$keyarg" > "$work/balance-held.json"
cmp -s "$work/balance-before.json" "$work/balance-held.json"
runtime_call arm
health_pilot "$sha" 0
systemctl start "$watch"
trap - EXIT INT TERM
printf 'PILOT_UPGRADE_VERIFIED %s %s %s %s\n' "$sha" "$expires" "$billed" "$calls"
