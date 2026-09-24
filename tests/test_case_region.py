"""Регион кейса: разрешение из текста, geo.json и номер в score.json.

Решения владельца 25.09, пункты 5 и 6: регион разрешается из текста `intake.md`
по таблице субъектов, сверяется с извлечением, кладётся в `geo.json`; в
`score.json` уходит **только номер**, как служебное поле. Ни одного региона или
несколько – действуют базовые значения, без выбора; при нескольких кандидатах
оговорка в документе и событие в timeline A с кандидатами.

Почему сопоставление по границам слов, а не подстрокой: в таблице субъектов
«омская» лежит внутри «костромская» и «томская», а «ненецкий» внутри
«ямало-ненецкий». Подстрочное совпадение сделало бы совершенно ясный кейс из
Костромы неоднозначным. Проверено на настоящих 89 субъектах.
"""
from __future__ import annotations

import json
from pathlib import Path

import pytest

import regions as regions_mod
from artifact_contracts import ArtifactContractError, validate_score, validate_subjects


REPO_ROOT = Path(__file__).resolve().parent.parent


SUBJECTS = {
    "source": "https://gossortrf.ru/publication/",
    "exported": "2026-09-24",
    "subjects": {
        "Оренбургская область": {"region": 9, "region_name": "Уральский регион"},
        "Челябинская область": {"region": 9, "region_name": "Уральский регион"},
        "Костромская область": {"region": 2, "region_name": "Северо-Западный регион"},
        "Омская область": {"region": 10, "region_name": "Западно-Сибирский регион"},
        "Томская область": {"region": 10, "region_name": "Западно-Сибирский регион"},
        "Ненецкий автономный округ": {"region": 1, "region_name": "Северный регион"},
        "Ямало-Ненецкий автономный округ": {"region": 10,
                                             "region_name": "Западно-Сибирский регион"},
        "Республика Алтай": {"region": 11, "region_name": "Восточно-Сибирский регион"},
        "Алтайский край": {"region": 10, "region_name": "Западно-Сибирский регион"},
        "Республика Башкортостан": {"region": 9, "region_name": "Уральский регион"},
        "Приморский край": {"region": 13, "region_name": "Дальневосточный Южный регион"},
        "Республика Коми": {"region": 2, "region_name": "Северо-Западный регион"},
    },
}


# ------------------------------------------------------------------ контракт

def test_a_valid_subjects_table_passes():
    assert validate_subjects(SUBJECTS, "regions/subjects.yaml") == SUBJECTS


@pytest.mark.parametrize("key", ["source", "exported", "subjects"])
def test_missing_top_level_key_is_rejected(key):
    payload = json.loads(json.dumps(SUBJECTS))
    del payload[key]
    with pytest.raises(ArtifactContractError) as exc:
        validate_subjects(payload, "regions/subjects.yaml")
    assert key in str(exc.value)


def test_the_table_keeps_the_site_numbering_up_to_thirteen():
    """Таблица субъектов хранит 1–13 дословно.

    Схлопывание 13 в 12 делает `collapse_to_listing_region` и только при
    сопоставлении с сортами и уточнениями (`TAILS.md`, 25.09). В самой таблице
    номер остаётся как на сайте.
    """
    assert validate_subjects(SUBJECTS, "x")["subjects"]["Приморский край"]["region"] == 13


def test_a_region_number_above_thirteen_is_rejected():
    payload = json.loads(json.dumps(SUBJECTS))
    payload["subjects"]["Приморский край"]["region"] = 14
    with pytest.raises(ArtifactContractError):
        validate_subjects(payload, "regions/subjects.yaml")


def test_the_shipped_subjects_table_is_complete_and_valid():
    """Настоящая таблица в репозитории проходит контракт и полна.

    Восемьдесят девять субъектов, тринадцать регионов – ровно то, что отдала
    выгрузка 24.09.
    """
    table = regions_mod.load_subjects()
    assert table is not None
    assert len(table["subjects"]) == 89

    counts: dict[int, int] = {}
    for entry in table["subjects"].values():
        counts[entry["region"]] = counts.get(entry["region"], 0) + 1
    # числа выгрузки 24.09; заперты поштучно, а не множеством номеров:
    # иначе перенос одного субъекта из региона в регион прошёл бы незаметно
    assert counts == {1: 5, 2: 9, 3: 9, 4: 7, 5: 8, 6: 14, 7: 5, 8: 4,
                      9: 4, 10: 9, 11: 7, 12: 5, 13: 3}
    assert table["subjects"]["Приморский край"]["region"] == 13
    assert table["subjects"]["Оренбургская область"]["region"] == 9


