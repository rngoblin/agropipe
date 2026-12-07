"""Strict legacy evidence boundary for the shared V3.1 standard."""

from artifact_contracts import validate_extraction, validate_reasoning
from v6.crop import profile_crop
from v6.morphology import load_profile
from agroscan_v7 import v31_standard as standard

AssessmentStop = standard.AssessmentStop
SCHEMA = standard.SCHEMA
VERSION = standard.VERSION
CROPS = standard.CROPS
DIMS = standard.DIMS
CONDITION_RU = standard.CONDITION_RU
tags = standard.tags
knowledge = standard.knowledge


def stage_of(extraction, crop):
    return standard.stage_of(extraction, crop, load_profile(crop))


def assess(extraction, reasoning, *, case_id):
    evidence = validate_extraction(extraction)
    accepted = validate_reasoning(reasoning)
    try:
        crop = profile_crop(evidence)
    except ValueError as exc:
        raise AssessmentStop("unsupported or ambiguous crop") from exc
    profile = load_profile(crop)
    stage = standard.stage_of(evidence, crop, profile)
    return standard.assess_accepted(evidence, accepted, case_id=case_id, crop=crop, profile=profile, stage=stage)


def validate(value,extraction,reasoning,*,case_id,automatic=False):
 expected=assess(extraction,reasoning,case_id=case_id)
 if value!=expected:raise AssessmentStop('assessment differs from source-bound V3 projection')
 if automatic and not value['publication']['automatic_allowed']:raise AssessmentStop('manual review: '+','.join(value['publication']['blockers']))
 return value


def validate_publication(value, extraction, reasoning, *, case_id, allow_unmapped=False):
 """Validate immutable sources before permitting only unused observation omission.

 No assessment/reasoning rewrite. Contradictions, numeric claims, unclassified
 concerns and insufficient evidence always retain their original stop condition.
 """
 validate(value, extraction, reasoning, case_id=case_id)
 blockers=value['publication']['blockers']
 if not allow_unmapped:
  if blockers:raise AssessmentStop('critical assessment review required')
  return ()
 omitted=[]
 for reason in blockers:
  if not reason.startswith('unmapped_observation:'):
   raise AssessmentStop('critical assessment review required')
  oid=reason.split(':',1)[1]
  rows=[o for o in extraction['observations'] if o['id']==oid]
  if (len(rows)!=1 or (rows[0].get('polarity') or {}).get('value')=='отклонение'
      or any(oid in c['observation_ids'] for c in value['chains'])):
   raise AssessmentStop('cannot omit significant evidence')
  omitted.append(oid)
 return tuple(sorted(omitted))
