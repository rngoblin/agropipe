# Evaluation evidence

2026-11-19; isolated feature/agroscan-v7 worktree. Python 3.9.6 stdlib on local macOS; no package installations, live datasets or external service calls by tests. This is software-foundation validation, not agronomic evaluation.

Command: `python3 -m unittest discover -s tests/v7 -v` — **18 tests PASS**, final observed run 0.200 s. This is suite duration, not processing latency. `python3 -m agroscan_v7` — PASS: synthetic event, normalization checkpoint, online SQLite backup and readback; stops with observation job pending. No diagnosis/PDF generated.

Coverage: concurrent event dedupe and conflicting replay; source scoping; concurrent exclusive claims; transaction rollback when enqueue fails; checkpoint reopen; immutable attempts/outcomes/audit; stale lease rejection; lease expiry and bounded local retries; UNKNOWN external outcomes never reclaimed; safe worker error category; invalid/NaN result rejection; SQLite WAL backup and restore equality; foreign/future DB rejection; private permissions and symlink rejection; real subprocess exit after claim; mock five-stage scheduling ending at approval; lease bounds; four-photo evidence IDs, unknown/duplicate references, attempted observation rewrite, unsupported hypotheses and schema versions.

Initial test run rejected macOS temporary paths because `/var` is a symlink. The harness and demo now resolve their own newly created temporary directory before passing it to the strict storage API. Production symlink rejection was retained. No production path was involved.

Limits: generic store results currently require a versioned JSON envelope; domain evidence validation is separate and not yet wired to real stage handlers. Mock RENDERING is a scheduling fixture, not proof of PDF validity. No live inference, tokens, cost, MAX delivery, report visual QA, chemical-label validation, quality metrics or 12-minute canary measured. No whole-v6 regression result claimed; v6 source is unchanged. No historical customer data copied, no expert labels invented.

Future evaluation corpus must record authorization, source hash, crop, scenario (disease/pest/nutrition/herbicide/abiotic/ambiguous/poor-image/missing-context), expert-label status and baseline output digest. Empty/unreviewed labels remain unreviewed. Compare supported observations, hallucinations, differential quality, uncertainty, actionability, dangerous recommendations, references, PDF clarity, elapsed time, tokens/cost and failures at case level. Record Qwen regressions explicitly. Paid probes require separate authorization and privacy clearance.

## Milestone 2 (current)

Test command: `/Users/Ouroboros/AUTOMATIZATION/.venv/bin/python -m unittest discover -s tests/v7 -v`. Python 3.12.14, httpx 0.28.1, Pillow 12.3.0. **51 tests pass**; M1 tests retained/adapted where stronger accounting boundaries intentionally reject its generic mock completion. Lint: `uv tool run --from ruff ruff check agroscan_v7 tests/v7 --select F`. Compile: same Python with `-m compileall -q agroscan_v7`.

New tests cover all three crops, four real decoded synthetic image files, mocked Chat Completions envelope and multimodal request, strict JSON/schema/usage/identity handling, evidence certainty/references/actions, injection-shaped text/output, image MIME/size/pixel/duplicate/EXIF checks, financial HOLD/expiry/scope/global/daily/concurrency, UNKNOWN/DISCREPANCY, reservation concurrency, dispatch duplicate protection, actual subprocess death after dispatch intent, in-flight lease expiry and stale completion, atomic settlement/checkpoint rollback, immutable source, v1 migration and restart/backup of both success and UNKNOWN state. The e2e test also patches socket connection attempts to fail.

Demo: `python -m agroscan_v7` (with pinned dependencies) reports version 7.0.0.dev2, case state RENDERING, two mocked calls, zero network calls, live_hold=true, reported_micro=4800, reserved_micro=unknown_micro=0, reconciled_micro=null. Those 4,800 micro-USD are calculations from mocked usage (1000 input + 200 output tokens per stage), **not actual expense**. Estimates depend on prompt byte lengths; they are not measured model tokenization. The old M1 demo stopped before inference; this new demo replaces it.

No paid API probe, real-provider latency/cost, end-to-end owner-canary, customer traffic, treatment quality, PDF or delivery performance has been measured. Synthetic drawings/answers test mechanics; they do not validate recognition accuracy or establish expert ground truth. Deeper reasoning modes are intentionally untested and disabled. Schema/reference checks cannot guarantee biological truth or complete prompt-injection resistance.

## Milestone 3 (current)

**74 tests PASS** on Python 3.12.14, final observed run 5.207 seconds. Same unittest command above; dependencies now pinned in requirements-v7.txt include WeasyPrint 69.0, pypdf 6.16.2, FastAPI 0.141.1, Uvicorn 0.52.4. Ruff F checks and compileall pass. A harmless TestClient deprecation warning remains. Reproducible full demo now finishes three SENT cases, three fake receipts, six mocked inference responses, restored DB verification and live_hold=true. No real cost, API call or message.

Twenty-three new tests cover access/authentication/quotas, MAX-shaped synthetic fixture replay and atomic intake, malformed input, PDF deterministic extracted structure/four embedded photos/one page/resource denial/overflow, render errors and crash recovery, rejected revision, approval race, outbox delivery HOLD, lost acknowledgment/crash/late fences, proof-only reconciliation, separate inference HOLD, lock contention, Dashboard roles/audit/safe rendering, default-disabled probe and preserved provider UNKNOWN. Existing subprocess/paid-dispatch tests are retained; new render/delivery crashes use injected SystemExit and reopened stores with a controlled clock, not machine power-loss tests. All-crop e2e forbids socket connections.

Three final sample PDFs were rendered through pdftoppm and visually inspected; no clipping or missing photos, readable Russian text. Browser checks verified local status, evidence, images and costs. Embedded PDF viewer was blank in the in-app browser; a direct fetched-PDF blob link provides fallback. These are synthetic illustrations, not plant-image recognition or expert accuracy evaluation. Details and sample links: MILESTONE_3.md.

## Milestone 4 (current)

89 tests pass (observed 5.930s); lint/compile pass. M3's 74-test baseline was run before edits. Added 15 tests for one-shot probe financial/visual gates, reasoning usage, documented output slack, read-only billing comparison, storage failure and held-restore publication, nine-scenario evaluation/reproducibility and invalid baselines. Probe tests replace HTTPTransport with MockTransport and prohibit socket connections. No paid request or real MAX delivery.

Fresh three-crop mock demo still reaches SENT and verified restore. Evaluation exports 9/9 software contract passes, 0 expert labels and null agronomic accuracy. EVALUATION_SAMPLE.json includes full qualitative review slots. No authorized historical/v6 comparison data was available. Details: MILESTONE_4.md and AGRONOMIC_EVALUATION.md.

## Milestone 5 (current)

89 baseline tests passed; current suite 99 tests pass (observed 5.784s), lint/compile pass. Ten added checks harden exact preflight export, immutable one-shot authority/attempt/outcomes, concurrency, v2 scope/budget denial, missing credentials, sanitized metadata, missing-usage identity, malformed result vs usage, read-only probe billing and secret-echo protection. Tests explicitly mock the probe transport and forbid sockets. Full three-crop mock demo still reaches SENT and backup restoration. Exact visual calibration JPEG inspected; no real plant or client input used. All real-provider and external-invoice evidence levels remain untested/unverified. MILESTONE_5.md records the owner's keyless-work instruction and the authorization gate.
