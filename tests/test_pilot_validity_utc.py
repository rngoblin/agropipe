"""Inclusive UTC dates on existing schema, including UTC+4 midnight."""
from datetime import datetime, date, timezone
import os
import sqlite3
import time
import pytest
from server_boundary import multi_case_budget as budget
from test_multi_case_budget import pricing, payload

@pytest.mark.parametrize('tz',['UTC','Asia/Yerevan'])
@pytest.mark.parametrize('instant,valid',[
 ('2026-10-30T19:59:59+00:00',True),
 ('2026-10-30T20:00:00+00:00',True),
 ('2026-10-30T23:59:59.999999+00:00',True),
 ('2026-10-31T00:00:00+00:00',False),
])
def test_existing_ledger_utc_boundary(tmp_path,monkeypatch,tz,instant,valid):
    original_tz=os.environ.get('TZ');os.environ['TZ']=tz;time.tzset()
    class Clock(datetime):
        current=datetime.fromisoformat('2026-10-30T12:00:00+00:00')
        @classmethod
        def now(cls,tz=None):
            assert tz is timezone.utc
            return cls.current
    class NoLocalDate(date):
        @classmethod
        def today(cls):raise AssertionError('local date forbidden for pilot validity')
    monkeypatch.setattr(budget,'datetime',Clock);monkeypatch.setattr(budget,'date',NoLocalDate)
    try:
        ledger=budget.PilotLedger.initialize(tmp_path/'existing.sqlite3',per_case_micro=5_000_000,
            global_micro=30_000_000,valid_until='2026-10-30',owner_decision_sha256='a'*64)
        inode=ledger.path.stat().st_ino
        with sqlite3.connect(ledger.path) as db:before=list(db.iterdump())
        Clock.current=datetime.fromisoformat(instant)
        if tz=='Asia/Yerevan' and instant.startswith('2026-10-30T2'):
            assert Clock.current.astimezone().date()==date(2026,10,31)
        reopened=budget.PilotLedger(ledger.path)
        assert reopened.status(pricing_evidence=pricing())['policy_valid'] is valid
        with reopened._db() as db:
            if valid:assert reopened._policy(db)['valid_until']=='2026-10-30'
            else:
                with pytest.raises(budget.PilotBudgetStop):reopened._policy(db)
        if not valid:
            with pytest.raises(budget.PilotBudgetStop):
                reopened.reserve(case_id='2026-10-28_001',identity_sha256='b'*64,stage='extraction',
                    job_id='job_expired',payload=payload('extraction'),pricing_evidence=pricing())
            with pytest.raises(budget.PilotBudgetStop):
                budget.PilotLedger.initialize(tmp_path/'expired.sqlite3',per_case_micro=5_000_000,
                    global_micro=30_000_000,valid_until='2026-10-30',owner_decision_sha256='a'*64)
        assert ledger.path.stat().st_ino==inode
        with sqlite3.connect(ledger.path) as db:assert list(db.iterdump())==before
    finally:
        if original_tz is None:os.environ.pop('TZ',None)
        else:os.environ['TZ']=original_tz
        time.tzset()
