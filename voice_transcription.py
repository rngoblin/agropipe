"""A-only, restart-safe transcription proof before canonical EXTRACTION input."""
from __future__ import annotations

import json
from pathlib import Path
from typing import Callable

import media_retention
import transcribe
from audio_safety import probe_audio
from state_atomicity import (
    atomic_write_bytes, atomic_write_json, bounded_file_lock, canonical_json_bytes,
    sha256_bytes, sha256_file, fsync_directory,
)


POLICY = "complete-local-voice/v1"
SCHEMA = "agro.voice-transcription/v1.0"
DIRECTORY = ".voice_transcription"
MAX_TRANSCRIPT_BYTES = 256 * 1024
AUDIO_SUFFIXES = {".mp3", ".ogg", ".wav", ".m4a", ".aac", ".webm", ".opus", ".flac"}


class VoiceTranscriptionError(RuntimeError):
    """Content-free, fail-closed error safe for workflow status and logs."""


def _load(path: Path) -> dict:
    if path.is_symlink() or not path.is_file():
        raise VoiceTranscriptionError("voice transcript proof missing or unsafe")
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError, UnicodeError) as exc:
        raise VoiceTranscriptionError("voice transcript proof unreadable") from exc
    if not isinstance(value, dict):
        raise VoiceTranscriptionError("voice transcript proof malformed")
    return value


def _root(case_dir: Path) -> Path:
    root = case_dir / DIRECTORY
    if root.is_symlink():
        raise VoiceTranscriptionError("voice transcript directory unsafe")
    return root


def voice_inputs(case_dir: Path) -> list[dict]:
    """Use committed provenance positions, never directory or mtime ordering."""
    case_dir = Path(case_dir)
    audio = {p.relative_to(case_dir).as_posix() for p in case_dir.rglob("*")
             if p.suffix.lower() in AUDIO_SUFFIXES}
    assembly_path = case_dir / "assembly.json"
    assembly = _load(assembly_path) if assembly_path.exists() else {}
    count = assembly.get("voice", 0)
    if not audio and count == 0:
        return []
    try:
        # Local import avoids coupling the provider-side no-audio path to A.
        from server_boundary.intake_manifest import assert_outbound_media_admissible

        assert_outbound_media_admissible(case_dir)
        rows = sorted(
            (item for item in media_retention.load_media_provenance(case_dir)["items"]
             if item["kind"] == "voice"), key=lambda item: item["position"],
        )
        if {item["working_path"] for item in rows} != audio or len(rows) != count:
            raise ValueError("voice inventory mismatch")
    except Exception as exc:
        raise VoiceTranscriptionError("voice inputs lack valid committed intake provenance") from exc
    return [{key: item[key] for key in (
        "media_id", "position", "original_sha256", "working_path", "working_sha256",
    )} for item in rows]


def _key(audio: dict, identity: dict) -> str:
    return sha256_bytes(canonical_json_bytes({
        "audio_sha256": audio["working_sha256"], "transcriber": identity, "policy": POLICY,
    }))


def _entry_path(root: Path, key: str) -> Path:
    if len(key) != 64 or any(ch not in "0123456789abcdef" for ch in key):
        raise VoiceTranscriptionError("voice transcript key malformed")
    return root / f"{key}.json"


def _success(root: Path, key: str, audio: dict, identity: dict) -> dict:
    row = _load(_entry_path(root, key))
    text = row.get("text")
    if (
        row.get("schema") != SCHEMA or row.get("policy") != POLICY
        or row.get("audio_sha256") != audio["working_sha256"]
        or row.get("transcriber") != identity or row.get("status") != "SUCCESS"
        or not isinstance(text, str) or not text.strip()
        or len(text.encode("utf-8")) > MAX_TRANSCRIPT_BYTES
        or row.get("transcript_sha256") != "sha256:" + sha256_bytes(text.encode("utf-8"))
    ):
        raise VoiceTranscriptionError("voice transcript incomplete or corrupt")
    return row


def _combined(rows: list[dict]) -> bytes:
    # JSON escaping keeps segment boundaries unambiguous even for quoted tags.
    # Only order and text leave A; filenames, audio hashes and engine stay local.
    content = canonical_json_bytes({"voice_segments": [
        {"order": i, "text": row["text"]} for i, row in enumerate(rows, 1)
    ]})
    if len(content) > MAX_TRANSCRIPT_BYTES:
        raise VoiceTranscriptionError("combined voice transcript exceeds text limit")
    return content


