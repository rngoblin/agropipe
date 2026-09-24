"""Таблица сортов: структурный контракт, адресация и загрузка.

Решение владельца 24.09: таблица сортов **не едет на B**. Справочник
`refbook/<культура>.yaml` предназначен модели и уходит в пакет второго прохода
целиком; таблица «название позиции -> группа спелости» нужна только коду на
стороне A и в пакет не попадает. Разделение держится тем, что на файл таблицы
никто не ссылается в сборке пакета (`llm_execution/stages.py` добавляет ровно
один файл справочника по имени).

Оговорка, записанная в `TAILS.md`: «не едет в пакет» не то же, что «нет на B».
Выкладка отдаёт Server B весь checkout, поэтому файл на диске B лежит; что из
релиза B можно не раскатывать – отдельная задача.

Почему по файлу на культуру, а не одной таблицей: **41 название совпадает
между культурами** (проверено по выгрузке 23.09: «АЛМАЗ» есть и у кукурузы,
и у подсолнечника, «АРМАДА» у кукурузы и озимой пшеницы). Общий словарь по
имени склеил бы разные позиции. Внутри одной культуры дублей нет ни одного
на всех 3048 отобранных позициях, поэтому ключ по имени внутри культуры
безопасен.

`maturity_group` – обязательный ключ, допускающий `null`: словарь «слово
реестра -> ключ справочника» заполняет владелец, и таблица ложится
незаполненной. Пустое значение читается как «группа не определена», вегетация
остаётся протоколом – то же поведение, что при отсутствии записи.
"""
from __future__ import annotations

import copy

import pytest
import yaml

import cultivars as cultivars_mod
from artifact_contracts import ArtifactContractError, validate_cultivars
from crop_domain import CROP_SLUGS, cultivars_filename, normalize_cultivar_name


VALID = {
    "crop": "Пшеница мягкая озимая",
    "source": "Госреестр селекционных достижений, том 1, gossortrf.ru",
    "exported": "2026-09-23",
    "cultivars": {
        "АВГУСТА": {
            "registry_maturity": "среднеранний",
            "maturity_group": None,
            "regions": [5, 6],
            "year": 2006,
            "code": "9705370",
        },
        "АВГУСТИНА": {
            "registry_maturity": "средний (среднеспелый)",
            "maturity_group": "среднеспелая",
            "regions": [3],
            "year": 2025,
            "code": "7852979",
        },
    },
}


def _table(**changes) -> dict:
    payload = copy.deepcopy(VALID)
    payload.update(changes)
    return payload


# ------------------------------------------------------------- нормализация

@pytest.mark.parametrize("raw,expected", [
    ("АВГУСТА", "августа"),
    ("Августа", "августа"),
    ("  августа  ", "августа"),
    ("«АВГУСТА»", "августа"),
    ('"Августа"', "августа"),
    ("КУБАНСКИЙ  102   МВ", "кубанский 102 мв"),
    ("Скороспёлка", "скороспелка"),
    ("Скороспелка", "скороспелка"),
])
def test_name_normalisation_folds_case_quotes_spaces_and_yo(raw, expected):
    assert normalize_cultivar_name(raw) == expected


def test_normalisation_does_not_fold_latin_into_cyrillic():
    """Латиницу не складываем – решение владельца 24.09.

    «КСС» кириллицей и «KCC» латиницей выглядят одинаково, но складывание
    десяти похожих букв склеило бы и по-настоящему разные имена. Промахи
    вместо этого считаются событием в timeline.
    """
    assert normalize_cultivar_name("КСС 5145") != normalize_cultivar_name("KCC 5145")


def test_normalisation_survives_empty_and_none():
    assert normalize_cultivar_name(None) == ""
    assert normalize_cultivar_name("") == ""
    assert normalize_cultivar_name("   ") == ""


# ---------------------------------------------------------------- адресация

def test_crop_slugs_cover_the_crops_that_have_an_export():
    """Таблица «культура -> слаг» ведётся названиями реестра.

    Имя реестра – первоисточник: «Пшеница твердая яровая» без «ё», как реестр
    её и пишет.
    """
    assert CROP_SLUGS["кукуруза"] == "corn"
    assert CROP_SLUGS["подсолнечник"] == "sunflower"
    assert CROP_SLUGS["пшеница мягкая озимая"] == "wheat_soft_winter"
    assert CROP_SLUGS["пшеница мягкая яровая"] == "wheat_soft_spring"
    assert CROP_SLUGS["пшеница твердая яровая"] == "wheat_durum_spring"


@pytest.mark.parametrize("crop,expected", [
    ("Кукуруза", "corn.yaml"),
    ("кукуруза", "corn.yaml"),
    ("Пшеница твёрдая яровая", "wheat_durum_spring.yaml"),
    ("  Пшеница мягкая озимая  ", "wheat_soft_winter.yaml"),
])
def test_cultivars_filename_resolves_by_normalised_crop_name(crop, expected):
    assert cultivars_filename(crop) == expected


