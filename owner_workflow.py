"""Restart-safe owner-only orchestration outside the MAX webhook request."""
from __future__ import annotations

import asyncio
import json
import os
import time
import uuid
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import yaml

import case_state
import owner_test_e2e
import owner_workflow_state
from dashboard.auth import load_auth_settings
from server_boundary.privacy_evidence import PRIVACY_REVIEW_REQUIRED, PrivacyEvidenceStore
from state_atomicity import AtomicWriteConflict, atomic_write_json, sha256_file


REPOSITORY_ROOT = Path(__file__).resolve().parent
CONFIG_PATH = REPOSITORY_ROOT / "bot_config.yaml"
ACTIVATION_SCHEMA = "agro.owner-workflow-activation/v1.0"
ACTIVATION_FILENAME = "owner_workflow_activation.json"
READY_NOTIFICATION_SCHEMA = "agro.owner-ready-notification/v1.0"
ALERT_NOTIFICATION_SCHEMA = "agro.owner-workflow-alert/v1.0"
READY_MARKER = "NOTIFIED_AWAITING_APPROVAL"
ALERT_MARKER = "OWNER_WORKFLOW_ALERT.json"


@dataclass(frozen=True)
class OwnerWorkflowPolicy:
    enabled: bool
    version: str
    route_config: Path
    poll_seconds: float
    cases_root: Path
    state_dir: Path
    excluded_case_ids: frozenset[str] = frozenset()


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


def load_policy() -> OwnerWorkflowPolicy:
    payload = yaml.safe_load(CONFIG_PATH.read_text(encoding="utf-8")) or {}
    raw = payload.get("owner_workflow") or {}
    enabled_override = os.environ.get("AGROPIPE_OWNER_WORKFLOW_ENABLED")
    enabled = bool(raw.get("enabled", False))
    if enabled_override is not None:
        enabled = enabled_override.strip().casefold() in {"1", "true", "yes", "on"}
    cases_root = Path(os.environ.get("AGROPIPE_CASES_DIR", REPOSITORY_ROOT / "cases"))
    state_dir = Path(os.environ.get("AGROPIPE_STATE_DIR", REPOSITORY_ROOT / ".state"))
    return OwnerWorkflowPolicy(
        enabled=enabled,
        version=str(raw.get("policy_version", "")).strip(),
        route_config=Path(
            os.environ.get(
                "AGROPIPE_OWNER_WORKFLOW_ROUTE_CONFIG",
                os.path.expanduser(str(raw.get("route_config", owner_test_e2e.DEFAULT_CONFIG))),
            )
        ),
        poll_seconds=max(0.1, float(raw.get("poll_seconds", 5))),
        cases_root=cases_root,
        state_dir=state_dir,
        excluded_case_ids=frozenset(filter(None, os.environ.get(
            "AGROPIPE_OWNER_WORKFLOW_EXCLUDED_CASE_IDS", "").split(","))),
    )


def _activation_path(policy: OwnerWorkflowPolicy) -> Path:
    return policy.state_dir / ACTIVATION_FILENAME


def ensure_activation(policy: OwnerWorkflowPolicy, *, release: str) -> dict[str, Any]:
    if not policy.version:
        raise RuntimeError("owner workflow policy version is missing")
    path = _activation_path(policy)
    if path.is_file():
        value = json.loads(path.read_text(encoding="utf-8"))
        if (
            not isinstance(value, dict)
            or value.get("schema") != ACTIVATION_SCHEMA
            or value.get("policy_version") != policy.version
            or not isinstance(value.get("cutoff_mtime_ns"), int)
        ):
            raise RuntimeError("owner workflow activation state conflicts with policy")
        return value
    now_ns = time.time_ns()
    value = {
        "schema": ACTIVATION_SCHEMA,
        "policy_version": policy.version,
        "activated_at": _utc_now(),
        "cutoff_mtime_ns": now_ns,
        "release": release,
    }
    try:
        atomic_write_json(path, value, expected_sha256=None)
        return value
    except AtomicWriteConflict:
        return ensure_activation(policy, release=release)


