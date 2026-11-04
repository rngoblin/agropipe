# V6.3 runtime closure — offline implementation

Base: `21b1e9ec7ca29a3d9e739d7b79c52eb47d9d7b98` on `codex/v6-3-implementation`.
Production is unchanged and was not contacted. This document describes candidate code, not verified production operation.

## Financial admission

`AGROPIPE_V63_RUNTIME=1` activates the new path on A and on B's existing `production-v1` AccountingLedger. No activation/configuration is performed by this patch. Existing pricing lifecycle and signed A/B authorization still apply.

`v6/financial_runtime.py` requires a separately approved, SHA256-pinned, private absolute-path authority file (`AGROPIPE_V63_FINANCIAL_BOUND`, `AGROPIPE_V63_FINANCIAL_BOUND_SHA256`). It binds exact provider/model/workspace, $300 cumulative ceiling, $5 planned case reservation, approved upper token rates, verified reconciliation rates, approval identity/time, expiry and preserved tariff document/hash. The existing reconciler uses 5/25 micro-USD per token; this patch does NOT verify or approve those rates. No authority file is supplied. Different verified rates require a compatible accounting patch, not a forged matching declaration.

Reserve uses the existing BEGIN IMMEDIATE transaction, protects historical case IDs, invokes the existing planner with technical token bounds and records the bound's hash in the existing audit table. It commits $5 for a new case, retains the unused allowance after extraction, and bounds reasoning against case/cumulative limits. Settlement uses observed usage and the rates pinned at reservation; excess/unknown usage fails closed. Unknown actual cost retains the reservation; ambiguous calls remain HOLD with no automatic retry. Approval expiry or replacement before dispatch blocks the call without deleting its reservation. No policy reset, calendar budget expiry, ledger migration, or historical rewrite is added.

Legacy explicit paid reasoning recovery is blocked when V6.3 is enabled: its older authorization does not authorize the new bounded $300 scope. Accepted-result/checkpoint recovery remains available; existing recovery behavior is unchanged when V6.3 is disabled. A separately approved bounded recovery scope is required before extending paid recovery.

## Quality, approval and delivery

`v6/runtime_gate.py` reads the existing signed A/B accepted results, source-bound assessment, complete photo provenance, bound privacy clearance, committed PDF, original MAX recipient and reconciled B accounting. Historical activation cutoff and configured exclusions remain authoritative. Contradictions, privacy failures, unsupported recommendations, missing evidence and invalid PDFs cause MANUAL_REVIEW.

A quality PASS is insufficient. Automatic approval additionally requires an owner-controlled, pinned crop/scenario allowlist referencing hashed reproducible validation evidence. `config/v63_autoapproval.json` intentionally has **zero entries**: no real crop/scenario acceptance evidence was established. Test allowlists are synthetic and exist only in temporary fixtures.

Decisions are persisted in `QUALITY_GATE.json` and immutable per-decision history before existing APPROVED / SEND_REQUESTED markers are written. Existing manual approval remains supported. A checkpoint retry reuses the same approval after an interrupted send-request write. Delivery uses the existing spool/idempotency boundaries. Automatic delivery rechecks recipient and allowlist plus the exact validated source/signature/publication digest; recipient drift or override is rejected. SENT/SENDING/STUCK never initiate another automatic delivery.

## Dashboard

Existing case detail shows gate/approval status, financial result and review reasons. The authenticated, CSRF-protected `retry-quality` action requires the observed state token, uses existing audit handling, and rechecks the committed PDF checkpoint without running inference. Sent/ambiguous delivery and operator holds block retries. Processing/inference recovery stays on existing explicit controls; the new action is deliberately not a paid retry.

## Deployment scope and limitations

Candidate components: A owner workflow/state, shared case-state delivery validation, B accounting/paid-recovery guard, V6 runtime helpers, empty allowlist, existing Dashboard case data/template/action. Signed wire schemas and signatures are unchanged. No new dependencies, database migrations, services, pipeline or deployment framework.

Future controlled deployment must use existing release tooling for A bot, B8444 and Dashboard; verify hashes, configuration parity, original cutoff/exclusions, service access to evidence, empty allowlist, authenticated readiness and existing encryption/signing credentials. Back up active release/configuration and consistent ledger/case/approval/delivery state first. Do not repeat ledger migration or reset budget. B8443/R08 are outside scope.

Rollback is not a blind code switch once V6.3 reservations or approvals exist: first stop new admission under separately authorized operational controls and reconcile active reservations/attempts. Retain their ledger/audit/approval evidence. Never reset financial history or replay ambiguous operations.

## Acceptance and owner action

Focused regression/integration tests use fake provider/MAX, temporary synthetic ledgers and numeric loopback-only mTLS. Full-path tests cover new intake → signed extraction/reasoning → PDF → empty-allowlist manual approval/delivery, and synthetic allowlisted automatic approval/delivery exactly once. Financial concurrency, duplicate admission, interrupted transaction, restart, unknown cost, exhaustion, authority drift, recipient drift, historical exclusion, approval interruption, Dashboard auth/CSRF and old signed/manual/recovery contracts are checked. Machine results and SHA256 manifest are in `build/v63-runtime-closure/` of the owner workspace.

**Offline implementation: PASS when the recorded acceptance tests pass. Production autonomous operation: NO-GO.** Missing: authoritative tariff provenance and explicit matching financial-bound approval; real reproducible crop/scenario acceptance and explicit allowlist approval; separately authorized production deployment/readiness verification. The $300/$5 operating approval alone does not establish an upper token price. The approved 30-day tariff review policy alone does not verify $5/$25. No approval record is fabricated.

Final acceptance: **147 PASS, 1 justified SKIP** (operator-provided historical ledger snapshot unavailable; all ledger mutations in these tests use temporary synthetic databases). One pre-existing Starlette/httpx deprecation warning. `git diff --check` passed. Production state and real cases remained unchanged under the repository test safety guard.
