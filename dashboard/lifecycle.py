"""Single derived case lifecycle view for the operator dashboard."""
from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Iterable

import case_state


TECHNICAL_STAGES = {
    "INTAKE_READY",
    "PROCESSING",
    "HOLD",
    "ANALYSIS_PENDING",
    "ANALYSIS_READY",
    "REPORT_PENDING",
    "REPORT_READY",
    "PRIVACY_REVIEW_REQUIRED",
    "MANUAL_REVIEW",
    "APPROVAL_REQUIRED",
    "READY_TO_SEND",
    "READY_TO_SEND_TEST",
    "SENDING",
    "SENT",
    "DELIVERY_AMBIGUOUS",
    "ERROR",
}
DELIVERY_STATES = {
    "NOT_READY",
    "READY_TO_SEND",
    "READY_TO_SEND_TEST",
    "SENDING",
    "SENT",
    "AMBIGUOUS",
    "CONFIRMED_MANUALLY",
}


@dataclass(frozen=True)
class ReadinessPredicate:
    code: str
    satisfied: bool
    label: str


@dataclass(frozen=True)
class CaseLifecycle:
    technical_stage: str
    operator_state: str
    attention_state: str
    attention_reasons: tuple[str, ...]
    delivery_state: str
    classification: str
    readiness: tuple[ReadinessPredicate, ...]
    current_revision: str | None
    artifact_sha256: str | None
    last_operator: str | None
    privacy_state: str
    delivery_policy: str | None

    @property
    def ready_to_send(self) -> bool:
        return bool(self.readiness) and all(item.satisfied for item in self.readiness)

    @property
    def blocking_predicates(self) -> tuple[ReadinessPredicate, ...]:
        return tuple(item for item in self.readiness if not item.satisfied)


def _classification(case_dir: Path) -> str:
    path = case_dir / case_state.OPERATOR_METADATA_FILENAME
    if not path.is_file():
        return "unclassified"
    return case_state.load_operator_metadata(path)["classification"]


def read_max_recipient(intake_path: Path) -> int | None:
    if not intake_path.is_file() or intake_path.is_symlink():
        return None
    try:
        lines = intake_path.read_text(encoding="utf-8").splitlines()
    except (OSError, UnicodeDecodeError):
        return None
    for line in lines:
        key, separator, value = line.partition(":")
        if separator and key.strip() == "max_user_id":
            cleaned = value.strip()
            return int(cleaned) if cleaned.isdigit() else None
    return None


def _marker_matches(case_dir: Path, name: str, kind: str) -> bool:
    path = case_dir / name
    if not path.is_file():
        return False
    try:
        return case_state.marker_matches_current(
            case_dir, case_state.load_workflow_marker(path, kind)
        )
    except Exception:
        return False


def _trusted_owner_user_id() -> int | None:
    try:
        from dashboard import config

        return config.OWNER_USER_ID
    except Exception:
        return None


def remote_privacy_state(case_dir: Path) -> tuple[str, bool]:
    """Validate current exact Server B bundle clearance when bundles exist."""
    classification = _classification(case_dir)
    recipient = read_max_recipient(Path(case_dir) / "intake.md")
    trusted_owner = _trusted_owner_user_id()
    scoped_owner_test = bool(
        classification == "test"
        and recipient is not None
        and trusted_owner is not None
        and recipient == trusted_owner
    )
    root = Path(case_dir) / "remote_bundles"
    if not root.is_dir():
        return "NOT_REQUIRED", True
    directories = [
        path for path in root.iterdir()
        if path.is_dir() and not path.is_symlink() and len(path.name) == 64
    ]
    if not directories:
        return "NOT_REQUIRED", True
    from llm_execution import build_request
    from server_boundary.bundle import OutboundBundleStore, verify_clearance

    store = OutboundBundleStore(case_dir)
    current_bundles = 0
    current_cleared = False
    invalid = False
    for directory in directories:
        try:
            bundle = store.load("sha256:" + directory.name)
            current_revision = build_request(
                bundle.manifest.stage.value, case_dir
            ).case_revision
            if current_revision != bundle.manifest.source_revision_hash:
                continue
            current_bundles += 1
            if not (directory / "privacy_clearance.json").is_file():
                continue
            clearance = store.load_clearance(bundle.manifest.bundle_sha256)
            verify_clearance(bundle, clearance)
            import autonomous
            if (clearance.review_type == "client-policy-automated" and autonomous.client(case_dir)) or clearance.review_type == "human-reviewed" or (
                clearance.review_type == "owner-test-automated"
                and scoped_owner_test
            ):
                current_cleared = True
        except Exception:
            invalid = True
    if current_cleared:
        return "CLEARED", True
    if current_bundles:
        return ("INVALID" if invalid else "REVIEW_REQUIRED"), False
    return ("INVALID" if invalid else "STALE"), False


