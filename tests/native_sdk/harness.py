"""R07 isolated real SDK HTTP harness. No external network or credentials."""
import copy
import importlib
import ipaddress
import json
from pathlib import Path
import httpx2 as httpx

ROOT = Path(__file__).resolve().parent
COUNTS = dict(openai=0, anthropic=0, blocked_non_loopback=0, public_openai=0, public_anthropic=0)
KEY = 'synthetic-r07-key-DO-NOT-PERSIST'


def fixture(provider, name):
    return json.loads((ROOT/'fixtures'/f'{provider}-{name}.json').read_text())


def loopback(host):
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


def require_local(request):
    if request.url.scheme != 'http' or not loopback(request.url.host):
        COUNTS['blocked_non_loopback'] += 1
        raise RuntimeError('non-loopback provider endpoint rejected')


class NativeHTTP:
    def __init__(self, monkeypatch, provider, body=None, status=200, headers=True, handler=None):
        self.provider, self.body, self.status = provider, body or fixture(provider,'extraction'), status
        self.requests, self.native_types, self.clients = [], [], []
        self.headers, self.handler = headers, handler
        module = importlib.import_module(provider)
        name = 'OpenAI' if provider == 'openai' else 'Anthropic'
        real = getattr(module,name)
        def factory(**kwargs):
            client = real(**kwargs,base_url='http://127.0.0.1:9876'+('/v1/' if provider=='openai' else '/'),
                http_client=httpx.Client(transport=httpx.MockTransport(self.handle),trust_env=False))
            self.clients.append(client)
            return client
        monkeypatch.setattr(module,name,factory)

    def handle(self, request):
        require_local(request)
        COUNTS[self.provider] += 1
        auth = request.headers.get('authorization') if self.provider=='openai' else request.headers.get('x-api-key')
        assert auth in (KEY,'Bearer '+KEY)
        body = json.loads(request.content)
        self.requests.append(dict(method=request.method,path=request.url.path,
            content_type=request.headers['content-type'],auth_present=True,body=body,
            timeout=request.extensions.get('timeout'),version=request.headers.get('anthropic-version')))
        if self.handler:
            return self.handler(request)
        return httpx.Response(self.status,json=copy.deepcopy(self.body),headers=(
            {'x-request-id':'req_native'} if self.provider=='openai' else {'request-id':'req_native'}) if self.headers else {},request=request)

    def close(self):
        for client in self.clients:
            client.close()


def sanitized(capture):
    """Preserve wire structure/settings/schema, replace all free text and image bytes."""
    value=copy.deepcopy(capture)
    value.pop('timeout',None)
    body=value['body']
    for field in ('instructions','system'):
        if field in body: body[field]='<canonical-prompt>'
    content=body['input'][0]['content'] if 'input' in body else body['messages'][0]['content']
    for item in content:
        if 'text' in item and not item['text'].startswith('<image position='):
            role=item['text'].split('role="',1)[1].split('"',1)[0]
            item['text']=f'<artifact role="{role}"><synthetic-redacted></artifact>'
        if 'image_url' in item: item['image_url']='data:image/jpeg;base64,<synthetic-jpeg>'
        if item.get('type')=='image': item['source']['data']='<synthetic-jpeg>'
    return value
