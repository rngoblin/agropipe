# Milestone 3 — completed offline, production NO-GO

Date: 2026-11-19. Baseline `cd0da01`; branch `feature/agroscan-v7`; application `7.0.0.dev3`. No paid API requests, real client messages, production webhook registration, SSH operations, deployment or production service restart. v6.6 source/storage/configuration unchanged. Server B is not required.

## Implementation evidence

Reviewed the actual M2 store, provider, accounting, contracts, prompts, image handling and architecture; all original 51 tests passed before implementation. Its immutable outcomes, strict validation, durable dispatch intent, UNKNOWN exposure and fenced checkpoints were retained. M2's RENDERING handoff was intentionally incomplete. The new slice completes it without importing legacy runtime modules.

The default demo executes three four-photo cases (sunflower, corn, winter wheat): hash-only access activation through a synthetic MAX message, authorized atomic intake and duplicate replay, normalization, two mocked Qwen stages, validation, one-page PDF, explicit offline approval, outbox dispatch and receipt, reopen and backup/restore. Each finishes SENT with exactly one fake remote message. Six inference responses produce 14,400 synthetic micro-USD reported usage; actual external expense is zero, live HOLD remains true. These are synthetic illustrations and protocol fixtures, not captured customer events or evidence of diagnostic accuracy.

| Files | Responsibility |
|---|---|
| `access.py`, `max_adapter.py` | Independent identity-bound access, quota, expiry/revocation, secret-authenticated MAX normalization and atomic deduplicated admission; persistent fake external transport |
| `report.py` | Isolated Russian one-page renderer, four-photo evidence binding, font/resource allowlist, overflow and embedded-image guards, durable fenced PDF publication |
| `lifecycle.py`, `delivery.py` | Schema 3, immutable report revisions/decisions, audited controls, approval-bound transactional outbox, delivery attempts and UNKNOWN recovery |
| `operations.py`, `dashboard.py`, `dashboard.html`, `operator.py` | Authenticated operator/admin commands, case evidence/photos/PDF, status/heartbeat/costs/access/holds, loopback mock worker console |
| `probe.py`, `provider.py` | Separate disabled-by-default future one-shot diagnostic; normal pipeline still refuses live transport |
| `store.py`, `budget.py`, `pipeline.py` | Additive migration, shared intake transaction, guarded render completion, latest revision checkpoint and atomic offline inference HOLD |
| `demo.py`, `__main__.py`, `__init__.py`, `requirements-v7.txt` | Reproducible full lifecycle, version/dependencies |
| `tests/v7/test_lifecycle.py`, `tests/v7/fixtures/max-message.json` | 23 added offline tests and synthetic MAX fixture |

## Reproduce

Run from the repository root, using Python 3.12 and `requirements-v7.txt` in an isolated environment. WeasyPrint needs native Pango/font support; install those on the development host if absent. No new framework beyond the already-used FastAPI/WeasyPrint stack, no broker or vector database.

```sh
python -m unittest discover -s tests/v7 -v
python -m agroscan_v7 --output-dir /absolute/private/new-m3-demo
python -m agroscan_v7.probe
python -m compileall -q agroscan_v7
uv tool run --from ruff ruff check agroscan_v7 tests/v7 --select F
```

`--output-dir` must be new; paths are resolved and private storage enforced. Actual test interpreter: `/Users/Ouroboros/AUTOMATIZATION/.venv/bin/python` (3.12.14), reused read-only. Final observed suite: **74 passed**, 5.207 seconds. This is test duration, not production latency. One Starlette TestClient deprecation warning about future httpx2 remains; runtime is pinned to tested httpx 0.28.1. Lint and compile pass.

The demo writes `v7.sqlite`, a separate fake remote `mock-max.sqlite`, restored DB, three PDFs and `evidence.json`. Database files and tokens are not committed. Versioned sample PDFs: [sunflower](samples/sunflower-synthetic.pdf), [corn](samples/corn-synthetic.pdf), [winter wheat](samples/winter_wheat-synthetic.pdf). All three rendered to PNG and visually inspected: readable Cyrillic, four photographs first, clear crop/case, evidence references and uncertainty, one page, no clipping or draft marking. PDF text/page/image structure is deterministic for stored input; byte identity across renderer/platform versions is not promised.

## Local operator flow

Set `AGROSCAN_V7_ADMIN_TOKEN` to an independently generated secret of at least 32 characters; optional distinct `AGROSCAN_V7_OPERATOR_TOKEN` restricts administrative actions. Do not reuse production secrets. Then:

```sh
python -m agroscan_v7.operator --directory /absolute/private/new-m3-demo --port 8077
```

The operator command requires the initialized demo directory, binds loopback only, runs a single mock worker and stops gracefully. Enter the token in the Dashboard; it stays only in page memory. Admin can issue identity-bound limited access (token displayed once), revoke, and control separate offline inference/delivery holds. Client activation is `/activate TOKEN`; case text starts with `sunflower`, `corn` or `winter_wheat`, followed by contextual text and 1–4 image attachments. Intake error messages are returned in Russian; the mock boundary does not actually send those replies to MAX. Optional `AGROSCAN_V7_MAX_WEBHOOK_SECRET` enables local synthetic webhook handling, never registration.

Review evidence and PDF before approve/reject. Reject permits a new render revision of the same immutable evidence. Correcting facts requires a new case; this milestone does not provide a free-form clinical/editorial override. Local retry refuses any job with a provider dispatch record and respects attempt caps. UNKNOWN delivery reconciliation requires positive fake-remote receipt proof; absence of proof does not authorize resend. Quota counts accepted cases, conservatively without refund on later failure.

Browser verification on a disposable loopback fixture confirmed authenticated statuses, four images, conclusions and per-case costs. Embedded PDF viewing was blank in the in-app browser; an explicit authenticated-fetched blob PDF link is available as a fallback. Automated routes verify PDF bytes. The temporary console was stopped after review. This is a minimal functional console, not a production identity platform.

## Failure/security evidence

Tests include simultaneous intake and approvals, quota exhaustion, expiry/revocation/binding and activation secrecy, unauthorized webhook/Dashboard requests, malformed headers/body limits, missing/corrupt photos, overflow, invalid renderer output and silently missing rendered images, rejection/revision, both holds, render crash/restart, late render fence, delivery failure/lost acknowledgment/crash, UNKNOWN positive reconciliation without resend, stale delivery fences, DB lock rollback, worker heartbeat, backup/restore and socket-disabled all-crop e2e. M2 tests retain provider 429/5xx/timeouts, invalid JSON/schema, prompt injection, budget exhaustion, actual subprocess crash after dispatch, UNKNOWN preservation and stale paid-result fencing.

A revoked/expired admission is skipped at dispatch so it cannot stall other clients; its report stays pending and unsent. A regression test covers this queue behavior.

A rendering defect discovered during this milestone silently omitted images because the resource loader failed. Corrected the loader and now independently count embedded images both after rendering and at publication. No invalid sample is delivered.

## Scope limitations

See [release gates](RELEASE_READINESS.md), [MAX contract](MAX_ADAPTER.md) and [probe checklist](LIVE_QWEN_PROBE.md). SQLite/fake-remote tests establish application mechanics, not external exactly-once delivery, live Qwen compatibility, biological correctness, production security or a measured 12-minute SLA. All actual live transports, privacy/owner approvals and deployment gates remain separate.
