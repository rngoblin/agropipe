from __future__ import annotations

import copy
import json
import subprocess
import sys
from datetime import date, timedelta
from pathlib import Path

import pytest
from PIL import Image
from pydantic import ValidationError

import build_case
import CHECK_CROPCALC
import CROPCALC
import geo
import reasoning.SCORE as score_mod
from survey_timing import SURVEY_TIMING_SCHEMA, SurveyTimingV1
import weather
from template.case_schema import Case
import template.render as render_mod


REPO_ROOT = Path(__file__).resolve().parent.parent
DATE_FIXTURES = REPO_ROOT / "fixtures" / "regression" / "date_resolution"
BASE_EXTRACTION = REPO_ROOT / "fixtures" / "extraction_kukuruza_zerno.json"
BASE_REASONING = REPO_ROOT / "fixtures" / "reasoning_kukuruza_zerno.json"
FIXTURE_NAMES = (
    "exif_matches_claimed.json",
    "exif_mismatch_claimed.json",
    "exif_missing_claimed.json",
    "date_unavailable.json",
)


def _load_spec(name: str) -> dict:
    return json.loads((DATE_FIXTURES / name).read_text(encoding="utf-8"))


def _extraction(spec: dict) -> dict:
    extraction = json.loads(BASE_EXTRACTION.read_text(encoding="utf-8"))
    claimed = spec["claimed_date"]
    intake = spec["date_intake"]
    extraction["timing"] = {
        "date_survey": {
            "value": claimed,
            "confidence": 1.0 if claimed else 0,
            "source": "text" if claimed else None,
        },
        "date_intake": {"value": intake, "confidence": 1.0, "source": "text"},
        "lag_days": ((date.fromisoformat(intake) - date.fromisoformat(claimed)).days
                     if claimed else None),
    }
    extraction["field_context"]["sowing_date"] = {
        "value": "2026-08-01", "confidence": 1.0, "source": "text"
    }
    extraction["identification"]["cultivar"] = {
        "value": "Синтетический гибрид", "confidence": 1.0, "source": "text"
    }
    return extraction


def _write_case_inputs(case_dir: Path, spec: dict, extraction: dict) -> None:
    case_dir.mkdir(parents=True)
    (case_dir / "extraction.json").write_text(
        json.dumps(extraction, ensure_ascii=False, indent=2), encoding="utf-8")
    (case_dir / "geo_attachment.json").write_text(
        json.dumps({"lat": 52.0, "lon": 52.0}), encoding="utf-8")

    if spec["exif_date"]:
        (case_dir / "photo_exif.json").write_text(json.dumps({
            "photos": {},
            "date_survey": spec["exif_date"],
            "date_spread_days": spec["date_spread_days"],
            "coords": {"lat": 52.0, "lon": 52.0},
            "geo_spread_km": 0.0,
        }, ensure_ascii=False, indent=2), encoding="utf-8")

    photos = case_dir / "photos"
    photos.mkdir()
    for index, frame in enumerate(extraction.get("frames", []), start=1):
        Image.new("RGB", (48, 48), color=(index * 20, 80, 120)).save(
            photos / Path(frame["file"]).name, "JPEG")


def _synthetic_refbook() -> dict:
    """Справочник без раздела `cultivars`.

    Решение владельца 24.09: таблица сортов переехала в `cultivars/<слаг>.yaml`,
    и `cultivars` в справочнике стал неизвестным разделом – контракт его
    отвергает. Имя группы теперь приходит из таблицы (см.
    `_synthetic_cultivars`), границы суммы температур остаются здесь.
    """
    return {
        "base_temp_c": 10,
        "maturity_groups": {
            "синтетическая": {"gdd_min": 240, "gdd_max": 260},
        },
    }


def _synthetic_cultivars() -> dict:
    return {
        "crop": "Синтетическая культура",
        "source": "синтетическая регрессия, не Госреестр",
        "exported": "2026-09-24",
        "cultivars": {
            "Синтетический гибрид": {
                "registry_maturity": "синтетический",
                "maturity_group": "синтетическая",
                "regions": [5],
            },
        },
    }


