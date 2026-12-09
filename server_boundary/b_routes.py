"""B-private route to adapter binding, checked before every dispatch."""
from dataclasses import dataclass

from llm_execution.contracts import RetryPolicy
from llm_execution.evidence import prepare_execution
from .routes import ExecutionRoute, StageRoute
from .errors import IntegrityError


def describe_route(route_id, profile_id, provider, examples, *, release, compatibility=None):
    stages = tuple(StageRoute(stage=request.stage,generation=request.generation,
        execution_profile_sha256=prepare_execution(provider,request,inputs,RetryPolicy(),profile_id=profile_id).profile.sha256)
        for request,inputs in examples)
    options = {'compatibility': compatibility} if compatibility is not None else {}
    return ExecutionRoute(route_id=route_id,execution_profile_id=profile_id,release=release,stages=stages,**options)


@dataclass(frozen=True)
class BoundRoute:
    route: ExecutionRoute
    provider: object
    credential_configured: bool

    def verify(self, *, release, database_schema):
        if not self.credential_configured:
            raise ValueError('route credential reference unavailable')
        if release != self.route.release or database_schema != self.route.compatibility.database_schema:
            raise ValueError('route release/database incompatible')
        if not self.route.enabled:
            raise ValueError('route disabled')
        from .b_service import PROVIDERS
        if self.provider.provider_name not in PROVIDERS:
            raise ValueError('route adapter unavailable')
        actual = describe_route(self.route.route_id, self.route.execution_profile_id, self.provider,
            profile_examples({s.stage.value:s.generation for s in self.route.stages}),release=release,
            compatibility=self.route.compatibility)
        if actual != self.route:
            raise ValueError('route profile digest drift')
        return self.route.readiness()

    def prepare(self, job, request, inputs):
        if job.route != self.route.binding(job.stage):
            raise IntegrityError('route profile binding mismatch')
        if request.generation != self.route.for_stage(job.stage).generation:
            raise IntegrityError('route generation mismatch')
        plan = prepare_execution(self.provider,request,inputs,RetryPolicy(),profile_id=self.route.execution_profile_id)
        if plan.profile.sha256 != job.route.execution_profile_sha256:
            raise IntegrityError('route effective profile drift')
        return plan


def profile_examples(generations):
    """Synthetic, content-independent profile preflight; never calls an SDK."""
    import io
    from types import SimpleNamespace
    from PIL import Image
    from llm_execution.contracts import StageName
    from llm_execution.prompts import load_prompt
    from llm_execution.providers import ProviderInputs, HydratedArtifact, HydratedMedia
    buffer = io.BytesIO()
    Image.new('RGB',(1,1)).save(buffer,format='JPEG')
    result = []
    for stage in StageName:
        prompt = load_prompt(stage)
        request = SimpleNamespace(stage=stage, generation=generations[stage.value],
            prompt_id=prompt.spec.prompt_id,prompt_version=prompt.spec.version,
            prompt_hash=prompt.sha256,expected_output_schema=prompt.spec.expected_output_schema)
        roles = ('intake',) if stage == StageName.EXTRACTION else ('extraction','score','cropcalc')
        inputs = ProviderInputs(prompt_text=prompt.content,
            artifacts=tuple(HydratedArtifact(role,'text/plain' if role=='intake' else 'application/json',b'{}') for role in roles),
            ordered_media=(HydratedMedia(1,'photos/field.jpg','image/jpeg',buffer.getvalue()),) if stage == StageName.EXTRACTION else ())
        result.append((request,inputs))
    return result


