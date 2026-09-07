"""Committed case revisions, workflow bindings and corruption inspection."""
from __future__ import annotations

import json
import os
import uuid
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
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
    atomic_unlink,
    atomic_write_json,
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
MUTATION_FILENAME = ".CASE_MUTATION.json"
QUARANTINE_DIRNAME = "_quarantine"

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


def load_case_from_payload(payload: dict[str, Any], source: str) -> dict[str, Any]:
    """Adapter exposing the existing P0.3 case validator to atomic writers."""
    return validate_case(payload, source)


def _publication_revision(case_sha256: str, artifacts: list[dict[str, str]]) -> str:
    body = {
        "case_sha256": case_sha256,
        "artifacts": [
            {"role": item["role"], "filename": item["filename"], "sha256": item["sha256"]}
            for item in artifacts
        ],
    }
    return sha256_bytes(canonical_json_bytes(body))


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
        if path.parent != case_dir or not path.is_file():
            raise AtomicValidationError(f"publication artifact is missing or outside case: {path}")
        if role in roles:
            raise AtomicValidationError(f"duplicate publication role: {role}")
        roles.add(role)
        rows.append({"role": role, "filename": path.name, "sha256": sha256_file(path)})
    if not {"zakluchenie_pdf", "list_pdf"}.issubset(roles):
        raise AtomicValidationError("publication requires zakluchenie_pdf and list_pdf")
    case_hash = sha256_file(case_path)
    return {
        "schema": PUBLICATION_SCHEMA,
        "revision": _publication_revision(case_hash, rows),
        "case_file": case_path.name,
        "case_sha256": case_hash,
        "artifacts": rows,
        "committed_at": utc_now(),
    }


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
    expected = _publication_revision(payload["case_sha256"], payload["artifacts"])
    if payload["revision"] != expected:
        raise ArtifactContractError(f"publication revision checksum mismatch in {source}")
    return payload


def write_publication_manifest(
    case_dir: Path,
    case_path: Path,
    artifacts: list[tuple[str, Path]],
) -> dict[str, Any]:
    payload = publication_payload(case_dir, case_path, artifacts)
    atomic_write_json(
        case_dir / PUBLICATION_FILENAME,
        payload,
        payload_validator=validate_publication_payload,
    )
    return payload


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
        pdf_rows = [row for row in publication["artifacts"] if row["role"] == "zakluchenie_pdf"]
        if len(pdf_rows) != 1:
            raise ArtifactContractError("publication must contain exactly one zakluchenie_pdf")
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
    return payload


def load_workflow_marker(path: Path, expected_kind: str) -> dict[str, Any]:
    payload = read_json_strict(path)
    if not isinstance(payload, dict):
        raise ArtifactContractError(f"workflow marker must be an object: {path}")
    return validate_workflow_marker(payload, str(path), expected_kind)


def marker_matches_current(case_dir: Path, marker: dict[str, Any]) -> bool:
    current = current_case_binding(case_dir)
    return all(marker.get(key) == value for key, value in current.items())


def write_approval(
    case_dir: Path,
    *,
    expected_revision: str | None = None,
    expected_artifact_sha256: str | None = None,
    approved_by: str | None = None,
    delivery_mode: str = "automatic",
    operation_action_id: str | None = None,
) -> dict[str, Any]:
    if delivery_mode not in {"automatic", "operator_hold"}:
        raise AtomicValidationError("unsupported approval delivery mode")
    current = current_case_binding(case_dir)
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
        **current,
        "approved_at": utc_now(),
        "approved_by": approved_by,
        "delivery_mode": delivery_mode,
        "operation_action_id": operation_action_id,
    }
    atomic_write_json(
        approval_path,
        payload,
        payload_validator=lambda value, source: validate_workflow_marker(
            value, source, "approved"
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
    if approval.get("delivery_mode") != "operator_hold":
        raise AtomicValidationError("approval is not waiting for an operator send request")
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


def write_sending(case_dir: Path, approval: dict[str, Any]) -> dict[str, Any]:
    if not marker_matches_current(case_dir, approval):
        raise AtomicWriteConflict("approval no longer matches the committed publication")
    payload = {
        "schema": WORKFLOW_SCHEMA,
        "kind": "sending",
        **{key: approval[key] for key in (
            "case_revision", "case_sha256", "artifact", "artifact_sha256"
        )},
        "attempt_id": "delivery_" + uuid.uuid4().hex,
        "started_at": utc_now(),
    }
    atomic_write_json(
        case_dir / "SENDING",
        payload,
        payload_validator=lambda value, source: validate_workflow_marker(
            value, source, "sending"
        ),
        expected_sha256=None,
    )
    return payload


def write_sent(case_dir: Path, sending: dict[str, Any], mid: Any) -> dict[str, Any]:
    payload = {
        **sending,
        "kind": "sent",
        "sent_at": utc_now(),
        "mid": mid,
    }
    atomic_write_json(
        case_dir / "SENT",
        payload,
        payload_validator=lambda value, source: validate_workflow_marker(
            value, source, "sent"
        ),
        expected_sha256=None,
    )
    return payload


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


def validate_case_state(case_dir: Path) -> list[StateIssue]:
    issues: list[StateIssue] = []
    if (case_dir / MUTATION_FILENAME).is_file():
        issues.append(_issue(
            case_dir, "CRITICAL", "interrupted_mutation", MUTATION_FILENAME,
            "case mutation started but did not commit",
            "inspect changed inputs and either finish manually or quarantine evidence",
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
            if loader is None and path.name.startswith("case_") and path.suffix == ".json":
                loader = load_case
        try:
            if path.name in WORKFLOW_MARKERS:
                expected = path.name.lower()
                load_workflow_marker(path, expected)
            elif path.name == OPERATOR_METADATA_FILENAME:
                load_operator_metadata(path)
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
            if approval is not None and any(
                marker.get(key) != approval.get(key)
                for key in ("case_revision", "case_sha256", "artifact", "artifact_sha256")
            ):
                raise ArtifactContractError("delivery marker differs from approval binding")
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
