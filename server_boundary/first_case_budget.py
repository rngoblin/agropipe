"""R10: one-case admission at the final Anthropic SDK boundary.

No credentials/content in the ledger. Money is integer micro-USD. Reservations
are committed before SDK dispatch and are never automatically released/retried.
See docs/R10_FIRST_CASE_BUDGET.md for the scope of the token-bound guarantee.
"""
from contextlib import contextmanager
from datetime import date, datetime, timedelta, timezone
import hashlib
import json
import os
from pathlib import Path
import re
import sqlite3
import stat

from .errors import ProtocolError

_MODEL_POLICY = Path(__file__).with_name('r10_pricing_policy.json').read_bytes()
if hashlib.sha256(_MODEL_POLICY).hexdigest() != 'c4c9111795bf9867455e7b8d11b160d77753b2c0b7e03ee9bdb45fe4a87e5a50':
    raise RuntimeError('R10 model pricing policy checksum mismatch')
MODEL = json.loads(_MODEL_POLICY)['model']
PROTECTED_CASE_ID = '2026-10-16_tuymazy_wheat_001'
INPUT_LIMIT = 200_000
MODEL_MAX_INPUT = 1_000_000
OUTPUTS = {'extraction': 16_000, 'reasoning': 48_000}
EFFORTS = {'extraction': 'low', 'reasoning': 'high'}
PRICE_ID = 'opus5-global-2026-10-17-v1'
if json.loads(_MODEL_POLICY)['price_id'] != PRICE_ID:
    raise RuntimeError('R10 model pricing policy identity mismatch')
FRAMING_ALLOWANCE = 32_768
IMAGE_TOKEN_CEILING = 4_784
INPUT_MICRO = 5
OUTPUT_MICRO = 25
PRICING_SOURCE = 'https://platform.claude.com/docs/en/models/opus-5/overview'
WORKSPACE_ID = 'wrkspc_012MzvGNzJHCvPa6gjvg8GGE'
CALCULATION_ID = hashlib.sha256(json.dumps({
    'version': 'r10-utf8-json-framing-vision-v1', 'model': MODEL, 'price': PRICE_ID,
    'input_limit': INPUT_LIMIT, 'model_input_ceiling': MODEL_MAX_INPUT, 'output_caps': OUTPUTS,
    'framing': FRAMING_ALLOWANCE, 'image_ceiling': IMAGE_TOKEN_CEILING,
    'input_micro': INPUT_MICRO, 'output_micro': OUTPUT_MICRO,
}, sort_keys=True).encode()).hexdigest()


class BudgetStop(ProtocolError):
    pass


def case_correlation(case_id):
    if not isinstance(case_id, str) or not re.fullmatch(r'[A-Za-z0-9_-]{1,160}', case_id):
        raise BudgetStop('invalid first-case identity')
    return 'corr_' + hashlib.sha256(('agro.r10.case/v1:' + case_id).encode()).hexdigest()[:32]


def configured_case():
    if pilot_mode() and os.environ.get('AGROPIPE_R10_CASE_ID') is not None:
        raise BudgetStop('pilot mode must not inherit first-case A budget identity')
    value = os.environ.get('AGROPIPE_R10_CASE_ID')
    if value is not None:
        case_correlation(value)  # An empty/malformed setting is not opt-out.
    return value


def pilot_mode():
    value = os.environ.get('AGROPIPE_PILOT_ENABLED')
    if value not in (None, '0', '1'):
        raise BudgetStop('invalid pilot mode setting')
    return value == '1'


def required_case(case_id, configured=None):
    """Losing the opt-in setting must not unprotect the authorized first case."""
    if case_id == PROTECTED_CASE_ID:
        if configured not in (None, case_id):
            raise BudgetStop('protected case differs from budget authorization')
        return case_id
    return configured


def require_runtime_ledger(port, provider, routes, budget_path):
    if port == 8444 and provider == 'anthropic' and routes and not budget_path:
        raise BudgetStop('routed Anthropic 8444 requires a persistent budget ledger')


def verify_budget_readiness(value, case_id):
    if (not isinstance(value, dict) or value.get('ready') is not True
            or value.get('correlation_id') != case_correlation(case_id)
            or value.get('limit_micro') != 10_000_000
            or value.get('input_limit') != INPUT_LIMIT or value.get('price_id') != PRICE_ID
            or value.get('calculation_id') != CALCULATION_ID):
        raise BudgetStop('Server B first-case budget admission is not ready')


