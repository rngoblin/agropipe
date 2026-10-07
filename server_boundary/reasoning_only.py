"""R08 owner-only A-side capability for one Reasoning job from accepted Call 1R.

No CLI, provider client, transport factory, retry, or Extraction execution path.
Issuance and deployment are explicit operator operations, never import effects.
The new job's signed local binding carries provenance without changing B wire v1.2.
"""
from __future__ import annotations

import hashlib
import hmac
import json
import os
from datetime import datetime
from pathlib import Path
from typing import Literal

from pydantic import Field

from artifact_contracts import load_extraction, validate_cropcalc, validate_geo
from llm_execution.contracts import FrozenModel, LLMRequest, StageName
from llm_execution.stages import build_request, hydrate_request
from extraction.CHECK_EXTRACTION import check as check_extraction
from llm_execution.storage import write_json_exclusive
from state_atomicity import bounded_file_lock, pretty_json_bytes
from .bundle import build_outbound_bundle, verify_outbound_bundle, verify_outbound_content_clear
from .contracts import RemoteJobStatus, SignedEnvelopeV1, parse_remote_job, parse_remote_result
from .privacy import sanitize_provider_inputs
from .route_contracts import RouteBinding, ExecutionRoute, Compatibility, Release, HashValue
from .security import (canonical_json_bytes, sha256_bytes, verify_envelope,
                       verify_job_integrity, verify_result_integrity)
from .server_a import ServerAClient, _expected_b_input_manifest_hash
from .store import AJobStore

PROFILE_SHA256 = 'sha256:08711712520a133a24be602ed60fe6fa76e825cba05f48145af4e1cfbaef37e0'
ORIGIN_JOB_ID = 'job_c2dae713d585cb8e80068fb33b443cc3'
ORIGIN_ENVELOPE_SHA256 = 'sha256:c8ebcb4572041e1c63600998f9b327f76586f9fcbc168861e808156a7c2273a8'
ORIGIN_RESULT_SHA256 = 'sha256:0200ac71361f69225ebb548f66e07b8042dd1fd339db0abd5c1d7c1113d70098'
ORIGIN_OUTPUT_SHA256 = 'sha256:9765064bcff5e3ce009425b3dd02d9c3af4ead452d999e840f0d9708df70f6d6'
DOMAIN = b'agro.r08-reasoning-only/v1\x00'
DEPLOYMENT_DOMAIN = b'agro.r08-deployment-acceptance/v1\x00'
REQUIRED_SOURCE_FILES = frozenset({
    'server_boundary/reasoning_only.py', 'server_boundary/server_a.py',
    'server_boundary/store.py', 'server_boundary/routes.py',
    'server_boundary/route_contracts.py', 'llm_execution/stages.py',
    'server_boundary/reasoning_supersession.py', 'server_boundary/reasoning_lifecycle.py',
    'server_boundary/reasoning_scope_migration.py', 'server_boundary/b_routes.py',
    'state_atomicity.py', 'llm_execution/storage.py', 'deploy/server-b/one_job_guard.py',
})
# The v1 historical proof floor stays fixed. New executable deployments also
# require the issuer and integrated admission boundaries; old signed records
# are verified as historical evidence, never executed as the new release.
DEPLOYMENT_V1_BASE_FILES = REQUIRED_SOURCE_FILES
REQUIRED_SOURCE_FILES |= frozenset({'server_boundary/reasoning_successor.py',
    'server_boundary/server_b.py', 'server_boundary/bundle.py'})


class DeploymentAcceptance(FrozenModel):
    schema_id: Literal['agro.r08-deployment-acceptance/v1']
    domain: Literal['agro.r08-deployment-acceptance']
    stage: Literal['reasoning']
    scope: Literal['isolated-r08-8445']
    signer_key_id: str
    source_release: Release
    source_files: dict[str, HashValue]
    source_manifest_sha256: HashValue
    driver_sha256: HashValue
    route: ExecutionRoute
    route_sha256: HashValue
    profile_id: Literal['r08-cost-profile-1']
    reasoning_profile_sha256: HashValue
    compatibility: Compatibility


