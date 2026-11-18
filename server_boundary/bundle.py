"""Immutable A-side outbound bundles and exact privacy clearances."""
from __future__ import annotations

import json
import re
import uuid
from datetime import datetime, timezone
from pathlib import Path

from llm_execution.contracts import StageName
from llm_execution.storage import StorageConflict, write_json_exclusive
from state_atomicity import bounded_file_lock

from .contracts import (
    OutboundBundleManifestV1,
    OutboundBundleV1,
    PrivacyClearanceProofV1,
    PrivacyClearanceRecordV1,
    SanitizedArtifactV1,
    SanitizedMediaV1,
)
from .errors import IntegrityError, PrivacyError
from .security import (
    calculate_clearance_hash,
    calculate_outbound_bundle_hash,
    canonical_json_bytes,
    sha256_bytes,
)


PRIVACY_POLICY_VERSION = "agro.privacy/v1.0"
BUNDLE_SCHEMA = "agro.outbound-bundle/v1.0"
_BUNDLE_HASH_RE = re.compile(r"^sha256:[0-9a-f]{64}$")


def build_outbound_bundle(
    *,
    stage: StageName,
    source_revision_hash: str,
    artifacts: tuple[SanitizedArtifactV1, ...],
    media: tuple[SanitizedMediaV1, ...],
    created_at: datetime,
) -> OutboundBundleV1:
    versions = tuple(sorted({
        *(item.sanitizer_version for item in artifacts),
        *(item.sanitizer_version for item in media),
    }))
    unsigned = {
        "schema": BUNDLE_SCHEMA,
        "stage": stage.value,
        "source_revision_hash": source_revision_hash,
        "privacy_policy_version": PRIVACY_POLICY_VERSION,
        "sanitizer_versions": versions,
        "text_artifact_hashes": tuple(item.sha256 for item in artifacts),
        "media_hashes": tuple(item.sha256 for item in media),
        "created_at": created_at.isoformat(),
        "bundle_sha256": "sha256:" + "0" * 64,
    }
    artifact_rows = [item.model_dump(mode="json", by_alias=True) for item in artifacts]
    media_rows = [item.model_dump(mode="json", by_alias=True) for item in media]
    normalized = OutboundBundleManifestV1.model_validate(unsigned).model_dump(
        mode="json", by_alias=True
    )
    normalized["bundle_sha256"] = calculate_outbound_bundle_hash(
        normalized, artifact_rows, media_rows
    )
    manifest = OutboundBundleManifestV1.model_validate(normalized)
    return OutboundBundleV1(
        manifest=manifest,
        input_artifacts=artifacts,
        ordered_media=media,
    )


def verify_outbound_bundle(bundle: OutboundBundleV1) -> None:
    manifest = bundle.manifest.model_dump(mode="json", by_alias=True)
    artifacts = [
        item.model_dump(mode="json", by_alias=True) for item in bundle.input_artifacts
    ]
    media = [item.model_dump(mode="json", by_alias=True) for item in bundle.ordered_media]
    expected = calculate_outbound_bundle_hash(manifest, artifacts, media)
    if expected != bundle.manifest.bundle_sha256:
        raise IntegrityError("materialized outbound bundle hash mismatch")
    if tuple(item.sha256 for item in bundle.input_artifacts) != bundle.manifest.text_artifact_hashes:
        raise IntegrityError("materialized outbound text manifest mismatch")
    if tuple(item.sha256 for item in bundle.ordered_media) != bundle.manifest.media_hashes:
        raise IntegrityError("materialized outbound media manifest mismatch")


def verify_outbound_content_clear(bundle: OutboundBundleV1) -> None:
    """Run the canonical leak scanner on the exact bytes being materialized."""
    from .privacy import verify_sanitized_artifact, verify_sanitized_media

    for artifact in bundle.input_artifacts:
        verify_sanitized_artifact(artifact)
    for media in bundle.ordered_media:
        verify_sanitized_media(media)


def _semantic_bundle_hash(bundle: OutboundBundleV1) -> str:
    manifest = bundle.manifest.model_dump(mode="json", by_alias=True)
    manifest.pop("created_at", None)
    manifest.pop("bundle_sha256", None)
    return sha256_bytes(canonical_json_bytes({
        "manifest": manifest,
        "input_artifacts": [
            item.model_dump(mode="json", by_alias=True)
            for item in bundle.input_artifacts
        ],
        "ordered_media": [
            item.model_dump(mode="json", by_alias=True)
            for item in bundle.ordered_media
        ],
    }))


def _proof_for(
    bundle: OutboundBundleV1,
    clearance_id: str,
    review_type: str,
) -> PrivacyClearanceProofV1:
    unsigned = {
        "schema": "agro.privacy-clearance-proof/v1.0",
        "clearance_id": clearance_id,
        "bundle_sha256": bundle.manifest.bundle_sha256,
        "policy_version": bundle.manifest.privacy_policy_version,
        "result": "cleared",
        "review_type": review_type,
        "text_artifact_hashes": bundle.manifest.text_artifact_hashes,
        "media_hashes": bundle.manifest.media_hashes,
        "clearance_sha256": "sha256:" + "0" * 64,
    }
    unsigned["clearance_sha256"] = calculate_clearance_hash(unsigned)
    return PrivacyClearanceProofV1.model_validate(unsigned)


