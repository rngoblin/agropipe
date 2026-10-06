#!/usr/bin/env bash
# Профиль owner-test Anthropic на Server B, отдельно от транзакции релиза.
#
# Порт у профилей OpenAI и Anthropic один (8444), сокеты взаимоисключающие.
# Установщик не переключает провайдера сам: пока сокет OpenAI активен или
# включён, он отказывается работать. Выключить OpenAI – решение оператора.
#
# Установщик нужен для первой установки профиля и для переключения на него.
# После релиза его запускать не нужно: install_release.sh обслуживает каждый
# установленный профиль (окружение, юниты, SHA) и включает обратно тот, что
# был включён.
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

# ==== OPENAI-PORT-CHECK BEGIN – НЕ ТРОГАТЬ МЕТКУ: тест вырезает и исполняет блок ====
# Порт 8444 принадлежит профилю OpenAI, пока его сокет активен или включён.
# Служба проверяется только на запуск: у неё нет [Install], и `is-enabled`
# для такого (static) юнита выходит с кодом 0, как для включённого.
openai_socket=agropipe-server-b-openai-test.socket
openai_service=agropipe-server-b-openai-test.service
if systemctl is-active --quiet "$openai_socket" || systemctl is-enabled --quiet "$openai_socket"; then
  echo "$openai_socket is active or enabled; disable the OpenAI profile first." >&2
  exit 1
fi
if systemctl is-active --quiet "$openai_service"; then
  echo "$openai_service is active; disable the OpenAI profile first." >&2
  exit 1
fi
# ==== OPENAI-PORT-CHECK END – НЕ ТРОГАТЬ МЕТКУ ====

profile=/etc/agropipe/server-b/anthropic-test.env
credential=/etc/agropipe/server-b/anthropic-eval.env
hmac=/etc/agropipe/server-b/openai-test-hmac.env
for secret in "$profile" "$credential" "$hmac"; do
  if [ ! -f "$secret" ] || [ -L "$secret" ]; then
    echo "Required file is missing: $secret" >&2
    exit 1
  fi
done
# Файл ключа проверяется здесь, а не только при создании: служба его права
# сама не проверяет (TAILS.md), и расползание до 0644 иначе прошло бы молча.
if [ "$(stat -c '%a' "$credential")" != "640" ] \
  || [ "$(stat -c '%U:%G' "$credential")" != "root:agropipe-b" ]; then
  echo "Anthropic credential must be root:agropipe-b 0640." >&2
  exit 1
fi

if [ ! -x "$release/.venv-anthropic/bin/python" ]; then
  python3 -m venv "$release/.venv-anthropic"
fi
"$release/.venv-anthropic/bin/python" -m pip install --disable-pip-version-check \
  --requirement "$release/requirements-server-b-anthropic.txt"
"$release/.venv-anthropic/bin/python" -m pip check
"$release/.venv-anthropic/bin/python" -m pip freeze > "$release/installed-freeze-anthropic.txt"

chown -R root:root "$release/.venv-anthropic" "$release/installed-freeze-anthropic.txt"
find "$release/.venv-anthropic" -type d -exec chmod go-w {} +
find "$release/.venv-anthropic" -type f -exec chmod go-w {} +
chmod 0644 "$release/installed-freeze-anthropic.txt"

# Тот же атомарный способ, что в install_release.sh: права и владелец файла
# профиля сохраняются, замена одним переименованием.
python3 - "$profile" "$expected" <<'PY'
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

install -o root -g root -m 0644 \
  "$release/deploy/server-b/agropipe-server-b-anthropic-test.service" \
  /etc/systemd/system/agropipe-server-b-anthropic-test.service
install -o root -g root -m 0644 \
  "$release/deploy/server-b/agropipe-server-b-anthropic-test.socket" \
  /etc/systemd/system/agropipe-server-b-anthropic-test.socket
systemctl daemon-reload
systemctl disable --now agropipe-server-b-anthropic-test.service >/dev/null 2>&1 || true
systemctl enable --now agropipe-server-b-anthropic-test.socket
systemctl is-active --quiet agropipe-server-b-anthropic-test.socket
systemctl is-enabled --quiet agropipe-server-b-anthropic-test.socket
systemctl is-active --quiet agropipe-server-b.service
if systemctl is-active --quiet agropipe-server-b-anthropic-test.service; then
  echo "Scoped credential-bearing service must be idle after installation." >&2
  exit 1
fi
echo "Installed scoped Anthropic activation for $expected; credential-bearing service is idle."
