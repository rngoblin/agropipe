"""Explicit reasoning-only continuation of the accepted first-case extraction.

Preparation signs one immutable decision. Execution is separate and is never
reachable from the automatic owner workflow. A created job is never replayed:
after a crash or ambiguous response an operator must reconcile it separately.
"""
from __future__ import annotations

import argparse
from datetime import datetime, timedelta, timezone
import hashlib
import hmac
import json
import os
from pathlib import Path
import stat

from artifact_contracts import load_extraction, load_cropcalc, load_score
from first_case_binding import require_bound_case
from first_case_continuation import FILENAME as EXTRACTION_DECISION_FILE, FAILED_JOB
from first_case_treatments import TreatmentProjectionStop, project as project_treatments
from llm_execution.contracts import StageName
from server_boundary.bundle import OutboundBundleStore, verify_clearance
from server_boundary.contracts import RemoteJobStatus
from server_boundary.first_case_budget import PROTECTED_CASE_ID, case_correlation
from server_boundary.first_case_recovery import _verify_authorization as verify_b_recovery
from server_boundary.routes import RouteStore
from server_boundary.security import canonical_json_bytes, verify_result_integrity
from server_boundary.server_a import ServerAClient
from server_boundary.store import AJobStore
from state_atomicity import atomic_write_bytes, atomic_write_json, bounded_file_lock, sha256_file

import owner_test_e2e as e2e
import owner_workflow_state


SCHEMA = "agro.first-case-reasoning-continuation/v1.0"
FILENAME = "first_case_reasoning_continuation.json"
ACTUAL_CASE = "2026-10-20_001"
ACCEPTED_EXTRACTION_JOB = "job_b1632679fe2380ea17308dc9e269c4d2"
ACCEPTED_EXTRACTION_CHECKSUM = (
    "sha256:c5c239aac5b600182b3dce15ed45a003a5363ce34ae15aea8636d3b802e42742"
)


class ReasoningStop(RuntimeError):
    pass


def _sha(value):
    return "sha256:" + hashlib.sha256(canonical_json_bytes(value)).hexdigest()


def _signature(value, secret):
    return e2e._hmac_signature(secret, value)


def _case(case_id, operator):
    if case_id != ACTUAL_CASE:
        raise ReasoningStop("only the bound first case is eligible")
    import owner_workflow
    if owner_workflow.load_policy().enabled:
        raise ReasoningStop("automatic owner workflow must remain paused")
    case_dir = e2e._case_dir(case_id)
    e2e._assert_trusted_case(case_dir, operator)
    require_bound_case(case_dir, PROTECTED_CASE_ID)
    return case_dir


def _verify_published_extraction(store, accepted, extraction_path):
    """Verify A's published media projection against durable accepted evidence."""
    mapping = store.load_mapping(ACCEPTED_EXTRACTION_JOB)
    binding = store.authoritative_output_binding(ACCEPTED_EXTRACTION_JOB)
    if (mapping.stage != StageName.EXTRACTION or binding is None
            or binding.job_id != ACCEPTED_EXTRACTION_JOB
            or binding.result_checksum != accepted.result_checksum
            or binding.canonical_output_sha256 != accepted.output_sha256
            or binding.media_binding_sha256 != mapping.media_binding_sha256):
        raise ReasoningStop("accepted extraction media/output binding changed")
    ServerAClient._verify_result_request_binding(store, mapping, accepted)
    if not extraction_path.is_file() or extraction_path.is_symlink():
        raise ReasoningStop("published extraction missing")
    published = load_extraction(extraction_path)
    authoritative = ServerAClient._authoritative_output(
        mapping, accepted.validated_structured_output,
    )
    if (published != authoritative
            or binding.authoritative_output_sha256 != _sha(published)):
        raise ReasoningStop("published extraction differs from accepted result")


