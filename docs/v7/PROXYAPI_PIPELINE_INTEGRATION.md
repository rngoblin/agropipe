# M6 — ProxyAPI integration into the existing pipeline

The existing `Pipeline` and Store transitions remain:
NORMALIZING → OBSERVING → REASONING → VALIDATING → RENDERING → AWAITING_APPROVAL.
No separate provider orchestrator, queue or worker service was added.

OBSERVING sends normalized JPEG data URLs and versioned observation prompt.
REASONING sends accepted observations and crop context as text only. Both use
`qwen/qwen4-max` at `https://api.proxyapi.ru/v1/chat/completions` with the existing
ProxyAPI adapter (`reasoning_effort=minimal`, JSON object mode, bounded output).
The response parser, evidence validators and fenced checkpoint commit are shared
with offline operation. Minimal reasoning is not an assertion of zero reasoning.

Normal `QwenProvider` still requires MockTransport. `for_canary(config)` can
construct the live adapter but cannot execute an unreserved request: its direct
`execute` refuses. `execute_reserved` consumes the exact durable reservation via
`budget.dispatch` before creating HTTPTransport(retries=0). API keys or environment
switches alone cannot enable spending. Offline grants never authorize live calls.

The internal HTTP helper remains trusted Python implementation, not an OS-level
security boundary. Owner-reviewed private authority plus private SQLite files are
the application gate; code running as the same OS owner can edit code/files.

## Isolation and recovery

`canary.py` is a small CLI over the existing pipeline, budget and PDF renderer.
It requires exactly one case in the private database, binds claim selection to
that case, requires delivery HOLD and never imports/calls the delivery transport.
It exports a successfully persisted PDF privately; an existing different export
is refused rather than overwritten. No approval/outbox send is automatic.

The normal worker/console does not get a global live switch. Independent financial
and delivery HOLD remain the default. An explicit canary authority is a limited
exception, not removal of the runtime financial HOLD.

A successful observation checkpoint survives process restart and reasoning
failure. Existing jobs with reservations cannot be safely retried through operator
retry actions. Recovery before reservation can retry local work; recovery after
reservation retains UNKNOWN even if no send can be proven. Fenced stale workers
cannot replace outcomes. Restore still forces inference and delivery holds.

## Data and versioning

Schema v4 adds currency labels, one-shot dispatch receipts, safe provider metadata
and append-only reconciliation events. No existing outcome is rewritten.
Version `7.0.0.dev6`; prior USD authority readers remain compatible through defaults.
New local context file `context-v2.json` preserves the three crop entries and adds
UNKNOWN. Previous context-v1 remains unchanged. Prompts remain observations-v1
and reasoning-v2; their hashes plus the contracts/context are authority-bound.

The owner supplied WEBP photos and identified only winter crops. WEBP now passes
the same bounded decoder/normalization as JPEG/PNG, including frame-count,
dimension, byte-count and metadata stripping checks. The four-photo cap remains.
UNKNOWN is explicit end-to-end, including PDF labels; winter crops are not silently
converted into a confirmed winter-wheat identity. Image text remains untrusted.

## Evidence boundaries

One prior real synthetic ProxyAPI request succeeded. M6 made zero new external
requests. The mocked two-stage case with restart/PDF is engineering evidence;
it is not real two-stage compatibility or agronomic quality evidence. See
[M6 report](MILESTONE_6.md), [accounting](RUB_ACCOUNTING.md) and
[prepared canary](TWO_STAGE_CANARY_PREFLIGHT.md).
