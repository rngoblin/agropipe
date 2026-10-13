"""R09.1 offline end-to-end status tests, including visible PDF text."""
import copy
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys

import pytest
from PIL import Image

from build_case import build
from diagnostic_presentation import diagnostic_status
from diagnostic_policy import Mode
from i18n.loader import load_lang
from reasoning.CHECK_REASONING import check
from reasoning.SCORE import score as make_score
import template.render as renderer
from template.case_schema import Case

ROOT = Path(__file__).resolve().parents[1]


def load(path):
    return json.loads((ROOT / path).read_text())


def write(path, data):
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2))


def normalized(text):
    return re.sub(r"\s+", " ", text.replace("\u00ad", "")).casefold()


def render_pair(case_path, full, brief, lang="ru", version="v2", report=None):
    # Native font/WeasyPrint state is process-local; never accumulate renders
    # across unrelated scenarios inside the long-running pytest interpreter.
    script = """import sys
from template.render import render, render_list, render_report
pages = render(sys.argv[1], sys.argv[2], sys.argv[4])
brief_pages = render_list(sys.argv[1], sys.argv[3], pages, sys.argv[4])
if len(sys.argv) > 5 and sys.argv[5]:
    render_report(sys.argv[1], sys.argv[5], sys.argv[4])
print(f'{pages},{brief_pages}')
"""
    result = subprocess.run([sys.executable, "-c", script, str(case_path), str(full), str(brief), lang,
                             str(report) if report else ""],
                            env={**os.environ, "TEMPLATE_VERSION": version},
                            capture_output=True, text=True, timeout=120)
    assert result.returncode == 0, result.stdout + result.stderr
    return tuple(map(int, result.stdout.strip().splitlines()[-1].split(",")))


def gap_case(tmp_path, lang="ru", weight=80):
    r = load("fixtures/r09_1/reasoning_nut_80.json")
    e = load("fixtures/extraction_nut_saratov.json")
    s = load("fixtures/r09/score_nut_saratov.json")
    rows = r["objects"][0]["versions"]
    rows[0]["p"] = weight
    rows[-1]["p"] = 100 - weight
    assert check(r, s, e) == []
    write(tmp_path / "extraction.json", e)
    write(tmp_path / "score.json", s)
    (tmp_path / "photos").mkdir()
    for frame in e["frames"]:
        Image.new("RGB", (160, 100), (155, 175, 130)).save(tmp_path / "photos" / frame["file"])
    case = build(r, s, tmp_path, lang)
    Case.model_validate(case)
    write(tmp_path / "case.json", case)
    return case, r, e, s


@pytest.mark.parametrize("weight", [80, 95])
@pytest.mark.parametrize("lang", ["ru", "en"])
def test_saved_gap_html_pdf_and_dashboard(tmp_path, weight, lang):
    case, r, e, s = gap_case(tmp_path, lang, weight)
    original = copy.deepcopy(case)
    t = load_lang(lang)
    adapted, status = renderer._presentation_context(case, str(tmp_path / "case.json"), t)
    view = renderer._canonical_report_view(adapted, t, status)
    assert status.mode == Mode.LIMITED
    assert view["established"] is False
    assert view["objects_established"] == [False, False]
    assert case == original
    assert t["footer_species_none"] in case["footer"]
    assert t["footer_species_all"] not in case["footer"]
    assert t["footer_species_partial"] not in case["footer"]
    assert all(not o["established"] for o in renderer._object_summary(case["objects"]))
    full = tmp_path / "probe_zakluchenie.pdf"
    brief = tmp_path / "probe_list.pdf"
    pages, brief_pages = render_pair(tmp_path / "case.json", full, brief, lang)
    assert brief_pages == 1
    for pdf in (full, brief):
        html = pdf.with_suffix(".html").read_text()
        visible = subprocess.check_output(["pdftotext", str(pdf), "-"], text=True)
        pdf.with_suffix(".txt").write_text(visible)
        assert normalized(t["diagnostic_limited"]) in normalized(visible)
        assert t["diagnostic_limited"] in html
        assert t["footer_species_all"] not in html
        assert t["footer_species_partial"] not in html
        assert 'class="version lead"' not in html
        assert str(weight) + "%" in normalized(visible)
    # Dashboard exposes these artifacts verbatim, with no diagnosis calculation.
    from dashboard.data import case_artifacts
    artifacts = case_artifacts(tmp_path)
    assert artifacts["case.json"]["verdict"]["diagnosis"] == r["verdict"]["diagnosis"]
    assert artifacts["case.json"]["footer"] == case["footer"]
    dashboard_template = (ROOT / "dashboard/templates/case_detail.html.j2").read_text()
    assert "detail.artifacts[name]|tojson" in dashboard_template
    assert "detail.zakluchenie_pdf.filename" in dashboard_template
    assert "detail.list_pdf.filename" in dashboard_template
    assert load_path(tmp_path / "case.json") == original
    if destination := os.environ.get("R09_1_EVIDENCE_DIR"):
        target = Path(destination) / f"gap-{weight}-{lang}"
        target.mkdir(parents=True, exist_ok=True)
        for path in tmp_path.glob("probe*.*"):
            shutil.copyfile(path, target / path.name)


def load_path(path):
    return json.loads(path.read_text())


def full_evidence():
    e = load("fixtures/extraction_kukuruza_zerno.json")
    e["evidence_flags"].update(overview_for_distribution="full", comment_present="full",
        geo_present=True, farm_field_identified=True, field_history_provided=True)
    e["field_context"]["predecessor"] = {"value": "зерновая культура", "confidence": 1, "source": "text"}
    return e


