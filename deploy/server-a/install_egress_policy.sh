#!/usr/bin/env bash
set -euo pipefail

source_dir="$(cd "$(dirname "$0")" && pwd -P)"
state_dir="/var/lib/agropipe-a-egress"
backup_root="${state_dir}/install-backups"
nft_bin="/usr/sbin/nft"

# One authoritative specification supplies both install and restore metadata.
targets=() sources=() owners=() groups=() modes=()
while IFS=$'\t' read -r name target owner group mode; do
  sources+=("${source_dir}/${name}")
  targets+=("$target") owners+=("$owner") groups+=("$group") modes+=("$mode")
done < <(python3 -B -c 'import json,sys; [print("\t".join(r[k] for k in ("source","target","owner","group","mode"))) for r in json.load(open(sys.argv[1]))]' "${source_dir}/egress_targets.json")
[[ "${#targets[@]}" -eq 8 ]] || { echo "invalid target specification" >&2; exit 2; }

policy_bin="${targets[0]}"
verify_bin="${targets[1]}"
config_target="${targets[2]}"

install_target() {
  local index="$1" input="$2"
  install -D -o "${owners[$index]}" -g "${groups[$index]}" -m "${modes[$index]}" "$input" "${targets[$index]}"
}

rollback_preflight() {
  local directory="$1"
  shift
  python3 -B "${source_dir}/egress_rollback.py" check "$directory" --nft "$nft_bin" "$@"
}

usage() {
  echo "usage: $0 --dry-run | --install | --rollback-check BACKUP_DIRECTORY [--expected-executables SHA0 SHA1] | --rollback BACKUP_DIRECTORY [--expected-executables SHA0 SHA1]" >&2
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
    --config "${source_dir}/provider-hosts.conf" \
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
  python3 -B "${source_dir}/egress_rollback.py" record "$directory"
}

restore_target_files() {
  local directory="$1" index
  for index in "${!targets[@]}"; do
    if [[ -e "$directory/files/$index.absent" ]]; then
      rm -f "${targets[$index]}" || return
    else
      install_target "$index" "$directory/files/$index" || return
    fi
  done
  if [[ -e "$directory/last-known.absent" ]]; then
    rm -f "${state_dir}/last-known.json" || return
  else
    cp -a "$directory/last-known.json" "${state_dir}/last-known.json" || return
  fi
}

restore_table() {
  local directory="$1" current=""
  # rollback_preflight already checked ownership, scope, hashes and nft syntax.
  # Stream the batch; never modify the immutable backup with a derived file.
  if [[ ! -e "$directory/before-owned-table.absent" ]]; then
    { printf 'destroy table inet agropipe_a_egress\n\n'; cat "$directory/before-owned-table.nft"; } | "$nft_bin" --file -
  elif "$nft_bin" list table inet agropipe_a_egress >/dev/null 2>&1; then
    "$nft_bin" delete table inet agropipe_a_egress
  fi
}

restore_systemd_state() {
  local directory="$1" service_enabled timer_enabled timer_active
  # This file was created root-only by backup_targets; it contains three shell-escaped words.
  source "$directory/systemd-state"
  systemctl daemon-reload || return
  if [[ "$service_enabled" == "enabled" ]]; then
    systemctl enable agropipe-a-egress.service || return
  else
    systemctl disable agropipe-a-egress.service 2>/dev/null || true
  fi
  if [[ "$timer_enabled" == "enabled" ]]; then
    systemctl enable agropipe-a-egress.timer || return
  else
    systemctl disable agropipe-a-egress.timer 2>/dev/null || true
  fi
  if [[ "$timer_active" == "active" ]]; then
    systemctl start agropipe-a-egress.timer || return
  else
    systemctl stop agropipe-a-egress.timer 2>/dev/null || true
  fi
}

rollback() {
  local directory="$1"
  shift
  require_root
  [[ "$directory" == "${backup_root}/"* && -d "$directory/files" ]] || {
    echo "rollback target is not a managed backup" >&2; exit 2;
  }
  rollback_preflight "$directory" "$@"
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
      if rollback_preflight "$backup"; then
        systemctl stop agropipe-a-egress.timer >/dev/null 2>&1
        if restore_table "$backup" && restore_target_files "$backup" && restore_systemd_state "$backup"; then
          echo "INSTALL FAILED; owned state restored from $backup with explicit destination metadata" >&2
        else
          echo "INSTALL FAILED; rollback incomplete: $backup" >&2
        fi
      else
        echo "INSTALL FAILED; rollback preflight refused; no rollback mutation: $backup" >&2
      fi
    fi
  }
  trap cleanup EXIT INT TERM

  for index in "${!targets[@]}"; do
    install_target "$index" "${sources[$index]}"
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
  --rollback-check) [[ $# -eq 2 || $# -eq 5 ]] || usage; require_root; shift; rollback_preflight "$@" ;;
  --rollback) [[ $# -eq 2 || $# -eq 5 ]] || usage; shift; rollback "$@" ;;
  *) usage ;;
esac
