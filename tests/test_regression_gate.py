from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest
from PIL import Image


REPO_ROOT = Path(__file__).resolve().parent.parent
FIXTURES = REPO_ROOT / "fixtures"


def run_check(args: list[str], env: dict[str, str], timeout: int = 180) -> str:
    result = subprocess.run(
        [sys.executable, *args],
        cwd=REPO_ROOT,
        env=env,
        capture_output=True,
        text=True,
        timeout=timeout,
    )
    output = "\n".join(x for x in (result.stdout.strip(), result.stderr.strip()) if x)
    assert result.returncode == 0, f"command failed ({result.returncode}): {' '.join(args)}\n{output}"
    return output


@pytest.mark.fast
def test_python_parse_sanity():
    excluded = {".venv", "cases", "build", "__pycache__"}
    paths = [
        path for path in REPO_ROOT.rglob("*.py")
        if not excluded.intersection(path.relative_to(REPO_ROOT).parts)
    ]
    assert paths, "no Python sources found"
    problems = []
    for path in paths:
        try:
            compile(path.read_text(encoding="utf-8"), str(path), "exec")
        except (SyntaxError, UnicodeError) as exc:
            problems.append(f"{path.relative_to(REPO_ROOT)}: {exc}")
    assert not problems, "\n".join(problems)


@pytest.mark.fast
def test_import_sanity(hermetic_env):
    run_check([
        "-c",
        "import build_case, CROPCALC, gaps, intake, bot, outbound, geo, weather; "
        "import survey_timing; import template.render; import screening.build_screening",
    ], hermetic_env)


@pytest.mark.fast
@pytest.mark.parametrize("name", [
    "extraction_kukuruza_silos.json",
    "extraction_kukuruza_zerno.json",
    "extraction_nut_saratov.json",
])
def test_existing_extraction_fixtures(name, hermetic_env):
    run_check(["extraction/CHECK_EXTRACTION.py", str(FIXTURES / name)], hermetic_env)


@pytest.mark.fast
@pytest.mark.parametrize("stem", [
    "kukuruza_silos",
    "kukuruza_zerno",
    "nut_saratov",
])
def test_existing_reasoning_fixtures(stem, hermetic_env):
    args = [
        "reasoning/CHECK_REASONING.py",
        str(FIXTURES / f"reasoning_{stem}.json"),
        str(FIXTURES / f"score_{stem}.json"),
        str(FIXTURES / f"extraction_{stem}.json"),
    ]
    cropcalc = FIXTURES / f"cropcalc_{stem}.json"
    if cropcalc.is_file():
        args.append(str(cropcalc))
    if stem == "nut_saratov":
        # Immutable legacy example remains structurally readable, but its active
        # prescriptions/thresholds must no longer pass the R09 admission policy.
        result = subprocess.run([sys.executable, *args], cwd=REPO_ROOT,
                                env=hermetic_env, capture_output=True, text=True)
        assert result.returncode == 1
        assert "R09 protection[0].limit" in result.stdout
        assert "R09 survey[0].threshold" in result.stdout
        assert all(line.startswith("FAIL  R09 ") or "справочник культуры" in line
                   for line in result.stdout.splitlines())
    else:
        result = subprocess.run([sys.executable, *args], cwd=REPO_ROOT,
                                env=hermetic_env, capture_output=True, text=True)
        assert result.returncode == 1
        assert result.stdout.splitlines() == [
            "FAIL  R09 harvest_readiness.ready: нет актуальных согласованных признаков спелости или приложенного источника"
        ]


@pytest.mark.fast
def test_existing_screening_fixture(hermetic_env):
    run_check(["screening/CHECK_SCREENING.py", str(FIXTURES / "screening_sample.json")], hermetic_env)


@pytest.mark.fast
def test_existing_reasoning_translation_fixture(hermetic_env):
    run_check([
        "i18n/CHECK_EN.py",
        str(FIXTURES / "reasoning_kukuruza_zerno_en.json"),
        str(FIXTURES / "reasoning_kukuruza_zerno.json"),
    ], hermetic_env)


@pytest.mark.fast
def test_existing_screening_translation_fixture(hermetic_env):
    run_check([
        "screening/CHECK_EN_SCREENING.py",
        str(FIXTURES / "screening_sample_en.json"),
        str(FIXTURES / "screening_sample.json"),
    ], hermetic_env)


