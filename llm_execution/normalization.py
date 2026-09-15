"""Deterministic, evidence-preserving normalization of validated model output."""
from __future__ import annotations

import copy
import hashlib
from collections import Counter
from typing import Any

from version_rows import canonical_order

from .contracts import (
    HypothesisOrderEvidence,
    NormalizationProvenance,
    NormalizedHypothesisRow,
    StageName,
)
from .storage import canonical_json_bytes


class NormalizationError(ValueError):
    """Raised when normalization cannot prove that it changed ordering only."""


def _sha256(payload: Any) -> str:
    return "sha256:" + hashlib.sha256(canonical_json_bytes(payload)).hexdigest()


def _row_evidence(row: dict[str, Any], original_index: int) -> NormalizedHypothesisRow:
    return NormalizedHypothesisRow(
        original_index=original_index,
        name=row["name"],
        probability=row["p"],
        row_sha256=_sha256(row),
    )


def _assert_order_only(
    before: dict[str, Any],
    after: dict[str, Any],
) -> None:
    if set(before) != set(after):
        raise NormalizationError("normalization changed root fields")
    for key in before:
        if key != "objects" and before[key] != after[key]:
            raise NormalizationError(f"normalization changed substantive field {key!r}")

    before_objects = before.get("objects", [])
    after_objects = after.get("objects", [])
    if len(before_objects) != len(after_objects):
        raise NormalizationError("normalization changed object count")
    for object_index, (raw_object, normalized_object) in enumerate(
        zip(before_objects, after_objects, strict=True)
    ):
        if set(raw_object) != set(normalized_object):
            raise NormalizationError(
                f"normalization changed fields for objects[{object_index}]"
            )
        for key in raw_object:
            if key != "versions" and raw_object[key] != normalized_object[key]:
                raise NormalizationError(
                    f"normalization changed objects[{object_index}].{key}"
                )
        raw_rows = Counter(canonical_json_bytes(row) for row in raw_object["versions"])
        normalized_rows = Counter(
            canonical_json_bytes(row) for row in normalized_object["versions"]
        )
        if raw_rows != normalized_rows:
            raise NormalizationError(
                f"normalization changed hypothesis content for objects[{object_index}]"
            )


def normalize_stage_output(
    stage: StageName,
    structurally_validated: dict[str, Any],
) -> tuple[dict[str, Any], NormalizationProvenance | None]:
    """Return a detached canonical value before semantic validation.

    Reasoning hypothesis rows follow CLAUDE.md rule 4 (AUDIT.md, В2): real
    versions are ordered by descending integer probability, every
    «не определено» row goes last regardless of its weight. The order is
    computed by version_rows.canonical_order, shared with CHECK_REASONING.py.
    Python's stable sort preserves provider order for equal probabilities, which
    is the declared deterministic tie-breaker. Structural validation must run
    first, so this function never coerces malformed probability values.
    """
    if stage != StageName.REASONING:
        return copy.deepcopy(structurally_validated), None

    raw = copy.deepcopy(structurally_validated)
    normalized = copy.deepcopy(structurally_validated)
    evidence: list[HypothesisOrderEvidence] = []

    for object_index, item in enumerate(normalized.get("objects", [])):
        rows = item["versions"]
        ordered = [(index, rows[index]) for index in canonical_order(rows)]
        item["versions"] = [row for _, row in ordered]
        original_rows = raw["objects"][object_index]["versions"]
        evidence.append(HypothesisOrderEvidence(
            object_index=object_index,
            object_label=item["label"],
            before=tuple(
                _row_evidence(row, index) for index, row in enumerate(original_rows)
            ),
            after=tuple(_row_evidence(row, index) for index, row in ordered),
        ))

    _assert_order_only(raw, normalized)
    input_hash = _sha256(raw)
    output_hash = _sha256(normalized)
    provenance = NormalizationProvenance(
        stage=stage,
        changed=input_hash != output_hash,
        input_sha256=input_hash,
        output_sha256=output_hash,
        objects=tuple(evidence),
    )
    return normalized, provenance
