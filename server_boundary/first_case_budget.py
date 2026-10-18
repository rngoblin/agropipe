"""R10: one-case admission at the final Anthropic SDK boundary.

No credentials/content in the ledger. Money is integer micro-USD. Reservations
are committed before SDK dispatch and are never automatically released/retried.
See docs/R10_FIRST_CASE_BUDGET.md for the scope of the token-bound guarantee.
"""
from contextlib import contextmanager
from datetime import date
import hashlib
import json
import os
from pathlib import Path
import re
import sqlite3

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
    value = os.environ.get('AGROPIPE_R10_CASE_ID')
    if value is not None:
        case_correlation(value)  # An empty/malformed setting is not opt-out.
    return value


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


class CaseBudget:
    """One immutable case allowance per separately provisioned ledger.

    Opening a missing database never creates a fresh budget. BEGIN IMMEDIATE
    and a stage primary key serialize contenders across threads/processes.
    """
    def __init__(self, path):
        self.path = Path(path)
        if (not self.path.is_absolute() or self.path.is_symlink() or not self.path.is_file()
                or self.path.stat().st_mode & 0o022):
            raise BudgetStop('budget ledger missing or unsafe')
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
            if date.fromisoformat(self.valid_until) < date.today():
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
                if stage in rows:
                    raise BudgetStop('stage already reserved; no redispatch')
                reserve = cost(upper, output)
                risk = cost(MODEL_MAX_INPUT, output)
                if stage == 'extraction':
                    # Independent of the local tokenizer bound: if extraction
                    # overruns that bound, account() stops before reasoning.
                    # Otherwise its actual debit <= reserve and the second call
                    # can spend at most its full model-context risk allowance.
                    if (rows or risk > self.limit_micro
                            or reserve + cost(MODEL_MAX_INPUT, OUTPUTS['reasoning']) > self.limit_micro):
                        raise BudgetStop('insufficient budget for both stages')
                else:
                    first = rows.get('extraction')
                    if not first or first['state'] != 'succeeded' or first['actual_micro'] is None:
                        raise BudgetStop('extraction not durably accounted and accepted')
                    if first['actual_micro'] + risk > self.limit_micro:
                        raise BudgetStop('insufficient remaining case budget')
                db.execute('INSERT INTO stages(stage,job,payload_sha,input_upper,output_max,reserve_micro,risk_micro,state) VALUES(?,?,?,?,?,?,?,?)',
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
                row = db.execute('SELECT * FROM stages WHERE stage=? AND job=?', (job.stage.value, job.job_id)).fetchone()
                if row is None or row['state'] != 'reserved':
                    raise BudgetStop('budget accounting state conflict')
                # Persist measured usage even when the provider violates a bound.
                exceeded = standard and (incoming > row['input_upper'] or outgoing > row['output_max'] or actual > row['reserve_micro'])
                blocked = invalid or exceeded
                db.execute('UPDATE stages SET input_actual=?,output_actual=?,actual_micro=?,state=?,usage_json=? WHERE stage=?',
                    (incoming, outgoing, actual, 'blocked' if blocked else 'accounted', json.dumps(counts), job.stage.value))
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
            row = db.execute('SELECT * FROM stages WHERE stage=? AND job=?', (job.stage.value, job.job_id)).fetchone()
            if not succeeded or policy['stopped'] or row is None or row['state'] != 'accounted':
                db.execute("UPDATE allowance SET stopped=1,reason=COALESCE(reason,'unaccepted_or_ambiguous_result') WHERE id=1")
            else:
                db.execute("UPDATE stages SET state='succeeded' WHERE stage=?", (job.stage.value,))

    def snapshot(self):
        with self.connect() as db:
            return {'allowance': dict(db.execute('SELECT * FROM allowance').fetchone()),
                    'stages': [dict(row) for row in db.execute('SELECT * FROM stages ORDER BY stage')]}

    def readiness(self):
        snapshot = self.snapshot()
        ready = (not snapshot['allowance']['stopped'] and len(snapshot['stages']) < 2
                 and all(row['state'] == 'succeeded' for row in snapshot['stages'])
                 and date.today() <= date.fromisoformat(self.valid_until))
        return {'ready': ready, 'correlation_id': self.correlation, 'limit_micro': self.limit_micro,
                'input_limit': INPUT_LIMIT, 'price_id': PRICE_ID, 'calculation_id': CALCULATION_ID}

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
    parser = argparse.ArgumentParser(description='Offline first-case budget provisioning/status; never calls an API')
    parser.add_argument('action', choices=['init', 'status'])
    parser.add_argument('--database', required=True)
    parser.add_argument('--case-id')
    parser.add_argument('--valid-until')
    args = parser.parse_args()
    ledger = (CaseBudget.initialize(args.database, args.case_id, valid_until=args.valid_until)
              if args.action == 'init' else CaseBudget(args.database))
    print(json.dumps(ledger.snapshot(), indent=2))


if __name__ == '__main__':
    main()
