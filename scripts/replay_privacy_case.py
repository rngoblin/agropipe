#!/usr/bin/env python3
"""Counterfactual privacy replay on a copy of a historical A-side case.

This command only prepares an outbound privacy preview. It has no transport or
provider dependency and never creates a remote job.

AUDIT.md, К3, задача Б: граница пропускает только кадры, учтённые приёмом.
Копия исторического кейса поэтому собирается настоящей сборкой приёма
(intake_case_builder) в <copy_root>/cases/<id>, копия манифеста – в
<copy_root>/.state. Учёт медиа у копии синтетический: исходниками считаются
рабочие кадры исторического кейса. Исторический кейс сам по себе граница
отвергает.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import sys
from datetime import datetime, timezone
from pathlib import Path

REPOSITORY_ROOT = Path(__file__).resolve().parents[1]
if str(REPOSITORY_ROOT) not in sys.path:
    sys.path.insert(0, str(REPOSITORY_ROOT))

from intake_case_builder import build_intake_case  # noqa: E402
from llm_execution import build_request  # noqa: E402
from llm_execution.stages import MEDIA_TYPES  # noqa: E402
from server_boundary.errors import PrivacyError  # noqa: E402
from server_boundary.privacy_evidence import PrivacyEvidenceStore  # noqa: E402
from server_boundary.server_a import ServerAClient  # noqa: E402


def tree_sha256(root: Path) -> str:
    digest = hashlib.sha256()
    for path in sorted(root.rglob("*"), key=lambda item: item.relative_to(root).as_posix()):
        relative = path.relative_to(root).as_posix().encode("utf-8")
        digest.update(len(relative).to_bytes(4, "big"))
        digest.update(relative)
        if path.is_symlink():
            digest.update(b"L" + path.readlink().as_posix().encode("utf-8"))
        elif path.is_file():
            digest.update(b"F")
            with path.open("rb") as stream:
                for chunk in iter(lambda: stream.read(1024 * 1024), b""):
                    digest.update(chunk)
        elif path.is_dir():
            digest.update(b"D")
    return "sha256:" + digest.hexdigest()


def replay(source_case: Path, copy_root: Path) -> dict:
    source_case = source_case.resolve(strict=True)
    copy_root = copy_root.resolve()
    if copy_root == source_case or source_case in copy_root.parents:
        raise ValueError("replay copy must be outside the historical case")
    if copy_root.exists():
        raise FileExistsError(f"replay copy already exists: {copy_root}")
    before = tree_sha256(source_case)
    photos_dir = source_case / "photos"
    case_copy = build_intake_case(
        copy_root / "cases",
        source_case.name,
        photos=[
            (path.name, path.read_bytes())
            for path in sorted(photos_dir.iterdir())
            if path.is_file() and not path.is_symlink() and path.suffix.lower() in MEDIA_TYPES
        ] if photos_dir.is_dir() else [],
        files={
            name: (source_case / name).read_bytes()
            for name in ("intake.md", "voice.txt")
            if (source_case / name).is_file()
        },
        user_id="0",
    )
    request = build_request(
        "extraction",
        case_copy,
        request_id="req_" + "0" * 32,
        created_at=datetime(2026, 9, 13, 0, 0, tzinfo=timezone.utc),
    )
    client = ServerAClient(
        signing_key_id="offline-replay-a",
        signing_secret=b"offline-replay-a-only-key-32byte",
        b_verification_keys={"offline-replay-b": b"offline-replay-b-only-key-32byte"},
    )
    preview = None
    error_code = None
    try:
        preview = client.prepare_privacy_preview(request, case_copy)
    except PrivacyError:
        error_code = "privacy_review_required"
    evidence = PrivacyEvidenceStore(case_copy).list()
    after = tree_sha256(source_case)
    if before != after:
        raise RuntimeError("historical source case changed during replay")
    if (case_copy / "remote_jobs").exists():
        raise RuntimeError("offline replay unexpectedly created a remote job")

    current = [row for row in evidence if row["source_revision"] == request.case_revision]
    safe_previews = []
    if preview is not None:
        safe_previews = [
            {"role": row["role"], "sha256": row["sha256"], "content": row["content"]}
            for row in preview["artifacts"]
            if row["role"] in {"intake", "transcript"}
        ]
    return {
        "schema": "agro.historical-privacy-replay/v1.0",
        "historical_case_id": source_case.name,
        "source_tree_sha256_before": before,
        "source_tree_sha256_after": after,
        "source_unchanged": before == after,
        "copy_path": str(case_copy),
        "source_revision": request.case_revision,
        "provider_calls": 0,
        "remote_jobs_created": 0,
        "outbound_bundle_created": preview is not None,
        "bundle_sha256": preview["bundle_sha256"] if preview else None,
        "result": "AUTO_CLEAR" if preview else "PRIVACY_REVIEW_REQUIRED",
        "error_code": error_code,
        "evidence": [
            {
                "evidence_id": row["evidence_id"],
                "evidence_sha256": row["evidence_sha256"],
                "role": row["role"],
                "rules_version": row["rules_version"],
                "findings_before": row["findings_before"],
                "findings_after": row["findings_after"],
                "redaction_categories": sorted({
                    span["category"] for span in row["redacted_spans"]
                }),
                "redacted_span_count": len(row["redacted_spans"]),
                "sanitized_text_sha256": row["sanitized_text_sha256"],
                "scan_before": row["scan_before"],
                "scan_after": row["scan_after"],
                "disposition": row["disposition"],
            }
            for row in current
        ],
        "sanitized_previews": safe_previews,
        "agronomic_preservation_basis": (
            "allowlisted header values and every non-redacted free-text span are copied "
            "byte-for-byte after NFKC normalization"
        ),
    }


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("source_case", type=Path)
    parser.add_argument("copy_root", type=Path)
    parser.add_argument("--output", type=Path)
    args = parser.parse_args()
    result = replay(args.source_case, args.copy_root)
    rendered = json.dumps(result, ensure_ascii=False, indent=2, sort_keys=True) + "\n"
    if args.output:
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(rendered, encoding="utf-8")
    sys.stdout.write(rendered)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
