from dataclasses import replace
import os
import owner_workflow
from test_owner_workflow import _policy,_assembled,OWNER,RELEASE

def test_history_exclusion_survives_restart_without_timestamp_or_activation_changes(tmp_path):
 p=_policy(tmp_path); old=_assembled(p.cases_root,'2026-10-23_001')
 activation=owner_workflow.ensure_activation(p,release=RELEASE)
 new=_assembled(p.cases_root,'new_authorized'); foreign=_assembled(p.cases_root,'foreign',owner=OWNER+1)
 # Deliberately use the OLD cutoff; mtime alone would admit history.
 activation['cutoff_mtime_ns']=0
 before=old.joinpath('assembly.json').read_bytes();stamp=old.joinpath('assembly.json').stat().st_mtime_ns
 p=replace(p,excluded_case_ids=frozenset({old.name}))
 for _ in range(2):
  assert owner_workflow.eligible_cases(p,activation,owner_user_id=OWNER)==[new]
  p=replace(p) # process restart reconstructs the same configured policy
 assert old.joinpath('assembly.json').read_bytes()==before
 assert old.joinpath('assembly.json').stat().st_mtime_ns==stamp
 assert activation['cutoff_mtime_ns']==0
 assert owner_workflow.eligible_cases(replace(p,enabled=False),activation,owner_user_id=OWNER)==[]
 # A duplicated/re-written historical ingress assembly is still excluded.
 os.utime(old/'assembly.json',None)
 assert owner_workflow.eligible_cases(p,activation,owner_user_id=OWNER)==[new]
 link=p.cases_root/'alias';link.symlink_to(old,target_is_directory=True)
 assert owner_workflow.eligible_cases(p,activation,owner_user_id=OWNER)==[new]