def _integer(value):
    if type(value) is not int or value < 0:
        raise BudgetStop('unknown or invalid token usage')
    return value


def cost(input_tokens, output_tokens):
    # $5/MTok input and $25/MTok output => 5 and 25 micro-USD/token.
    return INPUT_MICRO * _integer(input_tokens) + OUTPUT_MICRO * _integer(output_tokens)


def payload_bound(payload, stage):
    """Restricted payload grammar; no count_tokens estimate is treated as exact.

    Text: one token per UTF-8 byte, including JSON framing. Images: the full
    model visual-token ceiling each. Additional framing reserve is explicit.
    Unknown billable features are rejected instead of being priced as zero.
    """
    if stage not in OUTPUTS or set(payload) != {
        'model', 'system', 'messages', 'max_tokens', 'thinking', 'output_config'
    }:
        raise BudgetStop('unsupported budget payload')
    if (payload['model'] != MODEL or type(payload['max_tokens']) is not int
            or payload['max_tokens'] != OUTPUTS[stage]
            or payload['thinking'] != {'type': 'adaptive'}
            or payload['output_config'] != {'effort': EFFORTS[stage]}
            or not isinstance(payload['system'], str)):
        raise BudgetStop('budget profile mismatch')
    messages = payload['messages']
    if (not isinstance(messages, list) or len(messages) != 1
            or set(messages[0]) != {'role', 'content'} or messages[0]['role'] != 'user'
            or not isinstance(messages[0]['content'], list)):
        raise BudgetStop('unsupported budget message')
    images = 0
    measured = []
    for block in messages[0]['content']:
        if not isinstance(block, dict):
            raise BudgetStop('unsupported budget content')
        if set(block) == {'type', 'text'} and block['type'] == 'text' and isinstance(block['text'], str):
            measured.append(block)
        elif set(block) == {'type', 'source'} and block['type'] == 'image':
            source = block['source']
            if (not isinstance(source, dict) or set(source) != {'type', 'media_type', 'data'}
                    or source['type'] != 'base64' or source['media_type'] != 'image/jpeg'
                    or not isinstance(source['data'], str) or not source['data']):
                raise BudgetStop('unsupported budget image')
            images += 1
            measured.append({'type': 'image', 'source': {**source, 'data': ''}})
        else:
            raise BudgetStop('unsupported budget content')
    if (stage == 'extraction' and not 1 <= images <= 5) or (stage == 'reasoning' and images):
        raise BudgetStop('first-case image count mismatch')
    bounded = {**payload, 'messages': [{'role': 'user', 'content': measured}]}
    upper = len(json.dumps(bounded, ensure_ascii=False, separators=(',', ':'), allow_nan=False).encode('utf-8'))
    upper += FRAMING_ALLOWANCE + images * IMAGE_TOKEN_CEILING
    if upper > INPUT_LIMIT:
        raise BudgetStop('input admission exceeds 200000 tokens')
    digest = hashlib.sha256(json.dumps(payload, sort_keys=True, ensure_ascii=False,
        separators=(',', ':'), allow_nan=False).encode('utf-8')).hexdigest()
    return upper, OUTPUTS[stage], digest


def _require_safe_ledger(path):
    if (not path.is_absolute() or path.is_symlink() or not path.is_file()
            or path.stat().st_mode & 0o022):
        raise BudgetStop('budget ledger missing or unsafe')


def _pricing_evidence(evidence, *, allow_expired=False):
    """Require a fresh, explicit observation of the unchanged pricing policy."""
    expected = {
        'model_id': MODEL,
        'max_input_tokens': MODEL_MAX_INPUT,
        'max_output_tokens': 128_000,
        'input_usd_per_mtok': INPUT_MICRO,
        'output_usd_per_mtok': OUTPUT_MICRO,
        'price_id': PRICE_ID,
        'calculation_id': CALCULATION_ID,
        'workspace_id': WORKSPACE_ID,
        'models_api_verified': True,
        'pricing_source': PRICING_SOURCE,
    }
    if (not isinstance(evidence, dict)
            or set(evidence) != set(expected) | {'verified_at_utc'}
            or any(type(evidence[key]) is not type(value) or evidence[key] != value
                   for key, value in expected.items())):
        raise BudgetStop('pricing observation does not match frozen policy')
    try:
        observed = datetime.fromisoformat(evidence['verified_at_utc'])
    except (TypeError, ValueError) as exc:
        raise BudgetStop('invalid pricing observation time') from exc
    now = datetime.now(timezone.utc)
    if (observed.tzinfo is None or observed.utcoffset() != timedelta(0)
            or now < observed
            or (not allow_expired and now - observed > timedelta(hours=24))):
        raise BudgetStop('pricing observation is not fresh UTC evidence')
    return json.dumps(evidence, sort_keys=True, separators=(',', ':'))


