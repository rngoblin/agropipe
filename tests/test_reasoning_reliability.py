import copy,json,sqlite3
from pathlib import Path
from types import SimpleNamespace
import pytest
from llm_execution.reasoning_repair import repair
from server_boundary import protected_reasoning as pr
from llm_execution.providers import ProviderInputs,HydratedArtifact


def evidence(two=False):
    o={'id':'obs_01','source':'photo','confidence':90,'frames':['close'],'locus':'лист',
       'what':'зелёная пластинка','appearance':'зелёная пластинка',
       'polarity':{'value':'норма','feature':'цвет','comparison_kind':'ожидаемый_вид','comparison':'зелёный'}}
    obs=[o]
    if two:obs.append({**copy.deepcopy(o),'id':'obs_02'})
    return {'observations':obs,'frames':[{'slot':'close','usable':True,'contains':[o['id'] for o in obs]}]}

def row(ref='obs_99',component='лист'):
    return {'plant_health':[{'component':component,'status':'NO_DEVIATION_OBSERVED','refs':[ref],
                            'uncertainty':'Оценка только видимой пластинки','missing':''}]}

def test_unique_invalid_ref_and_preserved_meaning():
    r=row();original=copy.deepcopy(r);out,changes=repair(r,evidence())
    assert r==original and changes==[{'path':'plant_health[0].refs','before':['obs_99'],'after':['obs_01']}]
    expected=copy.deepcopy(r);expected['plant_health'][0]['refs']=['obs_01'];assert out==expected

@pytest.mark.parametrize('kind',['ambiguous','unsupported_component','polarity','conflicting_refs','unusable','no_evidence'])
def test_unproven_repair_rejected(kind):
    e=evidence(kind=='ambiguous');r=row(component='корневая_система' if kind=='unsupported_component' else 'лист')
    if kind=='polarity':e['observations'][0]['polarity']['value']='отклонение'
    if kind=='conflicting_refs':r['plant_health'][0]['refs']=['obs_99','obs_01']
    if kind=='unusable':e['frames'][0]['usable']=False
    if kind=='no_evidence':e['observations']=[]
    assert repair(r,e)==(None,[])

def test_locus_repair_requires_identical_finding():
    e=evidence(True);e['observations'][0]['locus']='рядок_массив'
    r=row('obs_01',component='фитосанитарное_состояние')
    out,_=repair(r,e);assert out['plant_health'][0]['refs']==['obs_02']
    e['observations'][1]['what']='другой признак';assert repair(r,e)==(None,[])

@pytest.fixture
def vault_case(tmp_path,monkeypatch,reasoning_keys):
    r=json.loads((Path(__file__).parents[1]/'fixtures/reasoning_kukuruza_zerno.json').read_text())
    r['plant_health']=[]
    monkeypatch.setattr(pr,'validate_semantics',lambda *a:['synthetic semantic error'])
    inputs=ProviderInputs('',(HydratedArtifact('extraction','application/json',json.dumps(evidence()).encode()),),())
    job=SimpleNamespace(job_id='job_test',request_checksum='sha256:'+'a'*64,route=SimpleNamespace(route_sha256='sha256:'+'b'*64))
    response=SimpleNamespace(sanitized_response={'provider_request_id':'req_synthetic'})
    vault=pr.ProtectedReasoning(tmp_path/'protected')
    args=(job,'c'*40,json.dumps(r,ensure_ascii=False),r,['synthetic semantic error'],response,inputs)
    return vault,job,args

def test_atomic_idempotent_restart_integrity_and_private_modes(vault_case):
    vault,job,args=vault_case;vault.preserve(*args);before=vault.load(job);vault.preserve(*args)
    assert pr.ProtectedReasoning(vault.root).load(job)==before
    assert before['raw_sha256']==pr.sha256_bytes(args[2].encode()) and before['state']=='MANUAL_REVIEW'
    assert vault.root.stat().st_mode&0o777==0o700
    assert (vault.root/'evidence.sqlite3').stat().st_mode&0o777==0o600
    with vault.db() as db:assert db.execute('SELECT count(*) FROM evidence').fetchone()[0]==1
    with vault.db() as db:db.execute("UPDATE evidence SET content=?",(b'{}',))
    with pytest.raises(ValueError,match='integrity'):vault.load(job)

def test_interrupted_preservation_has_no_partial_record(vault_case):
    vault,job,args=vault_case
    with vault.db() as db:db.execute("CREATE TRIGGER interrupt BEFORE INSERT ON evidence BEGIN SELECT RAISE(ABORT,'interrupted'); END")
    with pytest.raises(sqlite3.IntegrityError):vault.preserve(*args)
    with vault.db() as db:
        assert db.execute('SELECT count(*) FROM evidence').fetchone()[0]==0
        db.execute('DROP TRIGGER interrupt')
    vault.preserve(*args);assert vault.load(job)['privacy']=='PASS'

def test_privacy_failure_never_persisted(vault_case):
    vault,job,args=vault_case;args=list(args);r=copy.deepcopy(args[3]);r['gaps']['items']=['Адрес: ул. Ленина, дом 12.'];args[2]=json.dumps(r);args[3]=r
    from server_boundary.privacy import ResultPrivacyError
    with pytest.raises(ResultPrivacyError):vault.preserve(*args)
    assert not (vault.root/'evidence.sqlite3').exists()

