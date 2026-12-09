import hashlib,json
from pathlib import Path
import pytest
from saved_reasoning_review import review_saved_reasoning
from server_boundary.privacy import ResultPrivacyError
pytestmark=pytest.mark.fast
FIXTURE=Path(__file__).parents[1]/'fixtures/reasoning_nut_saratov.json'


def test_retained_result_offline_without_provider(tmp_path,monkeypatch):
    import socket
    monkeypatch.setattr(socket,'socket',lambda *a,**k:pytest.fail('network forbidden'))
    p=tmp_path/'saved.json';p.write_bytes(FIXTURE.read_bytes());before=p.read_bytes()
    r=review_saved_reasoning(p,expected_sha256='sha256:'+hashlib.sha256(before).hexdigest())
    assert r['paid_calls']==0 and not r['production_import_authorized'] and p.read_bytes()==before


def test_current_case_missing_output_and_hash_fail_closed(tmp_path):
    with pytest.raises(ValueError,match='checksum unavailable'):review_saved_reasoning(tmp_path/'missing',expected_sha256=None)
    with pytest.raises(ValueError,match='unavailable'):review_saved_reasoning(tmp_path/'missing',expected_sha256='sha256:'+'a'*64)


def test_tamper_or_private_result_never_publish(tmp_path):
    p=tmp_path/'saved.json';p.write_bytes(FIXTURE.read_bytes())
    with pytest.raises(ValueError,match='mismatch'):review_saved_reasoning(p,expected_sha256='sha256:'+'a'*64)
    data=json.loads(p.read_text());data['gaps']['items'].append('Кировский район');p.write_text(json.dumps(data))
    with pytest.raises(ResultPrivacyError):review_saved_reasoning(p,expected_sha256='sha256:'+hashlib.sha256(p.read_bytes()).hexdigest())
    assert not list(tmp_path.glob('*.pdf'))
