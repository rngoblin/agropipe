"""Committed case revisions, workflow bindings and corruption inspection."""
from __future__ import annotations

from pipeline_timing import timed

import json
import os
import sqlite3
import uuid
from dataclasses import asdict, dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable

from artifact_contracts import (
    ArtifactContractError,
    load_case,
    load_cropcalc,
    load_extraction,
    load_geo,
    load_outcome,
    load_reasoning,
    load_score,
    load_weather,
    validate_case,
)
from state_atomicity import (
    AtomicValidationError,
    AtomicWriteConflict,
    atomic_write_bytes,
    atomic_unlink,
    atomic_write_json,
    case_operation_lock,
    canonical_json_bytes,
    fsync_directory,
    is_atomic_temporary,
    sha256_bytes,
    sha256_file,
)


PUBLICATION_SCHEMA = "agro.publication/v1.0"
WORKFLOW_SCHEMA = "agro.workflow-marker/v1.0"
MUTATION_SCHEMA = "agro.case-mutation/v1.0"
PUBLICATION_FILENAME = "publication.json"
# R10-H4B: клиенту уходит одностраничный отчёт (report_pdf). Публикации,
# выпущенные до H4B, этой роли не имеют – для них клиентским артефактом
# остаётся zakluchenie_pdf, миграция не требуется.
CLIENT_PUBLICATION_ROLE = "report_pdf"
LEGACY_CLIENT_PUBLICATION_ROLE = "zakluchenie_pdf"
BUILD_INPUT_MANIFEST_FILENAME = "build_input_manifest.json"
APPROVAL_HISTORY_DIRNAME = "approval_history"
DELIVERY_HISTORY_DIRNAME = "delivery_history"
MUTATION_FILENAME = ".CASE_MUTATION.json"
QUARANTINE_DIRNAME = "_quarantine"
OPERATOR_STATE_SCHEMA = "agro.operator-state/v1.0"
OPERATOR_STATE_FILENAME = "operator_state.json"
OPERATOR_NOTES_SCHEMA = "agro.operator-note/v1.0"
OPERATOR_NOTES_DIRNAME = "operator_notes"
DELETION_INTENT_SCHEMA = "agro.case-deletion-intent/v1.0"
DELETION_INTENT_FILENAME = "deletion_intent.json"
TOMBSTONE_SCHEMA = "agro.case-tombstone/v1.0"
TRASH_DIRNAME = "_trash"
TOMBSTONES_DIRNAME = "_tombstones"
OPERATOR_STATES = {"ACTIVE", "ON_HOLD", "ARCHIVED"}
CLIENT_DELIVERY_POLICY = "CLIENT_OPERATOR_HOLD"
TEST_OWNER_ONLY_POLICY = "TEST_OWNER_ONLY"

TYPED_LOADERS: dict[str, Callable[[Path], dict[str, Any]]] = {
    "extraction.json": load_extraction,
    "geo.json": load_geo,
    "weather.json": load_weather,
    "cropcalc.json": load_cropcalc,
    "score.json": load_score,
    "reasoning.json": load_reasoning,
    "case.json": load_case,
    "outcome.json": load_outcome,
}
WORKFLOW_MARKERS = ("APPROVED", "SEND_REQUESTED", "SENDING", "SENT", "STUCK")
OPERATOR_METADATA_SCHEMA = "agro.operator-metadata/v1.0"
OPERATOR_METADATA_FILENAME = "operator_metadata.json"


@dataclass(frozen=True)
class StateIssue:
    severity: str
    code: str
    case: str
    artifact: str
    detail: str
    operator_action: str

    def as_dict(self) -> dict[str, str]:
        return asdict(self)


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


def read_json_strict(path: Path) -> Any:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except OSError as exc:
        raise ArtifactContractError(f"cannot read {path}: {exc}") from exc
    except json.JSONDecodeError as exc:
        raise ArtifactContractError(
            f"cannot parse {path}: line {exc.lineno}, column {exc.colno}: {exc.msg}"
        ) from exc


def validate_operator_metadata_payload(
    payload: dict[str, Any], source: str = "<memory>"
) -> dict[str, Any]:
    if payload.get("schema") != OPERATOR_METADATA_SCHEMA:
        raise ArtifactContractError(f"unsupported operator metadata schema in {source}")
    if payload.get("classification") not in {"test", "client"}:
        raise ArtifactContractError(f"invalid case classification in {source}")
    if not isinstance(payload.get("classified_at"), str):
        raise ArtifactContractError(f"classification timestamp missing in {source}")
    if not isinstance(payload.get("classified_by"), str):
        raise ArtifactContractError(f"classification operator missing in {source}")
    return payload


def load_operator_metadata(path: Path) -> dict[str, Any]:
    payload = read_json_strict(path)
    if not isinstance(payload, dict):
        raise ArtifactContractError(f"operator metadata must be an object: {path}")
    return validate_operator_metadata_payload(payload, str(path))


def validate_operator_state_payload(
    payload: dict[str, Any], source: str = "<memory>"
) -> dict[str, Any]:
    if payload.get("schema") != OPERATOR_STATE_SCHEMA:
        raise ArtifactContractError(f"unsupported operator state schema in {source}")
    if payload.get("state") not in OPERATOR_STATES:
        raise ArtifactContractError(f"invalid operator state in {source}")
    for key in ("changed_at", "changed_by", "operation_action_id"):
        if not isinstance(payload.get(key), str) or not payload[key]:
            raise ArtifactContractError(f"operator state {key} missing in {source}")
    reason = payload.get("reason")
    if not isinstance(reason, str) or not reason.strip() or len(reason) > 500:
        raise ArtifactContractError(f"operator state reason invalid in {source}")
    history = payload.get("history")
    if not isinstance(history, list) or not history:
        raise ArtifactContractError(f"operator state history missing in {source}")
    for item in history:
        if not isinstance(item, dict) or item.get("state") not in OPERATOR_STATES:
            raise ArtifactContractError(f"operator state history invalid in {source}")
        for key in ("at", "by", "reason", "operation_action_id"):
            if not isinstance(item.get(key), str) or not item[key]:
                raise ArtifactContractError(
                    f"operator state history {key} missing in {source}"
                )
    latest = history[-1]
    if any(
        latest.get(source_key) != payload.get(target_key)
        for source_key, target_key in (
            ("state", "state"),
            ("at", "changed_at"),
            ("by", "changed_by"),
            ("reason", "reason"),
            ("operation_action_id", "operation_action_id"),
        )
    ):
        raise ArtifactContractError(f"operator state history tail mismatch in {source}")
    return payload


def load_operator_state(case_dir: Path) -> dict[str, Any]:
    path = Path(case_dir) / OPERATOR_STATE_FILENAME
    if not path.is_file():
        return {
            "schema": OPERATOR_STATE_SCHEMA,
            "state": "ACTIVE",
            "changed_at": None,
            "changed_by": None,
            "reason": None,
            "operation_action_id": None,
            "history": [],
        }
    payload = read_json_strict(path)
    if not isinstance(payload, dict):
        raise ArtifactContractError(f"operator state must be an object: {path}")
    return validate_operator_state_payload(payload, str(path))


def transition_operator_state(
    case_dir: Path,
    *,
    target_state: str,
    expected_state: str,
    operator: str,
    reason: str,
    operation_action_id: str,
) -> dict[str, Any]:
    transitions = {
        "ACTIVE": {"ON_HOLD", "ARCHIVED"},
        "ON_HOLD": {"ACTIVE", "ARCHIVED"},
        "ARCHIVED": {"ACTIVE"},
    }
    cleaned_reason = reason.strip()
    if target_state not in OPERATOR_STATES or target_state not in transitions.get(
        expected_state, set()
    ):
        raise AtomicValidationError("illegal operator state transition")
    if not cleaned_reason or len(cleaned_reason) > 500:
        raise AtomicValidationError("operator state reason must be 1 to 500 characters")
    if not operator or len(operator) > 128 or not operation_action_id:
        raise AtomicValidationError("operator state actor or action is invalid")
    path = Path(case_dir) / OPERATOR_STATE_FILENAME
    with case_operation_lock(case_dir):
        current = load_operator_state(case_dir)
        if current["state"] != expected_state:
            raise AtomicWriteConflict("operator state changed")
        changed_at = utc_now()
        event = {
            "state": target_state,
            "at": changed_at,
            "by": operator,
            "reason": cleaned_reason,
            "operation_action_id": operation_action_id,
        }
        payload = {
            "schema": OPERATOR_STATE_SCHEMA,
            "state": target_state,
            "changed_at": changed_at,
            "changed_by": operator,
            "reason": cleaned_reason,
            "operation_action_id": operation_action_id,
            "history": [*current["history"], event],
        }
        expected_hash = sha256_file(path) if path.is_file() else None
        atomic_write_json(
            path,
            payload,
            payload_validator=validate_operator_state_payload,
            expected_sha256=expected_hash,
        )
    return payload


def validate_operator_note_payload(
    payload: dict[str, Any], source: str = "<memory>"
) -> dict[str, Any]:
    if payload.get("schema") != OPERATOR_NOTES_SCHEMA:
        raise ArtifactContractError(f"unsupported operator note schema in {source}")
    for key in ("note_id", "created_at", "operator", "note", "operation_action_id"):
        if not isinstance(payload.get(key), str) or not payload[key]:
            raise ArtifactContractError(f"operator note {key} missing in {source}")
    if len(payload["note"]) > 2000:
        raise ArtifactContractError(f"operator note too long in {source}")
    return payload


