"""Explicit-only native suite: base test discovery does not import optional SDKs."""
import json
import os
from pathlib import Path
import socket
import sys
import pytest
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from harness import COUNTS, loopback


@pytest.fixture(autouse=True)
def deny_external_network(monkeypatch):
    connect, resolve = socket.socket.connect, socket.getaddrinfo
    def guarded_connect(self,address):
        if isinstance(address,tuple) and not loopback(address[0]):
            COUNTS['blocked_non_loopback'] += 1
            raise RuntimeError('non-loopback socket rejected')
        return connect(self,address)
    def guarded_resolve(host,*args,**kwargs):
        if not loopback(host):
            COUNTS['blocked_non_loopback'] += 1
            raise RuntimeError('non-loopback DNS rejected')
        return resolve(host,*args,**kwargs)
    monkeypatch.setattr(socket.socket,'connect',guarded_connect)
    monkeypatch.setattr(socket,'getaddrinfo',guarded_resolve)
    for name in ('OPENAI_LOG','ANTHROPIC_LOG'):
        monkeypatch.delenv(name,raising=False)
    monkeypatch.setenv('OPENAI_API_KEY','')
    monkeypatch.setenv('ANTHROPIC_API_KEY','')


def pytest_sessionfinish(session,exitstatus):
    path=os.environ.get('R07_NETWORK_EVIDENCE')
    if path:
        Path(path).write_text(json.dumps(COUNTS,indent=2)+'\n')
