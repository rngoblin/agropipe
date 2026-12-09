"""Prepare a scoped service state directory using its named system account.

Repair is explicit and limited to empty inactive directories. Callers inventory
existing artifacts before requesting repair. No unit activation is performed.
"""
from __future__ import annotations
import os
from pathlib import Path
import pwd
import subprocess
import sys

_ACCESS_PROBE = r'''
import os,pathlib,sys,uuid
root=pathlib.Path(sys.argv[1]);probe=root/('.service-access-'+uuid.uuid4().hex)
fd=os.open(probe,os.O_CREAT|os.O_EXCL|os.O_RDWR,0o600)
try:
 os.write(fd,b'isolated-access-proof');os.fsync(fd);os.lseek(fd,0,os.SEEK_SET)
 assert os.read(fd,64)==b'isolated-access-proof'
finally:
 os.close(fd);probe.unlink()
'''

def prepare_state_directory(path, *, account='agropipe-b', repair_empty=False):
    identity = pwd.getpwnam(account)
    path = Path(path).absolute()
    if path.is_symlink() or path.resolve() != path:
        raise RuntimeError('service directory must be canonical and not a symlink')
    existed = path.exists()
    if existed:
        if not path.is_dir():
            raise RuntimeError('service directory is not a directory')
        current = path.stat()
        correct = (current.st_uid, current.st_gid, current.st_mode & 0o777) == (identity.pw_uid, identity.pw_gid, 0o700)
        if not correct and (not repair_empty or any(path.iterdir())):
            raise RuntimeError('explicit repair of an empty inactive directory required')
    else:
        path.mkdir(mode=0o700)
        correct = False
    if not correct:
        os.chown(path, identity.pw_uid, identity.pw_gid)
        path.chmod(0o700)
    current = path.stat()
    if (current.st_uid, current.st_gid, current.st_mode & 0o777) != (identity.pw_uid, identity.pw_gid, 0o700):
        raise RuntimeError('service directory owner/group/mode mismatch')
    probe = subprocess.run(['runuser','-u',account,'--',sys.executable,'-B','-c',_ACCESS_PROBE,str(path)],capture_output=True,text=True)
    if probe.returncode:
        raise RuntimeError('actual service-user access proof failed')
    return {'account':account,'uid':identity.pw_uid,'gid':identity.pw_gid,
            'mode':oct(current.st_mode & 0o777),'path':str(path),
            'read_write_access':'PASS','repaired':existed and not correct}
