#!/usr/bin/env bash
set -Eeuo pipefail
umask 077

base=/srv/agroscan-v7-closed
pilot=$base/max-v7-invited-pilot
testbed=$base/max-v7-iterative-250
crm=/srv/agroscan-v7-crm-test
rootfs=$base/iterative-local-voice/rootfs
relay=/run/agro-v7-pilot-crm
legacy=agropipe-bot.service
drop=/etc/systemd/system/$legacy.d/93-agroscan-v7-single-recipient.conf
unit=agroscan-v7-closed-pilot.service
watch=agroscan-v7-closed-pilot-watch.timer
marker=$pilot/hook/pilot-until
state=$pilot/state
legacy_route=/run/agro-v7-e2e-hook
legacy_ledger=/run/agro-v7-route

test "$(id -u)" = 0 && test "$(hostname -s)" = 8958299-jz770127
test "$(stat -c '%u:%a' "$pilot")" = 0:700

stage() {
    local sha=$1 manifest=$2 archive candidate bot recipient
    [[ "$sha" =~ ^[a-f0-9]{40}$ && "$manifest" =~ ^[a-f0-9]{64}$ ]]
    ! systemctl is-active --quiet "$unit"
    ! systemctl is-active --quiet agroscan-v7-first-e2e.service
    test ! -e "$marker" && test ! -e "$pilot/runtime"
    cmp -s "$testbed/drop.conf" "$drop"
    cp -p "$drop" "$pilot/prior-webhook.conf"
    candidate=$(mktemp -d "$pilot/.source.XXXXXX")
    archive=$candidate/release.tar.gz
    curl --fail --silent --show-error --proto '=https' --max-time 30 \
        "https://codeload.github.com/rngoblin/agropipe/tar.gz/$sha" -o "$archive"
    python3 - "$archive" "$candidate/app" "$sha" "$manifest" "$pilot" "$testbed" <<'PY'
import hashlib, re, sqlite3, sys, tarfile
from pathlib import Path, PurePosixPath
archive, app = map(Path, sys.argv[1:3])
sha, manifest = sys.argv[3:5]
pilot, testbed = map(Path, sys.argv[5:7])
with sqlite3.connect((testbed/'state/data.sqlite').as_uri()+'?mode=ro', uri=True) as db:
    assert db.execute('SELECT inference_hold,delivery_hold FROM controls').fetchone()==(1,1)
    user, bot = db.execute('SELECT user_id,bot_id FROM max_pilot_config').fetchone()
    assert all(re.fullmatch(r'[1-9][0-9]{0,19}', v) for v in (user,bot))
    assert (testbed/'recipient-id').read_text().strip()==user
    assert (testbed/'bot-id').read_text().strip()==bot
lines=[]
extra={'transcribe.py','audio_safety.py','state_atomicity.py','scripts/agroscan_v7_timeweb_pilot.py',
       'scripts/agroscan_v7_timeweb_pilot.sh'}
with tarfile.open(archive) as source:
    for entry in source:
        parts=PurePosixPath(entry.name).parts
        assert parts and parts[0]=='agropipe-'+sha and '..' not in parts
        name='/'.join(parts[1:])
        if entry.isdir() or not (name.startswith(('agroscan_v7/','template/fonts/')) or name in extra):
            continue
        assert entry.isfile() and entry.size<=2*1024*1024
        dest=app/name
        dest.parent.mkdir(parents=True,exist_ok=True)
        data=source.extractfile(entry).read()
        with dest.open('xb') as f: f.write(data)
        lines.append((name,hashlib.sha256(data).hexdigest()))
assert hashlib.sha256(''.join(f'{h}  {n}\n' for n,h in sorted(lines)).encode()).hexdigest()==manifest
print('PILOT_SOURCE_AND_EXISTING_MAX_BINDING_VERIFIED', len(lines))
PY
    find "$candidate/app" -type d -exec chmod 0755 {} +
    find "$candidate/app" -type f -exec chmod 0644 {} +
    mv -T "$candidate/app" "$pilot/runtime"
    install -m 0600 -o nikita -g nikita "$testbed/recipient-id" "$state/first-recipient"
    install -m 0600 -o nikita -g nikita "$testbed/bot-id" "$state/bot-id"
    install -m 0600 -o nikita -g nikita "$testbed/state/voice.json" "$state/voice.json"
    install -m 0600 -o nikita -g nikita "$crm/app-secrets/machine-token" "$state/crm-token"
    install -m 0600 -o nikita -g nikita "$crm/tls/ca.crt" "$state/crm-ca.crt"
    install -m 0444 "$testbed/ca-bundle.pem" "$pilot/ca-bundle.pem"
    install -m 0444 /etc/resolv.conf "$pilot/resolv.conf"
    printf '%s\n' "$sha" > "$state/release"
    printf '%s\n' 'https://agropipeline.ru/webhook' > "$state/webhook-origin"
    python3 -c 'import secrets; print(secrets.token_urlsafe(36))' > "$state/bridge-secret"
    chown nikita:nikita "$state/"{release,webhook-origin,bridge-secret}
    install -m 0600 -o nikita -g nikita "$state/bridge-secret" "$pilot/hook/bridge-secret"
    bot=$(cat "$state/bot-id"); recipient=$(cat "$state/first-recipient")
    [[ "$bot" =~ ^[1-9][0-9]{0,19}$ && "$recipient" =~ ^[1-9][0-9]{0,19}$ ]]
    test "$(systemctl show -p RootDirectory --value agroscan-v7-crm-test-db.service)" = "$crm/mysql"
    test "$(systemctl show -p PrivateNetwork --value agroscan-v7-crm-test-db.service)" = yes
    systemd-run --quiet --wait --pipe --collect --service-type=exec \
        -p MountAPIVFS=yes -p PrivateDevices=yes -p PrivateNetwork=yes -p NoNewPrivileges=yes \
        -p ProtectSystem=strict -p CapabilityBoundingSet= -p UMask=0077 \
        -p "RootDirectory=$crm/mysql" -p SupplementaryGroups=agro-v7-crm-db \
        -p "BindReadOnlyPaths=$crm/db-run:/run/agrocrm $crm/local-admin:/run/agroadmin" \
        /usr/bin/env /usr/bin/mysql --defaults-extra-file=/run/agroadmin/root.cnf --batch --skip-column-names v7_test \
        > "$pilot/test-quota.log" <<SQL
START TRANSACTION;
SET @target=(SELECT m.client_id FROM v7_max_memberships m JOIN v7_max_access a ON a.client_id=m.client_id
JOIN clients c ON c.id=m.client_id WHERE m.bot='$bot' AND m.max_user='$recipient' AND m.active=1
AND a.enabled=1 AND c.first_free_used=1 AND c.name LIKE 'АГРОСКАН V7. Закрытая приёмка%');
INSERT INTO payments(client_id,plan_code,amount,case_limit,duration_months,status,reference,paid_at,expires_at)
SELECT @target,'SINGLE',0,30,0,'PAID','AGROSCAN-CLOSED-PILOT-20261207',UTC_TIMESTAMP(),DATE_ADD(UTC_TIMESTAMP(), INTERVAL 8 DAY)
WHERE @target IS NOT NULL AND NOT EXISTS (SELECT 1 FROM payments WHERE reference='AGROSCAN-CLOSED-PILOT-20261207');
SELECT IF(COUNT(*)=1,'PILOT_TEST_QUOTA_FREE_30','PILOT_TEST_QUOTA_INVALID') FROM payments WHERE client_id=@target
AND reference='AGROSCAN-CLOSED-PILOT-20261207' AND amount=0 AND case_limit=30 AND used_cases=0 AND expires_at>UTC_TIMESTAMP();
COMMIT;
SQL
    grep -qx PILOT_TEST_QUOTA_FREE_30 "$pilot/test-quota.log"
    echo PILOT_STAGED_HELD_EXISTING_CRM_FREE_QUOTA_VERIFIED
}

