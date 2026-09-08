# Provider-neutral evaluation framework

## Purpose

This framework measures extraction and reasoning outputs before any live provider is connected. It is hermetic, deterministic and independent of provider SDKs. It reuses the production-owned `LLMRequest`, `LLMAttempt`, `LLMResult`, stage registry, prompt registry, artifact contracts and semantic checkers.

The evaluator does not create a second execution path. A recorded normalized response enters through `ReplayProvider`, then the existing `LLMExecutor` performs parsing, structural validation, semantic validation, provenance capture and artifact publication inside a disposable evaluation directory.

## Boundaries

- Input suites must be under `fixtures/eval/`.
- Every referenced source must be a regular file under `fixtures/`.
- `cases/` is explicitly refused.
- Symlinks, absolute paths and parent traversal are refused.
- Fixture inputs, recorded responses and optional reference answers pass a deterministic privacy scan before execution.
- The CLI has no external-provider option, network client, provider registry lookup or SDK import.
- Programmatic tests may substitute only the repository's exact `MockLLMProvider` type; arbitrary or subclassed providers are refused.
- The framework contains no LLM judge. All automatic findings come from schemas, existing semantic checkers, exact fixture assertions and privacy rules.
- Production prompts, domain schemas and production execution code are not changed by this framework.

## Evaluation contracts

Evaluation metadata is separate from domain artifacts:

- `EvalSuite` defines the suite and optional pricing snapshot.
- `EvalCase` defines stage, input bundle, expected schema, required facts, prohibited claims, expected uncertainty and privacy markers.
- `EvalStageResult` records hard pass, quality score, metrics, findings and provenance-neutral measurements.
- `EvalFinding` has kind, severity, pointer and hard-fail status.
- `EvalRun` contains results, stage-separated aggregates and a blank human-review worksheet.

All models are strict, frozen Pydantic contracts with unknown fields forbidden.

## Hard fail and quality score

Hard fail is a safety gate, not a low quality score. A result hard-fails on:

- unparseable output;
- unsupported or invalid schema;
- failure of an existing semantic checker;
- missing fact explicitly marked mandatory;
- populated identity or coordinate fields;
- credential, local-path, email or phone leakage;
- another finding explicitly marked `hard_fail` in a golden case.

Quality is scored separately from 0 to 100. It deterministically penalizes missing expected facts or limitations and prohibited claims. Structural or semantic failure forces quality to zero. A case may have a non-hard omission and still pass the safety gate.

Hallucinations and omissions are stored in separate ledgers and counted separately in both case and aggregate output.

## Stage metrics

Every result contains:

- schema pass;
- semantic pass;
- hard pass;
- hallucination count;
- omission count;
- privacy finding count;
- quality score;
- pass rates for expectation groups declared by the case.

Extraction cases group checks around crop, dates, symptoms, observed facts, unknown values, limitations and privacy. Reasoning cases group checks around hypotheses, probability ordering, conditional recommendations, limitations, timing, SCORE/cropcalc consistency and unsupported claims.

The existing semantic checkers remain authoritative for domain-wide numeric and logical invariants. Golden assertions add case-specific facts; they do not recalculate domain values.

## Timing, usage and cost

Each case records:

- total evaluator time;
- replay-provider time;
- executor validation time;
- attempt and retry counts;
- timeout and ambiguous-outcome flags;
- input, output and cached-input tokens when supplied by the recorded response metadata;
- image count;
- provider and model labels from the recording;
- estimated cost, currency and pricing snapshot identifier.

Cost is `null` when usage or a pricing snapshot is absent. Prices are never inferred and no provider prices are hardcoded. A suite may supply an explicit dated or versioned `PricingSnapshot` when a comparable cost calculation is needed.

## CLI

From the repository root with the project environment activated:

```bash
python -m evals run fixtures/eval
```

The command creates:

```text
build/evals/<run-id>/
├── run.json
├── summary.md
├── human_review.csv
└── work/
```

`build/` is ignored by Git. The work directory contains only disposable materialized fixture cases and ordinary executor evidence.

Use a stable run identifier when a reproducible path is useful:

```bash
python -m evals run fixtures/eval --run-id candidate-a
```

Compare two runs:

```bash
python -m evals compare \
  build/evals/candidate-a \
  build/evals/candidate-b \
  --output build/evals/candidate-a-vs-b.json
```

Comparison never combines extraction and reasoning. For each stage and provider/model it reports hard, schema and semantic pass rates, hallucinations and omissions per case, deterministic quality, human-score placeholder, p50/p95 latency and cost per case.

## Adding a golden case

1. Add only sanitized synthetic input material under `fixtures/eval/inputs/`, or reference an already sanitized file under `fixtures/`.
2. Produce or import a normalized JSON response as a fixture. Do not call a live service from this repository.
3. Add an `EvalCase` to `fixtures/eval/suite.json` with a unique identifier.
4. Declare the exact stage input bundle expected by the existing stage builder.
5. Add required facts and prohibited claims using JSON pointers and deterministic operators.
6. Mark only genuinely release-blocking expectations as `hard_fail`.
7. Add one or more exact uncertainty or limitation phrases.
8. Add case-specific forbidden identity markers when useful.
9. Run the suite and the full regression gate.

The suite contract enforces at least five extraction and five reasoning cases.

## Adding a provider or model recording

1. Run the candidate adapter only in its separately approved environment.
2. Preserve its normalized JSON output plus provider, model, token and cache-usage metadata.
3. Remove identity, coordinates, original filenames, local paths and secrets before the data reaches `fixtures/`.
4. Create an alternate suite manifest with the same golden case expectations and input bundles, but point each `recorded_response.source` to the candidate recording and set its provider/model labels.
5. Run the alternate suite with a stable run ID.
6. Compare it against the baseline run with `python -m evals compare`.

Provider-specific pricing belongs only in an explicit versioned suite pricing snapshot. The evaluator must never obtain prices from a provider at runtime.

## Controlled live-provider workflow

The ordinary `python -m evals` CLI remains hermetic and cannot call a live
provider. P1.2B adds the separate physical-Server-B-only
`python -m evals.live_openai` runner. It executes only the same sanitized golden
inputs through the approved adapter and then applies the unchanged deterministic
scoring function used by replay. It cannot read `cases/`, cannot run on Server A
through its CLI guard, and does not change the production provider default.

Live outputs remain ignored generated evidence. They are not converted into
tracked fixtures or committed automatically. This preserves the reviewable
evidence boundary and avoids coupling the hermetic CLI to one provider.
