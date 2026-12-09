import pytest
from test_autonomous_e2e import run_signed_e2e
from test_v63_runtime import bound

@pytest.mark.parametrize('scenario',['success','restart','provider_timeout','provider_reply_lost','delivery_unknown','revoked_after_admission','privacy'])
def test_beta_full_signed_path(tmp_path,monkeypatch,reasoning_keys,bound,scenario):
    run_signed_e2e(tmp_path,monkeypatch,reasoning_keys,bound,scenario,premium=True,beta_mode=True)
