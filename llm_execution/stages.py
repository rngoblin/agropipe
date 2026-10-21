"""Deterministic stage definitions, input manifests and validation adapters."""
from __future__ import annotations

import json
import tempfile
import uuid
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable

from artifact_contracts import (
    EXTRACTION_SCHEMA,
    REASONING_SCHEMA,
    load_cropcalc,
    load_extraction,
    load_score,
    validate_extraction,
    validate_provider_extraction,
    validate_reasoning,
)
from crop_domain import REFBOOK_FILES, crop_family
from extraction.CHECK_EXTRACTION import check as check_extraction
from reasoning.CHECK_REASONING import check as check_reasoning

from .contracts import (
    ArtifactScope,
    GenerationRequirements,
    InputArtifact,
    LLMRequest,
    OrderedMedia,
    StageName,
)
from .prompts import REPOSITORY_ROOT, load_prompt, sha256_bytes
from .providers import HydratedArtifact, HydratedMedia, ProviderInputs
from .storage import canonical_json_bytes


MEDIA_TYPES = {
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".png": "image/png",
    ".webp": "image/webp",
}

SLOT_STEMS = (
    "paper",
    "field",
    "row",
    "plant",
    "close",
    "back",
    "split",
    "ruler",
    "frame",
)
SLOT_INDEX = {stem: index for index, stem in enumerate(SLOT_STEMS)}


class StageInputError(ValueError):
    pass


class StaleCaseRevision(RuntimeError):
    pass


StructuralValidator = Callable[[dict[str, Any], str], dict[str, Any]]


@dataclass(frozen=True)
class StageDefinition:
    name: StageName
    prompt_id: str
    expected_output_schema: str
    output_filename: str
    structural_validator: StructuralValidator


STAGES = {
    StageName.EXTRACTION: StageDefinition(
        name=StageName.EXTRACTION,
        prompt_id="extraction.v2",
        expected_output_schema=EXTRACTION_SCHEMA,
        output_filename="extraction.json",
        structural_validator=validate_provider_extraction,
    ),
    StageName.REASONING: StageDefinition(
        name=StageName.REASONING,
        prompt_id="reasoning.v2",
        expected_output_schema=REASONING_SCHEMA,
        output_filename="reasoning.json",
        structural_validator=validate_reasoning,
    ),
}


def _hash_file(path: Path) -> str:
    digest_content = path.read_bytes()
    return sha256_bytes(digest_content)


def _artifact(role: str, path: Path, scope: ArtifactScope, root: Path) -> InputArtifact:
    if path.is_symlink():
        raise StageInputError(f"symbolic links are not accepted as stage inputs: {path}")
    if not path.is_file():
        raise StageInputError(f"required stage input is missing: {path}")
    content_hash = _hash_file(path)
    return InputArtifact(
        role=role,
        scope=scope,
        relative_path=path.relative_to(root).as_posix(),
        media_type="application/json" if path.suffix == ".json" else "text/plain",
        size_bytes=path.stat().st_size,
        sha256=content_hash,
        revision=content_hash,
    )


def _media_order(path: Path) -> tuple[int, str, str]:
    return (SLOT_INDEX.get(path.stem.casefold(), len(SLOT_STEMS)), path.name.casefold(), path.name)


def _ordered_media(case_dir: Path) -> tuple[OrderedMedia, ...]:
    photos_dir = case_dir / "photos"
    if not photos_dir.is_dir():
        raise StageInputError(f"photos directory is missing: {photos_dir}")
    paths = [
        path
        for path in photos_dir.iterdir()
        if path.is_file() and path.suffix.lower() in MEDIA_TYPES
    ]
    if not paths:
        raise StageInputError(f"no supported photos in {photos_dir}")
    rows = []
    for position, path in enumerate(sorted(paths, key=_media_order), start=1):
        if path.is_symlink():
            raise StageInputError(f"symbolic links are not accepted as media: {path}")
        content_hash = _hash_file(path)
        rows.append(OrderedMedia(
            position=position,
            relative_path=path.relative_to(case_dir).as_posix(),
            media_type=MEDIA_TYPES[path.suffix.lower()],
            size_bytes=path.stat().st_size,
            sha256=content_hash,
            revision=content_hash,
        ))
    return tuple(rows)


def _transcript_input(case_dir: Path) -> InputArtifact | None:
    from voice_transcription import validated_transcript

    proof = validated_transcript(case_dir)
    if proof is None:
        return None
    path, revision = proof
    return _artifact("transcript", path, ArtifactScope.CASE, case_dir).model_copy(
        update={"revision": revision}
    )


