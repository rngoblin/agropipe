# Encrypted rejected reasoning — V3.2.1

B keeps output scratch state in memory, including normalization provenance.
After structure and privacy checks, the original is atomically encrypted before
semantic validation. Successful raw outputs are immediately removed; semantic
failures remain for 24h. Local repair authenticates/decrypts the committed
original first. The decision is separately encrypted. Original signed FAILED
results and financial/job history are never rewritten.

`agro.reasoning-ciphertext/v1` uses cryptography AESGCM, a 32-byte key and random
12-byte nonce. AAD binds job, request checksum, original raw SHA256, schema,
artifact identity, expiration, envelope version and key ID. Plaintext legacy
vault records are rejected, not migrated or silently accepted. The private
storage capability is added to the immutable manifest; job protocol remains
1.3. Detailed validator messages remain encrypted; signed failures/review
certificates expose only safe failure codes, hashes and validated derivations.

## Keys (production installation requires owner GO)

Use a dedicated `/etc/agropipe-secrets/reasoning` directory, root:root 0700,
and an exclusively created 32-random-byte key file, root:root 0600. Generate
with OS CSPRNG; never echo, pass as an argument, or put key bytes in env.
Keep this directory outside releases, Git, cases and ordinary backup inputs.

B systemd: `LoadCredential=reasoning-<id>:<absolute root key file>` and
`Environment=AGROPIPE_REASONING_KEY_ID=<id>`. Only the identifier is public.
The app reads `CREDENTIALS_DIRECTORY/reasoning-<id>`; systemd supplies a private
read-only credential copy (0500/0400 accepted). Source remains 0700/0600.
Missing/unsafe keys fail readiness and block reasoning before the SDK call.
Do not use SetCredential with literal key contents. Disable B core dumps/swap
for the plaintext-in-memory boundary during separately approved deployment.

Manual rotation: PAUSE and drain; create a new exclusive key/ID; retain old
source and LoadCredential entries; add the new credential, select its ID and
restart only B under an approved operation. Verify old ciphertext decrypts and
new ciphertext uses the new ID without provider calls. Do not remove an old
key while any artifact depends on it: run and verify expiry cleanup first.
No automatic rotation exists.

## Retention and backup

24h expiration is authenticated; reads refuse expired records. Existing
startup/request maintenance removes expired ciphertext, with a sanitized
warning and failure on cleanup errors. No new cron. SQLite secure_delete is
used, but filesystem deletion does not guarantee physical erasure on SSDs.
Records/decisions are at most 2MiB each, combined ciphertext content at most
32MiB plus SQLite overhead. Private directory/files remain 0700/0600.

Ordinary backups select cases/config/jobs/ledger explicitly, excluding the B
protected-reasoning directory and all key/credential directories. Keep keys
out of archives containing case data. Backups must not extend raw retention.
Do not downgrade to plaintext V3.2. A rollback retains encrypted artifacts and
keys, never restores financial/jobs snapshots and never replays a failed job.
