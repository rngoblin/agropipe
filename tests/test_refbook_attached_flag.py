"""Культура без справочника перестаёт идти молча.

Пакет 0, пункт 3 (`TASK_crop_expansion.md`, Р6). До этой правки кейс по
культуре без справочника проходил цепочку до конца, не отказав ни на одном
шаге: справочник просто не добавлялся в пакет второго прохода, граница
принимала пакет из трёх артефактов как законный, и единственным следом
оставались `src: memory` в ответе модели и строка `note` в `cropcalc.json`.
Круг вредных объектов, фазы и параметры класса C приходили из памяти модели,
и проверка это пропускала.

Признак «справочник подключён» – **служебное поле, не содержание**. Он
выводится из значения культуры (оно и так уезжает в извлечении) и наличия
файла в нашем репозитории. О хозяйстве, поле, человеке, координатах и датах
он не говорит ничего, нового артефакта не появляется, и состав данных
клиента в пакете не меняется.

Три состояния, решение владельца 22.09:
  * `True`  – справочник подключён;
  * `False` – не подключён;
  * поле отсутствует – неизвестно, это старые артефакты. `SCORE.py` ставит
    признак всегда, поэтому щель остаётся только у файлов, которые конвейер
    больше не порождает. R09 сохраняет чтение, но неизвестный источник
    больше не разрешает новое утверждение со ссылкой на справочник.
"""
from __future__ import annotations

import json
from pathlib import Path

import pytest

import build_case
import owner_workflow_state
import reasoning.SCORE as score_mod
from artifact_contracts import load_extraction, validate_score
from crop_domain import refbook_attached
from i18n.loader import load_lang
from reasoning.CHECK_REASONING import check as check_reasoning
from template.case_schema import Case


REPO_ROOT = Path(__file__).resolve().parent.parent
FIXTURES = REPO_ROOT / "fixtures"


def _extraction(crop: str, latin: str = "Zea mays") -> dict:
    data = json.loads((FIXTURES / "extraction_kukuruza_zerno.json").read_text("utf-8"))
    data["identification"]["crop"] = {
        "value": crop, "latin": latin, "confidence": 0.9,
        "source": "photo", "basis": "морфология на кадре ВПЛОТНУЮ",
    }
    return data


# ------------------------------------------------- где признак рождается

def test_refbook_attached_is_true_only_for_crops_with_a_file():
    assert refbook_attached("кукуруза на зерно") is True
    assert refbook_attached("подсолнечник") is True


def test_refbook_attached_is_false_for_a_crop_without_a_file():
    """Колосовые семью получают, а файла у них нет – признак ложный.

    Это и есть случай пшеницы до её справочника: семья есть, формула
    урожайности есть, справочника нет.
    """
    assert refbook_attached("пшеница озимая") is False
    assert refbook_attached("ячменя") is False


def test_refbook_attached_is_false_for_a_crop_without_a_family():
    assert refbook_attached("рапс яровой") is False
    assert refbook_attached(None) is False
    assert refbook_attached("") is False


def test_refbook_attached_follows_the_directory_it_is_given(tmp_path):
    """Признак смотрит на диск, а не на таблицу имён.

    Запись в таблице, указывающая на отсутствующий файл, даёт «не
    подключён», а не «подключён»: иначе признак утверждал бы наличие
    справочника, которого нет.
    """
    empty = tmp_path / "refbook"
    empty.mkdir()
    assert refbook_attached("кукуруза", refbook_dir=empty) is False
    (empty / "corn.yaml").write_text("crop: кукуруза\n", encoding="utf-8")
    assert refbook_attached("кукуруза", refbook_dir=empty) is True


# ------------------------------------------------------ признак в score.json

def test_score_sets_the_flag_for_a_crop_with_a_refbook():
    result = score_mod.score(_extraction("кукуруза на зерно"))
    assert result["refbook_attached"] is True


def test_score_sets_the_flag_for_a_crop_without_a_refbook():
    result = score_mod.score(_extraction("пшеница озимая", "Triticum aestivum"))
    assert result["refbook_attached"] is False


