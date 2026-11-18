"""Separate durable multi-case pilot admission; historical ledger stays independent.

Amounts are integer micro-USD. A reservation remains charged to the global
ceiling until a known usage outcome is durably committed. This is a local
admission bound, not an Anthropic organization hard spending cap.
"""
from __future__ import annotations

from contextlib import contextmanager, nullcontext
from datetime import date, datetime, timezone
from pathlib import Path
import os
import re
import sqlite3

from .first_case_budget import (
    CALCULATION_ID, INPUT_LIMIT, OUTPUTS, PRICE_ID, cost, payload_bound,
    _pricing_evidence,
)


SCHEMA = 1
FUTURE_REASONING_MAX = cost(INPUT_LIMIT, OUTPUTS['reasoning'])
CASE_RE = re.compile(r'[A-Za-z0-9][A-Za-z0-9_.-]{0,127}\Z')
SHA_RE = re.compile(r'[0-9a-f]{64}\Z')


class PilotBudgetStop(ValueError):
    pass


def _safe_file(path: Path) -> None:
    if (not path.is_absolute() or path.is_symlink() or not path.is_file()
            or path.stat().st_mode & 0o077
            or path.parent.is_symlink() or not path.parent.is_dir()
            or path.parent.stat().st_mode & 0o077):
        raise PilotBudgetStop('pilot ledger missing or unsafe')