def append_operator_note(
    case_dir: Path,
    *,
    operator: str,
    note: str,
    operation_action_id: str,
) -> dict[str, Any]:
    cleaned = note.strip()
    if not cleaned or len(cleaned) > 2000:
        raise AtomicValidationError("operator note must be 1 to 2000 characters")
    if not operator or len(operator) > 128 or not operation_action_id:
        raise AtomicValidationError("operator note actor or action is invalid")
    payload = {
        "schema": OPERATOR_NOTES_SCHEMA,
        "note_id": "note_" + uuid.uuid4().hex,
        "created_at": utc_now(),
        "operator": operator,
        "note": cleaned,
        "operation_action_id": operation_action_id,
    }
    with case_operation_lock(case_dir):
        path = Path(case_dir) / OPERATOR_NOTES_DIRNAME / f"{payload['note_id']}.json"
        atomic_write_json(
            path,
            payload,
            payload_validator=validate_operator_note_payload,
            expected_sha256=None,
        )
    return payload


def operator_notes(case_dir: Path) -> list[dict[str, Any]]:
    directory = Path(case_dir) / OPERATOR_NOTES_DIRNAME
    if not directory.is_dir():
        return []
    notes = []
    for path in sorted(directory.glob("note_*.json")):
        payload = read_json_strict(path)
        if not isinstance(payload, dict):
            raise ArtifactContractError(f"operator note must be an object: {path}")
        notes.append(validate_operator_note_payload(payload, str(path)))
    return sorted(notes, key=lambda item: (item["created_at"], item["note_id"]))


def tombstone_opaque_id(case_id: str, deletion_action_id: str) -> str:
    return sha256_bytes(f"{deletion_action_id}\0{case_id}".encode("utf-8"))


def is_case_id_tombstoned(cases_root: Path, case_id: str) -> bool:
    directory = Path(cases_root) / TOMBSTONES_DIRNAME
    if not directory.is_dir():
        return False
    for path in directory.glob("action_*.json"):
        try:
            payload = read_json_strict(path)
        except Exception:
            continue
        action_id = payload.get("deletion_action_id") if isinstance(payload, dict) else None
        if (
            isinstance(action_id, str)
            and payload.get("case_opaque_id") == tombstone_opaque_id(case_id, action_id)
        ):
            return True
    return False


def delete_archived_test_case(
    case_dir: Path,
    *,
    cases_root: Path,
    operator: str,
    reason: str,
    operation_action_id: str,
    previous_revision_hash: str | None,
    fault_hook: Callable[[str, Path], None] | None = None,
) -> tuple[Path, Path]:
    """Move an archived TEST case to recoverable trash and leave a tombstone."""
    case_dir = Path(case_dir)
    cases_root = Path(cases_root)
    cleaned_reason = reason.strip()
    if not cleaned_reason or len(cleaned_reason) > 500:
        raise AtomicValidationError("deletion reason must be 1 to 500 characters")
    if not operation_action_id.startswith("action_"):
        raise AtomicValidationError("deletion action id is invalid")
    with case_operation_lock(case_dir):
        metadata = load_operator_metadata(case_dir / OPERATOR_METADATA_FILENAME)
        if metadata["classification"] != "test":
            raise AtomicValidationError("client or unclassified case deletion is policy blocked")
        if load_operator_state(case_dir)["state"] != "ARCHIVED":
            raise AtomicValidationError("case must be archived before permanent deletion")
        if (case_dir / MUTATION_FILENAME).is_file():
            raise AtomicWriteConflict("active mutation blocks deletion")
        if any((case_dir / name).is_file() for name in ("SEND_REQUESTED", "SENDING", "STUCK")):
            raise AtomicWriteConflict("active or ambiguous delivery blocks deletion")

        intent = {
            "schema": DELETION_INTENT_SCHEMA,
            "case_id": case_dir.name,
            "created_at": utc_now(),
            "operator": operator,
            "classification": "test",
            "reason": cleaned_reason,
            "previous_revision_hash": previous_revision_hash,
            "deletion_action_id": operation_action_id,
            "retention_state": "RECOVERABLE_TRASH",
        }
        atomic_write_json(
            case_dir / DELETION_INTENT_FILENAME,
            intent,
            expected_sha256=None,
        )
        if fault_hook is not None:
            fault_hook("after_deletion_intent", case_dir)

        action_dir = cases_root / TRASH_DIRNAME / operation_action_id
        action_dir.mkdir(parents=True, exist_ok=False, mode=0o700)
        trash_case = action_dir / "case"
        os.replace(case_dir, trash_case)
        fsync_directory(cases_root)
        fsync_directory(action_dir)
        if fault_hook is not None:
            fault_hook("after_trash_move", trash_case)

        tombstone = {
            "schema": TOMBSTONE_SCHEMA,
            "case_opaque_id": tombstone_opaque_id(case_dir.name, operation_action_id),
            "deleted_at": utc_now(),
            "operator": operator,
            "classification": "test",
            "reason": "operator_requested_test_cleanup",
            "previous_revision_hash": previous_revision_hash,
            "deletion_action_id": operation_action_id,
            "retention_state": "RECOVERABLE_TRASH",
        }
        tombstone_path = cases_root / TOMBSTONES_DIRNAME / f"{operation_action_id}.json"
        atomic_write_json(tombstone_path, tombstone, expected_sha256=None)
        if fault_hook is not None:
            fault_hook("after_tombstone", tombstone_path)
        return trash_case, tombstone_path


def load_case_from_payload(payload: dict[str, Any], source: str) -> dict[str, Any]:
    """Adapter exposing the existing P0.3 case validator to atomic writers."""
    return validate_case(payload, source)


def _publication_revision(
    case_sha256: str,
    artifacts: list[dict[str, str]],
    build_input_manifest_sha256: str | None = None,
) -> str:
    body = {
        "case_sha256": case_sha256,
        "artifacts": [
            {"role": item["role"], "filename": item["filename"], "sha256": item["sha256"]}
            for item in artifacts
        ],
    }
    if build_input_manifest_sha256 is not None:
        body["build_input_manifest_sha256"] = build_input_manifest_sha256
    return sha256_bytes(canonical_json_bytes(body))


def _immutable_publication_artifact(case_dir: Path, role: str, source: Path) -> Path:
    content = source.read_bytes()
    digest = sha256_bytes(content)
    suffix = source.suffix.lower()
    safe_role = "".join(char if char.isalnum() or char == "_" else "_" for char in role)
    target = case_dir / f"published_{digest}_{safe_role}{suffix}"
    atomic_write_bytes(target, content, expected_sha256=None)
    return target


def publication_payload(
    case_dir: Path,
    case_path: Path,
    artifacts: list[tuple[str, Path]],
) -> dict[str, Any]:
    case_path = case_path.resolve()
    case_dir = case_dir.resolve()
    load_case(case_path)
    rows = []
    roles = set()
    for role, path in artifacts:
        path = path.resolve()
        if not path.is_file():
            raise AtomicValidationError(f"publication artifact is missing: {path}")
        if role in roles:
            raise AtomicValidationError(f"duplicate publication role: {role}")
        roles.add(role)
        immutable = _immutable_publication_artifact(case_dir, role, path)
        rows.append({"role": role, "filename": immutable.name, "sha256": sha256_file(immutable)})
    # New publications may contain only the customer-facing A4 report.
    # Existing full/list artifacts and their historical manifests stay readable.
    if CLIENT_PUBLICATION_ROLE not in roles:
        raise AtomicValidationError(f"publication requires {CLIENT_PUBLICATION_ROLE}")
    case_hash = sha256_file(case_path)
    build_manifest_hash = None
    build_manifest_path = case_dir / BUILD_INPUT_MANIFEST_FILENAME
    if build_manifest_path.is_file():
        build_manifest = read_json_strict(build_manifest_path)
        if not isinstance(build_manifest, dict):
            raise AtomicValidationError("build input manifest must be an object")
        if build_manifest.get("case_sha256") != case_hash:
            raise AtomicValidationError("build input manifest does not match case.json")
        build_manifest_hash = sha256_file(build_manifest_path)
    payload = {
        "schema": PUBLICATION_SCHEMA,
        "revision": _publication_revision(case_hash, rows, build_manifest_hash),
        "case_file": case_path.name,
        "case_sha256": case_hash,
        "artifacts": rows,
        "committed_at": utc_now(),
    }
    if build_manifest_hash is not None:
        payload["build_input_manifest"] = BUILD_INPUT_MANIFEST_FILENAME
        payload["build_input_manifest_sha256"] = build_manifest_hash
    return payload


def validate_publication_payload(
    payload: dict[str, Any], source: str = "<memory>"
) -> dict[str, Any]:
    if payload.get("schema") != PUBLICATION_SCHEMA:
        raise ArtifactContractError(f"unsupported publication schema in {source}")
    required = ("revision", "case_file", "case_sha256", "artifacts", "committed_at")
    if any(key not in payload for key in required):
        raise ArtifactContractError(f"incomplete publication manifest in {source}")
    if not isinstance(payload["artifacts"], list) or not payload["artifacts"]:
        raise ArtifactContractError(f"publication artifacts must be a nonempty list in {source}")
    for item in payload["artifacts"]:
        if not isinstance(item, dict) or not all(
            isinstance(item.get(key), str) for key in ("role", "filename", "sha256")
        ):
            raise ArtifactContractError(f"invalid publication artifact row in {source}")
    build_manifest_hash = payload.get("build_input_manifest_sha256")
    if build_manifest_hash is not None and not isinstance(build_manifest_hash, str):
        raise ArtifactContractError(f"invalid build input manifest hash in {source}")
    expected = _publication_revision(
        payload["case_sha256"], payload["artifacts"], build_manifest_hash
    )
    if payload["revision"] != expected:
        raise ArtifactContractError(f"publication revision checksum mismatch in {source}")
    return payload


def _approval_event_path(case_dir: Path, approval_id: str, status: str, token: str) -> Path:
    return case_dir / APPROVAL_HISTORY_DIRNAME / f"{approval_id}.{status}.{token}.json"


def approval_history(case_dir: Path) -> list[dict[str, Any]]:
    root = case_dir / APPROVAL_HISTORY_DIRNAME
    if not root.is_dir():
        return []
    rows = []
    for path in sorted(root.glob("*.json")):
        payload = read_json_strict(path)
        if isinstance(payload, dict):
            rows.append(payload)
    return rows


