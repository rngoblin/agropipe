from __future__ import annotations

import copy
import json
from pathlib import Path

import pytest

from artifact_contracts import (
    ArtifactContractError,
    UnsupportedArtifactVersion,
    load_case,
    load_cropcalc,
    load_extraction,
    load_reasoning,
    load_score,
    validate_case,
    validate_cropcalc,
    validate_extraction,
    validate_geo,
    validate_outbound,
    validate_outcome,
    validate_reasoning,
    validate_score,
    validate_weather,
)


REPO_ROOT = Path(__file__).resolve().parent.parent
FIXTURES = REPO_ROOT / "fixtures"


def _read(name: str) -> dict:
    return json.loads((FIXTURES / name).read_text(encoding="utf-8"))


@pytest.mark.fast
@pytest.mark.parametrize(
    ("loader", "pattern"),
    (
        (load_extraction, "extraction_*.json"),
        (load_reasoning, "reasoning_*.json"),
        (load_score, "score_*.json"),
        (load_cropcalc, "cropcalc_*.json"),
    ),
)
def test_all_sanitized_intermediate_fixtures_match_contract(loader, pattern):
    paths = sorted(FIXTURES.glob(pattern))
    assert paths
    for path in paths:
        loaded = loader(path)
        assert isinstance(loaded, dict)
        assert loaded.get("schema")


@pytest.mark.fast
def test_all_sanitized_case_fixtures_match_authoritative_contract():
    paths = sorted((REPO_ROOT / "experiments" / "visual-v2" / "fixtures").glob("*.json"))
    assert paths
    for path in paths:
        loaded = load_case(path)
        assert loaded["meta"]["version"] == "0.1"


@pytest.mark.fast
def test_legacy_case_sample_incompatibility_is_explicit():
    path = REPO_ROOT / "template" / "case_sample.json"
    with pytest.raises(ArtifactContractError) as caught:
        load_case(path)
    message = str(caught.value)
    assert "not_damage" in message
    assert "checks" in message


def _geo() -> dict:
    return {
        "schema": "agro.geo/v1.0",
        "lat": 52.0,
        "lon": 52.0,
        "precision": "точная",
        "source": "geo_attachment",
        "note": "synthetic fixture",
        "timing_schema": "agro.survey_timing/v1.0",
        "date_survey": "2026-08-14",
        "date_survey_source": "exif",
        "date_survey_claimed": "2026-08-10",
        "date_mismatch": True,
        "date_spread_days": 0,
    }


def _weather() -> dict:
    return {
        "schema": "agro.weather/v1.0",
        "lat": 52.0,
        "lon": 52.0,
        "start_date": "2026-08-14",
        "end_date": "2026-08-14",
        "complete": True,
        "days": [{
            "date": "2026-08-14",
            "tmax_c": 22.0,
            "tmin_c": 12.0,
            "source": "fixture",
            "model": "fixture",
        }],
        "days_by_source": {"fixture": 1},
        "errors": [],
        "attribution": "synthetic fixture",
        "license_note": "synthetic fixture",
        "requested_at": "2026-09-06T00:00:00",
    }


def _outbound() -> dict:
    return {
        "schema": "agro.outbound/v1.0",
        "case_id": "case_A1B2C3",
        "crop": "кукуруза",
        "cultivar": None,
        "phase": None,
        "sowing_date": None,
        "predecessor": None,
        "season_treatments": None,
        "seeding_rate": None,
        "harvest_purpose": "зерно",
        "counts": None,
        "region_oblast": "Оренбургская область",
        "date_survey_claimed": "10.09.2026",
        "date_survey_source": "intake",
        "date_survey_resolved": None,
        "date_survey_resolved_source": None,
        "date_survey_mismatch": False,
        "date_intake": "10.09.2026",
        "free_text": None,
        "counts_extraction": None,
        "weather": None,
        "cropcalc": None,
        "photos": [],
    }


@pytest.mark.fast
def test_geo_weather_outbound_and_outcome_positive_contracts():
    assert validate_geo(_geo())["schema"] == "agro.geo/v1.0"
    assert validate_weather(_weather())["schema"] == "agro.weather/v1.0"
    assert validate_outbound(_outbound())["schema"] == "agro.outbound/v1.0"
    outcome = validate_outcome({
        "schema": "agro.outcome/v1.0",
        "verdict": "confirmed",
        "actual_diagnosis": None,
        "verification_method": "field",
        "comment": None,
        "responder_user_id": 42,
        "responded_at": "2026-09-06T00:00:00",
        "leading_version": "версия A",
        "leading_version_probability": 60,
    })
    assert outcome["schema"] == "agro.outcome/v1.0"


@pytest.mark.fast
def test_missing_nested_required_field_has_actionable_path():
    data = _read("extraction_kukuruza_zerno.json")
    del data["identification"]["crop"]["basis"]
    with pytest.raises(ArtifactContractError, match=r"identification\.crop\.basis"):
        validate_extraction(data)


@pytest.mark.fast
def test_wrong_scalar_type_is_not_coerced():
    data = _weather()
    data["complete"] = "true"
    with pytest.raises(ArtifactContractError, match="complete"):
        validate_weather(data)


@pytest.mark.fast
def test_unexpected_extra_field_is_forbidden():
    data = _read("reasoning_kukuruza_zerno.json")
    data["hidden_recommendation"] = "unexpected"
    with pytest.raises(ArtifactContractError, match="hidden_recommendation"):
        validate_reasoning(data)


