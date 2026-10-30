"""Real HTTP/readiness and real budget guards; synthetic local ledger only."""
from datetime import date, datetime, timedelta, timezone
from http.client import HTTPConnection
from http.server import HTTPServer
from types import SimpleNamespace
import json
import sqlite3
import threading

import pytest
from server_boundary import b_service
from server_boundary.limits import BoundaryLimits
from server_boundary.multi_case_budget import PilotLedger, PilotBudgetStop, RoutedPilotBudget
from server_boundary.network_server import BoundaryApplication, BoundaryRequestHandler
from test_multi_case_budget import pricing, payload

@pytest.mark.parametrize('failure', ['pricing', 'validity', 'healthy', 'sensitive_error'])
def test_http_readiness_budget_admission(tmp_path, monkeypatch, failure, reasoning_keys):
    ledger = PilotLedger.initialize(tmp_path/'pilot.sqlite3', per_case_micro=5_000_000,
        global_micro=30_000_000, valid_until=(date.today()+timedelta(days=1)).isoformat(),
        owner_decision_sha256='a'*64)
    evidence=tmp_path/'pricing.json'; evidence.write_text(json.dumps(pricing())); evidence.chmod(0o600)
    budget=RoutedPilotBudget(ledger.path, evidence, 'a'*64)
    if failure=='pricing':
        stale=pricing(); stale['verified_at_utc']=(datetime.now(timezone.utc)-timedelta(hours=25)).isoformat()
        evidence.write_text(json.dumps(stale))
    if failure=='validity':
        with sqlite3.connect(ledger.path) as db:
            db.execute('UPDATE policy SET valid_until=?',((date.today()-timedelta(days=1)).isoformat(),))
    # A fresh object models a cold start after the evidence/policy expired.
    budget=RoutedPilotBudget(ledger.path, evidence, 'a'*64)
    if failure=='sensitive_error':
        def fail(): raise PilotBudgetStop('SECRET_TOKEN private/path owner@example.test')
        monkeypatch.setattr(budget,'readiness',fail)
    monkeypatch.setattr(b_service,'_runtime_readiness',lambda *args: dict(ok=True,database={},directories='ready',free_bytes=1000000))
    limits=BoundaryLimits(); config=SimpleNamespace(limits=limits,expected_release_sha='a'*40)
    routes={'test':SimpleNamespace(verify=lambda **kw: dict(available=True,compatible=True))}
    store=SimpleNamespace(ready=lambda:True,SCHEMA_VERSION=2)
    service=SimpleNamespace(state_store=store,provider=SimpleNamespace(provider_name='fake'),routes=routes)
    app=BoundaryApplication(service,limits,readiness_check=lambda:b_service._routed_readiness(config,store,routes,pilot_budget=budget))
    server=HTTPServer(('127.0.0.1',0),BoundaryRequestHandler);server.application=app
    thread=threading.Thread(target=server.serve_forever,daemon=True);thread.start()
    with sqlite3.connect(ledger.path) as db: before=list(db.iterdump())
    try:
        for path,expected in [('/health/live',200),('/health/ready',200 if failure=='healthy' else 503)]:
            c=HTTPConnection(*server.server_address,timeout=3);c.request('GET',path);response=c.getresponse();raw=response.read();c.close()
            assert response.status==expected
            result=json.loads(raw)
            assert b'SECRET_TOKEN' not in raw and b'private/path' not in raw and b'owner@example' not in raw
            if path.endswith('ready') and failure!='healthy':
                assert result['status']=='not_ready' and result['pilot_budget']['ready'] is False
                assert result['pilot_budget']['reason']==('pilot_policy_invalid' if failure=='validity' else 'pilot_budget_guard_failed')
        if failure in {'pricing','validity'}:
            with pytest.raises(PilotBudgetStop):
                ledger.reserve(case_id='2026-10-28_001',identity_sha256='b'*64,stage='extraction',job_id='job_no_dispatch',payload=payload('extraction'),pricing_evidence=json.loads(evidence.read_text()))
        with sqlite3.connect(ledger.path) as db: assert list(db.iterdump())==before
    finally:
        server.shutdown();server.server_close();thread.join();app.close()