def verify_clearance(
    bundle: OutboundBundleV1,
    clearance: PrivacyClearanceRecordV1,
) -> None:
    verify_outbound_bundle(bundle)
    proof = clearance.public_proof
    if clearance.bundle_sha256 != bundle.manifest.bundle_sha256:
        raise PrivacyError("privacy clearance is stale for the current bundle")
    if clearance.policy_version != bundle.manifest.privacy_policy_version:
        raise PrivacyError("privacy clearance policy version is stale")
    if clearance.text_artifact_hashes != bundle.manifest.text_artifact_hashes:
        raise PrivacyError("privacy clearance text hashes are stale")
    if clearance.media_hashes != bundle.manifest.media_hashes:
        raise PrivacyError("privacy clearance media hashes are stale")
    expected_proof = _proof_for(bundle, clearance.clearance_id, clearance.review_type)
    if proof != expected_proof:
        raise IntegrityError("privacy clearance public proof is corrupt")
    if bundle.ordered_media and clearance.review_type not in {
        "human-reviewed", "owner-test-automated", "client-policy-automated"
    }:
        raise PrivacyError("media bundle requires human or scoped owner-test privacy clearance")


class OutboundBundleStore:
    """Content-addressed bundle store inside the case recovery boundary."""

    def __init__(self, case_dir: Path | str):
        self.case_dir = Path(case_dir).resolve()
        self.root = self.case_dir / "remote_bundles"

    def bundle_dir(self, bundle_hash: str) -> Path:
        return self.root / bundle_hash.removeprefix("sha256:")

    def _existing_bundle_dir(self, bundle_hash: str) -> Path:
        if not _BUNDLE_HASH_RE.fullmatch(bundle_hash):
            raise IntegrityError("outbound bundle hash reference is invalid")
        directory = self.bundle_dir(bundle_hash)
        if directory.is_symlink() or not directory.is_dir():
            raise PrivacyError("materialized outbound bundle is missing")
        try:
            directory.resolve(strict=True).relative_to(self.case_dir)
        except (OSError, ValueError) as exc:
            raise IntegrityError("outbound bundle directory escapes the case") from exc
        return directory

    def _secure_directory(self, path: Path) -> None:
        if path.is_symlink():
            raise IntegrityError("outbound bundle directory must not be a symlink")
        path.mkdir(parents=True, exist_ok=True, mode=0o700)
        try:
            path.resolve(strict=True).relative_to(self.case_dir)
        except (OSError, ValueError) as exc:
            raise IntegrityError("outbound bundle directory escapes the case") from exc
        if not path.is_dir() or path.is_symlink():
            raise IntegrityError("outbound bundle path is not a safe directory")

    def materialize(self, bundle: OutboundBundleV1) -> OutboundBundleV1:
        verify_outbound_bundle(bundle)
        verify_outbound_content_clear(bundle)
        self._secure_directory(self.root)
        with bounded_file_lock(self.root / ".bundle.lock"):
            semantic_hash = _semantic_bundle_hash(bundle)
            index_dir = self.root / "_by_material"
            self._secure_directory(index_dir)
            index_path = index_dir / f"{semantic_hash.removeprefix('sha256:')}.json"
            if index_path.is_symlink():
                raise IntegrityError("outbound bundle material index is a symlink")
            if index_path.is_file():
                try:
                    indexed = json.loads(index_path.read_text(encoding="utf-8"))
                    persisted = self.load(indexed["bundle_sha256"])
                except Exception as exc:
                    raise IntegrityError("outbound bundle material index is corrupt") from exc
                if _semantic_bundle_hash(persisted) != semantic_hash:
                    raise IntegrityError("outbound bundle material index is inconsistent")
                verify_outbound_content_clear(persisted)
                return persisted
            directory = self.bundle_dir(bundle.manifest.bundle_sha256)
            target = directory / "bundle.json"
            self._secure_directory(directory)
            if target.is_symlink():
                raise IntegrityError("materialized outbound bundle is a symlink")
            if not target.exists():
                try:
                    write_json_exclusive(target, bundle)
                except StorageConflict:
                    pass
            persisted = self.load(bundle.manifest.bundle_sha256)
            if persisted != bundle:
                raise IntegrityError("content-addressed outbound bundle is not immutable")
            # Rescan the bytes read back from durable storage. Passing the
            # in-memory candidate is insufficient evidence of materialization.
            verify_outbound_content_clear(persisted)
            try:
                write_json_exclusive(
                    index_path,
                    {"bundle_sha256": persisted.manifest.bundle_sha256},
                )
            except StorageConflict:
                pass
            return persisted

    def load(self, bundle_hash: str) -> OutboundBundleV1:
        path = self._existing_bundle_dir(bundle_hash) / "bundle.json"
        if path.is_symlink() or not path.is_file():
            raise PrivacyError("materialized outbound bundle is missing")
        try:
            bundle = OutboundBundleV1.model_validate_json(path.read_text(encoding="utf-8"))
        except Exception as exc:
            raise IntegrityError("materialized outbound bundle is corrupt") from exc
        verify_outbound_bundle(bundle)
        if bundle.manifest.bundle_sha256 != bundle_hash:
            raise IntegrityError("materialized outbound bundle path does not match its hash")
        return bundle

    def resolve_existing(self, candidate: OutboundBundleV1):
        """Read-only canonical material and clearance; never create or repair."""
        verify_outbound_bundle(candidate)
        semantic = _semantic_bundle_hash(candidate)
        directory = self.root / '_by_material'
        path = directory / (semantic.removeprefix('sha256:') + '.json')
        if (self.root.is_symlink() or directory.is_symlink() or path.is_symlink()
                or not path.is_file()):
            raise IntegrityError('missing/noncanonical existing bundle index')
        indexed = json.loads(path.read_bytes())
        if set(indexed) != {'bundle_sha256'}:
            raise IntegrityError('unknown bundle index fields')
        bundle = self.load(indexed['bundle_sha256'])
        if _semantic_bundle_hash(bundle) != semantic:
            raise IntegrityError('existing bundle semantic mismatch')
        verify_outbound_content_clear(bundle)
        clearance = self.load_clearance(bundle.manifest.bundle_sha256)
        verify_clearance(bundle, clearance)
        return bundle, clearance

    def approve(
        self,
        bundle: OutboundBundleV1,
        *,
        actor: str,
        review_type: str,
        now: datetime | None = None,
        note: str | None = None,
    ) -> PrivacyClearanceRecordV1:
        if not actor.strip():
            raise PrivacyError("privacy clearance requires an A-side actor")
        if review_type not in {
            "automated-only", "human-reviewed", "owner-test-automated", "client-policy-automated"
        }:
            raise PrivacyError("unsupported privacy clearance review type")
        if bundle.ordered_media and review_type not in {
            "human-reviewed", "owner-test-automated", "client-policy-automated"
        }:
            raise PrivacyError("media bundle cannot receive unscoped automated clearance")
        persisted = self.materialize(bundle)
        path = self.bundle_dir(persisted.manifest.bundle_sha256) / "privacy_clearance.json"
        with bounded_file_lock(self.root / ".clearance.lock"):
            if path.is_symlink():
                raise IntegrityError("privacy clearance record is a symlink")
            if path.is_file():
                clearance = self.load_clearance(persisted.manifest.bundle_sha256)
                verify_clearance(persisted, clearance)
                return clearance
            clearance_id = "clearance_" + uuid.uuid4().hex
            proof = _proof_for(persisted, clearance_id, review_type)
            record = PrivacyClearanceRecordV1(
                clearance_id=clearance_id,
                bundle_sha256=persisted.manifest.bundle_sha256,
                policy_version=persisted.manifest.privacy_policy_version,
                actor=actor.strip(),
                cleared_at=now or datetime.now(timezone.utc),
                review_type=review_type,
                text_artifact_hashes=persisted.manifest.text_artifact_hashes,
                media_hashes=persisted.manifest.media_hashes,
                note=note,
                public_proof=proof,
            )
            try:
                write_json_exclusive(path, record)
            except StorageConflict:
                return self.load_clearance(persisted.manifest.bundle_sha256)
            return record

    def load_clearance(self, bundle_hash: str) -> PrivacyClearanceRecordV1:
        path = self._existing_bundle_dir(bundle_hash) / "privacy_clearance.json"
        if path.is_symlink() or not path.is_file():
            raise PrivacyError("privacy clearance for outbound bundle is missing")
        try:
            raw = json.loads(path.read_text(encoding="utf-8"))
        except Exception as exc:
            raise IntegrityError("privacy clearance record is corrupt") from exc
        if not isinstance(raw, dict):
            raise IntegrityError("privacy clearance record is corrupt")
        if raw.get("policy_version") != PRIVACY_POLICY_VERSION:
            raise PrivacyError("privacy clearance policy mismatch")
        try:
            return PrivacyClearanceRecordV1.model_validate(raw)
        except Exception as exc:
            raise IntegrityError("privacy clearance record is corrupt") from exc

    def preview(self, bundle: OutboundBundleV1) -> dict:
        """Minimal backend payload for an authenticated operator UI or CLI."""
        from .privacy import decode_content

        return {
            "schema": "agro.privacy-preview/v1.0",
            "stage": bundle.manifest.stage.value,
            "bundle_sha256": bundle.manifest.bundle_sha256,
            "policy_version": bundle.manifest.privacy_policy_version,
            "artifacts": [
                {
                    "role": item.role,
                    "sha256": item.sha256,
                    "content": decode_content(item.content_base64).decode("utf-8"),
                }
                for item in bundle.input_artifacts
            ],
            "media": [
                {
                    "position": item.position,
                    "slot": item.slot.value,
                    "sha256": item.sha256,
                    "width": item.width,
                    "height": item.height,
                }
                for item in bundle.ordered_media
            ],
            "warnings": ["human media review required"] if bundle.ordered_media else [],
        }
