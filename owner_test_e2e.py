#!/usr/bin/env python3
"""Trusted Server A composition for one real owner-only physical E2E case."""
from __future__ import annotations

import argparse
import hashlib
import hmac
import json
import math
import os
import re
import stat
import subprocess
import sys
import time
import uuid
from dataclasses import dataclass, replace
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import case_state
import media_retention
from cultivars import cultivar_miss_details, load_cultivars
from regions import region_ambiguity_details
import dashboard.config as dashboard_config
from dashboard.audit import AuditLog
from dashboard.auth import load_auth_settings
from dashboard.config import OWNER_USER_ID
from dashboard.services import CaseCommandService, observe_case
from llm_execution.contracts import GenerationRequirements, StageName
from llm_execution.stages import build_request
from mark_analysis_started import mark as mark_analysis_started
from server_boundary.bundle import OutboundBundleStore, verify_clearance
from server_boundary.contracts import RemoteJobStatus
from server_boundary.errors import BoundaryError
from server_boundary.network_client import HTTPSRemoteTransport, NetworkTimeouts
from server_boundary.privacy import result_privacy_warnings
from server_boundary.security import canonical_json_bytes, sha256_bytes
from server_boundary.server_a import ServerAClient
from server_boundary.store import AJobStore
from server_boundary.routes import RouteStore, ExecutionRoute
from state_atomicity import atomic_append_text, atomic_write_json, sha256_file
import owner_workflow_state


REPOSITORY_ROOT = Path(__file__).resolve().parent
CASES_ROOT = Path(os.environ.get("AGROPIPE_CASES_DIR", REPOSITORY_ROOT / "cases"))
DEFAULT_CONFIG = Path.home() / ".config" / "agropipe-owner-test" / "owner-test.env"
AUTHORIZATION_FILENAME = "owner_test_openai_authorization.json"
AUTO_CLASSIFICATION_FILENAME = "AUTO_CLASSIFIED_TEST_OWNER.json"
from pipeline_timing import TIMELINE_FILENAME
LEGACY_AUTH_SCHEMA = "agro.owner-test-openai-authorization/v1.1"
AUTH_SCHEMA = "agro.owner-test-authorization/v1.2"
ROUTE_BINDING_SCHEMA = "agro.owner-test-openai-route-binding/v1.0"
# Звенья цепочки таймаутов A -> B: запрос прохода укладывается в предел B
# (равенство допустимо, как в BoundaryLimits.validate_job), каждое следующее
# звено больше предыдущего не меньше чем на этот запас.
TIMEOUT_CHAIN_MARGIN_SECONDS = 5.0
FORBIDDEN_CASE_IDS = frozenset({
    "2026-09-08_001",
    "2026-09-13_001",
    "2026-09-14_001",
})
CASE_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,127}$")
SHA_RE = re.compile(r"^sha256:[0-9a-f]{64}$")
COMMIT_RE = re.compile(r"^[0-9a-f]{40}$")


class OwnerTestE2EError(RuntimeError):
    pass


@dataclass(frozen=True)
class RouteConfig:
    hmac_file: Path
    host: str
    port: int
    server_name: str
    ca_certificate: Path
    client_certificate: Path
    client_private_key: Path
    expected_release: str
    execution_profile: str
    route_store_path: Path
    route: ExecutionRoute
    extraction_timeout_seconds: float
    reasoning_timeout_seconds: float
    response_timeout_seconds: float
    job_ttl_seconds: int
    extraction_max_output_tokens: int
    reasoning_max_output_tokens: int

    def stage_timeout_seconds(self, stage: StageName) -> float:
        if stage == StageName.EXTRACTION:
            return self.extraction_timeout_seconds
        return self.reasoning_timeout_seconds

    def stage_max_output_tokens(self, stage: StageName) -> int:
        if stage == StageName.EXTRACTION:
            return self.extraction_max_output_tokens
        return self.reasoning_max_output_tokens


@dataclass(frozen=True)
class SigningMaterial:
    key_id: str
    secret: bytes
    b_keys: dict[str, bytes]


def _utc_now() -> datetime:
    return datetime.now(timezone.utc)


def _read_env(path: Path) -> dict[str, str]:
    if path.is_symlink() or not path.is_file():
        raise OwnerTestE2EError(f"configuration file is missing or unsafe: {path}")
    metadata = path.stat()
    if stat.S_IMODE(metadata.st_mode) & 0o077:
        raise OwnerTestE2EError(f"configuration file permissions are unsafe: {path}")
    values: dict[str, str] = {}
    for line in path.read_text(encoding="utf-8").splitlines():
        if not line or line.lstrip().startswith("#"):
            continue
        name, separator, value = line.partition("=")
        if not separator or not name:
            raise OwnerTestE2EError(f"malformed configuration row in {path}")
        values[name] = value
    return values


def _required(values: dict[str, str], name: str) -> str:
    value = values.get(name, "").strip()
    if not value:
        raise OwnerTestE2EError(f"required owner-test configuration is missing: {name}")
    return value


def _invalid(name: str) -> OwnerTestE2EError:
    return OwnerTestE2EError(f"owner-test configuration value is invalid: {name}")


def _positive_seconds(values: dict[str, str], name: str) -> float:
    try:
        value = float(_required(values, name))
    except ValueError as exc:
        raise _invalid(name) from exc
    if not math.isfinite(value) or value <= 0:
        raise _invalid(name)
    return value


def _positive_int(values: dict[str, str], name: str) -> int:
    raw = _required(values, name)
    if not raw.isdigit() or int(raw) <= 0:
        raise _invalid(name)
    return int(raw)


def timeout_chain_violations(
    *,
    extraction_timeout: float,
    reasoning_timeout: float,
    provider_timeout: float,
    execution_timeout: float,
    response_timeout: float,
    job_ttl: float,
) -> list[str]:
    """Нарушения порядка шести чисел пути A -> B; пустой список – порядок цел."""
    margin = TIMEOUT_CHAIN_MARGIN_SECONDS
    violations = []
    for name, value in (
        ("extraction_timeout", extraction_timeout),
        ("reasoning_timeout", reasoning_timeout),
    ):
        if value > provider_timeout:
            violations.append(f"{name} {value:g} > provider_timeout {provider_timeout:g}")
    for lower_name, lower, upper_name, upper in (
        ("provider_timeout", provider_timeout, "execution_timeout", execution_timeout),
        ("execution_timeout", execution_timeout, "response_timeout", response_timeout),
        ("response_timeout", response_timeout, "job_ttl", job_ttl),
    ):
        if upper < lower + margin:
            violations.append(
                f"{upper_name} {upper:g} < {lower_name} {lower:g} + {margin:g}"
            )
    return violations


def load_route_config(path: Path | str = DEFAULT_CONFIG, *, route_id=None) -> RouteConfig:
    values = _read_env(Path(path))
    try:
        port = int(_required(values, "AGROPIPE_OWNER_TEST_B_PORT"))
    except ValueError as exc:
        raise OwnerTestE2EError("owner-test B port is invalid") from exc
    expected_release = _required(values, "AGROPIPE_OWNER_TEST_EXPECTED_RELEASE")
    route_path = Path(_required(values, "AGROPIPE_OWNER_TEST_ROUTE_STORE"))
    if not route_path.is_absolute() or not route_path.is_file():
        raise OwnerTestE2EError('AGROPIPE_OWNER_TEST_ROUTE_STORE must identify an initialized store')
    try:
        route = RouteStore(route_path).route(route_id)
    except ValueError as exc:
        raise OwnerTestE2EError('route configuration unavailable') from exc
    profile = route.execution_profile_id
    if not 1 <= port <= 65535 or port == 8443:
        raise OwnerTestE2EError("owner-test B port must be isolated from default Mock")
    if not COMMIT_RE.fullmatch(expected_release):
        raise OwnerTestE2EError("owner-test expected release must be an exact Git SHA")
    return RouteConfig(
        hmac_file=Path(_required(values, "AGROPIPE_OWNER_TEST_HMAC_FILE")),
        host=_required(values, "AGROPIPE_OWNER_TEST_B_HOST"),
        port=port,
        server_name=_required(values, "AGROPIPE_OWNER_TEST_B_SERVER_NAME"),
        ca_certificate=Path(_required(values, "AGROPIPE_OWNER_TEST_B_CA")),
        client_certificate=Path(_required(values, "AGROPIPE_OWNER_TEST_A_CERT")),
        client_private_key=Path(_required(values, "AGROPIPE_OWNER_TEST_A_KEY")),
        expected_release=expected_release,
        execution_profile=profile,
        route_store_path=route_path,
        route=route,
        extraction_timeout_seconds=_positive_seconds(
            values, "AGROPIPE_OWNER_TEST_TIMEOUT_EXTRACTION"
        ),
        reasoning_timeout_seconds=_positive_seconds(
            values, "AGROPIPE_OWNER_TEST_TIMEOUT_REASONING"
        ),
        response_timeout_seconds=_positive_seconds(
            values, "AGROPIPE_OWNER_TEST_RESPONSE_TIMEOUT"
        ),
        job_ttl_seconds=_positive_int(values, "AGROPIPE_OWNER_TEST_JOB_TTL"),
        extraction_max_output_tokens=_positive_int(
            values, "AGROPIPE_OWNER_TEST_MAX_OUTPUT_TOKENS_EXTRACTION"
        ),
        reasoning_max_output_tokens=_positive_int(
            values, "AGROPIPE_OWNER_TEST_MAX_OUTPUT_TOKENS_REASONING"
        ),
    )