def _record_approval_event(
    case_dir: Path,
    approval: dict[str, Any],
    *,
    status: str,
    at: str,
    superseded_by_revision: str | None = None,
) -> None:
    approval_id = approval.get("approval_id")
    if not isinstance(approval_id, str) or not approval_id:
        approval_id = "approval_legacy_" + sha256_file(case_dir / "APPROVED")[:24]
    payload = {
        "schema": "agro.approval-event/v1.0",
        "approval_id": approval_id,
        "status": status,
        "case_revision": approval["case_revision"],
        "artifact": approval["artifact"],
        "artifact_sha256": approval["artifact_sha256"],
        "operator": approval.get("approved_by"),
        "recorded_at": at,
        "operation_action_id": approval.get("operation_action_id"),
    }
    payload.update(_policy_context(approval))
    if superseded_by_revision is not None:
        payload["superseded_by_revision"] = superseded_by_revision
    token = sha256_bytes(canonical_json_bytes(payload))[:24]
    atomic_write_json(
        _approval_event_path(case_dir, approval_id, status, token),
        payload,
        expected_sha256=None,
    )


def _supersede_active_approval(case_dir: Path, new_revision: str) -> None:
    approval_path = case_dir / "APPROVED"
    if not approval_path.is_file():
        return
    approval = load_workflow_marker(approval_path, "approved")
    if approval.get("case_revision") == new_revision:
        return
    _record_approval_event(
        case_dir,
        approval,
        status="superseded",
        at=utc_now(),
        superseded_by_revision=new_revision,
    )
    atomic_unlink(case_dir / "SEND_REQUESTED")
    atomic_unlink(approval_path)


@timed("publication")
def _write_publication_manifest_locked(
    case_dir: Path,
    case_path: Path,
    artifacts: list[tuple[str, Path]],
) -> dict[str, Any]:
    payload = publication_payload(case_dir, case_path, artifacts)
    existing = load_publication(case_dir, verify_files=False)
    if existing is not None and existing.get("revision") == payload["revision"]:
        return existing
    for marker in ("SENDING", "STUCK", "SENT"):
        if (case_dir / marker).is_file():
            raise AtomicWriteConflict(
                f"cannot replace publication while delivery marker {marker} exists"
            )
    atomic_write_json(
        case_dir / PUBLICATION_FILENAME,
        payload,
        payload_validator=validate_publication_payload,
    )
    _supersede_active_approval(case_dir, payload["revision"])
    return payload


def write_publication_manifest(
    case_dir: Path,
    case_path: Path,
    artifacts: list[tuple[str, Path]],
) -> dict[str, Any]:
    with case_operation_lock(case_dir):
        return _write_publication_manifest_locked(case_dir, case_path, artifacts)


def load_publication(case_dir: Path, *, verify_files: bool = True) -> dict[str, Any] | None:
    path = case_dir / PUBLICATION_FILENAME
    if not path.is_file():
        return None
    payload = read_json_strict(path)
    if not isinstance(payload, dict):
        raise ArtifactContractError(f"publication manifest must be an object: {path}")
    validate_publication_payload(payload, str(path))
    if not verify_files:
        return payload
    case_path = case_dir / payload["case_file"]
    if not case_path.is_file() or sha256_file(case_path) != payload["case_sha256"]:
        raise ArtifactContractError(f"publication case hash mismatch: {case_path}")
    for item in payload["artifacts"]:
        artifact = case_dir / item["filename"]
        if not artifact.is_file() or sha256_file(artifact) != item["sha256"]:
            raise ArtifactContractError(f"publication artifact hash mismatch: {artifact}")
    build_manifest_name = payload.get("build_input_manifest")
    build_manifest_hash = payload.get("build_input_manifest_sha256")
    if build_manifest_name is not None or build_manifest_hash is not None:
        if build_manifest_name != BUILD_INPUT_MANIFEST_FILENAME:
            raise ArtifactContractError(f"publication build manifest name mismatch: {path}")
        build_manifest = case_dir / build_manifest_name
        if not build_manifest.is_file() or sha256_file(build_manifest) != build_manifest_hash:
            raise ArtifactContractError(f"publication build manifest hash mismatch: {build_manifest}")
    return payload


def current_case_binding(case_dir: Path) -> dict[str, str]:
    if (case_dir / MUTATION_FILENAME).is_file():
        raise ArtifactContractError(
            f"case has an uncommitted mutation: {case_dir / MUTATION_FILENAME}"
        )
    case_path = case_dir / "case.json"
    load_case(case_path)
    publication = load_publication(case_dir)
    if publication is not None:
        # R10-H4B: клиенту уходит одностраничный отчёт. Старые публикации роли
        # report_pdf не содержат – для них клиентским артефактом остаётся
        # прежнее заключение, иначе их нельзя было бы ни одобрить, ни сверить.
        client_role = CLIENT_PUBLICATION_ROLE if any(
            row["role"] == CLIENT_PUBLICATION_ROLE for row in publication["artifacts"]
        ) else LEGACY_CLIENT_PUBLICATION_ROLE
        pdf_rows = [row for row in publication["artifacts"] if row["role"] == client_role]
        if len(pdf_rows) != 1:
            raise ArtifactContractError(f"publication must contain exactly one {client_role}")
        pdf = pdf_rows[0]
        revision = publication["revision"]
        case_hash = publication["case_sha256"]
    else:
        pdfs = sorted(case_dir.glob("*_zakluchenie.pdf"))
        if len(pdfs) != 1:
            raise ArtifactContractError("case requires exactly one conclusion PDF before approval")
        pdf = {"filename": pdfs[0].name, "sha256": sha256_file(pdfs[0])}
        case_hash = sha256_file(case_path)
        revision = case_hash
    return {
        "case_revision": revision,
        "case_sha256": case_hash,
        "artifact": pdf["filename"],
        "artifact_sha256": pdf["sha256"],
    }


def validate_workflow_marker(
    payload: dict[str, Any], source: str = "<memory>", expected_kind: str | None = None
) -> dict[str, Any]:
    if payload.get("schema") != WORKFLOW_SCHEMA:
        raise ArtifactContractError(f"unsupported workflow marker schema in {source}")
    kind = payload.get("kind")
    if kind not in {"approved", "send_requested", "sending", "sent", "stuck"}:
        raise ArtifactContractError(f"invalid workflow marker kind in {source}")
    if expected_kind is not None and kind != expected_kind:
        raise ArtifactContractError(f"workflow marker kind mismatch in {source}")
    binding_keys = ("case_revision", "case_sha256", "artifact", "artifact_sha256")
    if any(not isinstance(payload.get(key), str) or not payload[key] for key in binding_keys):
        raise ArtifactContractError(f"workflow marker lacks revision binding in {source}")
    if kind in {"sending", "sent"} and not isinstance(payload.get("attempt_id"), str):
        raise ArtifactContractError(f"delivery marker lacks attempt_id in {source}")
    delivery_policy = payload.get("delivery_policy")
    classification = payload.get("classification")
    if delivery_policy is not None or classification is not None:
        expected_classification = {
            CLIENT_DELIVERY_POLICY: "client",
            TEST_OWNER_ONLY_POLICY: "test",
        }.get(delivery_policy)
        if expected_classification is None or classification != expected_classification:
            raise ArtifactContractError(f"workflow delivery policy mismatch in {source}")
        if delivery_policy == TEST_OWNER_ONLY_POLICY:
            destination = payload.get("destination_reference")
            if (
                not isinstance(destination, str)
                or not re_fullmatch_max_reference(destination)
            ):
                raise ArtifactContractError(
                    f"TEST_OWNER_ONLY destination binding missing in {source}"
                )
        if kind != "approved" and not isinstance(payload.get("approval_id"), str):
            raise ArtifactContractError(
                f"policy-aware delivery marker lacks approval_id in {source}"
            )
    return payload


def re_fullmatch_max_reference(value: str) -> bool:
    prefix = "max_user_id:"
    return value.startswith(prefix) and value[len(prefix):].isdigit()


def originating_recipient_reference(case_dir: Path) -> str | None:
    path = Path(case_dir) / "intake.md"
    if not path.is_file() or path.is_symlink():
        return None
    try:
        lines = path.read_text(encoding="utf-8").splitlines()
    except (OSError, UnicodeDecodeError):
        return None
    values = []
    for line in lines:
        key, separator, value = line.partition(":")
        if separator and key.strip() == "max_user_id" and value.strip().isdigit():
            values.append(value.strip())
    if len(values) != 1:
        return None
    return f"max_user_id:{values[0]}"


def _policy_context(approval: dict[str, Any]) -> dict[str, str]:
    keys = ("approval_id", "classification", "delivery_policy", "destination_reference")
    context={key: approval[key] for key in keys if isinstance(approval.get(key), str) and approval[key]}
    if approval.get('approval_method') in {'automatic-v63','automatic-showcase'}:
        context.update({k:approval[k] for k in ('approval_method','quality_decision_id','recipient_binding')})
    return context