def _assembly(case_dir: Path) -> dict[str, Any] | None:
    path = case_dir / "assembly.json"
    if not path.is_file() or path.is_symlink():
        return None
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError):
        return None
    if (
        not isinstance(value, dict)
        or value.get("schema") != "agro.case-assembly/v1.0"
        or value.get("status") != "committed"
        or value.get("case_id") != case_dir.name
    ):
        return None
    return value


def eligible_cases(
    policy: OwnerWorkflowPolicy,
    activation: dict[str, Any],
    *,
    owner_user_id: int | None,
) -> list[Path]:
    if not policy.enabled or owner_user_id is None or not policy.cases_root.is_dir():
        return []
    result: list[tuple[int, Path]] = []
    cutoff = int(activation["cutoff_mtime_ns"])
    from server_boundary.first_case_budget import configured_case, pilot_mode, PROTECTED_CASE_ID
    budget_case = configured_case()
    binding = None
    if budget_case is not None or pilot_mode():
        from first_case_binding import load_binding
        binding = load_binding()
    for case_dir in policy.cases_root.iterdir():
        if case_dir.name in policy.excluded_case_ids:
            continue
        if pilot_mode() and case_dir.name in {
            PROTECTED_CASE_ID,
            binding['intake_case_id'] if binding is not None else None,
        }:
            continue
        if budget_case is not None and case_dir.name != (
            binding["intake_case_id"] if binding is not None else budget_case
        ):
            continue
        if case_dir.is_symlink() or not case_dir.is_dir() or case_dir.name.startswith(("_", ".")):
            continue
        if (case_dir / 'first_case_continuation.json').exists():
            # A recovery case is resumed only by the explicit operator path.
            continue
        if any((case_dir / name).exists() for name in ("REASONING_MANUAL_REVIEW.json", "RENDER_MANUAL_REVIEW.json")):
            continue
        assembly = _assembly(case_dir)
        if assembly is None or str(assembly.get("user_id")) != str(owner_user_id):
            continue
        if budget_case is not None:
            from first_case_binding import require_bound_case
            require_bound_case(case_dir, budget_case)
        assembly_mtime = (case_dir / "assembly.json").stat().st_mtime_ns
        if assembly_mtime <= cutoff:
            continue
        state = owner_workflow_state.load(case_dir)
        if state is not None and state.get("status") in {"BLOCKED", "PRIVACY_REVIEW_REQUIRED", "MANUAL_REVIEW", "AUTO_APPROVED"}:
            continue
        if (
            state is not None
            and state.get("status") == "APPROVAL_REQUIRED"
            and isinstance(state.get("notification"), dict)
            and state["notification"].get("state") in {"SENT", "AMBIGUOUS"}
        ):
            continue
        if any((case_dir / name).is_file() for name in ("APPROVED", "SEND_REQUESTED", "SENDING", "SENT", "STUCK")):
            continue
        result.append((assembly_mtime, case_dir))
    return [case_dir for _, case_dir in sorted(result, key=lambda item: item[0])]


def _privacy_review_required(case_dir: Path) -> bool:
    try:
        return any(
            row.get("disposition") == PRIVACY_REVIEW_REQUIRED
            for row in PrivacyEvidenceStore(case_dir).list()
        )
    except Exception:
        return False


def process_case(
    case_dir: Path,
    *,
    policy: OwnerWorkflowPolicy,
    release: str,
) -> dict[str, Any]:
    from server_boundary.first_case_budget import configured_case
    if (budget_case := configured_case()) is not None:
        from first_case_binding import require_bound_case
        require_bound_case(case_dir, budget_case)
    owner_workflow_state.initialize(
        case_dir,
        policy_version=policy.version,
        release=release,
    )
    settings = load_auth_settings()
    if not settings.configured or settings.username is None:
        raise RuntimeError("trusted dashboard operator is not configured")
    from showcase_runtime import start
    showcase = start(case_dir)
    completed = owner_test_e2e.process_automated(
        case_dir.name,
        settings.username,
        policy_version=policy.version,
        config_path=policy.route_config,
    )

    if showcase:
        from showcase_runtime import close
        decision=close(case_dir)
        owner_workflow_state.set_quality_decision(case_dir,decision)
        completed['quality_closure']=decision
    elif os.environ.get('AGROPIPE_V63_RUNTIME')=='1':
        completed['quality_closure']=review_case_quality(case_dir,policy=policy)
    return completed