# -------------------------------------------------------------- разрешение

def _resolve(text):
    return regions_mod.resolve_region(text, SUBJECTS)


def test_a_single_named_subject_resolves():
    found = _resolve("Оренбургская область, Бугурусланский район")
    assert found.subject == "Оренбургская область"
    assert found.region == 9
    assert found.listing_region == 9
    assert found.candidates == ["Оренбургская область"]


def test_a_subject_named_without_its_type_word_resolves():
    """«Башкортостан» без слова «Республика» – то же самое.

    Обе формы выводятся из названия механически, а не придумываются: полное
    название и его отличительная часть без родового слова.
    """
    assert _resolve("Башкортостан, Стерлитамакский район").subject == "Республика Башкортостан"
    assert _resolve("Республика Башкортостан").subject == "Республика Башкортостан"


@pytest.mark.parametrize("text,expected", [
    ("Костромская область", "Костромская область"),
    ("Томская область", "Томская область"),
    ("Омская область", "Омская область"),
])
def test_a_shorter_name_inside_a_longer_one_does_not_match(text, expected):
    """«Омская» внутри «Костромская» – не совпадение.

    Сопоставление идёт по границам слов. Подстрочное сделало бы кейс из
    Костромы неоднозначным между Костромской и Омской областями.
    """
    found = _resolve(text)
    assert found.candidates == [expected]
    assert found.subject == expected


def test_a_subject_core_inside_an_unrelated_word_does_not_match():
    """«Коми» внутри «комитет» – не совпадение.

    Здесь работают именно границы слов: правило «из вложенных совпадений
    остаётся более длинное» тут не помогает, потому что «комитет» не является
    названием субъекта и своего совпадения не даёт. Без границ слов кейс
    получил бы вторым кандидатом Республику Коми и стал бы неоднозначным.
    """
    found = _resolve("Комитет по земледелию, Оренбургская область")
    assert found.candidates == ["Оренбургская область"]


def test_a_nested_name_resolves_to_the_longer_subject():
    """«Ямало-Ненецкий» не превращается в двух кандидатов с «Ненецким».

    Границы слов здесь не помогают: дефис сам является границей. Поэтому из
    вложенных совпадений остаётся более длинное – это правило, а не догадка.
    """
    found = _resolve("Ямало-Ненецкий автономный округ, Пуровский район")
    assert found.candidates == ["Ямало-Ненецкий автономный округ"]
    assert found.region == 10


def test_the_plain_nenets_district_still_resolves():
    found = _resolve("Ненецкий автономный округ")
    assert found.subject == "Ненецкий автономный округ"
    assert found.region == 1


@pytest.mark.parametrize("text,expected", [
    ("Алтайский край", "Алтайский край"),
    ("Республика Алтай", "Республика Алтай"),
])
def test_altai_krai_and_altai_republic_do_not_mix(text, expected):
    assert _resolve(text).subject == expected


def test_the_southern_far_east_is_collapsed_for_matching():
    """Регион 13 в кейсе даёт 12 для сопоставления с сортами и уточнениями.

    В таблице субъектов Приморье – тринадцатый регион, в перечнях сортов
    тринадцатого нет вовсе.
    """
    found = _resolve("Приморский край, Уссурийский район")
    assert found.region == 13
    assert found.listing_region == 12


def test_no_subject_named_gives_no_region():
    found = _resolve("поле за селом, вдоль лесополосы")
    assert found.candidates == []
    assert found.subject is None
    assert found.region is None
    assert found.listing_region is None


def test_several_subjects_named_give_no_region_but_keep_the_candidates():
    """Несколько кандидатов – базовые значения, без выбора.

    Выбрать первый названный нельзя по той же причине, по которой нельзя
    выбрать первое совпадение имени сорта: ложное уточнение хуже
    отсутствующего, потому что выглядит адресным.
    """
    found = _resolve("Оренбургская область и Челябинская область, два поля")
    assert sorted(found.candidates) == ["Оренбургская область", "Челябинская область"]
    assert found.subject is None
    assert found.region is None
    assert found.ambiguous is True