def validate_delivery_policy(
    case_dir: Path,
    approval: dict[str, Any],
    *,
    recipient_reference: str | None = None,
    _quality_evidence: bool = True,
) -> str:
    """Recheck classification and recipient policy at the spool boundary."""
    if approval.get('approval_method') in {'automatic-v63','automatic-showcase'}:
        from v6.runtime_gate import recipient_binding,read,allowlisted,validate_delivery_evidence
        showcase=approval.get('approval_method')=='automatic-showcase'
        if showcase:
            from showcase_runtime import recipient_binding,read,validate_delivery_evidence
        current=recipient_binding(case_dir)
        decision=read(case_dir)
        import autonomous, client_access
        if client_access.is_client_case(case_dir) and not autonomous.permitted(case_dir,decision or {}):
            raise AtomicValidationError('automatic client policy disabled or not admitted')
        if (current!=approval.get('recipient_binding') or not decision
            or decision.get('status')!='AUTO_APPROVED'
            or decision.get('decision_id')!=approval.get('quality_decision_id')
            or (not showcase and not allowlisted(decision.get('crop'),decision.get('scenario')))
            or (recipient_reference is not None and recipient_reference!=current['recipient'])):
            raise AtomicValidationError('automatic recipient/quality binding changed')
        if _quality_evidence:validate_delivery_evidence(case_dir,decision)
    metadata = load_operator_metadata(Path(case_dir) / OPERATOR_METADATA_FILENAME)
    classification = metadata["classification"]
    policy = approval.get("delivery_policy")
    marker_classification = approval.get("classification")
    if policy == TEST_OWNER_ONLY_POLICY:
        destination = approval.get("destination_reference")
        origin = originating_recipient_reference(case_dir)
        if classification != "test" or marker_classification != "test":
            raise AtomicValidationError(
                "TEST_OWNER_ONLY is valid only for a TEST case"
            )
        if not isinstance(destination, str) or destination != origin:
            raise AtomicValidationError(
                "TEST_OWNER_ONLY destination differs from the originating chat"
            )
        if recipient_reference is not None and recipient_reference != destination:
            raise AtomicValidationError(
                "TEST_OWNER_ONLY cannot target another recipient"
            )
        return TEST_OWNER_ONLY_POLICY
    if policy not in {None, CLIENT_DELIVERY_POLICY}:
        raise AtomicValidationError("unknown delivery policy")
    if classification != "client" or marker_classification not in {None, "client"}:
        raise AtomicValidationError("CLIENT delivery requires a CLIENT case")
    return CLIENT_DELIVERY_POLICY


def load_workflow_marker(path: Path, expected_kind: str) -> dict[str, Any]:
    payload = read_json_strict(path)
    if not isinstance(payload, dict):
        raise ArtifactContractError(f"workflow marker must be an object: {path}")
    return validate_workflow_marker(payload, str(path), expected_kind)


def marker_matches_current(case_dir: Path, marker: dict[str, Any]) -> bool:
    current = current_case_binding(case_dir)
    return all(marker.get(key) == value for key, value in current.items())


def _write_approval_locked(
    case_dir: Path,
    *,
    expected_revision: str | None = None,
    expected_artifact_sha256: str | None = None,
    approved_by: str | None = None,
    delivery_mode: str = "automatic",
    operation_action_id: str | None = None,
) -> dict[str, Any]:
    if delivery_mode != "operator_hold":
        raise AtomicValidationError("new approvals must use operator_hold delivery mode")
    if not approved_by or not operation_action_id:
        raise AtomicValidationError("approval requires operator and audit action provenance")
    metadata_path = case_dir / OPERATOR_METADATA_FILENAME
    if not metadata_path.is_file():
        raise AtomicValidationError("case classification is required before approval")
    metadata = load_operator_metadata(metadata_path)
    if metadata["classification"] != "client":
        raise AtomicValidationError("only a CLIENT case can be approved for delivery")
    current = current_case_binding(case_dir)
    if load_publication(case_dir) is None:
        raise AtomicValidationError("approval requires a committed publication")
    if expected_revision is not None and current["case_revision"] != expected_revision:
        raise AtomicWriteConflict("case revision changed before approval")
    if (
        expected_artifact_sha256 is not None
        and current["artifact_sha256"] != expected_artifact_sha256
    ):
        raise AtomicWriteConflict("approved PDF changed before approval")
    approval_path = case_dir / "APPROVED"
    if approval_path.is_file():
        existing = load_workflow_marker(approval_path, "approved")
        same_binding = all(
            existing.get(key) == current[key]
            for key in ("case_revision", "case_sha256", "artifact", "artifact_sha256")
        )
        if same_binding and existing.get("delivery_mode", "automatic") == delivery_mode:
            return existing
        raise AtomicWriteConflict("a different approval already exists")
    payload = {
        "schema": WORKFLOW_SCHEMA,
        "kind": "approved",
        "approval_id": "approval_" + uuid.uuid4().hex,
        **current,
        "classification": "client",
        "delivery_policy": CLIENT_DELIVERY_POLICY,
        "approved_at": utc_now(),
        "approved_by": approved_by,
        "delivery_mode": delivery_mode,
        "operation_action_id": operation_action_id,
    }
    _record_approval_event(
        case_dir,
        payload,
        status="approved",
        at=payload["approved_at"],
    )
    atomic_write_json(
        approval_path,
        payload,
        payload_validator=lambda value, source: validate_workflow_marker(
            value, source, "approved"
        ),
        expected_sha256=None,
    )
    return payload


def _write_test_owner_approval_locked(
    case_dir: Path,
    *,
    expected_revision: str,
    expected_artifact_sha256: str,
    approved_by: str,
    authenticated_admin_operator: str,
    destination_reference: str,
    trusted_owner_reference: str,
    operation_action_id: str,
) -> dict[str, Any]:
    if not approved_by or approved_by != authenticated_admin_operator:
        raise AtomicValidationError(
            "TEST_OWNER_ONLY approval requires the configured authenticated operator"
        )
    origin = originating_recipient_reference(case_dir)
    if (
        not origin
        or destination_reference != origin
        or trusted_owner_reference != origin
    ):
        raise AtomicValidationError(
            "TEST_OWNER_ONLY destination must be the exact originating owner chat"
        )
    metadata = load_operator_metadata(case_dir / OPERATOR_METADATA_FILENAME)
    if metadata["classification"] != "test":
        raise AtomicValidationError("TEST_OWNER_ONLY requires TEST classification")
    if load_operator_state(case_dir)["state"] != "ACTIVE":
        raise AtomicWriteConflict("operator state blocks approval")
    if any((case_dir / name).is_file() for name in ("SENT", "SENDING", "STUCK")):
        raise AtomicWriteConflict("active, sent or ambiguous delivery blocks approval")
    current = current_case_binding(case_dir)
    if load_publication(case_dir) is None:
        raise AtomicValidationError("approval requires a committed publication")
    if current["case_revision"] != expected_revision:
        raise AtomicWriteConflict("case revision changed before approval")
    if current["artifact_sha256"] != expected_artifact_sha256:
        raise AtomicWriteConflict("approved PDF changed before approval")
    approval_path = case_dir / "APPROVED"
    if approval_path.is_file():
        existing = load_workflow_marker(approval_path, "approved")
        if all(
            existing.get(key) == value
            for key, value in {
                **current,
                "classification": "test",
                "delivery_policy": TEST_OWNER_ONLY_POLICY,
                "destination_reference": destination_reference,
                "approved_by": approved_by,
            }.items()
        ):
            return existing
        raise AtomicWriteConflict("a different approval already exists")
    payload = {
        "schema": WORKFLOW_SCHEMA,
        "kind": "approved",
        "approval_id": "approval_" + uuid.uuid4().hex,
        **current,
        "classification": "test",
        "delivery_policy": TEST_OWNER_ONLY_POLICY,
        "destination_reference": destination_reference,
        "approved_at": utc_now(),
        "approved_by": approved_by,
        "delivery_mode": "operator_hold",
        "operation_action_id": operation_action_id,
    }
    _record_approval_event(
        case_dir,
        payload,
        status="approved",
        at=payload["approved_at"],
    )
    atomic_write_json(
        approval_path,
        payload,
        payload_validator=lambda value, source: validate_workflow_marker(
            value, source, "approved"
        ),
        expected_sha256=None,
    )
    return payload


@timed("approval")
def write_test_owner_approval(
    case_dir: Path,
    *,
    expected_revision: str,
    expected_artifact_sha256: str,
    approved_by: str,
    authenticated_admin_operator: str,
    destination_reference: str,
    trusted_owner_reference: str,
    operation_action_id: str,
) -> dict[str, Any]:
    with case_operation_lock(case_dir):
        return _write_test_owner_approval_locked(
            case_dir,
            expected_revision=expected_revision,
            expected_artifact_sha256=expected_artifact_sha256,
            approved_by=approved_by,
            authenticated_admin_operator=authenticated_admin_operator,
            destination_reference=destination_reference,
            trusted_owner_reference=trusted_owner_reference,
            operation_action_id=operation_action_id,
        )


@timed("approval")
def write_approval(
    case_dir: Path,
    *,
    expected_revision: str | None = None,
    expected_artifact_sha256: str | None = None,
    approved_by: str | None = None,
    delivery_mode: str = "operator_hold",
    operation_action_id: str | None = None,
) -> dict[str, Any]:
    with case_operation_lock(case_dir):
        return _write_approval_locked(
            case_dir,
            expected_revision=expected_revision,
            expected_artifact_sha256=expected_artifact_sha256,
            approved_by=approved_by,
            delivery_mode=delivery_mode,
            operation_action_id=operation_action_id,
        )


def _write_send_request_locked(
    case_dir: Path,
    approval: dict[str, Any],
    *,
    requested_by: str,
    expected_revision: str,
    operation_action_id: str | None = None,
) -> dict[str, Any]:
    if approval.get("delivery_mode") != "operator_hold":
        raise AtomicValidationError("approval is not waiting for an operator send request")
    policy = validate_delivery_policy(case_dir, approval)
    if not requested_by or not operation_action_id:
        raise AtomicValidationError("send request requires operator and audit provenance")
    if policy == TEST_OWNER_ONLY_POLICY and requested_by != approval.get("approved_by"):
        raise AtomicValidationError(
            "TEST_OWNER_ONLY send must be requested by the approving operator"
        )
    if any((case_dir / name).is_file() for name in ("SENT", "SENDING", "STUCK")):
        raise AtomicWriteConflict("delivery state blocks a new send request")
    if approval.get("case_revision") != expected_revision:
        raise AtomicWriteConflict("approval revision differs from the expected revision")
    if not marker_matches_current(case_dir, approval):
        raise AtomicWriteConflict("approval no longer matches the committed publication")
    path = case_dir / "SEND_REQUESTED"
    if path.is_file():
        existing = load_workflow_marker(path, "send_requested")
        if all(
            existing.get(key) == approval.get(key)
            for key in ("case_revision", "case_sha256", "artifact", "artifact_sha256")
        ):
            return existing
        raise AtomicWriteConflict("a send request for another revision already exists")
    payload = {
        "schema": WORKFLOW_SCHEMA,
        "kind": "send_requested",
        **{
            key: approval[key]
            for key in ("case_revision", "case_sha256", "artifact", "artifact_sha256")
        },
        **_policy_context(approval),
        "request_id": "send_request_" + uuid.uuid4().hex,
        "requested_at": utc_now(),
        "requested_by": requested_by,
        "operation_action_id": operation_action_id,
    }
    atomic_write_json(
        path,
        payload,
        payload_validator=lambda value, source: validate_workflow_marker(
            value, source, "send_requested"
        ),
        expected_sha256=None,
    )
    return payload


