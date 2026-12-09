"""One signed replacement for the rejected, never-registered first reasoning job.

Preparation and execution are separate operator actions.  The old job and
continuation are immutable; a new job is never created without a recent signed
B absence proof and a separately reviewed owner decision digest.
"""
from __future__ import annotations

import argparse
from datetime import datetime, timedelta, timezone
import hashlib
import hmac
import json
from pathlib import Path
import stat

import first_case_reasoning as original
import owner_test_e2e as e2e
import owner_workflow_state
from llm_execution.contracts import StageName
from server_boundary.bundle import OutboundBundleStore, verify_clearance
from server_boundary.contracts import RemoteJobStatus
from server_boundary.first_case_budget import PROTECTED_CASE_ID, case_correlation
from server_boundary.first_case_reasoning_proof import (
    OLD_JOB, WRONG_CORRELATION, ReasoningProofStop, verify as verify_b_proof,
)
from server_boundary.routes import RouteStore
from server_boundary.server_a import ServerAClient
from server_boundary.store import AJobStore
from state_atomicity import atomic_write_json, bounded_file_lock, sha256_file


SCHEMA = "agro.first-case-reasoning-recovery/v1.0"
FILENAME = "first_case_reasoning_recovery.json"
BASE_RELEASE = "8d2f7dbc2bfd3710bea69f3fc7986b215f4d943b"
OLD_CHECKSUM = "sha256:0dac5b6faad887fc982e709a523d34d18f4cd5aebfd09d792bea95aac0ef38ff"
FIELDS = frozenset({
    "schema", "case_id", "authorized_case_id", "correlation_id",
    "old_job_id", "old_request_checksum", "old_continuation_file_sha256",
    "old_decision_sha256", "accepted_extraction_job_id",
    "accepted_extraction_checksum", "source_intake_sha256",
    "treatment_projection_sha256", "b_rejection_proof_sha256",
    "b_jobs_inode", "b_ledger_inode", "recovery_identity_sha256",
    "new_reasoning_job_id", "request_created_at", "reasoning_authorization",
    "owner_approval_sha256", "decision_sha256", "signature",
})


class RecoveryStop(RuntimeError):
    pass


def _protected_json(path, maximum=8192):
    path = Path(path)
    if (not path.is_absolute() or path.is_symlink() or not path.is_file()
            or path.stat().st_size > maximum
            or stat.S_IMODE(path.stat().st_mode) & 0o077):
        raise RecoveryStop("protected recovery evidence unavailable")
    return json.loads(path.read_text(encoding="utf-8"))


