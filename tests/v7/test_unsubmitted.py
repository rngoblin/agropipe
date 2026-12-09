from pathlib import Path
import tempfile
import sqlite3
from unittest import TestCase
from unittest.mock import patch
from dataclasses import replace
from types import SimpleNamespace
import httpx
from agroscan_v7 import access,budget,lifecycle,unsubmitted,technical_recovery
from agroscan_v7.fixtures import synthetic_case,envelope
from agroscan_v7.pipeline import Pipeline,inference_request
from agroscan_v7.provider import QwenConfig,QwenProvider
from agroscan_v7.store import Store,Conflict
from test_working_differential import evidence


class UnsubmittedTests(TestCase):
    def setUp(self):
        tmp=tempfile.TemporaryDirectory();self.addCleanup(tmp.cleanup)
        self.store=Store.create(Path(tmp.name).resolve()/'data.sqlite',now=lambda:1000)
        self.cfg=QwenConfig();budget.authorize_offline(self.store,budget.OfflinePolicy(self.cfg.digest,2000))
        self.case=self.store.accept(source='test',message_id='preflight',payload=synthetic_case())
        grant=access.issue(self.store,lifecycle.Actor('test','admin'),'10001',quota=2,expires=2000)
        with self.store.db(write=True) as db: db.execute('INSERT INTO admissions VALUES(?,?,?)',(self.case,grant['id'],'10001'))
        n,o,r,g=evidence();self.n=n;self.o=o
        provider=QwenProvider(self.cfg,transport=httpx.MockTransport(lambda req:httpx.Response(200,json=envelope(o))))
        self.runner=Pipeline(self.store,provider)
        with patch('agroscan_v7.pipeline.normalize',return_value=n):
            self.runner.run_once();self.runner.run_once()
        self.job=self.store.claim(lease_seconds=self.cfg.request_window_seconds+30)
        n=self.store.checkpoint(self.case,'NORMALIZING')
        request,*_=inference_request(self.cfg,n,accepted=o)
        self.request=request
        budget.reserve(self.store,self.job['lease'],request,self.cfg,live=False)

    def interrupt(self,dispatched=False):
        if dispatched: budget.dispatch(self.store,self.job['lease'],self.request,self.cfg,live=False)
        self.store.fail(self.job['lease'])
        with self.store.db(write=True) as db: db.execute('UPDATE controls SET inference_hold=1,delivery_hold=1')

    def test_proof_clears_only_false_unknown_and_preserves_history_and_reserve(self):
        self.interrupt()
        with self.store.db() as db:
            before=[tuple(r) for r in db.execute('SELECT * FROM call_settlements')]
        retained=budget.summary(self.store)['retained_exposure_micro']
        self.assertGreater(budget.summary(self.store)['unknown_micro'],0)
        self.assertEqual(unsubmitted.record(self.store,self.case,'10001'),self.job['id'])
        self.assertEqual(budget.summary(self.store)['unknown_micro'],0)
        self.assertEqual(budget.summary(self.store)['retained_exposure_micro'],retained)
        with self.store.db() as db:
            self.assertEqual(before,[tuple(r) for r in db.execute('SELECT * FROM call_settlements')])
            self.assertEqual(unsubmitted.voided_jobs(db),{self.job['id']})
        with self.assertRaises(sqlite3.IntegrityError),self.store.db(write=True) as db:
            db.execute('INSERT INTO dispatch_receipts VALUES(?,?,?)',(self.job['id'],self.request.digest,1000))
        with self.assertRaises(sqlite3.IntegrityError),self.store.db(write=True) as db:
            db.execute('DELETE FROM unsubmitted_proofs')

    def test_dispatched_or_received_requests_cannot_be_cancelled(self):
        self.interrupt(dispatched=True)
        with self.assertRaisesRegex(Conflict,'proof'): unsubmitted.record(self.store,self.case,'10001')
        self.assertGreater(budget.summary(self.store)['unknown_micro'],0)

    def test_received_sidecar_prevents_proof_even_without_dispatch(self):
        self.interrupt();root=self.store.path.parent/'response-diagnostics';root.mkdir(exist_ok=True)
        (root/(self.job['attempt_id']+'.receipt.json')).write_text('{}')
        with self.assertRaisesRegex(Conflict,'receipt'): unsubmitted.record(self.store,self.case,'10001')

    def test_before_claim_balance_lag_creates_no_attempt_or_reservation(self):
        # Put a distinct inference job in READY without an existing call.
        self.interrupt();unsubmitted.record(self.store,self.case,'10001')
        with self.store.db(write=True) as db:
            db.execute('UPDATE controls SET inference_hold=0,delivery_hold=0')
            self.store._job(db,self.case,'REASONING',cycle=1)
            db.execute("UPDATE cases SET state='REASONING' WHERE id=?",(self.case,))
            attempts=db.execute('SELECT count(*) FROM attempts').fetchone()[0]
            calls=db.execute('SELECT count(*) FROM provider_calls').fetchone()[0]
        self.runner.provider.live=True
        with patch('agroscan_v7.budget.policy_for',return_value=SimpleNamespace(scope='closed_pilot')), \
             patch('agroscan_v7.closed_e2e.verify_billing',side_effect=budget.FinancialHold('closed_e2e_provider_budget_unconfirmed')):
            self.assertFalse(self.runner.run_once())
        with self.store.db() as db:
            self.assertEqual(db.execute('SELECT count(*) FROM attempts').fetchone()[0],attempts)
            self.assertEqual(db.execute('SELECT count(*) FROM provider_calls').fetchone()[0],calls)

    def test_continuation_reuses_observations_and_cannot_queue_twice(self):
        self.interrupt();unsubmitted.record(self.store,self.case,'10001')
        with self.store.db() as db: original=budget.policy_for(db); policy=replace(original,scope='closed_pilot',max_calls=6,case_micro=original.global_micro,external_headroom_micro=original.global_micro)
        binding={'identity':'10001','charged':1,'error':None,'pending':None,'remote_id':'crm-case'}
        with patch('agroscan_v7.budget.policy_for',return_value=policy),patch('agroscan_v7.budget.require_worker_authority'),patch('agroscan_v7.commercial.binding_for',return_value=binding),patch('agroscan_v7.intake.latest_input',return_value={'same':1}),patch('agroscan_v7.intake.analysis_input',return_value={'same':1}):
            new=unsubmitted.schedule(self.store,self.case,'10001',self.cfg)
            self.assertNotEqual(new,self.job['id'])
            self.assertEqual(self.store.checkpoint(self.case,'OBSERVING',cycle=1),self.store.checkpoint(self.case,'OBSERVING',cycle=0))
            with self.assertRaisesRegex(Conflict,'already_resumed'): unsubmitted.schedule(self.store,self.case,'10001',self.cfg)

    def test_worker_can_mark_a_proven_pre_dispatch_hold_without_stopping_the_pilot(self):
        self.store.fail(self.job['lease'])
        with self.assertRaisesRegex(Conflict,'requires_holds'):
            unsubmitted.record(self.store,self.case,'10001')
        unsubmitted.record(self.store,self.case,'10001',worker=True)
        self.assertEqual(self.store.inspect(self.case)['state'],'BLOCKED')
        self.assertEqual(budget.summary(self.store)['unknown_micro'],0)
        with self.store.db() as db:
            self.assertEqual(tuple(db.execute('SELECT inference_hold,delivery_hold FROM controls').fetchone()),(0,1))