runtime_call() {
    local command=$1 cert
    shift
    cert=$(chroot "$rootfs" /usr/local/bin/python3 -c 'import certifi; print(certifi.where())')
    systemd-run --quiet --wait --pipe --collect --service-type=exec \
        -p "RootDirectory=$rootfs" -p User=nikita -p WorkingDirectory=/opt/agroscan-v7 \
        -p "BindPaths=$state:/run/agro-v7-pilot/state $pilot/route:/run/agro-v7-pilot/route" \
        -p "BindReadOnlyPaths=${PILOT_CODE:-$pilot/runtime}:/opt/agroscan-v7 $pilot/resolv.conf:/etc/resolv.conf $pilot/ca-bundle.pem:$cert $base/iterative-local-voice/model:/opt/agroscan-voice-model $relay:$relay" \
        -p PrivateDevices=yes -p NoNewPrivileges=yes -p ProtectSystem=strict -p PrivateTmp=yes -p UMask=0077 \
        "$@" /usr/bin/env PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=/opt/agroscan-v7 \
        /usr/local/bin/python3 -B /opt/agroscan-v7/scripts/agroscan_v7_timeweb_pilot.py "$command"
}

health_legacy() {
    local deadline=$((SECONDS + ${1:-18}))
    while (( SECONDS < deadline )); do
        if curl -fs --noproxy '*' --max-time 5 http://127.0.0.1:8000/health/workflow >/dev/null; then
            return 0
        fi
        sleep 1
    done
    return 1
}