def _old_evidence(case_dir, signing, *, allowed_new_job_id=None,
                  allowed_decision_sha256=None):
    store = AJobStore(case_dir)
    old = store.load_remote_job(OLD_JOB)
    mapping = store.load_mapping(OLD_JOB)
    if (store.status(OLD_JOB) != RemoteJobStatus.UNKNOWN_AMBIGUOUS
            or old.job_id != OLD_JOB or old.stage != StageName.REASONING
            or old.correlation_id != WRONG_CORRELATION
            or old.request_checksum != OLD_CHECKSUM
            or old.attempt_number != 1
            or mapping.job_id != OLD_JOB
            or mapping.correlation_id != WRONG_CORRELATION
            or mapping.remote_request_checksum != OLD_CHECKSUM
            or store.accepted_result(OLD_JOB) is not None):
        raise RecoveryStop("old reasoning job is not the exact rejected request")
    events = sorted((store.job_dir(OLD_JOB) / "events").glob("*.json"))
    statuses = [json.loads(path.read_text())["status"] for path in events]
    if statuses != ["created", "sent", "unknown_ambiguous"]:
        raise RecoveryStop("old reasoning transport history differs")
    state = owner_workflow_state.load(case_dir)
    blocked = (state is not None and state.get("status") == "BLOCKED"
               and (state.get("blocker") or {}).get("category") == "RemoteServiceError"
               and (state.get("blocker") or {}).get("detail")
               == "Server B returned HTTP 400: boundary_rejected"
               and state.get("reasoning_recovery") is None)
    resumed_before_job = (
        state is not None and allowed_new_job_id is not None
        and state.get("status") == "RUNNING"
        and (state.get("reasoning_recovery") or {}).get("old_job_id") == OLD_JOB
        and (state.get("reasoning_recovery") or {}).get("old_request_checksum") == OLD_CHECKSUM
        and (state.get("reasoning_recovery") or {}).get("new_job_id") == allowed_new_job_id
        and (state.get("reasoning_recovery") or {}).get("decision_sha256")
        == allowed_decision_sha256
        and (state.get("reasoning_continuation") or {}).get("reasoning_job_id")
        == allowed_new_job_id
        and not AJobStore(case_dir).job_dir(allowed_new_job_id).exists()
    )
    if (state is None or not (blocked or resumed_before_job)
            or state.get("ambiguity") is True
            or (state.get("provider_jobs") or {}).get("reasoning")
            != (allowed_new_job_id if resumed_before_job else OLD_JOB)
            or state.get("provider_calls_accepted") != 1
            or state.get("publication") is not None):
        raise RecoveryStop("case is not the reviewed reasoning rejection")
    old_path = case_dir / original.FILENAME
    if old_path.is_symlink() or not old_path.is_file():
        raise RecoveryStop("original reasoning decision missing")
    decision = json.loads(old_path.read_text())
    material = {k: v for k, v in decision.items() if k != "signature"}
    if (decision.get("schema") != original.SCHEMA
            or decision.get("case_id") != original.ACTUAL_CASE
            or decision.get("authorized_case_id") != PROTECTED_CASE_ID
            or decision.get("correlation_id") != case_correlation(PROTECTED_CASE_ID)
            or decision.get("reasoning_job_id") != OLD_JOB
            or decision.get("accepted_extraction_checksum")
            != original.ACCEPTED_EXTRACTION_CHECKSUM
            or decision.get("reasoning_authorization", {}).get("application_release")
            != BASE_RELEASE
            or not hmac.compare_digest(str(decision.get("signature")),
                                       original._signature(material, signing.secret))
            or (blocked and (state.get("reasoning_continuation") or {}).get("decision_sha256")
                != decision.get("decision_sha256"))
            or (resumed_before_job and (state.get("reasoning_recovery") or {}).get("old_decision_sha256")
                != decision.get("decision_sha256"))):
        raise RecoveryStop("original signed reasoning decision differs")
    accepted, _, _ = original._accepted(
        case_dir, signing, allow_running=resumed_before_job,
        allowed_reasoning_job_id=allowed_new_job_id if resumed_before_job else OLD_JOB,
    )
    if accepted.result_checksum != original.ACCEPTED_EXTRACTION_CHECKSUM:
        raise RecoveryStop("accepted extraction differs")
    source_sha, projection_sha = original._treatment_artifact(case_dir)
    if (decision["source_intake_sha256"] != source_sha
            or decision["treatment_projection_sha256"] != projection_sha):
        raise RecoveryStop("treatment provenance differs")
    return decision, sha256_file(old_path), source_sha, projection_sha


def _proof(path, signing, config):
    value = _protected_json(path)
    verify_b_proof(value, b_keys=signing.b_keys,
                   old_request_checksum=OLD_CHECKSUM,
                   release=config.expected_release,
                   route_id=config.route.route_id,
                   route_sha256=config.route.sha256)
    return value


def _identity(old_sha, proof_sha, approval_sha, config):
    return original._sha({
        "domain": SCHEMA, "old_decision_file_sha256": old_sha,
        "old_job_id": OLD_JOB, "old_request_checksum": OLD_CHECKSUM,
        "b_rejection_proof_sha256": proof_sha,
        "owner_approval_sha256": approval_sha,
        "release": config.expected_release, "route_sha256": config.route.sha256,
        "accepted_extraction_checksum": original.ACCEPTED_EXTRACTION_CHECKSUM,
    })


