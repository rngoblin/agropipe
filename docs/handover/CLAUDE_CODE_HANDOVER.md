# AGROSCAN — Claude Code handover (R10-H1)

> You are continuing an existing engineering project, not starting a new one.
>
> Execute only the explicitly authorized task. Do not improvise, expand scope, redesign accepted architecture, refactor unrelated code, or iterate without a demonstrated failure.
>
> Inspect existing implementations before proposing new components.
>
> Prefer the smallest sufficient change.
>
> Do not modify Git history, delete files, deploy, or call paid services without explicit authorization.
>
> One task, one implementation, necessary verification, then STOP.

## Назначение и архитектурный контекст

Это продолжение AGROSCAN, а не разрешение автоматически начинать следующий пакет. Общий pipeline: MAX bot → SQLite intake/photos → EXTRACTION → geo/weather/CROPCALC/SCORE → REASONING → case/PDF → human approval → MAX delivery. Перед любыми изменениями Claude обязан заново сверить это handover с фактическим repository state.

R10-A — принятый архитектурный baseline для проектирования: разделить CropIdentity, DiagnosticProfile, CalculationCapability и ProductRegistry; использовать локальные reviewed knowledge records и deterministic resolver. Не добавлять RAG, новую базу данных или новый LLM stage. R10-A READY означает готовность архитектуры к отдельному согласованию R10-B, а не разрешение реализации или production.

## Git snapshot на 2026-10-13

- Branch: `r09-diagnostic-safety`
- HEAD: `75346770e70ac3a723cc9a3f98e6991cf5afa0c8`
- Upstream: отсутствует
- Worktree: 31 modified, 0 staged, 42 untracked, 0 deleted файлов
- Merge/rebase/cherry-pick/revert markers: не найдены
- Remote freshness: UNKNOWN; fetch не выполнялся

Незакоммиченные результаты включают `diagnostic_policy.py`, `diagnostic_evidence.py`, `diagnostic_presentation.py`, изменения EXTRACTION/REASONING/SCORE и PDF consumer files, R09/R09.1 отчёты и тесты, R09 fixtures, R10-A архитектурный отчёт, `AGROSCAN_ARCHITECTURE_AUDIT.md`, а также R08 decision/audit documents. До согласованного snapshot/review не переписывать или очищать их. Отчёт текущего состояния содержит классификацию и ссылки: `docs/handover/AGROSCAN_CURRENT_STATE.md`.

Локально `codex/r08-ronly-successor` стоит на том же HEAD и имеет локальный tracking ref; это не доказывает свежесть сервера. У текущей ветки нет upstream, поэтому не предполагать, что `origin/main` или другая ветка является её базой.

## Навигация

| Область | Пути |
|---|---|
| Admission/evidence | `diagnostic_policy.py`, `diagnostic_evidence.py`, `reasoning/CHECK_REASONING.py`, `reasoning/SCORE.py`, `gaps.py`, `build_case.py` |
| Presentation | `diagnostic_presentation.py`, `version_rows.py`, `template/CHECK_lead_version.py`, `template/render.py`, `template/zakluchenie.html.j2` |
| Tests/fixtures | `tests/test_diagnostic_safety.py`, `tests/test_diagnostic_presentation.py`, `fixtures/r09/`, `fixtures/r09_1/`, `fixtures/eval/r09/` |
| Decisions | `docs/diagnostic/R09_DIAGNOSTIC_SAFETY_REPORT.md`, `docs/diagnostic/R09_1_PRESENTATION_CONSISTENCY_REPORT.md`, `docs/diagnostic/R10_A_KNOWLEDGE_ARCHITECTURE.md` |
| One-page prototypes | `build/one_page_prototype/`, `build/one_page_prototype_v3/` (ignored build artifacts; reports and evidence are inside) |
| Dashboard | `dashboard/`, `RUNBOOK.md`, `docs/dashboard_v2/`, `docs/dashboard_v3/` |
| Contracts | `artifact_contracts.py`, `docs/contracts/` |

Dashboard code exists and RUNBOOK documents isolated local checks. Service availability is UNKNOWN; owner said prior issue resolved. Do not restart it as part of this handover.

## Accepted constraints and package status

- **R09:** locally implemented, but overall safety acceptance remains HOLD. The report documents the semantic limits of free-text validation and historical cases. Do not describe regex checks as a complete safety guarantee.
- **R09.1:** local presentation consistency PASS. Its report records 1939 passed / 1 deselected, including 15 R09.1 tests. This is historical evidence; this handover did not rerun tests and does not claim production rollout.
- **R10-A:** architecture report only; READY for separately authorized R10-B, HOLD for treatment-ready and production. Do not redesign it.
- **R10-B:** Knowledge Foundation; design exists, implementation not started.
- **R10-C:** Winter Wheat; separate package, not started.
- **R10-D:** Protection Registry; separate package, not started; no verified local product/use dataset.
- **R11 / V4:** production one-page package not accepted; V1–V3 are local prototypes only.
- **R12:** SLA measurement package not confirmed implemented.

