"""Допуск кадров кейса к исходящему пакету по учёту приёма (AUDIT.md, К3, задача Б).

Два рубежа, оба обязательны для любого пакета, без флагов:

1. учёт. Кейс собран приёмом: assembly.json в статусе committed, его копия
   в .state/case-assembly/<assembly_id>.json (пишется сборкой вне каталога
   кейса) совпадает с ним по счётчикам кадров и media_slots, учёт медиа
   (media_provenance.json, неизменяемые исходники, photo_hashes.json)
   проходит media_retention.validate_media_invariants. Файл, подброшенный в
   photos/ мимо приёма, не имеет записи учёта – пакет отвергается, как бы
   файл ни назывался и что бы ни было написано в манифесте.
2. слот. Хеши листков (слот paper) берутся из media_slots обеих копий
   манифеста. Ни одна строка слота не указывает в photos/, и ни исходник,
   ни рабочий файл ни одного кадра не совпадает с листком.

Нарушение – OutboundMediaRejected (PrivacyError): отвергается весь пакет.

Не покрывает (TAILS.md): согласованную подделку всех копий на Server A,
включая .state, и листок, снятый как обычный кадр разбора.
"""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import media_retention
from state_atomicity import sha256_file

from .errors import PrivacyError

ASSEMBLY_SCHEMA = "agro.case-assembly/v1.0"
PAPER_SLOT = "paper"
REASON_CODE = "outbound_media_not_admissible"


class OutboundMediaRejected(PrivacyError):
    """Кадры кейса не допущены к исходящему пакету по учёту приёма."""


def assembly_index_path(case_dir: Path, assembly_id: str) -> Path:
    """То же место, что intake._assembly_index_path: CASES_DIR.parent/.state."""
    return case_dir.parent.parent / ".state" / "case-assembly" / f"{assembly_id}.json"


def _load(path: Path, label: str) -> dict[str, Any]:
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise OutboundMediaRejected(f"{label} is missing or unreadable") from exc
    if not isinstance(value, dict):
        raise OutboundMediaRejected(f"{label} is not a JSON object")
    return value


def _paper_hashes(rows: Any, label: str) -> set[str]:
    if not isinstance(rows, list):
        raise OutboundMediaRejected(f"{label} media_slots is invalid")
    hashes = set()
    for row in rows:
        if not isinstance(row, dict) or not isinstance(row.get("sha256"), str):
            raise OutboundMediaRejected(f"{label} media_slots row is invalid")
        if row.get("slot") == PAPER_SLOT:
            if str(row.get("path", "")).split("/", 1)[0] == "photos":
                raise OutboundMediaRejected(f"{label} places a paper slot inside photos/")
            hashes.add(row["sha256"])
    return hashes


def assert_outbound_media_admissible(case_dir: Path | str) -> None:
    case_dir = Path(case_dir).resolve()
    if (case_dir / "V7_HANDOFF.json").exists() or (case_dir / "V7_HANDOFF.json").is_symlink():
        raise OutboundMediaRejected("case inference is owned by v7")
    assembly = _load(case_dir / "assembly.json", "case assembly manifest")
    if (
        assembly.get("schema") != ASSEMBLY_SCHEMA
        or assembly.get("status") != "committed"
        or assembly.get("case_id") != case_dir.name
        or not isinstance(assembly.get("assembly_id"), str)
    ):
        raise OutboundMediaRejected("case is not a committed intake assembly")
    index = _load(assembly_index_path(case_dir, assembly["assembly_id"]), "assembly index copy")

    # рубеж 1: копия вне кейса совпадает с манифестом кейса
    for key in ("schema", "assembly_id", "case_id", "status", "photos", "voice"):
        if index.get(key) != assembly.get(key):
            raise OutboundMediaRejected(f"case assembly manifest diverges from its index copy: {key}")
    paper = _paper_hashes(assembly.get("media_slots", []), "case assembly manifest")
    if _paper_hashes(index.get("media_slots", []), "assembly index copy") != paper:
        raise OutboundMediaRejected("case assembly manifest diverges from its index copy: media_slots")

    # рубеж 1: учёт медиа приёма
    try:
        media_retention.validate_media_invariants(
            case_dir,
            expected_photos=int(assembly["photos"]),
            expected_voice=int(assembly["voice"]),
        )
    except (KeyError, TypeError, ValueError, media_retention.MediaInvariantError) as exc:
        raise OutboundMediaRejected("case media is not covered by intake provenance") from exc

    # рубеж 2: ни один кадр не совпадает с листком
    if not paper:
        return
    items = (
        media_retention.load_media_provenance(case_dir).get("items", [])
        if (case_dir / "media_provenance.json").is_file()
        else []
    )
    for item in items:
        if item.get("original_sha256") in paper or item.get("working_sha256") in paper:
            raise OutboundMediaRejected("a paper slot sheet is recorded as case media")
    photos = case_dir / "photos"
    for path in sorted(photos.glob("*")) if photos.is_dir() else []:
        if path.is_file() and "sha256:" + sha256_file(path) in paper:
            raise OutboundMediaRejected("a paper slot sheet is present in photos/")