def _verify(case_dir, record, signing, config, *, allow_running=False):
    if not isinstance(record, dict) or set(record) != FIELDS or record["schema"] != SCHEMA:
        raise RecoveryStop("reasoning recovery record malformed")
    material = {k: v for k, v in record.items() if k != "signature"}
    decision_material = {k: v for k, v in material.items() if k != "decision_sha256"}
    if (not hmac.compare_digest(str(record["signature"]),
                               original._signature(material, signing.secret))
            or record["decision_sha256"] != original._sha(decision_material)
            or record["case_id"] != original.ACTUAL_CASE
            or record["authorized_case_id"] != PROTECTED_CASE_ID
            or record["correlation_id"] != case_correlation(PROTECTED_CASE_ID)
            or record["old_job_id"] != OLD_JOB
            or record["old_request_checksum"] != OLD_CHECKSUM
            or record["accepted_extraction_job_id"] != original.ACCEPTED_EXTRACTION_JOB
            or record["accepted_extraction_checksum"]
            != original.ACCEPTED_EXTRACTION_CHECKSUM
            or record["new_reasoning_job_id"] == OLD_JOB):
        raise RecoveryStop("reasoning recovery signature or identity differs")
    old, old_sha, source_sha, projection_sha = _old_evidence(
        case_dir, signing,
        allowed_new_job_id=record["new_reasoning_job_id"] if allow_running else None,
        allowed_decision_sha256=record["decision_sha256"] if allow_running else None,
    )
    if (record["old_continuation_file_sha256"] != old_sha
            or record["old_decision_sha256"] != old["decision_sha256"]
            or record["source_intake_sha256"] != source_sha
            or record["treatment_projection_sha256"] != projection_sha):
        raise RecoveryStop("original case evidence differs")
    auth = e2e._validate_authorization(
        case_dir, record["reasoning_authorization"], signing,
        execution_profile=config.execution_profile, stage=StageName.REASONING,
    )
    if (auth["application_release"] != config.expected_release
            or auth["route"] != config.route.model_dump(mode="json")
            or auth["policy_version"] != "first-case-reasoning-recovery/v1.0"):
        raise RecoveryStop("new authorization release or route differs")
    request = e2e._request(config, StageName.REASONING, case_dir,
                           created_at=datetime.fromisoformat(record["request_created_at"]))
    if (request.case_revision != auth["case_revision"]
            or request.input_manifest_hash != auth["input_manifest_hash"]
            or request.prompt_hash != auth["prompt_hash"]):
        raise RecoveryStop("new reasoning request differs")
    bundle = OutboundBundleStore(case_dir).load(auth["outbound_bundle_sha256"])
    clearance = OutboundBundleStore(case_dir).load_clearance(auth["outbound_bundle_sha256"])
    verify_clearance(bundle, clearance)
    client = e2e._client(signing)
    if (clearance.clearance_id != auth["privacy_clearance_id"]
            or client.preview_job_id(
                request, case_dir, auth["outbound_bundle_sha256"],
                recovery_identity_sha256=record["recovery_identity_sha256"],
            ) != record["new_reasoning_job_id"]):
        raise RecoveryStop("new job or privacy clearance differs")
    return request, auth, clearance