def _accepted(case_dir, signing, *, allow_running=False,
              allowed_reasoning_job_id=None):
    """Prove old failure, signed extraction recovery and exact accepted output."""
    state = owner_workflow_state.load(case_dir)
    if (state is None or state.get("status") not in
            ({"BLOCKED", "RUNNING"} if allow_running else {"BLOCKED"})
            or state.get("ambiguity") is True or state.get("publication") is not None
            or (state.get("continuation") or {}).get("old_job_id") != FAILED_JOB
            or (state.get("continuation") or {}).get("new_job_id") != ACCEPTED_EXTRACTION_JOB
            or (state.get("provider_jobs") or {}).get("extraction") != ACCEPTED_EXTRACTION_JOB
            or (state.get("provider_jobs") or {}).get("reasoning")
            != allowed_reasoning_job_id):
        raise ReasoningStop("case is not blocked after the exact accepted extraction")
    parent_path = case_dir / EXTRACTION_DECISION_FILE
    if not parent_path.is_file() or parent_path.is_symlink():
        raise ReasoningStop("signed extraction continuation missing")
    parent = e2e._load_json(parent_path)
    parent_material = {k: v for k, v in parent.items() if k != "signature"}
    if (parent.get("new_job_id") != ACCEPTED_EXTRACTION_JOB
            or parent.get("old_job_id") != FAILED_JOB
            or parent.get("case_id") != ACTUAL_CASE
            or parent.get("authorized_case_id") != PROTECTED_CASE_ID
            or parent.get("correlation_id") != case_correlation(PROTECTED_CASE_ID)
            or not hmac.compare_digest(str(parent.get("signature")),
                                       _signature(parent_material, signing.secret))):
        raise ReasoningStop("extraction continuation signature or identity changed")
    prior = parent["new_authorization"]
    e2e._validate_authorization(
        case_dir, prior, signing, execution_profile=prior["execution_profile"],
        allow_expired=True,
    )
    decision, decision_hash = verify_b_recovery(
        parent["budget_decision"], {signing.key_id: signing.secret},
    )
    if (decision_hash != parent["decision_sha256"]
            or decision["new_job_id"] != ACCEPTED_EXTRACTION_JOB
            or decision["failed_job_id"] != FAILED_JOB
            or decision["correlation_id"] != case_correlation(PROTECTED_CASE_ID)
            or decision["a_authorization_sha256"] != prior["authorization_sha256"]):
        raise ReasoningStop("signed A/B extraction recovery identity changed")
    store = AJobStore(case_dir)
    if (store.status(FAILED_JOB) != RemoteJobStatus.FAILED
            or store.status(ACCEPTED_EXTRACTION_JOB) != RemoteJobStatus.SUCCEEDED):
        raise ReasoningStop("extraction job history is not terminal and accepted")
    accepted = store.accepted_result(ACCEPTED_EXTRACTION_JOB)
    if (accepted is None or accepted.status != RemoteJobStatus.SUCCEEDED
            or accepted.result_checksum != ACCEPTED_EXTRACTION_CHECKSUM
            or accepted.job_id != ACCEPTED_EXTRACTION_JOB
            or accepted.validated_structured_output is None):
        raise ReasoningStop("accepted extraction checksum or evidence changed")
    verify_result_integrity(accepted)
    extraction_path = case_dir / "extraction.json"
    _verify_published_extraction(store, accepted, extraction_path)
    for name, load in (("score.json", load_score), ("cropcalc.json", load_cropcalc)):
        path = case_dir / name
        if not path.is_file() or path.is_symlink():
            raise ReasoningStop("deterministic reasoning input missing")
        load(path)
    if not (case_dir / "intake.md").is_file():
        raise ReasoningStop("original intake history missing")
    if (case_dir / "reasoning.json").exists():
        raise ReasoningStop("reasoning output already exists")
    return accepted, parent, sha256_file(parent_path)


def _config(config_path, route_id=None, route_sha256=None):
    if (route_id is None) != (route_sha256 is None):
        raise ReasoningStop("explicit inactive route needs reviewed digest")
    config = e2e.load_route_config(config_path, route_id=route_id)
    if (e2e._release_head() != config.expected_release
            or config.route.release != config.expected_release
            or not config.route.enabled
            or (route_id is not None and (
                config.route.route_id != route_id or config.route.sha256 != route_sha256))
            or any(e2e._generation(config, stage) != config.route.for_stage(stage).generation
                   for stage in StageName)):
        raise ReasoningStop("reasoning route differs from reviewed release")
    return config


def _treatment_artifact(case_dir, *, create=False):
    source = case_dir / "intake.md"
    target = case_dir / "treatment_history.md"
    if source.is_symlink() or not source.is_file() or target.is_symlink():
        raise ReasoningStop("treatment source or projection is unsafe")
    try:
        content, source_sha = project_treatments(source.read_bytes(), case_dir.name)
    except TreatmentProjectionStop as exc:
        raise ReasoningStop("owner treatment provenance cannot be verified") from exc
    if not target.exists():
        if not create:
            raise ReasoningStop("protected treatment projection missing")
        atomic_write_bytes(target, content, expected_sha256=None, mode=0o600)
    if (not target.is_file() or stat.S_IMODE(target.stat().st_mode) != 0o600
            or target.stat().st_uid != os.getuid() or target.read_bytes() != content):
        raise ReasoningStop("treatment projection differs from owner source")
    return source_sha, "sha256:" + sha256_file(target)