def test_empty_text_is_handled():
    for text in (None, "", "   "):
        found = _resolve(text)
        assert found.candidates == []
        assert found.region is None


def test_resolution_without_a_table_is_not_a_crash():
    found = regions_mod.resolve_region("Оренбургская область", None)
    assert found.candidates == []
    assert found.region is None


def test_case_is_ignored():
    assert _resolve("оренбургская ОБЛАСТЬ").subject == "Оренбургская область"


# ------------------------------------------------- сверка с извлечением

def test_a_matching_extraction_region_is_reported_as_agreeing():
    check = regions_mod.cross_check("Оренбургская область", "Оренбургская область",
                                     SUBJECTS)
    assert check["agrees"] is True
    assert check["extraction_subject"] == "Оренбургская область"


def test_a_diverging_extraction_region_is_reported_not_silently_preferred():
    """Расхождение фиксируется, а не решается молча.

    Текст приёма печатает оператор, извлечение читает модель. Кто прав, из
    данных не следует, поэтому расхождение называется, а регион остаётся тем,
    что разрешён из приёма.
    """
    check = regions_mod.cross_check("Оренбургская область", "Челябинская область",
                                     SUBJECTS)
    assert check["agrees"] is False
    assert check["extraction_subject"] == "Челябинская область"


def test_an_unreadable_extraction_region_is_not_a_divergence():
    check = regions_mod.cross_check("Оренбургская область", None, SUBJECTS)
    assert check["agrees"] is None
    assert check["extraction_subject"] is None


# ---------------------------------------------------------- score.json

def test_score_carries_only_the_region_number(tmp_path, monkeypatch):
    """В score.json уходит номер и ничего больше.

    Название субъекта остаётся на стороне A в geo.json: модель и так видит
    регион текстом в извлечении, а для сопоставления уточнений нужен номер.
    """
    import reasoning.SCORE as score_mod

    extraction = json.loads(
        (REPO_ROOT / "fixtures" / "extraction_kukuruza_zerno.json").read_text("utf-8"))
    geo = {
        "schema": "agro.geo/v1.0", "lat": None, "lon": None, "precision": "нет",
        "source": None, "note": "нет", "timing_schema": "agro.survey_timing/v1.1",
        "date_survey": "2026-09-10", "date_survey_source": "text",
        "date_survey_claimed": "2026-09-10", "date_mismatch": False,
        "date_spread_days": 0, "date_survey_answer": "not_asked",
        "date_survey_model": "2026-09-10", "date_model_mismatch": False,
        # Приморье намеренно: в таблице субъектов это 13, в нумерации
        # перечней 12. Совпадали бы – подмена источника была бы незаметна.
        "region_subject": "Приморский край", "region_number": 13,
        "region_listing_number": 12, "region_candidates": ["Приморский край"],
        "region_source": "intake", "region_matches_extraction": True,
    }
    (tmp_path / "geo.json").write_text(json.dumps(geo, ensure_ascii=False),
                                        encoding="utf-8")
    result = score_mod.score(extraction, case_dir=tmp_path)
    assert result["region_number"] == 12
    assert "region_subject" not in result
    assert "region_candidates" not in result


def test_score_without_a_resolved_region_carries_null():
    import reasoning.SCORE as score_mod

    extraction = json.loads(
        (REPO_ROOT / "fixtures" / "extraction_kukuruza_zerno.json").read_text("utf-8"))
    assert score_mod.score(extraction)["region_number"] is None


def test_the_score_contract_accepts_a_legacy_artifact_without_the_field():
    payload = json.loads(
        (REPO_ROOT / "fixtures" / "score_kukuruza_zerno.json").read_text("utf-8"))
    assert validate_score(payload).get("region_number") is None


@pytest.mark.parametrize("number", [0, 13, 14, "9"])
def test_the_score_contract_refuses_a_region_outside_the_listing_numbering(number):
    """В score.json уходит номер перечней, 1–12, уже схлопнутый."""
    payload = json.loads(
        (REPO_ROOT / "fixtures" / "score_kukuruza_zerno.json").read_text("utf-8"))
    payload["region_number"] = number
    with pytest.raises(ArtifactContractError):
        validate_score(payload)


# ------------------------------------------------------------- timeline A

def test_the_ambiguity_event_has_a_declared_stage():
    import owner_workflow_state

    assert owner_workflow_state.EVENT_STAGES["region_ambiguous"] == "DETERMINISTIC_RUNNING"
    assert "region_ambiguous" in owner_workflow_state.SUCCESS_EVENTS


