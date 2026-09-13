"""A-side immutable original media and derivative provenance.

Original attachment bytes are content addressed and never used as provider
inputs. Case working media and outbound sanitized media are separate
derivatives linked only by hashes and controlled relative paths.
"""
from __future__ import annotations

import errno
import json
import os
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from state_atomicity import atomic_update_json, bounded_file_lock, fsync_directory, sha256_bytes, sha256_file


MEDIA_PROVENANCE_SCHEMA = "agro.media-provenance/v1.0"
WORKING_IMAGE_VERSION = "pillow-working-media-v1"
WORKING_AUDIO_VERSION = "ffmpeg-working-mp3-v1"


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def preserve_original(case_dir: Path | str, content: bytes, kind: str) -> dict[str, Any]:
    """Write content once under its digest; a conflicting blob fails closed."""
    if kind not in {"photo", "voice"}:
        raise ValueError("unsupported original media kind")
    case_dir = Path(case_dir).resolve()
    digest = sha256_bytes(content)
    original_root = case_dir / "original_media"
    if original_root.is_symlink():
        raise RuntimeError("original media root must not be a symlink")
    directory = original_root / ("photos" if kind == "photo" else "voice")
    if directory.is_symlink():
        raise RuntimeError("original media directory must not be a symlink")
    directory.mkdir(parents=True, exist_ok=True, mode=0o700)
    try:
        directory.resolve(strict=True).relative_to(case_dir)
    except (OSError, ValueError) as exc:
        raise RuntimeError("original media directory escapes the case") from exc
    path = directory / f"{digest}.blob"
    lock = case_dir / "original_media" / ".originals.lock"
    with bounded_file_lock(lock):
        if path.is_symlink():
            raise RuntimeError("original media blob must not be a symlink")
        if path.exists():
            if not path.is_file() or sha256_file(path) != digest or path.stat().st_size != len(content):
                raise RuntimeError("immutable original media blob is corrupt")
        else:
            descriptor = None
            try:
                descriptor = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o400)
                view = memoryview(content)
                written = 0
                while written < len(view):
                    count = os.write(descriptor, view[written:])
                    if count <= 0:
                        raise OSError(errno.EIO, "short write while preserving original media")
                    written += count
                os.fsync(descriptor)
            finally:
                if descriptor is not None:
                    os.close(descriptor)
            os.chmod(path, 0o400)
            fsync_directory(directory)
    return {
        "original_sha256": "sha256:" + digest,
        "original_size_bytes": len(content),
        "original_blob": path.relative_to(case_dir).as_posix(),
    }


def record_working_derivative(
    case_dir: Path | str,
    *,
    kind: str,
    position: int,
    original: dict[str, Any],
    working_path: Path | str,
) -> dict[str, Any]:
    case_dir = Path(case_dir).resolve()
    working_path = Path(working_path).resolve(strict=True)
    try:
        working_path.relative_to(case_dir)
    except ValueError as exc:
        raise RuntimeError("working media path escapes the case") from exc
    relative = working_path.relative_to(case_dir).as_posix()
    row_id = f"{kind}:{position}:{original['original_sha256']}"
    row = {
        "media_id": row_id,
        "kind": kind,
        "position": position,
        **original,
        "working_path": relative,
        "working_sha256": "sha256:" + sha256_file(working_path),
        "working_size_bytes": working_path.stat().st_size,
        "working_transform_version": (
            WORKING_IMAGE_VERSION if kind == "photo" else WORKING_AUDIO_VERSION
        ),
        "outbound_derivatives": [],
        "created_at": _now(),
    }

    def update(current: Any) -> dict[str, Any]:
        if not isinstance(current, dict) or current.get("schema") != MEDIA_PROVENANCE_SCHEMA:
            if current not in ({}, None):
                raise RuntimeError("media provenance manifest is corrupt")
            current = {"schema": MEDIA_PROVENANCE_SCHEMA, "items": []}
        items = list(current.get("items") or [])
        existing = next((item for item in items if item.get("media_id") == row_id), None)
        if existing is not None:
            stable_existing = {key: value for key, value in existing.items() if key not in {"created_at", "outbound_derivatives"}}
            stable_row = {key: value for key, value in row.items() if key not in {"created_at", "outbound_derivatives"}}
            if stable_existing != stable_row:
                raise RuntimeError("media provenance identity conflict")
            return current
        items.append(row)
        items.sort(key=lambda item: (item["kind"], item["position"], item["media_id"]))
        return {"schema": MEDIA_PROVENANCE_SCHEMA, "updated_at": _now(), "items": items}

    return atomic_update_json(
        case_dir / "media_provenance.json",
        update,
        default={"schema": MEDIA_PROVENANCE_SCHEMA, "items": []},
    )


def record_outbound_derivatives(case_dir: Path | str, request: Any, bundle: Any) -> None:
    """Extend a new-case provenance chain after bundle materialization."""
    from server_boundary.privacy import canonical_media_filename

    case_dir = Path(case_dir).resolve()
    path = case_dir / "media_provenance.json"
    if not path.is_file():
        # Historical cases are intentionally not migrated by outbound replay.
        return
    by_position = {item.position: item for item in request.ordered_media}
    derivatives = {item.position: item for item in bundle.ordered_media}

    def update(current: Any) -> dict[str, Any]:
        if not isinstance(current, dict) or current.get("schema") != MEDIA_PROVENANCE_SCHEMA:
            raise RuntimeError("media provenance manifest is corrupt")
        items = list(current.get("items") or [])
        for item in items:
            if item.get("kind") != "photo":
                continue
            position = item.get("position")
            local = by_position.get(position)
            outbound = derivatives.get(position)
            if local is None or outbound is None:
                continue
            if item.get("working_path") != local.relative_path:
                continue
            if item.get("working_sha256") != local.sha256:
                raise RuntimeError("working media hash does not match provenance")
            derivative = {
                "bundle_sha256": bundle.manifest.bundle_sha256,
                "sanitized_sha256": outbound.sha256,
                "sanitized_size_bytes": outbound.size_bytes,
                "sanitizer_version": outbound.sanitizer_version,
                "canonical_filename": canonical_media_filename(outbound.slot, outbound.position),
            }
            outbound_rows = list(item.get("outbound_derivatives") or [])
            if derivative not in outbound_rows:
                outbound_rows.append(derivative)
                outbound_rows.sort(key=lambda row: (row["bundle_sha256"], row["sanitized_sha256"]))
                item["outbound_derivatives"] = outbound_rows
        return {**current, "updated_at": _now(), "items": items}

    atomic_update_json(path, update, default={})


def load_media_provenance(case_dir: Path | str) -> dict[str, Any]:
    path = Path(case_dir) / "media_provenance.json"
    payload = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(payload, dict) or payload.get("schema") != MEDIA_PROVENANCE_SCHEMA:
        raise RuntimeError("media provenance manifest is corrupt")
    return payload
