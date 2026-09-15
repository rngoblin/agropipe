"""Футер «вид определён» и карточка первой страницы считают одно правило 4.

build_case.build_footer() считал «вид определён» по своему порогу –
ведущая >= 50, без разрыва V1/V2 и без условия «ведущая тяжелее
«не определено»». Карточка полного заключения и лист решения считают
установленность по version_rows.py (AUDIT.md, К1 и В2). В одном документе
футер мог сказать «вид определён по всем объектам», а карточка –
«Диагноз не установлен».

На неизменённом эталоне kurgan_sunflower пороги совпадают (ни у одного
объекта нет ведущей >= 50 при разрыве < 15 п.п.), поэтому расхождение
показано на вариантах этого эталона, собранных здесь: объект A с другими
весами, остальные поля не тронуты. Порог держится в тесте намеренно.
"""
from __future__ import annotations

import copy
import json
from pathlib import Path

import pytest

import template.render as render
from build_case import build_footer
from i18n.loader import load_lang


ROOT = Path(__file__).resolve().parent.parent
KURGAN = ROOT / "experiments" / "visual-v2" / "fixtures" / "kurgan_sunflower.json"


def _established(versions: list[dict]) -> bool:
    real = [v for v in versions if not v["name"].strip().lower().startswith("не определ")]
    if not real:
        return False
    und = sum(v["p"] for v in versions if v["name"].strip().lower().startswith("не определ"))
    gap = real[0]["p"] - real[1]["p"] if len(real) > 1 else 100
    return real[0]["p"] >= 50 and gap >= 15 and und < real[0]["p"]


def _species_clause(objects: list[dict], t: dict) -> str:
    footer = build_footer(objects, "актуально", t)
    for key in ("footer_species_none", "footer_species_all", "footer_species_partial"):
        if t[key] in footer:
            return key
    raise AssertionError(f"в футере нет фразы о виде: {footer}")


def _expected_clause(objects: list[dict]) -> str:
    established = [_established(o["versions"]) for o in objects]
    if not any(established):
        return "footer_species_none"
    return "footer_species_all" if all(established) else "footer_species_partial"


def _object_a_with(weights: list[int]) -> dict:
    """Объект A эталона kurgan_sunflower (три версии + «не определено»)
    с другими весами; при двух весах – ведущая версия и «не определено»."""
    data = json.loads(KURGAN.read_text(encoding="utf-8"))
    obj = copy.deepcopy(data["objects"][0])
    rows = obj["versions"]
    und = rows[-1]
    assert und["name"].lower().startswith("не определ")
    rows = rows[:len(weights) - 1] + [und]
    for row, p in zip(rows, weights):
        row["p"] = p
    obj["versions"] = rows
    return obj


@pytest.mark.fast
def test_footer_matches_card_on_kurgan_sunflower():
    t = load_lang("ru")
    objects = json.loads(KURGAN.read_text(encoding="utf-8"))["objects"]
    assert _species_clause(objects, t) == _expected_clause(objects)


@pytest.mark.fast
@pytest.mark.parametrize("weights", [
    [52, 40, 5, 3],   # ведущая 52, разрыв 12 п.п.
    [50, 50],         # ведущая 50, «не определено» 50
])
def test_footer_matches_card_on_kurgan_variant(weights):
    t = load_lang("ru")
    obj = _object_a_with(weights)
    assert sum(v["p"] for v in obj["versions"]) == 100
    # карточка первой страницы (К1): диагноз не установлен
    assert render._lead_established(obj["versions"]) is False
    assert _species_clause([obj], t) == "footer_species_none"
