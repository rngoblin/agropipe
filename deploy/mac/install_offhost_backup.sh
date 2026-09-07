#!/bin/zsh
set -euo pipefail

script_dir="${0:A:h}"
repo_root="${script_dir:h:h}"
operator_home="${HOME:?HOME is required}"
key_dir="${operator_home}/.config/agropipe"
private_key="${key_dir}/offhost-backup-private.pem"
public_certificate="${key_dir}/offhost-backup-public.pem"
recovery_dir="${operator_home}/Library/Mobile Documents/com~apple~CloudDocs/Agropipe Recovery"
recovery_key="${recovery_dir}/offhost-backup-private-encrypted.pem"
launch_agent_source="${script_dir}/com.agropipe.offhost-backup.plist"
launch_agent_target="${operator_home}/Library/LaunchAgents/com.agropipe.offhost-backup.plist"
launch_domain="gui/$(id -u)"
launch_label="com.agropipe.offhost-backup"
temporary_dir="$(mktemp -d /tmp/agropipe-offhost-install.XXXXXX)"

cleanup() {
    rm -rf "${temporary_dir}"
}
trap cleanup EXIT INT TERM

if [[ ! -f "${private_key}" || ! -f "${public_certificate}" ]]; then
    print -u2 "Agropipe backup key pair is missing in ${key_dir}"
    exit 1
fi

chmod 700 "${key_dir}"
chmod 600 "${private_key}" "${public_certificate}"
mkdir -p "${recovery_dir}" "${operator_home}/Library/LaunchAgents" \
    "${operator_home}/Library/Logs"
chmod 700 "${recovery_dir}"

if [[ -e "${recovery_key}" ]]; then
    print -u2 "Encrypted recovery key already exists: ${recovery_key}"
    print -u2 "Refusing to overwrite it. Verify or archive it explicitly first."
    exit 1
fi

print "Create the independent recovery copy. Enter a new strong passphrase twice."
openssl pkcs8 -topk8 -v2 aes-256-cbc -iter 600000 \
    -in "${private_key}" \
    -out "${temporary_dir}/offhost-backup-private-encrypted.pem"
chmod 600 "${temporary_dir}/offhost-backup-private-encrypted.pem"

print "Verify recovery. Enter the same passphrase once more."
openssl pkey \
    -in "${temporary_dir}/offhost-backup-private-encrypted.pem" \
    -pubout -out "${temporary_dir}/recovered-public.pem"
working_digest="$(
    openssl x509 -in "${public_certificate}" -pubkey -noout \
        | openssl pkey -pubin -outform DER \
        | openssl sha256
)"
recovered_digest="$(
    openssl pkey -in "${temporary_dir}/recovered-public.pem" -pubin -outform DER \
        | openssl sha256
)"
if [[ "${working_digest}" != "${recovered_digest}" ]]; then
    print -u2 "Recovery key verification failed. Nothing was installed."
    exit 1
fi

mv "${temporary_dir}/offhost-backup-private-encrypted.pem" "${recovery_key}"
cp "${public_certificate}" "${recovery_dir}/offhost-backup-public.pem"
chmod 600 "${recovery_key}" "${recovery_dir}/offhost-backup-public.pem"

release_commit="$(git -C "${repo_root}" rev-parse HEAD)"
release_bundle="${recovery_dir}/agropipe-release-${release_commit}.bundle"
if [[ ! -e "${release_bundle}" ]]; then
    git -C "${repo_root}" bundle create \
        "${temporary_dir}/agropipe-release.bundle" "${release_commit}"
    git bundle verify "${temporary_dir}/agropipe-release.bundle"
    mv "${temporary_dir}/agropipe-release.bundle" "${release_bundle}"
    chmod 600 "${release_bundle}"
fi

plutil -lint "${launch_agent_source}"
if [[ -e "${launch_agent_target}" ]] && ! cmp -s \
    "${launch_agent_source}" "${launch_agent_target}"; then
    cp "${launch_agent_target}" "${launch_agent_target}.previous"
fi
cp "${launch_agent_source}" "${launch_agent_target}"
chmod 600 "${launch_agent_target}"

launchctl bootout "${launch_domain}" "${launch_agent_target}" 2>/dev/null || true
launchctl bootstrap "${launch_domain}" "${launch_agent_target}"
launchctl kickstart -k "${launch_domain}/${launch_label}"

print "PASS: encrypted recovery key verified, release bundle saved, hourly backup enabled."
print "Recovery directory: ${recovery_dir}"
print "LaunchAgent: ${launch_domain}/${launch_label}"
