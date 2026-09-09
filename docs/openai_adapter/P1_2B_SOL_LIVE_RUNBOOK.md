# P1.2B GPT-5.6 Sol controlled live evaluation

This runbook is only for the sanitized golden suite on physical Server B. It
does not route a production Server A job, read `cases/`, change the Server B
service default, or deliver an artifact.

## Fixed evaluation profile

- display name: GPT-5.6 Sol;
- exact API model ID: `gpt-5.6-sol`;
- API: Responses API;
- persistence: `store=false`;
- output: strict JSON Schema Structured Outputs;
- reasoning effort: `medium` for extraction and reasoning;
- temperature: omitted;
- max output tokens: `16000`;
- request timeout: `120` seconds;
- concurrency: `1`;
- SDK: `openai==3.8.0` from `requirements-server-b-openai.txt`.

The exact model ID, Responses support, Structured Outputs support, reasoning
efforts and current prices were verified on 2026-09-09 against the official
OpenAI model page:
`https://developers.openai.com/api/docs/models/gpt-5.6-sol`.

The versioned evaluation-only pricing snapshot is
`fixtures/eval/openai-gpt-5.6-sol-pricing.json`. Prices are never embedded in
the adapter.

## Sanitized vision fixtures

Live extraction uses only the dedicated images under
`fixtures/eval/photos/`. Every image is a deterministic synthetic evidence
card marked `NOT CLIENT DATA`, encoded as JPEG without EXIF. Grain and silage
have distinct sets because their maturity observations are mutually
exclusive. The generator is
`fixtures/eval/generate_synthetic_photos.py`; generated JPEGs are committed so
Server B never needs to regenerate or source external imagery.

The historical zero-byte files under `fixtures/photos/` remain legacy
recorded-response placeholders and are not allowed in the live suite. The
runner materializes and validates every golden request locally before the
connectivity smoke; any invalid or empty media therefore stops the run at zero
OpenAI calls and identifies the failing case.

The adapter precedes every `input_image` block with a sanitized canonical
filename label such as `paper.jpg`. This is required because extraction
`frames[].file` is checked against the materialized `photos/` directory.
Arbitrary or original client filenames are rejected locally and are never sent
to the provider. Only the fixed slot names and the canonical `img_NN.jpg` or
`media_NNN.jpg` forms are accepted.

## Call and retry boundary

The runner performs one connectivity smoke and then exactly ten golden calls:
five extraction and five reasoning. Normal expected calls are `11`.

The OpenAI SDK has retries disabled. The executor may retry only a response
classified `safe_retryable`, with a global maximum of two safe retries for the
whole run. Timeout, connection-reset-after-dispatch, ambiguous 5xx and every
other ambiguous outcome are never retried. The remaining golden cases continue
when doing so is locally safe. Total calls cannot exceed `13`.

## Physical B preconditions

1. Canonical `main` is pushed and the exact release is installed under
   `/opt/agropipe/server-b/releases/<SHA>`.
2. The active release manifest resolves under that release and contains the
   exact expected SHA.
3. The optional OpenAI dependency profile is installed in that release-local
   virtual environment and `pip check` passes.
4. The evaluation credential exists only as
   `/etc/agropipe/server-b/openai-eval.env`, owned by
   `root:agropipe-b` with mode `0640`.
5. `agropipe-server-b.service` remains configured with provider `mock`.

Provision the credential interactively on B. The script refuses to overwrite
an existing credential and never accepts the secret in an argument:

```bash
sudo /opt/agropipe/server-b/current/deploy/server-b/provision_openai_eval_key.sh
```

## Execution

Create the B-only output root as `agropipe-b`, load the credential inside the
non-interactive B shell, and execute the runner as `agropipe-b`. Do not put the
key or its value in a command argument.

```bash
python -m evals.live_openai \
  --suite fixtures/eval \
  --pricing fixtures/eval/openai-gpt-5.6-sol-pricing.json \
  --output-root /var/lib/agropipe-server-b/evals \
  --run-id sol-live-YYYYMMDD-HHMMSS \
  --release-manifest /opt/agropipe/server-b/current/release-manifest.json \
  --expected-release-sha <FULL_SHA> \
  --model gpt-5.6-sol \
  --reasoning-effort medium \
  --confirm sanitized-golden-only
```

The physical-host guard rejects non-Linux execution, any user other than
`agropipe-b`, a manifest outside an installed B release, and output outside the
B evaluation state root.

## Evidence

The runner creates `build/evals/sol-live-<timestamp>/` in a developer replay or
`/var/lib/agropipe-server-b/evals/sol-live-<timestamp>/` on B. Minimum outputs:

- `results.json` and the replay-compatible `run.json`;
- `summary.md`;
- `human_review.md` and `human_review.csv` with blank human scores;
- `metadata.json` with release, model, generation, pricing and call counts;
- `call_ledger.json` with metadata-only per-call evidence;
- `work/` with sanitized case execution evidence and validated outputs.

Generated live results are not committed automatically. Only reviewed,
sanitized aggregate metrics and findings may be copied into
`docs/openai_adapter/P1_2B_SOL_EVALUATION.md`.

## Post-run checks

- rerun the hermetic replay suite unchanged;
- verify B service health still reports provider `mock`;
- inspect B service journal for metadata only;
- scan Git, B logs, B process arguments, Server A and generated artifacts for
  credential leakage;
- verify Server A has no OpenAI SDK, key or provider configuration;
- record transport latency separately from provider latency;
- do not start P1.2C or switch the production pipeline.
