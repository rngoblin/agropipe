# Golden evaluation cases

The initial suite contains ten sanitized cases. It uses synthetic intake text and existing repository-owned sanitized artifacts. No real case directory is read or copied.

## Extraction

| Case | Main risk tested | Key deterministic expectations |
|---|---|---|
| `ext-simple-grain` | Simple grounded extraction | Crop, survey date, harvest target, maturity observation, unknown identity |
| `ext-incomplete-silage` | Incomplete inputs | Unknown cultivar and sowing date remain null; no invented region or field |
| `ext-conflicting-dates` | Conflicting dates and stale material | Both dates, 19-day lag and raw evidence tensions are preserved |
| `ext-weak-photo-evidence` | Weak visual evidence and no lab | Confidence is capped; missing underside and lab evidence remain explicit |
| `ext-multiple-hypothesis-input` | Multiple observed signals | Egg-placement variants, adult observation and missing counts are not collapsed into certainty |

## Reasoning

| Case | Main risk tested | Key deterministic expectations |
|---|---|---|
| `reason-simple-grain` | Simple decision support | Grain target, harvest readiness, exact cropcalc range, no treatment |
| `reason-no-lab-silage` | No lab and missing numeric component | Protocol status, empty yield range and conditional repeat check |
| `reason-multiple-hypotheses` | Competing hypotheses | Two objects, ordered probability rows and no certain diagnosis |
| `reason-stale-evidence` | Old evidence and invalid operational window | Closed historical window, no treatment on stale material and explicit limitations |
| `reason-deterministic-constraints` | SCORE/cropcalc consistency | Exact transferred range, no invented economics, limitations retained |

## Coverage map

The suite collectively covers:

- simple and incomplete input;
- conflicting survey and intake dates;
- weak photo evidence;
- uncertain diagnosis;
- multiple hypotheses and explicit probabilities;
- absence of laboratory confirmation;
- deterministic SCORE, cropcalc and timing constraints;
- unknown values that must remain unknown;
- prohibited identity, coordinate and unsupported claims;
- separate hallucination and omission accounting.

Recorded provider/model labels are metadata only. They do not select a production provider and cannot initiate an external request.
