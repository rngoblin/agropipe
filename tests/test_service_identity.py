"""Named account identity and service-user access gate, without root in CI."""
import importlib.util
import pathlib
import os
import pwd
from types import SimpleNamespace
import pytest

PATH=pathlib.Path(__file__).resolve().parents[1]/'deploy/server-b/service_identity.py'
pytestmark=pytest.mark.integration

@pytest.fixture
def helper():
    spec=importlib.util.spec_from_file_location('service_identity',PATH)
    module=importlib.util.module_from_spec(spec);spec.loader.exec_module(module)
    return module

def test_named_account_lookup_drives_owner_group_and_access_probe(helper,tmp_path,monkeypatch):
    actual=pwd.getpwuid(os.getuid());lookups=[];owners=[];commands=[]
    def lookup(name):lookups.append(name);return actual
    monkeypatch.setattr(helper.pwd,'getpwnam',lookup)
    chown=os.chown
    def record(path,uid,gid):owners.append((uid,gid));return chown(path,uid,gid)
    monkeypatch.setattr(helper.os,'chown',record)
    monkeypatch.setattr(helper.subprocess,'run',lambda args,**kw:commands.append(args) or SimpleNamespace(returncode=0,stdout='',stderr=''))
    target=tmp_path/'state'
    result=helper.prepare_state_directory(target,account='named-service')
    assert lookups==['named-service'] and owners==[(actual.pw_uid,actual.pw_gid)]
    assert result['uid']==actual.pw_uid and result['gid']==actual.pw_gid and result['mode']=='0o700'
    assert commands[0][:4]==['runuser','-u','named-service','--']
    assert 'O_EXCL' in commands[0][-2] and 'fsync' in commands[0][-2]

def test_inactive_empty_directory_repair_is_explicit(helper,tmp_path,monkeypatch):
    account=pwd.getpwuid(os.getuid()).pw_name;target=tmp_path/'state';target.mkdir(mode=0o755)
    monkeypatch.setattr(helper.subprocess,'run',lambda *a,**k:SimpleNamespace(returncode=0,stdout='',stderr=''))
    with pytest.raises(RuntimeError,match='explicit repair'):helper.prepare_state_directory(target,account=account)
    helper.prepare_state_directory(target,account=account,repair_empty=True)
    assert target.stat().st_mode&0o777==0o700

def test_nonempty_or_symlink_directory_cannot_be_repaired(helper,tmp_path):
    account=pwd.getpwuid(os.getuid()).pw_name;target=tmp_path/'state';target.mkdir(mode=0o755);(target/'intent').write_text('consumed')
    with pytest.raises(RuntimeError):helper.prepare_state_directory(target,account=account,repair_empty=True)
    assert (target/'intent').read_text()=='consumed'
    link=tmp_path/'link';link.symlink_to(target,target_is_directory=True)
    with pytest.raises(RuntimeError):helper.prepare_state_directory(link,account=account,repair_empty=True)

def test_failed_actual_service_access_blocks_acceptance(helper,tmp_path,monkeypatch):
    account=pwd.getpwuid(os.getuid()).pw_name
    monkeypatch.setattr(helper.subprocess,'run',lambda *a,**k:SimpleNamespace(returncode=1,stdout='',stderr='denied'))
    with pytest.raises(RuntimeError,match='service-user access'):helper.prepare_state_directory(tmp_path/'state',account=account)

def test_missing_account_fails_before_creating_directory(helper,tmp_path,monkeypatch):
    def missing(_):raise KeyError('missing account')
    monkeypatch.setattr(helper.pwd,'getpwnam',missing)
    target=tmp_path/'state'
    with pytest.raises(KeyError):helper.prepare_state_directory(target,account='missing')
    assert not target.exists()