def _source_root():
    return Path(__file__).resolve().parent.parent


class ReasoningOnlyError(ValueError):
    pass


class DispatchConsumed(ReasoningOnlyError):
    """Permission consumed or durable outcome uncertain: never resend."""


class Authorization(FrozenModel):
    schema_id: Literal['agro.r08-reasoning-only-authorization/v1']
    stage: Literal['reasoning']
    case_root: str
    operator: str = Field(min_length=1)
    signing_key_id: str
    authorized_at: datetime
    expires_at: datetime
    route: RouteBinding
    provenance: dict
    request: LLMRequest
    bundle_sha256: str
    b_input_manifest_hash: str
    deployment_sha256: str


def _seal(material, secret, *, domain=DOMAIN):
    digest = sha256_bytes(canonical_json_bytes(material))
    signature = hmac.new(secret, domain + canonical_json_bytes(
        {'material': material, 'sha256': digest}), hashlib.sha256).hexdigest()
    return {'material': material, 'sha256': digest, 'signature': signature}


def _open(record, secret, *, domain=DOMAIN):
    if set(record) != {'material', 'sha256', 'signature'}:
        raise ReasoningOnlyError('invalid sealed record fields')
    expected = _seal(record['material'], secret, domain=domain)
    if record['sha256'] != expected['sha256'] or not isinstance(record['signature'], str) or not hmac.compare_digest(record['signature'], expected['signature']):
        raise ReasoningOnlyError('invalid RONLY signature or hash')
    return record['material']


def seal_deployment_acceptance(material, secret):
    """Operator sealing primitive; the source commit must already be final.

    Does not write/install anything or authorize a provider operation.
    """
    if len(secret) < 32:
        raise ReasoningOnlyError('deployment signing key too short')
    material = DeploymentAcceptance.model_validate(material).model_dump(mode='json')
    return _seal(material, secret, domain=DEPLOYMENT_DOMAIN)


def _read(path):
    if path.is_symlink():
        raise ReasoningOnlyError('symlink state is forbidden')
    return json.loads(path.read_bytes())


def _ensure(path, record):
    if path.exists():
        if _read(path) != record:
            raise ReasoningOnlyError('immutable RONLY state conflict')
    else:
        write_json_exclusive(path, record)


def _time(value):
    if value.tzinfo is None or value.utcoffset() is None:
        raise ReasoningOnlyError('timezone-aware time required')
    return value


def _reasoning(request):
    if request.stage != StageName.REASONING or request.attempt_number != 1 or request.ordered_media:
        raise ReasoningOnlyError('only one media-free Reasoning attempt is authorized')