No supported local record currently confirms a registered product/use for the prototype case. Legacy `ai` strings, memory-based refbook entries, and commercial catalog data are not registration evidence. Do not invent product names, rates, timing, waiting periods, jurisdiction or current registration.

## Explicitly forbidden without separate owner authorization

No automatic package execution from reading this document. Do not alter Git history; fetch/pull/push/merge/rebase/reset/clean/stash/checkout/switch/commit; delete, move, archive or rename files; change code/config/cases/prototypes/existing reports; call network, production, LLM/API or paid services; deploy; or run a full pytest suite under this R10-H1 audit. Any later task must specify its own scope and checks.

## Backlog order

1. **R10-H2 cleanup & Git sync — only after approval.** Review ownership and disposition of all local changes and candidates, establish a recoverable snapshot, resolve target branch/upstream, then propose a reviewed sync. No cleanup or sync is authorized by this handover.
2. **R10-H3 report V4 — separate approval.** Produce a scoped implementation plan/review package only after H2 clarifies baseline; do not imply it is production-ready.
3. **R10-B Knowledge Foundation — separate package and explicit authorization.** Implement only accepted local contracts/loader/resolver from R10-A.

R10-C, R10-D, R11 production integration and R12 remain separate packages with their own prerequisites, review and approval. Do not combine them with H2, H3 or B.

## Cleanup candidates and owner decision

| Path/group | Class | Current disposition | Owner decision needed |
|---|---|---|---|
| `build/one_page_prototype/` (V1/V2 and `_work*`, 24M) | ARCHIVE | Preserve now; ignored by Git; referenced by R10-A and own reports | Whether to retain as active comparison or archive after V4 acceptance |
| `build/one_page_prototype_v3/` (including `_work/`, 14M) | KEEP | Preserve current prototype, report, inventory and audit trace | None for this handover |
| `docs/diagnostic/R09*`, `R10_A*` (176K) | KEEP | Preserve as decision/baseline evidence | None for this handover |
| `fixtures/r09/`, `fixtures/r09_1/`, `fixtures/eval/r09/` (56K) | KEEP | Preserve regression evidence | None for this handover |
| Untracked `docs/openai_migration/*R08*` and related audit reports | UNKNOWN | Preserve; full dependency/ownership graph not established | Identify owner and whether part of unfinished R08 work |

Audit classification: KEEP 3 groups, ARCHIVE 1, DELETE_CANDIDATE 0, UNKNOWN 1. No deletion was justified. `ARCHIVE` is a proposal only; it is not an instruction to move files. Size and tracked status details are in `AGROSCAN_CURRENT_STATE.md`.

## Proposed branch and remote sync with checkpoints

This sequence is a proposal, not authorization to run commands:

1. Owner reviews the full baseline status and explicitly identifies which local changes belong to this work.
2. With separate approval, preserve every modified/untracked path in a verified external snapshot and record hashes. Do not rely on stash alone.
3. With separate network approval, fetch only the necessary refs; determine the intended target/upstream because this branch has none. Compare merge-base and commit graph before selecting merge or rebase.
4. Owner approves target branch and method. Perform sync in an isolated copy/branch with the snapshot retained; never use reset/clean to force alignment.
5. Compare the resulting worktree against the snapshot, run only package-authorized checks, and stop for owner review before any commit/push.

No sync step was executed in R10-H1.

## V4 specification and future acceptance

V4 must be exactly one A4 page with exactly four case photographs directly below its title. Show a calibrated diagnostic status and uncertainty under R09/R09.1, core observations, and three priority actions. Do not show a client-facing “Основания” section. Include “Препараты и схема защиты” with a truthful state: no treatment recommendation, insufficient evidence, or no verified options. When evidence is absent, show the approved no-confirmation message; do not display an empty product table. A potential option requires a verified source, registration jurisdiction, check date, and applicability conditions, and must never read as a treatment order.

Never invent diagnosis, brand, active ingredient, rate, application timing, registration, or waiting period. Do not treat commercial catalogues or legacy model text as proof. Keep material limitations readable and do not duplicate missing photos. Future review must extract and inspect actual PDF text; verify A4/one-page geometry, four image placement, no unsupported recommendation, and a legible PNG preview. This section is a specification only; no renderer, prompt, contract or artifact was changed.

## R10-B entry conditions and stop points

Begin R10-B only after: (1) owner explicitly authorizes that package; (2) the Git baseline is clean, reviewed and recoverable; (3) the accepted R10-A report is checked against the current repository; (4) scope remains local knowledge contracts/loader/resolver, without redesigning R10-A or changing existing transport, REASONING and Case. Stop on missing source/reviewer evidence, contract conflict, unexpected legacy breakage, or any need for network/paid services outside the approved task. Report evidence and the exact blocker; do not silently advance to C, D, R11 or R12.

For every future package: one authorized task, inspect before editing, smallest sufficient implementation, only necessary verification, summarize risks and changed paths, then STOP for owner review.