@pytest.mark.fast
@pytest.mark.parametrize("stem", ["kukuruza_silos", "kukuruza_zerno"])
def test_existing_cropcalc_fixtures(stem, hermetic_env):
    run_check([
        "CHECK_CROPCALC.py",
        str(FIXTURES / f"cropcalc_{stem}.json"),
        str(FIXTURES / f"extraction_{stem}.json"),
    ], hermetic_env)


@pytest.mark.fast
def test_score_and_cropcalc_offline_execution(sandbox_root, hermetic_env):
    out = sandbox_root / "fast-domain"
    out.mkdir(exist_ok=True)
    score = out / "score.json"
    cropcalc = out / "cropcalc.json"
    extraction = FIXTURES / "extraction_kukuruza_zerno.json"

    run_check(["reasoning/SCORE.py", str(extraction), str(score)], hermetic_env)
    run_check(["CROPCALC.py", str(extraction), str(cropcalc)], hermetic_env)
    run_check(["CHECK_CROPCALC.py", str(cropcalc), str(extraction)], hermetic_env)

    score_data = json.loads(score.read_text(encoding="utf-8"))
    cropcalc_data = json.loads(cropcalc.read_text(encoding="utf-8"))
    assert set(score_data) == {"schema", "confidence", "applicability",
                                "provenance", "refbook_attached", "region_number"}
    assert score_data["schema"] == "agro.score/v1.0"
    assert score_data["provenance"]["method"] == "deterministic_weights_v1"
    assert cropcalc_data.get("schema") == "agro.cropcalc/v1.0"


@pytest.mark.integration
def test_bot_and_intake_legacy_acceptance_suite(hermetic_env):
    run_check(["CHECK_bot_draft.py"], hermetic_env, timeout=240)


@pytest.mark.integration
def test_dashboard_legacy_acceptance_suite(hermetic_env):
    run_check(["CHECK_dashboard.py"], hermetic_env)


@pytest.mark.privacy
def test_outbound_legacy_privacy_suite(outbound_cases_root, hermetic_env):
    env = dict(hermetic_env)
    env["AGROPIPE_CASES_DIR"] = str(outbound_cases_root)
    run_check(["CHECK_outbound.py"], env)


@pytest.mark.privacy
def test_exif_is_removed_before_checker(sandbox_root, hermetic_env):
    case = sandbox_root / "exif" / "cases" / "synthetic_exif"
    photos = case / "photos"
    photos.mkdir(parents=True)
    image_path = photos / "with_exif.jpg"
    exif = Image.Exif()
    exif[0x9003] = "2026:01:01 00:00:00"
    Image.new("RGB", (32, 32), color="green").save(image_path, "JPEG", exif=exif)
    assert len(Image.open(image_path).getexif()) > 0, "synthetic EXIF precondition failed"

    run_check(["resize_photos.py", str(photos)], hermetic_env)
    run_check(["CHECK_photo_exif.py", str(case)], hermetic_env)
    assert len(Image.open(image_path).getexif()) == 0


@pytest.mark.render
def test_native_render_dependencies(hermetic_env):
    missing = [name for name in ("pdftotext", "pdfinfo") if shutil.which(name) is None]
    assert not missing, "missing native render dependencies: " + ", ".join(missing)
    run_check(["-c", "import weasyprint; print(weasyprint.__version__)"], hermetic_env)


@pytest.mark.render
def test_strict_case_fixture_validation(hermetic_env):
    run_check(["experiments/visual-v2/CHECK_fixtures.py"], hermetic_env)


@pytest.mark.render
def test_executor_and_one_page_list(hermetic_env):
    run_check(["template/CHECK_executor.py"], hermetic_env, timeout=300)


@pytest.mark.render
def test_full_report_does_not_highlight_unestablished_lead(hermetic_env):
    run_check(["template/CHECK_lead_version.py"], hermetic_env, timeout=300)


@pytest.mark.render
def test_artifact_suite_on_disposable_cases(artifact_cases_root, hermetic_env):
    env = dict(hermetic_env)
    env["AGROPIPE_CASES_DIR"] = str(artifact_cases_root)
    run_check(["template/CHECK_artifacts.py"], env, timeout=300)