def load_signing_material(path: Path | str) -> SigningMaterial:
    values = _read_env(Path(path))
    try:
        key_id = _required(values, "AGROPIPE_A_SIGNING_KEY_ID")
        secret = bytes.fromhex(_required(values, "AGROPIPE_A_SIGNING_SECRET_HEX"))
        raw_b_keys = json.loads(_required(values, "AGROPIPE_B_HMAC_KEYS"))
        b_keys = {str(key): bytes.fromhex(str(value)) for key, value in raw_b_keys.items()}
    except (ValueError, TypeError, json.JSONDecodeError) as exc:
        raise OwnerTestE2EError("owner-test HMAC file is malformed") from exc
    if (
        not key_id.startswith("a-owner-test-")
        or len(secret) < 32
        or len(b_keys) != 1
        or any(not key.startswith("b-owner-test-") or len(value) < 32 for key, value in b_keys.items())
    ):
        raise OwnerTestE2EError("owner-test HMAC identities are not isolated")
    return SigningMaterial(key_id=key_id, secret=secret, b_keys=b_keys)


def _case_dir(case_id: str) -> Path:
    if case_id in FORBIDDEN_CASE_IDS:
        raise OwnerTestE2EError("historical case is forbidden for physical owner-only E2E")
    if not CASE_ID_RE.fullmatch(case_id):
        raise OwnerTestE2EError("case ID is invalid")
    root = CASES_ROOT.resolve()
    candidate = root / case_id
    if candidate.is_symlink():
        raise OwnerTestE2EError("case directory cannot be a symbolic link")
    path = candidate.resolve()
    try:
        path.relative_to(root)
    except ValueError as exc:
        raise OwnerTestE2EError("case path escapes the production cases root") from exc
    if path.is_symlink() or not path.is_dir():
        raise OwnerTestE2EError("case does not exist in the production cases root")
    return path


def _load_json(path: Path) -> dict[str, Any]:
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise OwnerTestE2EError(f"required durable state is unreadable: {path.name}") from exc
    if not isinstance(value, dict):
        raise OwnerTestE2EError(f"required durable state is not an object: {path.name}")
    return value


def _read_originating_user(case_dir: Path) -> int | None:
    intake = case_dir / "intake.md"
    if not intake.is_file():
        return None
    for line in intake.read_text(encoding="utf-8").splitlines():
        name, separator, value = line.partition(":")
        if separator and name.strip() == "max_user_id":
            stripped = value.strip()
            return int(stripped) if stripped.isdigit() else None
    return None


def _assert_real_owner_case(case_dir: Path, operator: str) -> dict[str, Any]:
    settings = load_auth_settings()
    if not settings.configured or operator != settings.username:
        raise OwnerTestE2EError("operator is not the configured authenticated dashboard admin")
    if OWNER_USER_ID is None:
        raise OwnerTestE2EError("trusted MAX owner is not configured on Server A")
    assembly = _load_json(case_dir / "assembly.json")
    if (
        assembly.get("schema") != "agro.case-assembly/v1.0"
        or assembly.get("status") != "committed"
        or assembly.get("case_id") != case_dir.name
        or str(assembly.get("user_id")) != str(OWNER_USER_ID)
    ):
        raise OwnerTestE2EError("case is not a committed real owner ingress assembly")
    media_snapshot = assembly.get("media_invariants")
    if (
        not isinstance(media_snapshot, dict)
        or media_snapshot.get("schema") != media_retention.MEDIA_INVARIANTS_SCHEMA
    ):
        raise OwnerTestE2EError("case lacks committed media invariant evidence")
    try:
        media_retention.validate_media_invariants(
            case_dir,
            expected_photos=int(assembly.get("photos", 0)),
            expected_voice=int(assembly.get("voice", 0)),
        )
    except Exception as exc:
        raise OwnerTestE2EError("case media invariants are not valid") from exc
    origin = _read_originating_user(case_dir)
    if origin != OWNER_USER_ID:
        raise OwnerTestE2EError("case does not originate from the configured owner MAX chat")
    return {"assembly": assembly, "owner_id": origin}


def _assert_trusted_case(case_dir: Path, operator: str) -> dict[str, Any]:
    import client_access
    if client_access.is_client_case(case_dir):
        trusted = _assert_client_case(case_dir, operator)
        expected_classification = 'client'
    else:
        trusted = _assert_real_owner_case(case_dir, operator)
        expected_classification = 'test'
    metadata_path = case_dir / case_state.OPERATOR_METADATA_FILENAME
    try:
        metadata = case_state.load_operator_metadata(metadata_path)
    except Exception as exc:
        raise OwnerTestE2EError(
            "owner-only OpenAI execution requires TEST classification"
        ) from exc
    if metadata.get("classification") != expected_classification:
        raise OwnerTestE2EError('owner-only OpenAI execution requires TEST classification' if expected_classification == 'test' else 'case classification does not match admission')
    return {**trusted, "metadata": metadata}


def _assert_client_case(case_dir, operator):
    import client_access
    settings = load_auth_settings()
    if not settings.configured or settings.username != operator or not client_access.admitted(case_dir):
        raise OwnerTestE2EError('authenticated admin and durable client admission required')
    assembly = _load_json(case_dir/'assembly.json')
    media_retention.validate_media_invariants(case_dir, expected_photos=int(assembly.get('photos',0)),
                                             expected_voice=int(assembly.get('voice',0)))
    return {'assembly':assembly, 'owner_id':None}


def ensure_client_classification(case_id, operator):
    case_dir = _case_dir(case_id)
    _assert_client_case(case_dir, operator)
    path = case_dir/case_state.OPERATOR_METADATA_FILENAME
    if path.exists():
        if case_state.load_operator_metadata(path)['classification'] != 'client':
            raise OwnerTestE2EError('client admission cannot use TEST classification')
        return {'case_id':case_id,'classification':'client','idempotent':True}
    service = CaseCommandService(CASES_ROOT, AuditLog(dashboard_config.AUDIT_LOG_PATH),
        trusted_admin_operator=operator, trusted_owner_max_user_id=OWNER_USER_ID)
    result = service.classify(operator=operator, case_id=case_id, classification='client',
                              expected_state_token=observe_case(case_dir).state_token)
    if result.audit_incomplete: raise OwnerTestE2EError('classification audit incomplete')
    return {'case_id':case_id,'classification':'client','idempotent':result.idempotent}


class ClientPrivacyRequired(OwnerTestE2EError):
    pass


def client_privacy_ready(case_dir, config_path):
    try:
        config = load_route_config(config_path)
        signing = load_signing_material(config.hmac_file)
        request = _request(config, StageName.EXTRACTION, case_dir)
        preview = _client(signing).prepare_privacy_preview(request,case_dir)
        store = OutboundBundleStore(case_dir)
        clearance = store.load_clearance(preview['bundle_sha256'])
        verify_clearance(store.load(preview['bundle_sha256']),clearance)
        return clearance.review_type == 'human-reviewed'
    except BoundaryError:
        return False


