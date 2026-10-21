"""Verified A-only projection of the owner's seven seed-treatment facts.

The full intake never crosses to Server B for reasoning. The projected line
contains only exact product/dose pairs that survived the existing sanitizer.
"""
from __future__ import annotations

from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation
import hashlib
import re

from server_boundary.privacy import sanitize_intake_with_evidence
from server_boundary.privacy_evidence import AUTO_CLEAR


EXPECTED = (
    ("Янтари Семена А", Decimal("0.5")),
    ("Янтари Семена Б", Decimal("0.5")),
    ("Суперфосфор", Decimal("1")),
    ("Триагро", Decimal("0.25")),
    ("Тиара", Decimal("0.5")),
    ("Гуми-20М Б 5:6:9", Decimal("0.25")),
    ("Альбит", Decimal("0.05")),
)


class TreatmentProjectionStop(ValueError):
    pass


def project(raw_intake: bytes, case_id: str) -> tuple[bytes, str]:
    """Return a minimal outbound line and SHA256 of the unchanged source."""
    source_sha = "sha256:" + hashlib.sha256(raw_intake).hexdigest()
    sanitized, _, evidence = sanitize_intake_with_evidence(
        raw_intake, case_id, source_revision=source_sha, stage="reasoning",
        created_at=datetime.now(timezone.utc),
    )
    if evidence.disposition != AUTO_CLEAR:
        raise TreatmentProjectionStop("owner treatment history needs privacy review")
    lines = [line for line in sanitized.decode("utf-8").splitlines()
             if re.match(r"^\s*обработка\s+семян\s*:", line, re.I)]
    if len(lines) != 1:
        raise TreatmentProjectionStop("one complete seed-treatment line is required")
    _, _, body = lines[0].partition(":")
    observed = []
    for item in body.split(";"):
        match = re.fullmatch(
            r"\s*(?P<name>[^—–;]+?)\s*[—–]\s*"
            r"(?P<dose>\d+(?:[.,]\d+)?)\s*л/т\s*\.?\s*",
            item,
            re.I,
        )
        if match is None:
            # Supplementary totals, solvent or redacted details are not a
            # treatment. They stay on A and are never copied to the packet.
            continue
        try:
            dose = Decimal(match["dose"].replace(",", "."))
        except InvalidOperation as exc:
            raise TreatmentProjectionStop("invalid treatment dose") from exc
        name = match["name"].strip()
        if name.casefold() in {"общий расход препаратов", "рабочий раствор"}:
            continue
        observed.append((name, dose, match.group().strip().rstrip(".")))
    if len(observed) != len(EXPECTED) or [(name, dose) for name, dose, _ in observed] != list(EXPECTED):
        raise TreatmentProjectionStop("owner treatment names or doses differ from approved facts")
    rendered = ("обработка семян: " + "; ".join(item for _, _, item in observed) + "\n").encode("utf-8")
    second, _, second_evidence = sanitize_intake_with_evidence(
        rendered, case_id, source_revision=source_sha, stage="reasoning",
        created_at=datetime.now(timezone.utc),
    )
    if second_evidence.disposition != AUTO_CLEAR or second.strip() != rendered.strip():
        raise TreatmentProjectionStop("projected treatment line is not privacy-stable")
    # The canonical intake sanitizer prepends one separator newline to a
    # free-text-only document. Persist that canonical form so the later A
    # boundary does not change bytes or provenance at job creation.
    return second, source_sha
