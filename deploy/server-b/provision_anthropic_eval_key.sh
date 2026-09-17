#!/usr/bin/env bash
# Ключ Anthropic для профиля owner-test на Server B.
#
# Ключ читается только с терминала (read -s): ни аргументом командной строки,
# ни переменной окружения он сюда не приходит, поэтому не виден в ps и не
# остаётся в истории оболочки. Пишется встроенным printf, без внешнего
# процесса. Файл получает root:agropipe-b 0640, как остальные секреты в
# /etc/agropipe/server-b, до того как появляется под своим именем.
set -euo pipefail

if [ "$(id -u)" -ne 0 ]; then
  echo "Run as root on physical Server B." >&2
  exit 2
fi
if ! getent group agropipe-b >/dev/null; then
  echo "The agropipe-b group is missing." >&2
  exit 2
fi

destination=/etc/agropipe/server-b/anthropic-eval.env
if [ -e "$destination" ]; then
  echo "Anthropic evaluation credential already exists; refusing to overwrite it." >&2
  exit 3
fi

read -r -s -p "Enter Anthropic API key for sanitized Server B evaluation: " api_key
echo
if [ "${#api_key}" -lt 20 ] || [[ "$api_key" != sk-ant-* ]]; then
  unset api_key
  echo "The supplied value does not look like an Anthropic API key." >&2
  exit 4
fi

install -d -o root -g agropipe-b -m 0750 /etc/agropipe/server-b
temporary="$(mktemp /etc/agropipe/server-b/.anthropic-eval.env.XXXXXX)"
trap 'rm -f "$temporary"' EXIT
chmod 0600 "$temporary"
printf 'ANTHROPIC_API_KEY=%s\n' "$api_key" > "$temporary"
unset api_key
chown root:agropipe-b "$temporary"
chmod 0640 "$temporary"
mv "$temporary" "$destination"
trap - EXIT

mode="$(stat -c '%a' "$destination")"
owner="$(stat -c '%U:%G' "$destination")"
if [ "$mode" != "640" ] || [ "$owner" != "root:agropipe-b" ]; then
  # Ключ с неверными правами не оставляется лежать: лучше ввести заново.
  rm -f "$destination"
  echo "Credential permissions failed closed; the file was removed." >&2
  exit 5
fi
echo "Anthropic evaluation credential installed with root:agropipe-b 0640 permissions."
