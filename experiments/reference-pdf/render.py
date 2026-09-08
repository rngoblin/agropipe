#!/usr/bin/env python3
"""Render the reference agronomic conclusion specimen.

Usage:
    .venv/bin/python experiments/reference-pdf/render.py [case.json] [output.pdf]

The renderer reads the ordinary project case contract. It does not mutate the
case and does not depend on the production renderer. The default invocation
uses buguruslan_corn and writes output/pdf/template.pdf.
"""

from __future__ import annotations

import copy
import json
import os
import re
import sys
from pathlib import Path
from urllib.parse import unquote, urlparse

from jinja2 import Environment, FileSystemLoader, StrictUndefined

os.environ.setdefault("SOURCE_DATE_EPOCH", "0")

from weasyprint import HTML


HERE = Path(__file__).resolve().parent
REPO_ROOT = HERE.parent.parent
DEFAULT_CASE = REPO_ROOT / "cases" / "buguruslan_corn" / "case.json"
DEFAULT_OUTPUT = REPO_ROOT / "output" / "pdf" / "template.pdf"

sys.path.insert(0, str(REPO_ROOT))
from i18n.loader import load_lang  # noqa: E402


def _clean_label(value: str) -> str:
    """Remove internal identifiers from labels without changing their meaning."""
    value = re.sub(r"\s*\((?:obs_[^)]+|объект\s+[A-ZА-Я])\)\s*$", "", value or "")
    return value.strip()


def _source_note(text: str) -> str:
    """Turn the internal protection note into a client-facing verification note."""
    if not text:
        return ""
    text = text.replace(
        "Действующее вещество указано в общем виде по общему агрономическому знанию – "
        "справочника действующих веществ пока нет.",
        "",
    )
    text = text.replace(
        "Регламентные показатели применения не приводятся, поле регламента – ТРЕБУЕТ СВЕРКИ. ",
        "Регистрацию на культуре и регламентные показатели применения необходимо проверить. ",
    )
    text = text.replace(
        "Указывается только действующее вещество, регистрацию на культуре проверить. ",
        "",
    )
    text = re.sub(
        r"Схема – профилактика следующего сева, опирается на ведущую версию текущего ряда \(\d+\)\.",
        "Схема относится к профилактике следующего сева и основана на основной диагностической версии.",
        text,
    )
    return re.sub(r"\s+", " ", text).strip()


def _deadline_parts(window: str) -> tuple[str, str]:
    window = (window or "").strip()
    if "окно обработки отсутствует" in window.lower():
        title = "Обработка в текущем сезоне не назначается"
        reason = window.split(":", 1)[1].strip() if ":" in window else window
        return title, reason
    first, separator, rest = window.partition(".")
    return first.strip(), rest.strip() if separator else ""


def _confidence_note(data: dict) -> str:
    missing = data.get("not_checked") or []
    survey = data.get("survey") or []
    parts: list[str] = []
    if missing:
        parts.append(missing[0].get("what", "").strip())
    if survey:
        parts.append(survey[0].get("what", "").strip().lower())
    parts = [part for part in parts if part]
    if not parts:
        return "Ключевые ограничения исходных данных указаны в разделе 09."
    return "Ключевые ограничения: " + "; ".join(parts) + "."


def _print_photo_uri(src: str, case_id: str) -> str:
    """Prefer an existing print copy and never create or alter case files."""
    if not src or not src.startswith("file://"):
        return src
    original = Path(unquote(urlparse(src).path))
    candidates = [
        original.parent / "_print" / f"{original.stem}.jpg",
        REPO_ROOT / "cases" / case_id / "photos" / "_print" / f"{original.stem}.jpg",
    ]
    for candidate in candidates:
        if candidate.is_file():
            return candidate.resolve().as_uri()
    return src


def _prepare(data: dict) -> dict:
    data = copy.deepcopy(data)
    t = load_lang("ru")
    meta = data.setdefault("meta", {})
    meta["executor"] = t["executor_name"]

    objects = data.get("objects") or []
    for obj in objects:
        obj["label"] = _clean_label(obj.get("label", ""))
        for version in obj.get("versions") or []:
            if version.get("name", "").strip().lower() == "не определено":
                version["pro"] = (
                    "Доступные материалы не позволяют однозначно отнести признак "
                    "к одной диагностической версии."
                )

    lead = objects[0]["versions"][0] if objects and objects[0].get("versions") else {
        "name": data.get("verdict", {}).get("diagnosis", "Диагностические версии не сформированы"),
        "p": None,
    }
    alternatives = objects[0]["versions"][1:] if objects and objects[0].get("versions") else []
    deadline_title, deadline_reason = _deadline_parts(data.get("verdict", {}).get("window", ""))
    data["donts"] = [
        (
            "Считать диагноз окончательно подтверждённым: лабораторное подтверждение отсутствует."
            if "Считать диагноз установленным как вердикт" in item
            else item
        )
        for item in data.get("donts") or []
    ]
    data["photos"] = [
        {**photo, "src": _print_photo_uri(photo.get("src", ""), meta.get("case_id", ""))}
        for photo in data.get("photos") or []
    ]

    data["view"] = {
        "lead": lead,
        "alternatives": alternatives,
        "confidence_note": _confidence_note(data),
        "deadline_title": deadline_title,
        "deadline_reason": deadline_reason,
        "confidence_band_short": data.get("verdict", {}).get("confidence_band", "").split(".", 1)[0],
        "protection_note": _source_note(data.get("protection_note", "")),
        "analyst": t["analyst_name"],
    }
    return data


def render(case_path: Path, output_path: Path) -> int:
    data = json.loads(case_path.read_text(encoding="utf-8"))
    data = _prepare(data)

    env = Environment(
        loader=FileSystemLoader(HERE),
        autoescape=True,
        undefined=StrictUndefined,
        finalize=lambda value: "–" if value is None else value,
    )
    template = env.get_template("template.html.j2")
    html = template.render(**data)

    output_path.parent.mkdir(parents=True, exist_ok=True)
    output_path.with_suffix(".html").write_text(html, encoding="utf-8")
    document = HTML(string=html, base_url=str(HERE)).render()
    document.write_pdf(
        str(output_path),
        custom_metadata=True,
        pdf_identifier=b"agropipe-reference-template-v1",
    )
    if not output_path.read_bytes().startswith(b"%PDF"):
        raise RuntimeError(f"PDF was not created: {output_path}")
    return len(document.pages)


if __name__ == "__main__":
    if len(sys.argv) > 3:
        raise SystemExit("Usage: render.py [case.json] [output.pdf]")
    source = Path(sys.argv[1]).resolve() if len(sys.argv) >= 2 else DEFAULT_CASE
    output = Path(sys.argv[2]).resolve() if len(sys.argv) == 3 else DEFAULT_OUTPUT
    page_count = render(source, output)
    print(f"{page_count} pages: {output}")
