"""Генератор таблицы сортов из выгрузки Госреестра: отбор и преобразование.

Скрипт `scripts/gosreestr_to_cultivars.py` превращает CSV выгрузки в
`cultivars/<слаг>.yaml`. Проверяются чистые функции отбора и преобразования;
сама выгрузка в репозитории не лежит, поэтому строки задаются здесь.

Отбор по решениям владельца 24.09: товарные позиции (всё, кроме линий и
родительских компонентов – записи с пустой категорией включаются), группа
спелости заполнена, регионы номерами. По регионам не фильтруем: регион
остаётся колонкой, отфильтровать можно при чтении.

`maturity_group` генератор оставляет пустым всегда: словарь «слово реестра ->
ключ справочника» заполняет владелец, и придумывать его за него нельзя.
"""
from __future__ import annotations

import sys
from pathlib import Path

import pytest
import yaml

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))

from gosreestr_to_cultivars import (  # noqa: E402
    EXCLUDED_CATEGORIES,
    build_table,
    entry_from_row,
    is_selected,
    regions_of,
    selection_report,
)
from artifact_contracts import validate_cultivars  # noqa: E402


def _row(**changes) -> dict:
    row = {
        "название": "КУБАНСКИЙ 102 МВ",
        "культура": "Кукуруза (Зернокормовые)",
        "категория": "простой гибрид",
        "группа_спелости": "очень ранний",
        "регионы_допуска": "3 4 11",
        "оригинатор": "",
        "год_включения": "2021",
        "код": "8153063",
        "адрес_карточки": "https://gossortrf.ru/registry/x/kubanskiy-102-mv-8153063/",
    }
    row.update(changes)
    return row


# ---------------------------------------------------------------- регионы

@pytest.mark.parametrize("raw,expected", [
    ("3 4 11", [3, 4, 11]),
    ("5", [5]),
    ("*", []),
    ("", []),
    ("   ", []),
])
def test_regions_are_parsed_into_numbers(raw, expected):
    assert regions_of(_row(регионы_допуска=raw)) == expected


def test_the_asterisk_is_not_turned_into_a_region():
    """Звёздочку генератор не истолковывает – позиция просто не отбирается.

    Что означает «*», не выяснено (записано в `.meta.json` выгрузки), поэтому
    ни в номера регионов, ни в «допущено везде» она не превращается.
    """
    assert regions_of(_row(регионы_допуска="*")) == []
    assert not is_selected(_row(регионы_допуска="*"))


# ------------------------------------------------------------------- отбор

def test_excluded_categories_are_the_source_material_only():
    """Исключаются линии и родительские компоненты, и только они.

    Это исходный материал селекции, а не товарные позиции. Записи с пустой
    категорией остаются: реестр не заполняет категорию сортам, и по всей
    пшенице она пуста у всех записей.
    """
    assert EXCLUDED_CATEGORIES == frozenset({"линия", "родительский компонент"})


@pytest.mark.parametrize("category", ["линия", "Линия", "родительский компонент"])
def test_source_material_is_not_selected(category):
    assert not is_selected(_row(категория=category))


@pytest.mark.parametrize("category", [
    "простой гибрид", "трехлинейный гибрид", "сложный гибрид",
    "гибрид первого поколения", "сортолинейный гибрид", "",
])
def test_commercial_positions_are_selected(category):
    assert is_selected(_row(категория=category))


def test_a_position_without_a_maturity_group_is_not_selected():
    """Без группы спелости запись бесполезна: ради неё таблица и нужна."""
    assert not is_selected(_row(группа_спелости=""))


def test_a_position_without_numeric_regions_is_not_selected():
    assert not is_selected(_row(регионы_допуска=""))


def test_the_report_counts_every_reason_separately():
    rows = [
        _row(название="A"),
        _row(название="B", категория="линия"),
        _row(название="C", категория="родительский компонент"),
        _row(название="D", группа_спелости=""),
        _row(название="E", регионы_допуска="*"),
        _row(название="F", категория=""),
    ]
    report = selection_report(rows)
    assert report["всего"] == 6
    assert report["исключены_линии_и_компоненты"] == 2
    assert report["без_группы_спелости"] == 1
    assert report["без_регионов_номерами"] == 1
    assert report["отобрано"] == 2


# ------------------------------------------------------------- запись

def test_entry_carries_the_registry_values_and_an_empty_group():
    entry = entry_from_row(_row())
    assert entry["registry_maturity"] == "очень ранний"
    assert entry["maturity_group"] is None
    assert entry["regions"] == [3, 4, 11]
    assert entry["year"] == 2021
    assert entry["code"] == "8153063"


def test_the_generator_never_fills_the_maturity_group():
    """Словарь «слово реестра -> ключ справочника» – часть владельца.

    Генератор не имеет права его угадывать: в реестре нет ни одной цифры
    суммы температур, только слово.
    """
    for word in ("очень ранний", "средний (среднеспелый)", "поздний ( позднеспелый)"):
        assert entry_from_row(_row(группа_спелости=word))["maturity_group"] is None


def test_a_year_that_is_not_a_number_becomes_null_not_zero():
    assert entry_from_row(_row(год_включения=""))["year"] is None
    assert entry_from_row(_row(год_включения="не указан"))["year"] is None


# ------------------------------------------------------------------ таблица

def test_built_table_satisfies_the_contract():
    table = build_table(
        [_row(), _row(название="КСС 5145", код="8058072")],
        crop="Кукуруза", source="Госреестр т.1", exported="2026-09-23")
    assert validate_cultivars(table, "cultivars/corn.yaml") == table
    assert set(table["cultivars"]) == {"КУБАНСКИЙ 102 МВ", "КСС 5145"}


def test_the_table_header_names_the_crop_source_and_export_date():
    table = build_table([_row()], crop="Кукуруза", source="Госреестр т.1",
                         exported="2026-09-23")
    assert table["crop"] == "Кукуруза"
    assert table["source"] == "Госреестр т.1"
    assert table["exported"] == "2026-09-23"


def test_entries_are_sorted_so_the_committed_file_has_a_stable_diff():
    table = build_table(
        [_row(название="Я"), _row(название="А"), _row(название="К")],
        crop="x", source="y", exported="2026-09-23")
    assert list(table["cultivars"]) == ["А", "К", "Я"]


def test_names_that_collide_after_normalisation_stop_the_generator():
    """Две записи, неразличимые для поиска, – остановка, а не тихая потеря.

    Сегодня таких в выгрузке нет ни одной на 3048 позициях, но выгрузка
    следующего года может их принести.
    """
    with pytest.raises(SystemExit) as exc:
        build_table([_row(название="АЛМАЗ"), _row(название="Алмаз", код="1")],
                     crop="x", source="y", exported="2026-09-23")
    assert "алмаз" in str(exc.value).lower()


def test_the_built_table_round_trips_through_yaml():
    """Имена с пробелами и цифрами не ломают YAML.

    «23 М» – настоящее имя позиции; ключ, начинающийся с цифры, и ключ с
    пробелом должны читаться обратно тем же.
    """
    table = build_table([_row(название="23 М"), _row(название="0997 МС", код="2")],
                         crop="x", source="y", exported="2026-09-23")
    text = yaml.safe_dump(table, allow_unicode=True, sort_keys=False)
    assert yaml.safe_load(text) == table