def review_case_quality(case_dir, *, policy=None):
    if os.environ.get('AGROPIPE_V63_RUNTIME')!='1':raise ValueError('V6.3 runtime disabled')
    from v6.runtime_gate import close,financial_check_from_status
    policy=policy or load_policy()
    activation=json.loads(_activation_path(policy).read_bytes())
    if activation.get('schema')!=ACTIVATION_SCHEMA or activation.get('policy_version')!=policy.version:
        raise ValueError('activation binding mismatch')
    config=owner_test_e2e.load_route_config(policy.route_config)
    def financial(case,proof):
        status=owner_test_e2e._transport(config).health_status('ready')
        owner_test_e2e._verify_readiness(config,status,config.expected_release,case.name)
        return financial_check_from_status(status,case,proof)
    decision=close(case_dir,cutoff_ns=activation['cutoff_mtime_ns'],excluded=policy.excluded_case_ids,financial_check=financial)
    owner_workflow_state.set_quality_decision(case_dir,decision)
    return decision


def _safe_message_id(response: Any) -> str | None:
    if not isinstance(response, dict):
        return None
    candidates = [
        response.get("message_id"),
        response.get("id"),
        (response.get("message") or {}).get("id")
        if isinstance(response.get("message"), dict)
        else None,
    ]
    for value in candidates:
        if isinstance(value, (str, int)) and str(value):
            return str(value)[:160]
    return None


async def _send_once(
    api,
    *,
    case_dir: Path,
    marker_name: str,
    schema: str,
    recipient: int,
    text: str,
    binding: dict[str, Any],
) -> dict[str, Any]:
    path = case_dir / marker_name
    if path.is_file():
        try:
            existing = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, UnicodeDecodeError, json.JSONDecodeError):
            return {"state": "AMBIGUOUS", "reason": "notification marker unreadable"}
        if isinstance(existing, dict) and existing.get("state") in {"SENT", "AMBIGUOUS"}:
            return existing
        if isinstance(existing, dict) and existing.get("state") == "SENDING":
            ambiguous = {
                **existing,
                "state": "AMBIGUOUS",
                "resolved_at": _utc_now(),
                "reason": "process restarted before MAX send outcome was committed",
            }
            atomic_write_json(path, ambiguous, expected_sha256=sha256_file(path))
            return ambiguous
        return existing if isinstance(existing, dict) else {"state": "AMBIGUOUS"}

    attempt = {
        "schema": schema,
        "attempt_id": "maxnote_" + uuid.uuid4().hex,
        "case_id": case_dir.name,
        "recipient": f"max_user_id:{recipient}",
        "state": "SENDING",
        "started_at": _utc_now(),
        **binding,
    }
    atomic_write_json(path, attempt, expected_sha256=None)
    try:
        response = await api.send_text(recipient, text)
    except Exception:
        ambiguous = {
            **attempt,
            "state": "AMBIGUOUS",
            "resolved_at": _utc_now(),
            "reason": "MAX send outcome is unknown; automatic retry is forbidden",
        }
        atomic_write_json(path, ambiguous, expected_sha256=sha256_file(path))
        return ambiguous
    sent = {
        **attempt,
        "state": "SENT",
        "sent_at": _utc_now(),
        "max_message_id": _safe_message_id(response),
    }
    atomic_write_json(path, sent, expected_sha256=sha256_file(path))
    return sent


async def send_ready_notification(api, case_dir: Path, *, owner_user_id: int) -> dict[str, Any]:
    publication = case_state.load_publication(case_dir, verify_files=True)
    if publication is None:
        raise RuntimeError("ready notification requires a committed publication")
    binding = case_state.current_case_binding(case_dir)
    result = await _send_once(
        api,
        case_dir=case_dir,
        marker_name=READY_MARKER,
        schema=READY_NOTIFICATION_SCHEMA,
        recipient=owner_user_id,
        text=(
            f"Заключение по кейсу {case_dir.name} готово к проверке.\n"
            "Откройте dashboard, проверьте PDF и нажмите «Подтвердить и отправить»."
        ),
        binding={
            "case_revision": binding["case_revision"],
            "artifact": binding["artifact"],
            "artifact_sha256": binding["artifact_sha256"],
        },
    )
    owner_workflow_state.set_notification(case_dir, result)
    return result