def ensure_owner_test_classification(case_id: str, operator: str) -> dict[str, Any]:
    """Classify only a proven real owner ingress through the audited command path."""
    case_dir = _case_dir(case_id)
    _assert_real_owner_case(case_dir, operator)
    metadata_path = case_dir / case_state.OPERATOR_METADATA_FILENAME
    if metadata_path.is_file():
        metadata = case_state.load_operator_metadata(metadata_path)
        if metadata.get("classification") != "test":
            raise OwnerTestE2EError("existing CLIENT classification cannot become TEST")
        return {"case_id": case_id, "classification": "test", "idempotent": True}
    service = CaseCommandService(
        CASES_ROOT,
        AuditLog(dashboard_config.AUDIT_LOG_PATH),
        trusted_admin_operator=operator,
        trusted_owner_max_user_id=OWNER_USER_ID,
    )
    before = observe_case(case_dir)
    result = service.classify(
        operator=operator,
        case_id=case_id,
        classification="test",
        expected_state_token=before.state_token,
    )
    if result.audit_incomplete:
        raise OwnerTestE2EError(
            "TEST classification changed but audit completion requires reconciliation"
        )
    _assert_trusted_case(case_dir, operator)
    _event(
        case_dir,
        "owner_test_classified",
        action_id=result.action_id,
        idempotent=result.idempotent,
    )
    return {
        "case_id": case_id,
        "classification": "test",
        "action_id": result.action_id,
        "idempotent": result.idempotent,
    }


def record_automatic_owner_classification(
    case_dir: Path,
    *,
    policy_version: str,
    classification: dict[str, Any],
) -> dict[str, Any]:
    """Commit the policy decision separately from user-controlled intake text."""
    path = case_dir / AUTO_CLASSIFICATION_FILENAME
    record = {
        "schema": "agro.auto-classified-test-owner/v1.0",
        "event": "AUTO_CLASSIFIED_TEST_OWNER",
        "case_id": case_dir.name,
        "classification": "test",
        "owner_bound": True,
        "owner_reference_sha256": sha256_bytes(
            f"max_user_id:{OWNER_USER_ID}".encode("utf-8")
        ),
        "policy_version": policy_version,
        "classified_at": _utc_now().isoformat(),
        "classification_action_id": classification.get("action_id"),
    }
    if path.is_file():
        existing = _load_json(path)
        stable_keys = {
            "schema", "event", "case_id", "classification", "owner_bound",
            "owner_reference_sha256", "policy_version",
        }
        if any(existing.get(key) != record.get(key) for key in stable_keys):
            raise OwnerTestE2EError("automatic owner classification evidence conflicts")
        return existing
    atomic_write_json(path, record, expected_sha256=None)
    _event(
        case_dir,
        "AUTO_CLASSIFIED_TEST_OWNER",
        policy_version=policy_version,
        classification_action_id=classification.get("action_id"),
        owner_bound=True,
    )
    return record


def _release_head() -> str:
    if (REPOSITORY_ROOT / 'release-manifest.json').exists():
        from release_identity import verified_archive_release
        try:
            return verified_archive_release(REPOSITORY_ROOT, os.environ.get('AGROPIPE_A_RELEASE_ARCHIVE', ''))
        except (OSError, ValueError, KeyError, TypeError) as exc:
            raise OwnerTestE2EError('Server A installed release verification failed') from exc
    head = subprocess.run(
        ["git", "rev-parse", "HEAD"],
        cwd=REPOSITORY_ROOT,
        text=True,
        capture_output=True,
        check=True,
    ).stdout.strip()
    if not COMMIT_RE.fullmatch(head):
        raise OwnerTestE2EError("Server A checkout has no exact release identity")
    changed = subprocess.run(
        ["git", "status", "--porcelain", "--untracked-files=no"],
        cwd=REPOSITORY_ROOT,
        text=True,
        capture_output=True,
        check=True,
    ).stdout.splitlines()
    unsafe = [row for row in changed if row[3:] != "geo_cache.json"]
    if unsafe:
        raise OwnerTestE2EError("Server A tracked application source is not release-clean")
    return head


def _generation(config: RouteConfig, stage: StageName) -> GenerationRequirements:
    return GenerationRequirements(
        temperature=None,
        max_output_tokens=config.stage_max_output_tokens(stage),
        timeout_seconds=config.stage_timeout_seconds(stage),
    )


def _request(config: RouteConfig, stage: StageName, case_dir: Path,
             *, created_at: datetime | None = None):
    return build_request(stage, case_dir, generation=_generation(config, stage),
                         created_at=created_at)


def _client(signing: SigningMaterial) -> ServerAClient:
    return ServerAClient(
        signing_key_id=signing.key_id,
        signing_secret=signing.secret,
        b_verification_keys=signing.b_keys,
    )


def _transport(config: RouteConfig) -> HTTPSRemoteTransport:
    return HTTPSRemoteTransport(
        host=config.host,
        port=config.port,
        server_name=config.server_name,
        ca_certificate=config.ca_certificate,
        client_certificate=config.client_certificate,
        client_private_key=config.client_private_key,
        timeouts=NetworkTimeouts(
            connect_seconds=3.0,
            response_seconds=config.response_timeout_seconds,
        ),
        max_delivery_attempts=1,
    )


def _verify_readiness(
    config: RouteConfig,
    readiness: dict[str, Any],
    release: str,
    case_id: str | None = None,
) -> dict[str, Any]:
    from server_boundary.first_case_budget import configured_case, required_case, verify_budget_readiness, pilot_mode, PROTECTED_CASE_ID
    # Authenticated not_ready diagnostics are never global READY. Only the exact
    # immutable case scope may proceed; route/privacy/signed-job checks remain.
    if case_id is not None and readiness.get('status')=='not_ready':
        import closed_beta,client_access
        if closed_beta.enabled() and client_access.is_client_case(_case_dir(case_id)):
            closed_beta.accept_admission(case_id,readiness,release)
            return _verify_route_infrastructure(config,readiness,release,expected_status='not_ready')
        from showcase_runtime import accept_admission
        if accept_admission(case_id,readiness,release):
            return _verify_route_infrastructure(config,readiness,release,expected_status='not_ready')
        scoped=readiness.get('pilot_budget',{}).get('single_case_admission',{})
        if (scoped.get('ready') is not True or scoped.get('case_id')!=case_id
                or scoped.get('release')!=release or scoped.get('reserve_micro')!=12_000_000
                or scoped.get('ceiling_micro')!=15_000_000 or scoped.get('global_micro')!=300_000_000):
            raise OwnerTestE2EError('single-case financial authority is not ready')
        if (readiness.get('infrastructure_ok') is not True
                or readiness.get('pilot_budget',{}).get('deployment_financial_hold')!='token_cost_bound_unverified'
                or readiness.get('pilot_budget',{}).get('ready') is not False
                or config.route.compatibility.job_protocol!='1.3'):
            raise OwnerTestE2EError('single-case infrastructure or HOLD mismatch')
        return _verify_route_infrastructure(config,readiness,release,expected_status='not_ready')
    if (readiness.get('deployment') or {}).get('financial_hold'):
        raise OwnerTestE2EError('deployment financial HOLD prevents new execution')
    budget_case = required_case(case_id, configured_case())
    if budget_case is not None:
        verify_budget_readiness(readiness.get('first_case_budget'), budget_case)
    elif pilot_mode() and case_id is not None and case_id != PROTECTED_CASE_ID:
        if config.route.compatibility.job_protocol != '1.3':
            raise OwnerTestE2EError('pilot route must carry signed case identity')
        pilot_budget = readiness.get('pilot_budget')
        mode = os.environ.get('AGROPIPE_COST_ACCOUNTING_MODE', 'pilot')
        if mode not in {'pilot', 'observe-v1', 'production-v1'}:
            raise OwnerTestE2EError('unknown accounting mode')
        if not isinstance(pilot_budget, dict) or pilot_budget.get('ready') is not True:
            raise OwnerTestE2EError('independent pilot budget is not ready')
        if mode in {'observe-v1', 'production-v1'}:
            if pilot_budget.get('accounting_mode') != mode or pilot_budget.get('unresolved_stages') != 0:
                raise OwnerTestE2EError('A/B accounting mode or unresolved operation mismatch')
        elif (pilot_budget.get('accounting_mode') is not None
                or pilot_budget.get('per_case_micro') != 5_000_000
                or pilot_budget.get('global_micro') != 30_000_000
                or pilot_budget.get('policy_valid') is not True
                or pilot_budget.get('pricing_evidence_ready') is not True):
            raise OwnerTestE2EError('independent pilot budget is not ready')
    return _verify_route_infrastructure(config, readiness, release)