def write_send_request(
    case_dir: Path,
    approval: dict[str, Any],
    *,
    requested_by: str,
    expected_revision: str,
    operation_action_id: str | None = None,
) -> dict[str, Any]:
    with case_operation_lock(case_dir):
        return _write_send_request_locked(
            case_dir,
            approval,
            requested_by=requested_by,
            expected_revision=expected_revision,
            operation_action_id=operation_action_id,
        )


@timed("approval")
def write_test_owner_approval_and_send_request(
    case_dir: Path,
    *,
    expected_revision: str,
    expected_artifact_sha256: str,
    approved_by: str,
    authenticated_admin_operator: str,
    destination_reference: str,
    trusted_owner_reference: str,
    operation_action_id: str,
) -> tuple[dict[str, Any], dict[str, Any]]:
    """Persist the exact TEST approval and send request under one case lock.

    The two files remain individually durable. If the process stops after the
    approval write, repeating this exact command reuses that approval and
    completes the send request without creating another approval or delivery.
    """
    with case_operation_lock(case_dir):
        approval = _write_test_owner_approval_locked(
            case_dir,
            expected_revision=expected_revision,
            expected_artifact_sha256=expected_artifact_sha256,
            approved_by=approved_by,
            authenticated_admin_operator=authenticated_admin_operator,
            destination_reference=destination_reference,
            trusted_owner_reference=trusted_owner_reference,
            operation_action_id=operation_action_id,
        )
        send_request = _write_send_request_locked(
            case_dir,
            approval,
            requested_by=approved_by,
            expected_revision=expected_revision,
            operation_action_id=operation_action_id,
        )
        return approval, send_request


def write_sending(case_dir: Path, approval: dict[str, Any]) -> dict[str, Any]:
    raise AtomicValidationError("recipient_reference is required for a delivery attempt")


def _delivery_attempt_path(case_dir: Path, attempt_id: str) -> Path:
    return case_dir / DELIVERY_HISTORY_DIRNAME / f"{attempt_id}.json"


def load_delivery_attempt(case_dir: Path, attempt_id: str) -> dict[str, Any]:
    path = _delivery_attempt_path(case_dir, attempt_id)
    payload = read_json_strict(path)
    if not isinstance(payload, dict) or payload.get("attempt_id") != attempt_id:
        raise ArtifactContractError(f"invalid delivery attempt record: {path}")
    if not isinstance(payload.get("events"), list) or not payload["events"]:
        raise ArtifactContractError(f"delivery attempt lacks events: {path}")
    return payload


def _append_delivery_event(
    case_dir: Path,
    attempt_id: str,
    *,
    category: str,
    reason: str | None = None,
    provider_metadata: dict[str, Any] | None = None,
    operator: str | None = None,
    operation_action_id: str | None = None,
) -> dict[str, Any]:
    path = _delivery_attempt_path(case_dir, attempt_id)
    expected = sha256_file(path)
    attempt = load_delivery_attempt(case_dir, attempt_id)
    event = {
        "category": category,
        "recorded_at": utc_now(),
        "reason": reason,
        "provider_metadata": provider_metadata or {},
        "operator": operator,
        "operation_action_id": operation_action_id,
    }
    if attempt["events"][-1].get("category") == category and all(
        attempt["events"][-1].get(key) == event.get(key)
        for key in ("reason", "provider_metadata", "operator", "operation_action_id")
    ):
        return attempt
    attempt["events"].append(event)
    atomic_write_json(path, attempt, expected_sha256=expected)
    return attempt


def prepare_delivery_attempt(
    case_dir: Path,
    approval: dict[str, Any],
    *,
    recipient_reference: str,
    operation_action_id: str | None = None,
) -> tuple[dict[str, Any], Path]:
    with case_operation_lock(case_dir):
        if load_operator_state(case_dir)["state"] != "ACTIVE":
            raise AtomicWriteConflict("operator state blocks delivery")
        if not recipient_reference:
            raise AtomicValidationError("delivery attempt requires recipient reference")
        validate_workflow_marker(approval, "<approval>", "approved")
        policy = validate_delivery_policy(
            case_dir,
            approval,
            recipient_reference=recipient_reference,
        )
        if policy == TEST_OWNER_ONLY_POLICY:
            send_request = load_workflow_marker(
                case_dir / "SEND_REQUESTED", "send_requested"
            )
            if any(
                send_request.get(key) != approval.get(key)
                for key in (
                    "case_revision",
                    "case_sha256",
                    "artifact",
                    "artifact_sha256",
                    "approval_id",
                    "classification",
                    "delivery_policy",
                    "destination_reference",
                )
            ):
                raise AtomicValidationError(
                    "TEST_OWNER_ONLY delivery requires its exact operator send request"
                )
        if not marker_matches_current(case_dir, approval):
            raise AtomicWriteConflict("approval no longer matches the committed publication")
        if (case_dir / "SENT").is_file():
            raise AtomicWriteConflict("delivery is already confirmed")
        if (case_dir / "STUCK").is_file() or (case_dir / "SENDING").is_file():
            raise AtomicWriteConflict("an active or ambiguous delivery attempt already exists")
        source = case_dir / approval["artifact"]
        content = source.read_bytes()
        if sha256_bytes(content) != approval["artifact_sha256"]:
            raise AtomicWriteConflict("approved PDF bytes changed before delivery")
        delivery_artifact = case_dir / f"delivery_{approval['artifact_sha256']}.pdf"
        atomic_write_bytes(delivery_artifact, content, expected_sha256=None)
        attempt_id = "delivery_" + uuid.uuid4().hex
        started_at = utc_now()
        attempt = {
            "schema": "agro.delivery-attempt/v1.0",
            "attempt_id": attempt_id,
            "approval_id": approval.get("approval_id"),
            **{key: approval[key] for key in (
                "case_revision", "case_sha256", "artifact", "artifact_sha256"
            )},
            **_policy_context(approval),
            "delivery_artifact": delivery_artifact.name,
            "recipient_reference": recipient_reference,
            "started_at": started_at,
            "operation_action_id": operation_action_id,
            "events": [{
                "category": "STARTED",
                "recorded_at": started_at,
                "reason": None,
                "provider_metadata": {},
                "operator": None,
                "operation_action_id": operation_action_id,
            }],
        }
        sending = {
            "schema": WORKFLOW_SCHEMA,
            "kind": "sending",
            **{key: attempt[key] for key in (
                "case_revision", "case_sha256", "artifact", "artifact_sha256"
            )},
            "approval_id": approval.get("approval_id"),
            **_policy_context(approval),
            "attempt_id": attempt_id,
            "delivery_artifact": delivery_artifact.name,
            "recipient_reference": recipient_reference,
            "started_at": started_at,
            "operation_action_id": operation_action_id,
        }
        atomic_write_json(
            case_dir / "SENDING",
            sending,
            payload_validator=lambda value, source_name: validate_workflow_marker(
                value, source_name, "sending"
            ),
            expected_sha256=None,
        )
        atomic_write_json(
            _delivery_attempt_path(case_dir, attempt_id),
            attempt,
            expected_sha256=None,
        )
        return sending, delivery_artifact


def record_delivery_outcome(
    case_dir: Path,
    sending: dict[str, Any],
    category: str,
    *,
    reason: str | None = None,
    provider_metadata: dict[str, Any] | None = None,
    operator: str | None = None,
    operation_action_id: str | None = None,
) -> dict[str, Any]:
    return _append_delivery_event(
        case_dir,
        sending["attempt_id"],
        category=category,
        reason=reason,
        provider_metadata=provider_metadata,
        operator=operator,
        operation_action_id=operation_action_id,
    )


def write_sent(case_dir: Path, sending: dict[str, Any], mid: Any) -> dict[str, Any]:
    payload = {
        **sending,
        "kind": "sent",
        "sent_at": utc_now(),
        "mid": mid,
    }
    record_delivery_outcome(
        case_dir,
        sending,
        "DELIVERED_CONFIRMED",
        provider_metadata={"message_id": mid} if mid is not None else {},
    )
    atomic_write_json(
        case_dir / "SENT",
        payload,
        payload_validator=lambda value, source: validate_workflow_marker(
            value, source, "sent"
        ),
        expected_sha256=None,
    )
    return payload