async def send_failure_notification(
    api,
    case_dir: Path,
    *,
    owner_user_id: int,
    privacy_review: bool,
) -> dict[str, Any]:
    state = owner_workflow_state.load(case_dir) or {}
    stage = state.get("last_successful_stage") or "COMMITTED"
    text = (
        f"Кейс {case_dir.name}: требуется проверка конфиденциальности. "
        "Откройте кейс в dashboard и выполните Privacy review. "
        "Исходный intake вручную не изменяйте."
        if privacy_review
        else (
            f"Кейс {case_dir.name}: автоматическая обработка остановлена после этапа {stage}. "
            "Откройте кейс в dashboard. Автоматический повтор запроса к провайдеру отключён."
        )
    )
    return await _send_once(
        api,
        case_dir=case_dir,
        marker_name=ALERT_MARKER,
        schema=ALERT_NOTIFICATION_SCHEMA,
        recipient=owner_user_id,
        text=text,
        binding={"workflow_stage": stage, "privacy_review_required": privacy_review},
    )


async def run_owner_workflow_once(
    api,
    *,
    policy: OwnerWorkflowPolicy,
    activation: dict[str, Any],
    owner_user_id: int,
    release: str,
    log=None,
) -> bool:
    """Process at most one case; return whether a candidate was claimed."""
    log = log or (lambda kind, payload: None)
    candidates = eligible_cases(
        policy,
        activation,
        owner_user_id=owner_user_id,
    )
    if not candidates:
        return False
    case_dir = candidates[0]
    try:
        await asyncio.to_thread(
            process_case,
            case_dir,
            policy=policy,
            release=release,
        )
        state=owner_workflow_state.load(case_dir) or {}
        if state.get('status')=='AUTO_APPROVED':
            log('owner_workflow_auto_approved',{'case_id':case_dir.name})
            return True
        result = await send_ready_notification(
            api,
            case_dir,
            owner_user_id=owner_user_id,
        )
        log("owner_workflow_approval_required", {
            "case_id": case_dir.name,
            "notification_state": result.get("state"),
        })
    except asyncio.CancelledError:
        raise
    except Exception as exc:
        privacy_review = _privacy_review_required(case_dir)
        state = owner_workflow_state.load(case_dir)
        if state is None:
            owner_workflow_state.initialize(
                case_dir,
                policy_version=policy.version,
                release=release,
            )
        owner_workflow_state.set_blocked(
            case_dir,
            category=type(exc).__name__,
            detail=str(exc),
            privacy_review_required=privacy_review,
        )
        try:
            alert = await send_failure_notification(
                api, case_dir, owner_user_id=owner_user_id, privacy_review=privacy_review,
            )
        except asyncio.CancelledError:
            raise
        except Exception as notification_error:
            # The durable blocked case remains actionable even if notification fails.
            alert = {'state': 'FAILED'}
            log('owner_workflow_notification_failed', {
                'case_id': case_dir.name, 'category': type(notification_error).__name__,
            })
        log("owner_workflow_blocked", {
            "case_id": case_dir.name,
            "category": type(exc).__name__,
            "privacy_review_required": privacy_review,
            "notification_state": alert.get("state"),
        })
    return True


async def run_owner_workflow_loop(api, *, release: str, log=None) -> None:
    log = log or (lambda kind, payload: None)
    policy = load_policy()
    if not policy.enabled:
        log("owner_workflow_disabled", {})
        return
    activation = ensure_activation(policy, release=release)
    owner_user_id = owner_test_e2e.OWNER_USER_ID
    if owner_user_id is None:
        raise RuntimeError("trusted MAX owner is not configured")
    log("owner_workflow_ready", {
        "policy_version": policy.version,
        "activation": activation["activated_at"],
    })
    while True:
        await run_owner_workflow_once(
            api,
            policy=policy,
            activation=activation,
            owner_user_id=owner_user_id,
            release=release,
            log=log,
        )
        await asyncio.sleep(policy.poll_seconds)