def _verify(case_dir, record, signing, config, *, allow_running=False):
    required = {
        "schema", "case_id", "authorized_case_id", "correlation_id",
        "parent_decision_file_sha256", "accepted_extraction_job_id",
        "accepted_extraction_checksum", "reasoning_job_id", "request_created_at",
        "source_intake_sha256", "treatment_projection_sha256",
        "reasoning_authorization", "owner_approval_sha256", "decision_sha256", "signature",
    }
    if not isinstance(record, dict) or set(record) != required or record["schema"] != SCHEMA:
        raise ReasoningStop("reasoning continuation record invalid")
    material = {k: v for k, v in record.items() if k != "signature"}
    if (not hmac.compare_digest(str(record["signature"]), _signature(material, signing.secret))
            or record["decision_sha256"] != _sha({
                k: v for k, v in material.items() if k != "decision_sha256"
            })
            or record["case_id"] != ACTUAL_CASE
            or record["authorized_case_id"] != PROTECTED_CASE_ID
            or record["correlation_id"] != case_correlation(PROTECTED_CASE_ID)
            or record["accepted_extraction_job_id"] != ACCEPTED_EXTRACTION_JOB
            or record["accepted_extraction_checksum"] != ACCEPTED_EXTRACTION_CHECKSUM
            or not e2e.SHA_RE.fullmatch(str(record["owner_approval_sha256"]))):
        raise ReasoningStop("reasoning decision signature or identity differs")
    accepted, parent, parent_sha = _accepted(case_dir, signing, allow_running=allow_running)
    if parent_sha != record["parent_decision_file_sha256"]:
        raise ReasoningStop("prior signed continuation changed")
    source_sha, projection_sha = _treatment_artifact(case_dir)
    if (record["source_intake_sha256"] != source_sha
            or record["treatment_projection_sha256"] != projection_sha):
        raise ReasoningStop("owner treatment provenance changed")
    auth = e2e._validate_authorization(
        case_dir, record["reasoning_authorization"], signing,
        execution_profile=config.execution_profile, stage=StageName.REASONING,
    )
    if (auth["application_release"] != config.expected_release
            or auth["authorized_by"] == ""
            or auth["route"] != config.route.model_dump(mode="json")
            or auth["policy_version"] != "first-case-reasoning/v1.0"):
        raise ReasoningStop("signed reasoning authorization route changed")
    try:
        created_at = datetime.fromisoformat(record["request_created_at"])
    except (TypeError, ValueError) as exc:
        raise ReasoningStop("reasoning request timestamp invalid") from exc
    if created_at.tzinfo is None:
        raise ReasoningStop("reasoning request timestamp lacks timezone")
    request = e2e._request(config, StageName.REASONING, case_dir, created_at=created_at)
    if (request.case_revision != auth["case_revision"]
            or request.input_manifest_hash != auth["input_manifest_hash"]
            or request.prompt_hash != auth["prompt_hash"]):
        raise ReasoningStop("reasoning request differs from signed input")
    bundle = OutboundBundleStore(case_dir).load(auth["outbound_bundle_sha256"])
    clearance = OutboundBundleStore(case_dir).load_clearance(auth["outbound_bundle_sha256"])
    verify_clearance(bundle, clearance)
    client = e2e._client(signing)
    if (clearance.clearance_id != auth["privacy_clearance_id"]
            or client.preview_job_id(request, case_dir, auth["outbound_bundle_sha256"])
            != record["reasoning_job_id"]
            or record["reasoning_job_id"] in {FAILED_JOB, ACCEPTED_EXTRACTION_JOB}):
        raise ReasoningStop("reasoning job or privacy clearance differs")
    if not allow_running and AJobStore(case_dir).job_dir(record["reasoning_job_id"]).exists():
        raise ReasoningStop("reasoning job already exists")
    return request, auth, clearance, parent


def _budget_identity(case_dir, record):
    """The signed decision and durable binding, never the caller shell, own this ID."""
    from server_boundary.first_case_budget import configured_case
    if (record["authorized_case_id"] != PROTECTED_CASE_ID
            or record["correlation_id"] != case_correlation(PROTECTED_CASE_ID)):
        raise ReasoningStop("signed reasoning budget identity differs")
    require_bound_case(case_dir, PROTECTED_CASE_ID)
    configured = configured_case()
    if configured not in (None, PROTECTED_CASE_ID):
        raise ReasoningStop("runtime case budget differs from signed binding")
    return PROTECTED_CASE_ID