def _verify_route_infrastructure(config, readiness, release, *, expected_status='ready'):
    """Shared route, protocol and timeout validation; not paid admission."""
    if expected_status not in {'ready', 'not_ready', 'DEPLOYABLE_WITH_FINANCIAL_HOLD'}:
        raise OwnerTestE2EError('invalid readiness observation')
    expected = {"status": expected_status, "release": release}
    route_status = readiness.get('routes', {}).get(config.route.route_id)
    if (any(readiness.get(k) != v for k,v in expected.items())
            or route_status != config.route.readiness()
            or config.route.release != release):
        raise OwnerTestE2EError('scoped Server B readiness does not match the authorized route')
    if any(_generation(config,stage) != config.route.for_stage(stage).generation for stage in StageName):
        raise OwnerTestE2EError('authorized route budget differs from A requirements')
    expected['route_id'] = config.route.route_id
    expected['route_sha256'] = config.route.sha256
    limits = {}
    for key in ("provider_timeout_seconds", "execution_timeout_seconds"):
        value = readiness.get(key)
        if (
            isinstance(value, bool)
            or not isinstance(value, (int, float))
            or not math.isfinite(value)
            or value <= 0
        ):
            raise OwnerTestE2EError("scoped Server B readiness does not report timeout limits")
        limits[key] = float(value)
    violations = timeout_chain_violations(
        extraction_timeout=config.extraction_timeout_seconds,
        reasoning_timeout=config.reasoning_timeout_seconds,
        provider_timeout=limits["provider_timeout_seconds"],
        execution_timeout=limits["execution_timeout_seconds"],
        response_timeout=config.response_timeout_seconds,
        job_ttl=config.job_ttl_seconds,
    )
    if violations:
        raise OwnerTestE2EError(
            "owner-test timeout chain is out of order: " + "; ".join(violations)
        )
    return {**expected, **limits}


def _event(case_dir: Path, event: str, **details: Any) -> dict[str, Any]:
    row = {
        "schema": "agro.owner-test-e2e-event/v1.0",
        "event_id": "otevt_" + uuid.uuid4().hex,
        "event": event,
        "occurred_at": _utc_now().isoformat(),
        "details": details,
    }
    atomic_append_text(
        case_dir / TIMELINE_FILENAME,
        json.dumps(row, ensure_ascii=False, sort_keys=True, separators=(",", ":")) + "\n",
    )
    owner_workflow_state.record_event(
        case_dir,
        event_id=row["event_id"],
        event=event,
        occurred_at=row["occurred_at"],
        details=details,
    )
    return row


def _hmac_signature(secret: bytes, payload: dict[str, Any]) -> str:
    return "hmac-sha256:" + hmac.new(secret, canonical_json_bytes(payload), hashlib.sha256).hexdigest()


def _authorization_material(
    *,
    case_dir: Path,
    operator: str,
    request,
    bundle_sha256: str,
    clearance_id: str,
    signing: SigningMaterial,
    release: str,
    authorized_at: datetime,
    expires_at: datetime,
    authorization_mode: str,
    policy_version: str,
    execution_profile: str,
    route: ExecutionRoute | None = None,
    authorized_routes: tuple[ExecutionRoute, ...] = (),
    stage: StageName = StageName.EXTRACTION,
) -> dict[str, Any]:
    import client_access
    client = client_access.is_client_case(case_dir)
    owner_reference = f"max_user_id:{_read_originating_user(case_dir) if client else OWNER_USER_ID}".encode("utf-8")
    return {
        "schema": AUTH_SCHEMA if route else LEGACY_AUTH_SCHEMA,
        **({"route":route.model_dump(mode="json"), "authorized_routes":[r.model_dump(mode="json") for r in authorized_routes]} if route else {}),
        "authorization_id": "otauth_" + uuid.uuid4().hex,
        "purpose": "client-entitlement-processing" if client else "owner-only-test-processing",
        "authorization_mode": authorization_mode,
        "policy_version": policy_version,
        "case_id": case_dir.name,
        "classification": "client" if client else "test",
        "owner_bound": not client,
        "owner_reference_sha256": sha256_bytes(owner_reference),
        "authorized_by": operator,
        "authorized_at": authorized_at.isoformat(),
        "expires_at": expires_at.isoformat(),
        "application_release": release,
        "execution_profile": execution_profile,
        "a_signing_key_id": signing.key_id,
        "stage": stage.value,
        "case_revision": request.case_revision,
        "input_manifest_hash": request.input_manifest_hash,
        "prompt_hash": request.prompt_hash,
        "outbound_bundle_sha256": bundle_sha256,
        "privacy_clearance_id": clearance_id,
    }


def _validate_authorization(
    case_dir: Path,
    record: dict[str, Any],
    signing: SigningMaterial,
    *,
    execution_profile: str,
    now: datetime | None = None,
    allow_expired: bool = False,
    stage: StageName = StageName.EXTRACTION,
) -> dict[str, Any]:
    required = {
        "schema", "authorization_id", "purpose", "authorization_mode",
        "policy_version", "case_id", "classification",
        "owner_bound", "owner_reference_sha256", "authorized_by", "authorized_at",
        "expires_at", "application_release", "execution_profile", "a_signing_key_id",
        "stage", "case_revision", "input_manifest_hash", "prompt_hash",
        "outbound_bundle_sha256", "privacy_clearance_id", "authorization_sha256",
        "signature",
    }
    routed = record.get('schema') == AUTH_SCHEMA
    if routed:
        required.update({'route','authorized_routes'})
    if set(record) != required or record.get("schema") not in {AUTH_SCHEMA,LEGACY_AUTH_SCHEMA}:
        raise OwnerTestE2EError("owner-test authorization schema is invalid")
    material = {key: value for key, value in record.items() if key not in {"authorization_sha256", "signature"}}
    expected_hash = sha256_bytes(canonical_json_bytes(material))
    if record["authorization_sha256"] != expected_hash:
        raise OwnerTestE2EError("owner-test authorization hash is invalid")
    expected_signature = _hmac_signature(signing.secret, {**material, "authorization_sha256": expected_hash})
    if not hmac.compare_digest(record["signature"], expected_signature):
        raise OwnerTestE2EError("owner-test authorization signature is invalid")
    current = now or _utc_now()
    try:
        expires = datetime.fromisoformat(record["expires_at"])
    except (TypeError, ValueError) as exc:
        raise OwnerTestE2EError("owner-test authorization expiry is invalid") from exc
    if expires.tzinfo is None or (current >= expires and not allow_expired):
        raise OwnerTestE2EError("owner-test authorization has expired")
    import client_access
    client = record.get('classification') == 'client'
    if client:
        _assert_client_case(case_dir, record['authorized_by'])
    if (
        record["case_id"] != case_dir.name
        or record["purpose"] != ("client-entitlement-processing" if client else "owner-only-test-processing")
        or record["authorization_mode"] not in ({"client-entitlement-policy"} if client else {"explicit-per-case", "trusted-owner-policy"})
        or not isinstance(record["policy_version"], str)
        or not record["policy_version"].strip()
        or record["classification"] != ("client" if client else "test")
        or record["owner_bound"] is not (not client)
        or record["execution_profile"] != execution_profile
        or record["a_signing_key_id"] != signing.key_id
        or record["stage"] != stage.value
        or record["owner_reference_sha256"]
        != sha256_bytes(f"max_user_id:{_read_originating_user(case_dir) if client else OWNER_USER_ID}".encode("utf-8"))
        or not COMMIT_RE.fullmatch(record["application_release"])
        or not all(
            SHA_RE.fullmatch(record[name])
            for name in (
                "case_revision",
                "input_manifest_hash",
                "prompt_hash",
                "outbound_bundle_sha256",
                "authorization_sha256",
            )
        )
    ):
        raise OwnerTestE2EError("owner-test authorization context does not match")
    if routed:
        route = ExecutionRoute.model_validate(record['route'])
        choices = tuple(ExecutionRoute.model_validate(r) for r in record['authorized_routes'])
        if not 1 <= len(choices) <= 64 or route not in choices or len({r.route_id for r in choices}) != len(choices):
            raise OwnerTestE2EError('authorization route catalog invalid')
        if any(r.release != route.release or not r.enabled for r in choices):
            raise OwnerTestE2EError('authorization route compatibility invalid')
        if route.execution_profile_id != execution_profile or route.release != record['application_release']:
            raise OwnerTestE2EError('authorization route context does not match')
    return record


def _bound_config(config, record):
    if record.get('schema') != AUTH_SCHEMA:
        raise OwnerTestE2EError('legacy authorization is readable but cannot create routed jobs')
    route = ExecutionRoute.model_validate(record['route'])
    if RouteStore(config.route_store_path).route(route.route_id) != route:
        raise OwnerTestE2EError('authorized route projection changed')
    return config


