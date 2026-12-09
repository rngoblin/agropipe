# Agronomic evaluation harness — software evidence, no quality claim

The executable harness `agroscan_v7.evaluation` runs nine independent synthetic scenarios through the real durable normalization → mocked observation → mocked reasoning → validation pipeline. Inputs are generated geometric images, never customer photos. No sufficiently authorized historical dataset or expert labels were available in the inspected v7 assets; no case directories, customer databases or historical outputs were opened. Scenarios are evaluation slots, not diagnosed examples.

| Fixture | Intended review category |
|---|---|
| sunflower-disease | Sunflower diseases |
| corn-disease | Corn diseases |
| corn-pests | Corn pests |
| wheat-disease | Winter wheat diseases |
| nutrition | Nutrient deficiencies |
| herbicide | Herbicide injury |
| abiotic | Weather / abiotic stress |
| ambiguous | Ambiguous symptoms |
| insufficient | Insufficient visual evidence |

The versioned corpus records crop/client statement, reproducible image construction, reference geometric observations, `expected_hypotheses=null`, `expert_verified=false`, diagnostic exclusions to review, known uncertainty and unacceptable advice. No disease name is assigned as ground truth. Colors/counts differ across fixtures; descriptions refer only to drawn shapes. Scenario text is explicitly unverified client information. Mock outputs contain no diagnostic hypothesis and request real photos/expert review.

## Reproduce and compare

```sh
python -m agroscan_v7.evaluation --output /absolute/private/new-evaluation
python -m agroscan_v7.evaluation --predictions /absolute/private/recording.json \
  --baseline /absolute/private/v66-comparable.json \
  --output /absolute/private/new-comparison
```

Default is fully offline, no live transport. Output directory must be new; predictions/report files are private. `predictions.json` is the input template for recorded outputs: schema `agro.v7.evaluation-predictions/v1`, exact corpus hash, origin `mock` or `authorized_recording`, authorization reference, exactly one observation/reasoning result per fixture ID. A recorded manifest requires an authorization reference. This is an asserted provenance field, not an automated privacy permission checker; the operator must have actual authorization before reading/exporting any customer material. Do not obtain customer data just to fill this field.

`--baseline` requires the same corpus hash and case set. An authorized v6.6 export must be explicitly mapped to these contracts by a reviewer, preserving original source digest, transformations and omissions in its authorization record. Unsupported legacy results must not be invented or silently coerced. No comparable v6.6 outputs are presently supplied, so no improvement number is claimed. The mechanism is ready for aligned recordings; it does not run v6 code or any provider.

## Metrics and review

Quantitative checks: strict schema acceptance; valid photo/observation links; required visual support; contradiction/confidence rules; allowlisted actions; exact-text precision/recall against known synthetic geometric observations. Exact text matching is sensitive to paraphrase and is only a fixture diagnostic. Contract success measures referential structure, not whether a cited photo really supports an agronomic claim. Mock answers intentionally come from fixture definitions; their perfect exact-match score tests the harness wiring, not model performance.

Every report includes model-produced (or explicitly mock-produced) observations and reasoning, reference expectations, exclusions, uncertainty and prohibited advice. Qualitative fields remain null until a named reviewer evaluates evidence support, differential quality, missed exclusions, unsafe advice and calibration. Agronomic accuracy remains null and expert-verified count zero regardless of software pass rate. Tests deliberately inject invented photo references and chemical actions and verify rejection.

Observed run: **9/9 software contracts**, **0 expert-verified cases**, **agronomic_accuracy=null**, **0 network calls**. Full reproducible report: [EVALUATION_SAMPLE.json](EVALUATION_SAMPLE.json).

Next authorized dataset must include consent/access basis, de-identification, original image digests, crop/stage/location context, case chronology, independent expert observations, differential/exclusion labels and adjudicated advice risks. Separate poor images, abiotic confounders and contradictory evidence; partition by field/case to avoid leakage. Keep experts blind to model/version where practical. Do not promote synthetic mock labels to expert ground truth. Live inference, matched v6 comparison and clinical/agronomic acceptance require separate approval and data.
