"""Durable, read-only-observable state for the autonomous owner workflow."""
from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from state_atomicity import atomic_update_json


SCHEMA = "agro.owner-workflow/v1.0"
FILENAME = "owner_workflow.json"

EVENT_STAGES = {
    "AUTO_CLASSIFIED_TEST_OWNER": "TEST_BOUND",
    "owner_test_classified": "TEST_BOUND",
    "voice_transcription_completed": "VOICE_TRANSCRIBED",
    "privacy_bundle_prepared": "PRIVACY_PROCESSING",
    "privacy_auto_cleared": "PRIVACY_CLEARED",
    "openai_test_authorized": "AUTHORIZED",
    "openai_test_authorization_reused": "AUTHORIZED",
    "workflow_started": "STARTED",
    "server_b_ready": "SERVER_B_READY",
    "analysis_started": "ANALYSIS_STARTED",
    "extraction_job_created": "EXTRACTION_RUNNING",
    "extraction_reconciliation_started": "EXTRACTION_RECONCILING",
    "extraction_succeeded": "EXTRACTION_ACCEPTED",
    "geo_completed": "DETERMINISTIC_RUNNING",
    "weather_completed": "DETERMINISTIC_RUNNING",
    "weather_not_applicable": "DETERMINISTIC_RUNNING",
    "cropcalc_completed": "DETERMINISTIC_RUNNING",
    "refbook_not_attached": "DETERMINISTIC_RUNNING",
    "cultivar_not_matched": "DETERMINISTIC_RUNNING",
    "region_ambiguous": "DETERMINISTIC_RUNNING",
    "score_completed": "DETERMINISTIC_COMPLETE",
    "reasoning_job_created": "REASONING_RUNNING",
    "extraction_failed": "EXTRACTION_RUNNING",
    "reasoning_failed": "REASONING_RUNNING",
    "reasoning_reconciliation_started": "REASONING_RECONCILING",
    "reasoning_succeeded": "REASONING_ACCEPTED",
    "reasoning_locally_repaired": "REASONING_ACCEPTED",
    "case_built": "BUILDING",
    "publication_rendered": "PUBLICATION_RENDERED",
    "publication_committed": "PUBLICATION_COMMITTED",
    "workflow_recovered_complete": "APPROVAL_REQUIRED",
    "workflow_completed": "APPROVAL_REQUIRED",
    "workflow_failed": "BLOCKED",
}

SUCCESS_EVENTS = frozenset(
    event
    for event in EVENT_STAGES
    if event != "workflow_failed" and not event.endswith("_failed")
)


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


def path_for(case_dir: Path) -> Path:
    return Path(case_dir) / FILENAME


def load(case_dir: Path) -> dict[str, Any] | None:
    path = path_for(case_dir)
    if not path.is_file() or path.is_symlink():
        return None
    import json

    value = json.loads(path.read_text(encoding="utf-8"))
    if (
        not isinstance(value, dict)
        or value.get("schema") != SCHEMA
        or value.get("case_id") != Path(case_dir).name
    ):
        raise ValueError("owner workflow state is invalid")
    return value


def initialize(case_dir: Path, *, policy_version: str, release: str | None = None) -> dict[str, Any]:
    case_dir = Path(case_dir)
    now = utc_now()

    def update(current):
        if current is not None:
            if (
                not isinstance(current, dict)
                or current.get("schema") != SCHEMA
                or current.get("case_id") != case_dir.name
                or current.get("policy_version") != policy_version
            ):
                raise ValueError("owner workflow state conflicts with current policy")
            return current
        return {
            "schema": SCHEMA,
            "case_id": case_dir.name,
            "policy_version": policy_version,
            "release": release,
            "status": "RUNNING",
            "current_stage": "COMMITTED",
            "last_successful_stage": "COMMITTED",
            "started_at": now,
            "updated_at": now,
            "completed_at": None,
            "blocked_at": None,
            "blocker": None,
            "ambiguity": False,
            "retry_count": 0,
            "provider_jobs": {},
            "provider_calls_accepted": 0,
            "publication": None,
            "notification": None,
            "last_event_id": None,
        }

    return atomic_update_json(path_for(case_dir), update, default=None)