health_pilot() {
    local sha=$1 expected=$2 attempt
    for attempt in {1..20}; do
        if curl -fsS --noproxy '*' --max-time 3 http://127.0.0.1:8077/health |
            python3 -c 'import json,sys; p=json.load(sys.stdin); e=int(sys.argv[2]); assert p["release"]==sys.argv[1] and p["commercial_executor"] and p["worker"]["state"]=="running" and p["controls"]=={"inference_hold":e,"delivery_hold":e} and p["financial_hold"]==bool(e)' "$sha" "$expected" 2>/dev/null; then
            return 0
        fi
        sleep 1
    done
    return 1
}

write_units() {
    local cert
    cert=$(chroot "$rootfs" /usr/local/bin/python3 -c 'import certifi; print(certifi.where())')
    cat > /etc/systemd/system/agroscan-v7-pilot-crm-relay.service <<EOF
[Unit]
After=agroscan-v7-crm-test-tls.service
Requires=agroscan-v7-crm-test-tls.service
JoinsNamespaceOf=agroscan-v7-crm-test-tls.service
[Service]
User=nikita
PrivateNetwork=yes
RuntimeDirectory=agro-v7-pilot-crm
RuntimeDirectoryMode=0700
NoNewPrivileges=yes
ProtectHome=yes
ProtectSystem=strict
ReadWritePaths=$relay
UMask=0077
Restart=on-failure
ExecStart=/usr/bin/systemd-socket-activate --listen=$relay/https.sock /usr/lib/systemd/systemd-socket-proxyd 127.0.0.1:443
EOF
    cat > "/etc/systemd/system/$unit" <<EOF
[Unit]
After=network-online.target agroscan-v7-pilot-crm-relay.service
Wants=network-online.target
Requires=agroscan-v7-pilot-crm-relay.service
[Service]
Type=exec
User=nikita
RootDirectory=$rootfs
WorkingDirectory=/opt/agroscan-v7
BindPaths=$state:/run/agro-v7-pilot/state $pilot/route:/run/agro-v7-pilot/route
BindReadOnlyPaths=$pilot/runtime:/opt/agroscan-v7 $pilot/resolv.conf:/etc/resolv.conf $pilot/ca-bundle.pem:$cert $base/iterative-local-voice/model:/opt/agroscan-voice-model $relay:$relay
LoadCredential=qwen:$pilot/proxyapi-pilot-key
LoadCredential=max:$testbed/max-bot-credential
Environment=PYTHONPATH=/opt/agroscan-v7 PYTHONDONTWRITEBYTECODE=1
NoNewPrivileges=yes
ProtectSystem=strict
ProtectHome=yes
PrivateDevices=yes
PrivateTmp=yes
CapabilityBoundingSet=
UMask=0077
MemoryMax=768M
CPUQuota=100%
TasksMax=96
RuntimeMaxSec=604800
Restart=on-failure
RestartSec=10
ExecStart=/usr/bin/env /usr/local/bin/python3 -B /opt/agroscan-v7/scripts/agroscan_v7_timeweb_pilot.py serve
[Install]
WantedBy=multi-user.target
EOF
    cat > /etc/systemd/system/agroscan-v7-closed-pilot-watch.service <<EOF
[Unit]
Description=Check the closed AGROSCAN V7 pilot budget and routing
[Service]
Type=oneshot
ExecStart=/bin/bash $pilot/runtime/scripts/agroscan_v7_timeweb_pilot.sh monitor
EOF
    cat > "/etc/systemd/system/$watch" <<'EOF'
[Unit]
Description=Monitor the closed AGROSCAN V7 pilot
[Timer]
OnBootSec=90s
OnUnitActiveSec=90s
[Install]
WantedBy=timers.target
EOF
    systemctl daemon-reload
}

