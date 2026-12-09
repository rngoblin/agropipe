# Milestone 2 implementation and accounting

Base: 31dbb70, feature/agroscan-v7. Offline implementation only; one milestone commit. Python 3.12 tested; dependencies are existing httpx and Pillow, pinned separately in requirements-v7.txt. No new runtime framework/provider SDK.

## Review findings fixed before integration

1. M1 generic completion could advance inference using any versioned JSON. Public `Store.complete` now rejects inference stages; only fenced accounting settlement can commit them, with strict evidence and reservation-binding revalidation.
2. M1 treated every expired inference lease as an ambiguous dispatch. Schema v2 marks newly enqueued jobs as dispatch-tracked. An expired tracked job without dispatch intent can retry safely; dispatched jobs become UNKNOWN. Migrated v1 jobs retain conservative legacy uncertainty.
3. M1 had no atomic finance/checkpoint boundary. Dispatch reservation is durable before mocked I/O; usage settlement, immutable outcome, checkpoint, next job and case state commit in one transaction. Crash before commit preserves the reservation for UNKNOWN recovery.
4. M1 worker could claim unimplemented rendering. The inference runner claims only normalization/observation/reasoning/validation. Generic queue mechanics remain separate; a real renderer is still required.
5. M1 did not protect stored source identity against updates. v2 adds an immutable-source trigger. Schema checking moved inside write transactions; private path checks are repeated on open.

## Authorization and accounting contract

Live financial HOLD is unconditional. There is no live authorization writer, no live transport, no imported v6 balances/keys and no inheritance from environment flags. `authorize_offline` writes a single immutable, explicitly synthetic, configuration-scoped grant in a dedicated v7 DB. No grant means no dispatch. Test grants cannot be promoted to live; the owner’s USD 10 ceiling is not permission to spend.

An `OfflinePolicy` contains expiry, config digest, global/day/request micro-USD limits, max concurrent calls, input/output rates per million tokens and pricing version. All integer limits validated; global ceiling cannot exceed 10 million micro-USD. The synthetic default rates resemble the documented Singapore tariff but are test assumptions, not approved billing evidence.

`provider_calls` is immutable, one per durable job, tied to attempt ID, exact request hash, model and tariff version. The conservative reservation uses configured maximum input/output tokens. Diagnostic estimate is separately recorded. Admission checks expiry/scope, remaining lease > HTTP timeout + margin, global and UTC dispatch-day caps, per-call cap, concurrency and absence of UNKNOWN/DISCREPANCY, all under BEGIN IMMEDIATE. Source input byte/image bounds are provisional offline admission rules, **not a verified Qwen tokenizer or live liability proof**.

`call_settlements` is immutable: REPORTED token-valued cost, UNKNOWN exposure, or DISCREPANCY. `actual_micro` means calculation from returned token counts under the test tariff, not an invoice or money spent. Reconciled charge is unavailable/null. UNKNOWN retains its full reservation and globally prevents new reservations. DISCREPANCY reports known usage and conservatively retains exposure as well; do not add these fields and label the sum an actual bill. A 429 without usage is deliberately not assumed free.

No automatic provider retries, including invalid output repairs. Before-dispatch local recovery may retry within the existing bounded job policy. A stopped financial job is BLOCKED with an audited attempt; no UI resume or reconciliation action exists yet. Live reconciliation must later append reviewed evidence without overwriting original settlements.

## Schema migration and restart

New stores initialize core schema and explicitly apply v2. Existing isolated M1 DBs require `Store(path).migrate()` before constructing Pipeline; the operation is transactional/idempotent and rejects unrelated/future schemas. Take `Store(path).backup(new_path)` before migrating an existing development DB. No production DB was opened or migrated.

Restore uses SQLite online backup, then integrity/foreign-key checks. Reopening between stages uses immutable DB checkpoints. A process death after dispatch intent leaves an outstanding reservation; `recover()` at lease expiry atomically records UNKNOWN and fences the old worker. A late response cannot overwrite outcome, billing or checkpoint. There is no exactly-once provider claim.

## Reproduce

Create an isolated Python 3.12 environment (or use an existing interpreter with the pinned dependencies):

```sh
python3.12 -m venv .venv-v7
.venv-v7/bin/python -m pip install -r requirements-v7.txt
.venv-v7/bin/python -m unittest discover -s tests/v7 -v
.venv-v7/bin/python -m agroscan_v7
```

To retain the synthetic DB and restored copy, choose a **new** directory with an existing parent:

```sh
.venv-v7/bin/python -m agroscan_v7 --output-dir /tmp/agroscan-v7-m2-example
```

Existing output directories are refused. Default demo creates and removes private temporary storage. Neither command enables external networking. The demo creates four labelled synthetic illustrations, persists intake, executes the mocked observation response, reopens the DB, reasons/validates, backs up/restores, and prints the structured assessment and synthetic accounting summary. The synthetic answers are not expert labels.

Actual tested interpreter: `/Users/Ouroboros/AUTOMATIZATION/.venv/bin/python`, Python 3.12.14, httpx 0.28.1, Pillow 12.3.0. No modifications/installations in that environment; ruff ran as an ephemeral development formatter/linter through uv, not a runtime dependency.
