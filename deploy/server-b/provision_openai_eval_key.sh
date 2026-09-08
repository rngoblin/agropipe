#!/usr/bin/env bash
set -euo pipefail

if [ "$(id -u)" -ne 0 ]; then
  echo "Run as root on physical Server B." >&2
  exit 2
fi
if ! getent group agropipe-b >/dev/null; then
  echo "The agropipe-b group is missing." >&2
  exit 2
fi

destination=/etc/agropipe/server-b/openai-eval.env
if [ -e "$destination" ]; then
  echo "OpenAI evaluation credential already exists; refusing to overwrite it." >&2
  exit 3
fi

read -r -s -p "Enter OpenAI API key for sanitized Server B evaluation: " api_key
echo
if [ "${#api_key}" -lt 20 ] || [[ "$api_key" != sk-* ]]; then
  unset api_key
  echo "The supplied value does not look like an OpenAI project API key." >&2
  exit 4
fi

install -d -o root -g agropipe-b -m 0750 /etc/agropipe/server-b
temporary="$(mktemp /etc/agropipe/server-b/.openai-eval.env.XXXXXX)"
trap 'rm -f "$temporary"' EXIT
chmod 0600 "$temporary"
printf 'OPENAI_API_KEY=%s\n' "$api_key" > "$temporary"
unset api_key
chown root:agropipe-b "$temporary"
chmod 0640 "$temporary"
mv "$temporary" "$destination"
trap - EXIT

mode="$(stat -c '%a' "$destination")"
owner="$(stat -c '%U:%G' "$destination")"
if [ "$mode" != "640" ] || [ "$owner" != "root:agropipe-b" ]; then
  echo "Credential permissions failed closed." >&2
  exit 5
fi
echo "OpenAI evaluation credential installed with root:agropipe-b 0640 permissions."