stop_pilot() {
    local code=0
    rm -f -- "$marker"
    runtime_call hold || code=$?
    systemctl disable --now "$unit" "$watch"
    systemctl stop agroscan-v7-pilot-crm-relay.service
    if test "$code" != 0; then echo PILOT_STOPPED_HOLD_WRITE_FAILED; return "$code"; fi
    echo PILOT_ROUTE_CLOSED_HOLD_HOLD
}

activate() {
    local sha cwd expires
    test ! -e "$marker"
    test "$(stat -c '%u:%a' "$pilot/proxyapi-pilot-key")" = 0:600
    test "$(sha256sum "$pilot/proxyapi-pilot-key" | cut -d' ' -f1)" = "$(cat "$pilot/key-provider-scope-verified")"
    cmp -s "$pilot/prior-webhook.conf" "$drop"
    health_legacy
    test -x "$rootfs/usr/local/bin/python3" && test -x "$rootfs/usr/bin/env"
    write_units
    systemd-analyze verify "/etc/systemd/system/$unit" "/etc/systemd/system/$watch" \
        /etc/systemd/system/agroscan-v7-pilot-crm-relay.service
    systemctl start agroscan-v7-pilot-crm-relay.service
    for n in {1..30}; do test ! -S "$relay/https.sock" || break; sleep 0.1; done
    test -S "$relay/https.sock"
    runtime_call prepare -p "LoadCredential=qwen:$pilot/proxyapi-pilot-key" \
        -p "LoadCredential=max:$testbed/max-bot-credential" | tee "$pilot/preflight.log"
    grep -q '^PILOT_PREFLIGHT_HELD ' "$pilot/preflight.log"
    sha=$(cat "$state/release")
    systemctl start "$unit"
    health_pilot "$sha" 1
    curl -fsS --noproxy '*' --max-time 5 http://127.0.0.1:8077/livez >/dev/null
    test "$(curl -sS --noproxy '*' --max-time 5 -o /dev/null -w '%{http_code}' \
        -H 'Content-Type: application/json' --data '{}' http://127.0.0.1:8077/internal/max)" = 403
    python3 - "$pilot" <<'PY'
import json,os,sys
from pathlib import Path
root=Path(sys.argv[1]); config=json.loads((root/'state/route.json').read_text())
config.update(route_db='/run/agro-v7-route/route.sqlite', internal_secret_file='/run/agro-v7-e2e-hook/bridge-secret',
              accept_new_v7=False, legacy_new_events=True, exclusive_v7=False)
p=root/'hook/route.json'; temp=p.with_suffix('.new')
with temp.open('x') as out: json.dump(config,out,separators=(',',':'))
owner=p.parent.stat(); os.chown(temp,owner.st_uid,owner.st_gid); temp.replace(p)
PY
    cwd=$(systemctl show -p WorkingDirectory --value "$legacy")
    test -d "$cwd" && test -f "$testbed/webhook-candidate.py"
    cat > "$pilot/pilot-webhook.conf" <<EOF
[Service]
Environment=AGROSCAN_V7_TEST_ROUTE_PROFILE=$legacy_route/route.json
Environment=AGROSCAN_V7_CLOSED_PILOT_EDGE=1
BindReadOnlyPaths=$testbed/webhook-candidate.py:$cwd/bot.py $pilot/runtime/agroscan_v7:$cwd/agroscan_v7 $pilot/hook:$legacy_route
BindPaths=$pilot/route:$legacy_ledger
EOF
    rollback_edge() {
        local rc=$?
        if test "$rc" != 0; then
            stop_pilot || :
            install -m 0644 "$pilot/prior-webhook.conf" "$drop"
            systemctl daemon-reload
            systemctl restart "$legacy"
            health_legacy 35
        fi
    }
    trap rollback_edge EXIT
    install -m 0644 "$pilot/pilot-webhook.conf" "$drop"
    systemctl daemon-reload
    systemctl restart "$legacy"
    health_legacy 35
    runtime_call arm
    health_pilot "$sha" 0
    expires=$(awk '/^PILOT_PREFLIGHT_HELD /{print $2}' "$pilot/preflight.log")
    [[ "$expires" =~ ^[0-9]+$ ]]
    printf '%s\n' "$expires" > "$marker.new"
    chown nikita:nikita "$marker.new"
    mv -T "$marker.new" "$marker"
    systemctl enable "$unit"
    systemctl enable --now "$watch"
    trap - EXIT
    runtime_call notify -p "LoadCredential=max:$testbed/max-bot-credential"
    TZ=Europe/Moscow date -d "@$expires" '+PILOT_ACTIVE_UNTIL %F %T MSK'
}