def _extraction_inputs(case_dir: Path) -> tuple[tuple[InputArtifact, ...], tuple[OrderedMedia, ...]]:
    artifacts = [_artifact("intake", case_dir / "intake.md", ArtifactScope.CASE, case_dir)]
    transcript = _transcript_input(case_dir)
    if transcript is not None:
        artifacts.append(transcript)
    return tuple(artifacts), _ordered_media(case_dir)


def _reasoning_inputs(case_dir: Path) -> tuple[tuple[InputArtifact, ...], tuple[OrderedMedia, ...]]:
    extraction_path = case_dir / "extraction.json"
    score_path = case_dir / "score.json"
    cropcalc_path = case_dir / "cropcalc.json"

    extraction = load_extraction(extraction_path)
    load_score(score_path)
    load_cropcalc(cropcalc_path)

    artifacts = [
        _artifact("extraction", extraction_path, ArtifactScope.CASE, case_dir),
        _artifact("score", score_path, ArtifactScope.CASE, case_dir),
        _artifact("cropcalc", cropcalc_path, ArtifactScope.CASE, case_dir),
    ]
    # Optional, narrowly projected owner-reported treatment history. The full
    # intake remains A-only and is never part of the reasoning package.
    treatment_path = case_dir / "treatment_history.md"
    if treatment_path.is_file():
        artifacts.append(_artifact("treatment_history", treatment_path, ArtifactScope.CASE, case_dir))
    crop_value = extraction["identification"]["crop"]["value"]
    family = crop_family(crop_value)
    refbook_name = REFBOOK_FILES.get(family) if family else None
    if refbook_name:
        refbook_path = REPOSITORY_ROOT / "refbook" / refbook_name
        artifacts.append(_artifact(
            "refbook",
            refbook_path,
            ArtifactScope.REPOSITORY,
            REPOSITORY_ROOT,
        ))
    return tuple(artifacts), ()


def _manifest_payload(
    artifacts: tuple[InputArtifact, ...],
    media: tuple[OrderedMedia, ...],
) -> dict[str, Any]:
    return {
        "artifacts": [item.model_dump(mode="json") for item in artifacts],
        "ordered_media": [item.model_dump(mode="json") for item in media],
    }


def _manifest_hash(payload: dict[str, Any]) -> str:
    return sha256_bytes(canonical_json_bytes(payload))


def build_request(
    stage: StageName | str,
    case_dir: Path | str,
    *,
    request_id: str | None = None,
    created_at: datetime | None = None,
    attempt_number: int = 1,
    generation: GenerationRequirements | None = None,
) -> LLMRequest:
    stage = StageName(stage)
    case_dir = Path(case_dir).resolve()
    if not case_dir.is_dir():
        raise StageInputError(f"case directory is missing: {case_dir}")

    prompt = load_prompt(stage)
    definition = STAGES[stage]
    if stage == StageName.EXTRACTION:
        artifacts, media = _extraction_inputs(case_dir)
    else:
        artifacts, media = _reasoning_inputs(case_dir)

    manifest = _manifest_payload(artifacts, media)
    case_revision = _manifest_hash(manifest)
    manifest_with_prompt = dict(manifest)
    manifest_with_prompt["prompt_hash"] = prompt.sha256

    resolved_generation = generation or GenerationRequirements()
    idempotency_material = {
        "stage": stage.value,
        "case_revision": case_revision,
        "prompt_id": definition.prompt_id,
        "prompt_version": prompt.spec.version,
        "prompt_hash": prompt.sha256,
        "input_manifest_hash": _manifest_hash(manifest_with_prompt),
        "expected_output_schema": definition.expected_output_schema,
        "generation": resolved_generation.model_dump(mode="json"),
        "attempt_number": attempt_number,
    }
    logical_digest = sha256_bytes(canonical_json_bytes(idempotency_material)).split(":", 1)[1]

    return LLMRequest(
        request_id=request_id or "req_" + uuid.uuid4().hex,
        idempotency_key="idem_" + logical_digest,
        case_id=case_dir.name,
        case_revision=case_revision,
        stage=stage,
        prompt_id=definition.prompt_id,
        prompt_version=prompt.spec.version,
        prompt_path=prompt.spec.relative_path,
        prompt_hash=prompt.sha256,
        input_artifacts=artifacts,
        ordered_media=media,
        input_manifest_hash=_manifest_hash(manifest_with_prompt),
        expected_output_schema=definition.expected_output_schema,
        generation=resolved_generation,
        attempt_number=attempt_number,
        created_at=created_at or datetime.now(timezone.utc),
    )