def load_catalog(path, *, release):
    """Load B-private declarative profiles. Secrets are referenced, never serialized."""
    import json
    import os
    import stat
    import importlib.metadata
    from pathlib import Path
    from llm_execution.openai_provider import OpenAIProvider, OpenAIProviderConfig, StageGeneration, OPENAI_SDK_VERSION
    from llm_execution.anthropic_provider import AnthropicProvider, AnthropicProviderConfig, AnthropicStageGeneration, ANTHROPIC_SDK_VERSION
    from .security import canonical_json_bytes
    path = Path(path)
    if not path.is_absolute() or path.is_symlink() or path.stat().st_mode & 0o022:
        raise ValueError('route catalog path unsafe')
    if path.stat().st_size > 262144:
        raise ValueError('route catalog too large')
    raw = json.loads(path.read_bytes())
    if set(raw) != {'schema','routes'} or raw['schema'] != 'agro.b-route-catalog/v1.0':
        raise ValueError('route catalog version incompatible')
    if not isinstance(raw['routes'],list) or not 1 <= len(raw['routes']) <= 64:
        raise ValueError('route catalog capacity invalid')
    adapters = {
        'openai':(OpenAIProvider,OpenAIProviderConfig,StageGeneration,OPENAI_SDK_VERSION,'OPENAI_API_KEY'),
        'anthropic':(AnthropicProvider,AnthropicProviderConfig,AnthropicStageGeneration,ANTHROPIC_SDK_VERSION,'ANTHROPIC_API_KEY'),
    }
    result = {}
    for row in raw['routes']:
        if set(row) != {'route','adapter','sdk_version','credential_env','config'} or row['adapter'] not in adapters:
            raise ValueError('route adapter/profile invalid')
        cls,config_cls,stage_cls,pin,credential_ref = adapters[row['adapter']]
        if row['sdk_version'] != pin or importlib.metadata.version(row['adapter']) != pin:
            raise ValueError('route SDK incompatible')
        if row['credential_env'] != credential_ref or not os.environ.get(credential_ref):
            raise ValueError('route credential reference unavailable')
        config = dict(row['config'])
        if 'api_key' in config:
            raise ValueError('route catalog must not contain credentials')
        if config.get('max_concurrent_calls') != 1 or config.get('sdk_margin_seconds') != 10:
            raise ValueError('route profile isolation invalid')
        stages = config.get('stage_generation',{})
        if set(stages) != {'extraction','reasoning'}:
            raise ValueError('route stage configuration missing')
        config['stage_generation'] = {k:stage_cls(**v) for k,v in stages.items()}
        route = ExecutionRoute.model_validate(row['route'])
        if route.route_id in result:
            raise ValueError('duplicate route identity')
        provider = cls(config_cls(api_key=os.environ[credential_ref],**config))
        bound = BoundRoute(route,provider,True)
        bound.verify(release=release,database_schema=2)
        result[route.route_id] = bound
    return result


def main(argv=None):
    """Export verified neutral projections from a prepared B catalog (no API)."""
    import argparse,json
    parser = argparse.ArgumentParser(description='Verify B routes and export neutral projections')
    parser.add_argument('--catalog',required=True)
    parser.add_argument('--release',required=True)
    args = parser.parse_args(argv)
    try:
        routes = load_catalog(args.catalog,release=args.release)
        print(json.dumps([b.route.model_dump(mode='json') for b in routes.values()],sort_keys=True))
        return 0
    except Exception:
        print(json.dumps({'outcome':'rejected','reason':'route_catalog_invalid'}))
        return 1


if __name__ == '__main__':
    raise SystemExit(main())


def verify_offline_catalog(path, *, release):
    """One isolated OpenAI route profile proof; no credentials or SDK client."""
    import json
    import importlib.metadata
    from pathlib import Path
    from llm_execution.openai_provider import OpenAIProvider, OpenAIProviderConfig, StageGeneration, OPENAI_SDK_VERSION
    path = Path(path)
    if not path.is_absolute() or path.is_symlink() or path.stat().st_mode & 0o022 or path.stat().st_size > 262144:
        raise ValueError('offline route catalog path unsafe')
    raw = json.loads(path.read_bytes())
    if set(raw) != {'schema', 'routes'} or raw['schema'] != 'agro.b-route-catalog/v1.0' or len(raw['routes']) != 1:
        raise ValueError('offline isolated catalog required')
    row = raw['routes'][0]
    if (set(row) != {'route','adapter','sdk_version','credential_env','config'} or row['adapter'] != 'openai'
            or row['sdk_version'] != OPENAI_SDK_VERSION or row['credential_env'] != 'OPENAI_API_KEY'
            or importlib.metadata.version('openai') != OPENAI_SDK_VERSION or 'api_key' in row['config']):
        raise ValueError('offline route adapter/config drift')
    config = dict(row['config'])
    if config.get('max_concurrent_calls') != 1 or config.get('sdk_margin_seconds') != 10:
        raise ValueError('offline route isolation invalid')
    if set(config.get('stage_generation', {})) != {'extraction','reasoning'}:
        raise ValueError('offline route stages missing')
    config['stage_generation'] = {k:StageGeneration(**v) for k,v in config['stage_generation'].items()}
    route = ExecutionRoute.model_validate(row['route'])
    provider = OpenAIProvider(OpenAIProviderConfig(api_key=None, **config))
    actual = describe_route(route.route_id, route.execution_profile_id, provider,
        profile_examples({v.stage.value:v.generation for v in route.stages}), release=release,
        compatibility=route.compatibility)
    if actual != route or provider.calls != 0 or provider._client is not None:
        raise ValueError('offline actual ExecutionProfile drift')
    return actual
