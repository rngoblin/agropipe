"""Provider-neutral route identities; no runtime configuration or credentials."""
from typing import Annotated, Literal
from pydantic import Field, StringConstraints, model_validator
from llm_execution.contracts import FrozenModel, HashValue, GenerationRequirements, StageName
import hashlib
import json

def canonical_json_bytes(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(',', ':')).encode('utf-8')

def sha256_bytes(value):
    return 'sha256:' + hashlib.sha256(value).hexdigest()

OpaqueId = Annotated[str, StringConstraints(pattern=r'^[a-zA-Z0-9][a-zA-Z0-9_.:-]{0,63}$')]
Release = Annotated[str, StringConstraints(pattern=r'^[0-9a-f]{40}$')]


class Compatibility(FrozenModel):
    job_protocol: Literal['1.2', '1.3'] = '1.2'
    result_protocol: Literal['1.1'] = '1.1'
    database_schema: Literal[2] = 2
    route_contract: Literal['1.0'] = '1.0'
    execution_profile: Literal['1.0'] = '1.0'
    telemetry: Literal['1.1'] = '1.1'


class StageRoute(FrozenModel):
    stage: StageName
    generation: GenerationRequirements
    execution_profile_sha256: HashValue


class RouteBinding(FrozenModel):
    schema_id: Literal['agro.execution-route-binding/v1.0'] = 'agro.execution-route-binding/v1.0'
    route_id: OpaqueId
    route_sha256: HashValue
    execution_profile_id: OpaqueId
    execution_profile_sha256: HashValue
    release: Release
    stage: StageName
    compatibility: Compatibility = Compatibility()


class ExecutionRoute(FrozenModel):
    schema_id: Literal['agro.execution-route/v1.0'] = 'agro.execution-route/v1.0'
    route_id: OpaqueId
    execution_profile_id: OpaqueId
    release: Release
    enabled: bool = True
    compatibility: Compatibility = Compatibility()
    stages: tuple[StageRoute, StageRoute]
    scope: Literal['owner-only'] = 'owner-only'

    @model_validator(mode='after')
    def both_stages(self):
        if tuple(s.stage for s in self.stages) != (StageName.EXTRACTION, StageName.REASONING):
            raise ValueError('route requires ordered extraction and reasoning capabilities')
        return self

    @property
    def sha256(self):
        return sha256_bytes(canonical_json_bytes(self.model_dump(mode='json')))

    def for_stage(self, stage):
        return next(s for s in self.stages if s.stage == StageName(stage))

    def binding(self, stage):
        return RouteBinding(route_id=self.route_id, route_sha256=self.sha256,
            execution_profile_id=self.execution_profile_id,
            execution_profile_sha256=self.for_stage(stage).execution_profile_sha256,
            release=self.release, stage=stage, compatibility=self.compatibility)

    def readiness(self):
        return dict(route_id=self.route_id, route_sha256=self.sha256,
            release=self.release, compatible=True, available=True, authorized=True)
