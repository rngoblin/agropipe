#!/usr/bin/env python3
"""Build, verify and safely unpack a provenance-bound Server B release."""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import shutil
import subprocess
import tarfile
import tempfile
from datetime import datetime, timezone
from pathlib import Path, PurePosixPath


SCHEMA = "agro.server-b.release/v1.0"
COMMIT_RE = re.compile(r"^[0-9a-f]{40}$")
PROTOCOLS = {
    "reasoning_storage": "agro.reasoning-ciphertext/v1",
    "reasoning_review": "agro.protected-reasoning/v1",
    "remote_job_schema": "agro.remote_llm.job/v1.1",
    "remote_job_protocol": "1.1",
    "remote_result_schema": "agro.remote_llm.result/v1.0",
    "remote_result_protocol": "1.0",
    "signed_envelope_schema": "agro.remote_llm.signed_envelope/v1.0",
    "signed_envelope_protocol": "1.0",
    "privacy_policy": "agro.privacy/v1.0",
    "routed_job_schema": "agro.remote_llm.job/v1.2",
    "pilot_routed_job_schema": "agro.remote_llm.job/v1.3",
    "routed_result_schema": "agro.remote_llm.result/v1.1",
    "route_contract": "agro.execution-route/v1.0",
    "routed_telemetry": "agro.llm.telemetry/v1.1",
}


def _sha256(content: bytes) -> str:
    return "sha256:" + hashlib.sha256(content).hexdigest()


def _git(repository: Path, *arguments: str, text: bool = True):
    return subprocess.run(
        ["git", *arguments],
        cwd=repository,
        check=True,
        capture_output=True,
        text=text,
    )


def _manifest(path: Path) -> dict:
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise RuntimeError("release manifest is unreadable") from exc
    if not isinstance(value, dict) or value.get("schema") != SCHEMA:
        raise RuntimeError("release manifest schema is unsupported")
    if not COMMIT_RE.fullmatch(str(value.get("commit_sha", ""))):
        raise RuntimeError("release manifest commit is invalid")
    if value.get("protocols") != PROTOCOLS:
        raise RuntimeError("release protocol set is incompatible")
    return value


def _safe_members(archive: Path) -> list[tarfile.TarInfo]:
    with tarfile.open(archive, "r:gz") as source:
        members = source.getmembers()
    if not members:
        raise RuntimeError("release archive is empty")
    required = {
        "agropipe-server-b/requirements-server-b.txt",
        "agropipe-server-b/server_boundary/b_service.py",
    }
    names: set[str] = set()
    for member in members:
        path = PurePosixPath(member.name)
        if path.is_absolute() or ".." in path.parts:
            raise RuntimeError("release archive contains an unsafe path")
        if not path.parts or path.parts[0] != "agropipe-server-b":
            raise RuntimeError("release archive has an unexpected root")
        if member.issym() or member.islnk() or member.isdev():
            raise RuntimeError("release archive contains a link or device")
        names.add(member.name.rstrip("/"))
    if not required.issubset(names):
        raise RuntimeError("release archive is missing required Server B files")
    return members