def prepare(case_id: str, operator: str, config_path: Path | str = DEFAULT_CONFIG) -> dict[str, Any]:
    case_dir = _case_dir(case_id)
    from server_boundary.first_case_budget import configured_case
    if (budget_case := configured_case()) is not None:
        from first_case_binding import require_bound_case
        require_bound_case(case_dir, budget_case)
    _assert_trusted_case(case_dir, operator)
    config = load_route_config(config_path)
    signing = load_signing_material(config.hmac_file)
    release = _release_head()
    if release != config.expected_release:
        raise OwnerTestE2EError("Server A release does not match owner-test configuration")
    request = _request(config, StageName.EXTRACTION, case_dir)
    preview = _client(signing).prepare_privacy_preview(request, case_dir)
    store = OutboundBundleStore(case_dir)
    clearance = None
    try:
        clearance = store.load_clearance(preview["bundle_sha256"])
    except BoundaryError:
        pass
    result = {
        "case_id": case_id,
        "case_revision": request.case_revision,
        "input_manifest_hash": request.input_manifest_hash,
        "prompt_hash": request.prompt_hash,
        "bundle_sha256": preview["bundle_sha256"],
        "privacy_policy": preview["policy_version"],
        "media_count": len(preview["media"]),
        "clearance_state": (
            clearance.review_type if clearance is not None else "human-review-required"
        ),
        "release": release,
        "execution_profile": config.execution_profile,
    }
    _event(case_dir, "privacy_bundle_prepared", **result)
    return result


def authorize(
    case_id: str,
    operator: str,
    *,
    expected_case_revision: str,
    expected_bundle_sha256: str,
    config_path: Path | str = DEFAULT_CONFIG,
    validity_hours: int = 24,
    authorization_mode: str = "explicit-per-case",
    policy_version: str = "owner-test-manual/v1.0",
) -> dict[str, Any]:
    case_dir = _case_dir(case_id)
    import client_access
    client_case = client_access.is_client_case(case_dir)
    if client_case != (authorization_mode == 'client-entitlement-policy'):
        raise OwnerTestE2EError('authorization mode does not match client admission')
    if authorization_mode not in {"explicit-per-case", "trusted-owner-policy", "client-entitlement-policy"}:
        raise OwnerTestE2EError("owner-test authorization mode is invalid")
    if (
        authorization_mode == "trusted-owner-policy"
        and not policy_version.startswith("owner-bound-test-auto/")
    ):
        raise OwnerTestE2EError("automatic owner policy version is invalid")
    _assert_trusted_case(case_dir, operator)
    config = load_route_config(config_path)
    signing = load_signing_material(config.hmac_file)
    release = _release_head()
    if release != config.expected_release:
        raise OwnerTestE2EError("Server A release does not match owner-test configuration")
    request = _request(config, StageName.EXTRACTION, case_dir)
    if request.case_revision != expected_case_revision or not SHA_RE.fullmatch(expected_case_revision):
        raise OwnerTestE2EError("explicit authorization case revision is stale or malformed")
    client = _client(signing)
    preview = client.prepare_privacy_preview(request, case_dir)
    if preview["bundle_sha256"] != expected_bundle_sha256 or not SHA_RE.fullmatch(expected_bundle_sha256):
        raise OwnerTestE2EError("explicit authorization bundle hash is stale or malformed")
    bundle_store = OutboundBundleStore(case_dir)
    bundle = bundle_store.load(expected_bundle_sha256)
    clearance = bundle_store.load_clearance(expected_bundle_sha256)
    verify_clearance(bundle, clearance)
    import autonomous
    accepted_client = {'human-reviewed','client-policy-automated'} if autonomous.client(case_dir) else {'human-reviewed'}
    if clearance.review_type not in (accepted_client if client_case else {"human-reviewed", "owner-test-automated"}):
        raise OwnerTestE2EError(
            "extraction bundle lacks accepted owner-test privacy clearance"
        )
    if validity_hours < 1 or validity_hours > 24:
        raise OwnerTestE2EError("authorization validity must be between one and 24 hours")
    authorization_path = case_dir / AUTHORIZATION_FILENAME
    if authorization_path.is_file():
        prior = _load_json(authorization_path)
        config = _bound_config(config, prior)
        existing = _validate_authorization(
            case_dir,
            _load_json(authorization_path),
            signing,
            execution_profile=prior["execution_profile"],
        )
        if any(
            existing.get(key) != value
            for key, value in {
                "authorized_by": operator,
                "application_release": release,
                "case_revision": request.case_revision,
                "input_manifest_hash": request.input_manifest_hash,
                "prompt_hash": request.prompt_hash,
                "outbound_bundle_sha256": expected_bundle_sha256,
                "privacy_clearance_id": clearance.clearance_id,
                "authorization_mode": authorization_mode,
                "policy_version": policy_version,
            }.items()
        ):
            raise OwnerTestE2EError(
                "existing owner-test authorization binds different immutable inputs"
            )
        _event(
            case_dir,
            "openai_test_authorization_reused",
            authorization_id=existing["authorization_id"],
            authorization_sha256=existing["authorization_sha256"],
        )
        return {
            "case_id": case_id,
            "authorization_id": existing["authorization_id"],
            "authorization_sha256": existing["authorization_sha256"],
            "expires_at": existing["expires_at"],
            "case_revision": request.case_revision,
            "bundle_sha256": expected_bundle_sha256,
            "clearance_id": clearance.clearance_id,
            "idempotent": True,
        }
    remote_jobs = case_dir / "remote_jobs"
    if remote_jobs.is_dir() and any(
        path.is_dir() and path.name.startswith("job_")
        for path in remote_jobs.iterdir()
    ):
        raise OwnerTestE2EError(
            "new owner-test authorization is forbidden after provider execution state exists"
        )
    now = _utc_now()
    material = _authorization_material(
        case_dir=case_dir,
        operator=operator,
        request=request,
        bundle_sha256=expected_bundle_sha256,
        clearance_id=clearance.clearance_id,
        signing=signing,
        release=release,
        authorized_at=now,
        expires_at=now + timedelta(hours=validity_hours),
        authorization_mode=authorization_mode,
        policy_version=policy_version,
        execution_profile=config.execution_profile,
        route=config.route,
        authorized_routes=tuple(r for r in RouteStore(config.route_store_path).list()
                                if r.enabled and r.release == release),
    )
    authorization_hash = sha256_bytes(canonical_json_bytes(material))
    record = {
        **material,
        "authorization_sha256": authorization_hash,
        "signature": _hmac_signature(
            signing.secret,
            {**material, "authorization_sha256": authorization_hash},
        ),
    }
    atomic_write_json(
        case_dir / AUTHORIZATION_FILENAME,
        record,
        expected_sha256=None,
    )
    _validate_authorization(
        case_dir, record, signing, execution_profile=config.execution_profile
    )
    _event(
        case_dir,
        "openai_test_authorized",
        authorization_id=record["authorization_id"],
        authorization_sha256=authorization_hash,
        case_revision=request.case_revision,
        bundle_sha256=expected_bundle_sha256,
        clearance_id=clearance.clearance_id,
        operator=operator,
    )
    return {
        "case_id": case_id,
        "authorization_id": record["authorization_id"],
        "authorization_sha256": authorization_hash,
        "expires_at": record["expires_at"],
        "case_revision": request.case_revision,
        "bundle_sha256": expected_bundle_sha256,
        "clearance_id": clearance.clearance_id,
        "idempotent": False,
    }