class PilotLedger:
    def __init__(self, path: Path | str):
        self.path = Path(path)
        _safe_file(self.path)
        with self._db() as db:
            if db.execute('PRAGMA user_version').fetchone()[0] != SCHEMA:
                raise PilotBudgetStop('pilot budget schema mismatch')
            if db.execute('PRAGMA integrity_check').fetchone()[0] != 'ok':
                raise PilotBudgetStop('pilot ledger integrity failure')
            if db.execute('SELECT COUNT(*) FROM policy').fetchone()[0] != 1:
                raise PilotBudgetStop('pilot policy missing')

    @classmethod
    def initialize(
        cls, path: Path | str, *, per_case_micro: int, global_micro: int,
        valid_until: str, owner_decision_sha256: str,
    ) -> 'PilotLedger':
        """Exclusive creation for an externally reviewed/approved policy only."""
        path = Path(path)
        if (not path.is_absolute() or not SHA_RE.fullmatch(owner_decision_sha256)
                or path.parent.is_symlink() or not path.parent.is_dir()
                or path.parent.stat().st_mode & 0o077
                or type(per_case_micro) is not int or type(global_micro) is not int
                or not 0 < per_case_micro <= global_micro
                or date.fromisoformat(valid_until) < datetime.now(timezone.utc).date()):
            raise PilotBudgetStop('invalid or expired pilot policy')
        fd = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
        os.close(fd)
        # On a crash, the incomplete file remains a hard stop, never recreated.
        db = sqlite3.connect(path)
        try:
            db.execute('PRAGMA synchronous=FULL')
            db.executescript('''
                BEGIN IMMEDIATE;
                CREATE TABLE policy(
                    id INTEGER PRIMARY KEY CHECK(id=1),
                    per_case_micro INTEGER NOT NULL, global_micro INTEGER NOT NULL,
                    valid_until TEXT NOT NULL, price_id TEXT NOT NULL,
                    calculation_id TEXT NOT NULL, owner_decision_sha256 TEXT NOT NULL
                );
                CREATE TABLE cases(
                    case_id TEXT PRIMARY KEY, identity_sha256 TEXT NOT NULL,
                    spent_micro INTEGER NOT NULL DEFAULT 0,
                    reserved_micro INTEGER NOT NULL DEFAULT 0,
                    state TEXT NOT NULL
                );
                CREATE TABLE stages(
                    case_id TEXT NOT NULL, stage TEXT NOT NULL,
                    job_id TEXT NOT NULL UNIQUE, payload_sha256 TEXT NOT NULL,
                    input_upper INTEGER NOT NULL, output_max INTEGER NOT NULL,
                    reserved_micro INTEGER NOT NULL, actual_micro INTEGER,
                    input_actual INTEGER, output_actual INTEGER, state TEXT NOT NULL,
                    PRIMARY KEY(case_id, stage),
                    FOREIGN KEY(case_id) REFERENCES cases(case_id)
                );
                CREATE TABLE audit(
                    seq INTEGER PRIMARY KEY AUTOINCREMENT, case_id TEXT NOT NULL,
                    stage TEXT NOT NULL, job_id TEXT NOT NULL, event TEXT NOT NULL,
                    detail TEXT NOT NULL, occurred_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
                );
                PRAGMA user_version=1;
                COMMIT;
            ''')
            db.execute('INSERT INTO policy VALUES(1,?,?,?,?,?,?)', (
                per_case_micro, global_micro, valid_until, PRICE_ID,
                CALCULATION_ID, owner_decision_sha256,
            ))
            db.commit()
        finally:
            db.close()
        return cls(path)

    @contextmanager
    def _db(self):
        db = sqlite3.connect(self.path.as_uri() + '?mode=rw', uri=True, timeout=10)
        try:
            db.row_factory = sqlite3.Row
            db.execute('PRAGMA synchronous=FULL')
            db.execute('PRAGMA foreign_keys=ON')
            yield db
        finally:
            db.close()

    def _policy(self, db):
        row = db.execute('SELECT * FROM policy WHERE id=1').fetchone()
        if (row is None or row['price_id'] != PRICE_ID
                or row['calculation_id'] != CALCULATION_ID
                or date.fromisoformat(row['valid_until']) < datetime.now(timezone.utc).date()):
            raise PilotBudgetStop('pilot pricing policy expired or changed')
        return row

    def status(self, *, pricing_evidence: dict | None = None) -> dict:
        with self._db() as db:
            policy = db.execute('SELECT * FROM policy WHERE id=1').fetchone()
            if policy is None:
                raise PilotBudgetStop('pilot policy missing')
            rows = db.execute('SELECT * FROM cases ORDER BY case_id').fetchall()
            unresolved = db.execute(
                "SELECT COUNT(*) FROM stages WHERE state IN ('RESERVED','DISPATCHING','AMBIGUOUS')"
            ).fetchone()[0]
            spent = sum(r['spent_micro'] for r in rows)
            reserved = sum(r['reserved_micro'] for r in rows)
            policy_valid = (policy['price_id'] == PRICE_ID
                            and policy['calculation_id'] == CALCULATION_ID
                            and date.fromisoformat(policy['valid_until']) >= datetime.now(timezone.utc).date())
            price_ready = False
            if pricing_evidence is not None:
                try:
                    _pricing_evidence(pricing_evidence)
                    price_ready = True
                except Exception:
                    price_ready = False
            return {
                'per_case_micro': policy['per_case_micro'],
                'global_micro': policy['global_micro'],
                'valid_until': policy['valid_until'],
                'price_id': policy['price_id'],
                'policy_valid': policy_valid,
                'pricing_evidence_ready': price_ready,
                'ready': policy_valid and price_ready and unresolved == 0
                         and spent + reserved < policy['global_micro'],
                'unresolved_stages': unresolved,
                'spent_micro': spent,
                'reserved_micro': reserved,
                'cases': [dict(r) for r in rows],
            }

    def reserve(
        self, *, case_id: str, identity_sha256: str, stage: str,
        job_id: str, payload: dict, pricing_evidence: dict,
    ) -> dict:
        if (not CASE_RE.fullmatch(case_id) or not SHA_RE.fullmatch(identity_sha256)
                or not CASE_RE.fullmatch(job_id) or stage not in OUTPUTS):
            raise PilotBudgetStop('invalid pilot identity')
        try:
            _pricing_evidence(pricing_evidence)
        except Exception as exc:
            raise PilotBudgetStop('fresh model and pricing evidence required') from exc
        input_upper, output_max, digest = payload_bound(payload, stage)
        maximum = cost(input_upper, output_max)
        with self._db() as db:
            db.execute('BEGIN IMMEDIATE')
            policy = self._policy(db)
            if db.execute("SELECT 1 FROM stages WHERE state IN ('RESERVED','DISPATCHING','AMBIGUOUS')").fetchone():
                raise PilotBudgetStop('pilot has an unresolved or ambiguous paid stage')
            existing = db.execute('SELECT * FROM cases WHERE case_id=?', (case_id,)).fetchone()
            if stage == 'extraction':
                if existing is not None:
                    raise PilotBudgetStop('case already admitted; automatic retry forbidden')
                case_commitment = maximum + FUTURE_REASONING_MAX
                if case_commitment > policy['per_case_micro']:
                    raise PilotBudgetStop('two-stage case bound exceeds allowance')
                global_used = db.execute(
                    'SELECT COALESCE(SUM(spent_micro+reserved_micro),0) FROM cases'
                ).fetchone()[0]
                if global_used + case_commitment > policy['global_micro']:
                    raise PilotBudgetStop('global pilot budget exhausted')
                db.execute('INSERT INTO cases VALUES(?,?,?,?,?)', (
                    case_id, identity_sha256, 0, case_commitment, 'EXTRACTION_RESERVED',
                ))
            else:
                if (existing is None or existing['identity_sha256'] != identity_sha256
                        or existing['state'] != 'EXTRACTION_ACCEPTED'):
                    raise PilotBudgetStop('reasoning requires accepted extraction and same recipient')
                if (existing['spent_micro'] + maximum > policy['per_case_micro']
                        or maximum > existing['reserved_micro']):
                    raise PilotBudgetStop('remaining case admission insufficient')
                db.execute('UPDATE cases SET reserved_micro=?, state=? WHERE case_id=?',
                           (maximum, 'REASONING_RESERVED', case_id))
            db.execute('INSERT INTO stages VALUES(?,?,?,?,?,?,?,?,?,?,?)', (
                case_id, stage, job_id, digest, input_upper, output_max,
                maximum, None, None, None, 'RESERVED',
            ))
            db.execute('INSERT INTO audit(case_id,stage,job_id,event,detail) VALUES(?,?,?,?,?)',
                       (case_id, stage, job_id, 'RESERVED', digest))
            db.commit()
        return {'case_id': case_id, 'stage': stage, 'job_id': job_id,
                'payload_sha256': digest, 'reserve_micro': maximum}

    def mark_dispatch(self, *, job_id: str, payload_sha256: str) -> None:
        """Must be durably committed immediately before the one SDK call."""
        with self._db() as db:
            db.execute('BEGIN IMMEDIATE')
            row = db.execute('SELECT * FROM stages WHERE job_id=?', (job_id,)).fetchone()
            if row is None or row['state'] != 'RESERVED' or row['payload_sha256'] != payload_sha256:
                raise PilotBudgetStop('dispatch was already consumed or identity changed')
            db.execute("UPDATE stages SET state='DISPATCHING' WHERE job_id=?", (job_id,))
            db.execute('INSERT INTO audit(case_id,stage,job_id,event,detail) VALUES(?,?,?,?,?)',
                       (row['case_id'], row['stage'], job_id, 'DISPATCHING', payload_sha256))
            db.commit()

    def settle(self, *, job_id: str, input_tokens: int, output_tokens: int,
               accepted: bool) -> dict:
        if type(accepted) is not bool:
            raise PilotBudgetStop('unknown acceptance state')
        actual = cost(input_tokens, output_tokens)
        with self._db() as db:
            db.execute('BEGIN IMMEDIATE')
            self._policy(db)
            row = db.execute('SELECT * FROM stages WHERE job_id=?', (job_id,)).fetchone()
            if (row is None or row['state'] != 'DISPATCHING'
                    or input_tokens > row['input_upper']
                    or output_tokens > row['output_max']
                    or actual > row['reserved_micro']):
                raise PilotBudgetStop('unknown, duplicate or over-bound provider usage')
            case = db.execute('SELECT * FROM cases WHERE case_id=?', (row['case_id'],)).fetchone()
            if row['stage'] == 'extraction' and accepted:
                reserved = FUTURE_REASONING_MAX
                state = 'EXTRACTION_ACCEPTED'
            else:
                reserved = 0
                state = 'COMPLETE' if accepted else 'STOPPED'
            db.execute('UPDATE stages SET actual_micro=?,input_actual=?,output_actual=?,state=? WHERE job_id=?',
                       (actual, input_tokens, output_tokens, 'ACCEPTED' if accepted else 'FAILED', job_id))
            db.execute('UPDATE cases SET spent_micro=?,reserved_micro=?,state=? WHERE case_id=?',
                       (case['spent_micro']+actual, reserved, state, row['case_id']))
            db.execute('INSERT INTO audit(case_id,stage,job_id,event,detail) VALUES(?,?,?,?,?)',
                       (row['case_id'], row['stage'], job_id,
                        'ACCEPTED' if accepted else 'FAILED', str(actual)))
            db.commit()
        return {'actual_micro': actual, 'remaining_case_micro':
                self.status()['per_case_micro']-case['spent_micro']-actual}

    def settle_response(self, *, job_id: str, response, accepted: bool) -> dict:
        """Account only a known no-cache usage partition; otherwise stop.

        Raw provider content is never written to this ledger. The caller must
        validate the model output before passing its acceptance decision.
        """
        def field(obj, name):
            return obj.get(name) if isinstance(obj, dict) else getattr(obj, name, None)

        usage = field(response, 'usage')
        input_tokens = field(usage, 'input_tokens')
        output_tokens = field(usage, 'output_tokens')
        cache_read = field(usage, 'cache_read_input_tokens')
        cache_write = field(usage, 'cache_creation_input_tokens')
        if (type(input_tokens) is not int or type(output_tokens) is not int
                or input_tokens < 0 or output_tokens < 0
                or cache_read not in (None, 0) or cache_write not in (None, 0)):
            self.ambiguous(job_id=job_id, reason='unknown_or_unpriced_usage')
            raise PilotBudgetStop('provider usage is unknown or has unpriced cache tokens')
        try:
            return self.settle(job_id=job_id, input_tokens=input_tokens,
                               output_tokens=output_tokens, accepted=accepted)
        except PilotBudgetStop:
            self.ambiguous(job_id=job_id, reason='usage_exceeds_admission')
            raise

    def ambiguous(self, *, job_id: str, reason: str) -> None:
        if not reason or len(reason) > 100:
            raise PilotBudgetStop('bounded ambiguity category required')
        with self._db() as db:
            db.execute('BEGIN IMMEDIATE')
            row = db.execute('SELECT * FROM stages WHERE job_id=?', (job_id,)).fetchone()
            if row is None or row['state'] not in {'RESERVED', 'DISPATCHING'}:
                raise PilotBudgetStop('no unresolved stage')
            db.execute("UPDATE stages SET state='AMBIGUOUS' WHERE job_id=?", (job_id,))
            # Keep the full commitment as risk. Any further paid dispatch is
            # blocked until the ambiguous outcome is reviewed and reconciled.
            db.execute("UPDATE cases SET state='AMBIGUOUS' WHERE case_id=?", (row['case_id'],))
            db.execute('INSERT INTO audit(case_id,stage,job_id,event,detail) VALUES(?,?,?,?,?)',
                       (row['case_id'], row['stage'], job_id, 'AMBIGUOUS', reason))
            db.commit()