class CaseBudget:
    """One immutable case allowance per separately provisioned ledger.

    Opening a missing database never creates a fresh budget. BEGIN IMMEDIATE
    and a stage primary key serialize contenders across threads/processes.
    """
    def __init__(self, path, *, allow_expired_readonly=False):
        self.path = Path(path)
        _require_safe_ledger(self.path)
        with self.connect() as db:
            if db.execute('PRAGMA user_version').fetchone()[0] != 1:
                raise BudgetStop('budget schema mismatch')
            if db.execute('PRAGMA integrity_check').fetchone()[0] != 'ok':
                raise BudgetStop('budget integrity failure')
            row = db.execute('SELECT correlation,limit_micro,price_id,valid_until,calculation_id FROM allowance WHERE id=1').fetchone()
            if not row or row[2] != PRICE_ID or row[4] != CALCULATION_ID or not 0 < row[1] <= 10_000_000:
                raise BudgetStop('budget policy mismatch')
            self.correlation, self.limit_micro, _, self.valid_until, _ = row
            if not re.fullmatch(r'corr_[0-9a-f]{32}', self.correlation):
                raise BudgetStop('budget identity mismatch')
            if date.fromisoformat(self.valid_until) < date.today() and not allow_expired_readonly:
                raise BudgetStop('pricing policy expired')

    @classmethod
    def initialize(cls, path, case_id, *, valid_until, limit_micro=10_000_000):
        path = Path(path)
        if not path.is_absolute() or type(limit_micro) is not int or not 0 < limit_micro <= 10_000_000:
            raise BudgetStop('invalid budget policy')
        correlation = case_correlation(case_id)
        if date.fromisoformat(valid_until) < date.today():
            raise BudgetStop('expired pricing policy')
        fd = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
        os.close(fd)
        # Failure leaves a closed/incomplete file; never silently reinitialize it.
        with sqlite3.connect(path) as db:
            db.execute('PRAGMA synchronous=FULL')
            db.executescript('''
                BEGIN IMMEDIATE;
                CREATE TABLE allowance(id INTEGER PRIMARY KEY CHECK(id=1), correlation TEXT NOT NULL,
                    limit_micro INTEGER NOT NULL, price_id TEXT NOT NULL, valid_until TEXT NOT NULL,
                    calculation_id TEXT NOT NULL,
                    stopped INTEGER NOT NULL DEFAULT 0, reason TEXT);
                CREATE TABLE stages(stage TEXT PRIMARY KEY, job TEXT UNIQUE NOT NULL,
                    payload_sha TEXT NOT NULL, input_upper INTEGER NOT NULL, output_max INTEGER NOT NULL,
                    reserve_micro INTEGER NOT NULL, risk_micro INTEGER NOT NULL, state TEXT NOT NULL,
                    input_actual INTEGER, output_actual INTEGER, actual_micro INTEGER, usage_json TEXT);
                PRAGMA user_version=1;
                COMMIT;
            ''')
            db.execute('INSERT INTO allowance(id,correlation,limit_micro,price_id,valid_until,calculation_id) VALUES(1,?,?,?,?,?)',
                (correlation, limit_micro, PRICE_ID, valid_until, CALCULATION_ID))
        return cls(path)

    @contextmanager
    def connect(self):
        db = sqlite3.connect(self.path.as_uri() + '?mode=rw', uri=True, timeout=10)
        db.row_factory = sqlite3.Row
        try:
            db.execute('PRAGMA synchronous=FULL')
            with db:
                yield db
        finally:
            db.close()

    @staticmethod
    def _recovery(db):
        if db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='recovery_authorization'").fetchone():
            row = db.execute('SELECT * FROM recovery_authorization WHERE id=1').fetchone()
            if row is not None:
                if not db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='recovery_audit'").fetchone():
                    raise BudgetStop('recovery audit missing')
                audits = db.execute('SELECT * FROM recovery_audit').fetchall()
                old = db.execute("SELECT job,actual_micro,state FROM stages WHERE stage='extraction'").fetchone()
                policy = db.execute('SELECT valid_until FROM allowance WHERE id=1').fetchone()
                if (len(audits) != 1 or audits[0]['authorization_id'] != row['authorization_id']
                        or audits[0]['authorization_sha256'] != row['authorization_sha256']
                        or audits[0]['pricing_sha256'] != row['pricing_sha256']
                        or audits[0]['failed_job'] != row['failed_job']
                        or audits[0]['failed_attempt'] != row['failed_attempt']
                        or audits[0]['new_job'] != row['new_job']
                        or audits[0]['new_valid_until'] != row['new_valid_until']
                        or old is None or old['job'] != row['failed_job']
                        or old['state'] != 'accounted'
                        or audits[0]['spent_micro'] != old['actual_micro']
                        or policy is None or policy['valid_until'] != row['new_valid_until']):
                    raise BudgetStop('recovery audit mismatch')
            return row
        return None

    @staticmethod
    def _recovery_stages(db):
        return list(db.execute('SELECT * FROM recovery_stages')) if CaseBudget._recovery(db) else []

    def stop(self, reason):
        with self.connect() as db:
            db.execute('UPDATE allowance SET stopped=1,reason=COALESCE(reason,?) WHERE id=1', (reason,))

    def claim(self, job, payload):
        stage = job.stage.value
        try:
            upper, output, digest = payload_bound(payload, stage)
            if job.correlation_id != self.correlation or job.attempt_number != 1:
                raise BudgetStop('case identity or attempt mismatch')
            if date.today() > date.fromisoformat(self.valid_until):
                raise BudgetStop('pricing policy expired')
            with self.connect() as db:
                db.execute('BEGIN IMMEDIATE')
                policy = db.execute('SELECT * FROM allowance WHERE id=1').fetchone()
                if (policy['stopped'] or policy['limit_micro'] != self.limit_micro
                        or policy['price_id'] != PRICE_ID or policy['correlation'] != self.correlation
                        or policy['calculation_id'] != CALCULATION_ID
                        or policy['valid_until'] != self.valid_until):
                    raise BudgetStop('case budget stopped or changed')
                rows = {r['stage']: r for r in db.execute('SELECT * FROM stages')}
                recovery = self._recovery(db)
                if stage in rows and not (stage == 'extraction' and recovery is not None):
                    raise BudgetStop('stage already reserved; no redispatch')
                reserve = cost(upper, output)
                risk = cost(MODEL_MAX_INPUT, output)
                if stage == 'extraction':
                    # Independent of the local tokenizer bound: if extraction
                    # overruns that bound, account() stops before reasoning.
                    # Otherwise its actual debit <= reserve and the second call
                    # can spend at most its full model-context risk allowance.
                    if recovery is None:
                        if (rows or risk > self.limit_micro
                                or reserve + cost(MODEL_MAX_INPUT, OUTPUTS['reasoning']) > self.limit_micro):
                            raise BudgetStop('insufficient budget for both stages')
                        target = 'stages'
                    else:
                        old = rows.get('extraction')
                        binding = getattr(job, 'route', None)
                        if (job.job_id != recovery['new_job'] or set(rows) != {'extraction'}
                                or old['job'] != recovery['failed_job'] or old['state'] != 'accounted'
                                or getattr(job, 'prompt_hash', None) != recovery['extraction_prompt_hash']
                                or getattr(binding, 'release', None) != recovery['application_release']
                                or getattr(binding, 'execution_profile_sha256', None)
                                != recovery['extraction_profile_sha256']
                                or self._recovery_stages(db)
                                or old['actual_micro'] + reserve
                                + cost(MODEL_MAX_INPUT, OUTPUTS['reasoning']) > self.limit_micro):
                            raise BudgetStop('recovery job or remaining budget mismatch')
                        target = 'recovery_stages'
                else:
                    if stage in rows:
                        raise BudgetStop('stage already reserved; no redispatch')
                    recovery_rows = self._recovery_stages(db) if recovery is not None else []
                    first = (recovery_rows[0] if len(recovery_rows) == 1 else None
                             ) if recovery is not None else rows.get('extraction')
                    if not first or first['state'] != 'succeeded' or first['actual_micro'] is None:
                        raise BudgetStop('extraction not durably accounted and accepted')
                    old_spent = rows['extraction']['actual_micro'] if recovery is not None else 0
                    if old_spent + first['actual_micro'] + risk > self.limit_micro:
                        raise BudgetStop('insufficient remaining case budget')
                    target = 'stages'
                db.execute(f'INSERT INTO {target}(stage,job,payload_sha,input_upper,output_max,reserve_micro,risk_micro,state) VALUES(?,?,?,?,?,?,?,?)',
                    (stage, job.job_id, digest, upper, output, reserve, risk, 'reserved'))
        except Exception:
            self.stop('admission_failed')
            raise

    def account(self, job, response):
        def get(obj, key):
            return obj.get(key) if isinstance(obj, dict) else getattr(obj, key, None)
        try:
            usage = get(response, 'usage')
            counts = {key: get(usage, key) for key in ('input_tokens', 'output_tokens',
                'cache_read_input_tokens', 'cache_creation_input_tokens')}
            counts = {key: value if type(value) is int and value >= 0 else None
                      for key, value in counts.items()}
            incoming, outgoing = counts['input_tokens'], counts['output_tokens']
            known = all(value is not None for value in counts.values())
            standard = known and counts['cache_read_input_tokens'] == counts['cache_creation_input_tokens'] == 0
            actual = cost(incoming, outgoing) if standard else None
            invalid = not standard or get(response, 'model') != MODEL or get(response, 'stop_reason') != 'end_turn'
            with self.connect() as db:
                db.execute('BEGIN IMMEDIATE')
                recovery = self._recovery(db)
                table = ('recovery_stages' if recovery is not None and job.stage.value == 'extraction'
                         else 'stages')
                row = db.execute(f'SELECT * FROM {table} WHERE stage=? AND job=?',
                                 (job.stage.value, job.job_id)).fetchone()
                if row is None or row['state'] != 'reserved':
                    raise BudgetStop('budget accounting state conflict')
                # Persist measured usage even when the provider violates a bound.
                exceeded = standard and (incoming > row['input_upper'] or outgoing > row['output_max'] or actual > row['reserve_micro'])
                blocked = invalid or exceeded
                db.execute(f'UPDATE {table} SET input_actual=?,output_actual=?,actual_micro=?,state=?,usage_json=? WHERE stage=? AND job=?',
                    (incoming, outgoing, actual, 'blocked' if blocked else 'accounted', json.dumps(counts), job.stage.value, job.job_id))
                if blocked:
                    db.execute("UPDATE allowance SET stopped=1,reason=COALESCE(reason,'invalid_provider_accounting') WHERE id=1")
            if blocked:
                raise BudgetStop('provider usage unknown, invalid or exceeds admitted bound')
        except Exception:
            self.stop('unknown_or_invalid_usage')
            raise

    def finish(self, job, succeeded):
        with self.connect() as db:
            db.execute('BEGIN IMMEDIATE')
            policy = db.execute('SELECT stopped FROM allowance WHERE id=1').fetchone()
            recovery = self._recovery(db)
            table = ('recovery_stages' if recovery is not None and job.stage.value == 'extraction'
                     else 'stages')
            row = db.execute(f'SELECT * FROM {table} WHERE stage=? AND job=?',
                             (job.stage.value, job.job_id)).fetchone()
            if not succeeded or policy['stopped'] or row is None or row['state'] != 'accounted':
                db.execute("UPDATE allowance SET stopped=1,reason=COALESCE(reason,'unaccepted_or_ambiguous_result') WHERE id=1")
            else:
                db.execute(f"UPDATE {table} SET state='succeeded' WHERE stage=? AND job=?",
                           (job.stage.value, job.job_id))

    def snapshot(self):
        with self.connect() as db:
            result = {'allowance': dict(db.execute('SELECT * FROM allowance').fetchone()),
                      'stages': [dict(row) for row in db.execute('SELECT * FROM stages ORDER BY stage')]}
            if recovery := self._recovery(db):
                result['recovery'] = dict(recovery)
                result['recovery_stages'] = [dict(row) for row in self._recovery_stages(db)]
            return result

    @staticmethod
    def status_snapshot(path):
        """Inspect an expired ledger without making it eligible for dispatch."""
        path = Path(path)
        _require_safe_ledger(path)
        with sqlite3.connect(path.as_uri() + '?mode=ro', uri=True) as db:
            db.row_factory = sqlite3.Row
            if db.execute('PRAGMA user_version').fetchone()[0] != 1:
                raise BudgetStop('budget schema mismatch')
            if db.execute('PRAGMA integrity_check').fetchone()[0] != 'ok':
                raise BudgetStop('budget integrity failure')
            rows = db.execute('SELECT * FROM allowance').fetchall()
            if len(rows) != 1:
                raise BudgetStop('budget allowance mismatch')
            result = {'allowance': dict(rows[0]),
                      'stages': [dict(row) for row in db.execute('SELECT * FROM stages ORDER BY stage')]}
            if recovery := CaseBudget._recovery(db):
                result['recovery'] = dict(recovery)
                result['recovery_stages'] = [dict(row) for row in CaseBudget._recovery_stages(db)]
                result['recovery_audit'] = [dict(row) for row in db.execute(
                    'SELECT * FROM recovery_audit ORDER BY at_utc')]
            return result

    @staticmethod
    def extend_validity(path, case_id, *, calculation_id, expected_valid_until,
                        valid_until, pricing_evidence):
        """One audited, in-place validity extension; no allowance/history reset."""
        path = Path(path)
        _require_safe_ledger(path)
        details = path.stat()
        if stat.S_IMODE(details.st_mode) != 0o600 or details.st_uid != os.getuid():
            raise BudgetStop('administrator must own a mode-0600 ledger')
        if case_id != PROTECTED_CASE_ID or calculation_id != CALCULATION_ID:
            raise BudgetStop('case or calculation identity mismatch')
        observation = _pricing_evidence(pricing_evidence)
        try:
            previous = date.fromisoformat(expected_valid_until)
            target = date.fromisoformat(valid_until)
        except (TypeError, ValueError) as exc:
            raise BudgetStop('invalid validity date') from exc
        if (target <= previous or target < date.today()
                or target > date.today() + timedelta(days=2)):
            raise BudgetStop('validity extension exceeds fresh-pricing window')
        evidence_hash = hashlib.sha256(observation.encode()).hexdigest()
        operation_id = hashlib.sha256(json.dumps({
            'case_id': case_id, 'calculation_id': calculation_id,
            'expected_valid_until': expected_valid_until, 'valid_until': valid_until,
            'evidence_sha256': evidence_hash,
        }, sort_keys=True).encode()).hexdigest()
        db = sqlite3.connect(path.as_uri() + '?mode=rw', uri=True, timeout=10,
                             isolation_level=None)
        db.row_factory = sqlite3.Row
        try:
            db.execute('PRAGMA synchronous=FULL')
            db.execute('BEGIN IMMEDIATE')
            if (db.execute('PRAGMA user_version').fetchone()[0] != 1
                    or db.execute('PRAGMA integrity_check').fetchone()[0] != 'ok'):
                raise BudgetStop('budget schema or integrity mismatch')
            policies = db.execute('SELECT * FROM allowance').fetchall()
            if len(policies) != 1:
                raise BudgetStop('budget allowance mismatch')
            policy = policies[0]
            if CaseBudget._recovery(db) is not None:
                raise BudgetStop('recovered ledger requires separate validity review')
            if (policy['id'] != 1 or policy['correlation'] != case_correlation(case_id)
                    or policy['limit_micro'] != 10_000_000
                    or policy['price_id'] != PRICE_ID
                    or policy['calculation_id'] != CALCULATION_ID
                    or policy['stopped'] != 0 or policy['reason'] is not None):
                raise BudgetStop('budget identity, price or stopped state mismatch')
            stages = db.execute('SELECT * FROM stages ORDER BY stage').fetchall()
            names = {row['stage'] for row in stages}
            if (len(stages) > 1 or names not in (set(), {'extraction'})
                    or any(row['state'] != 'succeeded' for row in stages)):
                raise BudgetStop('unresolved or unexpected stage history')
            spent = 0
            for row in stages:
                try:
                    usage = json.loads(row['usage_json'])
                except (TypeError, ValueError) as exc:
                    raise BudgetStop('unverified stage usage') from exc
                if (not isinstance(row['job'], str) or not row['job']
                        or not isinstance(row['payload_sha'], str)
                        or not re.fullmatch(r'[0-9a-f]{64}', row['payload_sha'])
                        or type(row['input_upper']) is not int
                        or not 0 <= row['input_upper'] <= INPUT_LIMIT
                        or row['output_max'] != OUTPUTS[row['stage']]
                        or row['reserve_micro'] != cost(row['input_upper'], row['output_max'])
                        or row['risk_micro'] != cost(MODEL_MAX_INPUT, row['output_max'])
                        or not isinstance(usage, dict)
                        or set(usage) != {'input_tokens', 'output_tokens',
                                          'cache_read_input_tokens', 'cache_creation_input_tokens'}
                        or any(type(value) is not int or value < 0 for value in usage.values())
                        or usage['cache_read_input_tokens'] != 0
                        or usage['cache_creation_input_tokens'] != 0
                        or type(row['input_actual']) is not int or type(row['output_actual']) is not int
                        or type(row['actual_micro']) is not int
                        or row['input_actual'] < 0 or row['output_actual'] < 0
                        or row['input_actual'] > row['input_upper']
                        or row['output_actual'] > row['output_max']
                        or usage['input_tokens'] != row['input_actual']
                        or usage['output_tokens'] != row['output_actual']
                        or row['actual_micro'] != cost(row['input_actual'], row['output_actual'])
                        or row['actual_micro'] > row['reserve_micro']):
                    raise BudgetStop('unverified stage accounting')
                spent += row['actual_micro']
            if spent > policy['limit_micro']:
                raise BudgetStop('stage spending exceeds allowance')
            db.execute('''CREATE TABLE IF NOT EXISTS validity_audit (
                operation_id TEXT PRIMARY KEY, at_utc TEXT NOT NULL,
                old_valid_until TEXT NOT NULL, new_valid_until TEXT NOT NULL,
                correlation TEXT NOT NULL, calculation_id TEXT NOT NULL,
                price_id TEXT NOT NULL, limit_micro INTEGER NOT NULL,
                stage_count INTEGER NOT NULL, spent_micro INTEGER NOT NULL,
                evidence_sha256 TEXT NOT NULL, evidence_json TEXT NOT NULL)''')
            audit_columns = [row['name'] for row in db.execute('PRAGMA table_info(validity_audit)')]
            if audit_columns != [
                'operation_id', 'at_utc', 'old_valid_until', 'new_valid_until',
                'correlation', 'calculation_id', 'price_id', 'limit_micro',
                'stage_count', 'spent_micro', 'evidence_sha256', 'evidence_json'
            ]:
                raise BudgetStop('validity audit schema mismatch')
            if policy['valid_until'] == valid_until:
                prior = db.execute('SELECT * FROM validity_audit WHERE operation_id=?',
                                   (operation_id,)).fetchone()
                if (prior is None or prior['old_valid_until'] != expected_valid_until
                        or prior['new_valid_until'] != valid_until
                        or prior['correlation'] != policy['correlation']
                        or prior['calculation_id'] != CALCULATION_ID
                        or prior['price_id'] != PRICE_ID
                        or prior['limit_micro'] != 10_000_000
                        or prior['stage_count'] != len(stages)
                        or prior['spent_micro'] != spent
                        or prior['evidence_sha256'] != evidence_hash
                        or prior['evidence_json'] != observation):
                    raise BudgetStop('validity already changed without matching audit')
                outcome = 'already_applied'
            elif policy['valid_until'] == expected_valid_until:
                db.execute('''INSERT INTO validity_audit VALUES (?,?,?,?,?,?,?,?,?,?,?,?)''',
                    (operation_id, datetime.now(timezone.utc).isoformat(),
                     expected_valid_until, valid_until, policy['correlation'],
                     CALCULATION_ID, PRICE_ID, 10_000_000, len(stages), spent,
                     evidence_hash, observation))
                changed = db.execute('UPDATE allowance SET valid_until=? WHERE id=1 AND valid_until=?',
                                     (valid_until, expected_valid_until))
                if changed.rowcount != 1:
                    raise BudgetStop('concurrent validity change')
                outcome = 'extended'
            else:
                raise BudgetStop('current validity differs from expected value')
            db.commit()
        except BaseException:
            db.rollback()
            raise
        finally:
            db.close()
        if path.stat().st_ino != details.st_ino:
            raise BudgetStop('ledger path changed during extension')
        return {'outcome': outcome, 'operation_id': operation_id,
                'valid_until': valid_until, 'stage_count': len(stages),
                'spent_micro': spent}

    def readiness(self):
        snapshot = self.snapshot()
        if 'recovery' in snapshot:
            old = snapshot['stages']
            new = snapshot['recovery_stages']
            ready = (not snapshot['allowance']['stopped'] and len(old) == 1
                     and old[0]['stage'] == 'extraction' and old[0]['state'] == 'accounted'
                     and len(new) <= 1 and (not new or new[0]['state'] == 'succeeded')
                     and not any(row['stage'] == 'reasoning' for row in old)
                     and date.today() <= date.fromisoformat(self.valid_until))
        else:
            ready = (not snapshot['allowance']['stopped'] and len(snapshot['stages']) < 2
                     and all(row['state'] == 'succeeded' for row in snapshot['stages'])
                     and date.today() <= date.fromisoformat(self.valid_until))
        result = {'ready': ready, 'correlation_id': self.correlation, 'limit_micro': self.limit_micro,
                  'input_limit': INPUT_LIMIT, 'price_id': PRICE_ID, 'calculation_id': CALCULATION_ID}
        if recovery := snapshot.get('recovery'):
            result['recovery'] = {
                'new_job_id': recovery['new_job'],
                'failed_job_id': recovery['failed_job'],
                'authorization_sha256': recovery['authorization_sha256'],
                'a_authorization_sha256': recovery['a_authorization_sha256'],
                'application_release': recovery['application_release'],
                'extraction_prompt_hash': recovery['extraction_prompt_hash'],
                'extraction_profile_sha256': recovery['extraction_profile_sha256'],
            }
        return result

    def bind(self, plan, job):
        from llm_execution.anthropic_provider import AnthropicProvider
        if (type(plan.provider) is not AnthropicProvider or plan.provider.model_name != MODEL
                or plan.profile.retry_max_attempts != 1 or plan.profile.sdk_max_retries != 0
                or job.correlation_id != self.correlation):
            self.stop('runtime_profile_mismatch')
            raise BudgetStop('budget requires authorized Anthropic case and no retries')
        # A shallow-copied prepared provider owns this proxy; the shared route
        # provider and its profile/adapter digest remain unchanged.
        client = plan.provider._client_for_request(plan.profile.sdk_timeout_seconds)
        # The adapter's _client property uses a shared list even after copy.copy.
        # Detach that holder, not the underlying connection pool/capacity lock.
        plan.provider._client_holder = [BudgetClient(client, self, job)]