def _process_with_policy(
    case_id: str,
    operator: str,
    config_path: Path | str = DEFAULT_CONFIG,
    *,
    authorization_mode: str,
    policy_version: str,
) -> dict[str, Any]:
    from server_boundary.first_case_budget import configured_case
    if (budget_case := configured_case()) is not None:
        from first_case_binding import require_bound_case
        require_bound_case(_case_dir(case_id), budget_case)
    client_case = authorization_mode == 'client-entitlement-policy'
    import closed_beta
    if client_case and closed_beta.enabled():closed_beta.eligible(_case_dir(case_id))
    classification = (ensure_client_classification if client_case else ensure_owner_test_classification)(case_id, operator)
    case_dir = _case_dir(case_id)
    if authorization_mode == "trusted-owner-policy":
        record_automatic_owner_classification(
            case_dir,
            policy_version=policy_version,
            classification=classification,
        )
    from voice_transcription import ensure_transcripts

    try:
        voice_manifest = ensure_transcripts(case_dir)
    except Exception as exc:
        _event(case_dir, "workflow_failed", failure_type="voice_transcription",
               failure_category="voice transcription incomplete; EXTRACTION blocked")
        raise OwnerTestE2EError("voice transcription incomplete; EXTRACTION blocked") from exc
    if voice_manifest is not None:
        _event(case_dir, "voice_transcription_completed",
               voice_count=len(voice_manifest["inputs"]), policy=voice_manifest["policy"])
    from pipeline_timing import span
    with span(case_dir, "privacy"):
        prepared = prepare(case_id, operator, config_path)
        config = load_route_config(config_path)
        signing = load_signing_material(config.hmac_file)
        request = _request(config, StageName.EXTRACTION, case_dir)
        import autonomous
        if client_case and autonomous.client(case_dir):
            if os.environ.get('AGROPIPE_COST_ACCOUNTING_MODE')!='production-v1' or os.environ.get('AGROPIPE_V63_RUNTIME')!='1':
                raise OwnerTestE2EError('automatic client requires production financial admission')
            clearance = _client(signing).approve_client_automated_clearance(request,case_dir)
        elif client_case:
            if not client_privacy_ready(case_dir, config_path):
                raise ClientPrivacyRequired('Client media requires human review in Dashboard Privacy')
            clearance = OutboundBundleStore(case_dir).load_clearance(prepared['bundle_sha256'])
        else:
            from showcase_runtime import verify_media
            verify_media(case_dir,OutboundBundleStore(case_dir).load(prepared['bundle_sha256']))
            clearance = _client(signing).approve_owner_test_automated_clearance(
                request, case_dir, actor="owner-test-automated-privacy-gate")
        if clearance.review_type not in {"owner-test-automated", "human-reviewed", "client-policy-automated"}:
            raise OwnerTestE2EError("automatic owner-test privacy clearance was not accepted")
    _event(
        case_dir,
        "privacy_auto_cleared",
        clearance_id=clearance.clearance_id,
        review_type=clearance.review_type,
        bundle_sha256=clearance.bundle_sha256,
    )
    authorization = authorize(
        case_id,
        operator,
        expected_case_revision=prepared["case_revision"],
        expected_bundle_sha256=prepared["bundle_sha256"],
        config_path=config_path,
        authorization_mode=authorization_mode,
        policy_version=policy_version,
    )
    completed = run(case_id, operator, config_path)
    return {
        **completed,
        "classification": classification,
        "privacy_clearance": {
            "clearance_id": clearance.clearance_id,
            "review_type": clearance.review_type,
            "bundle_sha256": clearance.bundle_sha256,
        },
        "authorization": authorization,
    }


def process(
    case_id: str,
    operator: str,
    config_path: Path | str = DEFAULT_CONFIG,
    *,
    authorize_live_openai: bool = False,
) -> dict[str, Any]:
    """Manual break-glass composition retained for explicit operator use."""
    if not authorize_live_openai:
        raise OwnerTestE2EError(
            "process requires explicit --authorize-live-openai for this exact TEST case"
        )
    return _process_with_policy(
        case_id,
        operator,
        config_path,
        authorization_mode="explicit-per-case",
        policy_version="owner-test-manual/v1.0",
    )


def process_automated(
    case_id: str,
    operator: str,
    *,
    policy_version: str,
    config_path: Path | str = DEFAULT_CONFIG,
) -> dict[str, Any]:
    """Authorize one new owner-bound TEST case under the deployed product policy."""
    if not policy_version.startswith("owner-bound-test-auto/"):
        raise OwnerTestE2EError("automatic owner policy version is invalid")
    import client_access
    return _process_with_policy(
        case_id,
        operator,
        config_path,
        authorization_mode="client-entitlement-policy" if client_access.is_client_case(_case_dir(case_id)) else "trusted-owner-policy",
        policy_version=policy_version,
    )


def _load_authorization(
    case_dir: Path, signing: SigningMaterial, execution_profile: str
) -> dict[str, Any]:
    return _validate_authorization(
        case_dir,
        _load_json(case_dir / AUTHORIZATION_FILENAME),
        signing,
        execution_profile=execution_profile,
    )


def _bind_job(case_dir: Path, authorization: dict[str, Any], job, signing: SigningMaterial) -> dict[str, Any]:
    if authorization.get('schema') == AUTH_SCHEMA:
        allowed = tuple(ExecutionRoute.model_validate(r) for r in authorization['authorized_routes'])
        if getattr(job,'route',None) is None or not any(job.route == r.binding(job.stage) for r in allowed):
            raise OwnerTestE2EError('job route is not authorized')
    material = {
        "schema": ROUTE_BINDING_SCHEMA,
        **({'route':job.route.model_dump(mode='json')} if getattr(job,'route',None) else {}),
        "authorization_id": authorization["authorization_id"],
        "authorization_sha256": authorization["authorization_sha256"],
        "job_id": job.job_id,
        "stage": job.stage.value,
        "case_revision": job.outbound_bundle.source_revision_hash,
        "request_checksum": job.request_checksum,
        "bundle_sha256": job.outbound_bundle.bundle_sha256,
        "a_signing_key_id": signing.key_id,
        "bound_at": _utc_now().isoformat(),
    }
    path = AJobStore(case_dir).job_dir(job.job_id) / "owner_test_route_binding.json"
    if path.is_file():
        existing = _load_json(path)
        signature = existing.get("signature")
        binding_hash = existing.get("binding_sha256")
        existing_material = {
            key: value
            for key, value in existing.items()
            if key not in {"binding_sha256", "signature"}
        }
        expected_stable = {
            key: value for key, value in material.items() if key != "bound_at"
        }
        actual_stable = {
            key: value for key, value in existing_material.items() if key != "bound_at"
        }
        if (
            actual_stable != expected_stable
            or binding_hash != sha256_bytes(canonical_json_bytes(existing_material))
            or not isinstance(signature, str)
            or not hmac.compare_digest(
                signature,
                _hmac_signature(
                    signing.secret,
                    {**existing_material, "binding_sha256": binding_hash},
                ),
            )
        ):
            raise OwnerTestE2EError("existing owner-test route binding is invalid")
        return existing
    binding_hash = sha256_bytes(canonical_json_bytes(material))
    record = {
        **material,
        "binding_sha256": binding_hash,
        "signature": _hmac_signature(
            signing.secret,
            {**material, "binding_sha256": binding_hash},
        ),
    }
    atomic_write_json(path, record, expected_sha256=None)
    return record


def _run_command(case_dir: Path, event: str, arguments: list[str]) -> None:
    started = time.monotonic()
    from pipeline_timing import record, now
    timing_stage = {"agronomic_assessment_built": "assessment", "publication_rendered": "pdf_render"}.get(event)
    timing_start = now()
    if timing_stage: record(case_dir, timing_stage, "RUNNING", started_at=timing_start)
    completed = subprocess.run(
        [sys.executable, *arguments],
        cwd=REPOSITORY_ROOT,
        text=True,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
    )
    duration_ms = round((time.monotonic() - started) * 1000, 3)
    if timing_stage:
        record(case_dir, timing_stage, "SUCCEEDED" if completed.returncode == 0 else "FAILED",
               started_at=timing_start, ended_at=now(), category="processing_failed" if completed.returncode else None)
    if completed.returncode != 0:
        if (case_dir / 'reasoning_review').is_dir():
            from server_boundary.reasoning_review import MARKER
            from state_atomicity import atomic_write_json
            marker=case_dir / MARKER
            if not marker.exists():atomic_write_json(marker,{'schema':'agro.reasoning-manual-review/v1','reason':event+'_failed','paid_retry':False},expected_sha256=None)
        raise OwnerTestE2EError(
            f"{event} failed with exit code {completed.returncode}"
        )
    _event(case_dir, event, duration_ms=duration_ms)