def prepare(case_id, operator, *, owner_approval_sha256, b_proof_path,
            config_path=e2e.DEFAULT_CONFIG):
    case_dir = original._case(case_id, operator)
    if not e2e.SHA_RE.fullmatch(str(owner_approval_sha256)):
        raise RecoveryStop("separate owner-reviewed recovery decision required")
    with bounded_file_lock(case_dir / ".first_case_reasoning.lock", timeout_seconds=30):
        config = original._config(config_path)
        signing = e2e.load_signing_material(config.hmac_file)
        old, old_sha, source_sha, projection_sha = _old_evidence(case_dir, signing)
        proof = _proof(b_proof_path, signing, config)
        proof_sha = original._sha(proof)
        path = case_dir / FILENAME
        if path.is_symlink():
            raise RecoveryStop("recovery sidecar symlink forbidden")
        if path.exists():
            record = json.loads(path.read_text())
            _verify(case_dir, record, signing, config)
            if (record["owner_approval_sha256"] != owner_approval_sha256
                    or record["b_rejection_proof_sha256"] != proof_sha):
                raise RecoveryStop("different recovery decision already exists")
            return record
        identity = _identity(old_sha, proof_sha, owner_approval_sha256, config)
        request = e2e._request(config, StageName.REASONING, case_dir)
        client = e2e._client(signing)
        preview = client.prepare_privacy_preview(request, case_dir)
        clearance = client.approve_owner_test_automated_clearance(
            request, case_dir, actor="first-case-reasoning-recovery-privacy-gate")
        if clearance.review_type not in {"owner-test-automated", "human-reviewed"}:
            raise RecoveryStop("new reasoning privacy clearance not accepted")
        bundle_sha = preview["bundle_sha256"]
        verify_clearance(OutboundBundleStore(case_dir).load(bundle_sha), clearance)
        new_job = client.preview_job_id(
            request, case_dir, bundle_sha, recovery_identity_sha256=identity)
        if new_job == OLD_JOB or AJobStore(case_dir).job_dir(new_job).exists():
            raise RecoveryStop("new reasoning job identity already used")
        now = datetime.now(timezone.utc)
        auth_material = e2e._authorization_material(
            case_dir=case_dir, operator=operator, request=request,
            bundle_sha256=bundle_sha, clearance_id=clearance.clearance_id,
            signing=signing, release=config.expected_release,
            authorized_at=now, expires_at=now + timedelta(hours=24),
            authorization_mode="explicit-per-case",
            policy_version="first-case-reasoning-recovery/v1.0",
            execution_profile=config.execution_profile, route=config.route,
            authorized_routes=(config.route,), stage=StageName.REASONING,
        )
        auth_sha = original._sha(auth_material)
        auth = {**auth_material, "authorization_sha256": auth_sha,
                "signature": original._signature(
                    {**auth_material, "authorization_sha256": auth_sha}, signing.secret)}
        material = {
            "schema": SCHEMA, "case_id": original.ACTUAL_CASE,
            "authorized_case_id": PROTECTED_CASE_ID,
            "correlation_id": case_correlation(PROTECTED_CASE_ID),
            "old_job_id": OLD_JOB, "old_request_checksum": OLD_CHECKSUM,
            "old_continuation_file_sha256": old_sha,
            "old_decision_sha256": old["decision_sha256"],
            "accepted_extraction_job_id": original.ACCEPTED_EXTRACTION_JOB,
            "accepted_extraction_checksum": original.ACCEPTED_EXTRACTION_CHECKSUM,
            "source_intake_sha256": source_sha,
            "treatment_projection_sha256": projection_sha,
            "b_rejection_proof_sha256": proof_sha,
            "b_jobs_inode": proof["jobs_inode"],
            "b_ledger_inode": proof["ledger_inode"],
            "recovery_identity_sha256": identity,
            "new_reasoning_job_id": new_job,
            "request_created_at": request.created_at.isoformat(),
            "reasoning_authorization": auth,
            "owner_approval_sha256": owner_approval_sha256,
        }
        material["decision_sha256"] = original._sha(material)
        record = {**material, "signature": original._signature(material, signing.secret)}
        atomic_write_json(path, record, expected_sha256=None, mode=0o600)
        _verify(case_dir, record, signing, config)
        return record


