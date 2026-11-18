"""Legacy native teardown is confined; failures never publish partial output."""
import signal
import subprocess
import sys
from types import SimpleNamespace
import pytest
from template import pdf_worker


def test_native_worker_crash_is_contained(monkeypatch,tmp_path):
    original=subprocess.run
    def killed(*args,**kwargs):
        return original([sys.executable,'-c','import os,signal;os.kill(os.getpid(),signal.SIGTERM)'],
                        stdout=subprocess.PIPE,stderr=subprocess.PIPE)
    monkeypatch.setattr(pdf_worker.subprocess,'run',killed)
    with pytest.raises(pdf_worker.NativeRenderError,match='failed'):
        pdf_worker.render_html('<p>synthetic</p>',tmp_path)
    assert not list(tmp_path.iterdir())


@pytest.mark.parametrize('failure',['invalid','timeout'])
def test_native_worker_invalid_or_timeout_no_artifact(monkeypatch,tmp_path,failure):
    def failed(*args,**kwargs):
        if failure=='timeout':raise subprocess.TimeoutExpired(args[0],120)
        return SimpleNamespace(returncode=0,stdout=b'%PDF-partial')
    monkeypatch.setattr(pdf_worker.subprocess,'run',failed)
    with pytest.raises(pdf_worker.NativeRenderError):pdf_worker.render_html('<p>x</p>',tmp_path)
    assert not list(tmp_path.iterdir())
