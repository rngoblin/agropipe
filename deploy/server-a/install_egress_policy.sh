#!/usr/bin/env bash
set -euo pipefail

source_dir="$(cd "$(dirname "$0")" && pwd -P)"
state_dir="/var/lib/agropipe-a-egress"
backup_root="${state_dir}/install-backups"
nft_bin="/usr/sbin/nft"
policy_bin="/usr/local/libexec/agropipe-a-egress/egress_policy.py"
verify_bin="/usr/local/libexec/agropipe-a-egress/verify_egress_policy.py"
config_target="/etc/agropipe/server-a/openai-provider-hosts.conf"

targets=(
  "$policy_bin"
  "$verify_bin"
  "$config_target"
  "/usr/local/share/doc/agropipe-a-egress/README.md"
  "/etc/systemd/system/agropipe-a-egress.service"
  "/etc/systemd/system/agropipe-a-egress.timer"
  "/etc/systemd/system/agropipe-bot.service.d/10-provider-egress.conf"
  "/etc/systemd/system/agropipe-dashboard.service.d/10-provider-egress.conf"
)
sources=(
  "${source_dir}/egress_policy.py"
  "${source_dir}/verify_egress_policy.py"
  "${source_dir}/openai-provider-hosts.conf"
  "${source_dir}/README.md"
  "${source_dir}/agropipe-a-egress.service"
  "${source_dir}/agropipe-a-egress.timer"
  "${source_dir}/agropipe-bot-egress.conf"
  "${source_dir}/agropipe-dashboard-egress.conf"
)

usage() {
  echo "usage: $0 --dry-run | --install | --rollback BACKUP_DIRECTORY" >&2
  exit 2
}

require_root() {
  if [[ "$(id -u)" -ne 0 ]]; then
    echo "run as root" >&2
    exit 2
  fi
}

preflight() {
  [[ -x "$nft_bin" ]] || { echo "nft is not installed" >&2; exit 2; }
  [[ "$(uname -s)" == "Linux" ]] || { echo "Server A must be Linux" >&2; exit 2; }
  for source in "${sources[@]}"; do
    [[ -f "$source" ]] || { echo "missing release file: $source" >&2; exit 2; }
  done
  if table="$($nft_bin list table inet agropipe_a_egress 2>/dev/null)"; then
    if [[ "$table" != *"agropipe-managed:a-egress/v1"* ]]; then
      echo "refusing to replace an unowned nft table" >&2
      exit 2
    fi
  fi
}

dry_run() {
  preflight
  "${source_dir}/egress_policy.py" refresh \
    --config "${source_dir}/openai-provider-hosts.conf" \
    --state-dir "$state_dir" --nft "$nft_bin" --dry-run
  echo "DRY RUN: no files, nft tables or systemd state changed."
}

backup_targets() {
  local directory="$1" index
  mkdir -p -m 0700 "$directory/files"
  for index in "${!targets[@]}"; do
    if [[ -e "${targets[$index]}" ]]; then
      cp -a "${targets[$index]}" "$directory/files/$index"
    else
      : > "$directory/files/$index.absent"
    fi
  done
  if "$nft_bin" list table inet agropipe_a_egress > "$directory/before-owned-table.nft" 2>/dev/null; then
    :
  else
    rm -f "$directory/before-owned-table.nft"
    : > "$directory/before-owned-table.absent"
  fi
  if [[ -e "${state_dir}/last-known.json" ]]; then
    cp -a "${state_dir}/last-known.json" "$directory/last-known.json"
  else
    : > "$directory/last-known.absent"
  fi
  {
    printf 'service_enabled=%q\n' "$(systemctl is-enabled agropipe-a-egress.service 2>/dev/null || true)"
    printf 'timer_enabled=%q\n' "$(systemctl is-enabled agropipe-a-egress.timer 2>/dev/null || true)"
    printf 'timer_active=%q\n' "$(systemctl is-active agropipe-a-egress.timer 2>/dev/null || true)"
  } > "$directory/systemd-state"
  chmod 0700 "$directory" "$directory/files"
  find "$directory" -type f -exec chmod 0600 {} +
}

restore_target_files() {
  local directory="$1" index
  for index in "${!targets[@]}"; do
    if [[ -e "$directory/files/$index.absent" ]]; then
      rm -f "${targets[$index]}"
    else
      mkdir -p "$(dirname "${targets[$index]}")"
      rm -f "${targets[$index]}"
      cp -a "$directory/files/$index" "${targets[$index]}"
    fi
  done
  if [[ -e "$directory/last-known.absent" ]]; then
    rm -f "${state_dir}/last-known.json"
  else
    cp -a "$directory/last-known.json" "${state_dir}/last-known.json"
  fi
}