def mark_delivery_confirmed(
    case_dir: Path,
    *,
    attempt_id: str,
    expected_revision: str,
    expected_artifact_sha256: str,
    operator: str,
    reason: str,
    operation_action_id: str,
) -> dict[str, Any]:
    with case_operation_lock(case_dir):
        if not reason.strip():
            raise AtomicValidationError("delivery reconciliation requires a reason")
        sending = load_workflow_marker(case_dir / "SENDING", "sending")
        stuck = load_workflow_marker(case_dir / "STUCK", "stuck")
        if sending["attempt_id"] != attempt_id:
            raise AtomicWriteConflict("delivery attempt changed before reconciliation")
        if sending["case_revision"] != expected_revision:
            raise AtomicWriteConflict("delivery revision changed before reconciliation")
        if sending["artifact_sha256"] != expected_artifact_sha256:
            raise AtomicWriteConflict("delivery artifact changed before reconciliation")
        if stuck.get("attempt_id") not in {None, attempt_id}:
            raise AtomicWriteConflict("STUCK marker belongs to another delivery attempt")
        if stuck.get("category") not in {
            "delivery_ambiguous",
            "delivery_timeout_ambiguous",
            "sent_commit_failed",
        }:
            raise AtomicValidationError("this delivery state cannot be marked delivered")
        sent = {
            **sending,
            "kind": "sent",
            "sent_at": utc_now(),
            "mid": None,
            "confirmation_method": "operator_reconciliation",
            "confirmed_by": operator,
            "confirmation_reason": reason.strip(),
            "operation_action_id": operation_action_id,
        }
        atomic_write_json(
            case_dir / "SENT",
            sent,
            payload_validator=lambda value, source: validate_workflow_marker(
                value, source, "sent"
            ),
            expected_sha256=None,
        )
        record_delivery_outcome(
            case_dir,
            sending,
            "DELIVERED_CONFIRMED",
            reason=reason.strip(),
            operator=operator,
            operation_action_id=operation_action_id,
        )
        atomic_unlink(case_dir / "SENDING")
        atomic_unlink(case_dir / "STUCK")
        atomic_unlink(case_dir / "SEND_REQUESTED")
        return sent


def write_stuck(
    case_dir: Path,
    reason: str,
    *,
    binding: dict[str, Any] | None = None,
    category: str = "delivery_blocked",
) -> dict[str, Any]:
    binding = binding or current_case_binding(case_dir)
    payload = {
        "schema": WORKFLOW_SCHEMA,
        "kind": "stuck",
        **{key: binding[key] for key in (
            "case_revision", "case_sha256", "artifact", "artifact_sha256"
        )},
        "category": category,
        "reason": reason,
        "detected_at": utc_now(),
    }
    if isinstance(binding.get("attempt_id"), str):
        payload["attempt_id"] = binding["attempt_id"]
    if isinstance(binding.get("approval_id"), str):
        payload["approval_id"] = binding["approval_id"]
    payload.update(_policy_context(binding))
    atomic_write_json(
        case_dir / "STUCK",
        payload,
        payload_validator=lambda value, source: validate_workflow_marker(
            value, source, "stuck"
        ),
    )
    return payload


def begin_case_mutation(case_dir: Path, operation: str) -> dict[str, Any]:
    payload = {
        "schema": MUTATION_SCHEMA,
        "mutation_id": "mutation_" + uuid.uuid4().hex,
        "operation": operation,
        "started_at": utc_now(),
    }
    atomic_write_json(case_dir / MUTATION_FILENAME, payload, expected_sha256=None)
    return payload


def finish_case_mutation(case_dir: Path) -> None:
    atomic_unlink(case_dir / MUTATION_FILENAME)


def _issue(
    case_dir: Path,
    severity: str,
    code: str,
    artifact: Path | str,
    detail: str,
    action: str,
) -> StateIssue:
    name = artifact.name if isinstance(artifact, Path) else artifact
    return StateIssue(severity, code, case_dir.name, name, detail, action)


