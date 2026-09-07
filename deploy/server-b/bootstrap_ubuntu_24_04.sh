#!/usr/bin/env bash
set -euo pipefail

if [ "$(id -u)" -ne 0 ]; then
  echo "Run as root." >&2
  exit 2
fi

. /etc/os-release
if [ "${ID:-}" != "ubuntu" ] || [ "${VERSION_ID:-}" != "24.04" ]; then
  echo "Server B requires Ubuntu 24.04." >&2
  exit 2
fi

export DEBIAN_FRONTEND=noninteractive
apt-get update
apt-get install -y --no-install-recommends \
  ca-certificates curl iproute2 openssl python3 python3-pip python3-venv \
  sqlite3 systemd-timesyncd ufw wireguard-tools

python3 -c 'import sys; assert sys.version_info[:2] == (3, 12), sys.version'

if ! getent group agropipe-b >/dev/null; then
  groupadd --system agropipe-b
fi
if ! id agropipe-b >/dev/null 2>&1; then
  useradd \
    --system \
    --gid agropipe-b \
    --home-dir /nonexistent \
    --no-create-home \
    --shell /usr/sbin/nologin \
    agropipe-b
fi

install -d -o root -g root -m 0755 /opt/agropipe/server-b
install -d -o root -g root -m 0755 /opt/agropipe/server-b/releases
install -d -o root -g agropipe-b -m 0750 /etc/agropipe/server-b
install -d -o root -g agropipe-b -m 0750 /etc/agropipe/server-b/tls
install -d -o agropipe-b -g agropipe-b -m 0700 /var/lib/agropipe-server-b

systemctl enable --now systemd-timesyncd.service
timedatectl show --property=NTPSynchronized --value

echo "Ubuntu Server B bootstrap complete. Firewall has not been enabled."