def test_score_always_sets_the_flag():
    """Признак ставится всегда, а не только когда справочника нет.

    Иначе «поля нет» означало бы сразу и «старый артефакт», и «справочник
    подключён», и проверка не смогла бы их различить.
    """
    for crop in ("кукуруза", "подсолнечник", "пшеница", "рапс", "гречиха"):
        assert "refbook_attached" in score_mod.score(_extraction(crop))


# ------------------------------------------------------------- контракт score

def test_score_contract_accepts_the_flag_in_both_states():
    base = score_mod.score(_extraction("кукуруза"))
    for state in (True, False):
        payload = dict(base)
        payload["refbook_attached"] = state
        assert validate_score(payload)["refbook_attached"] is state


def test_score_contract_accepts_a_legacy_artifact_without_the_flag():
    """Старый `score.json` без поля остаётся действительным.

    Поле необязательное именно ради этого: эталоны и кейсы, собранные до
    правки, не переписываются и не перестают грузиться.
    """
    legacy = dict(score_mod.score(_extraction("кукуруза")))
    del legacy["refbook_attached"]
    validated = validate_score(legacy)
    assert validated.get("refbook_attached") is None


@pytest.mark.parametrize("filename", ["score_kukuruza_zerno.json",
                                       "score_kukuruza_silos.json",
                                       "score_nut_saratov.json"])
def test_shipped_score_fixtures_still_validate(filename):
    payload = json.loads((FIXTURES / filename).read_text("utf-8"))
    assert validate_score(payload)


# ------------------------------------------------------- парная проверка

def _reasoning_with_src(src: str) -> dict:
    """Эталон с объектами и версиями: у кукурузного `objects` пуст.

    Источник проставляется **всем** версиям всех объектов: у эталона их
    несколько, и правка одной оставила бы остальные с прежним `src`.
    """
    data = json.loads((FIXTURES / "reasoning_nut_saratov.json").read_text("utf-8"))
    for obj in data["objects"]:
        for version in obj["versions"]:
            version["src"] = src
    return data


def test_check_reasoning_fails_on_src_refbook_when_no_refbook_is_attached():
    """Ссылка на справочник, которого не было в пакете, – отказ.

    Модель физически не могла прочитать справочник: артефакта `refbook` в
    пакете не было. `src: "refbook"` в таком ответе означает, что источник
    назван неверно, а содержание пришло из памяти.
    """
    score = dict(score_mod.score(_extraction("пшеница озимая", "Triticum aestivum")))
    bad = check_reasoning(_reasoning_with_src("refbook"), score)
    assert any("refbook" in message for message in bad)


def test_check_reasoning_allows_src_memory_when_no_refbook_is_attached():
    score = dict(score_mod.score(_extraction("пшеница озимая", "Triticum aestivum")))
    bad = check_reasoning(_reasoning_with_src("memory"), score)
    assert not any("справочник" in message.lower() for message in bad)


def test_attached_refbook_flag_alone_no_longer_authorizes_src_refbook():
    """R10-KNOWLEDGE-P1: флаг «справочник был входом» перестал быть допуском.

    Прежний блокер при поднятом флаге молчит, как и раньше, – он проверял
    только то, что файл вообще доехал до второго прохода. Но допуск теперь
    даёт названная и проверенная запись знания, поэтому строка без
    `knowledge_refs` отвергается с новой, своей причиной.
    """
    score = dict(score_mod.score(_extraction("кукуруза на зерно")))
    bad = check_reasoning(_reasoning_with_src("refbook"), score)
    assert not any("не подтверждён как вход" in message for message in bad)
    assert any("записи знания не названы" in message for message in bad)


def test_legacy_score_remains_readable_but_cannot_authorize_a_source_claim():
    """R09 separates structural backward compatibility from new admission."""
    score = dict(score_mod.score(_extraction("пшеница озимая", "Triticum aestivum")))
    del score["refbook_attached"]
    assert validate_score(score)
    bad = check_reasoning(_reasoning_with_src("refbook"), score)
    assert any("справочник" in message.lower() for message in bad)