@pytest.mark.parametrize("crop", ["рапс", "пшеница", "пшеница озимая", "", None])
def test_unknown_or_ambiguous_crop_has_no_table(crop):
    """Нет точного соответствия – таблицы нет, и это штатное состояние.

    «Пшеница озимая» нарочно в списке: это не название культуры реестра, и
    угадывать, мягкая она или твёрдая, нельзя. Группа спелости тогда не
    определяется, вегетация остаётся протоколом.
    """
    assert cultivars_filename(crop) is None


# ------------------------------------------------------------------ контракт

def test_a_valid_table_passes():
    assert validate_cultivars(VALID, "cultivars/wheat_soft_winter.yaml") == VALID


@pytest.mark.parametrize("key", ["crop", "source", "exported", "cultivars"])
def test_missing_top_level_key_is_rejected(key):
    payload = copy.deepcopy(VALID)
    del payload[key]
    with pytest.raises(ArtifactContractError) as exc:
        validate_cultivars(payload, "cultivars/wheat_soft_winter.yaml")
    assert key in str(exc.value)
    assert "wheat_soft_winter.yaml" in str(exc.value)


def test_unknown_top_level_section_is_rejected_and_named():
    payload = _table(cultivarz={})
    with pytest.raises(ArtifactContractError) as exc:
        validate_cultivars(payload, "cultivars/corn.yaml")
    assert "cultivarz" in str(exc.value)


def test_exported_must_be_an_iso_date():
    with pytest.raises(ArtifactContractError):
        validate_cultivars(_table(exported="23.09.2026"), "cultivars/corn.yaml")


def test_an_empty_table_is_allowed():
    """Файл без записей законен: культура заведена, позиции ещё не внесены."""
    assert validate_cultivars(_table(cultivars={}), "cultivars/corn.yaml")


# --------------------------------------------------------------- запись

def test_maturity_group_is_required_but_may_be_null():
    """Ключ обязателен, значение может быть пустым – решение владельца.

    Обязательность ключа не даёт забыть поле при заполнении вручную;
    возможность `null` позволяет положить таблицу до того, как владелец
    составит словарь «слово реестра -> ключ справочника».
    """
    payload = copy.deepcopy(VALID)
    assert validate_cultivars(payload, "x")["cultivars"]["АВГУСТА"]["maturity_group"] is None

    del payload["cultivars"]["АВГУСТА"]["maturity_group"]
    with pytest.raises(ArtifactContractError) as exc:
        validate_cultivars(payload, "cultivars/corn.yaml")
    assert "maturity_group" in str(exc.value)


@pytest.mark.parametrize("field", ["registry_maturity", "regions"])
def test_entry_requires_the_registry_fields(field):
    payload = copy.deepcopy(VALID)
    del payload["cultivars"]["АВГУСТА"][field]
    with pytest.raises(ArtifactContractError) as exc:
        validate_cultivars(payload, "cultivars/corn.yaml")
    assert field in str(exc.value)


def test_unknown_entry_field_is_rejected():
    payload = copy.deepcopy(VALID)
    payload["cultivars"]["АВГУСТА"]["оригинатор"] = "кто-то"
    with pytest.raises(ArtifactContractError) as exc:
        validate_cultivars(payload, "cultivars/corn.yaml")
    assert "оригинатор" in str(exc.value)


def test_regions_must_be_numbers_of_the_twelve_known_regions():
    """Регионов допуска двенадцать, и это закрытый список формы реестра."""
    payload = copy.deepcopy(VALID)
    payload["cultivars"]["АВГУСТА"]["regions"] = [5, 13]
    with pytest.raises(ArtifactContractError):
        validate_cultivars(payload, "cultivars/corn.yaml")

    payload["cultivars"]["АВГУСТА"]["regions"] = ["5"]
    with pytest.raises(ArtifactContractError):
        validate_cultivars(payload, "cultivars/corn.yaml")


def test_an_entry_without_regions_at_all_is_allowed_as_an_empty_list():
    """Пустой список – «регионов нет», отличается от «не заполнено».

    Звёздочку реестра выгрузка не истолковывает и в таблицу не переносит:
    отобранные позиции всегда с номерами. Пустой список остаётся законным
    для позиции, внесённой вручную.
    """
    payload = copy.deepcopy(VALID)
    payload["cultivars"]["АВГУСТА"]["regions"] = []
    assert validate_cultivars(payload, "x")["cultivars"]["АВГУСТА"]["regions"] == []


# ------------------------------------------------- повторяющиеся ключи