def build(repository: Path, output: Path, expected_commit: str) -> tuple[Path, Path]:
    repository = repository.resolve()
    output.mkdir(parents=True, exist_ok=True)
    head = _git(repository, "rev-parse", "HEAD").stdout.strip()
    if head != expected_commit or not COMMIT_RE.fullmatch(head):
        raise RuntimeError("repository HEAD does not match the expected release commit")
    if _git(repository, "status", "--porcelain", "--untracked-files=no").stdout.strip():
        raise RuntimeError("tracked repository state is not clean")
    requirements = _git(
        repository,
        "show",
        f"{head}:requirements-server-b.txt",
        text=False,
    ).stdout
    release_id = f"git-{head[:12]}"
    archive = output / f"agropipe-server-b-{head}.tar.gz"
    subprocess.run(
        [
            "git",
            "archive",
            "--format=tar.gz",
            "--prefix=agropipe-server-b/",
            f"--output={archive}",
            head,
        ],
        cwd=repository,
        check=True,
    )
    _safe_members(archive)
    manifest = {
        "schema": SCHEMA,
        "release_id": release_id,
        "commit_sha": head,
        "built_at": datetime.now(timezone.utc).isoformat(),
        "archive_sha256": _sha256(archive.read_bytes()),
        "requirements_profile": "requirements-server-b.txt",
        "requirements_sha256": _sha256(requirements),
        "python_version": "3.12",
        "protocols": PROTOCOLS,
    }
    manifest_path = output / f"agropipe-server-b-{head}.manifest.json"
    manifest_path.write_text(
        json.dumps(manifest, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
    )
    return archive, manifest_path


def verify(archive: Path, manifest_path: Path, expected_commit: str) -> dict:
    if not COMMIT_RE.fullmatch(expected_commit):
        raise RuntimeError("expected release commit must be a full lowercase Git SHA")
    manifest = _manifest(manifest_path)
    if manifest["commit_sha"] != expected_commit:
        raise RuntimeError("release manifest does not match the expected commit")
    if manifest.get("archive_sha256") != _sha256(archive.read_bytes()):
        raise RuntimeError("release archive hash does not match its manifest")
    members = _safe_members(archive)
    with tarfile.open(archive, "r:gz") as source:
        requirement_member = source.getmember("agropipe-server-b/requirements-server-b.txt")
        extracted = source.extractfile(requirement_member)
        if extracted is None:
            raise RuntimeError("release requirements profile is unreadable")
        requirements_hash = _sha256(extracted.read())
    if manifest.get("requirements_profile") != "requirements-server-b.txt":
        raise RuntimeError("release requirements profile is unsupported")
    if manifest.get("requirements_sha256") != requirements_hash:
        raise RuntimeError("release requirements hash does not match archive content")
    return {"ok": True, "commit_sha": expected_commit, "members": len(members)}


def install(
    archive: Path,
    manifest_path: Path,
    expected_commit: str,
    release_root: Path,
) -> Path:
    verify(archive, manifest_path, expected_commit)
    release_root = release_root.resolve()
    release_root.mkdir(parents=True, exist_ok=True)
    target = release_root / expected_commit
    if target.exists():
        # releases/<sha> никогда не перезаписывается: повтор допустим только для
        # того же содержимого, сверенного по манифесту релиза целиком.
        installed = _manifest(target / "release-manifest.json")
        if installed["commit_sha"] != expected_commit:
            raise RuntimeError("existing release directory has conflicting identity")
        if installed != _manifest(manifest_path):
            raise RuntimeError(
                "existing release directory does not match the supplied manifest; "
                "an unpacked release is never overwritten"
            )
        return target
    temporary = Path(tempfile.mkdtemp(prefix=".install-", dir=release_root))
    try:
        with tarfile.open(archive, "r:gz") as source:
            source.extractall(temporary, filter="data")
        extracted = temporary / "agropipe-server-b"
        shutil.copy2(manifest_path, extracted / "release-manifest.json")
        os.replace(extracted, target)
    finally:
        shutil.rmtree(temporary, ignore_errors=True)
    return target


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Manage provenance-bound Server B releases")
    subparsers = parser.add_subparsers(dest="action", required=True)
    build_parser = subparsers.add_parser("build")
    build_parser.add_argument("--repository", required=True)
    build_parser.add_argument("--output", required=True)
    build_parser.add_argument("--expected-commit", required=True)
    for action in ("verify", "install"):
        child = subparsers.add_parser(action)
        child.add_argument("--archive", required=True)
        child.add_argument("--manifest", required=True)
        child.add_argument("--expected-commit", required=True)
        if action == "install":
            child.add_argument("--release-root", required=True)
    args = parser.parse_args(argv)
    if args.action == "build":
        archive, manifest = build(
            Path(args.repository),
            Path(args.output),
            args.expected_commit,
        )
        result = {"ok": True, "archive": str(archive), "manifest": str(manifest)}
    elif args.action == "verify":
        result = verify(Path(args.archive), Path(args.manifest), args.expected_commit)
    else:
        target = install(
            Path(args.archive),
            Path(args.manifest),
            args.expected_commit,
            Path(args.release_root),
        )
        result = {"ok": True, "commit_sha": args.expected_commit, "target": str(target)}
    print(json.dumps(result, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