def prepare(case_id, operator, *, owner_approval_sha256, config_path=e2e.DEFAULT_CONFIG,
            route_id=None, route_sha256=None):
    case_dir = _case(case_id, operator)
    if not e2e.SHA_RE.fullmatch(str(owner_approval_sha256)):
        raise ReasoningStop("explicit owner approval evidence required")
    with bounded_file_lock(case_dir / ".first_case_reasoning.lock", timeout_seconds=30):
        config = _config(config_path, route_id, route_sha256)
        signing = e2e.load_signing_material(config.hmac_file)
        accepted, parent, parent_sha = _accepted(case_dir, signing)
        path = case_dir / FILENAME
        if path.is_symlink():
            raise ReasoningStop("reasoning decision symlink forbidden")
        if path.exists():
            record = e2e._load_json(path)
            _verify(case_dir, record, signing, config)
            if record["owner_approval_sha256"] != owner_approval_sha256:
                raise ReasoningStop("reasoning continuation already binds another owner decision")
            return record
        source_sha, projection_sha = _treatment_artifact(case_dir, create=True)
        request = e2e._request(config, StageName.REASONING, case_dir)
        client = e2e._client(signing)
        preview = client.prepare_privacy_preview(request, case_dir)
        clearance = client.approve_owner_test_automated_clearance(
            request, case_dir, actor="first-case-reasoning-privacy-gate",
        )
        if clearance.review_type not in {"owner-test-automated", "human-reviewed"}:
            raise ReasoningStop("reasoning privacy clearance not accepted")
        bundle_sha = preview["bundle_sha256"]
        verify_clearance(OutboundBundleStore(case_dir).load(bundle_sha), clearance)
        job_id = client.preview_job_id(request, case_dir, bundle_sha)
        if AJobStore(case_dir).job_dir(job_id).exists():
            raise ReasoningStop("reasoning job identity already used")
        now = datetime.now(timezone.utc)
        auth_material = e2e._authorization_material(
            case_dir=case_dir, operator=operator, request=request,
            bundle_sha256=bundle_sha, clearance_id=clearance.clearance_id,
            signing=signing, release=config.expected_release,
            authorized_at=now, expires_at=now + timedelta(hours=24),
            authorization_mode="explicit-per-case",
            policy_version="first-case-reasoning/v1.0",
            execution_profile=config.execution_profile, route=config.route,
            authorized_routes=(config.route,), stage=StageName.REASONING,
        )
        auth_sha = _sha(auth_material)
        auth = {**auth_material, "authorization_sha256": auth_sha,
                "signature": _signature({**auth_material, "authorization_sha256": auth_sha},
                                        signing.secret)}
        material = {
            "schema": SCHEMA, "case_id": ACTUAL_CASE,
            "authorized_case_id": PROTECTED_CASE_ID,
            "correlation_id": case_correlation(PROTECTED_CASE_ID),
            "parent_decision_file_sha256": parent_sha,
            "accepted_extraction_job_id": ACCEPTED_EXTRACTION_JOB,
            "accepted_extraction_checksum": accepted.result_checksum,
            "source_intake_sha256": source_sha,
            "treatment_projection_sha256": projection_sha,
            "reasoning_job_id": job_id,
            "request_created_at": request.created_at.isoformat(),
            "reasoning_authorization": auth,
            "owner_approval_sha256": owner_approval_sha256,
        }
        material["decision_sha256"] = _sha(material)
        record = {**material, "signature": _signature(material, signing.secret)}
        atomic_write_json(path, record, expected_sha256=None, mode=0o600)
        _verify(case_dir, record, signing, config)
        return record


