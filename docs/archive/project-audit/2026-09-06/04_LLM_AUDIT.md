# Аудит LLM и provider coupling

## Главный вывод

В репозитории нет runtime-интеграции ни с OpenAI, ни с Anthropic. Нет импортов соответствующих SDK, API endpoints, API keys, provider response objects, content blocks, tool calls, token accounting, retry/timeout/fallback или model router. `requirements.txt` также не содержит LLM clients.

LLM-функциональность реализована как **human-in-the-loop операционная процедура**: внешний интерактивный assistant читает prompt-файл и case-артефакты, после чего человек/assistant записывает JSON. Это означает:

- domain contracts в основном переносимы между провайдерами;
- текущий способ выполнения связан с Claude Code на уровне процесса;
- миграция на OpenAI требует построить новый execution layer, а не заменить существующий client.

## Классификация

| Class | Meaning in this audit |
|---|---|
| `OPENAI_SPECIFIC` | Использует OpenAI API/model/message/tool/response semantics |
| `ANTHROPIC_SPECIFIC` | Использует Anthropic/Claude API либо Claude-only operator semantics |
| `PROVIDER_AGNOSTIC` | Контракт не зависит от transport/API конкретного LLM |
| `MIXED` | Содержит provider-neutral domain contract и provider-specific execution guidance |
| `UNCLEAR` | Недостаточно доказательств о фактическом исполнении |

## Integration point inventory

| File / location | Function/class | Provider / model | Purpose | Input | Output/schema | Prompt/tools | Retry / timeout / fallback | Coupling | Migration difficulty |
|---|---|---|---|---|---|---|---|---|---|
| `extraction/EXTRACTION_2.0.md` | Нет runtime function; manual pass | Actual provider/model `UNKNOWN` | Multimodal factual extraction from field evidence | Photos, `intake.md`, transcript | `extraction.json`; prose-defined nested JSON, no JSON Schema/Pydantic | Prompt file; no tool-calling protocol | Human rerun only; none in code | `PROVIDER_AGNOSTIC` contract | Medium: prompt portable, execution/validation/provenance absent |
| `reasoning/REASONING_2.0.md` | Нет runtime function; manual pass | Actual provider/model `UNKNOWN` | Interpret extraction and deterministic calculations; recommendations | extraction, score, geo, cropcalc/weather/refbooks; no image re-analysis per process | `reasoning.json`; prose-defined JSON | Prompt file; no tools | Human rerun only | `PROVIDER_AGNOSTIC` contract | Medium |
| `screening/SCREENING_1.0.md` | Manual optional pass | `UNKNOWN` | Quick initial screening | Case evidence | `screening.json`, text contract | Prompt file | None in code | `PROVIDER_AGNOSTIC` | Medium |
| `i18n/TRANSLATE_2.0.md` | Manual translation pass | `UNKNOWN` | Translate reasoning artifact while preserving structure | Russian reasoning JSON + glossary | English reasoning JSON; validated ad-hoc | Prompt + glossary; no tools | None in code | `PROVIDER_AGNOSTIC` | Medium |
| `screening/TRANSLATE_SCREENING.md` | Manual translation pass | `UNKNOWN` | Translate screening artifact | Screening JSON | English screening JSON | Prompt; no tools | None | `PROVIDER_AGNOSTIC` | Low/Medium |
| `CLAUDE.md:75-85` | Operator instructions | Claude Code; Sonnet for runs, Opus for development | Defines how external assistant should manage sessions and execute runbook | Repository/session context | Files changed by assistant | Claude-specific `/clear`, `/compact`, model names | Human-managed | `ANTHROPIC_SPECIFIC` process coupling | Low to rewrite instructions; high to preserve operational behavior automatically |
| `RUNBOOK.md` LLM stages and timing | Human procedure | Refers to Claude Code; actual run model not logged | Orchestrates manual stages | CLI and case paths | Case artifacts | Copy/apply prompts manually | Manual failure recovery | `MIXED` | Medium/High |
| `extraction/CHECK_EXTRACTION.py` | CLI / checker functions | None | Validate selected extraction invariants | Arbitrary parsed JSON | stdout/exit code | None | None | `PROVIDER_AGNOSTIC` | Low to reuse, medium to replace with formal schema |
| `reasoning/CHECK_REASONING.py:86 check` | Function/CLI | None | Guardrails and cross-artifact consistency | reasoning, score, extraction, cropcalc | list of problems/exit code | None | None | `PROVIDER_AGNOSTIC` | Low to reuse |
| `screening/CHECK_SCREENING.py` | Function/CLI | None | Screening guardrails | screening JSON | exit code | None | None | `PROVIDER_AGNOSTIC` | Low |
| `i18n/CHECK_EN.py`, `CHECK_EN_SCREENING.py` | CLI checks | None | Validate translated output | source + translated JSON/HTML | exit code | None | None | `PROVIDER_AGNOSTIC` | Low |
| `PROJECT_CONTEXT.md` | Documentation only | Discusses both OpenAI and Anthropic | Architecture/migration narrative | Repository facts | Markdown | N/A | N/A | `MIXED`, non-runtime | None for code; doc needs corrections |