def _remote_stage(
    *,
    config: RouteConfig,
    case_dir: Path,
    stage: StageName,
    authorization: dict[str, Any],
    client: ServerAClient,
    signing: SigningMaterial,
    transport: HTTPSRemoteTransport,
    privacy_clearance_id: str | None,
    expected_job_id: str | None = None,
    request_created_at: datetime | None = None,
    budget_case_id: str | None = None,
    recovery_identity_sha256: str | None = None,
) -> dict[str, Any]:
    request = _request(config, stage, case_dir, created_at=request_created_at)
    from server_boundary.first_case_budget import configured_case, required_case, BudgetStop, pilot_mode
    configured = configured_case()
    if budget_case_id is not None and configured not in (None, budget_case_id):
        raise BudgetStop('explicit case budget differs from runtime configuration')
    budget_case = required_case(case_dir.name,
                                budget_case_id if budget_case_id is not None else configured)
    if budget_case is not None:
        from first_case_binding import require_bound_case
        require_bound_case(case_dir, budget_case)
    if isinstance(client, ServerAClient):
        client.route_store = RouteStore(config.route_store_path)
        client.authorized_routes = tuple(ExecutionRoute.model_validate(r) for r in authorization["authorized_routes"])
        if request.generation != config.route.for_stage(stage).generation:
            raise OwnerTestE2EError('request budget differs from authorized route')
    job = client.create_job(
        request,
        case_dir,
        privacy_clearance_id=privacy_clearance_id,
        ttl_seconds=config.job_ttl_seconds,
        **({'budget_case_id': budget_case} if budget_case is not None else {}),
        **({'pilot_case_id': case_dir.name} if budget_case is None and pilot_mode() else {}),
        **({'recovery_identity_sha256': recovery_identity_sha256}
           if recovery_identity_sha256 is not None else {}),
    )
    if expected_job_id is not None and job.job_id != expected_job_id:
        raise OwnerTestE2EError('continuation job identity differs from signed recovery decision')
    binding = _bind_job(case_dir, authorization, job, signing)
    _event(
        case_dir,
        f"{stage.value}_job_created",
        job_id=job.job_id,
        request_checksum=job.request_checksum,
        case_revision=request.case_revision,
        bundle_sha256=job.outbound_bundle.bundle_sha256,
        clearance_id=job.privacy_clearance.clearance_id,
        route_binding_sha256=binding["binding_sha256"],
    )
    started = time.monotonic()
    durable_status = AJobStore(case_dir).status(job.job_id)
    if expected_job_id is not None and durable_status not in {
        RemoteJobStatus.CREATED, RemoteJobStatus.SUCCEEDED,
    }:
        raise OwnerTestE2EError(
            'continuation extraction has a prior dispatch or ambiguous outcome; stop without resend')
    import autonomous
    if autonomous.client(case_dir) and durable_status == RemoteJobStatus.CREATED:
        from server_boundary.errors import CapacityError
        try:status=transport.health_status('ready')
        except CapacityError:status=transport.admission_status()
        autonomous.remember_financial(status)
        _verify_readiness(config,status,config.expected_release,case_dir.name)
    if durable_status.value == "unknown_ambiguous" or (autonomous.client(case_dir) and durable_status.value in {'sent','accepted_by_b','running'}):
        _event(case_dir, f"{stage.value}_reconciliation_started", job_id=job.job_id)
        output = client.reconcile_remote(job, case_dir, transport)
    else:
        output = client.run_remote(job, case_dir, transport)
    duration_ms = round((time.monotonic() - started) * 1000, 3)
    accepted = AJobStore(case_dir).accepted_result(job.job_id)
    if accepted is not None and stage == StageName.REASONING and accepted.error_category == 'semantic_validation':
        from server_boundary.reasoning_review import apply
        output, proof = apply(client, job, case_dir, transport)
        _event(case_dir, 'reasoning_locally_repaired', **proof)
        return {'job_id': job.job_id, 'output': output.name, **proof}
    if output is None or accepted is None or accepted.status.value != "succeeded":
        category = accepted.error_category if accepted is not None else "no_accepted_result"
        if accepted is not None:
            usage = (
                accepted.provenance.usage.model_dump(mode="json")
                if accepted.provenance.usage
                else None
            )
            _event(
                case_dir,
                f"{stage.value}_failed",
                job_id=job.job_id,
                request_checksum=job.request_checksum,
                result_checksum=accepted.result_checksum,
                provider=accepted.provenance.provider,
                model=accepted.provenance.model,
                provider_request_id=accepted.provenance.provider_request_id,
                prompt_hash=accepted.provenance.prompt_hash,
                usage=usage,
                attempt_number=accepted.provenance.attempt_number,
                failure_category=category,
                validation=accepted.validation.model_dump(mode="json"),
                privacy_failure=(
                    accepted.privacy_failure.model_dump(mode="json", by_alias=True)
                    if accepted.privacy_failure is not None
                    else None
                ),
            )
        raise OwnerTestE2EError(f"{stage.value} remote execution failed: {category}")
    usage = accepted.provenance.usage.model_dump(mode="json") if accepted.provenance.usage else None
    details = {
        "job_id": job.job_id,
        "request_checksum": job.request_checksum,
        "result_checksum": accepted.result_checksum,
        "provider": accepted.provenance.provider,
        "model": accepted.provenance.model,
        "provider_request_id": accepted.provenance.provider_request_id,
        "prompt_hash": accepted.provenance.prompt_hash,
        "b_input_manifest_hash": accepted.provenance.b_input_manifest_hash,
        "usage": usage,
        "duration_ms": duration_ms,
        "output": output.name,
        "output_sha256": accepted.output_sha256,
        # Размер видимого ответа модели: байты канонического JSON принятого
        # вывода, без отступов файла. Вместе с usage.output_tokens даёт долю
        # скрытого рассуждения в токенах вывода (TAILS.md, находка 7).
        "output_bytes": len(canonical_json_bytes(accepted.validated_structured_output)),
        "attempt_number": accepted.provenance.attempt_number,
        "validation": accepted.validation.model_dump(mode="json"),
    }
    # Грубая эвристика имён в ответе модели не отказ, а след в timeline: где,
    # каким правилом, sha256 и длина – без самого текста.
    warnings = result_privacy_warnings(stage, accepted.validated_structured_output)
    if warnings:
        _event(
            case_dir,
            f"{stage.value}_privacy_warning",
            job_id=job.job_id,
            result_checksum=accepted.result_checksum,
            findings=[finding.model_dump(mode="json") for finding in warnings],
        )
    _event(case_dir, f"{stage.value}_succeeded", **details)
    return details