class PilotSDKGate:
    """One-shot final SDK boundary for an already reserved pilot stage.

    The caller must validate the response and call ``settle`` with known usage.
    A crash after the network call leaves DISPATCHING durable, which blocks any
    further pilot dispatch until an operator has reconciled the outcome.
    """

    def __init__(self, client, ledger: PilotLedger, reservation: dict, stage: str):
        self.client = client
        self.ledger = ledger
        self.reservation = reservation
        self.stage = stage

    def create(self, **payload):
        _, _, digest = payload_bound(payload, self.stage)
        if digest != self.reservation['payload_sha256']:
            raise PilotBudgetStop('SDK payload differs from reserved request')
        job_id = self.reservation['job_id']
        self.ledger.mark_dispatch(job_id=job_id, payload_sha256=digest)
        try:
            # No client-side or application retry is allowed at this boundary.
            return self.client.with_options(max_retries=0).messages.create(**payload)
        except BaseException:
            self.ledger.ambiguous(job_id=job_id, reason='sdk_outcome_unknown')
            raise


class RoutedPilotBudget:
    """Attach the independent pilot ledger to the existing routed SDK call."""

    def __init__(self, path: Path | str, pricing_evidence_path: Path | str,
                 owner_decision_sha256: str):
        self.accounting_mode = os.environ.get('AGROPIPE_COST_ACCOUNTING_MODE', 'pilot')
        if self.accounting_mode not in {'pilot', 'observe-v1', 'production-v1'}:
            raise PilotBudgetStop('unknown accounting mode')
        if self.accounting_mode in {'observe-v1', 'production-v1'}:
            from .cost_accounting import AccountingLedger
            self.ledger = AccountingLedger(path, production=self.accounting_mode == 'production-v1')
        else:
            self.ledger = PilotLedger(path)
        self.pricing_evidence_path = Path(pricing_evidence_path)
        required = os.environ.get('AGROPIPE_PRICING_REFRESH_REQUIRED', '0')
        if required not in {'0', '1'}:
            raise PilotBudgetStop('invalid pricing refresh configuration')
        self.pricing_lifecycle = None
        if required == '1':
            if self.accounting_mode != 'production-v1':
                raise PilotBudgetStop('pricing lifecycle requires production-v1')
            from .pricing_refresh import PricingLifecycle
            snapshot_path = os.environ.get('AGROPIPE_PRICING_SNAPSHOT')
            snapshot_sha = os.environ.get('AGROPIPE_PRICING_SNAPSHOT_APPROVED_SHA256')
            if bool(snapshot_path) != bool(snapshot_sha):
                raise PilotBudgetStop('incomplete approved snapshot binding')
            self.pricing_lifecycle = PricingLifecycle(self.pricing_evidence_path,
                snapshot_path=snapshot_path, approved_snapshot_sha256=snapshot_sha)
            if snapshot_path:
                self.ledger.approved_pricing_validator = self.pricing_lifecycle.approved_evidence
        if not SHA_RE.fullmatch(owner_decision_sha256):
            raise PilotBudgetStop('approved pilot decision digest required')
        with self.ledger._db() as db:
            row = (self.ledger._policy(db) if self.accounting_mode == 'production-v1' else db.execute('SELECT owner_decision_sha256 FROM policy WHERE id=1').fetchone())
            if row is None or row['owner_decision_sha256'] != owner_decision_sha256:
                raise PilotBudgetStop('pilot decision digest mismatch')
        # Startup validates identity/shape; expiry is an admission condition.
        self._pricing_evidence(allow_expired=True)
        status = self.ledger.status()
        if self.accounting_mode == 'pilot' and (status['per_case_micro'] != 5_000_000 or status['global_micro'] != 30_000_000):
            raise PilotBudgetStop('pilot allowance differs from approved $5/$30 policy')

    def _pricing_evidence(self, *, allow_expired=False) -> dict:
        path = self.pricing_evidence_path
        if self.accounting_mode in {'observe-v1', 'production-v1'}:
            # Missing/unparseable prices are explicit unknown cost, not free calls.
            if not path.is_absolute() or path.is_symlink() or (path.exists() and (not path.is_file() or path.stat().st_mode & 0o077 or path.stat().st_size > 4096)):
                raise PilotBudgetStop('unsafe pricing evidence')
            try:
                import json
                raw = path.read_bytes()
                value = json.loads(raw)
                required = os.environ.get('AGROPIPE_PRICING_REFRESH_REQUIRED', '0')
                if required not in {'0', '1'}:
                    return {}
                if required == '1' and not allow_expired:
                    lifecycle = getattr(self, 'pricing_lifecycle', None)
                    if lifecycle is None or not lifecycle.admission(raw):
                        return {}
                return value if isinstance(value, dict) else {}
            except (OSError, ValueError):
                return {}
        if (not path.is_absolute() or path.is_symlink() or not path.is_file()
                or path.stat().st_mode & 0o077 or path.stat().st_size > 4096):
            raise PilotBudgetStop('protected pricing evidence unavailable')
        try:
            import json
            evidence = json.loads(path.read_text(encoding='utf-8'))
            _pricing_evidence(evidence, allow_expired=allow_expired)
        except Exception as exc:
            raise PilotBudgetStop('fresh pricing evidence unavailable') from exc
        return evidence

    def readiness(self) -> dict:
        result = self.ledger.status(pricing_evidence=self._pricing_evidence())
        if self.pricing_lifecycle is not None:
            result['pricing_lifecycle'] = self.pricing_lifecycle.status()
            if not result.get('pricing_evidence_ready'):
                result['pricing_action'] = 'Review approved snapshot deadline, identity and Models access; paid dispatch remains blocked.'
        return result

    def bind_test_authorization(self, job, *, already_registered):
        from .test_authorization_budget import is_test,bind_job,single_case
        from . import beta_budget
        with self.ledger._db() as db:beta=beta_budget.grant(db,check_time=False)
        if beta:beta_budget.claim(self.ledger,job,already_registered=already_registered)
        else:
            from .showcase_budget import claim
            claim(self.ledger,job,already_registered=already_registered)
        with self.ledger._db() as db: scoped=single_case(db,job.pilot_case_id)
        if is_test(job.pilot_case_id) or scoped:
            if self.accounting_mode!='production-v1':
                raise PilotBudgetStop('test authorization requires production-v1')
            bind_job(self.ledger,job,already_registered=already_registered)

    def bind(self, plan, job, *, a_keys=None):
        from llm_execution.anthropic_provider import AnthropicProvider
        from .first_case_budget import MODEL, case_correlation
        from llm_execution.openai_provider import OpenAIProvider
        if type(plan.provider) is OpenAIProvider:
            from .openai_financial import MODEL as OPENAI_MODEL,OpenAIPilotClient
            if (self.accounting_mode!='production-v1' or plan.provider.model_name!=OPENAI_MODEL
                or plan.profile.retry_max_attempts!=1 or plan.profile.sdk_max_retries!=0
                or job.attempt_number!=1 or job.correlation_id!=case_correlation(job.pilot_case_id)
                or job.route.compatibility.job_protocol!='1.3'):
                raise PilotBudgetStop('OpenAI production route/retry mismatch')
            self.bind_test_authorization(job,already_registered=True)
            scope=self.ledger.scoped_admission(job.pilot_case_id)
            if not scope or scope['provider']!='openai':raise PilotBudgetStop('OpenAI scoped grant required')
            client=plan.provider._client_for_request(plan.profile.sdk_timeout_seconds)
            binding=OpenAIPilotClient(client,self.ledger,job)
            plan.provider._client_holder=[binding]
            return binding
        if (type(plan.provider) is not AnthropicProvider or plan.provider.model_name != MODEL
                or plan.profile.retry_max_attempts != 1 or plan.profile.sdk_max_retries != 0
                or job.attempt_number != 1 or job.correlation_id != case_correlation(job.pilot_case_id)
                or job.route.compatibility.job_protocol != '1.3'):
            raise PilotBudgetStop('pilot route, case identity or retry profile mismatch')
        self.bind_test_authorization(job,already_registered=True)
        client = plan.provider._client_for_request(plan.profile.sdk_timeout_seconds)
        ledger = self.ledger
        if self.accounting_mode == 'observe-v1':
            from .reasoning_recovery_budget import for_job
            ledger = for_job(ledger, job, a_keys=a_keys)
        binding = RoutedPilotClient(client, ledger, job, self._pricing_evidence(),
                                    pricing_loader=self._pricing_evidence,
                                    pricing_guard=(self.pricing_lifecycle.dispatch_guard
                                                   if self.pricing_lifecycle is not None else None))
        plan.provider._client_holder = [binding]
        return binding


