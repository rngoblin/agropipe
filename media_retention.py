"""A-side immutable original media and derivative provenance.

Original attachment bytes are content addressed and never used as provider
inputs. Case working media and outbound sanitized media are separate
derivatives linked only by hashes and controlled relative paths.
"""
from __future__ import annotations

import errno
import json
import os
import re
import stat
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from state_atomicity import atomic_update_json, bounded_file_lock, fsync_directory, sha256_bytes, sha256_file


MEDIA_PROVENANCE_SCHEMA = "agro.media-provenance/v1.0"
MEDIA_INVARIANTS_SCHEMA = "agro.media-invariants/v1.0"
WORKING_IMAGE_VERSION = "pillow-working-media-v1"
WORKING_AUDIO_VERSION = "ffmpeg-working-mp3-v1"
_SHA256_RE = re.compile(r"^[0-9a-f]{64}$")


class MediaInvariantError(RuntimeError):
    """A media state cannot be committed or used without losing provenance."""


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


def require_preserved_original(
    root: Path | str,
    content: bytes,
    kind: str,
) -> dict[str, Any]:
    """Verify that download-boundary bytes were durably preserved before use."""
    if kind not in {"photo", "voice"}:
        raise ValueError("unsupported original media kind")
    root = Path(root).resolve()
    digest = sha256_bytes(content)
    directory_name = "photos" if kind == "photo" else "voice"
    relative = Path("original_media") / directory_name / f"{digest}.blob"
    path = root / relative
    if path.is_symlink() or not path.is_file():
        raise MediaInvariantError("download-boundary original media is missing")
    try:
        path.resolve(strict=True).relative_to(root)
    except (OSError, ValueError) as exc:
        raise MediaInvariantError("download-boundary original media escapes its root") from exc
    if stat.S_IMODE(path.stat().st_mode) != 0o400:
        raise MediaInvariantError("download-boundary original media mode is not immutable")
    if path.stat().st_size != len(content) or sha256_file(path) != digest:
        raise MediaInvariantError("download-boundary original media bytes are corrupt")
    return {
        "original_sha256": "sha256:" + digest,
        "original_size_bytes": len(content),
        "original_blob": relative.as_posix(),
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
        changed = False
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
                changed = True
                outbound_rows.append(derivative)
                outbound_rows.sort(key=lambda row: (row["bundle_sha256"], row["sanitized_sha256"]))
                item["outbound_derivatives"] = outbound_rows
        return {**current, "updated_at": _now(), "items": items} if changed else current

    atomic_update_json(path, update, default={}, skip_unchanged=True)


def load_media_provenance(case_dir: Path | str) -> dict[str, Any]:
    path = Path(case_dir) / "media_provenance.json"
    payload = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(payload, dict) or payload.get("schema") != MEDIA_PROVENANCE_SCHEMA:
        raise RuntimeError("media provenance manifest is corrupt")
    return payload


def _hash_rows(path: Path, expected: int, label: str) -> list[str]:
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise MediaInvariantError(f"{label} original hash index is unreadable") from exc
    if (
        not isinstance(payload, list)
        or len(payload) != expected
        or not all(isinstance(item, str) and _SHA256_RE.fullmatch(item) for item in payload)
    ):
        raise MediaInvariantError(f"{label} original hash index does not match working media")
    return payload


def _voice_files(case_dir: Path) -> list[Path]:
    def order(path: Path) -> tuple[int, str]:
        if path.name == "voice.mp3":
            return (1, path.name)
        match = re.fullmatch(r"voice_(\d+)\.mp3", path.name)
        return (int(match.group(1)), path.name) if match else (10**9, path.name)

    return sorted(
        (path for path in case_dir.glob("voice*.mp3") if path.is_file()),
        key=order,
    )


def validate_media_invariants(
    case_dir: Path | str,
    *,
    expected_photos: int,
    expected_voice: int,
) -> dict[str, Any]:
    """Validate the complete original → working provenance set before commit."""
    if expected_photos < 0 or expected_voice < 0:
        raise MediaInvariantError("expected media counts cannot be negative")
    case_dir = Path(case_dir).resolve()
    if case_dir.is_symlink() or not case_dir.is_dir():
        raise MediaInvariantError("case media root is missing or unsafe")

    photos_dir = case_dir / "photos"
    photos = sorted(
        path for path in photos_dir.glob("*")
        if path.is_file() and not path.is_symlink()
    ) if photos_dir.is_dir() and not photos_dir.is_symlink() else []
    voices = _voice_files(case_dir)
    if len(photos) != expected_photos or len(voices) != expected_voice:
        raise MediaInvariantError("working media count does not match assembly")

    photo_hashes = _hash_rows(case_dir / "photo_hashes.json", expected_photos, "photo")
    voice_hashes = _hash_rows(case_dir / "voice_hashes.json", expected_voice, "voice")
    expected_total = expected_photos + expected_voice
    provenance_path = case_dir / "media_provenance.json"
    if expected_total == 0 and not provenance_path.exists():
        return {
            "schema": MEDIA_INVARIANTS_SCHEMA,
            "photos": 0,
            "voice": 0,
            "original_references": 0,
            "unique_original_blobs": 0,
            "working_derivatives": 0,
            "provenance_sha256": None,
        }
    try:
        provenance = load_media_provenance(case_dir)
    except Exception as exc:
        raise MediaInvariantError("media provenance manifest is missing or corrupt") from exc
    items = provenance.get("items")
    if not isinstance(items, list) or len(items) != expected_total:
        raise MediaInvariantError("media provenance count does not match assembly")

    expected_by_kind = {
        "photo": (photos, photo_hashes, WORKING_IMAGE_VERSION, "photos"),
        "voice": (voices, voice_hashes, WORKING_AUDIO_VERSION, "voice"),
    }
    seen: set[tuple[str, int]] = set()
    expected_blobs: set[str] = set()
    for item in items:
        if not isinstance(item, dict) or item.get("kind") not in expected_by_kind:
            raise MediaInvariantError("media provenance item has an invalid kind")
        kind = str(item["kind"])
        files, hashes, transform_version, original_directory = expected_by_kind[kind]
        position = item.get("position")
        if not isinstance(position, int) or not 1 <= position <= len(files):
            raise MediaInvariantError("media provenance position is invalid")
        identity = (kind, position)
        if identity in seen:
            raise MediaInvariantError("media provenance position is duplicated")
        seen.add(identity)

        digest = hashes[position - 1]
        expected_original_hash = "sha256:" + digest
        expected_blob = f"original_media/{original_directory}/{digest}.blob"
        if (
            item.get("original_sha256") != expected_original_hash
            or item.get("original_blob") != expected_blob
            or item.get("working_transform_version") != transform_version
        ):
            raise MediaInvariantError("media provenance binding does not match original hashes")
        expected_blobs.add(expected_blob)

        blob = case_dir / expected_blob
        if blob.is_symlink() or not blob.is_file():
            raise MediaInvariantError("immutable original media blob is missing")
        try:
            blob.resolve(strict=True).relative_to(case_dir)
        except (OSError, ValueError) as exc:
            raise MediaInvariantError("immutable original media blob escapes the case") from exc
        if stat.S_IMODE(blob.stat().st_mode) != 0o400:
            raise MediaInvariantError("immutable original media blob mode is invalid")
        if (
            sha256_file(blob) != digest
            or blob.stat().st_size != item.get("original_size_bytes")
        ):
            raise MediaInvariantError("immutable original media blob hash or size mismatch")

        working = files[position - 1]
        expected_working = working.relative_to(case_dir).as_posix()
        if item.get("working_path") != expected_working:
            raise MediaInvariantError("working media path does not match provenance")
        if working.is_symlink() or not working.is_file():
            raise MediaInvariantError("working media is missing or unsafe")
        if (
            item.get("working_sha256") != "sha256:" + sha256_file(working)
            or item.get("working_size_bytes") != working.stat().st_size
        ):
            raise MediaInvariantError("working media hash or size does not match provenance")
        if not isinstance(item.get("outbound_derivatives"), list):
            raise MediaInvariantError("outbound media provenance is invalid")

    expected_positions = {
        *(('photo', position) for position in range(1, expected_photos + 1)),
        *(('voice', position) for position in range(1, expected_voice + 1)),
    }
    if seen != expected_positions:
        raise MediaInvariantError("media provenance positions are incomplete")
    actual_blobs = {
        path.relative_to(case_dir).as_posix()
        for path in (case_dir / "original_media").glob("**/*.blob")
        if path.is_file()
    }
    if actual_blobs != expected_blobs:
        raise MediaInvariantError("immutable original blob set does not match provenance")

    return {
        "schema": MEDIA_INVARIANTS_SCHEMA,
        "photos": expected_photos,
        "voice": expected_voice,
        "original_references": expected_total,
        "unique_original_blobs": len(expected_blobs),
        "working_derivatives": expected_total,
        "provenance_sha256": "sha256:" + sha256_file(provenance_path),
    }
