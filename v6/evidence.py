"""Read-only projection of accepted extraction evidence for V6 reporting.

Extraction observations cite image *slots*, not unique files. A slot can have
multiple photographs; the projection keeps all candidates rather than
silently choosing one and overstating what the model actually identified.
"""
from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any

from artifact_contracts import validate_extraction
import media_retention
from server_boundary.intake_manifest import assert_outbound_media_admissible

from .crop import profile_crop
from .morphology import MorphologyStop


@dataclass(frozen=True)
class ExtractionEvidence:
    crop: str
    observations: dict[str, str]
    photo_ids: frozenset[str]
    observation_photo_candidates: dict[str, frozenset[str]]


def project_extraction(extraction: dict[str, Any]) -> ExtractionEvidence:
    """Require the full accepted contract and preserve slot ambiguity."""
    try:
        value = validate_extraction(extraction, 'accepted extraction for V6')
        crop = profile_crop(value)
        frames_by_slot: dict[str, set[str]] = {}
        all_files: set[str] = set()
        for frame in value['frames']:
            name = frame['file']
            if name in all_files:
                raise MorphologyStop('duplicate extraction frame file')
            all_files.add(name)
            if frame['usable']:
                frames_by_slot.setdefault(frame['slot'], set()).add(name)
        observations: dict[str, str] = {}
        photo_candidates: dict[str, frozenset[str]] = {}
        for row in value['observations']:
            oid = row['id']
            if oid in observations:
                raise MorphologyStop('duplicate extraction observation')
            candidates = set().union(*(frames_by_slot.get(slot, set())
                                       for slot in row['frames']))
            if not candidates:
                raise MorphologyStop('observation has no usable source photograph')
            what = row['what'].strip()
            appearance = row['appearance'].strip()
            if not what:
                raise MorphologyStop('empty extraction observation')
            observations[oid] = what + (f' — {appearance}' if appearance else '')
            photo_candidates[oid] = frozenset(candidates)
        if not observations:
            raise MorphologyStop('accepted extraction has no observations')
        return ExtractionEvidence(crop, observations, frozenset(all_files), photo_candidates)
    except MorphologyStop:
        raise
    except Exception as exc:
        raise MorphologyStop('accepted extraction cannot be projected for V6') from exc


def trusted_photo_sources(
    case_dir: Path, evidence: ExtractionEvidence,
) -> tuple[dict[str, Path], dict[str, str]]:
    """Bind report images to committed MAX intake, never to model-provided hashes."""
    case_dir = Path(case_dir)
    if not case_dir.is_absolute() or case_dir.is_symlink():
        raise MorphologyStop('case root is not a trusted absolute directory')
    try:
        assert_outbound_media_admissible(case_dir)
        provenance = media_retention.load_media_provenance(case_dir)
        paths: dict[str, Path] = {}
        hashes: dict[str, str] = {}
        for item in provenance['items']:
            if item['kind'] != 'photo':
                continue
            relative = Path(item['working_path'])
            if (len(relative.parts) != 2 or relative.parts[0] != 'photos'
                    or relative.name in paths):
                raise MorphologyStop('photo provenance path is not unique or canonical')
            paths[relative.name] = case_dir / relative
            hashes[relative.name] = item['working_sha256'].removeprefix('sha256:')
        if not evidence.photo_ids <= paths.keys():
            raise MorphologyStop('extraction cites photo outside committed intake')
        return ({key: paths[key] for key in sorted(evidence.photo_ids)},
                {key: hashes[key] for key in sorted(evidence.photo_ids)})
    except MorphologyStop:
        raise
    except Exception as exc:
        raise MorphologyStop('MAX photo provenance is not admissible') from exc
