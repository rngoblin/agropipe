"""OpenAI request/usage binding for the existing production ledger (no new store).

Counting is a preflight, not a reservation or a paid retry. Admission remains OFF
until an owner-approved, account-bound scope and current balance are installed.
"""
import base64
import hashlib
import io
import json
import os
from decimal import Decimal, ROUND_CEILING
from datetime import datetime, timezone
from PIL import Image
from .multi_case_budget import PilotBudgetStop

MODEL = 'gpt-5.6-sol'
CAP = 5_000_000
INPUT_CAP = 200_000
OUTPUT_CAPS = {'extraction':16000,'reasoning':48000}
# Conservative micro-USD/token: includes cache writes and <=10% regional uplift.
INPUT_UPPER = 6
OUTPUT_UPPER = 22
CASE_UPPER = 2 * INPUT_CAP * INPUT_UPPER + sum(OUTPUT_CAPS.values()) * OUTPUT_UPPER
PRICE_DEADLINE = datetime(2026,11,30,tzinfo=timezone.utc)


def validate_scope(scope):
    if (scope.get('model') != MODEL or scope.get('reserve_micro') != CAP
        or scope.get('ceiling_micro') != CAP or scope.get('input_token_ceiling') != INPUT_CAP
        or scope.get('output_caps') != OUTPUT_CAPS or scope.get('input_micro') != INPUT_UPPER
        or scope.get('output_micro') != OUTPUT_UPPER
        or scope.get('rate_basis') != 'official-openai-standard-account-approved/v1'
        or scope.get('max_cases') != 1 or type(scope.get('max_cases')) is not int
        or not isinstance(scope.get('owner_sender_sha256'),str)
        or len(scope['owner_sender_sha256']) != 64
        or any(c not in '0123456789abcdef' for c in scope['owner_sender_sha256'])
        or not isinstance(scope.get('workspace'),str) or not scope['workspace'].startswith('proj_')
        or scope.get('token_count_contract') != 'responses.input_tokens/full-payload/v1'
        or datetime.fromisoformat(scope['expires_at']) > PRICE_DEADLINE):
        raise PilotBudgetStop('OpenAI account/rate/bound approval missing or invalid')
    return scope


def runtime_bound(scope):
    return (os.environ.get('AGROPIPE_B_PROVIDER') == 'openai'
        and os.environ.get('AGROPIPE_OPENAI_CANARY_ENABLED','0') == '1'
        and os.environ.get('OPENAI_PROJECT_ID') == scope['workspace']
        and os.environ.get('OPENAI_BASE_URL','https://api.openai.com/v1').rstrip('/') == 'https://api.openai.com/v1'
        and os.environ.get('AGROPIPE_BETA_OPERATING_CAP_MICRO') == str(CAP))


def payload_bound(payload, stage):
    required={'model','instructions','input','max_output_tokens','store','stream','text','truncation'}
    if (stage not in OUTPUT_CAPS or not required <= set(payload)
        or set(payload)-required-{'reasoning','temperature'}
        or payload['model'] != MODEL or payload['store'] is not False or payload['stream'] is not False
        or payload['truncation'] != 'disabled' or type(payload['max_output_tokens']) is not int
        or not 1 <= payload['max_output_tokens'] <= OUTPUT_CAPS[stage]):
        raise PilotBudgetStop('unsupported OpenAI financial payload')
    from llm_execution.openai_provider import structured_output_schema
    from llm_execution.contracts import StageName
    if payload['text'] != {'format':{'type':'json_schema','name':stage+'_v2','strict':True,
                                      'schema':structured_output_schema(StageName(stage))}}:
        raise PilotBudgetStop('OpenAI output schema changed')
    messages=payload['input']
    if not isinstance(messages,list) or len(messages)!=1 or set(messages[0])!={'role','content'} or messages[0]['role']!='user':
        raise PilotBudgetStop('OpenAI input framing changed')
    count=0
    for item in messages[0]['content']:
        if item.get('type')=='input_text' and set(item)=={'type','text'} and isinstance(item['text'],str):continue
        if (set(item)!={'type','image_url','detail'} or item['type']!='input_image'
            or item['detail']!='high' or not item['image_url'].startswith('data:image/jpeg;base64,')):
            raise PilotBudgetStop('unsupported OpenAI image or remote input')
        try:
            raw=base64.b64decode(item['image_url'].split(',',1)[1],validate=True)
            if len(raw)>4_000_000:raise ValueError()
            with Image.open(io.BytesIO(raw)) as im:
                if im.format!='JPEG' or im.getexif() or max(im.size)>2048:raise ValueError()
                im.verify()
        except Exception:raise PilotBudgetStop('OpenAI image limit or metadata violation') from None
        count+=1
    if count>5 or (stage=='reasoning' and count):raise PilotBudgetStop('OpenAI media count exceeded')
    wire=json.dumps(payload,sort_keys=True,separators=(',',':'),ensure_ascii=False).encode()
    text_only={**payload,'input':[{'role':'user','content':[i for i in messages[0]['content'] if i['type']=='input_text']}]}
    if len(json.dumps(text_only,ensure_ascii=False).encode())>400_000:
        raise PilotBudgetStop('OpenAI text too large; no truncation')
    return INPUT_CAP,payload['max_output_tokens'],hashlib.sha256(wire).hexdigest()