class RoutedPilotClient:
    """One shared state across Anthropic with_options wrappers for this job."""

    def __init__(self, client, ledger: PilotLedger, job, pricing_evidence,
                 state=None, pricing_loader=None, pricing_guard=None):
        self.pricing_guard = pricing_guard
        self.pricing_loader = pricing_loader
        self.client = client
        self.ledger = ledger
        self.job = job
        self.pricing_evidence = pricing_evidence
        self.state = state if state is not None else {'response': None, 'dispatched': False}
        self.messages = self

    def with_options(self, **options):
        if options.get('max_retries') != 0 or set(options) - {'timeout', 'max_retries'}:
            raise PilotBudgetStop('SDK retries or options differ from reviewed profile')
        return RoutedPilotClient(self.client.with_options(**options), self.ledger,
                                 self.job, self.pricing_evidence, self.state, self.pricing_loader, self.pricing_guard)

    def create(self, **payload):
        from .deployment_readiness import reject_paid_dispatch
        scope=(self.ledger.scoped_admission(self.job.pilot_case_id) if hasattr(self.ledger,'scoped_admission') else None)
        if not scope:reject_paid_dispatch()
        guard = self.pricing_guard() if self.pricing_guard is not None and not scope else nullcontext()
        with guard:
            if self.state['dispatched']:
                raise PilotBudgetStop('duplicate pilot SDK dispatch')
            if self.pricing_loader is not None:
                self.pricing_evidence = self.pricing_loader()
            reservation = self.ledger.reserve(
                case_id=self.job.pilot_case_id,
                identity_sha256=self.job.pilot_sender_commitment.removeprefix('sha256:'),
                stage=self.job.stage.value, job_id=self.job.job_id,
                payload=payload, pricing_evidence=self.pricing_evidence,
            )
            self.ledger.mark_dispatch(job_id=self.job.job_id,
                                      payload_sha256=reservation['payload_sha256'])
            self.state['dispatched'] = True
            try:
                response = self.client.messages.create(**payload)
            except BaseException:
                self.ledger.ambiguous(job_id=self.job.job_id, reason='sdk_outcome_unknown')
                raise
            self.state['response'] = response
            return response

    def finish(self, accepted: bool) -> None:
        if not self.state['dispatched']:
            return
        response = self.state['response']
        if response is None:
            # The ambiguous reservation remains durable for manual reconciliation.
            return
        self.ledger.settle_response(job_id=self.job.job_id, response=response,
                                    accepted=accepted)
        self.state['response'] = None
