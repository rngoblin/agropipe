"""Attach V3 to new accepted cases without changing transport or delivery."""
from pathlib import Path
import json
from .standard import assess,validate,AssessmentStop
from state_atomicity import atomic_write_json,case_operation_lock,sha256_file
FILE='agronomic_assessment.json'

def signed_inputs(case):
 from server_boundary.store import AJobStore
 from server_boundary.security import canonical_json_bytes,sha256_bytes
 from server_boundary.contracts import RemoteJobStatus
 store=AJobStore(case);found={}
 from reasoning_only_recovery import accepted_selection
 selected=accepted_selection(case)
 for directory in store.root.glob('job_*'):
  if not directory.is_dir():continue
  if selected is not None and directory.name not in selected:continue
  job=store.load_remote_job(directory.name);result=store.accepted_result(directory.name)
  if result is None:raise AssessmentStop('unfinished signed job')
  stage=job.stage.value
  if stage not in {'extraction','reasoning'}:continue
  mapping=store.load_mapping(job.job_id)
  if result.status!=RemoteJobStatus.SUCCEEDED:
   if stage=='reasoning' and result.error_category=='semantic_validation':
    from server_boundary.reasoning_review import accepted_binding
    if stage in found:raise AssessmentStop('multiple reasoning identities')
    found[stage]=accepted_binding(case,job)
    continue
   raise AssessmentStop('signed stage did not succeed')
  data=json.loads((case/(stage+'.json')).read_text())
  from server_boundary.server_a import ServerAClient,validate_structure
  binding=store.authoritative_output_binding(job.job_id)
  canonical=validate_structure(mapping.stage,result.validated_structured_output,'V3 signed input')
  authoritative=validate_structure(mapping.stage,ServerAClient._authoritative_output(mapping,canonical),'V3 A projection')
  if (mapping.local_case_id!=case.name or mapping.job_id!=result.job_id
      or mapping.correlation_id!=result.correlation_id
      or mapping.remote_request_checksum!=job.request_checksum
      or result.request_checksum!=job.request_checksum
      or result.output_sha256!=sha256_bytes(canonical_json_bytes(canonical))
      or binding is None or binding.result_checksum!=result.result_checksum
      or binding.canonical_output_sha256!=result.output_sha256
      or binding.media_binding_sha256!=mapping.media_binding_sha256
      or binding.authoritative_output_sha256!=sha256_bytes(canonical_json_bytes(data))
      or authoritative!=validate_structure(mapping.stage,data,'V3 persisted input')):
   raise AssessmentStop('signed input binding mismatch')
  if stage in found:raise AssessmentStop('multiple accepted stage identities')
  found[stage]={'job_id':job.job_id,'output_sha256':result.output_sha256,'authoritative_output_sha256':binding.authoritative_output_sha256,'request_checksum':job.request_checksum}
 if set(found)!={'extraction','reasoning'}:raise AssessmentStop('two accepted signed stages required')
 return found

def prepare(case):
 case=Path(case).absolute()
 if case.is_symlink():raise AssessmentStop('symlink case')
 with case_operation_lock(case):
  if any((case/p).exists() for p in ['publication.json','APPROVED','SEND_REQUESTED','SENDING','SENT']):raise AssessmentStop('historical/publication boundary')
  proof=signed_inputs(case)
  from v6.evidence import project_extraction,trusted_photo_sources
  e=json.loads((case/'extraction.json').read_text());r=json.loads((case/'reasoning.json').read_text())
  _,photos=trusted_photo_sources(case,project_extraction(e))
  a=assess(e,r,case_id=case.name)
  # Store reviewable evidence even when publication will be blocked later.
  payload={'schema':'agro.assessment-artifact/v3.0','assessment':a,'accepted_jobs':proof,
    'input_hashes':{n:sha256_file(case/n) for n in ['extraction.json','reasoning.json','intake.md','assembly.json','media_provenance.json']},'photo_hashes':photos}
  path=case/FILE
  if path.exists():
   if json.loads(path.read_text())!=payload:raise AssessmentStop('existing assessment drift')
  else:atomic_write_json(path,payload,expected_sha256=None)
  from v6.decision_trace import project
  trace=project(a,e,r)
  trace_path=case/'decision_trace.json'
  if trace_path.exists():
   if trace_path.is_symlink() or json.loads(trace_path.read_text())!=trace:
    raise AssessmentStop('decision trace drift')
  else:atomic_write_json(trace_path,trace,expected_sha256=None)
  return payload

def read_for_render(case, *, allow_unmapped=False):
 case=Path(case);p=case/FILE
 manifest=case/'build_input_manifest.json'
 rows=json.loads(manifest.read_text()).get('inputs',[]) if manifest.exists() else []
 binding=next((r for r in rows if r['logical_id']==FILE and r['exists']),None)
 if not p.exists():
  if binding:raise AssessmentStop('required assessment missing')
  return None
 if p.is_symlink() or not binding or sha256_file(p)!=binding['sha256']:raise AssessmentStop('assessment/build binding mismatch')
 value=json.loads(p.read_text())
 if value.get('schema')!='agro.assessment-artifact/v3.0':raise AssessmentStop('assessment artifact schema')
 if any((case/n).is_symlink() or sha256_file(case/n)!=h for n,h in value['input_hashes'].items()):raise AssessmentStop('assessment input drift')
 if signed_inputs(case)!=value['accepted_jobs']:raise AssessmentStop('accepted job identity drift')
 e=json.loads((case/'extraction.json').read_text());r=json.loads((case/'reasoning.json').read_text())
 validate(value['assessment'],e,r,case_id=case.name,automatic=not allow_unmapped)
 if allow_unmapped and any(not x.startswith('unmapped_observation:') for x in value['assessment']['publication']['blockers']):
  raise AssessmentStop('critical assessment review required')
 from v6.evidence import project_extraction,trusted_photo_sources
 paths,hashes=trusted_photo_sources(case,project_extraction(e))
 if hashes!=value['photo_hashes']:raise AssessmentStop('photo hash drift')
 return value['assessment'],e,r,paths
