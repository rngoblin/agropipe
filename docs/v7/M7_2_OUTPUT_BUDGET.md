# M7.2 output budget and diagnostics

2026-11-20; baseline c600761 plus completed M7.1 operational result.
**Offline changes only. No paid calls, retry, REASONING, MAX or production changes.**
Recommendation: a separately authorized OBSERVING experiment with **4096 total
completion tokens**, reasoning_effort=minimal, unchanged evidence schema. This is
an engineering allowance, not a proven sufficient maximum or live approval.
Current canary configuration remains 1024; no grant or historical record changed.

## Evidence and exact request

`prompts/observations-v1.txt` asks for Russian visual observations only, JSON schema
agro.v7.observations/v1. Required keys: schema, crop, uncertainty, observations,
missing_evidence. Each observation retains id, kind=OBSERVED, text, source_refs.
Four normalized photos have explicit stable IDs; client statements are attributed
to client_text. Crop and unsupported context remain UNKNOWN. No diagnosis or
recommendation belongs in this stage.

Provider request is non-streaming JSON-object mode, max_completion_tokens=1024,
reasoning_effort=minimal for ProxyAPI (not enable_thinking and not max_tokens).
The prompt has no brevity or observation-count target. Validator permits up to100
observations and up to2000 characters per text field. That permissive schema is
not a promise that all valid responses fit any evaluated output budget.

M7.1 response metadata: HTTP200, finish_reason=length, 6722 input, 1024 completion,
242 reasoning tokens, 25.1454s, local calculated2.9382 RUB. Therefore at most782
completion tokens remained outside the reported reasoning component. This confirms
exhaustion, not how many additional tokens a useful complete JSON would require.
The old body was not stored and cannot be reconstructed by this change.

Case c6bd7434f19940bc92fe12fb97adbd28, attempt48116c170614497a9dd67c16aee3a7e6,
transport ID086fd5ce-d9d6-4eb5-a371-dc74ad529391 remain unchanged. Historical first
attempt and its dashboard2.9382 RUB remain unchanged too. A second equal local
calculation is not independent confirmation of the second external charge.

## Four-photo response size estimate

Synthetic schema-valid Russian examples were constructed with 1, 2 or 3 findings
per photo, each ~150 characters, a shared uncertainty statement and three missing
facts. These are sizing fixtures, not observations of the owner's crop. Compact
JSON preserves every key/source reference and removes only formatting whitespace.

| Findings | Characters | UTF-8 bytes | Heuristic visible tokens (bytes/3 to bytes/2) |
|---|---:|---:|---:|
| 4 | 1245 | 1992 | 664–996 |
| 8 | 2129 | 3408 | 1136–1704 |
| 12 | 3016 | 4827 | 1609–2414 |

This byte heuristic is not the Qwen tokenizer or a measured distribution. Russian
word choice, escaping and JSON tokenization vary. Adding the observed242 reasoning
tokens yields roughly906–2656 total across these examples. Planning up to1024
reasoning tokens instead gives1688–3438. Neither242 nor1024 is a guaranteed future
reasoning budget; reasoning_effort is not a verified numeric cap.

2048 may fit a concise 4–8-finding response but has limited headroom. 4096 gives
room for the 12-finding sizing example plus the illustrative1024 reasoning margin.
8192 doubles the 4096 allowance without evidence this schema/task requires it;
it increases possible latency/cost, with no guarantee of higher agronomic quality.
Mocks verify request construction/accounting at each limit, not model quality,
actual tokenizer counts or future completion length.

## Reduce verbosity without losing evidence

Retain existing key names, OBSERVED distinction, IDs, photo references, crop UNKNOWN,
uncertainty and missing facts. Prefer compact JSON, one shared uncertainty summary,
concise findings and no repeated restatement of the instructions in each finding.
A future versioned prompt can target 1–3 salient findings per photo, combine the
same finding across photo references, and avoid duplicate missing-evidence entries.
A target count must not hide contradictory evidence or an important visible finding.
Do not replace source_refs with free text, remove uncertainty, or claim diagnosis.
No prompt version/schema was changed in this assignment; any such change requires
new request/template binding before separately authorized live execution.

## Verified reasoning interface

