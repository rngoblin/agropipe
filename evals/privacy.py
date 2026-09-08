"""Deterministic privacy and secret scanning for evaluation fixtures and output."""
from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any, Iterable


_EMAIL = re.compile(r"(?<![\w.+-])[\w.+-]+@[\w-]+(?:\.[\w-]+)+", re.I)
_PHONE = re.compile(r"(?<!\d)(?:\+?7|8)[\s()\-]*\d{3}[\s()\-]*\d{3}[\s\-]*\d{2}[\s\-]*\d{2}(?!\d)")
_ABSOLUTE_PATH = re.compile(r"(?:/Users/|/home/|[A-Za-z]:\\Users\\)")
_SECRET = re.compile(r"\b(?:sk-[A-Za-z0-9_-]{12,}|AKIA[0-9A-Z]{16})\b")
_COORDINATE_TEXT = re.compile(
    r"\b(?:lat(?:itude)?|lon(?:gitude)?|gps|координат(?:а|ы))\s*[:=]\s*-?\d{1,3}(?:\.\d+)?",
    re.I,
)
_IDENTITY_KEYS = {
    "client_name",
    "customer_name",
    "farmer_name",
    "owner",
    "phone",
    "email",
    "contact",
}
_COORDINATE_KEYS = {"lat", "latitude", "lon", "lng", "longitude", "gps", "coordinates"}


def _flatten(value: Any, pointer: str = "") -> Iterable[tuple[str, Any]]:
    yield pointer, value
    if isinstance(value, dict):
        for key, child in value.items():
            token = str(key).replace("~", "~0").replace("/", "~1")
            yield from _flatten(child, f"{pointer}/{token}")
    elif isinstance(value, list):
        for index, child in enumerate(value):
            yield from _flatten(child, f"{pointer}/{index}")


def scan_value(value: Any, forbidden_literals: Iterable[str] = ()) -> list[tuple[str, str]]:
    """Return stable ``(pointer, reason)`` privacy findings."""
    findings: list[tuple[str, str]] = []
    literals = tuple(item.casefold() for item in forbidden_literals if item)
    for pointer, child in _flatten(value):
        key = pointer.rsplit("/", 1)[-1].casefold() if pointer else ""
        if key in _IDENTITY_KEYS and child not in (None, "", [], {}):
            findings.append((pointer, "identity-bearing field is populated"))
        if key in _COORDINATE_KEYS and child not in (None, "", [], {}):
            findings.append((pointer, "coordinate-bearing field is populated"))
        if not isinstance(child, str):
            continue
        detectors = (
            (_EMAIL, "email address"),
            (_PHONE, "phone number"),
            (_ABSOLUTE_PATH, "local absolute path"),
            (_SECRET, "credential-like token"),
            (_COORDINATE_TEXT, "coordinate-like claim"),
        )
        for pattern, label in detectors:
            if pattern.search(child):
                findings.append((pointer, label))
        folded = child.casefold()
        for literal in literals:
            if literal in folded:
                findings.append((pointer, "case-specific forbidden identity marker"))
    return sorted(set(findings))


def scan_fixture_file(path: Path, forbidden_literals: Iterable[str] = ()) -> list[tuple[str, str]]:
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, UnicodeDecodeError):
        try:
            value = path.read_text(encoding="utf-8")
        except UnicodeDecodeError:
            return []
    return scan_value(value, forbidden_literals)
