# Dashboard v2 audit log

## Location

The default path is:

```text
/home/nikita/agropipe/.state/dashboard_audit.jsonl
```

It can be changed with `DASHBOARD_AUDIT_LOG`. The file is excluded from Git and written with mode `0600`.

## Format

Each append-only JSON line contains:

- schema and unique event ID;
- shared action ID;
- UTC timestamp;
- authenticated operator;
- case ID when applicable;
- old and new state/revision;
- action and result;
- relevant artifact hash;
- safe result code;
- previous hash and entry hash.

A command normally creates two rows with the same action ID: `started`, then `success` or `failure`. This preserves evidence if the process stops between intent and result.

## Integrity

`entry_hash` is SHA-256 over canonical JSON without the `entry_hash` field. `previous_hash` links every line to its predecessor. The Audit page verifies the full chain before displaying rows. A broken chain blocks subsequent state-changing commands.

The chain detects alteration but is not an off-host notarization system. A privileged host attacker can replace both state and log; that risk remains until off-host protected audit storage exists.

## Redaction

Audit rows never include passwords, session tokens, CSRF tokens, webhook headers, ingress payloads, bot secrets or raw Python exceptions. Only allowlisted action names, state identifiers and safe error codes are recorded.