def test_check_reasoning_without_a_score_does_not_crash():
    assert isinstance(check_reasoning(_reasoning_with_src("refbook")), list)


# ------------------------------------------------------------ как едет на B

def test_the_flag_travels_to_the_provider_inside_score_json(tmp_path):
    """Новой роли артефакта не появляется: признак едет внутри score.json.

    Список ролей пакета второго прохода (`server_boundary/contracts.py`)
    не меняется, потому что артефакт тот же самый.
    """
    from llm_execution.stages import build_request

    case_dir = tmp_path / "wheat_case"
    case_dir.mkdir()
    extraction = _extraction("пшеница озимая", "Triticum aestivum")
    (case_dir / "extraction.json").write_text(
        json.dumps(extraction, ensure_ascii=False), encoding="utf-8")
    (case_dir / "score.json").write_text(
        json.dumps(score_mod.score(extraction), ensure_ascii=False), encoding="utf-8")
    (case_dir / "cropcalc.json").write_text(
        (FIXTURES / "cropcalc_kukuruza_zerno.json").read_text("utf-8"), encoding="utf-8")

    request = build_request("reasoning", case_dir)
    roles = [item.role for item in request.input_artifacts]
    assert roles == ["extraction", "score", "cropcalc"]

    score_artifact = next(a for a in request.input_artifacts if a.role == "score")
    raw = (case_dir / score_artifact.relative_path).read_bytes()
    assert json.loads(raw.decode("utf-8"))["refbook_attached"] is False

    # и переживает санитизацию границы: она делает глубокую копию и
    # применяет только сканирование на личные данные, полей не фильтрует
    from server_boundary.privacy import sanitize_json_artifact

    sanitized = sanitize_json_artifact(raw, "score", case_dir.name)
    assert json.loads(sanitized.decode("utf-8"))["refbook_attached"] is False


def test_the_flag_carries_nothing_about_the_client():
    """Граница: признак служебный, состав данных клиента не меняется.

    Значение – булево, выведенное из имени культуры и наличия файла в нашем
    репозитории. Ни хозяйства, ни поля, ни человека, ни координат, ни дат.
    """
    result = score_mod.score(_extraction("пшеница озимая", "Triticum aestivum"))
    assert isinstance(result["refbook_attached"], bool)


# --------------------------------------------------------------- документ

def test_case_meta_carries_the_flag(tmp_path):
    case_dir = tmp_path / "wheat_case"
    case_dir.mkdir()
    extraction = _extraction("пшеница озимая", "Triticum aestivum")
    (case_dir / "extraction.json").write_text(
        json.dumps(extraction, ensure_ascii=False), encoding="utf-8")
    score = score_mod.score(extraction)
    reasoning = json.loads((FIXTURES / "reasoning_kukuruza_zerno.json").read_text("utf-8"))

    case = build_case.build(reasoning, score, case_dir)
    Case.model_validate(case)
    assert case["meta"]["refbook_attached"] is False


def test_case_meta_flag_is_true_when_the_refbook_is_attached(tmp_path):
    case_dir = tmp_path / "corn_case"
    case_dir.mkdir()
    extraction = _extraction("кукуруза на зерно")
    (case_dir / "extraction.json").write_text(
        json.dumps(extraction, ensure_ascii=False), encoding="utf-8")
    score = score_mod.score(extraction)
    reasoning = json.loads((FIXTURES / "reasoning_kukuruza_zerno.json").read_text("utf-8"))

    case = build_case.build(reasoning, score, case_dir)
    assert case["meta"]["refbook_attached"] is True


@pytest.mark.parametrize("lang", ["ru", "en"])
def test_both_languages_carry_the_note(lang):
    text = load_lang(lang)["refbook_not_attached_note"]
    assert text
    assert "ТРЕБУЕТ СВЕРКИ" in text if lang == "ru" else True