def _synthetic_weather(end_date: str) -> dict:
    start = date(2026, 8, 1)
    end = date.fromisoformat(end_date)
    days = []
    cursor = start
    while cursor <= end:
        days.append({
            "date": cursor.isoformat(),
            "tmax_c": 22.0,
            "tmin_c": 18.0,
            "source": "fixture",
            "model": "fixture",
        })
        cursor += timedelta(days=1)
    return {
        "schema": "agro.weather/v1.0",
        "lat": 52.0,
        "lon": 52.0,
        "start_date": start.isoformat(),
        "end_date": end.isoformat(),
        "complete": True,
        "days": days,
        "days_by_source": {"fixture": len(days)},
        "errors": [],
        "attribution": "synthetic regression fixture",
        "license_note": "synthetic regression fixture",
        "requested_at": "2026-09-06T00:00:00",
    }


def _reasoning_with_vegetation(vegetation: dict) -> dict:
    reasoning = copy.deepcopy(json.loads(BASE_REASONING.read_text(encoding="utf-8")))
    limit = vegetation.get("temperature_limit") or {}
    reasoning["vegetation"] = {
        "status": vegetation.get("status"),
        "gdd": vegetation.get("gdd"),
        "maturity_group": vegetation.get("maturity_group"),
        "days_to_maturity_range": vegetation.get("days_to_maturity_range"),
        "temperature_limit_date": limit.get("date"),
        "harvest_window": vegetation.get("harvest_window"),
        "limited": bool(vegetation.get("limited")),
        "assumptions": vegetation.get("assumptions", []),
        "note": vegetation.get("note", ""),
    }
    return reasoning