There are **zero** `OPENAI_SPECIFIC` runtime integration points and zero Anthropic SDK runtime integration points.

## Direct and indirect coupling checks

| Coupling type requested | Finding | Classification |
|---|---|---|
| Provider-specific message formats | None in LLM path. MAX messages are messenger-domain payloads, not LLM messages. | Absent |
| Anthropic content blocks | None | Absent |
| OpenAI response objects | None | Absent |
| Tool call formats | None | Absent |
| Model names inside domain logic | None. `transcribe.py:18 MODEL="medium"` is faster-whisper, not an LLM provider model. | Absent |
| Model names in process docs | Sonnet/Opus in `CLAUDE.md:84-85` | `ANTHROPIC_SPECIFIC` |
| Provider-specific parsing | None | Absent |
| Provider exception handling | None | Absent |
| Token accounting/cost limits | None | Missing |
| Multimodal payload format | No programmatic payload; human exposes photos to interactive assistant | `UNCLEAR` operationally |
| Retry logic | No LLM retry in code | Missing |
| Prompt branching by provider | None | Absent |
| Structured outputs | Exact JSON demanded in prose; no provider-native JSON mode/schema | `PROVIDER_AGNOSTIC`, weak enforcement |
| System/user/developer role assembly | Not represented | Missing |
| Context-window management | Claude Code `/clear`/`/compact` guidance only; no deterministic context packer | `ANTHROPIC_SPECIFIC` process |
| Safety/content policy handling | Not represented | Missing |

## Prompt architecture

### Extraction

The extraction prompt is a large domain specification rather than a minimal model request. It defines evidence discipline, source markers, observation IDs, frames and many closed vocabularies. Strength: it separates observation from reasoning and makes provenance visible. Weakness: contract, policy, examples and operational instructions are combined in Markdown, so they cannot be independently versioned/validated.

Required production envelope currently missing:

- `prompt_id` and immutable prompt hash;
- provider/model/version and model parameters;
- ordered image manifest with content hashes/MIME/size;
- normalized text inputs and source IDs;
- schema version validated before persistence;
- request/response ID, timestamps, attempt, latency and token use;
- refusal/truncation/malformed-output states.

### Reasoning

The second prompt correctly delegates confidence scoring and numerical calculations to code. `CHECK_REASONING` enforces probability sums, evidence references, source vocabulary and transfer of cropcalc results. But the model receives a collection of loose files, and the repository does not construct or hash the exact input bundle. Reproduction of a historical answer is therefore not possible from execution metadata.

### Translation and screening

These are additional manual LLM paths with the same missing execution controls. They should use the same executor abstraction and artifact envelope, not become separate provider adapters.

## Schema / structured-output audit

| Artifact | Current contract | Validation strength | Gap for LLM automation |
|---|---|---|---|
| `extraction.json` | Markdown example/rules | Ad-hoc semantic checks; incomplete recursive type/required/extra validation | Define versioned model/JSON Schema and provider-native strict structured output |
| `reasoning.json` | Markdown example/rules | Rich semantic checks but not a structural schema; some direct indexing | Same; keep semantic checker after structural validation |
| `screening.json` | Markdown rules | Partial top-level and vocabulary checks | Formal schema |
| Translated JSON | Must preserve shape | Cross-file ad-hoc checks | Formal localized schema + source linkage |
| `case.json` | Pydantic `Case` | Strong, `extra="forbid"`, validated at build and render | Good boundary; add explicit schema/version migration policy |