def validate_case_state(case_dir: Path, *, _quality_evidence: bool = True) -> list[StateIssue]:
    issues: list[StateIssue] = []
    if (case_dir / MUTATION_FILENAME).is_file():
        issues.append(_issue(
            case_dir, "CRITICAL", "interrupted_mutation", MUTATION_FILENAME,
            "case mutation started but did not commit",
            "inspect changed inputs and either finish manually or quarantine evidence",
        ))
    if (case_dir / DELETION_INTENT_FILENAME).is_file():
        issues.append(_issue(
            case_dir, "CRITICAL", "interrupted_deletion", DELETION_INTENT_FILENAME,
            "deletion intent exists while the case remains active",
            "preserve evidence and complete or cancel the controlled deletion explicitly",
        ))

    assembly_path = case_dir / "assembly.json"
    if assembly_path.is_file():
        try:
            assembly = read_json_strict(assembly_path)
            media_snapshot = assembly.get("media_invariants") if isinstance(assembly, dict) else None
            if isinstance(media_snapshot, dict):
                from media_retention import MEDIA_INVARIANTS_SCHEMA, validate_media_invariants

                if media_snapshot.get("schema") != MEDIA_INVARIANTS_SCHEMA:
                    raise ArtifactContractError("assembly media invariant schema is invalid")
                validate_media_invariants(
                    case_dir,
                    expected_photos=int(assembly.get("photos", 0)),
                    expected_voice=int(assembly.get("voice", 0)),
                )
        except Exception as exc:
            issues.append(_issue(
                case_dir,
                "CRITICAL",
                "media_invariants_invalid",
                assembly_path,
                str(exc),
                "block privacy, provider execution, publication and delivery",
            ))

    for path in sorted(case_dir.rglob("*")):
        if not path.is_file():
            continue
        if is_atomic_temporary(path):
            issues.append(_issue(
                case_dir, "HIGH", "abandoned_temp", path,
                "atomic temporary artifact remained after interruption",
                "keep as evidence, compare with final and quarantine explicitly",
            ))
            continue
        if path.suffix != ".json" and path.name not in WORKFLOW_MARKERS:
            continue
        if "llm_attempts" in path.parts and path.suffix == ".json":
            loader = None
        else:
            loader = TYPED_LOADERS.get(path.name)
            # Legacy translated case artifacts (for example case_en.json) live
            # only at the case root. Nested A-side boundary metadata such as
            # remote_jobs/case_operation_identity.json is generic JSON and must
            # never be parsed as the final Case contract merely by its prefix.
            if (
                loader is None
                and path.parent == case_dir
                and path.name.startswith("case_")
                and path.suffix == ".json"
            ):
                loader = load_case
        try:
            if path.name in WORKFLOW_MARKERS:
                expected = path.name.lower()
                load_workflow_marker(path, expected)
            elif path.name == OPERATOR_METADATA_FILENAME:
                load_operator_metadata(path)
            elif path.name == OPERATOR_STATE_FILENAME:
                payload = read_json_strict(path)
                if not isinstance(payload, dict):
                    raise ArtifactContractError("operator state must be an object")
                validate_operator_state_payload(payload, str(path))
            elif OPERATOR_NOTES_DIRNAME in path.parts and path.name.startswith("note_"):
                payload = read_json_strict(path)
                if not isinstance(payload, dict):
                    raise ArtifactContractError("operator note must be an object")
                validate_operator_note_payload(payload, str(path))
            elif loader is not None:
                loader(path)
            else:
                read_json_strict(path)
        except Exception as exc:
            code = "legacy_unbound_marker" if path.name in WORKFLOW_MARKERS else "corrupt_json"
            severity = "HIGH" if code == "legacy_unbound_marker" else "CRITICAL"
            action = (
                "reapprove exact publication before delivery"
                if code == "legacy_unbound_marker"
                else "do not infer defaults, quarantine explicitly and restore from evidence"
            )
            issues.append(_issue(case_dir, severity, code, path, str(exc), action))

    publication_path = case_dir / PUBLICATION_FILENAME
    if publication_path.is_file():
        try:
            load_publication(case_dir)
        except Exception as exc:
            issues.append(_issue(
                case_dir, "CRITICAL", "publication_incomplete", publication_path,
                str(exc), "rerender all outputs and commit a new publication manifest",
            ))

    approval_path = case_dir / "APPROVED"
    approval = None
    if approval_path.is_file():
        try:
            approval = load_workflow_marker(approval_path, "approved")
            if not marker_matches_current(case_dir, approval):
                raise ArtifactContractError("approval binding differs from current publication")
        except Exception as exc:
            if not any(issue.artifact == "APPROVED" for issue in issues):
                issues.append(_issue(
                    case_dir, "CRITICAL", "approval_binding_mismatch", approval_path,
                    str(exc), "block delivery and approve the exact current publication again",
                ))

    for marker_name in ("SEND_REQUESTED", "SENDING", "SENT", "STUCK"):
        path = case_dir / marker_name
        if not path.is_file():
            continue
        try:
            marker = load_workflow_marker(path, marker_name.lower())
            if not marker_matches_current(case_dir, marker):
                raise ArtifactContractError("delivery binding differs from current publication")
            if approval is not None:
                comparison_keys = [
                    "case_revision", "case_sha256", "artifact", "artifact_sha256"
                ]
                if approval.get("delivery_policy") is not None:
                    comparison_keys.extend(
                        [
                            "approval_id",
                            "classification",
                            "delivery_policy",
                            "destination_reference",
                        ]
                    )
                if any(
                    marker.get(key) != approval.get(key) for key in comparison_keys
                ):
                    raise ArtifactContractError(
                        "delivery marker differs from approval binding"
                    )
        except Exception as exc:
            if not any(issue.artifact == marker_name for issue in issues):
                issues.append(_issue(
                    case_dir, "CRITICAL", "delivery_binding_mismatch", path,
                    str(exc), "block automatic delivery and reconcile with the recipient",
                ))

    if (case_dir / "SENT").is_file() and not approval_path.is_file():
        issues.append(_issue(
            case_dir, "HIGH", "sent_without_approval", "SENT",
            "delivery result exists without approval evidence",
            "verify historical provenance and do not resend automatically",
        ))
    if (case_dir / "SENT").is_file() and (case_dir / "SENDING").is_file():
        issues.append(_issue(
            case_dir, "HIGH", "sending_residue_after_sent", "SENDING",
            "SENT committed before cleanup of SENDING",
            "verify SENT binding, then remove only the residual SENDING marker",
        ))
    if (case_dir / "SENT").is_file() and (case_dir / "STUCK").is_file():
        issues.append(_issue(
            case_dir, "HIGH", "stuck_residue_after_sent", "STUCK",
            "SENT and unresolved STUCK cannot both be authoritative",
            "verify the exact attempt and reconcile without resending",
        ))

    metadata = None
    try:
        metadata = load_operator_metadata(case_dir / OPERATOR_METADATA_FILENAME)
    except Exception:
        pass
    if any((case_dir / name).is_file() for name in ("SEND_REQUESTED", "SENDING")):
        policy_valid = False
        if approval is not None:
            try:
                validate_delivery_policy(case_dir, approval, _quality_evidence=_quality_evidence)
                policy_valid = True
            except Exception:
                pass
        if metadata is None or not policy_valid:
            issues.append(_issue(
                case_dir, "CRITICAL", "non_client_send_state", "SEND_REQUESTED",
                "active delivery request has no valid CLIENT or TEST_OWNER_ONLY policy",
                "block delivery and reconcile how the policy bypass occurred",
            ))

    active_attempts: list[dict[str, Any]] = []
    history_root = case_dir / DELIVERY_HISTORY_DIRNAME
    if history_root.is_dir():
        for attempt_path in sorted(history_root.glob("*.json")):
            try:
                attempt = read_json_strict(attempt_path)
                if not isinstance(attempt, dict) or not isinstance(attempt.get("events"), list):
                    raise ArtifactContractError("invalid delivery attempt history")
                last_category = attempt["events"][-1].get("category")
                if last_category in {"STARTED", "DELIVERY_AMBIGUOUS", "SENT_COMMIT_FAILED"}:
                    active_attempts.append(attempt)
                artifact = case_dir / str(attempt.get("delivery_artifact", ""))
                if (
                    not artifact.is_file()
                    or sha256_file(artifact) != attempt.get("artifact_sha256")
                ):
                    issues.append(_issue(
                        case_dir, "CRITICAL", "delivery_attempt_artifact_missing",
                        attempt_path,
                        "delivery attempt no longer has its exact approved bytes",
                        "restore exact bytes from publication evidence and do not resend",
                    ))
            except Exception as exc:
                issues.append(_issue(
                    case_dir, "CRITICAL", "delivery_attempt_corrupt", attempt_path,
                    str(exc), "preserve the record and reconcile manually",
                ))
    active_by_binding: dict[tuple[str, str], int] = {}
    for attempt in active_attempts:
        key = (str(attempt.get("case_revision")), str(attempt.get("artifact_sha256")))
        active_by_binding[key] = active_by_binding.get(key, 0) + 1
    if any(count > 1 for count in active_by_binding.values()):
        issues.append(_issue(
            case_dir, "CRITICAL", "multiple_active_delivery_attempts",
            DELIVERY_HISTORY_DIRNAME,
            "more than one unresolved attempt exists for the same logical delivery",
            "reconcile every attempt with the recipient before any new action",
        ))
    sending_path = case_dir / "SENDING"
    if active_attempts and not sending_path.is_file() and not (case_dir / "SENT").is_file():
        issues.append(_issue(
            case_dir, "HIGH", "active_attempt_without_sending", DELIVERY_HISTORY_DIRNAME,
            "unresolved delivery history exists without its active marker",
            "restore the marker from history and reconcile without resending",
        ))
    if sending_path.is_file() and approval is not None:
        try:
            sending = load_workflow_marker(sending_path, "sending")
            if not _delivery_attempt_path(case_dir, sending["attempt_id"]).is_file():
                issues.append(_issue(
                    case_dir, "HIGH", "sending_attempt_history_missing", sending_path,
                    "active SENDING marker has no durable attempt history",
                    "reconstruct evidence from SENDING and reconcile without resending",
                ))
            if sending.get("approval_id") != approval.get("approval_id"):
                issues.append(_issue(
                    case_dir, "CRITICAL", "attempt_references_superseded_approval",
                    sending_path,
                    "active attempt does not reference the current approval",
                    "block delivery and reconcile the exact attempt",
                ))
        except Exception:
            pass

    case_path = case_dir / "case.json"
    if case_path.is_file():
        try:
            case = load_case(case_path)
            for photo in case.get("photos", []):
                source = photo.get("src")
                if isinstance(source, str) and source.startswith("file:"):
                    from urllib.parse import unquote, urlparse
                    referenced = Path(unquote(urlparse(source).path))
                    if not referenced.is_file():
                        issues.append(_issue(
                            case_dir, "HIGH", "missing_referenced_artifact", case_path,
                            f"case photo reference is missing: {referenced.name}",
                            "restore the referenced input or rebuild and review the case",
                        ))
        except Exception:
            pass

    remote_root = case_dir / "remote_jobs"
    if remote_root.is_dir():
        from server_boundary.bundle import (
            OutboundBundleStore,
            verify_clearance,
        )
        from server_boundary.privacy import (
            verify_sanitized_artifact,
            verify_sanitized_media,
        )
        from server_boundary.store import AJobStore

        store = AJobStore(case_dir)
        for job_dir in sorted(remote_root.iterdir()):
            if not job_dir.is_dir() or job_dir.name in {".locks", "_quarantine"}:
                continue
            if job_dir.name.startswith(".jobbuild-"):
                issues.append(_issue(
                    case_dir,
                    "HIGH",
                    "JOB_INITIALIZATION_INCOMPLETE",
                    job_dir.name,
                    "A job staging directory survived interrupted initialization",
                    "quarantine staging and recreate the same logical job",
                ))
                continue
            try:
                mapping = store.load_mapping(job_dir.name)
                store.load_request(job_dir.name)
                remote_job = store.load_remote_job(job_dir.name)
                store.events(job_dir.name)
                if mapping.outbound_bundle_sha256 != remote_job.outbound_bundle.bundle_sha256:
                    raise ArtifactContractError("A job mapping bundle hash mismatch")
                bundle_store = OutboundBundleStore(case_dir)
                bundle = bundle_store.load(mapping.outbound_bundle_sha256)
                clearance = bundle_store.load_clearance(mapping.outbound_bundle_sha256)
                if clearance.clearance_id != mapping.privacy_clearance_id:
                    raise ArtifactContractError("A job mapping clearance mismatch")
                verify_clearance(bundle, clearance)
                for artifact in bundle.input_artifacts:
                    verify_sanitized_artifact(artifact)
                for media in bundle.ordered_media:
                    verify_sanitized_media(media)
            except Exception as exc:
                message = str(exc).lower()
                if "illegal transition" in message:
                    code = "ILLEGAL_TRANSITION"
                elif "bundle" in message and "missing" in message:
                    code = "BUNDLE_MISSING"
                elif "bundle" in message and ("hash" in message or "corrupt" in message):
                    code = "BUNDLE_HASH_MISMATCH"
                elif "clearance" in message and "missing" in message:
                    code = "CLEARANCE_MISSING"
                elif "clearance" in message and "policy" in message:
                    code = "CLEARANCE_POLICY_MISMATCH"
                elif "clearance" in message or "media" in message or "privacy" in message:
                    code = "STALE_OR_INVALID_CLEARANCE"
                else:
                    code = "JOB_INITIALIZATION_INCOMPLETE"
                issues.append(_issue(
                    case_dir,
                    "CRITICAL",
                    code,
                    job_dir.name,
                    str(exc),
                    "preserve evidence and quarantine before logical recreation",
                ))
    return issues


def validate_draft_state(draft_dir: Path) -> list[StateIssue]:
    issues = validate_case_state(draft_dir)
    meta_path = draft_dir / "meta.json"
    hashes_path = draft_dir / "photo_hashes.json"
    try:
        meta = read_json_strict(meta_path) if meta_path.is_file() else {}
        photos_dir = draft_dir / "photos"
        photo_count = sum(1 for path in photos_dir.iterdir() if path.is_file()) \
            if photos_dir.is_dir() else 0
        if isinstance(meta, dict) and meta.get("photos", 0) != photo_count:
            issues.append(_issue(
                draft_dir, "HIGH", "draft_count_mismatch", meta_path,
                f"meta photos={meta.get('photos', 0)}, files={photo_count}",
                "inspect the interrupted intake and reconcile without deleting evidence",
            ))
        if hashes_path.is_file():
            hashes = read_json_strict(hashes_path)
            if not isinstance(hashes, list) or len(hashes) != photo_count:
                issues.append(_issue(
                    draft_dir, "HIGH", "draft_hash_mismatch", hashes_path,
                    f"photo hashes do not match {photo_count} stored photos",
                    "inspect files and rebuild the hash index explicitly",
                ))
    except Exception:
        pass
    return issues


