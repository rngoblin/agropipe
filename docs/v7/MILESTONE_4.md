# Milestone 4 — offline review and readiness completed

Baseline `d08e505`, branch `feature/agroscan-v7`, version `7.0.0.dev4`, 2026-11-19. All authorized offline work is complete. **Production remains NO-GO.** No paid API calls, real MAX messages, webhook changes, production access/config/service changes or customer-data reads. v6.6 remains an independent untouched fallback; no Server B dependency introduced.

## Results

- Measured architecture against pinned v6 source, with reproducible per-subsystem line/file counts, dependencies, import coupling and concrete change-effort assessment. See [COMPLEXITY_REVIEW.md](COMPLEXITY_REVIEW.md) and [machine inventory](COMPLEXITY_METRICS.json). No code-size quality claim or unsupported deletion.
- Reviewed current official Qwen model/regions/endpoints/multimodal/Schema/thinking/token/usage/pricing/privacy documentation. Found documented ten-token completion overshoot; reservations now include it and bind it into configuration identity. [QWEN_LIVE_PROBE_PLAN.md](QWEN_LIVE_PROBE_PLAN.md) records sources, exact future procedure and unresolved provider assumptions.
- Replaced the probe's answer-revealing green-square question with a two-shape interpretation task. Separate schema-valid and interpretation-match flags. Offline tests exercise the exact gated execution path with mocked transport and forbidden sockets, including reservation-before-dispatch, crash/timeout and one-shot reuse rejection. No live compatibility claim.
- Centralized integer cost arithmetic, checked reasoning subcounts without double billing, and fixed unresolved discrepancy exposure to retain the greater of reserved and reported amounts. Added read-only charge comparison that cannot release UNKNOWN or pretend a local manifest is verified provider billing. [BILLING_REVIEW.md](BILLING_REVIEW.md).
- Added nine synthetic evaluation scenarios across requested crop/disease/pest/nutrition/herbicide/abiotic/ambiguity/insufficient-evidence categories. Mock pipeline runs 9/9 software contracts; expert-verified cases zero; agronomic accuracy null. Recorded/baseline manifests require matching case corpus and declared authorization. No historical quality comparison fabricated. [AGRONOMIC_EVALUATION.md](AGRONOMIC_EVALUATION.md).
- Added health/backup/restore/reconciliation commands, worker disk-low preflight, safe error-heartbeat handling and staged restore with both holds committed before final publication. Storage failure rolls back settlement but preserves financial reservation. [OPERATOR_RUNBOOK.md](OPERATOR_RUNBOOK.md) includes failure handling, deployment isolation and rollback without direct SQL edits.
- Reviewed official MAX webhook/auth/upload/send contracts and tightened webhook secret format. [MAX_TEST_STRATEGY.md](MAX_TEST_STRATEGY.md) prepares a separate test bot, TLS endpoint and recipient scope; no external action was taken.

## Files changed

New code: `complexity.py`, `evaluation.py`, `evaluation_cases.json`, `maintenance.py`. Hardened existing `budget.py`, `provider.py`, `probe.py`, `operations.py`, `operator.py`, `max_adapter.py`; version/demo updated. Added `test_readiness.py`; updated two baseline accounting expectations to reflect corrected conservative exposure and ten-token reservation allowance. No new package dependency or database schema/table.

New reports: complexity review/metrics, probe plan, agronomic evaluation/sample, billing review, MAX test strategy, operator runbook and this report. Updated architecture, readiness, progress/evaluation and existing provider/probe documentation. Existing sample PDFs retained; report rendering behavior unchanged.

## Reproduce

Use Python 3.12 with requirements-v7.txt and native WeasyPrint dependencies. Actual interpreter was `/Users/Ouroboros/AUTOMATIZATION/.venv/bin/python` (3.12.14), reused without changing its packages.

```sh
python -m unittest discover -s tests/v7 -v
uv tool run --from ruff ruff check agroscan_v7 tests/v7 --select F
python -m compileall -q agroscan_v7
python -m agroscan_v7.complexity --output /absolute/private/complexity.json
python -m agroscan_v7.evaluation --output /absolute/private/new-evaluation
python -m agroscan_v7 --output-dir /absolute/private/new-demo
python -m agroscan_v7.probe
python -m agroscan_v7.maintenance --database /absolute/private/new-demo/v7.sqlite restore \
  --destination /absolute/private/new-demo/held-restore.sqlite
```

Original M3 baseline: 74 tests passed before edits. Current suite: **89 tests PASS**, observed 5.930 seconds; lint and compile pass. One existing Starlette TestClient deprecation warning remains; no test failures. New tests cover genuine image-question separation, cap and authorization failures, probe crash/UNKNOWN/one-shot, interpretation failure vs valid schema, reasoning usage, overshoot reservation, charge comparison, low-disk guard, settlement storage failure, restore-HOLD publication failure, evaluation reproducibility, invalid evidence/actions and incompatible/unapproved baselines. Original concurrency, global/daily exhaustion, duplicate worker, stale lease, provider rejection/missing usage and subprocess restart tests all remain.

Fresh full mock demo: all three crop cases SENT, three fake remote deliveries, six mocked provider responses, backup readback verified, live_hold=true, actual external calls zero. Reported 14,400 micro-USD is synthetic usage arithmetic, not expense. Fresh evaluator: 9/9 contracts, 0 expert-verified cases, no network. Default probe check prints hashes/credential-presence only. Maintenance restoration succeeds with both holds. No production service launched. Local benchmark and its limitations are in the runbook.

## Remaining boundaries

External tests are intentionally pending: actual Qwen workspace/key/region/privacy/pricing/usage/token bounds, isolated MAX bot and trustworthy receipt reconciliation, authorized expert-labeled agronomic data and matched v6 outputs, Server A real load/co-resident resource tests, authenticated billing resolution/authority renewal, production identity/TLS/rate limiting/monitoring and supervised deployment/restore drill. Local files cannot authenticate provider invoices. Failed/uncertain calls cannot be automatically retried to obtain more evidence. Financial HOLD remains, and a future test approval is not deployment approval.
