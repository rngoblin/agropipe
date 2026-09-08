# Testing and reliability audit

## Current testing model

The repository has meaningful regression knowledge encoded in standalone executable scripts, but not a test system. There is no pytest/unittest discovery suite, CI workflow, coverage report, mandatory pre-deploy command or hermetic test data policy shared by all checks.

Many `CHECK_*.py` files are strong domain assets. They should be wrapped and orchestrated, not rewritten blindly.

## Existing checks

| Check | Scope | Style / isolation | Reliability value | Gap |
|---|---|---|---|---|
| `CHECK_bot_draft.py` | Draft intake, callbacks, MAX fake, retry/error scenarios | Large custom script; uses TestClient/temp substitution | High coverage of historical incidents | 1167-line monolith; no standard runner/coverage; past comments record a real isolation failure |
| `CHECK_dashboard.py` | Routes, safety, load-like case counts, health views | TestClient + temp dirs/source assertions | Good UI/read-model regression | Custom runner; may write thumbnail cache/temp data |
| `CHECK_outbound.py` | Whitelist/redaction, PII heuristics, photo checks, deliberate mutation | Mixes real cases and synthetic dirs; writes tokens/markers | Strong privacy regression | Not hermetic; can mutate real ignored `cases/`; not a runtime send gate |
| `CHECK_photo_exif.py` | Verifies no EXIF in current case images | Read-only scan | Important privacy check | Manual only; does not run inside outbound boundary |
| `CHECK_CROPCALC.py` | Yield/vegetation semantic consistency | Fixture CLI | Important domain check | Only two cropcalc fixtures; no EXIF-date mismatch fixture |
| `extraction/CHECK_EXTRACTION.py` | Extraction semantics, vocabulary, references, flags | CLI over JSON | Strong domain rules | Not structural schema; malformed input may crash; no property/fuzz tests |
| `reasoning/CHECK_REASONING.py` | Probabilities, provenance, refs, numerical transfer, safety language | CLI over multiple JSON files | Strong domain rules | No structural schema; rule/text mismatch; missing matrix combinations |
| `screening/CHECK_SCREENING.py` | Screening guardrails | CLI | Basic boundary | Incomplete nested/type validation |
| `i18n/CHECK_EN.py` | Translation consistency, units/text leakage | CLI | Protects English artifact | Manual; limited language set |
| `screening/CHECK_EN_SCREENING.py` | Screening translation | CLI | Useful | Manual |
| `template/CHECK_artifacts.py` | Render outputs/text/page artifacts and mutation checks | CLI; Poppler; controlled writes/restores | High-value PDF regression | Side effects and environment/native-tool dependence |
| `template/CHECK_executor.py` | Constant executor behavior in PDFs | CLI + Poppler | Narrow regression | Custom |
| `experiments/visual-v2/CHECK_fixtures.py` | Visual v1/v2 fixture rendering/schema | Historical experiment | Useful layout baseline | Not clearly part of production gate |
| `setup.sh` smoke render | Dependency and render sanity | Mutates `cases/_smoke` | Useful installation smoke | Not a full test; production tree write |

## Verification performed during this audit

Only read-only checks were run; `PYTHONDONTWRITEBYTECODE=1` was used for Python checks. Networked delivery, production writes and scripts known to mutate real `cases/` were not executed.

| Verification | Result |
|---|---|
| Parse all relevant Python files with `ast.parse` | PASS: 46 Python files syntactically valid |
| Extraction fixtures | PASS: `kukuruza_silos`, `kukuruza_zerno`, `nut_saratov` |
| Reasoning fixtures with score/extraction | PASS: same three datasets when available |
| Cropcalc fixtures | PASS: two available corn fixtures |
| Screening RU/EN fixtures | PASS |
| English reasoning fixture | PASS |
| `CHECK_photo_exif.py` against current cases | PASS for inspected photo directories |
| Pydantic validation of current `case.json` | PASS: all 10 present case files |
| Static import cycle scan | Found `backup_cases ↔ verify_backup` |
| Current local marker/artifact inventory | 10 complete analysis/build sets; 2 NEEDS_REVIEW; no inspected delivery success markers |

