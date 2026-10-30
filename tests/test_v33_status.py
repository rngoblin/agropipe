import json
import pytest
from dashboard.lifecycle import derive_case_lifecycle
import owner_workflow_state as state

@pytest.mark.parametrize('kind,expected',[('RUNNING','PROCESSING'),('BLOCKED','ERROR'),('AMBIGUOUS','HOLD'),('CORRUPT','ERROR'),('RENDER','MANUAL_REVIEW')])
def test_actionable_workflow_projection(tmp_path,kind,expected):
 case=tmp_path/'case';case.mkdir();(case/'intake.md').write_text('synthetic')
 state.initialize(case,policy_version='synthetic',release='a'*40)
 p=state.path_for(case)
 if kind=='CORRUPT':p.write_text('{')
 else:
  v=json.loads(p.read_text());v['status']='BLOCKED' if kind=='AMBIGUOUS' else kind;v['ambiguity']=kind=='AMBIGUOUS';p.write_text(json.dumps(v))
 if kind=='RENDER':(case/'RENDER_MANUAL_REVIEW.json').write_text('{"reason":"a4_overflow"}')
 result=derive_case_lifecycle(case,issues=[])
 assert result.technical_stage==expected