@pytest.mark.parametrize('failure', ['pricing', 'validity'])
def test_main_cold_start_reaches_http_server(tmp_path, monkeypatch, failure):
    """Exercise main's startup status path, not just the readiness callback."""
    from server_boundary import b_routes, first_case_budget
    ledger=PilotLedger.initialize(tmp_path/'pilot.sqlite3',per_case_micro=5_000_000,
        global_micro=30_000_000,valid_until=(datetime.now(timezone.utc).date()+timedelta(days=1)).isoformat(),owner_decision_sha256='a'*64)
    value=pricing()
    if failure=='pricing':value['verified_at_utc']=(datetime.now(timezone.utc)-timedelta(hours=25)).isoformat()
    else:
        with sqlite3.connect(ledger.path) as db:db.execute("UPDATE policy SET valid_until='2020-01-01'")
    evidence=tmp_path/'pricing.json';evidence.write_text(json.dumps(value));evidence.chmod(0o600)
    limits=BoundaryLimits(max_concurrent_jobs=1,max_pending_jobs=0)
    config=SimpleNamespace(port=8444,limits=limits,signing_key_id='b-owner-test-fixture',
        a_verification_keys={'a-owner-test-fixture':b'a'*32},database_path=tmp_path/'jobs.sqlite',
        expected_release_sha='b'*40,provider_name='anthropic',signing_secret=b'b'*32,
        temporary_root=tmp_path/'temp',execution_profile='owner-test',mock_delay_seconds=0,
        host='127.0.0.1',tls_certificate=None,tls_private_key=None,tls_client_ca=None)
    routes={'route':SimpleNamespace(route=SimpleNamespace(compatibility=SimpleNamespace(job_protocol='1.3'),readiness=lambda:{}))}
    monkeypatch.setenv('AGROPIPE_B_ROUTE_CATALOG',str(tmp_path/'catalog.json'))
    monkeypatch.delenv('AGROPIPE_R10_BUDGET_DB',raising=False)
    monkeypatch.setenv('AGROPIPE_PILOT_BUDGET_DB',str(ledger.path))
    monkeypatch.setenv('AGROPIPE_PILOT_PRICING_EVIDENCE',str(evidence))
    monkeypatch.setenv('AGROPIPE_PILOT_DECISION_SHA256','a'*64)
    monkeypatch.setattr(b_service,'_runtime_config',lambda:config)
    monkeypatch.setattr(b_service,'_validate_runtime_paths',lambda _: {})
    monkeypatch.setattr(b_service,'_safe_config_status',lambda *a:{})
    monkeypatch.setattr(b_routes,'load_catalog',lambda *a,**k:routes)
    monkeypatch.setattr(first_case_budget,'require_runtime_ledger',lambda *a:None)
    monkeypatch.setattr(b_service,'_cleanup_stale_temporary',lambda *a:0)
    monkeypatch.setattr(b_service,'_build_provider',lambda *a:SimpleNamespace(provider_name='fake',model_name='fake'))
    monkeypatch.setattr(b_service,'ServerBService',lambda **k:SimpleNamespace(maintenance=lambda:{}))
    monkeypatch.setattr(b_service,'BoundaryApplication',lambda *a,**k:None)
    served=[]
    monkeypatch.setattr(b_service,'create_mtls_server',lambda **k:SimpleNamespace(server_close=lambda:None))
    monkeypatch.setattr(b_service,'serve_until_idle',lambda *a,**k:served.append(True))
    with sqlite3.connect(ledger.path) as db:before=list(db.iterdump())
    assert b_service.main(['serve'])==0 and served==[True]
    with sqlite3.connect(config.database_path) as db:
        assert db.execute('SELECT count(*) FROM jobs').fetchone()[0]==0
        assert db.execute('SELECT count(*) FROM attempts').fetchone()[0]==0
    with sqlite3.connect(ledger.path) as db:assert list(db.iterdump())==before
