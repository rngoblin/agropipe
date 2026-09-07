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

created_recovery_key=false
recovery_candidate="${recovery_key}"
if [[ -e "${recovery_key}" ]]; then
    print "Existing encrypted recovery key found. It will be verified and preserved."
    chmod 600 "${recovery_key}"
else
    print "Create the independent recovery copy. Enter a new strong passphrase twice."
    recovery_candidate="${temporary_dir}/offhost-backup-private-encrypted.pem"
    openssl pkcs8 -topk8 -v2 aes-256-cbc -iter 600000 \
        -in "${private_key}" \
        -out "${recovery_candidate}"
    chmod 600 "${recovery_candidate}"
    created_recovery_key=true
fi

print "Verify recovery. Enter the same passphrase once more."
openssl pkey \
    -in "${recovery_candidate}" \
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
    print -u2 "Recovery key verification failed. LaunchAgent was not installed."
    exit 1
fi

if [[ "${created_recovery_key}" == true ]]; then
    mv "${recovery_candidate}" "${recovery_key}"
fi
cp "${public_certificate}" "${recovery_dir}/offhost-backup-public.pem"
chmod 600 "${recovery_key}" "${recovery_dir}/offhost-backup-public.pem"

release_commit="$(git -C "${repo_root}" rev-parse HEAD)"
release_ref="$(git -C "${repo_root}" symbolic-ref --quiet --short HEAD)"
if [[ -n "$(git -C "${repo_root}" status --short --untracked-files=no)" ]]; then
    print -u2 "Tracked checkout is not clean. Commit or revert it before installation."
    exit 1
fi
release_bundle="${recovery_dir}/agropipe-release-${release_commit}.bundle"
if [[ ! -e "${release_bundle}" ]]; then
    git -C "${repo_root}" bundle create \
        "${temporary_dir}/agropipe-release.bundle" "${release_ref}"
    git -C "${repo_root}" bundle verify "${temporary_dir}/agropipe-release.bundle"
    bundle_head="$(
        git -C "${repo_root}" bundle list-heads \
            "${temporary_dir}/agropipe-release.bundle" \
            "refs/heads/${release_ref}"
    )"
    if [[ "${bundle_head}" != "${release_commit} refs/heads/${release_ref}" ]]; then
        print -u2 "Release bundle does not point to the current commit."
        exit 1
    fi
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
launchctl print "${launch_domain}/${launch_label}" >/dev/null

print "PASS: encrypted recovery key verified, release bundle saved, hourly backup enabled."
print "Recovery directory: ${recovery_dir}"
print "LaunchAgent: ${launch_domain}/${launch_label}"
