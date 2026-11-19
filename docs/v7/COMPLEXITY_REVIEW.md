# Complexity review — measured architecture, not a code-size score

Baseline v6: `1464c6c41cf5f3d59a03164ae2320263962eba87` (verified source release from M1). M4 starts at `d08e505`. Inventory reads tracked Python source only and never imports v6 modules or opens runtime data. Reproduce: `python -m agroscan_v7.complexity --output docs/v7/COMPLEXITY_METRICS.json`. Full counts and import edges: [machine inventory](COMPLEXITY_METRICS.json).

## v7 Python inventory

| Subsystem | Files | Physical lines |
|---|---:|---:|
| Durable core, access, accounting | 4 | 1085 |
| Inference and contracts | 4 | 898 |
| Report and MAX delivery | 3 | 571 |
| Operator console | 3 | 344 |
| Maintenance and paid-probe preparation | 2 | 491 |
| Offline tooling and legacy helper | 7 | 648 |
| Total | 23 | 4037 |

Physical lines include comments/docstrings and formatting; not a maintainability score. Nonblank counts are in JSON. Static Dashboard HTML, two prompt text files, crop context/evaluation JSON and reused two WOFF fonts are outside the Python line totals. No templates/framework frontend were added. M4 tools increase code while making evaluation and operations reproducible.

## v6 source inventory by top-level subsystem

| Subsystem | Python files | Physical lines |
|---|---:|---:|
| agronomy | 8 | 545 |
| dashboard | 13 | 5951 |
| deploy | 9 | 1872 |
| evals | 15 | 2633 |
| experiments | 2 | 139 |
| extraction | 1 | 460 |
| fixtures | 1 | 241 |
| i18n | 3 | 344 |
| llm_execution | 15 | 4298 |
| reasoning | 2 | 925 |
| root_modules | 68 | 26275 |
| screening | 3 | 296 |
| scripts | 5 | 1630 |
| server_boundary | 49 | 15602 |
| template | 7 | 2223 |
| tests | 158 | 41433 |
| v6 | 9 | 615 |
| Total | 368 | 105482 |

The v6 total includes tests, experiments, scripts and evaluation, unlike the runtime-oriented v7 package inventory. Root modules also mix runtime and operational utilities. A ratio between totals would be misleading. v6 implements voice, weather/geography, multiple provider routes and reviewed legacy compatibility that v7 has not replaced; smaller scope explains much of the difference. Existing v6 reliability mechanisms are retained as design lessons, not dismissed for their size.

## Dependencies and processes

v7 pins **6 direct runtime packages**: httpx (HTTP boundary), Pillow (decoding), WeasyPrint (PDF layout), pypdf (publication checks), FastAPI (authenticated API), Uvicorn (ASGI host). No new dependency in M4. Native Pango/fonts and transitive packages still matter. Legacy root requirements pin **50 distributions**, mixing direct/transitive dependencies; server profiles add others (Server A adds pypdf). Audio/ML/native provider SDKs are unnecessary for the current v7 photo/text slice. Do not confuse six direct pins with six installed distributions.

v7 local operator is **one OS process**, with web event loop plus one worker thread, and one canonical SQLite database. The fake remote has a separate SQLite file to model independent provider state; the paid diagnostic uses a separate one-shot ledger, only when explicitly invoked. Neither is an additional daemon. No Redis/Celery/vector DB/Server B. No v7 systemd unit installed. The earlier v6 inventory observed A bot + Dashboard and B base + Anthropic service active, plus ancillary egress/notification units; it is historical metadata, not a fresh M4 runtime audit. 8 service manifests exist in the source; file count is not the number of running services.

## State and coupling

**19 SQLite tables**: cases/jobs/attempts/outcomes/audit (5); budget_authority/provider_calls/call_settlements (3); controls/grants/admissions/ingress/reports/decisions/outbox/delivery_attempts/delivery_outcomes/admin_audit/worker_status (11). Schema remains 3. v6 distributes authority across ingress/access, stage cost ledgers, B jobs and filesystem artifacts; no trustworthy single total of its deployed tables is claimed without opening production databases.

