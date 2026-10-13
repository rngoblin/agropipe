"""Одностраничный клиентский отчёт (R10-H4B).

Клиент получает ровно один лист A4. Доказательная база – полное заключение и
лист решения – остаётся внутри кейса. Проверяется:

- геометрия: один лист A4, без второй страницы и без молчаливого усечения;
- кадры: до четырёх разных, меньшее число без дублирования;
- содержание: статус из diagnostic_presentation, вывод, действия, состояние
  защиты, ограничения;
- запреты: ни действующих веществ, ни норм, ни численных порогов обследования;
- отказ по закрытому кругу, когда исходных данных не хватает;
- контракт публикации: новая обязана нести report_pdf, старая читается как есть.
"""
from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path

import pytest
from pypdf import PdfReader

import case_state
import template.render as render
from report_view import ReportDataError
from state_atomicity import atomic_write_bytes, atomic_write_json

pytestmark = pytest.mark.render

ROOT = Path(__file__).resolve().parent.parent
# template/case_sample.json схеме Case уже не соответствует (отдельный хвост),
# поэтому берётся та же фикстура, на которой проверяется публикация в CHECK_bot_draft.py
SAMPLE = ROOT / "experiments" / "visual-v2" / "fixtures" / "buguruslan_corn.json"
PHOTO_SOURCES = sorted((ROOT / "fixtures" / "eval" / "photos" / "grain").glob("*.jpg"))
A4_PT = (595.276, 841.89)


def _case(tmp_path: Path, *, photos: int = 4, **overrides) -> Path:
    """Кейс во временном каталоге с настоящими кадрами рядом."""
    case_dir = tmp_path / "case"
    (case_dir / "photos").mkdir(parents=True)
    data = json.loads(SAMPLE.read_text(encoding="utf-8"))
    rows = []
    for index, source in enumerate(PHOTO_SOURCES[:photos], 1):
        target = case_dir / "photos" / f"{index:03d}.jpg"
        shutil.copy2(source, target)
        rows.append({"id": f"F{index}", "cap": f"Кадр {index}", "src": target.resolve().as_uri()})
    data["photos"] = rows
    data.update(overrides)
    case_path = case_dir / "case.json"
    atomic_write_json(case_path, data)
    return case_path


def _render(case_path: Path, out: Path) -> int:
    return render.render_report(str(case_path), str(out))


def _text(pdf: Path) -> str:
    return subprocess.run(["pdftotext", str(pdf), "-"],
                          capture_output=True, text=True, check=True).stdout


def _images(pdf: Path) -> list[bytes]:
    return [image.data for image in PdfReader(pdf).pages[0].images]


def test_report_is_one_a4_page_with_four_photos(tmp_path):
    case_path = _case(tmp_path, photos=4)
    out = tmp_path / "report.pdf"
    assert _render(case_path, out) == 1

    reader = PdfReader(out)
    assert len(reader.pages) == 1
    box = reader.pages[0].mediabox
    assert (round(float(box.width), 3), round(float(box.height), 3)) == A4_PT
    images = _images(out)
    assert len(images) == 4
    assert len(set(images)) == 4


@pytest.mark.parametrize("photos", [1, 2, 3])
def test_fewer_photos_are_not_duplicated(tmp_path, photos):
    out = tmp_path / "report.pdf"
    assert _render(_case(tmp_path, photos=photos), out) == 1
    images = _images(out)
    assert len(images) == photos
    assert len(set(images)) == photos


def test_report_shows_status_conclusion_actions_and_limitations(tmp_path):
    case_path = _case(tmp_path)
    out = tmp_path / "report.pdf"
    _render(case_path, out)
    data = json.loads(case_path.read_text(encoding="utf-8"))
    text = " ".join(_text(out).split())

    from i18n.loader import load_lang
    from diagnostic_presentation import diagnostic_status
    t = load_lang("ru")
    status = diagnostic_status(data)

    assert t[status.label_key] in text
    assert not status.established
    assert data["verdict"]["diagnosis"][:40] in text
    assert t["report_actions_title"] in text
    assert data["survey"][0]["what"] in text
    assert t["report_limitations_title"] in text
    # «Основания» – внутренний раздел полного заключения, клиенту не выводится
    assert "Основания" not in text


def test_active_ingredients_and_thresholds_never_reach_the_client(tmp_path):
    case_path = _case(tmp_path)
    out = tmp_path / "report.pdf"
    _render(case_path, out)
    data = json.loads(case_path.read_text(encoding="utf-8"))
    text = _text(out)

    from i18n.loader import load_lang
    t = load_lang("ru")
    assert data["protection"], "фикстура обязана содержать строки защиты"
    for row in data["protection"]:
        assert row["ai"] not in text
        assert row["cls"] not in text
    for item in data["survey"]:
        if item.get("threshold"):
            assert item["threshold"] not in text
    assert t["report_protection_unverified"] in " ".join(text.split())


def test_empty_protection_reports_absence_without_a_table(tmp_path):
    case_path = _case(tmp_path, protection=[])
    out = tmp_path / "report.pdf"
    _render(case_path, out)
    text = " ".join(_text(out).split())

    from i18n.loader import load_lang
    t = load_lang("ru")
    assert t["report_protection_none"] in text
    html = out.with_suffix(".html").read_text(encoding="utf-8")
    assert "<table" not in html