def record_event(
    case_dir: Path,
    *,
    event_id: str,
    event: str,
    occurred_at: str,
    details: dict[str, Any],
) -> dict[str, Any] | None:
    path = path_for(case_dir)
    if not path.is_file():
        return None

    def update(current):
        if not isinstance(current, dict) or current.get("schema") != SCHEMA:
            raise ValueError("owner workflow state is invalid")
        if current.get("last_event_id") == event_id:
            return current
        stage = EVENT_STAGES.get(event, current.get("current_stage", "RUNNING"))
        updated = {
            **current,
            "current_stage": stage,
            "updated_at": occurred_at,
            "last_event_id": event_id,
        }
        if event in SUCCESS_EVENTS:
            updated["last_successful_stage"] = stage
        if event.endswith("_reconciliation_started"):
            updated["ambiguity"] = True
        if event.endswith("_job_created"):
            job_id = details.get("job_id")
            jobs = dict(updated.get("provider_jobs") or {})
            if isinstance(job_id, str):
                jobs[event.removesuffix("_job_created")] = job_id
            updated["provider_jobs"] = jobs
        if event.endswith(("_succeeded", "_failed")):
            stage_name = event.removesuffix("_succeeded").removesuffix("_failed")
            jobs = updated.get("provider_jobs") or {}
            if stage_name in jobs:
                updated["provider_calls_accepted"] = len(jobs)
        if event == "publication_committed":
            updated["publication"] = {
                "revision": details.get("revision"),
                "committed_at": details.get("committed_at"),
                "artifacts": details.get("artifacts"),
            }
        if event in {"workflow_completed", "workflow_recovered_complete"}:
            updated.update({
                "status": "APPROVAL_REQUIRED",
                "ambiguity": False,
                "completed_at": occurred_at,
                "blocker": None,
                "blocked_at": None,
            })
        elif event == "workflow_failed":
            updated.update({
                "status": "MANUAL_REVIEW" if any((case_dir / name).exists() for name in ("REASONING_MANUAL_REVIEW.json", "RENDER_MANUAL_REVIEW.json")) else "BLOCKED",
                "blocked_at": occurred_at,
                "blocker": {
                    "category": details.get("failure_type", "workflow_failure"),
                    "detail": details.get("failure_category", "processing failed"),
                },
            })
        return updated

    return atomic_update_json(path, update, default=None)


def set_blocked(
    case_dir: Path,
    *,
    category: str,
    detail: str,
    privacy_review_required: bool = False,
) -> dict[str, Any]:
    now = utc_now()

    def update(current):
        if not isinstance(current, dict) or current.get("schema") != SCHEMA:
            raise ValueError("owner workflow state is invalid")
        return {
            **current,
            "status": "MANUAL_REVIEW" if any((case_dir / name).exists() for name in ("REASONING_MANUAL_REVIEW.json", "RENDER_MANUAL_REVIEW.json")) else "PRIVACY_REVIEW_REQUIRED" if privacy_review_required else "BLOCKED",
            "current_stage": "MANUAL_REVIEW" if any((case_dir / name).exists() for name in ("REASONING_MANUAL_REVIEW.json", "RENDER_MANUAL_REVIEW.json")) else "PRIVACY_REVIEW_REQUIRED" if privacy_review_required else "BLOCKED",
            "updated_at": now,
            "blocked_at": now,
            "blocker": {"category": category, "detail": detail[:500]},
        }

    return atomic_update_json(path_for(case_dir), update, default=None)


def authorize_continuation(
    case_dir: Path, *, old_job_id: str, new_job_id: str,
    authorization_sha256: str, decision_sha256: str,
) -> dict[str, Any]:
    """Only a verified, explicit continuation may release a BLOCKED case."""
    now = utc_now()
    recovery = {
        'old_job_id': old_job_id, 'new_job_id': new_job_id,
        'authorization_sha256': authorization_sha256,
        'decision_sha256': decision_sha256,
    }

    def update(current):
        if (not isinstance(current, dict) or current.get('schema') != SCHEMA
                or current.get('case_id') != Path(case_dir).name
                or (current.get('publication') is not None
                    and current.get('status') != 'APPROVAL_REQUIRED')):
            raise ValueError('blocked case evidence differs from continuation')
        if current.get('continuation') is not None:
            if current['continuation'] != recovery or current.get('status') not in {
                'RUNNING', 'BLOCKED', 'APPROVAL_REQUIRED'}:
                raise ValueError('another continuation already exists')
            return current
        if (current.get('provider_jobs') or {}).get('extraction') != old_job_id:
            raise ValueError('old extraction job differs from continuation')
        if current.get('status') != 'BLOCKED' or current.get('ambiguity') is True:
            raise ValueError('case is not a resolved terminal failure')
        return {
            **current, 'status': 'RUNNING', 'current_stage': 'RECOVERY_AUTHORIZED',
            'updated_at': now, 'blocked_at': None, 'blocker': None,
            'continuation': recovery,
        }

    return atomic_update_json(path_for(case_dir), update, default=None)