The fixture set has `reasoning_nut_saratov.json` and score/extraction data but no `cropcalc_nut_saratov.json`, so that scenario cannot test reasoning↔cropcalc transfer. This is a coverage gap, not a failed product result.

Not run:

- `CHECK_bot_draft.py`, `CHECK_dashboard.py`, `CHECK_outbound.py`, template artifact/executor checks and full renderer, because they create files/markers/cache or perform deliberate mutations;
- live MAX, Open-Meteo, SSH/rsync or first-time model download;
- systemd/launchd, reverse proxy, backup restore from actual remote destination;
- any load/concurrency/kill-at-crash-point scenario.

## Critical paths not sufficiently protected

### Ingress and deduplication

Missing:

- webhook authentication/signature tests;
- duplicate provider event IDs for text/audio/callback;
- acknowledgement behavior when log/disk/JSON/handler fails;
- slow download/provider-timeout behavior;
- malformed and oversized JSON request body limits;
- simultaneous events for same/different users across multiple processes.

### State and crash consistency

Missing:

- kill after each file write in draft assembly;
- truncated/corrupt `meta.json`, hashes, attempts, geo/weather/outcome files;
- two allocators creating a case ID;
- render/read while another writer publishes;
- approval invalidation after artifact change;
- formal impossible-state tests for marker combinations.

### LLM contracts

Missing:

- formal structural validation tests;
- saved raw input/output attempts;
- provider/model parity evals;
- refusal, truncation, extra keys, wrong scalar types, nullability and large-output tests;
- prompt snapshot/hash and backward-compatibility tests;
- multimodal ordering/missing-image/duplicate-image tests;
- deterministic acceptance thresholds for OpenAI migration.

### Domain calculations

Missing:

- dedicated unit tests for every `SCORE.py` factor/band/boundary;
- EXIF claimed/resolved date mismatch across weather, score, cropcalc and case;
- leap year/date order/timezone boundaries;
- partial weather, duplicate/missing days, archive/forecast overlap;
- climate norm zero/partial years and rate limits;
- property tests for yield units/ranges and pathological counts;
- versioned golden refbook expectations.

### Rendering and delivery

Missing:

- atomic two-document publication test;
- crash after full PDF but before list PDF;
- multiple current matching PDFs and approval-hash binding;
- invalid `TEMPLATE_VERSION` rejection;
- file upload succeeds/send fails/restart at every point;
- provider timeout with later message-status reconciliation;
- missing PDF/user ID eventually alerts/quarantines;
- post-SENT backup concurrency.

### Outbound / Server B / privacy

Missing:

- runtime EXIF stripping gate for arbitrary new photos;
- blocking face-review approval;
- pseudonym collision/concurrent token creation;
- package schema/version and max-size enforcement;
- sender/receiver auth, duplicate requests/results, tamper/checksum and replay;
- result linkage to exact prompt/input revision;
- deletion/retention verification.

### Backup and operations

Missing:

- live-tree mutation during tar/manifest;
- two concurrent `run_once()` calls;
- same-second snapshot names;
- disk-full/permission/read-error during each stage;
- actual remote corruption followed by restore verification;
- `rsync --delete` guard;
- scheduled restore drill and measured RPO/RTO;
- service hardening/config/startup health tests.

## Reliability behavior by component

