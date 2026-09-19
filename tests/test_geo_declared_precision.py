"""Точность геометки – «заявленная», не как у EXIF (решение владельца 19.09, вариант Б).

Геометка MAX – место телефона в момент отправки, а не метаданные снимка
(TASK_geo_and_date_channels.md, «Точность геометки»). Точность «заявленная»:
geo_present засчитывает её как «точная» (8 баллов), основание строки –
«да, точка заявлена отправителем». Основание пишет SCORE в score.json, а
score.json – вход второго прохода, так различие видит и модель; geo.json в
пакет не входит. Приоритет источников: EXIF > заявленная > район.
"""
from __future__ import annotations

import base64
import json
from pathlib import Path

import pytest

import build_case
import geo
import reasoning.SCORE as score_mod
from artifact_contracts import UnsupportedArtifactVersion, validate_geo
from i18n.loader import load_lang


REPO_ROOT = Path(__file__).resolve().parent.parent
BASE_EXTRACTION = REPO_ROOT / "fixtures" / "extraction_kukuruza_zerno.json"
DECLARED_BASIS = "да, точка заявлена отправителем"


def _geo_row(precision: str) -> dict:
    extraction = json.loads(BASE_EXTRACTION.read_text(encoding="utf-8"))
    geo_doc = {"schema": "agro.geo/v1.0", "lat": 52.0, "lon": 52.0, "precision": precision,
               "source": "geo_attachment", "note": "x"}
    rows = score_mod.confidence(extraction["evidence_flags"], geo_doc)["rows"]
    return next(row for row in rows if row["flag"] == "geo_present")


@pytest.mark.fast
def test_attachment_point_is_declared_not_exact(tmp_path):
    (tmp_path / "geo_attachment.json").write_text(json.dumps({"lat": 55.1, "lon": 61.4}), encoding="utf-8")
    hit = geo.from_attachment(tmp_path)
    assert hit["precision"] == "заявленная"
    assert hit["source"] == "geo_attachment"


@pytest.mark.fast
def test_exif_beats_declared_and_declared_beats_district(tmp_path, monkeypatch):
    (tmp_path / "geo_attachment.json").write_text(json.dumps({"lat": 55.1, "lon": 61.4}), encoding="utf-8")
    (tmp_path / "photo_exif.json").write_text(json.dumps({"coords": {"lat": 54.0, "lon": 60.0}}), encoding="utf-8")
    assert geo.resolve(tmp_path)["precision"] == "точная"

    (tmp_path / "photo_exif.json").unlink()
    monkeypatch.setattr(geo, "geocode", lambda _name: {"lat": 1.0, "lon": 1.0, "precision": "район",
                                                        "source": "geocode", "note": "район"})
    resolved = geo.resolve(tmp_path)
    assert resolved["precision"] == "заявленная"
    assert (resolved["lat"], resolved["lon"]) == (55.1, 61.4)


@pytest.mark.fast
@pytest.mark.parametrize("precision, got, basis", (
    ("точная", 8, "да"),
    ("заявленная", 8, DECLARED_BASIS),
    ("район", 0, "нет"),
))
def test_geo_present_counts_declared_like_exact_with_its_own_basis(precision, got, basis):
    row = _geo_row(precision)
    assert (row["got"], row["basis"]) == (got, basis)


@pytest.mark.fast
def test_geo_contract_accepts_declared_and_nothing_invented():
    base = {"schema": "agro.geo/v1.0", "lat": 55.1, "lon": 61.4, "source": "geo_attachment", "note": "x"}
    assert validate_geo({**base, "precision": "заявленная"})["precision"] == "заявленная"
    with pytest.raises((ValueError, UnsupportedArtifactVersion)):
        validate_geo({**base, "precision": "примерная"})


@pytest.mark.fast
@pytest.mark.parametrize("lang, expected", (("ru", DECLARED_BASIS), ("en", "yes, point declared by the sender")))
def test_document_shows_declared_basis_in_both_languages(lang, expected):
    row = _geo_row("заявленная")
    (translated,) = [r for r in build_case.build_confidence_table([row], load_lang(lang)) if r["flag"] == "geo_present"]
    assert translated["basis"] == expected


@pytest.mark.integration
def test_reasoning_package_tells_the_model_the_point_is_declared(tmp_path):
    # geo.json в пакет второго прохода не входит (роли – extraction, score,
    # cropcalc, refbook); различие «EXIF / заявленная» модель видит в
    # основании строки geo_present внутри score.json
    from llm_execution.stages import build_request, hydrate_request
    from server_boundary.privacy import sanitize_provider_inputs
    from test_survey_date_step import _reasoning_ready_case

    case_dir = _reasoning_ready_case(tmp_path, answer="given")
    request = build_request("reasoning", case_dir)
    artifacts, _ = sanitize_provider_inputs(request, hydrate_request(request, case_dir))
    (score,) = [json.loads(base64.b64decode(a.content_base64)) for a in artifacts if a.role == "score"]
    row = next(r for r in score["confidence"]["rows"] if r["flag"] == "geo_present")
    assert (row["got"], row["basis"]) == (8, DECLARED_BASIS)
    assert "geo" not in {a.role for a in artifacts}
