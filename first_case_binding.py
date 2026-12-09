"""One-time link from a committed MAX case to the existing R10 budget identity.

The intake case ID remains the filesystem/dashboard/delivery identity.  This
record only authorizes that one case to use the already provisioned allowance.
Missing or damaged state fails closed; no recovery path creates a second link.
"""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import re
import stat

from server_boundary.first_case_budget import PROTECTED_CASE_ID, case_correlation

SCHEMA = "agro.first-case-binding/v1.0"
FILENAME = "first-case-binding.json"
_INTAKE_ID = re.compile(r"\d{4}-\d{2}-\d{2}_\d{3,}")


class BindingStop(RuntimeError):
    pass


def _state_path() -> Path:
    raw = os.environ.get("AGROPIPE_STATE_DIR")
    root = Path(raw) if raw else Path(__file__).resolve().parent / ".state"
    if not root.is_absolute() or root.is_symlink() or not root.is_dir():
        raise BindingStop("canonical state directory is unavailable")
    return root / FILENAME


def _case_evidence(case_dir: Path, owner_user_id: int, *, allow_jobs: bool = False) -> tuple[str, str]:
    from media_retention import validate_media_invariants

    roots = os.environ.get("AGROPIPE_CASES_DIR")
    root = Path(roots) if roots else Path(__file__).resolve().parent / "cases"
    if (not root.is_absolute() or root.is_symlink() or not root.is_dir()
            or case_dir.is_symlink() or case_dir.parent.resolve() != root.resolve()
            or not case_dir.is_dir() or not _INTAKE_ID.fullmatch(case_dir.name)):
        raise BindingStop("case is not a canonical generated MAX intake case")
    assembly_path = case_dir / "assembly.json"
    intake_path = case_dir / "intake.md"
    if (assembly_path.is_symlink() or intake_path.is_symlink()
            or not assembly_path.is_file() or not intake_path.is_file()):
        raise BindingStop("committed MAX intake evidence is missing")
    content = assembly_path.read_bytes()
    try:
        assembly = json.loads(content)
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise BindingStop("MAX assembly evidence is invalid") from exc
    if (not isinstance(assembly, dict)
            or assembly.get("schema") != "agro.case-assembly/v1.0"
            or assembly.get("status") != "committed"
            or assembly.get("case_id") != case_dir.name
            or str(assembly.get("user_id")) != str(owner_user_id)
            or not isinstance(assembly.get("assembly_id"), str)
            or not assembly["assembly_id"].startswith("assembly_")
            or type(assembly.get("photos")) is not int
            or assembly["photos"] != 5):
        raise BindingStop("MAX assembly is not the five-photo owner case")
    lines = intake_path.read_text(encoding="utf-8").splitlines()
    owner_lines = [line.partition(":")[2].strip() for line in lines
                   if line.partition(":")[0].strip() == "max_user_id"]
    if owner_lines != [str(owner_user_id)]:
        raise BindingStop("MAX intake sender differs from trusted owner")
    try:
        validate_media_invariants(case_dir, expected_photos=5,
                                  expected_voice=assembly.get("voice", 0))
    except Exception as exc:
        raise BindingStop("committed photo evidence is invalid") from exc
    jobs = case_dir / "remote_jobs"
    if not allow_jobs and jobs.exists() and any(jobs.iterdir()):
        raise BindingStop("case already has provider job history")
    return hashlib.sha256(content).hexdigest(), assembly["assembly_id"]


def _assert_budget_job_history(case_dir: Path, *, allow_self: bool) -> None:
    """A previous dispatch permanently fences any attempted re-binding."""
    root = case_dir.parent
    correlation = case_correlation(PROTECTED_CASE_ID)
    for candidate in root.iterdir():
        if not candidate.is_dir() or candidate.is_symlink():
            continue
        jobs = candidate / "remote_jobs"
        if not jobs.is_dir() or jobs.is_symlink():
            continue
        for path in jobs.glob("job_*/remote_job.json"):
            if path.is_symlink() or not path.is_file():
                raise BindingStop("provider job history is unsafe")
            try:
                job = json.loads(path.read_text(encoding="utf-8"))
            except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
                raise BindingStop("provider job history is unreadable") from exc
            if not isinstance(job, dict):
                raise BindingStop("provider job history is invalid")
            if job.get("correlation_id") == correlation and (
                not allow_self or candidate != case_dir
            ):
                raise BindingStop("existing budget dispatch belongs to another case")