class ReasoningOnlyDriver:
    def __init__(self, *, case_dir, submitted_envelope, signed_result, a_keys,
                 b_keys, route, signing_key_id, signing_secret, route_store,
                 deployment_manifest, expected_release,
                 fault_hook=None):
        self.case = Path(case_dir).absolute()
        if self.case.resolve() != self.case or not self.case.is_dir():
            raise ReasoningOnlyError('canonical existing case path required')
        self.root = self.case / 'r08_reasoning_only'
        if self.root.is_symlink():
            raise ReasoningOnlyError('symlink RONLY state root')
        self.submitted = Path(submitted_envelope)
        self.result = Path(signed_result)
        self.a_keys, self.b_keys = dict(a_keys), dict(b_keys)
        self.route = route
        self.key_id, self.secret = signing_key_id, signing_secret
        self.routes, self.fault_hook = route_store, fault_hook
        self.deployment_manifest = Path(deployment_manifest)
        self.expected_release = expected_release
        if len(signing_secret) < 32 or self.a_keys.get(signing_key_id) != signing_secret:
            raise ReasoningOnlyError('isolated signing key unavailable')
        self._route()

    def _route(self):
        r = self.route
        record = _read(self.deployment_manifest)
        accepted = DeploymentAcceptance.model_validate(_open(record, self.secret, domain=DEPLOYMENT_DOMAIN))
        root = _source_root()
        if (accepted.signer_key_id != self.key_id
                or accepted.source_release != self.expected_release
                or root.name != accepted.source_release
                or accepted.route != r or r.release != accepted.source_release
                or accepted.route_sha256 != r.sha256 or not r.enabled
                or accepted.compatibility != r.compatibility
                or accepted.profile_id != r.execution_profile_id
                or accepted.reasoning_profile_sha256 != PROFILE_SHA256
                or r.for_stage('reasoning').execution_profile_sha256 != PROFILE_SHA256):
            raise ReasoningOnlyError('deployment release/route/profile acceptance mismatch')
        files = accepted.source_files
        if (not REQUIRED_SOURCE_FILES <= files.keys()
                or accepted.source_manifest_sha256 != sha256_bytes(canonical_json_bytes(files))
                or files['server_boundary/reasoning_only.py'] != accepted.driver_sha256):
            raise ReasoningOnlyError('deployment source manifest invalid')
        for name, expected in files.items():
            relative = Path(name)
            path = root / relative
            if (relative.is_absolute() or '..' in relative.parts or path.is_symlink()
                    or not path.resolve().is_relative_to(root)
                    or sha256_bytes(path.read_bytes()) != expected):
                raise ReasoningOnlyError('deployment source bytes mismatch: ' + name)
        inventory = set()
        for directory, dirs, names in os.walk(root):
            dirs[:] = [d for d in dirs if d not in {'__pycache__', '.venv-routes'}]
            for name in names:
                relative = str((Path(directory) / name).relative_to(root))
                if relative != 'release-manifest.json':
                    inventory.add(relative)
        if inventory != set(files):
            raise ReasoningOnlyError('deployment source inventory mismatch')
        self.deployment_sha256 = record['sha256']
        return r.binding('reasoning')

    def _checkpoint(self, name):
        if self.fault_hook:
            self.fault_hook(name)

    def _history(self):
        opened = []
        for path, expected, direction, kind, keys in (
            (self.submitted, ORIGIN_ENVELOPE_SHA256, 'a_to_b', 'remote_job', self.a_keys),
            (self.result, ORIGIN_RESULT_SHA256, 'b_to_a', 'remote_result', self.b_keys),
        ):
            raw = path.read_bytes()
            if sha256_bytes(raw) != expected:
                raise ReasoningOnlyError('Call 1R signed bytes drift')
            envelope = SignedEnvelopeV1.model_validate_json(raw)
            if direction == 'a_to_b' and envelope.key_id != self.key_id:
                raise ReasoningOnlyError('RONLY requires the isolated historical A signer')
            opened.append(verify_envelope(raw, expected_direction=direction,
                expected_payload_type=kind, keyring=keys, now=envelope.issued_at).payload)
        job, result = parse_remote_job(opened[0]), parse_remote_result(opened[1])
        verify_job_integrity(job); verify_result_integrity(result)
        if job.job_id != ORIGIN_JOB_ID or job.stage != StageName.EXTRACTION or result.status != RemoteJobStatus.SUCCEEDED:
            raise ReasoningOnlyError('accepted historical Extraction required')
        store = AJobStore(self.case)
        mapping = store.load_mapping(job.job_id)
        request, durable = ServerAClient._verify_result_request_binding(store, mapping, result)
        binding = store.authoritative_output_binding(job.job_id)
        if durable != job or store.accepted_result(job.job_id) != result or store.status(job.job_id) != RemoteJobStatus.SUCCEEDED or binding is None:
            raise ReasoningOnlyError('historical durable acceptance missing')
        raw = (self.case / 'extraction.json').read_bytes()
        output = load_extraction(self.case / 'extraction.json')
        if (sha256_bytes(raw) != ORIGIN_OUTPUT_SHA256
                or output != ServerAClient._authoritative_output(mapping, result.validated_structured_output)
                or binding.result_checksum != result.result_checksum
                or binding.canonical_output_sha256 != result.output_sha256
                or binding.authoritative_output_sha256 != sha256_bytes(canonical_json_bytes(output))
                or binding.media_binding_sha256 != mapping.media_binding_sha256):
            raise ReasoningOnlyError('historical authoritative output drift')
        # Check the existing authoritative file directly. The generic semantic
        # wrapper creates a temporary case and is unsuitable for read-only inspection.
        inputs = hydrate_request(request, self.case)
        if check_extraction(str(self.case / 'extraction.json'), expected_media_filenames=tuple(
                Path(media.relative_path).name for media in inputs.ordered_media)):
            raise ReasoningOnlyError('historical extraction semantic validation failed')
        files = {}
        for p in sorted(store.job_dir(job.job_id).rglob('*')):
            if p.is_symlink():
                raise ReasoningOnlyError('symlink history forbidden')
            if p.is_file():
                files[str(p.relative_to(store.job_dir(job.job_id)))] = sha256_bytes(p.read_bytes())
        return dict(job_id=job.job_id, request_checksum=job.request_checksum,
            result_checksum=result.result_checksum, submitted_envelope_sha256=ORIGIN_ENVELOPE_SHA256,
            signed_result_sha256=ORIGIN_RESULT_SHA256, extraction_sha256=ORIGIN_OUTPUT_SHA256,
            historical_job_files_sha256=sha256_bytes(canonical_json_bytes(files)))

    def _derived(self):
        # This narrowly pinned case has no place-name/geocoding or weather path.
        import geo
        import CROPCALC
        from reasoning.SCORE import score
        extraction = load_extraction(self.case / 'extraction.json')
        if extraction['identification']['region']['value'] or (self.case / 'weather.json').exists():
            raise ReasoningOnlyError('unexpected geographic/weather inputs')
        location = geo.resolve(self.case)
        location.update(geo.resolve_date(self.case))
        location = validate_geo(location)
        if location['lat'] is not None or location['lon'] is not None:
            raise ReasoningOnlyError('unexpected coordinates')
        if (self.case / 'geo.json').read_bytes() != pretty_json_bytes(location):
            raise ReasoningOnlyError('deterministic geo drift')
        calc = CROPCALC.calc(extraction)
        calc['vegetation'] = CROPCALC.calc_vegetation(extraction, None, location)
        expected = {'cropcalc.json': validate_cropcalc(calc), 'score.json': score(extraction, case_dir=self.case)}
        for name, value in expected.items():
            if (self.case / name).read_bytes() != pretty_json_bytes(value):
                raise ReasoningOnlyError('deterministic input drift: ' + name)

    def inspect(self, *, at):
        """Read-only, including signature verification; never issues capability."""
        self._route()
        provenance = self._history()
        self._derived()
        request = build_request('reasoning', self.case, created_at=_time(at),
            request_id='req_' + sha256_bytes(canonical_json_bytes(provenance))[7:39],
            generation=self.route.for_stage('reasoning').generation)
        _reasoning(request)
        inputs = hydrate_request(request, self.case)
        artifacts, media = sanitize_provider_inputs(request, inputs)
        bundle = build_outbound_bundle(stage=request.stage, source_revision_hash=request.case_revision,
            artifacts=artifacts, media=media, created_at=request.created_at)
        verify_outbound_bundle(bundle); verify_outbound_content_clear(bundle)
        return dict(provenance=provenance, request=request.model_dump(mode='json'),
            bundle_sha256=bundle.manifest.bundle_sha256,
            b_input_manifest_hash=_expected_b_input_manifest_hash(request, bundle),
            deployment_sha256=self.deployment_sha256)

    def authorize(self, *, operator, now, expires_at):
        """Explicit issuance only. In R08-RONLY this is exercised in scratch only."""
        self._route()
        with bounded_file_lock(self.root / '.lock', timeout_seconds=10):
            from .reasoning_supersession import require_unfenced
            require_unfenced(self.case)
            if not (self.root / 'authorization.json').exists() and any(
                    p.name != '.lock' for p in self.root.iterdir()):
                raise ReasoningOnlyError('orphan RONLY state cannot issue a new authorization')
            material = Authorization(schema_id='agro.r08-reasoning-only-authorization/v1',
                stage='reasoning', case_root=str(self.case), operator=operator,
                signing_key_id=self.key_id, authorized_at=_time(now), expires_at=_time(expires_at),
                route=self._route(), **self.inspect(at=now)).model_dump(mode='json')
            record = _seal(material, self.secret)
            self._validate(record, now=now)
            _ensure(self.root / 'authorization.json', record)
            return record

    def _validate(self, record, *, now):
        auth = Authorization.model_validate(_open(record, self.secret))
        _reasoning(auth.request)
        if (auth.case_root != str(self.case) or auth.route != self._route()
                or auth.signing_key_id != self.key_id
                or not _time(auth.authorized_at) <= _time(now) < _time(auth.expires_at)
                or not 960 <= (auth.expires_at - auth.authorized_at).total_seconds() <= 3600
                or not (auth.expires_at - auth.authorized_at).total_seconds().is_integer()):
            raise ReasoningOnlyError('RONLY authorization scope or time invalid')
        actual = self.inspect(at=auth.authorized_at)
        for key, value in actual.items():
            if auth.model_dump(mode='json')[key] != value:
                raise ReasoningOnlyError('RONLY authorized inputs/provenance changed')
        return auth

    def _client(self):
        return ServerAClient(signing_key_id=self.key_id, signing_secret=self.secret,
            b_verification_keys=self.b_keys, route_store=self.routes,
            authorized_route=self.route, authorized_routes=(self.route,))

    def _job(self, job, auth):
        verify_job_integrity(job)
        if (job.stage != StageName.REASONING or job.route != self._route()
                or job.attempt_number != 1 or job.ordered_media
                or job.generation != auth.request.generation
                or job.prompt_id != auth.request.prompt_id
                or job.prompt_version != auth.request.prompt_version
                or job.prompt_hash != auth.request.prompt_hash
                or job.expected_output_schema != auth.request.expected_output_schema
                or job.outbound_bundle.source_revision_hash != auth.request.case_revision
                or job.outbound_bundle.bundle_sha256 != auth.bundle_sha256
                or job.created_at != auth.authorized_at or job.expires_at != auth.expires_at):
            raise ReasoningOnlyError('job is outside Reasoning-only authorization')
        store = AJobStore(self.case)
        mapping = store.load_mapping(job.job_id)
        request, durable = ServerAClient._verify_durable_media_binding(store, mapping)
        if (request != auth.request or job != durable
                or mapping.expected_b_input_manifest_hash != auth.b_input_manifest_hash
                or mapping.local_input_manifest_hash != auth.request.input_manifest_hash
                or mapping.local_case_revision != auth.request.case_revision
                or mapping.local_request_id != auth.request.request_id
                or mapping.local_case_id != auth.request.case_id):
            raise ReasoningOnlyError('job request/manifest drift')
        if self.routes.route(self.route.route_id) != self.route or self.routes.binding(job.job_id) != job.route:
            raise ReasoningOnlyError('durable route binding drift')

    def _binding(self, auth_record, auth, job):
        return _seal(dict(schema_id='agro.r08-reasoning-only-job-binding/v1',
            stage='reasoning', job_id=job.job_id, request_checksum=job.request_checksum,
            authorization_sha256=auth_record['sha256'], provenance=auth.provenance,
            reasoning_input_manifest_hash=auth.request.input_manifest_hash,
            b_input_manifest_hash=auth.b_input_manifest_hash, route=job.route.model_dump(mode='json')),
            self.secret)

    def prepare(self, *, now):
        self._route()
        with bounded_file_lock(self.root / '.lock', timeout_seconds=10):
            from .reasoning_supersession import require_unfenced
            require_unfenced(self.case)
            record = _read(self.root / 'authorization.json')
            auth = self._validate(record, now=now)
            pointer = self.root / 'prepared.json'
            store = AJobStore(self.case)
            if pointer.exists():
                material = _open(_read(pointer), self.secret)
                job = store.load_remote_job(material['job_id'])
                self._job(job, auth)
                expected = self._binding(record, auth, job)
                if _read(pointer) != expected or _read(store.job_dir(job.job_id) / 'r08_ronly_binding.json') != expected:
                    raise ReasoningOnlyError('prepared binding drift')
                return job
            if (self.root / 'dispatch-intent.json').exists():
                raise DispatchConsumed('dispatch intent without prepared state')
            # Do not let generic store recovery hide unknown/corrupt durable jobs.
            existing = []
            for path in store.root.glob('job_*'):
                if path.name == ORIGIN_JOB_ID:
                    continue
                job = store.load_remote_job(path.name)
                self._job(job, auth)
                if store.status(job.job_id) != RemoteJobStatus.CREATED:
                    raise DispatchConsumed('existing job already left CREATED')
                existing.append(job)
            if len(existing) > 1:
                raise ReasoningOnlyError('multiple existing Reasoning jobs')
            if existing:
                job = existing[0]
            else:
                _reasoning(auth.request)  # Last gate before generic stage-capable API.
                job = self._client().create_job(auth.request, self.case, now=auth.authorized_at,
                    ttl_seconds=int((auth.expires_at - auth.authorized_at).total_seconds()))
            self._job(job, auth)
            self._checkpoint('after_job')
            binding = self._binding(record, auth, job)
            _ensure(store.job_dir(job.job_id) / 'r08_ronly_binding.json', binding)
            self._checkpoint('after_binding')
            _ensure(pointer, binding)
            self._checkpoint('after_prepared')
            return job

    def dispatch(self, transport, *, now, receipt_clock=None):
        """One transport submission, never automatic retry or reconciliation."""
        self._route()
        with bounded_file_lock(self.root / '.lock', timeout_seconds=10):
            from .reasoning_supersession import require_unfenced
            require_unfenced(self.case)
            intent = self.root / 'dispatch-intent.json'
            if intent.exists():
                raise DispatchConsumed('dispatch permission already consumed; no resend')
            record = _read(self.root / 'authorization.json')
            auth = self._validate(record, now=now)
            pointer = _read(self.root / 'prepared.json')
            job = AJobStore(self.case).load_remote_job(_open(pointer, self.secret)['job_id'])
            self._job(job, auth)
            expected = self._binding(record, auth, job)
            if pointer != expected or _read(AJobStore(self.case).job_dir(job.job_id) / 'r08_ronly_binding.json') != expected:
                raise ReasoningOnlyError('prepared binding drift')
            if AJobStore(self.case).status(job.job_id) != RemoteJobStatus.CREATED:
                raise DispatchConsumed('job already left CREATED; no resend')
            if (auth.expires_at - _time(now)).total_seconds() < job.generation.timeout_seconds + 60:
                raise ReasoningOnlyError('insufficient authorization lifetime')
            # Exclusive fsynced publication MUST complete before transport access.
            write_json_exclusive(intent, _seal(dict(schema_id='agro.r08-reasoning-only-intent/v1',
                binding_sha256=expected['sha256'], job_id=job.job_id, at=now.isoformat()), self.secret))
            self._checkpoint('after_intent')
        # Intent is durable before releasing the lock. Generic transport takes
        # the same lock; a racing abandonment sees intent and must HOLD.
        return self._client().run_remote(job, self.case, transport, now=now,
                                        receipt_clock=receipt_clock)


    def dispatch_successor(self, issuer, transport, *, now, receipt_clock=None):
        """Exact completed successor through the existing A transport path."""
        from .reasoning_successor import launch
        with launch(self, issuer, now=now) as job:
            return self._client().run_remote(job, self.case, transport, now=now,
                                             receipt_clock=receipt_clock)