def field(value,name):return value.get(name) if isinstance(value,dict) else getattr(value,name,None)


def usage_cost(response):
    """Calculated from provider usage, not an independently verified invoice."""
    if field(response,'model')!=MODEL or field(response,'service_tier')!='default':
        raise PilotBudgetStop('OpenAI model or billing tier unverified')
    usage=field(response,'usage');details=field(usage,'input_tokens_details')
    inp=field(usage,'input_tokens');out=field(usage,'output_tokens');cached=field(details,'cached_tokens')
    write=field(details,'cache_write_tokens')
    if write is None:write=field(details,'cache_creation_tokens')
    if any(type(x) is not int or x<0 for x in (inp,out,cached,write)) or cached+write>inp:
        raise PilotBudgetStop('OpenAI usage incomplete')
    # Record the conservative regional uplift until exact account treatment is
    # established. These amounts are labelled calculated, never invoice charges.
    actual=int(((Decimal(inp-cached-write)*4+Decimal(cached)*Decimal('.4')+
                 Decimal(write)*5+Decimal(out)*20)*Decimal('1.10')).to_integral_value(rounding=ROUND_CEILING))
    return inp,out,actual,dict(provider='openai',model=MODEL,input_tokens=inp,output_tokens=out,
        cached_tokens=cached,cache_write_tokens=write,service_tier='default',regional_uplift='0.10',
        charge_basis='usage_calculated_with_conservative_uplift',provider_charge_verified=False)


class OpenAIPilotClient:
    def __init__(self,client,ledger,job,state=None):
        self.client=client;self.ledger=ledger;self.job=job
        self.state=state if state is not None else {'dispatched':False,'response':None}
        self.responses=self
    def with_options(self,**options):
        if options.get('max_retries')!=0 or set(options)-{'timeout','max_retries'}:
            raise PilotBudgetStop('OpenAI retry/options forbidden')
        return type(self)(self.client.with_options(**options),self.ledger,self.job,self.state)
    def create(self,**payload):
        scope=self.ledger.scoped_admission(self.job.pilot_case_id)
        if not scope or scope['provider']!='openai' or self.state['dispatched']:
            raise PilotBudgetStop('OpenAI scoped admission required')
        _,_,digest=payload_bound(payload,self.job.stage.value)
        # Full billable input, including schema/instructions/images. No local
        # tokenizer or character estimate is treated as exact evidence.
        params={k:v for k,v in payload.items() if k in {'model','input','instructions','reasoning','text','truncation'}}
        counted=self.client.with_options(max_retries=0).responses.input_tokens.count(**params)
        n=field(counted,'input_tokens')
        if field(counted,'object')!='response.input_tokens' or type(n) is not int or not 0<=n<=INPUT_CAP:
            raise PilotBudgetStop('OpenAI token count unavailable or exceeded')
        reservation=self.ledger.reserve(case_id=self.job.pilot_case_id,
            identity_sha256=self.job.pilot_sender_commitment.removeprefix('sha256:'),
            stage=self.job.stage.value,job_id=self.job.job_id,payload=payload,
            pricing_evidence={'openai_input_tokens':n,'payload_sha256':digest})
        self.ledger.mark_dispatch(job_id=self.job.job_id,payload_sha256=reservation['payload_sha256'])
        self.state['dispatched']=True
        try:
            response=self.client.responses.create(**payload,service_tier='default')
        except BaseException:
            self.ledger.ambiguous(job_id=self.job.job_id,reason='openai_outcome_unknown');raise
        self.state['response']=response
        return response
    def finish(self,accepted):
        if self.state['response'] is not None:
            self.ledger.settle_response(job_id=self.job.job_id,response=self.state['response'],accepted=accepted)
            self.state['response']=None