| Component | Timeout | Retry/backoff | Fallback | Recovery | Assessment |
|---|---|---|---|---|---|
| MAX client | 30 s | Delivery bounded attempts; most dialogue calls none | None | markers + manual STUCK | Mixed; delivery thoughtful, ingress weak |
| Attachment readiness | shared client timeout | 2/4/8/16/32 s for specific 400 state | None | later user action/manual | Good bounded special case |
| Geocoder | 10 s | None | tries query variants; EXIF/attachment precedence | rerun | Degrades visibly, transient resilience weak |
| Weather | 20 s/request | None | forecast tail fills archive gaps | cached only when complete | Conservative data policy, weak transient resilience |
| Speech | No project timeout | None | None | manual rerun | Can hang/download/fail outside job state |
| ffmpeg | No timeout | None | conversion failure aborts assembly | partial rollback | Needs bound/cancellation |
| LLM | Not represented | Not represented | Not represented | human rerun | Not operationally measurable |
| Renderer | No timeout | internal layout adaptation | v1/v2 selection | manual rerun | Strong content guards, weak atomic publication |
| Backup SSH/rsync | 30/300 s | next run | multiple destinations | alerts after failure/staleness | Concurrency and remote-verify gaps |

## Minimal regression suite before major migration

### Gate 1 — fast, hermetic on every change

1. Parse/lint/import all modules with imports isolated from real config/state.
2. Pydantic/JSON Schema validate every artifact fixture.
3. Run all existing extraction/reasoning/screening/i18n/domain semantic checks.
4. Unit-test SCORE, dates, geo resolution, yield/vegetation boundaries.
5. Snapshot-test provider-neutral prompt bundles and schema versions.
6. Render sanitized fixtures; assert page limits and extract key text.
7. Verify source tree and real `cases/` are untouched.

### Gate 2 — integration in disposable filesystem

1. Fake MAX sends duplicate/ordered/out-of-order text, photo, voice and callbacks.
2. Drive draft→case→mocked analysis artifacts→build→render→approval→mock delivery.
3. Inject failures at each write/network boundary and assert valid recovery state.
4. Run two workers/processes against same fixture to prove chosen concurrency policy.
5. Run concurrent backup during case mutation; restore and verify published revision.
6. Build outbound bundle from adversarial PII/EXIF/images and assert fail-closed behavior.

### Gate 3 — provider evaluation

1. Sanitized gold cases with expected structural/domain invariants and expert review labels.
2. Run each supported provider/model through the same request envelope.
3. Compare schema pass rate, semantic-rule pass rate, evidence-reference accuracy, omission/hallucination rate, latency and cost.
4. Require manual review for sampled outputs and every critical disagreement.
5. Store immutable attempt metadata; no silent fallback.

### Gate 4 — staging operations

1. Real webhook verification and retry behavior behind staging proxy.
2. Real provider failure/timeout/rate-limit exercises.
3. Server A↔B replay/duplicate/tamper/network-partition tests.
4. Remote backup restore drill and measured RPO/RTO.
5. Dashboard authentication/access checks and log-redaction review.

## Recommended CI stages

```mermaid
flowchart LR
    A["Static + schemas"] --> B["Domain unit checks"]
    B --> C["Hermetic pipeline integration"]
    C --> D["Render golden artifacts"]
    D --> E["Privacy/security checks"]
    E --> F["Optional provider eval"]
    F --> G["Staging smoke + restore drill"]
```

CI should fail if tests write outside a generated temporary root. A guard should snapshot `git status` and the real `cases/` metadata before/after the suite, directly addressing the historical accidental deletion described in test comments.

## Definition of baseline reliability readiness

Before large migration work, minimum evidence should be:

- one command runs all checks from a clean clone;
- all stateful tests use a disposable root enforced at API boundary;
- critical artifact types have structural schemas;
- ingress and delivery have replay/idempotency tests;
- EXIF/date mismatch regression passes across the full pipeline;
- render publication and approval are revision-bound;
- concurrent backup/worker tests pass;
- a sanitized gold evaluation compares current manual baseline with the target OpenAI path;
- remote restore succeeds in an automated or scheduled drill;
- CI artifacts show results, coverage and exact dependency/model/prompt versions.
