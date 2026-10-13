"""Client status from validated artifacts, separate from hypothesis ranking.

The current diagnostic contract has no source-bound confirmation field. Neither
NORMAL, free-text assertions, nor a hypothesis weight can establish a cause.
No persisted schema fields or probabilities are changed here.
"""
from dataclasses import dataclass
import re

from diagnostic_policy import Mode, diagnostic_mode
from version_rows import lead_is_distinct


@dataclass(frozen=True)
class PresentationStatus:
    mode: Mode
    label_key: str
    established: bool = False


def diagnostic_status(reasoning: dict, extraction=None, score=None) -> PresentationStatus:
    mode = diagnostic_mode(extraction, score).mode
    diagnosis = reasoning.get("verdict", {}).get("diagnosis", "")
    insufficient = re.search(
        r"недостаточно (?:данных|наблюдений|материалов)|insufficient (?:evidence|observations|data)",
        diagnosis, re.I)
    if mode == Mode.OBSERVATION_ONLY or insufficient:
        key = "diagnostic_insufficient"
    elif mode == Mode.LIMITED:
        key = "diagnostic_limited"
    elif re.search(r"не установлен|не подтвержд|not established|not confirmed", diagnosis, re.I):
        key = "canonical_diagnosis_not_established"
    elif any(lead_is_distinct(o.get("versions", [])) for o in reasoning.get("objects", [])):
        key = "diagnostic_hypothesis"
    else:
        key = "canonical_diagnosis_not_established"
    return PresentationStatus(mode, key)


def diagnostic_footer(status: PresentationStatus, applicability_level: str, t: dict) -> str:
    clauses = [t["footer_no_visit"], t["footer_species_none"]]
    if status.label_key != "canonical_diagnosis_not_established":
        clauses.append(t[status.label_key])
    if applicability_level != "актуально":
        clauses.extend([t["footer_conditional"], t["footer_not_a_basis"]])
    return " · ".join(clauses)