@pytest.mark.parametrize("overrides, reason", [
    ({"photos": []}, "кадр"),
    ({"verdict_diagnosis": ""}, "verdict.diagnosis"),
])
def test_report_fails_closed_without_required_material(tmp_path, overrides, reason):
    case_path = _case(tmp_path)
    data = json.loads(case_path.read_text(encoding="utf-8"))
    if "verdict_diagnosis" in overrides:
        data["verdict"]["diagnosis"] = overrides["verdict_diagnosis"]
    else:
        data.update(overrides)
    atomic_write_json(case_path, data)
    with pytest.raises(ReportDataError) as exc:
        _render(case_path, tmp_path / "report.pdf")
    assert reason in str(exc.value)
    assert not (tmp_path / "report.pdf").exists()


def test_actions_fall_back_to_gaps_when_survey_is_empty(tmp_path):
    case_path = _case(tmp_path, survey=[])
    out = tmp_path / "report.pdf"
    _render(case_path, out)
    data = json.loads(case_path.read_text(encoding="utf-8"))
    text = " ".join(_text(out).split())
    first_gap = " ".join(data["gaps"]["items"][0].split())
    assert first_gap[:40] in text


def test_report_without_actions_still_carries_status_and_limitations(tmp_path):
    case_path = _case(tmp_path, survey=[], gaps={"lead": "", "items": []})
    out = tmp_path / "report.pdf"
    assert _render(case_path, out) == 1
    text = " ".join(_text(out).split())

    from i18n.loader import load_lang
    t = load_lang("ru")
    assert t["report_actions_title"] not in text
    assert t["report_limitations_title"] in text
    assert t["report_protection_title"] in text


def test_overflowing_report_fails_instead_of_truncating(tmp_path):
    long_survey = [
        {"what": f"Шаг {n}: " + "осмотр растений и описание повреждений " * 12,
         "how": "подробный протокол " * 40, "threshold": "не задан", "check": True}
        for n in range(1, 4)
    ]
    case_path = _case(tmp_path, survey=long_survey)
    data = json.loads(case_path.read_text(encoding="utf-8"))
    data["verdict"]["diagnosis"] = "Не установлен. " + "развёрнутое описание наблюдений " * 60
    atomic_write_json(case_path, data)
    with pytest.raises(ReportDataError) as exc:
        _render(case_path, tmp_path / "report.pdf")
    assert "стр." in str(exc.value)
    assert not (tmp_path / "report.pdf").exists()


def _publication_artifacts(case_dir: Path, roles: list[str]) -> list[tuple[str, Path]]:
    out = []
    for role in roles:
        path = case_dir / f"{role}.pdf"
        atomic_write_bytes(path, f"%PDF-1.4 {role}\n".encode())
        out.append((role, path))
    return out


def test_new_publication_requires_the_client_report_role(tmp_path):
    case_path = _case(tmp_path)
    case_dir = case_path.parent
    artifacts = _publication_artifacts(case_dir, ["zakluchenie_pdf", "list_pdf"])
    with pytest.raises(case_state.AtomicValidationError) as exc:
        case_state.publication_payload(case_dir, case_path, artifacts)
    assert case_state.CLIENT_PUBLICATION_ROLE in str(exc.value)

    artifacts += _publication_artifacts(case_dir, [case_state.CLIENT_PUBLICATION_ROLE])
    payload = case_state.publication_payload(case_dir, case_path, artifacts)
    roles = {row["role"] for row in payload["artifacts"]}
    assert case_state.CLIENT_PUBLICATION_ROLE in roles


def test_binding_prefers_the_client_report_and_still_reads_legacy(tmp_path):
    case_path = _case(tmp_path)
    case_dir = case_path.parent
    artifacts = _publication_artifacts(
        case_dir, ["zakluchenie_pdf", "list_pdf", case_state.CLIENT_PUBLICATION_ROLE])
    payload = case_state.publication_payload(case_dir, case_path, artifacts)
    atomic_write_json(case_dir / case_state.PUBLICATION_FILENAME, payload,
                      payload_validator=case_state.validate_publication_payload)
    binding = case_state.current_case_binding(case_dir)
    client_row = next(row for row in payload["artifacts"]
                      if row["role"] == case_state.CLIENT_PUBLICATION_ROLE)
    assert binding["artifact"] == client_row["filename"]

    # Публикация до H4B: роли report_pdf нет, клиентским остаётся заключение.
    legacy_rows = [row for row in payload["artifacts"]
                   if row["role"] != case_state.CLIENT_PUBLICATION_ROLE]
    legacy = dict(payload, artifacts=legacy_rows)
    legacy["revision"] = case_state._publication_revision(
        legacy["case_sha256"], legacy_rows, legacy.get("build_input_manifest_sha256"))
    atomic_write_json(case_dir / case_state.PUBLICATION_FILENAME, legacy,
                      payload_validator=case_state.validate_publication_payload)
    legacy_binding = case_state.current_case_binding(case_dir)
    zakl_row = next(row for row in legacy_rows if row["role"] == "zakluchenie_pdf")
    assert legacy_binding["artifact"] == zakl_row["filename"]
