"""Compatibility mode only; all network transports in these tests are mocks."""
import asyncio
import pytest
import client_access as access
from test_client_access import make_store, issue, activate
from test_webhook_ingress import _store, _client, _post, _message, FakeAPI, _prepare_business_sandbox


def test_open_access_history_unlimited_binding_and_rollback(tmp_path, monkeypatch):
    clock = [1900000000]
    s = make_store(tmp_path, now=lambda: clock[0])
    inv = issue(s)
    activate(s, inv)
    clock[0] += 4000
    with s.db() as db:
        history = [tuple(r) for r in db.execute('SELECT * FROM access_invites')]
    assert not s.can_start('123')
    monkeypatch.setenv('AGROSCAN_ACCESS_MODE', 'open_beta')
    for uid in ('123', '456'):
        assert s.can_start(uid)
        for n in range(25):
            name = f'case-{uid}-{n}'
            first = s.reserve(name, uid, 'a'*64)
            assert s.reserve(name, uid, 'a'*64) == first
            s.begin_execution(name, uid, 'a'*64)
            s.consume(name, uid, 'a'*64)
        assert s.can_start(uid)
    assert len(s.overview()['admissions']) == 50
    with s.db() as db:
        assert tuple(db.execute('SELECT * FROM access_invites WHERE id=?', (inv['id'],)).fetchone()) == history[0]
    with pytest.raises(access.AccessDenied): s.reserve('case-123-0', '456', 'a'*64)
    assert access.requires_client_admission('123')
    monkeypatch.setenv('AGROSCAN_ACCESS_MODE', 'invite_only')
    assert not s.can_start('123') and not s.can_start('456')
    assert not s.check_case('case-123-0', '123', 'a'*64)


@pytest.mark.parametrize('text', ['/start', '/activate bad-code'])
def test_webhook_welcome_dedup_and_authentication(tmp_path, monkeypatch, text):
    import bot
    _prepare_business_sandbox(monkeypatch, tmp_path)
    ingress = _store(tmp_path)
    access.AccessStore(ingress.path).migrate()
    monkeypatch.setenv('AGROPIPE_INGRESS_DB', str(ingress.path))
    monkeypatch.setenv('AGROSCAN_ACCESS_MODE', 'open_beta')
    api = FakeAPI(); client = _client(ingress)
    body = _message('open-beta', user_id=123, text=text)
    assert _post(client, body, secret='forged').status_code == 401
    for _ in range(3): assert _post(client, body).status_code == 200
    while asyncio.run(bot.process_one_ingress_event(ingress, api)): pass
    assert len(api.sent) == 1
    assert 'открытая бета' in str(api.sent)
    assert len(access.AccessStore(ingress.path).overview()['entitlements']) == 1


def test_daily_quota_disabled_only_in_beta(monkeypatch):
    import intake
    monkeypatch.setattr(intake, 'cases_today_for_user', lambda _: 1000)
    monkeypatch.delenv('AGROSCAN_ACCESS_MODE', raising=False)
    assert intake.daily_case_budget('123')['remaining'] == 0
    monkeypatch.setenv('AGROSCAN_ACCESS_MODE', 'open_beta')
    assert intake.daily_case_budget('123')['remaining'] is None
    monkeypatch.setenv('AGROSCAN_ACCESS_MODE', 'typo')
    with pytest.raises(access.AccessDenied): access.enabled()


@pytest.mark.parametrize('scenario', ['success', 'financial_hold'])
def test_open_beta_case_creation_duplicate_and_financial_hold(tmp_path, monkeypatch, reasoning_keys, scenario):
    from test_client_access_e2e import test_client_full_signed_mock_e2e
    test_client_full_signed_mock_e2e(tmp_path, monkeypatch, reasoning_keys, scenario, beta=True)