def authorize_reasoning_continuation(
    case_dir: Path, *, extraction_job_id: str, extraction_checksum: str,
    reasoning_job_id: str, authorization_sha256: str, decision_sha256: str,
) -> dict[str, Any]:
    """Release a blocked, accepted extraction for one signed reasoning job."""
    now = utc_now()
    decision = {
        "extraction_job_id": extraction_job_id,
        "extraction_checksum": extraction_checksum,
        "reasoning_job_id": reasoning_job_id,
        "authorization_sha256": authorization_sha256,
        "decision_sha256": decision_sha256,
    }

    def update(current):
        if (not isinstance(current, dict) or current.get("schema") != SCHEMA
                or current.get("case_id") != Path(case_dir).name
                or current.get("ambiguity") is True
                or current.get("publication") is not None
                or (current.get("provider_jobs") or {}).get("extraction") != extraction_job_id
                or (current.get("provider_jobs") or {}).get("reasoning") is not None
                or (current.get("continuation") or {}).get("new_job_id") != extraction_job_id):
            raise ValueError("reasoning continuation source state differs")
        if current.get("reasoning_continuation") is not None:
            if (current["reasoning_continuation"] != decision
                    or current.get("status") != "RUNNING"):
                raise ValueError("another reasoning continuation already exists")
            return current
        if current.get("status") != "BLOCKED":
            raise ValueError("case is not blocked on accepted extraction")
        return {
            **current, "status": "RUNNING", "current_stage": "REASONING_AUTHORIZED",
            "updated_at": now, "blocked_at": None, "blocker": None,
            "reasoning_continuation": decision,
        }

    return atomic_update_json(path_for(case_dir), update, default=None)


def authorize_reasoning_recovery(
    case_dir: Path, *, old_job_id: str, new_job_id: str,
    accepted_extraction_job_id: str, old_decision_sha256: str,
    old_request_checksum: str,
    authorization_sha256: str, decision_sha256: str,
) -> dict[str, Any]:
    """Atomically replace only a proven blocked reasoning continuation.

    The old decision and its sent/ambiguous job remain durable evidence.
    This transition creates no remote job and grants no automatic retry.
    """
    now = utc_now()
    recovery = {
        "old_job_id": old_job_id, "new_job_id": new_job_id,
        "old_request_checksum": old_request_checksum,
        "old_decision_sha256": old_decision_sha256,
        "authorization_sha256": authorization_sha256,
        "decision_sha256": decision_sha256,
    }

    def update(current):
        old = (current or {}).get("reasoning_continuation") or {}
        if isinstance(current, dict) and current.get("reasoning_recovery") is not None:
            if (current.get("schema") != SCHEMA
                    or current.get("case_id") != Path(case_dir).name
                    or current.get("publication") is not None
                    or (current.get("provider_jobs") or {}).get("reasoning") != new_job_id
                    or current["reasoning_recovery"] != recovery
                    or current.get("status") != "RUNNING"
                    or old.get("reasoning_job_id") != new_job_id
                    or old.get("decision_sha256") != decision_sha256):
                raise ValueError("another reasoning recovery already exists")
            return current
        if (not isinstance(current, dict) or current.get("schema") != SCHEMA
                or current.get("case_id") != Path(case_dir).name
                or current.get("publication") is not None
                or current.get("ambiguity") is True
                or (current.get("provider_jobs") or {}).get("extraction") != accepted_extraction_job_id
                or (current.get("provider_jobs") or {}).get("reasoning") != old_job_id
                or old.get("reasoning_job_id") != old_job_id
                or old.get("decision_sha256") != old_decision_sha256
                or new_job_id == old_job_id):
            raise ValueError("reasoning recovery source differs")
        if (current.get("status") != "BLOCKED"
                or (current.get("blocker") or {}).get("category") != "RemoteServiceError"
                or (current.get("blocker") or {}).get("detail")
                != "Server B returned HTTP 400: boundary_rejected"):
            raise ValueError("reasoning rejection is not the reviewed terminal state")
        return {
            **current, "status": "RUNNING", "current_stage": "REASONING_RECOVERY_AUTHORIZED",
            "updated_at": now, "blocked_at": None, "blocker": None,
            "provider_jobs": {**current["provider_jobs"], "reasoning": new_job_id},
            "reasoning_recovery": recovery,
            "reasoning_continuation": {
                "extraction_job_id": accepted_extraction_job_id,
                "extraction_checksum": old["extraction_checksum"],
                "reasoning_job_id": new_job_id,
                "authorization_sha256": authorization_sha256,
                "decision_sha256": decision_sha256,
            },
        }

    return atomic_update_json(path_for(case_dir), update, default=None)


def set_notification(case_dir: Path, notification: dict[str, Any]) -> dict[str, Any]:
    def update(current):
        if not isinstance(current, dict) or current.get("schema") != SCHEMA:
            raise ValueError("owner workflow state is invalid")
        return {
            **current,
            "notification": notification,
            "ambiguity": bool(
                current.get("ambiguity") or notification.get("state") == "AMBIGUOUS"
            ),
            "updated_at": utc_now(),
        }

    return atomic_update_json(path_for(case_dir), update, default=None)


def set_quality_decision(case_dir,decision):
    def update(current):
        if current is None:raise ValueError('existing workflow checkpoint required')
        current=dict(current)
        if decision['status'] in ('MANUAL_REVIEW','AUTO_APPROVED'):
            current.update(status=decision['status'],current_stage='NEEDS_ATTENTION' if decision['status']=='MANUAL_REVIEW' else decision['status'],updated_at=utc_now(),
                quality_decision_id=decision.get('decision_id'),quality_reasons=decision.get('reasons',[]))
        return current
    return atomic_update_json(path_for(case_dir),update,default=None)