def run(case_id, operator, *, config_path=e2e.DEFAULT_CONFIG):
    case_dir = _case(case_id, operator)
    with bounded_file_lock(case_dir / ".first_case_reasoning.lock", timeout_seconds=2):
        config = _config(config_path)
        signing = e2e.load_signing_material(config.hmac_file)
        record = e2e._load_json(case_dir / FILENAME)
        request, auth, clearance, parent = _verify(
            case_dir, record, signing, config, allow_running=True,
        )
        budget_case_id = _budget_identity(case_dir, record)
        if auth["authorized_by"] != operator:
            raise ReasoningStop("reasoning operator differs from signed decision")
        store = AJobStore(case_dir)
        if store.job_dir(record["reasoning_job_id"]).exists():
            raise ReasoningStop("reasoning job already created; reconcile, never redispatch")
        transport = e2e._transport(config)
        readiness = transport.health_status("ready")
        e2e._verify_readiness(config, readiness, config.expected_release, case_id)
        from first_case_continuation import verify_recovery_readiness
        verify_recovery_readiness(parent, readiness)
        owner_workflow_state.authorize_reasoning_continuation(
            case_dir, extraction_job_id=ACCEPTED_EXTRACTION_JOB,
            extraction_checksum=ACCEPTED_EXTRACTION_CHECKSUM,
            reasoning_job_id=record["reasoning_job_id"],
            authorization_sha256=auth["authorization_sha256"],
            decision_sha256=record["decision_sha256"],
        )
        client = e2e._client(signing)
        client.route_store = RouteStore(config.route_store_path)
        client.authorized_routes = (config.route,)
        e2e._event(case_dir, "workflow_started", release=config.expected_release,
                   authorization_id=auth["authorization_id"],
                   authorization_sha256=auth["authorization_sha256"], operator=operator)
        try:
            reasoning = e2e._remote_stage(
                config=config, case_dir=case_dir, stage=StageName.REASONING,
                authorization=auth, client=client, signing=signing,
                transport=transport, privacy_clearance_id=clearance.clearance_id,
                expected_job_id=record["reasoning_job_id"],
                request_created_at=request.created_at,
                budget_case_id=budget_case_id,
            )
            e2e._run_command(case_dir, "case_built", ["build_case.py", str(case_dir)])
            e2e._run_command(case_dir, "publication_rendered",
                             ["template/render.py", str(case_dir / "case.json")])
            publication = e2e.case_state.load_publication(case_dir, verify_files=True)
            if publication is None:
                raise ReasoningStop("publication manifest missing")
            e2e._event(case_dir, "publication_committed",
                       revision=publication["revision"],
                       case_sha256=publication["case_sha256"],
                       artifacts=publication["artifacts"],
                       committed_at=publication["committed_at"])
            e2e._event(case_dir, "workflow_completed",
                       publication_revision=publication["revision"])
            return {"case_id": case_id, "extraction": ACCEPTED_EXTRACTION_JOB,
                    "reasoning": reasoning, "publication": publication}
        except Exception as exc:
            e2e._event(case_dir, "workflow_failed", failure_type=type(exc).__name__,
                       failure_category=str(exc)[:240])
            raise


def main(argv=None):
    parser = argparse.ArgumentParser(description="Signed first-case reasoning-only continuation")
    parser.add_argument("action", choices=("prepare", "status", "run"))
    parser.add_argument("--case-id", default=ACTUAL_CASE)
    parser.add_argument("--operator", required=True)
    parser.add_argument("--config", type=Path, default=e2e.DEFAULT_CONFIG)
    parser.add_argument("--owner-approval-sha256")
    parser.add_argument("--route")
    parser.add_argument("--expected-route-sha256")
    args = parser.parse_args(argv)
    if args.action == "prepare":
        if args.owner_approval_sha256 is None:
            parser.error("prepare requires separate explicit owner approval evidence")
        record = prepare(args.case_id, args.operator,
                         owner_approval_sha256=args.owner_approval_sha256,
                         config_path=args.config, route_id=args.route,
                         route_sha256=args.expected_route_sha256)
    elif args.action == "run":
        if args.route or args.expected_route_sha256 or args.owner_approval_sha256:
            parser.error("run uses only the active route and stored signed decision")
        result = run(args.case_id, args.operator, config_path=args.config)
        print(json.dumps({"status": "COMPLETE", "case_id": result["case_id"],
                          "reasoning_job_id": result["reasoning"]["job_id"]}, sort_keys=True))
        return
    else:
        case_dir = _case(args.case_id, args.operator)
        config = _config(args.config, args.route, args.expected_route_sha256)
        signing = e2e.load_signing_material(config.hmac_file)
        record = e2e._load_json(case_dir / FILENAME)
        _verify(case_dir, record, signing, config, allow_running=True)
    print(json.dumps({"status": "PREPARED" if args.action == "prepare" else "VERIFIED",
                      "case_id": record["case_id"],
                      "reasoning_job_id": record["reasoning_job_id"],
                      "accepted_extraction_checksum": record["accepted_extraction_checksum"]},
                     sort_keys=True))


if __name__ == "__main__":
    main()
