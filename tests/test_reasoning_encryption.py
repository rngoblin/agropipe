import base64
import json
import os
import sqlite3
from pathlib import Path
from types import SimpleNamespace
import pytest
from server_boundary.reasoning_crypto import ReasoningKeys, EncryptionError, VERSION
from server_boundary.security import canonical_json_bytes


def aad():
    return dict(job_id='job_synthetic',request_checksum='sha256:'+'a'*64,
                raw_sha256='sha256:'+'b'*64,schema='agro.protected-reasoning/v1',artifact_identity='original',expires=123)


def test_encrypt_decrypt_unique_nonces(reasoning_keys):
    items=[reasoning_keys.encrypt(b'SYNTHETIC_REASONING_SECRET',aad()) for _ in range(100)]
    assert len({json.loads(x)['nonce'] for x in items})==100
    for x in items:
        assert b'SYNTHETIC_REASONING_SECRET' not in x
        assert len(base64.b64decode(json.loads(x)['nonce']))==12
        assert reasoning_keys.decrypt(x,aad())==b'SYNTHETIC_REASONING_SECRET'


@pytest.mark.parametrize('field',['job_id','request_checksum','raw_sha256','schema','artifact_identity','expires'])
def test_aad_mismatch(reasoning_keys,field):
    a=aad();blob=reasoning_keys.encrypt(b'private',a);a[field]='wrong'
    with pytest.raises(EncryptionError,match='authentication_failed'):reasoning_keys.decrypt(blob,a)


@pytest.mark.parametrize('field',['version','nonce','ciphertext','key_id'])
def test_corrupt_envelope(reasoning_keys,field):
    blob=json.loads(reasoning_keys.encrypt(b'private',aad()));blob[field]='unsupported'
    with pytest.raises(EncryptionError):reasoning_keys.decrypt(json.dumps(blob).encode(),aad())


def test_wrong_missing_key_and_rotation_restart(reasoning_keys):
    blob=reasoning_keys.encrypt(b'private',aad());old=reasoning_keys.directory/'reasoning-test1'
    previous=old.read_bytes();old.write_bytes(os.urandom(32))
    with pytest.raises(EncryptionError):reasoning_keys.decrypt(blob,aad())
    old.write_bytes(previous)
    new=reasoning_keys.directory/'reasoning-test2';new.write_bytes(os.urandom(32));new.chmod(0o600)
    rotated=ReasoningKeys(reasoning_keys.directory,'test2')
    assert rotated.decrypt(blob,aad())==b'private'
    new_blob=rotated.encrypt(b'new',aad())
    assert ReasoningKeys(reasoning_keys.directory,'test2').decrypt(new_blob,aad())==b'new'
    old.unlink()
    with pytest.raises(EncryptionError):rotated.decrypt(blob,aad())
    new.unlink()
    with pytest.raises(EncryptionError):rotated.encrypt(b'private',aad())


def test_permissions_and_symlink(reasoning_keys):
    key=reasoning_keys.directory/'reasoning-test1';key.chmod(0o644)
    with pytest.raises(EncryptionError):reasoning_keys.check()
    key.chmod(0o600);other=key.with_name('other');key.rename(other);key.symlink_to(other)
    with pytest.raises(EncryptionError):reasoning_keys.check()


def test_sanitized_failures_no_logging(reasoning_keys,caplog):
    secret=b'NEVER_LOG_THIS_REASONING';blob=reasoning_keys.encrypt(secret,aad())
    with pytest.raises(EncryptionError) as e:reasoning_keys.decrypt(blob,{})
    assert secret.decode() not in str(e.value)+caplog.text


def test_memory_output_storage_never_writes_plaintext(tmp_path):
    from llm_execution.storage import MemoryOutputStorage
    storage=MemoryOutputStorage(tmp_path);attempt=tmp_path/'attempt';attempt.mkdir()
    private={'reasoning':'SYNTHETIC_REASONING_NEVER_PERSIST'}
    for method in ['save_provider_response','save_raw_structured_output','save_normalized_output','save_normalization_provenance','save_validated_output','save_attempt']:
        getattr(storage,method)(attempt,private)
    storage.publish_new_artifact('reasoning.json',private)
    result=SimpleNamespace(request_id='request',**private);storage.save_result(attempt,result)
    assert storage.latest_result('request') is result
    assert list(tmp_path.rglob('*'))==[attempt]


def test_canonical_backup_excludes_sibling_vault_and_keys(tmp_path,reasoning_keys,monkeypatch):
    import tarfile
    import backup_cases
    cases=tmp_path/'cases';cases.mkdir();case=cases/'synthetic';case.mkdir();(case/'evidence.txt').write_text('safe case')
    vault=tmp_path/'protected-reasoning';vault.mkdir();(vault/'evidence.sqlite3').write_bytes(reasoning_keys.encrypt(b'raw',aad()))
    dest=tmp_path/'backup';dest.mkdir()
    monkeypatch.setattr(backup_cases,'_cases_dir',lambda:cases)
    archive=backup_cases.make_snapshot(dest)
    # make_snapshot may return a structured tuple in the existing backup API.
    archives=list(dest.glob('*.tar.gz'));assert len(archives)==1
    with tarfile.open(archives[0]) as t:
        names=t.getnames();assert not any('protected-reasoning' in n or 'credentials' in n for n in names)


def test_real_ciphertext_bit_flip_rejected(reasoning_keys):
    envelope=json.loads(reasoning_keys.encrypt(b'private',aad()))
    cipher=bytearray(base64.b64decode(envelope['ciphertext']));cipher[0]^=1
    envelope['ciphertext']=base64.b64encode(cipher).decode()
    with pytest.raises(EncryptionError):reasoning_keys.decrypt(canonical_json_bytes(envelope),aad())


def test_key_readiness_blocks_without_secret(reasoning_keys,monkeypatch):
    from server_boundary import b_service
    monkeypatch.setattr(b_service,'_runtime_readiness',lambda *a:dict(ok=True,database={},directories='ready',free_bytes=100000000))
    route=SimpleNamespace(verify=lambda **k:dict(available=True,compatible=True))
    config=SimpleNamespace(expected_release_sha='a'*40,limits=SimpleNamespace(max_provider_timeout_seconds=1,execution_timeout_seconds=2))
    store=SimpleNamespace(SCHEMA_VERSION=2)
    assert b_service._routed_readiness(config,store,{'route':route})['ok']
    monkeypatch.setenv('AGROPIPE_REASONING_KEY_ID','missing')
    result=b_service._routed_readiness(config,store,{'route':route})
    assert not result['ok'] and result['protected_reasoning']['reason']=='reasoning_key_unavailable'
