# TLS and HMAC key rotation

## Principles

TLS identities and application HMAC keys rotate independently. Verification
keyrings may contain old and new keys at the same time. A signer uses exactly
one current key ID. Key IDs are operational labels and never contain a secret.

Use distinct directional HMAC secrets for A to B jobs and B to A results. Never
reuse a TLS private key as an HMAC secret.

Create the initial pair without printing secrets:

```text
python -m server_boundary.manage_keys generate \
  --server-a-output /secure/a-hmac.env \
  --server-b-output /secure/b-hmac.env
```

The helper creates two private files. Rotation still follows the overlap
procedure below and never overwrites an existing file by default.

## Rotate the A signing key

1. Generate a new random secret with at least 256 bits and a new key ID in the
   secret store.
2. Add the new ID and secret to `AGROPIPE_A_HMAC_KEYS` on B while retaining the
   old entry.
3. Restart B and confirm readiness and acceptance of both keys with a canary.
4. Change A to sign new envelopes with the new ID.
5. Keep the old verification entry through the maximum job TTL, envelope retry
   interval and operational recovery window.
6. Confirm that no new jobs use the old ID, remove it from B and restart B.
7. Destroy the retired secret according to the secret-store policy.

## Rotate the B signing key

1. Generate a new B secret and key ID.
2. Add the new verification secret entry to the B keyring held by A, retaining
   the old entry.
3. Change `AGROPIPE_B_SIGNING_KEY_ID` and
   `AGROPIPE_B_SIGNING_SECRET_HEX` on B, then restart B.
4. Confirm A accepts a canary signed by the new ID and can still reconcile an
   older durable result signed by the old ID.
5. Retain the old A verification entry for at least the durable result and
   recovery window, then remove and destroy the old secret.

Durable results retain their original signature. They are never resigned
during rotation.

## Rotate mTLS certificates

For a certificate under the same CA, deploy the renewed certificate and key to
the peer, restart that peer and verify the health endpoints. Then remove the
old private key.

For CA rotation:

1. Deploy a trust bundle containing old and new CAs to both peers.
2. Issue and deploy the new B certificate, then the new A client certificate.
3. Verify both directions and perform extraction and reasoning canaries.
4. Wait through the approved overlap window.
5. Remove the old CA from both trust bundles and destroy retired private keys.

The B client-CA file may be a bundle, so overlap needs no protocol change.

## Emergency revocation

If a secret or private key is suspected compromised, remove its verification
entry immediately, issue new material, restart affected peers and treat jobs
accepted under the compromised identity as an audit set. Do not wait for the
normal overlap window. Reconciliation of an old result may become unavailable;
prefer explicit operator resolution to weakening authentication.

Rotation logs contain key IDs and timestamps only. They must never contain
secret hex, certificate private material or complete signed envelopes.