def run(case_id: str, operator: str, config_path: Path | str = DEFAULT_CONFIG,
        *, continuation: dict[str, Any] | None = None,
        pre_dispatch_reauthorization: dict[str, Any] | None = None) -> dict[str, Any]:
    case_dir = _case_dir(case_id)
    from server_boundary.first_case_budget import configured_case
    if (budget_case := configured_case()) is not None:
        from first_case_binding import require_bound_case
        require_bound_case(case_dir, budget_case)
    _assert_trusted_case(case_dir, operator)
    config = load_route_config(config_path)
    signing = load_signing_material(config.hmac_file)
    release = _release_head()
    if release != config.expected_release:
        raise OwnerTestE2EError("Server A release does not match owner-test configuration")
    if pre_dispatch_reauthorization is not None:
        if continuation is not None:
            raise OwnerTestE2EError("multiple continuation modes forbidden")
        from pre_dispatch_reauthorization import validate_execution
        prior = validate_execution(case_dir, config, signing, pre_dispatch_reauthorization)
    else:
        prior = (_load_json(case_dir / AUTHORIZATION_FILENAME) if continuation is None
                 else continuation['new_authorization'])
    config = _bound_config(config, prior)
    authorization = (_validate_authorization(case_dir, prior, signing,
                         execution_profile=prior["execution_profile"])
                     if pre_dispatch_reauthorization is not None else
                     _load_authorization(case_dir, signing, prior["execution_profile"])
                     if continuation is None else _validate_authorization(
                         case_dir, prior, signing,
                         execution_profile=prior['execution_profile']))
    if authorization["authorized_by"] != operator or authorization["application_release"] != release:
        raise OwnerTestE2EError("authorization operator or application release changed")
    if continuation is not None:
        from first_case_continuation import _verify_record
        _verify_record(case_dir, continuation, signing, config, allow_running=True)
    extraction_created_at = (datetime.fromisoformat(continuation['request_created_at'])
                             if continuation is not None else None)
    extraction_request = _request(config, StageName.EXTRACTION, case_dir,
                                  created_at=extraction_created_at)
    if (
        extraction_request.case_revision != authorization["case_revision"]
        or extraction_request.input_manifest_hash != authorization["input_manifest_hash"]
        or extraction_request.prompt_hash != authorization["prompt_hash"]
    ):
        raise OwnerTestE2EError("case changed after explicit OpenAI TEST authorization")
    bundle_store = OutboundBundleStore(case_dir)
    bundle = bundle_store.load(authorization["outbound_bundle_sha256"])
    clearance = bundle_store.load_clearance(authorization["outbound_bundle_sha256"])
    verify_clearance(bundle, clearance)
    if clearance.clearance_id != authorization["privacy_clearance_id"]:
        raise OwnerTestE2EError("privacy clearance changed after authorization")
    for forbidden in ("APPROVED", "SEND_REQUESTED", "SENDING", "SENT", "STUCK"):
        if (case_dir / forbidden).exists():
            raise OwnerTestE2EError(
                f"owner-test processing refuses pre-existing delivery state {forbidden}"
            )

    publication = case_state.load_publication(case_dir, verify_files=True)
    if publication is not None:
        _event(
            case_dir,
            "workflow_recovered_complete",
            publication_revision=publication["revision"],
        )
        return {
            "case_id": case_id,
            "release": release,
            "authorization_id": authorization["authorization_id"],
            "extraction": {"state": "durable"},
            "reasoning": {"state": "durable"},
            "publication": publication,
            "next_state": "manual-dashboard-review",
            "recovered": True,
        }

    transport = _transport(config)
    from server_boundary.network_client import CapacityError
    try:
        readiness = transport.health_status("ready")
    except CapacityError:
        readiness = transport.admission_status()
    import autonomous
    if autonomous.client(case_dir):
        autonomous.remember_financial(readiness)
    expected = (_verify_route_infrastructure(config,readiness,release,expected_status=readiness.get('status'))
        if autonomous.client(case_dir) and autonomous.recovery_needed(case_dir)
        else _verify_readiness(config, readiness, release, case_id))
    if continuation is not None:
        from first_case_continuation import verify_recovery_readiness
        verify_recovery_readiness(continuation, readiness)
        owner_workflow_state.authorize_continuation(
            case_dir,
            old_job_id=continuation['old_job_id'],
            new_job_id=continuation['new_job_id'],
            authorization_sha256=authorization['authorization_sha256'],
            decision_sha256=continuation['decision_sha256'],
        )

    _event(
        case_dir,
        "workflow_started",
        release=release,
        authorization_id=authorization["authorization_id"],
        authorization_sha256=authorization["authorization_sha256"],
        operator=operator,
    )
    _event(case_dir, "server_b_ready", **expected)
    if mark_analysis_started(case_dir):
        _event(case_dir, "analysis_started")

    client = _client(signing)
    client.route_store = RouteStore(config.route_store_path)
    client.authorized_routes = tuple(ExecutionRoute.model_validate(r) for r in authorization["authorized_routes"])
    try:
        extraction = _remote_stage(
            config=config,
            case_dir=case_dir,
            stage=StageName.EXTRACTION,
            authorization=authorization,
            client=client,
            signing=signing,
            transport=transport,
            privacy_clearance_id=clearance.clearance_id,
            expected_job_id=(continuation['new_job_id'] if continuation is not None else None),
            request_created_at=extraction_created_at,
        )
        _run_command(case_dir, "geo_completed", ["geo.py", str(case_dir)])
        # Несколько названных регионов – базовые значения справочника без
        # выбора, и событие с кандидатами (решение владельца 25.09, пункт 6).
        # Ни одного региона событием не считается: это отсутствие данных, а не
        # неоднозначность.
        _region_trouble = region_ambiguity_details(
            json.loads((case_dir / "geo.json").read_text(encoding="utf-8")))
        if _region_trouble is not None:
            _event(case_dir, "region_ambiguous", **_region_trouble)

        from weather import _auto_params

        if _auto_params(case_dir) is None:
            _event(case_dir, "weather_not_applicable", reason="coordinates_or_dates_unavailable")
        else:
            _run_command(case_dir, "weather_completed", ["weather.py", str(case_dir)])
        _run_command(
            case_dir,
            "cropcalc_completed",
            [
                "CROPCALC.py",
                str(case_dir / "extraction.json"),
                str(case_dir / "cropcalc.json"),
                str(case_dir / "weather.json"),
                str(case_dir / "geo.json"),
            ],
        )
        # Промах поиска позиции в таблице сортов – событие в timeline A
        # (решение владельца 24.09): нужны числа, а не догадки, сколько раз
        # имя из извлечения не нашлось, по какой культуре и сколько было
        # совпадений. Считается тем же поиском, что использовал CROPCALC, –
        # второго источника истины не заводим.
        _extraction = json.loads(
            (case_dir / "extraction.json").read_text(encoding="utf-8"))
        _crop = (_extraction.get("identification", {}).get("crop") or {}).get("value")
        _cultivar_miss = cultivar_miss_details(_extraction, load_cultivars(_crop))
        if _cultivar_miss is not None:
            _event(case_dir, "cultivar_not_matched", **_cultivar_miss)

        _run_command(
            case_dir,
            "score_completed",
            [
                "reasoning/SCORE.py",
                str(case_dir / "extraction.json"),
                str(case_dir / "score.json"),
            ],
        )
        # Пакет 0, пункт 3: культура без справочника оставляет след в timeline,
        # а не проходит молча. Признак уже посчитан SCORE.py, здесь он только
        # читается – второго источника истины не заводим.
        if json.loads((case_dir / "score.json").read_text(encoding="utf-8")).get(
            "refbook_attached"
        ) is False:
            _event(case_dir, "refbook_not_attached", reason="no_refbook_for_crop")
        reasoning = _remote_stage(
            config=config,
            case_dir=case_dir,
            stage=StageName.REASONING,
            authorization=authorization,
            client=client,
            signing=signing,
            transport=transport,
            privacy_clearance_id=None,
        )
        _run_command(case_dir, "agronomic_assessment_built", ["agronomy/assess.py", str(case_dir)])
        _run_command(case_dir, "case_built", ["build_case.py", str(case_dir)])
        import client_access
        if client_access.is_client_case(case_dir):
            from agronomy.pipeline import read_for_render
            if read_for_render(case_dir) is None:
                raise OwnerTestE2EError('client publication requires verified V3 assessment')
        _run_command(
            case_dir,
            "publication_rendered",
            ["template/render.py", str(case_dir / "case.json")],
        )
        publication = case_state.load_publication(case_dir, verify_files=True)
        if publication is None:
            raise OwnerTestE2EError("publication manifest was not committed")
        _event(
            case_dir,
            "publication_committed",
            revision=publication["revision"],
            case_sha256=publication["case_sha256"],
            artifacts=publication["artifacts"],
            committed_at=publication["committed_at"],
        )
        _event(case_dir, "workflow_completed", publication_revision=publication["revision"])
        return {
            "case_id": case_id,
            "release": release,
            "authorization_id": authorization["authorization_id"],
            "extraction": extraction,
            "reasoning": reasoning,
            "publication": publication,
            "next_state": "manual-dashboard-review",
        }
    except Exception as exc:
        _event(
            case_dir,
            "workflow_failed",
            failure_type=type(exc).__name__,
            failure_category=str(exc)[:240],
        )
        raise


def status(case_id: str) -> dict[str, Any]:
    case_dir = _case_dir(case_id)
    rows = []
    timeline = case_dir / TIMELINE_FILENAME
    if timeline.is_file():
        for line in timeline.read_text(encoding="utf-8").splitlines():
            value = json.loads(line)
            if not isinstance(value, dict):
                raise OwnerTestE2EError("owner-test timeline is corrupt")
            rows.append(value)
    publication = case_state.load_publication(case_dir, verify_files=True)
    return {
        "case_id": case_id,
        "events": rows,
        "publication": publication,
        "approval": (case_dir / "APPROVED").is_file(),
        "send_requested": (case_dir / "SEND_REQUESTED").is_file(),
        "sending": (case_dir / "SENDING").is_file(),
        "sent": (case_dir / "SENT").is_file(),
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Run one trusted physical owner-only E2E case")
    parser.add_argument(
        "action", choices=("prepare", "authorize", "run", "process", "status")
    )
    parser.add_argument("case_id")
    parser.add_argument("--operator")
    parser.add_argument("--config", default=str(DEFAULT_CONFIG))
    parser.add_argument("--expected-case-revision")
    parser.add_argument("--expected-bundle-sha")
    parser.add_argument("--authorize-live-openai", action="store_true")
    args = parser.parse_args(argv)
    try:
        if args.action == "status":
            result = status(args.case_id)
        elif not args.operator:
            raise OwnerTestE2EError("trusted operator is required")
        elif args.action == "prepare":
            result = prepare(args.case_id, args.operator, args.config)
        elif args.action == "authorize":
            if not args.expected_case_revision or not args.expected_bundle_sha:
                raise OwnerTestE2EError("authorize requires exact revision and bundle hash")
            result = authorize(
                args.case_id,
                args.operator,
                expected_case_revision=args.expected_case_revision,
                expected_bundle_sha256=args.expected_bundle_sha,
                config_path=args.config,
            )
        elif args.action == "run":
            result = run(args.case_id, args.operator, args.config)
        else:
            result = process(
                args.case_id,
                args.operator,
                args.config,
                authorize_live_openai=args.authorize_live_openai,
            )
    except Exception as exc:
        print(f"owner-test E2E blocked: {type(exc).__name__}: {exc}", file=sys.stderr)
        return 1
    print(json.dumps(result, ensure_ascii=False, indent=2, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