def test_names_colliding_after_normalisation_are_rejected():
    """Два ключа, различающиеся только регистром, – отказ, а не потеря записи.

    Поиск идёт по нормализованному имени, поэтому «АВГУСТА» и «Августа» в
    одном файле неразличимы. Молча оставить одну запись значило бы потерять
    вторую; отказ на загрузке заметен.
    """
    payload = copy.deepcopy(VALID)
    payload["cultivars"]["Августа"] = copy.deepcopy(payload["cultivars"]["АВГУСТА"])
    with pytest.raises(ArtifactContractError) as exc:
        validate_cultivars(payload, "cultivars/corn.yaml")
    message = str(exc.value)
    assert "августа" in message.lower()


def test_names_differing_only_by_yo_collide_too():
    payload = copy.deepcopy(VALID)
    payload["cultivars"]["СКОРОСПЁЛКА"] = copy.deepcopy(payload["cultivars"]["АВГУСТА"])
    payload["cultivars"]["СКОРОСПЕЛКА"] = copy.deepcopy(payload["cultivars"]["АВГУСТА"])
    with pytest.raises(ArtifactContractError):
        validate_cultivars(payload, "cultivars/corn.yaml")


# -------------------------------------------------------------- загрузка

def test_load_returns_none_when_the_crop_has_no_table():
    """Нет таблицы – штатное состояние, как и отсутствие справочника."""
    assert cultivars_mod.load_cultivars("рапс") is None
    assert cultivars_mod.load_cultivars(None) is None


def test_load_returns_none_when_the_file_is_absent(tmp_path, monkeypatch):
    monkeypatch.setattr(cultivars_mod, "CULTIVARS_DIR", tmp_path)
    assert cultivars_mod.load_cultivars("Кукуруза") is None


def test_load_rejects_a_broken_file_and_names_it(tmp_path, monkeypatch):
    broken = copy.deepcopy(VALID)
    del broken["exported"]
    monkeypatch.setattr(cultivars_mod, "CULTIVARS_DIR", tmp_path)
    (tmp_path / "corn.yaml").write_text(
        yaml.safe_dump(broken, allow_unicode=True), encoding="utf-8")
    with pytest.raises(ArtifactContractError) as exc:
        cultivars_mod.load_cultivars("Кукуруза")
    assert "exported" in str(exc.value)
    assert "corn.yaml" in str(exc.value)


def test_load_reads_a_valid_file(tmp_path, monkeypatch):
    monkeypatch.setattr(cultivars_mod, "CULTIVARS_DIR", tmp_path)
    (tmp_path / "wheat_soft_winter.yaml").write_text(
        yaml.safe_dump(VALID, allow_unicode=True), encoding="utf-8")
    table = cultivars_mod.load_cultivars("Пшеница мягкая озимая")
    assert table["crop"] == "Пшеница мягкая озимая"
    assert set(table["cultivars"]) == {"АВГУСТА", "АВГУСТИНА"}


# ============================================================ шаг 3: поиск

MATURITY_REFBOOK = {
    "base_temp_c": 5,
    "maturity_groups": {"среднеспелая": {"gdd_min": 1400, "gdd_max": 1600}},
}


def _extraction_with_cultivar(name, crop="Пшеница мягкая озимая"):
    return {
        "identification": {
            "crop": {"value": crop},
            "cultivar": {"value": name},
        }
    }


@pytest.mark.parametrize("written", [
    "АВГУСТИНА", "Августина", "августина", "  Августина ",
    "«АВГУСТИНА»", '"Августина"',
])
def test_lookup_finds_the_position_however_the_name_is_written(written):
    """Регистр, кавычки и пробелы не мешают найти позицию.

    В реестре имена заглавными, а модель пишет то, что сказал агроном.
    Точное совпадение ключа не срабатывало бы почти никогда.
    """
    result = cultivars_mod.lookup_cultivar(VALID, written)
    assert result.found
    assert result.name == "АВГУСТИНА"
    assert result.matches == 1


def test_lookup_finds_a_name_written_with_yo():
    table = copy.deepcopy(VALID)
    table["cultivars"]["СКОРОСПЕЛКА"] = {
        "registry_maturity": "ранний (раннеспелый)",
        "maturity_group": None, "regions": [9],
    }
    assert cultivars_mod.lookup_cultivar(table, "Скороспёлка").name == "СКОРОСПЕЛКА"


def test_lookup_does_not_match_a_latin_lookalike():
    """Латиницу не складываем – промах, а не ложное попадание."""
    table = copy.deepcopy(VALID)
    table["cultivars"]["КСС 5145"] = {
        "registry_maturity": "очень ранний", "maturity_group": None, "regions": [3]}
    result = cultivars_mod.lookup_cultivar(table, "KCC 5145")
    assert not result.found
    assert result.matches == 0