restore_table() {
  local directory="$1" current="" rollback_batch=""
  if [[ ! -e "$directory/before-owned-table.absent" ]]; then
    rollback_batch="$directory/rollback-owned-table.nft"
    {
      printf 'destroy table inet agropipe_a_egress\n\n'
      cat "$directory/before-owned-table.nft"
    } > "$rollback_batch"
    chmod 0600 "$rollback_batch"
    "$nft_bin" --check --file "$rollback_batch"
  fi
  if current="$($nft_bin list table inet agropipe_a_egress 2>/dev/null)"; then
    if [[ "$current" != *"agropipe-managed:a-egress/v1"* ]]; then
      echo "rollback stopped: current table is not owned by this mechanism" >&2
      return 1
    fi
  fi
  if [[ -n "$rollback_batch" ]]; then
    "$nft_bin" --file "$rollback_batch"
  elif [[ -n "$current" ]]; then
    "$nft_bin" delete table inet agropipe_a_egress
  fi
}

restore_systemd_state() {
  local directory="$1" service_enabled timer_enabled timer_active
  # This file was created root-only by backup_targets; it contains three shell-escaped words.
  source "$directory/systemd-state"
  systemctl daemon-reload
  if [[ "$service_enabled" == "enabled" ]]; then
    systemctl enable agropipe-a-egress.service
  else
    systemctl disable agropipe-a-egress.service 2>/dev/null || true
  fi
  if [[ "$timer_enabled" == "enabled" ]]; then
    systemctl enable agropipe-a-egress.timer
  else
    systemctl disable agropipe-a-egress.timer 2>/dev/null || true
  fi
  if [[ "$timer_active" == "active" ]]; then
    systemctl start agropipe-a-egress.timer
  else
    systemctl stop agropipe-a-egress.timer 2>/dev/null || true
  fi
}

rollback() {
  local directory="$1"
  require_root
  [[ "$directory" == "${backup_root}/"* && -d "$directory/files" ]] || {
    echo "rollback target is not a managed backup" >&2; exit 2;
  }
  systemctl stop agropipe-a-egress.timer 2>/dev/null || true
  restore_table "$directory"
  restore_target_files "$directory"
  restore_systemd_state "$directory"
  echo "ROLLBACK COMPLETE: $directory"
}

install_policy() {
  require_root
  preflight
  install -d -o root -g root -m 0700 "$state_dir" "$backup_root"
  exec 9>"${state_dir}/install.lock"
  flock -x 9
  local stamp backup committed=false
  stamp="$(date -u +%Y%m%dT%H%M%SZ)-$$"
  backup="${backup_root}/${stamp}"
  mkdir -m 0700 "$backup"
  backup_targets "$backup"
  cleanup() {
    if [[ "$committed" != true ]]; then
      set +e
      systemctl stop agropipe-a-egress.timer >/dev/null 2>&1
      restore_table "$backup"
      restore_target_files "$backup"
      restore_systemd_state "$backup"
      echo "INSTALL FAILED; exact owned state restored from $backup" >&2
    fi
  }
  trap cleanup EXIT INT TERM

  install -D -o root -g root -m 0755 "${sources[0]}" "${targets[0]}"
  install -D -o root -g root -m 0755 "${sources[1]}" "${targets[1]}"
  install -D -o root -g root -m 0644 "${sources[2]}" "${targets[2]}"
  for index in 3 4 5 6 7; do
    install -D -o root -g root -m 0644 "${sources[$index]}" "${targets[$index]}"
  done
  systemctl daemon-reload
  "$policy_bin" refresh --config "$config_target" --state-dir "$state_dir" \
    --nft "$nft_bin" --post-check "$verify_bin"
  systemctl enable agropipe-a-egress.service agropipe-a-egress.timer
  systemctl start agropipe-a-egress.timer
  systemctl is-active --quiet agropipe-bot.service
  systemctl is-active --quiet agropipe-dashboard.service
  systemctl is-active --quiet nginx.service
  systemctl is-active --quiet wg-quick@wg0.service
  committed=true
  trap - EXIT INT TERM
  echo "INSTALL PASS: backup/rollback point $backup"
}

case "${1:-}" in
  --dry-run) [[ $# -eq 1 ]] || usage; dry_run ;;
  --install) [[ $# -eq 1 ]] || usage; install_policy ;;
  --rollback) [[ $# -eq 2 ]] || usage; rollback "$2" ;;
  *) usage ;;
esac