def test_expiry_and_storage_bounds(vault_case,monkeypatch):
    vault,job,args=vault_case;vault.preserve(*args)
    expired=pr.time.time()+pr.TTL+1
    monkeypatch.setattr(pr.time,'time',lambda:expired)
    with pytest.raises(ValueError,match='expired'):vault.load(job)
    assert vault.purge()==1
    monkeypatch.setattr(pr,'MAX_RECORD',10)
    with pytest.raises(ValueError,match='size limit'):vault.preserve(*args)
    monkeypatch.setattr(pr,'MAX_RECORD',2*1024*1024);monkeypatch.setattr(pr,'MAX_TOTAL',10)
    with pytest.raises(ValueError,match='storage full'):vault.preserve(*args)

def test_symlink_refused(tmp_path):
    (tmp_path/'real').mkdir();(tmp_path/'link').symlink_to(tmp_path/'real',target_is_directory=True)
    with pytest.raises(ValueError):
        with pr.ProtectedReasoning(tmp_path/'link').db():pass


def test_interrupted_decision_preserves_original_and_restart(vault_case):
    vault,job,args=vault_case
    with vault.db() as db:db.execute("CREATE TRIGGER interrupt BEFORE INSERT ON decisions BEGIN SELECT RAISE(ABORT,'interrupted'); END")
    with pytest.raises(sqlite3.IntegrityError):vault.preserve(*args)
    saved=pr.ProtectedReasoning(vault.root).load(job)
    assert saved['raw_output']==args[2] and saved['state']=='MANUAL_REVIEW'
    assert saved['repair_reason']=='local_validation_incomplete'
    vault.preserve(*args)
    assert vault.load(job)==saved


def test_expiry_removes_decision_too(vault_case,monkeypatch):
    vault,job,args=vault_case;vault.preserve(*args)
    expired=pr.time.time()+pr.TTL+1
    monkeypatch.setattr(pr.time,'time',lambda:expired)
    assert vault.purge()==1
    with vault.db() as db:assert db.execute('SELECT count(*) FROM decisions').fetchone()[0]==0


def test_ciphertext_only_and_missing_key_fails_closed(vault_case,monkeypatch):
    vault,job,args=vault_case;vault.preserve(*args)
    for path in vault.root.rglob('*'):
        if path.is_file():
            assert args[2].encode() not in path.read_bytes()
            assert args[3]['verdict']['diagnosis'].encode() not in path.read_bytes()
    monkeypatch.setenv('AGROPIPE_REASONING_KEY_ID','missing')
    from server_boundary.reasoning_crypto import ReasoningKeys,EncryptionError
    empty=pr.ProtectedReasoning(vault.root.parent/'empty',ReasoningKeys())
    with pytest.raises(EncryptionError):empty.preserve(*args)
    with empty.db() as db:assert db.execute('SELECT count(*) FROM evidence').fetchone()[0]==0


def test_no_unexpired_cleanup_and_sanitized_cleanup_warning(vault_case,monkeypatch,caplog):
    vault,job,args=vault_case;vault.preserve(*args)
    assert vault.purge()==0
    assert vault.load(job)['raw_output']==args[2]
    def fail():raise OSError('private test detail must not leak')
    monkeypatch.setattr(vault,'db',fail)
    with pytest.raises(ValueError,match='cleanup_failed'):vault.purge()
    assert 'protected_reasoning_cleanup_failed' in caplog.text
    assert 'private test detail' not in caplog.text


def test_encrypted_commit_precedes_semantic_validation(vault_case,monkeypatch):
    vault,job,args=vault_case;args=list(args);args[4]=None
    seen=[]
    def check(*unused):
        with vault.db() as db:stored=db.execute('SELECT content FROM evidence').fetchone()[0]
        assert json.loads(stored)['version']=='agro.reasoning-ciphertext/v1'
        assert args[2].encode() not in stored
        seen.append(True)
        return ['synthetic_semantic_failure']
    monkeypatch.setattr(pr,'validate_semantics',check)
    assert vault.preserve(*args)==['synthetic_semantic_failure']
    assert seen and vault.load(job)['state']=='MANUAL_REVIEW'


def test_valid_reasoning_does_not_remain_in_vault(vault_case,monkeypatch):
    vault,job,args=vault_case;args=list(args);args[4]=None
    monkeypatch.setattr(pr,'validate_semantics',lambda *a:[])
    assert vault.preserve(*args)==[]
    with vault.db() as db:assert db.execute('SELECT count(*) FROM evidence').fetchone()[0]==0


def test_tampered_expiry_cannot_delete_unexpired(vault_case):
    vault,job,args=vault_case;vault.preserve(*args)
    with vault.db() as db:db.execute('UPDATE evidence SET expires=0')
    with pytest.raises(ValueError,match='cleanup_failed'):vault.purge()
    with vault.db() as db:assert db.execute('SELECT count(*) FROM evidence').fetchone()[0]==1