def test_the_russian_note_is_the_wording_the_owner_dictated():
    note = load_lang("ru")["refbook_not_attached_note"]
    assert "справочник для культуры не подключён" in note
    assert "по общим знаниям" in note
    assert note.rstrip().endswith("ТРЕБУЕТ СВЕРКИ")


def test_the_english_note_avoids_the_verification_flag_token():
    """Английская нота не использует метку `SUBJECT TO VERIFICATION`.

    `i18n/CHECK_EN.py` требует, чтобы рядом с этой меткой хотя бы раз стояла
    полная оговорка про государственный каталог пестицидов. Нота про
    справочник к регистрации пестицидов отношения не имеет, и привязывать
    к ней каталог было бы неверно по существу.
    """
    note = load_lang("en")["refbook_not_attached_note"]
    assert "SUBJECT TO VERIFICATION" not in note
    assert "verification" in note.lower()


def _render_html(case: dict, tmp_path: Path, lang: str = "ru") -> str:
    """Рендерит во временный каталог и возвращает промежуточный HTML.

    Рендер всегда во временный каталог: правила починки запрещают писать
    рендеры в репозиторий.
    """
    from template import render

    case_path = tmp_path / "case.json"
    case_path.write_text(json.dumps(case, ensure_ascii=False), encoding="utf-8")
    out_pdf = tmp_path / "out.pdf"
    render.render(str(case_path), str(out_pdf), lang=lang)
    return out_pdf.with_suffix(".html").read_text(encoding="utf-8")


def _built_case(tmp_path: Path) -> dict:
    """Собранный кейс, а не `template/case_sample.json`.

    Образец в `template/` не соответствует текущей схеме: в нём есть
    `checks` и нет `not_damage`, и `Case.model_validate` его отвергает.
    Это чужой хвост, пакетом 0 он не чинится.
    """
    case_dir = tmp_path / "built"
    case_dir.mkdir()
    extraction = _extraction("кукуруза на зерно")
    (case_dir / "extraction.json").write_text(
        json.dumps(extraction, ensure_ascii=False), encoding="utf-8")
    reasoning = json.loads(
        (FIXTURES / "reasoning_kukuruza_zerno.json").read_text("utf-8"))
    return build_case.build(reasoning, score_mod.score(extraction), case_dir)


def test_the_document_prints_the_note_when_no_refbook_is_attached(tmp_path):
    case = _built_case(tmp_path)
    case["meta"]["refbook_attached"] = False
    html = _render_html(case, tmp_path)
    assert load_lang("ru")["refbook_not_attached_note"] in html


def test_the_document_stays_silent_when_the_refbook_is_attached(tmp_path):
    case = _built_case(tmp_path)
    case["meta"]["refbook_attached"] = True
    html = _render_html(case, tmp_path)
    assert load_lang("ru")["refbook_not_attached_note"] not in html


def test_a_case_built_before_the_flag_renders_unchanged(tmp_path):
    """Кейс без признака не печатает ноту и не роняет рендер.

    Шаблон работает под `StrictUndefined`, поэтому отсутствующее поле –
    это падение рендера, а не пустая строка. Дефолт ставится в `render.py`
    рядом с таким же дефолтом для `date_mismatch_note`.
    """
    case = _built_case(tmp_path)
    case["meta"].pop("refbook_attached", None)
    html = _render_html(case, tmp_path)
    assert load_lang("ru")["refbook_not_attached_note"] not in html


# ------------------------------------------------------------- timeline A

def test_the_timeline_event_has_a_declared_stage():
    """Событие объявлено, как `weather_not_applicable`.

    Находка 7 раздела 8: у погоды такое событие есть, а у CROPCALC не было
    ни одного. Отсутствие объявленной стадии означало бы, что событие
    молча деградирует до текущей стадии (`owner_workflow_state:132`).
    """
    assert owner_workflow_state.EVENT_STAGES["refbook_not_attached"] == (
        "DETERMINISTIC_RUNNING")
    assert "refbook_not_attached" in owner_workflow_state.SUCCESS_EVENTS