def test_ambiguity_details_carry_the_candidates():
    details = regions_mod.region_ambiguity_details({
        "region_candidates": ["Оренбургская область", "Челябинская область"],
        "region_number": None,
    })
    assert details["candidates"] == ["Оренбургская область", "Челябинская область"]
    assert details["count"] == 2


def test_a_resolved_region_produces_no_ambiguity_event():
    assert regions_mod.region_ambiguity_details({
        "region_candidates": ["Оренбургская область"], "region_number": 9}) is None


def test_no_candidates_produce_no_ambiguity_event():
    """Ни одного региона – это не неоднозначность, а отсутствие данных."""
    assert regions_mod.region_ambiguity_details({
        "region_candidates": [], "region_number": None}) is None


# ------------------------------------------------------ geo.json пишет регион

@pytest.fixture(autouse=True)
def no_geocoding(monkeypatch):
    """Запретить геокодирование во всём файле.

    `geo.resolve()` без координат доходит до геокодера и уходит в сеть, а
    попутно пишет `geo_cache.json` в корне репозитория – защищённый путь, за
    которым следит снимок `tests/conftest.py`. Тесты региона к геокодированию
    отношения не имеют: регион разрешается из текста приёма.

    Поймано снимком conftest: он честно выдал SAFETY FAIL на записанный кеш.
    """
    import geo

    monkeypatch.setattr(geo, "geocode", lambda _place: None)


def _case(tmp_path, intake_region=None, extraction_region=None):
    case_dir = tmp_path / "case"
    case_dir.mkdir()
    # Настоящий intake.md начинается прямо с полей, без заголовка: разбор
    # шапки останавливается на первой строке, не являющейся полем.
    lines = [f"регион:        {intake_region if intake_region is not None else 'не заявлен'}"]
    (case_dir / "intake.md").write_text("\n".join(lines) + "\n", encoding="utf-8")
    if extraction_region is not None:
        extraction = json.loads(
            (REPO_ROOT / "fixtures" / "extraction_kukuruza_zerno.json").read_text("utf-8"))
        extraction["identification"]["region"] = {
            "value": extraction_region, "confidence": 0.9, "source": "text"}
        (case_dir / "extraction.json").write_text(
            json.dumps(extraction, ensure_ascii=False), encoding="utf-8")
    return case_dir


def test_geo_records_the_region_resolved_from_intake(tmp_path):
    import geo

    result = geo.resolve(_case(tmp_path, intake_region="Оренбургская область"))
    assert result["region_subject"] == "Оренбургская область"
    assert result["region_number"] == 9
    assert result["region_listing_number"] == 9
    assert result["region_source"] == "intake"


def test_geo_records_the_candidates_when_several_are_named(tmp_path):
    import geo

    result = geo.resolve(_case(
        tmp_path, intake_region="Оренбургская область и Челябинская область"))
    assert result["region_number"] is None
    assert sorted(result["region_candidates"]) == [
        "Оренбургская область", "Челябинская область"]


def test_geo_records_nothing_when_no_region_is_named(tmp_path):
    import geo

    result = geo.resolve(_case(tmp_path, intake_region="поле за селом"))
    assert result["region_number"] is None
    assert result["region_candidates"] == []
    assert result["region_subject"] is None


def test_geo_notes_agreement_with_the_extraction(tmp_path):
    import geo

    result = geo.resolve(_case(tmp_path, intake_region="Оренбургская область",
                                extraction_region="Оренбургская область"))
    assert result["region_matches_extraction"] is True


def test_geo_notes_divergence_without_preferring_the_model(tmp_path):
    """Расхождение названо, а регион остаётся тем, что в приёме.

    Текст приёма печатает оператор, извлечение читает модель. Кто прав, из
    данных не следует.
    """
    import geo

    result = geo.resolve(_case(tmp_path, intake_region="Оренбургская область",
                                extraction_region="Челябинская область"))
    assert result["region_matches_extraction"] is False
    assert result["region_subject"] == "Оренбургская область"


def test_geo_without_an_intake_file_does_not_crash(tmp_path):
    import geo

    case_dir = tmp_path / "empty"
    case_dir.mkdir()
    result = geo.resolve(case_dir)
    assert result["region_number"] is None