def _run_pipeline(spec: dict, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> dict:
    case_dir = tmp_path / "cases" / spec["case_id"]
    extraction = _extraction(spec)
    _write_case_inputs(case_dir, spec, extraction)

    geo_doc = geo.resolve(case_dir)
    geo_doc.update(geo.resolve_date(case_dir))
    (case_dir / "geo.json").write_text(
        json.dumps(geo_doc, ensure_ascii=False, indent=2), encoding="utf-8")

    auto_weather = weather._auto_params(case_dir)
    expected = spec["expected"]
    weather_doc = None
    if expected["weather_end_date"]:
        assert auto_weather is not None
        assert auto_weather[-1].isoformat() == expected["weather_end_date"]
        weather_doc = _synthetic_weather(expected["weather_end_date"])
    else:
        assert auto_weather is None

    refbook = _synthetic_refbook()
    limit = {
        "date": "20.08",
        "years_used": 10,
        "years_requested": 10,
        "incomplete_years": [],
        "note": "synthetic regression fixture",
    }
    monkeypatch.setattr(CROPCALC, "load_refbook", lambda _fam: refbook)
    monkeypatch.setattr(CROPCALC, "load_cultivars",
                         lambda _crop: _synthetic_cultivars())
    monkeypatch.setattr(CROPCALC, "temperature_limit", lambda *_args, **_kwargs: limit)

    cropcalc = CROPCALC.calc(extraction)
    cropcalc["vegetation"] = CROPCALC.calc_vegetation(extraction, weather_doc, geo_doc)
    score = score_mod.score(extraction, case_dir=case_dir)
    reasoning = _reasoning_with_vegetation(cropcalc["vegetation"])
    case = build_case.build(reasoning, score, case_dir)
    Case.model_validate(case)

    return {
        "case_dir": case_dir,
        "extraction": extraction,
        "geo": geo_doc,
        "weather": weather_doc,
        "cropcalc": cropcalc,
        "score": score,
        "case": case,
        "limit": limit,
        "refbook": refbook,
    }


@pytest.mark.integration
@pytest.mark.parametrize("fixture_name", FIXTURE_NAMES)
def test_canonical_date_across_pipeline(fixture_name, tmp_path, monkeypatch):
    spec = _load_spec(fixture_name)
    result = _run_pipeline(spec, tmp_path, monkeypatch)
    expected = spec["expected"]
    timing = result["geo"]
    applicability = result["score"]["applicability"]
    vegetation = result["cropcalc"]["vegetation"]

    assert timing["date_survey"] == expected["resolved_date"]
    assert timing["date_survey_source"] == expected["source"]
    assert timing["date_survey_claimed"] == spec["claimed_date"]
    assert timing["date_mismatch"] is expected["mismatch"]

    assert applicability["date_survey"] == expected["resolved_date"]
    assert applicability["date_survey_claimed"] == spec["claimed_date"]
    assert applicability["lag_days"] == expected["lag_days"]

    assert vegetation["status"] == expected["vegetation_status"]
    assert vegetation["limited"] is expected["limited"]
    if expected["harvest_window_contains"]:
        assert expected["harvest_window_contains"] in vegetation["harvest_window"]

    assert result["case"]["meta"]["date_survey"] == (
        date.fromisoformat(expected["resolved_date"]).strftime("%d.%m")
        if expected["resolved_date"] else None)
    assert bool(result["case"]["meta"]["date_mismatch_note"]) is expected["mismatch"]
    assert result["case"]["verdict"]["applicability"]["date_survey_claimed"] == spec["claimed_date"]
    assert timing["timing_schema"] == SURVEY_TIMING_SCHEMA
    assert applicability["timing_schema"] == SURVEY_TIMING_SCHEMA

    bad, _warn = CHECK_CROPCALC.check(
        result["cropcalc"], result["extraction"], result["geo"],
        result["weather"], result["refbook"])
    assert not bad, "\n".join(bad)

    if expected["mismatch"]:
        days_range = tuple(vegetation["days_to_maturity_range"])
        _legacy_text, legacy_limited = CROPCALC.harvest_window_note(
            result["extraction"]["field_context"]["harvest_target"]["value"],
            days_range,
            result["limit"],
            spec["claimed_date"],
        )
        assert legacy_limited is False
        assert vegetation["limited"] is True
        assert (result["case_dir"] / "NEEDS_REVIEW").is_file()


@pytest.mark.integration
def test_cropcalc_checker_rejects_claimed_date_divergence(tmp_path, monkeypatch):
    spec = _load_spec("exif_mismatch_claimed.json")
    result = _run_pipeline(spec, tmp_path, monkeypatch)

    wrong_weather = copy.deepcopy(result["weather"])
    wrong_weather["end_date"] = spec["claimed_date"]
    wrong_weather["days"] = [
        row for row in wrong_weather["days"] if row["date"] <= spec["claimed_date"]
    ]
    wrong_weather["days_by_source"] = {"fixture": len(wrong_weather["days"])}
    bad, _warn = CHECK_CROPCALC.check(
        result["cropcalc"], result["extraction"], result["geo"],
        wrong_weather, result["refbook"])
    assert any("weather.end_date" in problem for problem in bad)

    wrong_cropcalc = copy.deepcopy(result["cropcalc"])
    vegetation = wrong_cropcalc["vegetation"]
    legacy_window, legacy_limited = CROPCALC.harvest_window_note(
        result["extraction"]["field_context"]["harvest_target"]["value"],
        tuple(vegetation["days_to_maturity_range"]),
        result["limit"],
        spec["claimed_date"],
    )
    vegetation["harvest_window"] = legacy_window
    vegetation["limited"] = legacy_limited
    bad, _warn = CHECK_CROPCALC.check(
        wrong_cropcalc, result["extraction"], result["geo"],
        result["weather"], result["refbook"])
    assert any("harvest_window" in problem for problem in bad)
    assert any("vegetation.limited" in problem for problem in bad)


@pytest.mark.integration
def test_weather_cli_rejects_claimed_end_date_when_resolved_exists(tmp_path):
    spec = _load_spec("exif_mismatch_claimed.json")
    extraction = _extraction(spec)
    case_dir = tmp_path / "cases" / spec["case_id"]
    _write_case_inputs(case_dir, spec, extraction)
    geo_doc = geo.resolve(case_dir)
    geo_doc.update(geo.resolve_date(case_dir))
    (case_dir / "geo.json").write_text(
        json.dumps(geo_doc, ensure_ascii=False, indent=2), encoding="utf-8")

    process = subprocess.run([
        sys.executable,
        str(REPO_ROOT / "weather.py"),
        str(case_dir),
        "52.0",
        "52.0",
        "2026-08-01",
        spec["claimed_date"],
    ], cwd=REPO_ROOT, capture_output=True, text=True, timeout=30)

    assert process.returncode != 0
    assert "canonical geo.json.date_survey 2026-08-14" in process.stderr
    assert not (case_dir / "weather.json").exists()


@pytest.mark.integration
def test_build_case_rejects_stale_score_timing(tmp_path, monkeypatch):
    spec = _load_spec("exif_mismatch_claimed.json")
    result = _run_pipeline(spec, tmp_path, monkeypatch)
    stale_score = copy.deepcopy(result["score"])
    stale_score["applicability"].update({
        "date_survey": spec["claimed_date"],
        "date_survey_source": "text",
        "date_survey_claimed": spec["claimed_date"],
        "date_mismatch": False,
    })
    reasoning = _reasoning_with_vegetation(result["cropcalc"]["vegetation"])

    with pytest.raises(SystemExit, match="score.json timing расходится"):
        build_case.build(reasoning, stale_score, result["case_dir"])


@pytest.mark.fast
def test_timing_contract_rejects_silent_mismatch():
    with pytest.raises(ValidationError):
        SurveyTimingV1(
            date_survey="2026-08-14",
            date_survey_source="exif",
            date_survey_claimed="2026-08-10",
            date_mismatch=False,
            date_spread_days=0,
        )


@pytest.mark.integration
@pytest.mark.parametrize("stem", ("kukuruza_silos", "kukuruza_zerno", "nut_saratov"))
def test_existing_sanitized_fixture_keeps_calculation_results(stem, tmp_path):
    extraction = json.loads(
        (REPO_ROOT / "fixtures" / f"extraction_{stem}.json").read_text(encoding="utf-8"))
    case_dir = tmp_path / "cases" / f"existing_{stem}"
    case_dir.mkdir(parents=True)
    (case_dir / "extraction.json").write_text(
        json.dumps(extraction, ensure_ascii=False, indent=2), encoding="utf-8")

    geo_doc = {
        "lat": None,
        "lon": None,
        "precision": "нет",
        "source": None,
        "note": "synthetic no-coordinate fixture",
    }
    geo_doc.update(geo.resolve_date(case_dir))
    (case_dir / "geo.json").write_text(
        json.dumps(geo_doc, ensure_ascii=False, indent=2), encoding="utf-8")

    score = score_mod.score(extraction, case_dir=case_dir)
    baseline_score = json.loads(
        (REPO_ROOT / "fixtures" / f"score_{stem}.json").read_text(encoding="utf-8"))
    for key, value in baseline_score["confidence"].items():
        assert score["confidence"][key] == value
    for key in ("level", "lag_days", "mobile", "note"):
        assert score["applicability"][key] == baseline_score["applicability"][key]

    cropcalc_path = REPO_ROOT / "fixtures" / f"cropcalc_{stem}.json"
    if cropcalc_path.is_file():
        cropcalc = CROPCALC.calc(extraction)
        cropcalc["vegetation"] = CROPCALC.calc_vegetation(extraction, None, geo_doc)
        baseline_cropcalc = json.loads(cropcalc_path.read_text(encoding="utf-8"))
        assert cropcalc == baseline_cropcalc

    claimed = extraction["timing"]["date_survey"]["value"]
    assert geo_doc["date_survey"] == claimed
    assert geo_doc["date_survey_claimed"] == claimed
    assert geo_doc["date_survey_source"] == ("text" if claimed else None)

    reasoning = json.loads(
        (REPO_ROOT / "fixtures" / f"reasoning_{stem}.json").read_text(encoding="utf-8"))
    case = build_case.build(reasoning, score, case_dir)
    Case.model_validate(case)
    assert case["meta"]["date_survey"] == (
        date.fromisoformat(claimed).strftime("%d.%m") if claimed else None)
    assert case["meta"]["date_mismatch_note"] is None


@pytest.mark.render
def test_mismatch_report_shows_resolved_and_claimed_dates(tmp_path, monkeypatch):
    spec = _load_spec("exif_mismatch_claimed.json")
    result = _run_pipeline(spec, tmp_path, monkeypatch)
    case_path = result["case_dir"] / "case.json"
    case_path.write_text(
        json.dumps(result["case"], ensure_ascii=False, indent=2), encoding="utf-8")
    out_pdf = tmp_path / "date_mismatch_report.pdf"

    render_mod.render(str(case_path), str(out_pdf))
    html = out_pdf.with_suffix(".html").read_text(encoding="utf-8")

    assert "14.08" in html
    assert "10.08" in html
    assert "по метаданным снимка" in html
    assert "6 сут." in html
    assert out_pdf.is_file() and out_pdf.stat().st_size > 0