The current checkers should not be discarded: JSON Schema/Pydantic covers shape and types, while current code captures domain invariants. They are complementary.

## Error handling and observability

No LLM attempt is represented as a job. Consequently the system cannot distinguish:

- model timeout vs. human delay;
- refusal vs. malformed JSON;
- retry of the same request vs. a changed input;
- provider outage vs. prompt regression;
- truncated context vs. domain uncertainty;
- model-generated output vs. manual correction.

There is no audit log tying `extraction.json`/`reasoning.json` to provider, model, prompt version or input hash. The `schema` field inside outputs is insufficient because it is model/operator-written and not backed by request metadata.

## Provider portability versus OpenAI readiness

These are intentionally separate:

### Provider portability: 7/10

Positive:

- prompts and outputs use ordinary text/JSON;
- deterministic computation is kept out of the model;
- validators do not import provider types;
- no provider-native tool schema is embedded in domain code.

Negative:

- operator procedure names Claude Code/Sonnet/Opus;
- exact multimodal/session behavior is not specified independent of that tool;
- no adapter contract exists to prove equivalent behavior across providers.

### OpenAI migration readiness: 4/10

The domain prompt material can be adapted, but production readiness requires net-new components:

1. canonical `LLMRequest`/`LLMResult` models;
2. prompt registry and immutable versions;
3. provider-neutral executor interface;
4. OpenAI adapter with strict structured output and multimodal upload/reference strategy;
5. optional Anthropic adapter for parity/rollback;
6. timeout, bounded retries with jitter, circuit-breaker/queue semantics;
7. request provenance, usage/cost/log redaction;
8. eval dataset and acceptance thresholds;
9. explicit human-review states for low confidence/refusal/schema failure;
10. artifact persistence and idempotency keys.

## Recommended target boundary (not implementation)

```mermaid
flowchart LR
    Job["Versioned AnalysisJob"] --> Pack["Deterministic input packer\ntext + ordered image hashes"]
    Pack --> Exec["Provider-neutral LLMExecutor"]
    Exec --> OA["OpenAI adapter"]
    Exec --> AN["Anthropic adapter"]
    OA --> Raw[("immutable attempt log")]
    AN --> Raw
    Raw --> Shape["Pydantic / JSON Schema"]
    Shape --> Domain["Existing semantic validators"]
    Domain --> Review{"Human review policy"}
    Review --> Artifact["Versioned extraction/reasoning artifact"]
```

The provider adapter must not contain agronomy logic. Domain prompts, schemas and semantic validation should remain provider-neutral. Selection/fallback must be policy/config, never branches inside `CROPCALC`, `SCORE`, `build_case` or renderer.

## Migration risks

| Risk | Why | Mitigation direction |
|---|---|---|
| Hidden quality dependence on current interactive session | No saved request envelopes/evals | Build gold set from sanitized fixtures and score semantic equivalence before cutover |
| Multimodal ordering changes | Frame IDs depend on photo ordering/association | Hash and explicitly order every image; include manifest in job |
| Native schema limitations differ by provider | Prompt currently assumes unconstrained nested JSON | Define lowest-common domain schema; adapter handles provider dialect |
| Retry changes answer | Model output nondeterministic and no attempt lineage | Immutable attempts; promote exactly one validated result |
| Fallback creates mixed provenance | Different providers may answer same job | Record provider/model per attempt and forbid silent fallback promotion |
| Token/context overflow | Prompts are large and inputs variable | Deterministic budget estimator, bounded image/text selection and explicit overflow state |

## Unknowns requiring owner confirmation

- Which provider/model was actually used for each historical case?
- Are manual edits made after model output and before validators?
- Is the extraction session truly isolated from reasoning context?
- What latency/cost/quality SLO is required?
- Is cross-border image/field-data transfer legally permitted, and to which regions/providers?
- Must OpenAI be primary, fallback or only an evaluation target?