@pytest.mark.parametrize("scenario,key", [
    ("normal", "canonical_diagnosis_not_established"),
    ("normal_hypothesis", "diagnostic_hypothesis"),
    ("close", "canonical_diagnosis_not_established"),
    ("explicit_insufficient", "diagnostic_insufficient"),
    ("confirmation_text", "canonical_diagnosis_not_established"),
    ("missing_score", "diagnostic_limited"),
    ("observation_only", "diagnostic_insufficient"),
    ("legacy", "diagnostic_insufficient"),
    ("invalid_score", "diagnostic_limited"),
])
def test_modes_through_html_and_pdf(tmp_path, scenario, key):
    e = full_evidence()
    s = make_score(e)
    r = load("fixtures/r09/reasoning_corn_limited.json")
    assert diagnostic_status(r, e, s).mode == Mode.NORMAL
    if scenario in {"normal_hypothesis", "close", "explicit_insufficient"}:
        # Structured legacy artifact; no invented confirmation flag.
        r["objects"] = [copy.deepcopy(load("fixtures/r09_1/reasoning_nut_80.json")["objects"][0])]
        r["verdict"]["diagnosis"] = "Причина требует проверки."
        if scenario == "close":
            rows = r["objects"][0]["versions"]
            for row in rows: row["p"] = 0
            rows[0]["p"], rows[1]["p"], rows[-1]["p"] = 45, 40, 15
    if scenario == "explicit_insufficient":
        r["verdict"]["diagnosis"] = "Недостаточно наблюдений. Диагноз не установлен."
    if scenario == "confirmation_text":
        r["verdict"]["diagnosis"] = "Причина подтверждена лабораторией."
    if scenario == "observation_only":
        for frame in e["frames"]: frame["usable"] = False
        s = make_score(e)
    if scenario in {"normal", "observation_only"}:
        assert check(r, s, e, load("fixtures/cropcalc_kukuruza_zerno.json")) == []
    write(tmp_path / "extraction.json", e)
    write(tmp_path / "score.json", s)
    case = build(r, s, tmp_path)
    # Old footer must not reintroduce confirmation when reading an archive.
    case["footer"] = load_lang("ru")["footer_species_all"]
    write(tmp_path / "case.json", case)
    if scenario == "missing_score": (tmp_path / "score.json").unlink()
    if scenario == "invalid_score": write(tmp_path / "score.json", {"broken": True})
    if scenario == "legacy":
        (tmp_path / "score.json").unlink()
        (tmp_path / "extraction.json").unlink()
    t = load_lang("ru")
    adapted, status = renderer._presentation_context(case, str(tmp_path / "case.json"), t)
    assert status.label_key == key
    assert not status.established
    full = tmp_path / "full.pdf"
    render_pair(tmp_path / "case.json", full, tmp_path / "list.pdf")
    for pdf in (full, tmp_path / "list.pdf"):
        text = subprocess.check_output(["pdftotext", str(pdf), "-"], text=True)
        assert normalized(t[key]) in normalized(text)
        html = pdf.with_suffix(".html").read_text()
        assert t["footer_species_all"] not in html
        assert 'class="version lead"' not in html
    assert load_path(tmp_path / "case.json") == case


def test_v1_fallback_also_preserves_uncertainty(tmp_path):
    case, *_ = gap_case(tmp_path)
    full = tmp_path / "v1.pdf"
    render_pair(tmp_path / "case.json", full, tmp_path / "v1-list.pdf", version="v1")
    for pdf in (full, tmp_path / "v1-list.pdf"):
        text = subprocess.check_output(["pdftotext", str(pdf), "-"], text=True)
        assert normalized(load_lang("ru")["diagnostic_limited"]) in normalized(text)
        assert "вид определён" not in text


# Reuse the dashboard's existing fully sandboxed in-process HTTP fixture.
from test_dashboard_control_plane import dashboard_env, _login  # noqa: E402,F401


def test_dashboard_html_and_exact_pdf_delivery(dashboard_env):
    from case_state import write_publication_manifest, load_publication
    case_dir = dashboard_env["cases"] / "r09_1_probe"
    case_dir.mkdir()
    case, *_ = gap_case(case_dir)
    full, brief = case_dir / "probe_zakluchenie.pdf", case_dir / "probe_list.pdf"
    report = case_dir / "probe_otchet.pdf"
    render_pair(case_dir / "case.json", full, brief, report=report)
    write_publication_manifest(case_dir, case_dir / "case.json",
                               [("report_pdf", report),
                                ("zakluchenie_pdf", full), ("list_pdf", brief)])
    publication = load_publication(case_dir)
    client = dashboard_env["client"]
    _login(client)
    page = client.get(f"/cases/{case_dir.name}")
    assert page.status_code == 200
    # JSON is HTML-escaped; decode it for the visible technical artifact block.
    import html
    match = re.search(r"<summary>case\.json</summary><pre>(.*?)</pre>", page.text, re.S)
    assert match
    shown = json.loads(html.unescape(match.group(1)))
    assert shown["verdict"]["diagnosis"] == case["verdict"]["diagnosis"]
    assert shown["footer"] == case["footer"]
    assert "Диагноз не установлен" in shown["footer"]
    assert "вид определён" not in shown["footer"]
    for artifact in publication["artifacts"]:
        response = client.get(f"/cases/{case_dir.name}/artifact/{artifact['filename']}"
                              f"?revision={publication['revision']}")
        assert response.status_code == 200
        source = {"zakluchenie_pdf": full, "list_pdf": brief,
                  "report_pdf": report}[artifact["role"]]
        assert response.content == source.read_bytes()