@pytest.mark.fast
def test_malformed_list_as_object_is_rejected():
    data = _read("cropcalc_kukuruza_zerno.json")
    data["yield"]["components"] = {"metric": "густота"}
    with pytest.raises(ArtifactContractError, match=r"yield\.components"):
        validate_cropcalc(data)


@pytest.mark.fast
@pytest.mark.parametrize(
    ("validator", "data", "schema"),
    (
        (validate_extraction, lambda: _read("extraction_kukuruza_zerno.json"), "agro.extraction/v3.0"),
        (validate_geo, _geo, "agro.geo/v2.0"),
        (validate_weather, _weather, "agro.weather/v2.0"),
        (validate_cropcalc, lambda: _read("cropcalc_kukuruza_zerno.json"), "agro.cropcalc/v2.0"),
        (validate_score, lambda: _read("score_kukuruza_zerno.json"), "agro.score/v2.0"),
        (validate_reasoning, lambda: _read("reasoning_kukuruza_zerno.json"), "agro.reasoning/v3.0"),
        (validate_outbound, _outbound, "agro.outbound/v2.0"),
    ),
)
def test_unsupported_versions_fail_closed(validator, data, schema):
    payload = data()
    payload["schema"] = schema
    with pytest.raises(UnsupportedArtifactVersion, match="unsupported"):
        validator(payload)


@pytest.mark.fast
def test_nested_and_final_versions_fail_closed():
    geo = _geo()
    geo["timing_schema"] = "agro.survey_timing/v2.0"
    with pytest.raises(UnsupportedArtifactVersion, match="survey timing"):
        validate_geo(geo)

    cropcalc = _read("cropcalc_kukuruza_zerno.json")
    cropcalc["vegetation"]["schema"] = "agro.vegetation/v2.0"
    with pytest.raises(UnsupportedArtifactVersion, match="vegetation"):
        validate_cropcalc(cropcalc)

    outcome = {
        "schema": "agro.outcome/v2.0",
        "verdict": "confirmed",
    }
    with pytest.raises(UnsupportedArtifactVersion, match="outcome"):
        validate_outcome(outcome)

    case = json.loads(
        (REPO_ROOT / "experiments" / "visual-v2" / "fixtures" / "buguruslan_corn.json")
        .read_text(encoding="utf-8")
    )
    case["meta"]["version"] = "1.0"
    with pytest.raises(UnsupportedArtifactVersion, match="case"):
        validate_case(case)


@pytest.mark.fast
def test_invalid_null_in_required_observation_is_rejected():
    data = _read("extraction_nut_saratov.json")
    data["observations"][0]["what"] = None
    with pytest.raises(ArtifactContractError, match=r"observations\.0\.what"):
        validate_extraction(data)


@pytest.mark.fast
def test_inconsistent_survey_timing_is_rejected():
    data = _geo()
    data["date_mismatch"] = False
    with pytest.raises(ArtifactContractError, match="more than one day"):
        validate_geo(data)


@pytest.mark.fast
def test_malformed_probability_and_score_are_rejected():
    reasoning = _read("reasoning_nut_saratov.json")
    reasoning["objects"][0]["versions"][0]["p"] = 101
    with pytest.raises(ArtifactContractError, match=r"versions\.0\.p"):
        validate_reasoning(reasoning)

    score = _read("score_kukuruza_zerno.json")
    score["confidence"]["score"] = 101
    with pytest.raises(ArtifactContractError, match=r"confidence\.score"):
        validate_score(score)


@pytest.mark.fast
def test_outbound_rejects_ambiguous_date_and_malformed_photos():
    ambiguous = _outbound()
    ambiguous["date_survey"] = ambiguous.pop("date_survey_claimed")
    with pytest.raises(ArtifactContractError, match="date_survey"):
        validate_outbound(ambiguous)

    malformed = _outbound()
    malformed["photos"] = {"id": "F1", "filename": "frame.jpg"}
    with pytest.raises(ArtifactContractError, match="photos"):
        validate_outbound(malformed)


@pytest.mark.fast
def test_outcome_rejects_unknown_field_and_invalid_probability():
    data = {
        "schema": "agro.outcome/v1.0",
        "verdict": "confirmed",
        "actual_diagnosis": None,
        "verification_method": None,
        "comment": None,
        "responder_user_id": 42,
        "responded_at": "2026-09-06T00:00:00",
        "leading_version": None,
        "leading_version_probability": 120,
        "farm_name": "unexpected",
    }
    with pytest.raises(ArtifactContractError) as caught:
        validate_outcome(data)
    message = str(caught.value)
    assert "leading_version_probability" in message
    assert "farm_name" in message


@pytest.mark.fast
def test_legacy_score_fixture_is_adapted_in_memory_only():
    path = FIXTURES / "score_kukuruza_zerno.json"
    before = path.read_bytes()
    loaded = load_score(path)
    assert loaded["schema"] == "agro.score/v1.0"
    assert path.read_bytes() == before


@pytest.mark.fast
def test_malformed_copy_does_not_mutate_source_fixture():
    original = _read("extraction_kukuruza_zerno.json")
    broken = copy.deepcopy(original)
    broken["frames"] = "not a list"
    with pytest.raises(ArtifactContractError):
        validate_extraction(broken)
    assert _read("extraction_kukuruza_zerno.json") == original
