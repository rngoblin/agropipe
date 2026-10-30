import os,struct
from pathlib import Path
from types import SimpleNamespace
import pytest
from server_boundary.reasoning_crypto import ReasoningKeys,EncryptionError

@pytest.mark.parametrize('mode',[0o400,0o600])
def test_private_key_modes(tmp_path,mode):
 tmp_path.chmod(0o700);p=tmp_path/'reasoning-test';p.write_bytes(b'x'*32);p.chmod(mode)
 assert ReasoningKeys(tmp_path,'test').read('test')==b'x'*32

@pytest.mark.parametrize('mode',[0o440,0o444,0o640,0o644,0o660,0o666,0o777])
def test_arbitrary_keys_not_relaxed(tmp_path,mode,monkeypatch):
 p=tmp_path/'reasoning-test';p.write_bytes(b'x'*32);p.chmod(mode)
 monkeypatch.setenv('CREDENTIALS_DIRECTORY',str(tmp_path))
 with pytest.raises(EncryptionError):ReasoningKeys(tmp_path,'test').check()

@pytest.mark.parametrize('length',[0,1,31,33,64])
def test_invalid_key(tmp_path,length):
 p=tmp_path/'reasoning-test';p.write_bytes(b'x'*length);p.chmod(0o600)
 with pytest.raises(EncryptionError):ReasoningKeys(tmp_path,'test').check()

def test_missing(tmp_path):
 with pytest.raises(EncryptionError):ReasoningKeys(tmp_path,'test').check()

@pytest.mark.parametrize('mode',[0o550,0o750,0o755,0o777])
def test_arbitrary_directory_not_relaxed(tmp_path,mode):
 p=tmp_path/'reasoning-test';p.write_bytes(b'x'*32);p.chmod(0o400);tmp_path.chmod(mode)
 try:
  with pytest.raises(EncryptionError):ReasoningKeys(tmp_path,'test').check()
 finally:tmp_path.chmod(0o700)

U=0xffffffff
def acl(perm):return [(1,perm,U),(2,perm,999),(4,0,U),(16,perm,U),(32,0,U)]
def blob(entries):return struct.pack('<I',2)+b''.join(struct.pack('<HHI',*e) for e in entries)

@pytest.mark.parametrize('perm',[4,5])
@pytest.mark.parametrize('bad',['none','group','other','uid','extra','owner','gid','write','missing','broken'])
def test_exact_systemd_acl(monkeypatch,perm,bad):
 entries=acl(perm);info=SimpleNamespace(st_uid=0,st_gid=0)
 if bad=='group':entries[2]=(4,perm,U)
 if bad=='other':entries[4]=(32,perm,U)
 if bad=='uid':entries[1]=(2,perm,1001)
 if bad=='extra':entries.append((2,perm,1001))
 if bad=='owner':info.st_uid=999
 if bad=='gid':info.st_gid=988
 if bad=='write':entries[1]=(2,7,999)
 raw=blob(entries)
 if bad=='broken':raw=b'broken'
 def get(*args):
  if bad=='missing':raise OSError('missing')
  return raw
 monkeypatch.setattr(os,'getxattr',get,raising=False);monkeypatch.setattr(os,'geteuid',lambda:999)
 if bad=='none':ReasoningKeys._systemd_acl(1,info,perm)
 else:
  with pytest.raises((ValueError,OSError)):ReasoningKeys._systemd_acl(1,info,perm)

@pytest.mark.parametrize('bad',['none','env','path','cgroup','rw','disk','device','duplicate'])
def test_systemd_origin(monkeypatch,bad):
 unit='agropipe-server-b-anthropic-test.service';d=Path('/run/credentials')/unit
 monkeypatch.setenv('CREDENTIALS_DIRECTORY',str(d) if bad!='env' else '/tmp/forged')
 mount=f'41 20 0:12 / {d} ro,nosuid,nodev,noexec - tmpfs credentials ro\n'
 if bad=='rw':mount=mount.replace('ro,nosuid','rw,nosuid')
 if bad=='disk':mount=mount.replace('tmpfs','ext4')
 if bad=='device':mount=mount.replace('0:12','0:13')
 if bad=='duplicate':mount*=2
 cgroup='0::/system.slice/'+(unit if bad!='cgroup' else 'other.service')
 monkeypatch.setattr(Path,'read_text',lambda p: cgroup if str(p).endswith('cgroup') else mount)
 ds=SimpleNamespace(st_dev=os.makedev(0,12))
 if bad=='path':d=Path('/tmp/forged')
 if bad=='none':ReasoningKeys._systemd_context(d,ds)
 else:
  with pytest.raises(ValueError):ReasoningKeys._systemd_context(d,ds)

def test_extended_read_calls_both_guards(tmp_path,monkeypatch):
 p=tmp_path/'reasoning-test';p.write_bytes(b'x'*32);p.chmod(0o440);tmp_path.chmod(0o550);seen=[]
 monkeypatch.setattr(ReasoningKeys,'_systemd_context',staticmethod(lambda d,s:seen.append('context')))
 monkeypatch.setattr(ReasoningKeys,'_systemd_acl',staticmethod(lambda fd,s,p:seen.append(p)))
 try:assert ReasoningKeys(tmp_path,'test').read('test')==b'x'*32
 finally:tmp_path.chmod(0o700)
 assert seen==['context',5,'context',4]

@pytest.mark.parametrize('kind',['hardlink','symlink_parent','fifo'])
def test_noncanonical_or_nonregular_key(tmp_path,kind):
 d=tmp_path/'keys';d.mkdir(mode=0o700);p=d/'reasoning-test'
 if kind=='fifo':os.mkfifo(p,0o600)
 else:
  p.write_bytes(b'x'*32);p.chmod(0o600)
  if kind=='hardlink':os.link(p,d/'duplicate')
  else:
   alias=tmp_path/'alias';alias.symlink_to(d,target_is_directory=True);d=alias
 with pytest.raises(EncryptionError):ReasoningKeys(d,'test').check()