class BudgetClient:
    def __init__(self, client, ledger, job):
        self.client, self.ledger, self.job = client, ledger, job
        self.messages = self

    def with_options(self, **options):
        if options.get('max_retries') != 0 or set(options) - {'timeout', 'max_retries'}:
            self.ledger.stop('sdk_options_changed')
            raise BudgetStop('unsupported SDK options')
        return BudgetClient(self.client.with_options(**options), self.ledger, self.job)

    def create(self, **payload):
        self.ledger.claim(self.job, payload)
        try:
            response = self.client.messages.create(**payload)
            self.ledger.account(self.job, response)
            return response
        except BaseException:
            self.ledger.stop('provider_outcome_unknown_or_failed')
            raise


def main():
    import argparse
    parser = argparse.ArgumentParser(description='Offline first-case budget administration; never calls an API')
    parser.add_argument('action', choices=['init', 'status', 'extend-validity'])
    parser.add_argument('--database', required=True)
    parser.add_argument('--case-id')
    parser.add_argument('--valid-until')
    parser.add_argument('--expected-valid-until')
    parser.add_argument('--calculation-id')
    parser.add_argument('--pricing-evidence')
    args = parser.parse_args()
    if args.action == 'init':
        result = CaseBudget.initialize(args.database, args.case_id,
                                       valid_until=args.valid_until).snapshot()
    elif args.action == 'status':
        result = CaseBudget.status_snapshot(args.database)
    else:
        evidence_file = Path(args.pricing_evidence or '')
        if (not evidence_file.is_absolute() or evidence_file.is_symlink()
                or not evidence_file.is_file() or evidence_file.stat().st_size > 4096):
            raise BudgetStop('pricing evidence file missing or unsafe')
        evidence = json.loads(evidence_file.read_text())
        result = CaseBudget.extend_validity(
            args.database, args.case_id, calculation_id=args.calculation_id,
            expected_valid_until=args.expected_valid_until,
            valid_until=args.valid_until, pricing_evidence=evidence)
    print(json.dumps(result, indent=2))


if __name__ == '__main__':
    main()