def derive_case_lifecycle(
    case_dir: Path,
    *,
    issues: Iterable[case_state.StateIssue] | None = None,
) -> CaseLifecycle:
    """Compute technical state without persisting a mutable workflow status."""
    case_dir = Path(case_dir)
    import owner_workflow_state
    try:
        workflow = owner_workflow_state.load(case_dir) or {}
    except (OSError, ValueError):
        workflow = {"status": "BLOCKED", "blocker": {"category": "workflow_state_invalid"}}
    classification = "corrupt"
    operator_state = "ACTIVE"
    last_operator = None
    publication = None
    binding = None
    state_errors: list[str] = []
    try:
        classification = _classification(case_dir)
        metadata_path = case_dir / case_state.OPERATOR_METADATA_FILENAME
        if metadata_path.is_file():
            last_operator = case_state.load_operator_metadata(metadata_path).get(
                "classified_by"
            )
    except Exception:
        state_errors.append("operator_metadata_invalid")
    try:
        operator_payload = case_state.load_operator_state(case_dir)
        operator_state = operator_payload["state"]
        last_operator = operator_payload.get("changed_by") or last_operator
    except Exception:
        state_errors.append("operator_state_invalid")
        operator_state = "ARCHIVED"
    try:
        publication = case_state.load_publication(case_dir)
        binding = case_state.current_case_binding(case_dir) if publication else None
    except Exception:
        state_errors.append("publication_invalid")

    issue_rows = list(issues) if issues is not None else case_state.validate_case_state(case_dir)
    blocking_issues = [
        item for item in issue_rows if item.severity in {"CRITICAL", "HIGH"}
    ]
    state_errors.extend(item.code for item in blocking_issues)
    mutation_clear = not (case_dir / case_state.MUTATION_FILENAME).is_file()
    report_privacy_clear = not (case_dir / "PRIVACY_REVIEW_REQUIRED").is_file()
    remote_privacy, remote_privacy_clear = remote_privacy_state(case_dir)
    privacy_clear = report_privacy_clear and remote_privacy_clear
    review_clear = not (case_dir / "NEEDS_REVIEW").is_file()
    approval = None
    approval_current = _marker_matches(case_dir, "APPROVED", "approved")
    if approval_current:
        try:
            approval = case_state.load_workflow_marker(
                case_dir / "APPROVED", "approved"
            )
        except Exception:
            approval_current = False
    sent_current = _marker_matches(case_dir, "SENT", "sent")
    sending_current = _marker_matches(case_dir, "SENDING", "sending")
    send_requested = _marker_matches(case_dir, "SEND_REQUESTED", "send_requested")
    ambiguous = (case_dir / "STUCK").is_file()
    recipient = read_max_recipient(case_dir / "intake.md")
    recipient_exists = bool(recipient)
    owner_user_id = _trusted_owner_user_id()
    if classification == "test":
        expected_policy = case_state.TEST_OWNER_ONLY_POLICY
        policy_approved = bool(
            approval_current
            and approval
            and approval.get("classification") == "test"
            and approval.get("delivery_policy") == expected_policy
            and approval.get("destination_reference") == f"max_user_id:{recipient}"
        )
        recipient_policy_ok = bool(recipient and owner_user_id and recipient == owner_user_id)
        classification_ok = True
        classification_code = "classification_test"
        classification_label = "Кейс явно классифицирован как TEST"
        recipient_label = "Originating MAX chat совпадает с configured owner"
    else:
        expected_policy = case_state.CLIENT_DELIVERY_POLICY
        policy_approved = bool(
            approval_current
            and approval
            and approval.get("classification") in {None, "client"}
            and approval.get("delivery_policy")
            in {None, case_state.CLIENT_DELIVERY_POLICY}
        )
        recipient_policy_ok = recipient_exists
        classification_ok = classification == "client"
        classification_code = "classification_client"
        classification_label = "Кейс явно классифицирован как CLIENT"
        recipient_label = "В intake есть допустимый MAX recipient"

    readiness = (
        ReadinessPredicate(
            classification_code,
            classification_ok,
            classification_label,
        ),
        ReadinessPredicate(
            "publication_committed",
            publication is not None and binding is not None,
            "Текущая publication committed и её hashes валидны",
        ),
        ReadinessPredicate(
            "approval_exact",
            policy_approved,
            "Policy-aware approval относится к exact current publication",
        ),
        ReadinessPredicate(
            "privacy_clear",
            privacy_clear,
            "Обязательная privacy review завершена",
        ),
        ReadinessPredicate(
            "manual_review_clear",
            review_clear and not any((case_dir / name).exists() for name in ("REASONING_MANUAL_REVIEW.json", "RENDER_MANUAL_REVIEW.json")),
            "Обязательная ручная review завершена",
        ),
        ReadinessPredicate(
            "mutation_clear",
            mutation_clear,
            "Нет активной case mutation",
        ),
        ReadinessPredicate(
            "operator_active",
            operator_state == "ACTIVE",
            "Operator state ACTIVE",
        ),
        ReadinessPredicate(
            "recipient_policy_binding",
            recipient_policy_ok,
            recipient_label,
        ),
        ReadinessPredicate(
            "delivery_idle",
            not any((sent_current, sending_current, send_requested, ambiguous)),
            "Нет активной, завершённой или неоднозначной доставки",
        ),
        ReadinessPredicate(
            "scanner_clear",
            not blocking_issues and not state_errors,
            "Scanner не нашёл CRITICAL или HIGH",
        ),
    )
    ready = all(item.satisfied for item in readiness) and not any((case_dir / name).exists() for name in ("REASONING_MANUAL_REVIEW.json", "RENDER_MANUAL_REVIEW.json"))

    if sent_current:
        sent = case_state.load_workflow_marker(case_dir / "SENT", "sent")
        delivery_state = (
            "CONFIRMED_MANUALLY"
            if sent.get("confirmation_method") == "operator_reconciliation"
            else "SENT"
        )
        technical_stage = "SENT"
    elif ambiguous:
        delivery_state = "AMBIGUOUS"
        technical_stage = "DELIVERY_AMBIGUOUS"
    elif sending_current or send_requested:
        delivery_state = "SENDING"
        technical_stage = "SENDING"
    elif ready:
        delivery_state = (
            "READY_TO_SEND_TEST" if classification == "test" else "READY_TO_SEND"
        )
        technical_stage = delivery_state
    else:
        delivery_state = "NOT_READY"
        if any((case_dir / name).exists() for name in ("REASONING_MANUAL_REVIEW.json", "RENDER_MANUAL_REVIEW.json")):
            technical_stage = "MANUAL_REVIEW"
        elif workflow.get("ambiguity") is True:
            technical_stage = "HOLD"
        elif workflow.get("status") == "BLOCKED":
            technical_stage = "ERROR"
        elif state_errors:
            technical_stage = "ERROR"
        elif workflow.get("status") == "RUNNING":
            technical_stage = "PROCESSING"
        elif not (case_dir / "intake.md").is_file():
            technical_stage = "ERROR"
        elif publication is None:
            if (case_dir / "reasoning.json").is_file():
                technical_stage = "REPORT_PENDING"
            elif (case_dir / "extraction.json").is_file():
                technical_stage = "ANALYSIS_READY"
            elif (case_dir / "ANALYSIS_STARTED").is_file():
                technical_stage = "ANALYSIS_PENDING"
            else:
                technical_stage = "INTAKE_READY"
        elif not privacy_clear or not review_clear:
            technical_stage = "PRIVACY_REVIEW_REQUIRED"
        elif not approval_current:
            technical_stage = "APPROVAL_REQUIRED"
        else:
            technical_stage = "REPORT_READY"

    attention_reasons = list(dict.fromkeys(state_errors))
    if workflow.get("status") == "BLOCKED":
        attention_reasons.append("workflow_failed_no_automatic_retry")
    if (case_dir / "RENDER_MANUAL_REVIEW.json").exists():
        attention_reasons.append("render_requires_manual_review")
    if not report_privacy_clear:
        attention_reasons.append("privacy_review_required")
    if not remote_privacy_clear:
        attention_reasons.append("remote_privacy_" + remote_privacy.lower())
    if not review_clear:
        attention_reasons.append("manual_review_required")
    if ambiguous:
        attention_reasons.append("delivery_ambiguous")
    return CaseLifecycle(
        technical_stage=technical_stage,
        operator_state=operator_state,
        attention_state="NEEDS_ATTENTION" if attention_reasons else "CLEAR",
        attention_reasons=tuple(dict.fromkeys(attention_reasons)),
        delivery_state=delivery_state,
        classification=classification,
        readiness=readiness,
        current_revision=binding["case_revision"] if binding else None,
        artifact_sha256=binding["artifact_sha256"] if binding else None,
        last_operator=last_operator,
        privacy_state=(
            "REPORT_REVIEW_REQUIRED" if not report_privacy_clear else remote_privacy
        ),
        delivery_policy=(approval or {}).get("delivery_policy") or (
            expected_policy if classification in {"client", "test"} else None
        ),
    )