def validated_transcript(case_dir: Path) -> tuple[Path, str] | None:
    """Read-only gate; never silently transcribe or accept a partial voice.txt."""
    inputs = voice_inputs(case_dir)
    if not inputs:
        legacy = case_dir / "voice.txt"
        if legacy.is_symlink():
            raise VoiceTranscriptionError("legacy voice transcript unsafe")
        return (legacy, "sha256:" + sha256_file(legacy)) if legacy.is_file() else None
    root = _root(case_dir)
    manifest = _load(root / "manifest.json")
    identity = manifest.get("transcriber")
    if (
        manifest.get("schema") != SCHEMA or manifest.get("policy") != POLICY
        or manifest.get("status") != "COMPLETE" or manifest.get("inputs") != inputs
        or not isinstance(identity, dict) or not identity
    ):
        raise VoiceTranscriptionError("voice transcription missing, stale or incomplete")
    keys = [_key(item, identity) for item in inputs]
    rows = [_success(root, key, item, identity) for key, item in zip(keys, inputs, strict=True)]
    entries = [{"key": key, "status": "SUCCESS", "transcript_sha256": row["transcript_sha256"]}
               for key, row in zip(keys, rows, strict=True)]
    content = _combined(rows)
    target = root / "combined.txt"
    if (
        manifest.get("entries") != entries
        or manifest.get("combined_sha256") != "sha256:" + sha256_bytes(content)
        or target.is_symlink() or not target.is_file() or target.read_bytes() != content
    ):
        raise VoiceTranscriptionError("voice transcript manifest or combined artifact corrupt")
    return target, "sha256:" + sha256_bytes(canonical_json_bytes(manifest))


def ensure_transcripts(
    case_dir: Path, *, transcriber: Callable[[Path], str] | None = None,
    identity: dict | None = None,
) -> dict | None:
    """Commit each successful audio independently; publish completeness last."""
    case_dir = Path(case_dir)
    inputs = voice_inputs(case_dir)
    if not inputs:
        return None
    root = _root(case_dir)
    root.mkdir(mode=0o700, exist_ok=True)
    fsync_directory(case_dir)
    if (root / "transcription.lock").is_symlink():
        raise VoiceTranscriptionError("voice transcription lock unsafe")
    with bounded_file_lock(root / "transcription.lock", timeout_seconds=0):
        try:
            identity = identity if identity is not None else transcribe.transcriber_identity()
            if not isinstance(identity, dict) or not all(identity.get(k) for k in (
                "engine", "engine_version", "model", "adapter_version",
            )):
                raise ValueError("invalid transcriber identity")
        except Exception as exc:
            atomic_write_json(root / "manifest.json", {
                "schema": SCHEMA, "policy": POLICY, "status": "BLOCKED",
                "inputs": inputs, "transcriber": None,
                "entries": [{"status": "TRANSCRIBER_UNAVAILABLE"} for _ in inputs],
            })
            raise VoiceTranscriptionError("local voice transcriber unavailable; no download attempted") from exc
        transcriber = transcriber or transcribe.transcribe
        keys = [_key(item, identity) for item in inputs]
        manifest = {"schema": SCHEMA, "policy": POLICY, "status": "PENDING",
                    "inputs": inputs, "transcriber": identity,
                    "entries": [{"key": key, "status": "PENDING"} for key in keys]}
        # Invalidate the complete view before starting a new/changed generation.
        atomic_write_json(root / "manifest.json", manifest)
        rows = []
        for index, (item, key) in enumerate(zip(inputs, keys, strict=True)):
            try:
                row = _success(root, key, item, identity)
            except VoiceTranscriptionError:
                row = {"schema": SCHEMA, "policy": POLICY, "audio_sha256": item["working_sha256"],
                       "transcriber": identity, "status": "FAILED"}
                try:
                    source = case_dir / item["working_path"]
                    probe_audio(source)
                    text = transcriber(source)
                    if "sha256:" + sha256_file(source) != item["working_sha256"]:
                        raise VoiceTranscriptionError("voice changed during transcription")
                    if not isinstance(text, str):
                        raise ValueError("invalid transcript type")
                    text = text.strip()
                    if not text:
                        row["status"] = "NO_SPEECH"
                    elif len(text.encode("utf-8")) > MAX_TRANSCRIPT_BYTES:
                        raise ValueError("transcript too large")
                    else:
                        row.update(status="SUCCESS", text=text,
                                   transcript_sha256="sha256:" + sha256_bytes(text.encode("utf-8")))
                except Exception:
                    # Provider/decoder diagnostics can contain source text/paths.
                    # Persist only a bounded status, never exception content.
                    row["status"] = "FAILED"
                atomic_write_json(_entry_path(root, key), row)
            manifest["entries"][index] = {"key": key, "status": row["status"]}
            if row["status"] == "SUCCESS":
                manifest["entries"][index]["transcript_sha256"] = row["transcript_sha256"]
            else:
                manifest["status"] = "BLOCKED"
            atomic_write_json(root / "manifest.json", manifest)
            if row["status"] != "SUCCESS":
                raise VoiceTranscriptionError(f"voice transcription {row['status']} at position {index + 1}")
            rows.append(row)
        if voice_inputs(case_dir) != inputs:
            raise VoiceTranscriptionError("voice input manifest changed during transcription")
        content = _combined(rows)
        atomic_write_bytes(root / "combined.txt", content)
        manifest.update(status="COMPLETE", combined_sha256="sha256:" + sha256_bytes(content))
        atomic_write_json(root / "manifest.json", manifest)
        validated_transcript(case_dir)
        return manifest
