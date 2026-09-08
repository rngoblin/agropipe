"""Dependency-free crop family mapping shared by deterministic stages."""
from __future__ import annotations


CEREALS = {"пшеница", "ячмень", "рожь", "овёс", "тритикале", "полба"}
REFBOOK_FILES = {"подсолнечник": "sunflower.yaml", "кукуруза": "corn.yaml"}


def crop_family(crop_value: object) -> str | None:
    value = str(crop_value or "").lower()
    if "подсолнечник" in value:
        return "подсолнечник"
    if "кукуруз" in value:
        return "кукуруза"
    if any(crop in value for crop in CEREALS):
        return "колосовые"
    return None