def _resolved_input_path(case_dir: Path, item: InputArtifact) -> Path:
    root = case_dir if item.scope == ArtifactScope.CASE else REPOSITORY_ROOT
    declared_path = root / item.relative_path
    if declared_path.is_symlink():
        raise StageInputError(f"symbolic links are not accepted as stage inputs: {declared_path}")
    path = declared_path.resolve()
    try:
        path.relative_to(root.resolve())
    except ValueError as exc:
        raise StageInputError(f"input escapes its declared scope: {item.relative_path}") from exc
    return path


def hydrate_request(request: LLMRequest, case_dir: Path | str) -> ProviderInputs:
    case_dir = Path(case_dir).resolve()
    if request.stage == StageName.EXTRACTION:
        current_transcript = _transcript_input(case_dir)
        expected_transcripts = tuple(a for a in request.input_artifacts if a.role == "transcript")
        if expected_transcripts != ((current_transcript,) if current_transcript is not None else ()):
            raise StaleCaseRevision("voice input or transcript provenance changed")
    prompt = load_prompt(request.stage)
    if (
        prompt.spec.prompt_id != request.prompt_id
        or prompt.spec.version != request.prompt_version
        or prompt.spec.relative_path != request.prompt_path
        or prompt.sha256 != request.prompt_hash
    ):
        raise StaleCaseRevision("prompt identity or content changed after request construction")

    artifacts = []
    for item in request.input_artifacts:
        path = _resolved_input_path(case_dir, item)
        content = path.read_bytes()
        if path.is_symlink() or len(content) != item.size_bytes or sha256_bytes(content) != item.sha256:
            raise StaleCaseRevision(f"input artifact changed: {item.relative_path}")
        artifacts.append(HydratedArtifact(
            role=item.role,
            media_type=item.media_type,
            content=content,
        ))

    media = []
    for item in request.ordered_media:
        declared_path = case_dir / item.relative_path
        if declared_path.is_symlink():
            raise StageInputError(f"symbolic links are not accepted as media: {declared_path}")
        path = declared_path.resolve()
        try:
            path.relative_to(case_dir)
        except ValueError as exc:
            raise StageInputError(f"media escapes case directory: {item.relative_path}") from exc
        content = path.read_bytes()
        if path.is_symlink() or len(content) != item.size_bytes or sha256_bytes(content) != item.sha256:
            raise StaleCaseRevision(f"media changed: {item.relative_path}")
        media.append(HydratedMedia(
            position=item.position,
            relative_path=item.relative_path,
            media_type=item.media_type,
            content=content,
        ))
    return ProviderInputs(
        prompt_text=prompt.content,
        artifacts=tuple(artifacts),
        ordered_media=tuple(media),
    )


def assert_request_fresh(request: LLMRequest, case_dir: Path | str) -> None:
    try:
        current = build_request(
            request.stage,
            case_dir,
            request_id=request.request_id,
            created_at=request.created_at,
            attempt_number=request.attempt_number,
            generation=request.generation,
        )
    except Exception as exc:
        raise StaleCaseRevision(f"current stage inputs are no longer valid: {exc}") from exc
    if current.case_revision != request.case_revision:
        raise StaleCaseRevision(
            f"case revision changed: expected {request.case_revision}, got {current.case_revision}"
        )
    if current.input_manifest_hash != request.input_manifest_hash:
        raise StaleCaseRevision("input manifest or prompt changed after request construction")


def validate_structure(stage: StageName, payload: dict[str, Any], source: str) -> dict[str, Any]:
    return STAGES[stage].structural_validator(payload, source)


def _json_artifact(inputs: ProviderInputs, role: str) -> dict[str, Any]:
    for item in inputs.artifacts:
        if item.role == role:
            value = json.loads(item.content.decode("utf-8"))
            if not isinstance(value, dict):
                raise StageInputError(f"{role} input must be a JSON object")
            return value
    raise StageInputError(f"request does not contain required {role} input")


def validate_semantics(
    stage: StageName,
    payload: dict[str, Any],
    inputs: ProviderInputs,
    *,
    require_complete_media_manifest: bool = True,
) -> list[str]:
    if stage == StageName.REASONING:
        return check_reasoning(
            payload,
            _json_artifact(inputs, "score"),
            _json_artifact(inputs, "extraction"),
            _json_artifact(inputs, "cropcalc"),
        )

    with tempfile.TemporaryDirectory(prefix="agropipe_llm_semantic_") as temporary:
        root = Path(temporary)
        photos = root / "photos"
        photos.mkdir()
        for media in inputs.ordered_media:
            (photos / Path(media.relative_path).name).write_bytes(media.content)
        candidate = root / "extraction.json"
        candidate.write_bytes(canonical_json_bytes(payload))
        return check_extraction(
            str(candidate),
            expected_media_filenames=(
                tuple(Path(media.relative_path).name for media in inputs.ordered_media)
                if require_complete_media_manifest else None
            ),
        )