def scan_cases(cases_root: Path) -> dict[str, Any]:
    cases_root = Path(cases_root)
    issues: list[StateIssue] = []
    case_count = 0
    draft_count = 0
    if not cases_root.is_dir():
        return {"ok": False, "cases": 0, "drafts": 0, "issues": []}
    for item in sorted(cases_root.iterdir()):
        if item.name == "_draft" and item.is_dir():
            for draft in sorted(item.iterdir()):
                if not draft.is_dir() or draft.name.startswith("_"):
                    continue
                draft_count += 1
                issues.extend(validate_draft_state(draft))
            for temp in sorted(item.rglob("*")):
                if temp.is_file() and is_atomic_temporary(temp):
                    issues.append(_issue(
                        temp.parent, "HIGH", "abandoned_temp", temp,
                        "atomic temporary artifact remained after interruption",
                        "keep as evidence, compare with final and quarantine explicitly",
                    ))
            continue
        if item.is_dir() and item.name.endswith(".casebuild"):
            issues.append(_issue(
                item, "CRITICAL", "interrupted_case_assembly", item.name,
                "a fully hidden case assembly did not reach directory commit",
                "inspect against the source draft, then quarantine or resume explicitly",
            ))
            continue
        if item.name == "_outcome_pending" and item.is_dir():
            for pending in sorted(item.glob("*.json")):
                try:
                    read_json_strict(pending)
                except Exception as exc:
                    issues.append(_issue(
                        item, "CRITICAL", "corrupt_pending_outcome", pending,
                        str(exc), "quarantine explicitly and restart the respondent flow",
                    ))
            continue
        if not item.is_dir() or item.name.startswith(("_", ".")):
            continue
        case_count += 1
        issues.extend(validate_case_state(item))

    state_root = (
        cases_root.parent / "state"
        if cases_root.parent.name == "payload"
        else cases_root.parent / ".state"
    )
    assembly_index = state_root / "case-assembly"
    if assembly_index.is_dir():
        for index_path in sorted(assembly_index.rglob("*.json")):
            try:
                payload = read_json_strict(index_path)
                if (
                    not isinstance(payload, dict)
                    or payload.get("schema") != "agro.case-assembly/v1.0"
                    or payload.get("status") != "committed"
                ):
                    raise ArtifactContractError("assembly index is not committed")
                case_dir = cases_root / str(payload.get("case_id", ""))
                marker = read_json_strict(case_dir / "assembly.json")
                if (
                    not case_dir.is_dir()
                    or not isinstance(marker, dict)
                    or marker.get("assembly_id") != payload.get("assembly_id")
                ):
                    raise ArtifactContractError("assembly index has no matching case")
            except Exception as exc:
                issues.append(_issue(
                    assembly_index,
                    "CRITICAL",
                    "INCOMPLETE_ASSEMBLY",
                    index_path,
                    str(exc),
                    "preserve the index and reconcile it with the committed case marker",
                ))

    ingress_path = state_root / "webhook_ingress.sqlite3"
    if ingress_path.is_file():
        try:
            connection = sqlite3.connect(
                f"file:{ingress_path.resolve()}?mode=ro", uri=True, timeout=2
            )
            try:
                tables = {
                    row[0]
                    for row in connection.execute(
                        "SELECT name FROM sqlite_master WHERE type = 'table'"
                    )
                }
                incomplete = (
                    connection.execute(
                        "SELECT event_key FROM ingress_attachment_sets WHERE state != 'complete'"
                    ).fetchall()
                    if "ingress_attachment_sets" in tables
                    else []
                )
                overdue = connection.execute(
                    """
                    SELECT COUNT(*) FROM ingress_events
                    WHERE state = 'processed' AND payload_json IS NOT NULL
                      AND processed_at < ?
                    """,
                    ((datetime.now(timezone.utc) - timedelta(days=30)).isoformat(),),
                ).fetchone()[0]
            finally:
                connection.close()
            for row in incomplete:
                issues.append(_issue(
                    cases_root,
                    "HIGH",
                    "PARTIAL_ATTACHMENT",
                    "webhook_ingress.sqlite3",
                    f"attachment set is incomplete for event {row[0][-12:]}",
                    "resume the durable event without duplicating committed positions",
                ))
            if overdue:
                issues.append(_issue(
                    cases_root,
                    "MEDIUM",
                    "retention_overdue",
                    "webhook_ingress.sqlite3",
                    f"{overdue} processed payloads exceed the 30 day window",
                    "run explicit ingress payload redaction maintenance",
                ))
        except sqlite3.Error as exc:
            issues.append(_issue(
                cases_root,
                "CRITICAL",
                "STATE_CONFLICT",
                ingress_path,
                str(exc),
                "inspect the ingress database without modifying it",
            ))

    audit_path = state_root / "dashboard_audit.jsonl"
    if audit_path.is_file():
        from dashboard.audit import AuditLog

        unresolved, audit_error = AuditLog(
            audit_path, sync_checkpoint_on_init=False
        ).unresolved_actions()
        if audit_error is not None:
            issues.append(_issue(
                cases_root,
                "CRITICAL",
                "STATE_CONFLICT",
                audit_path,
                audit_error,
                "restore a valid audit chain before any operator mutation",
            ))
        for row in unresolved:
            issues.append(_issue(
                cases_root,
                "HIGH",
                "AUDIT_RECONCILIATION_REQUIRED",
                audit_path,
                f"action {row.get('action_id')} has no proven completion",
                "reconcile only against exact authoritative action evidence",
            ))
    epoch_path = state_root / "recovery_epoch.json"
    if epoch_path.is_file():
        try:
            epoch = read_json_strict(epoch_path)
            rows = [
                {
                    "path": path.relative_to(cases_root).as_posix(),
                    "size": path.stat().st_size,
                    "sha256": sha256_file(path),
                }
                for path in sorted(cases_root.rglob("*"))
                if path.is_file()
            ]
            fingerprint = sha256_bytes(canonical_json_bytes(rows))
            if (
                not isinstance(epoch, dict)
                or epoch.get("schema") != "agro.recovery-epoch/v1.0"
                or epoch.get("status") != "complete"
                or epoch.get("case_state_fingerprint") != fingerprint
            ):
                raise ArtifactContractError("recovery epoch does not match case state")
        except Exception as exc:
            issues.append(_issue(
                cases_root,
                "CRITICAL",
                "SNAPSHOT_INCONSISTENT",
                epoch_path,
                str(exc),
                "reject restore and select a complete verified recovery snapshot",
            ))
    counts: dict[str, int] = {}
    for issue in issues:
        counts[issue.severity] = counts.get(issue.severity, 0) + 1
    return {
        "ok": not any(issue.severity == "CRITICAL" for issue in issues),
        "cases": case_count,
        "drafts": draft_count,
        "issue_counts": counts,
        "issues": [issue.as_dict() for issue in issues],
    }


def startup_recovery_scan(cases_root: Path) -> dict[str, Any]:
    report = scan_cases(cases_root)
    codes: dict[str, int] = {}
    for issue in report["issues"]:
        codes[issue["code"]] = codes.get(issue["code"], 0) + 1
    return {
        "ok": report["ok"],
        "cases": report["cases"],
        "drafts": report["drafts"],
        "issue_counts": report["issue_counts"],
        "codes": codes,
    }


def quarantine_artifact(path: Path, cases_root: Path, reason: str) -> Path:
    """Explicitly move one corrupt artifact while retaining evidence and metadata."""
    path = path.resolve()
    cases_root = cases_root.resolve()
    try:
        relative = path.relative_to(cases_root)
    except ValueError as exc:
        raise ValueError("quarantine target is outside cases root") from exc
    if not path.is_file():
        raise FileNotFoundError(path)
    detected_at = utc_now()
    token = uuid.uuid4().hex
    destination = cases_root / QUARANTINE_DIRNAME / f"{token}_{path.name}"
    destination.mkdir(parents=True, exist_ok=False, mode=0o700)
    record_path = destination / "record.json"
    evidence_path = destination / "artifact.corrupt"
    record = {
        "schema": "agro.quarantine/v1.0",
        "case": relative.parts[0] if relative.parts else "unknown",
        "artifact": relative.as_posix(),
        "detected_at": detected_at,
        "validation_failure": reason,
        "sha256": sha256_file(path),
        "size": path.stat().st_size,
        "operator_action": "inspect evidence and restore a validated artifact explicitly",
        "status": "prepared",
    }
    atomic_write_json(record_path, record, expected_sha256=None)
    os.replace(path, evidence_path)
    fsync_directory(path.parent)
    fsync_directory(destination)
    record["status"] = "quarantined"
    atomic_write_json(record_path, record)
    return destination


def _write_v63_approval_and_send_locked(case_dir, decision, *, showcase=False):
    """Called only after durable runtime gate under the existing case lock."""
    import client_access
    import autonomous
    if client_access.is_client_case(case_dir) and not autonomous.permitted(case_dir,decision):
        raise AtomicValidationError('client requires manual owner approval')
    from v6.runtime_gate import read,recipient_binding,ACTOR
    if showcase:
        from showcase_runtime import read,recipient_binding,ACTOR,validate_delivery_evidence
        validate_delivery_evidence(case_dir,decision)
    if decision!=read(case_dir) or decision['status']!='AUTO_APPROVED' or decision['reasons']:
        raise AtomicValidationError('durable automatic decision required')
    if decision['binding']!=current_case_binding(case_dir) or decision['recipient_binding']!=recipient_binding(case_dir):
        raise AtomicWriteConflict('automatic approval binding changed')
    if load_operator_state(case_dir)['state']!='ACTIVE':raise AtomicWriteConflict('operator hold')
    if any((case_dir/n).exists() for n in ('SENDING','SENT','STUCK')):raise AtomicWriteConflict('delivery already attempted')
    metadata=load_operator_metadata(case_dir/OPERATOR_METADATA_FILENAME)
    classification=metadata['classification']
    if classification not in ('test','client'):raise AtomicValidationError('classification required')
    path=case_dir/'APPROVED'
    if path.exists():
        approval=load_workflow_marker(path,'approved')
        if approval.get('quality_decision_id')!=decision['decision_id']:raise AtomicWriteConflict('different approval')
    else:
        approval={'schema':WORKFLOW_SCHEMA,'kind':'approved','approval_id':'approval_'+uuid.uuid4().hex,
            **decision['binding'],'classification':classification,
            'delivery_policy':TEST_OWNER_ONLY_POLICY if classification=='test' else CLIENT_DELIVERY_POLICY,
            'destination_reference':decision['recipient_binding']['recipient'],
            'approved_at':utc_now(),'approved_by':ACTOR,'delivery_mode':'operator_hold',
            'operation_action_id':'quality_'+decision['decision_id'],'approval_method':'automatic-showcase' if showcase else 'automatic-v63',
            'quality_decision_id':decision['decision_id'],'recipient_binding':decision['recipient_binding']}
        validate_workflow_marker(approval,'<automatic>','approved')
        _record_approval_event(case_dir,approval,status='approved',at=approval['approved_at'])
        atomic_write_json(path,approval,expected_sha256=None)
    _write_send_request_locked(case_dir,approval,requested_by=ACTOR,
        expected_revision=decision['binding']['case_revision'],operation_action_id='quality_'+decision['decision_id'])
    return approval
