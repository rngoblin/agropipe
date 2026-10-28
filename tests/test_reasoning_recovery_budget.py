import json,sqlite3
from datetime import datetime,timezone,timedelta
from types import SimpleNamespace
import pytest
from server_boundary.cost_accounting import AccountingLedger,prepare_schema as cost_schema
from server_boundary.reasoning_recovery_budget import prepare_schema,for_job
from server_boundary.multi_case_budget import PilotLedger,PilotBudgetStop,RoutedPilotClient
from server_boundary.pre_dispatch_evidence import sign
from test_multi_case_budget import payload,pricing,FakeSDK

KEY=b'r'*32

def enrolled(tmp_path):
    base=PilotLedger.initialize(tmp_path/'ledger.sqlite3',per_case_micro=5000000,global_micro=30000000,valid_until=datetime.now(timezone.utc).date().isoformat(),owner_decision_sha256='a'*64)
    cost_schema(base.path);ledger=AccountingLedger(base.path)
    for stage,accepted in [('extraction',True),('reasoning',False)]:
        r=ledger.reserve(case_id='case-1',identity_sha256='b'*64,stage=stage,job_id='old-'+stage,payload=payload(stage),pricing_evidence=pricing())
        ledger.mark_dispatch(job_id=r['job_id'],payload_sha256=r['payload_sha256']);ledger.settle(job_id=r['job_id'],input_tokens=1000,output_tokens=100,accepted=accepted)
    prepare_schema(base.path)
    record=sign(dict(key_id='A',case_id='case-1',job_id='new-reasoning',release='c'*40,route_sha256='sha256:'+'d'*64,request_checksum='sha256:'+'e'*64,sender_commitment='sha256:'+'b'*64,extraction_job_id='old-extraction',failed_job_id='old-reasoning',expires_at=(datetime.now(timezone.utc)+timedelta(hours=1)).isoformat()),KEY)
    with ledger._db() as db:
        db.execute("INSERT INTO reasoning_recoveries(job_id,case_id,record_json,state) VALUES(?,?,?,'PREPARED')",('new-reasoning','case-1',json.dumps(record)));db.commit()
    job=SimpleNamespace(job_id='new-reasoning',pilot_case_id='case-1',pilot_sender_commitment='sha256:'+'b'*64,stage=SimpleNamespace(value='reasoning'),request_checksum=record['request_checksum'],route=SimpleNamespace(release=record['release'],route_sha256=record['route_sha256']))
    return ledger,job


def test_unknown_recovery_cost_and_no_legacy_rewrite(tmp_path):
    ledger,job=enrolled(tmp_path)
    with ledger._db() as db:before={t:list(map(tuple,db.execute('SELECT * FROM '+t))) for t in ['cases','stages','policy']}
    recovery=for_job(ledger,job,a_keys={'A':KEY});sdk=FakeSDK();client=RoutedPilotClient(sdk,recovery,job,{})
    client.create(**payload('reasoning'));client.finish(True)
    assert sdk.calls==1
    with pytest.raises(PilotBudgetStop):client.create(**payload('reasoning'))
    status=ledger.status(pricing_evidence={});assert status['total_cost_micro'] is None and status['unknown_cost_jobs']==1
    with ledger._db() as db:
        assert db.execute('SELECT actual_micro FROM reasoning_recoveries').fetchone()[0] is None
        assert before=={t:list(map(tuple,db.execute('SELECT * FROM '+t))) for t in before}


def test_ambiguity_blocks_all_dispatch_and_survives_restart(tmp_path):
    ledger,job=enrolled(tmp_path)
    class Broken(FakeSDK):
        def create(self,**kw):self.calls+=1;raise TimeoutError()
    sdk=Broken();client=RoutedPilotClient(sdk,for_job(ledger,job,a_keys={'A':KEY}),job,pricing())
    with pytest.raises(TimeoutError):client.create(**payload('reasoning'))
    with pytest.raises(PilotBudgetStop):RoutedPilotClient(sdk,for_job(ledger,job,a_keys={'A':KEY}),job,pricing()).create(**payload('reasoning'))
    status=AccountingLedger(ledger.path).status(pricing_evidence=pricing());assert not status['ready'] and status['unresolved_stages']==1
    with pytest.raises(PilotBudgetStop):ledger.reserve(case_id='other',identity_sha256='b'*64,stage='extraction',job_id='other-job',payload=payload('extraction'),pricing_evidence=pricing())
    assert sdk.calls==1


def test_enrollment_signature_and_job_binding_rechecked(tmp_path):
    ledger,job=enrolled(tmp_path)
    with pytest.raises(ValueError):for_job(ledger,job,a_keys={'A':b'x'*32})
    job.request_checksum='sha256:'+'f'*64
    with pytest.raises(PilotBudgetStop):for_job(ledger,job,a_keys={'A':KEY})