def load_binding() -> dict | None:
    path = _state_path()
    if not path.exists():
        return None
    if path.is_symlink() or not path.is_file() or stat.S_IMODE(path.stat().st_mode) & 0o077:
        raise BindingStop("binding file is unsafe")
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise BindingStop("binding file is incomplete or corrupt") from exc
    if (not isinstance(value, dict) or set(value) != {
            "schema", "intake_case_id", "authorized_case_id", "correlation_id",
            "owner_user_id", "assembly_id", "assembly_sha256"}
            or value["schema"] != SCHEMA
            or not isinstance(value["intake_case_id"], str)
            or not _INTAKE_ID.fullmatch(value["intake_case_id"])
            or value["authorized_case_id"] != PROTECTED_CASE_ID
            or value["correlation_id"] != case_correlation(PROTECTED_CASE_ID)
            or type(value["owner_user_id"]) is not int
            or not isinstance(value["assembly_id"], str)
            or not re.fullmatch(r"[0-9a-f]{64}", value["assembly_sha256"])):
        raise BindingStop("binding identity is invalid")
    return value


def require_bound_case(case_dir: Path, authorized_case_id: str) -> dict:
    if authorized_case_id != PROTECTED_CASE_ID:
        raise BindingStop("budget identity differs from the existing allowance")
    if Path(case_dir).name == PROTECTED_CASE_ID:
        # Preserve the deployed R10 path for an exact physical case identity.
        return {"intake_case_id": PROTECTED_CASE_ID, "authorized_case_id": PROTECTED_CASE_ID}
    value = load_binding()
    if value is None or value["intake_case_id"] != Path(case_dir).name:
        raise BindingStop("MAX intake case is not bound to the first-case budget")
    digest, assembly_id = _case_evidence(Path(case_dir), value["owner_user_id"], allow_jobs=True)
    if digest != value["assembly_sha256"] or assembly_id != value["assembly_id"]:
        raise BindingStop("MAX intake evidence changed after budget binding")
    _assert_budget_job_history(Path(case_dir), allow_self=True)
    return value


def bind_case(case_dir: Path, *, owner_user_id: int, expected_assembly_sha256: str) -> dict:
    if os.environ.get("AGROPIPE_OWNER_WORKFLOW_ENABLED", "").strip().casefold() not in {"0", "false", "off"}:
        raise BindingStop("owner workflow must be paused while binding")
    if not re.fullmatch(r"[0-9a-f]{64}", expected_assembly_sha256):
        raise BindingStop("expected assembly SHA256 is required")
    path = _state_path()
    if path.exists() or path.is_symlink():
        raise BindingStop("first-case binding already exists; replacement is forbidden")
    digest, assembly_id = _case_evidence(Path(case_dir), owner_user_id)
    if digest != expected_assembly_sha256:
        raise BindingStop("assembly SHA256 changed before binding")
    _assert_budget_job_history(Path(case_dir), allow_self=False)
    value = {
        "schema": SCHEMA,
        "intake_case_id": Path(case_dir).name,
        "authorized_case_id": PROTECTED_CASE_ID,
        "correlation_id": case_correlation(PROTECTED_CASE_ID),
        "owner_user_id": owner_user_id,
        "assembly_id": assembly_id,
        "assembly_sha256": digest,
    }
    payload = (json.dumps(value, sort_keys=True, separators=(",", ":")) + "\n").encode()
    try:
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0), 0o600)
    except FileExistsError as exc:
        raise BindingStop("first-case binding was claimed concurrently") from exc
    with os.fdopen(fd, "wb") as stream:
        stream.write(payload)
        stream.flush()
        os.fsync(stream.fileno())
    directory_fd = os.open(path.parent, os.O_RDONLY)
    try:
        os.fsync(directory_fd)
    finally:
        os.close(directory_fd)
    return require_bound_case(case_dir, PROTECTED_CASE_ID)


def main() -> None:
    import argparse
    parser = argparse.ArgumentParser(description="Offline one-time owner MAX case binding")
    parser.add_argument("case_id")
    parser.add_argument("--assembly-sha256", required=True)
    args = parser.parse_args()
    from dashboard.config import OWNER_USER_ID
    if OWNER_USER_ID is None:
        raise BindingStop("trusted MAX owner is not configured")
    root = Path(os.environ.get("AGROPIPE_CASES_DIR", Path(__file__).resolve().parent / "cases"))
    result = bind_case(root / args.case_id, owner_user_id=OWNER_USER_ID,
                       expected_assembly_sha256=args.assembly_sha256)
    print(json.dumps(result, sort_keys=True))


if __name__ == "__main__":
    main()