[ProxyAPI reasoning docs](https://proxyapi.ru/docs/reasoning) describe
reasoning_effort from minimal to high on chat/completions and bill reasoning as
output. The actual Qwen route accepted minimal in M7.1 and still reported242
reasoning tokens. Keep minimal. Do not assume none, disable_thinking, enable_thinking,
reasoning_budget or a hidden-token numeric limit is supported through this route.
Higher effort is documented generally, but not useful for this visual extraction
experiment and not individually tested here. No new live parameter probe occurred.
Completion usage includes reasoning under the adapter's validated usage contract;
reasoning is never added again when computing cost. Missing or invalid usage keeps
billing UNKNOWN, even if the HTTP response and finish reason are otherwise usable.

## Restricted failure diagnostics

New `diagnostics.py` stores redacted response-body snapshots only on a non-success
provider category or failed JSON/domain validation. Successful validated cases
retain existing structured checkpoints, without additional raw diagnostic files.
The adapter captures up to1,000,000 response bytes, including a received prefix on
transport interruption. Full-body original SHA remains separate when available.

- Location: response-diagnostics beside the dedicated database, directory0700,
  attempt-ID.body files0600, exclusive creation and O_NOFOLLOW; symlinked/insecure
  directories are refused. Local owner/root access only; no dashboard/download route.
- Bound:1MB per file,16MB total per directory; serialized writer lock prevents
  concurrent saves overrunning quota. Full quota produces PERSIST_FAILED, no retry.
- Redaction: active API key (including JSON unicode-escaped forms), Bearer values,
  image data URIs and email patterns. Valid JSON is normalized; incomplete JSON
  receives best-effort text redaction. Sensitive agronomic/free-form information
  can remain: this is restricted diagnostic data, not anonymized public content.
- Contents are a redacted body snapshot, not guaranteed byte-identical wire evidence.
  Normalization/redaction can change size; snapshots can be clipped at the bound.
  Network-loss snapshots can be incomplete. Never use them as validated observations.
- Raw snapshot is excluded from Response repr and dataclass/asdict serialization.
  Ordinary logs, accounting metadata and exception reports never contain it.
- Structured provider_metadata separately records finish_reason, usage, IDs/status,
  elapsed time, validation_outcome, original body hash and diagnostic status/file/
  size/hash/expiry. Missing usage now still preserves an allowlisted finish_reason.
- Empty assistant content with only reasoning is empty_completion, not a valid
  observation result. The restricted snapshot retains the received envelope.

Retention: seven days from file modification time. Purge runs before each save;
for idle databases run the explicit offline cleanup below at least daily. No new
scheduler/service was installed, so exact wall-clock deletion without maintenance
is not guaranteed. Cleanup deletes only expired regular .body files, never ledger,
metadata or checkpoints; no reservation is released. Do not include this directory
in ordinary logs or long-lived backups. If copied into a diagnostic backup, apply
the same access and deletion deadline. Unlink is logical deletion, not guaranteed
secure erasure from SSD snapshots or external backups.

```sh
/Users/Ouroboros/AUTOMATIZATION/.venv/bin/python -m agroscan_v7.diagnostics --database /absolute/path/to/dedicated/canary.sqlite
```

Storage failure is explicitly PERSIST_FAILED and does not prevent usage settlement
or enable retry. If the database itself cannot commit, existing crash/lease recovery
retains UNKNOWN. A crash after diagnostic write but before transaction commit may
leave an orphan file; it expires normally, and cannot authorize another dispatch.
A crash before any response bytes are received cannot produce diagnostic content.
The original historical failed attempts are not backfilled or overwritten.

## Revised financial preflight

[Current tariff](https://proxyapi.ru/models/qwen/qwen4-max), checked2026-11-20:
300 RUB per million input,900 per million output. Input reservation remains100000
per stage; output reservation uses configured completion limit plus existing10-token
cushion. This is a local conservative estimate, not a provider hard spending cap.

| Completion limit | Reserved output | New OBSERVING reserve RUB | Aggregate including preserved71.8612 RUB | Hypothetical charge at6722 input and full requested output |
|---|---:|---:|---:|---:|
| 2048 | 2058 | 31.8522 | 103.7134 | 3.8598 |
| **4096** | **4106** | **33.6954** | **105.5566** | **5.7030** |
| 8192 | 8202 | 37.3818 | 109.2430 | 9.3894 |

Expected actual charge cannot be known before usage. At4096 the reservation is
1.8432 RUB higher than2048 and3.6864 lower than8192. It fits the historical35 RUB
per-request cap, while8192 would not. Neither fits the remaining exhausted M7.1
aggregate authority; **a new scoped owner authorization is required**.

Preserved exposure verified read-only in the M7.1 ledger:71.8612 RUB equals
historical10 + first interrupted reserve30.9306 + M7.1 reserve30.9306. Do not add
M7.1 opening40.9306 again, nor add calculated/dashboard charges on top of their
reserves. M7.1 REPORTED does not mean reconciled; no reserve was released.
For4096, cumulative linked-case exposure excluding the old unrelated10 RUB would
be95.5566 RUB, above the old70 RUB case scope. A proposed authorization would need
to acknowledge both105.5566 aggregate and95.5566 cumulative linked-case exposure,
with33.6954 new allocation, exactly one OBSERVING, no REASONING/retries/delivery.
No such authorization, fresh case or live command is issued in this assignment.

## Recommendation and readiness

Recommend4096/minimal for one future OBSERVING experiment after explicit approval.
Reason: demonstrated exhaustion at1024, estimated multi-photo JSON size, and moderate
headroom over illustrative reasoning needs. Keep strict schema and provenance.
Longer output can increase time; HTTP30s per-operation timeout and60s fenced lease
remain unchanged and may still cause UNKNOWN on a slow request. No promised latency
or guarantee of success. Token budget does not establish agronomic accuracy.

Regression commands:

```sh
/Users/Ouroboros/AUTOMATIZATION/.venv/bin/python -m unittest discover -s tests/v7 -q
uv tool run --from ruff ruff check agroscan_v7 tests/v7 --select F
```

Added eight offline tests: length with restricted/redacted snapshot, partial JSON,
reasoning-only output, missing usage, persistence failure, size/quota/expiry/symlink
protection, interruption after partial body and recovery, and2048/4096/8192 mocked
request/cost calculations. Existing secret-echo, ordinary serialization, fencing,
UNKNOWN and real signal tests remain required. No external sockets in new fixtures.

Final verification: **167 tests PASS in 8.906s; Ruff F checks PASS**. Only the existing Starlette/httpx deprecation warning appeared. Working changes are v7 code/tests/docs only.