def test_lookup_reports_zero_matches_for_an_unknown_name():
    result = cultivars_mod.lookup_cultivar(VALID, "НЕИЗВЕСТНЫЙ 1")
    assert result.matches == 0
    assert result.searched == "НЕИЗВЕСТНЫЙ 1"
    assert result.normalized == "неизвестный 1"


def test_lookup_without_a_table_is_a_miss_not_a_crash():
    result = cultivars_mod.lookup_cultivar(None, "АВГУСТА")
    assert result.matches == 0
    assert not result.found


def test_lookup_without_a_name_is_a_miss():
    assert cultivars_mod.lookup_cultivar(VALID, None).matches == 0
    assert cultivars_mod.lookup_cultivar(VALID, "  ").matches == 0


def test_several_matches_are_reported_and_never_chosen():
    """Неоднозначность – не повод выбрать первую.

    В файле, прошедшем контракт, такого быть не может: неразличимые ключи
    отвергаются на загрузке. Но функция поиска обязана вести себя правильно
    и на словаре, собранном в коде.
    """
    table = {"crop": "x", "source": "y", "exported": "2026-09-24", "cultivars": {
        "АВГУСТА": {"registry_maturity": "ранний", "maturity_group": "среднеспелая",
                     "regions": [5]},
        "августа": {"registry_maturity": "поздний", "maturity_group": "среднеспелая",
                     "regions": [6]},
    }}
    result = cultivars_mod.lookup_cultivar(table, "Августа")
    assert result.matches == 2
    assert not result.found
    assert result.entry is None


# ------------------------------------------- связка с группой спелости

def test_group_is_taken_through_the_normalised_lookup():
    import CROPCALC

    table = copy.deepcopy(VALID)
    name, group, assumption = CROPCALC.maturity_group_for(
        _extraction_with_cultivar("августина"), MATURITY_REFBOOK, table)
    assert name == "среднеспелая"
    assert group == {"gdd_min": 1400, "gdd_max": 1600}
    assert "августина" in assumption.lower()


def test_an_empty_maturity_group_leaves_the_group_undetermined():
    """`maturity_group: null` – группа не определена, а не пустая строка.

    Словарь «слово реестра -> ключ справочника» заполняет владелец; пока он
    не заполнен, вегетация остаётся протоколом.
    """
    import CROPCALC

    name, group, _ = CROPCALC.maturity_group_for(
        _extraction_with_cultivar("АВГУСТА"), MATURITY_REFBOOK, copy.deepcopy(VALID))
    assert (name, group) == (None, None)


def test_a_group_name_absent_from_the_refbook_leaves_it_undetermined():
    import CROPCALC

    table = copy.deepcopy(VALID)
    table["cultivars"]["АВГУСТИНА"]["maturity_group"] = "которой-нет"
    name, group, _ = CROPCALC.maturity_group_for(
        _extraction_with_cultivar("АВГУСТИНА"), MATURITY_REFBOOK, table)
    assert (name, group) == (None, None)


# ----------------------------------------------------- событие на промахе

def test_a_miss_produces_event_details_with_name_crop_and_count():
    """Каждый промах – событие в timeline A (решение владельца 24.09).

    Нужны числа, а не догадки: сколько раз имя из извлечения не нашлось в
    таблице, по какой культуре и сколько совпадений было.
    """
    details = cultivars_mod.cultivar_miss_details(
        _extraction_with_cultivar("НЕИЗВЕСТНЫЙ 1"), VALID)
    assert details["cultivar"] == "НЕИЗВЕСТНЫЙ 1"
    assert details["crop"] == "Пшеница мягкая озимая"
    assert details["matches"] == 0
    assert details["table_present"] is True


def test_a_hit_produces_no_event():
    assert cultivars_mod.cultivar_miss_details(
        _extraction_with_cultivar("Августина"), VALID) is None


def test_no_cultivar_named_produces_no_event():
    """Гибрид не назван – это не промах таблицы, событию не о чем сообщать."""
    assert cultivars_mod.cultivar_miss_details(
        _extraction_with_cultivar(None), VALID) is None


def test_a_crop_without_a_table_is_reported_as_such():
    """«Таблицы нет» и «имени в таблице нет» – разные случаи.

    Первое закрывается заведением таблицы, второе – дописыванием позиции.
    Смешать их значило бы не понять по числам, что делать.
    """
    details = cultivars_mod.cultivar_miss_details(
        _extraction_with_cultivar("АВГУСТА", crop="Рапс"), None)
    assert details["table_present"] is False
    assert details["crop"] == "Рапс"


def test_the_timeline_event_has_a_declared_stage():
    import owner_workflow_state

    assert owner_workflow_state.EVENT_STAGES["cultivar_not_matched"] == (
        "DETERMINISTIC_RUNNING")
    assert "cultivar_not_matched" in owner_workflow_state.SUCCESS_EVENTS