Five scheduled pipeline stages lead to approval/delivery. Cases expose normal progress plus BLOCKED/FAILED/REJECTED and explicit provider/delivery uncertainty. Jobs have READY/RUNNING/DONE/FAILED/UNKNOWN; outbox has READY/SENDING/SENT/UNKNOWN. States describe different entities, not three competing job schedulers. Immutable starts/outcomes and fencing are deliberate complexity needed for crash ambiguity. No generic workflow engine added.

AST inventory finds **72 distinct relative module import edges**, including function-local imports. Store/budget/lifecycle are the strongest coupling: shared transaction ownership is intentional; local imports avoid initialization cycles but private `_leased`, `_complete`, `_audit` APIs deserve care. Pipeline and report revalidate at publication boundaries to prevent injected/mutated results. That repeated validation is a safety boundary, not accidental duplication. Operations calls maintenance capacity only at execution to avoid eager import cycles. No v6 runtime imports found in v7.

**External integrations:** two intended (Qwen and MAX), zero enabled in normal runtime. The explicitly gated probe is the only potential live HTTP path and was not executed. Weather/maps/reference services are not hidden new integrations. Test fixtures do not establish real-provider idempotency.

## Concrete simplifications and hardening

- Shared integer token-cost function replaces duplicate pipeline/probe arithmetic; tests cover reasoning subcounts, output slack and rounding through accounting. No strategy class or billing framework added.
- Existing SQLite online backup is reused by one maintenance CLI for backup/held restoration instead of another artifact store. Read-only billing comparison preserves original ledger semantics; no speculative mutable reconciliation table.
- Existing Pipeline and domain validators power evaluation; no parallel evaluator state machine or provider SDK. Mock and recorded results are explicitly distinguished.
- Corrected underreported discrepancy exposure and reserved documented output slack. These slightly increase explicit policy, but remove ambiguous financial behavior.
- Fixed worker error handling when heartbeat storage itself fails; disk-low preflight stops new worker claims. Held restore is staged before final publication.
- Kept small generic worker helper and v1 reasoning validator because legacy regression fixtures still exercise them; neither is on the normal runtime path. They are compatibility/test surfaces, not proven dead code. No broad deletion justified.

## Manual operations and change effort

Normal offline workflow needs issue/activate access once, review/approve each report, and deliberate hold release; exceptions need safe local retry, revoke/reissue, positive delivery receipt reconciliation or escalation of financial UNKNOWN. Health/backup/restore and charge comparison now have commands, no direct SQL editing. Live invoice resolution and authority renewal remain unsupported rather than disguised as routine manual row edits. Initial credentials/setup and future deployment remain OS-admin tasks.

| Change | Expected touched boundaries / relative effort |
|---|---|
| Prompt wording | Versioned prompt + fixture expectations; low effort, semantic review still required |
| New crop | Context, intake allowlist, renderer label, evaluation fixtures; moderate (currently repeated crop enums) |
| Report typography | Renderer + one-page structural/visual tests; low/moderate |
| New action | Contract allowlist + prompt + renderer projection + safety review; moderate |
| Live provider/MAX | Authorization, transport, usage/receipt validation, bounded retries and new external tests; high |
| Financial resolution | Authenticated external evidence and authority lifecycle, append-only audit and ambiguity review; high |
| Storage scaling | Measurement first; migrating inline images changes backup atomicity and failure recovery; high |

These are engineering estimates, not promised person-days. Main risks are trust boundaries and missing real-world validation, not module count. Defer crop-registry abstraction until a fourth crop requires it; defer files/object storage until measured DB growth requires it. Keep v6.6 independent until authorized live tests, agronomic review and restore drills pass.