def run(case_id, operator, *, b_proof_path, config_path=e2e.DEFAULT_CONFIG):
    case_dir = original._case(case_id, operator)
    with bounded_file_lock(case_dir / ".first_case_reasoning.lock", timeout_seconds=2):
        config = original._config(config_path)
        signing = e2e.load_signing_material(config.hmac_file)
        record = _protected_json(case_dir / FILENAME, maximum=32_768)
        request, auth, clearance = _verify(case_dir, record, signing, config,
                                           allow_running=True)
        if auth["authorized_by"] != operator:
            raise RecoveryStop("reasoning recovery operator differs")
        proof = _proof(b_proof_path, signing, config)
        if (proof["jobs_inode"] != record["b_jobs_inode"]
                or proof["ledger_inode"] != record["b_ledger_inode"]):
            raise RecoveryStop("B jobs or ledger identity changed")
        original._budget_identity(case_dir, record)
        store = AJobStore(case_dir)
        if store.job_dir(record["new_reasoning_job_id"]).exists():
            raise RecoveryStop("new reasoning job already created; never redispatch")
        transport = e2e._transport(config)
        readiness = transport.health_status("ready")
        e2e._verify_readiness(config, readiness, config.expected_release, case_id)
        owner_workflow_state.authorize_reasoning_recovery(
            case_dir, old_job_id=OLD_JOB,
            old_request_checksum=OLD_CHECKSUM,
            new_job_id=record["new_reasoning_job_id"],
            accepted_extraction_job_id=original.ACCEPTED_EXTRACTION_JOB,
            old_decision_sha256=record["old_decision_sha256"],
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
                expected_job_id=record["new_reasoning_job_id"],
                request_created_at=request.created_at,
                budget_case_id=PROTECTED_CASE_ID,
                recovery_identity_sha256=record["recovery_identity_sha256"],
            )
            e2e._run_command(case_dir, "case_built", ["build_case.py", str(case_dir)])
            e2e._run_command(case_dir, "publication_rendered",
                             ["template/render.py", str(case_dir / "case.json")])
            publication = e2e.case_state.load_publication(case_dir, verify_files=True)
            if publication is None:
                raise RecoveryStop("publication manifest missing")
            e2e._event(case_dir, "publication_committed",
                       revision=publication["revision"],
                       case_sha256=publication["case_sha256"],
                       artifacts=publication["artifacts"],
                       committed_at=publication["committed_at"])
            e2e._event(case_dir, "workflow_completed",
                       publication_revision=publication["revision"])
            return {"reasoning_job_id": reasoning["job_id"], "publication": publication}
        except Exception as exc:
            e2e._event(case_dir, "workflow_failed", failure_type=type(exc).__name__,
                       failure_category=str(exc)[:240])
            raise


def main(argv=None):
    parser = argparse.ArgumentParser(description="Signed one-time first-case reasoning recovery")
    parser.add_argument("action", choices=("prepare", "status", "run"))
    parser.add_argument("--case-id", default=original.ACTUAL_CASE)
    parser.add_argument("--operator", required=True)
    parser.add_argument("--config", type=Path, default=e2e.DEFAULT_CONFIG)
    parser.add_argument("--owner-approval-sha256")
    parser.add_argument("--b-proof", type=Path)
    args = parser.parse_args(argv)
    if args.action in {"prepare", "run"} and args.b_proof is None:
        parser.error("prepare and run require a fresh signed B absence proof")
    if args.action == "prepare":
        if args.owner_approval_sha256 is None:
            parser.error("prepare requires separate owner-reviewed recovery decision")
        record = prepare(args.case_id, args.operator,
                         owner_approval_sha256=args.owner_approval_sha256,
                         b_proof_path=args.b_proof, config_path=args.config)
    elif args.action == "run":
        if args.owner_approval_sha256 is not None:
            parser.error("run uses the persisted signed owner decision")
        result = run(args.case_id, args.operator, b_proof_path=args.b_proof,
                     config_path=args.config)
        print(json.dumps({"status": "COMPLETE", **result}, sort_keys=True))
        return
    else:
        case_dir = original._case(args.case_id, args.operator)
        config = original._config(args.config)
        signing = e2e.load_signing_material(config.hmac_file)
        record = _protected_json(case_dir / FILENAME, maximum=32_768)
        _verify(case_dir, record, signing, config)
    print(json.dumps({"status": "PREPARED" if args.action == "prepare" else "VERIFIED",
                      "case_id": record["case_id"],
                      "new_reasoning_job_id": record["new_reasoning_job_id"]}, sort_keys=True))


if __name__ == "__main__":
    main()