monitor() {
    local report expires
    test -f "$marker" || exit 0
    read -r expires < "$marker"
    if ! [[ "$expires" =~ ^[0-9]+$ ]] || (( $(date +%s) >= expires )); then
        stop_pilot; return
    fi
    if ! health_legacy || ! health_pilot "$(cat "$state/release")" 0; then
        stop_pilot; return 1
    fi
    if ! report=$(runtime_call status); then stop_pilot; return 1; fi
    printf '%s\n' "$report"
    if printf '%s\n' "$report" | python3 -c 'import json,sys; d=json.load(sys.stdin); raise SystemExit(0 if d["unknown_micro"] or d["cases"].get("UNKNOWN_DELIVERY_OUTCOME") else 1)'; then
        stop_pilot; return 1
    fi
}

receive_key() {
    local suffix=$1 key stage
    [[ "$suffix" =~ ^[a-zA-Z0-9_-]{3,8}$ ]]
    test ! -e "$pilot/proxyapi-pilot-key" && test ! -e "$marker"
    ! systemctl is-active --quiet "$unit"
    IFS= read -r -s -p 'Вставьте ограниченный пилотный ключ ProxyAPI: ' key
    printf '\n'
    [[ "$key" =~ ^[a-zA-Z0-9._-]{20,512}$ && "$key" == *"$suffix" ]] || { echo PILOT_KEY_DID_NOT_MATCH; return 1; }
    stage=$(mktemp "$pilot/.pilot-key.XXXXXX")
    printf '%s\n' "$key" > "$stage"
    unset key
    ln -- "$stage" "$pilot/proxyapi-pilot-key"
    rm -- "$stage"
    sha256sum "$pilot/proxyapi-pilot-key" | cut -d' ' -f1 > "$pilot/key-provider-scope-verified"
    echo PILOT_KEY_STORED_FOR_SERVER_VALIDATION
}

if [[ ${BASH_SOURCE[0]} == "$0" ]]; then
case "$1" in
    stage) test "$#" = 3; stage "$2" "$3" ;;
    receive-key) test "$#" = 2; receive_key "$2" ;;
    activate) activate ;;
    stop) stop_pilot ;;
    monitor) monitor ;;
    status) runtime_call status ;;
    balance) runtime_call balance -p "LoadCredential=qwen:$pilot/proxyapi-pilot-key" ;;
    retry-analysis)
        test "$#" = 2 && [[ "$2" =~ ^[a-f0-9]{32}$ ]] || exit 64
        runtime_call retry-analysis -p "LoadCredential=qwen:$pilot/proxyapi-pilot-key" -E "PILOT_RECOVERY_CASE=$2"
        ;;
    *) exit 64 ;;
esac
fi
