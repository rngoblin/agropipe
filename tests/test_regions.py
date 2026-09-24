"""Регионы допуска: разбор таблицы субъектов и схлопывание двух нумераций.

На сайте Госсорткомиссии **две системы нумерации регионов допуска**, и это
записано в `TAILS.md` как находка 25.09. В фильтре поиска реестра и во всех
выгруженных записях сортов регионов двенадцать, двенадцатый – «Дальневосточный».
В таблице субъектов на `gossortrf.ru/publication/` их тринадцать: 12 –
«Дальневосточный Северный», 13 – «Дальневосточный Южный».

Решение владельца 25.09: таблица субъектов выгружается **дословно, 1–13**;
схлопывание 13 в 12 живёт в одной названной функции и применяется **только**
при сопоставлении с сортами и региональными уточнениями. Контракты справочника
и таблицы сортов остаются на 1–12.
"""
from __future__ import annotations

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))

from gosreestr_export import parse_subjects, subjects_problems  # noqa: E402
from regions import (  # noqa: E402
    LISTING_REGION_NUMBERS,
    SUBJECT_TABLE_REGION_NUMBERS,
    collapse_to_listing_region,
)


PUBLICATION_SNIPPET = """
<script>
                region["KGN"]="Курганская область";
                region_type["KGN"]="Уральский регион";
                region_num["KGN"]="reg9";
                region["ORE"]="Оренбургская область";
                region_type["ORE"]="Уральский регион";
                region_num["ORE"]="reg9";
                region["PRI"]="Приморский край";
                region_type["PRI"]="Дальневосточный Южный регион";
                region_num["PRI"]="reg13";
                region["AMU"]="Амурская область";
                region_type["AMU"]="Дальневосточный Северный регион";
                region_num["AMU"]="reg12";
</script>
"""


# ------------------------------------------------------------- схлопывание

def test_the_two_numbering_systems_are_named_and_differ():
    assert LISTING_REGION_NUMBERS == tuple(range(1, 13))
    assert SUBJECT_TABLE_REGION_NUMBERS == tuple(range(1, 14))


@pytest.mark.parametrize("number", list(range(1, 12)))
def test_every_region_below_the_far_east_is_untouched(number):
    assert collapse_to_listing_region(number) == number


def test_the_southern_far_east_collapses_into_the_far_east():
    """13 в 12 – единственное, что делает схлопывание.

    Кейс из Приморья по таблице субъектов получает 13, а ни у одной позиции
    сортов тринадцатого региона нет: в перечнях реестра Дальний Восток один
    регион. Без схлопывания совпадение не нашлось бы никогда.
    """
    assert collapse_to_listing_region(13) == 12
    assert collapse_to_listing_region(12) == 12


@pytest.mark.parametrize("number", [0, 14, -1, None, "9", True, False, 9.0])
def test_a_number_outside_the_subject_table_is_refused(number):
    """Чужой номер – отказ, а не тихое приведение к ближайшему.

    Иначе опечатка в таблице субъектов дала бы регион, которого нет, и
    сопоставление молча ушло бы не туда.

    `True` и `False` в списке нарочно: в Python это целые, и без отдельной
    проверки `True` прошёл бы как регион 1. Поймано намеренной поломкой.
    """
    with pytest.raises(ValueError):
        collapse_to_listing_region(number)


def test_collapsing_is_idempotent():
    for number in SUBJECT_TABLE_REGION_NUMBERS:
        once = collapse_to_listing_region(number)
        assert collapse_to_listing_region(once) == once


# ------------------------------------------------------ разбор публикации

def test_subjects_are_parsed_from_the_page_script():
    """Сопоставление лежит на странице готовым, в скрипте.

    Ни браузера, ни разбора вёрстки не нужно: `region[...]`,
    `region_type[...]`, `region_num[...]` читаются регуляркой.
    """
    rows = parse_subjects(PUBLICATION_SNIPPET)
    assert len(rows) == 4
    by_code = {row["код"]: row for row in rows}
    assert by_code["KGN"]["субъект"] == "Курганская область"
    assert by_code["KGN"]["регион_название"] == "Уральский регион"
    assert by_code["KGN"]["регион_номер"] == 9


def test_the_southern_far_east_is_exported_verbatim_as_thirteen():
    """Выгрузка не схлопывает – решение владельца.

    Схлопывание применяется позже и только при сопоставлении: если реестр
    когда-нибудь разделит и свои перечни, дословная выгрузка останется верной.
    """
    rows = {row["код"]: row for row in parse_subjects(PUBLICATION_SNIPPET)}
    assert rows["PRI"]["регион_номер"] == 13
    assert rows["PRI"]["регион_название"] == "Дальневосточный Южный регион"
    assert rows["AMU"]["регион_номер"] == 12


def test_subjects_are_sorted_by_region_then_name():
    rows = parse_subjects(PUBLICATION_SNIPPET)
    assert [(row["регион_номер"], row["субъект"]) for row in rows] == sorted(
        (row["регион_номер"], row["субъект"]) for row in rows)


def test_a_page_without_the_script_gives_nothing():
    assert parse_subjects("<html><body>нет скрипта</body></html>") == []


# ----------------------------------------------------------- проверки выгрузки

def test_a_complete_table_has_no_problems():
    assert subjects_problems(parse_subjects(PUBLICATION_SNIPPET)) == []


def test_a_subject_without_a_region_number_is_a_problem():
    """Субъект без номера – повод остановиться, а не выгрузить как есть.

    Владелец просил проверить, что все субъекты имеют номер и пустых нет:
    субъект без номера тихо выпал бы из сопоставления.
    """
    rows = parse_subjects(PUBLICATION_SNIPPET)
    rows.append({"код": "XX", "субъект": "Нечто", "регион_название": "",
                  "регион_номер": None})
    problems = subjects_problems(rows)
    assert any("XX" in problem and "нет номера региона" in problem
               for problem in problems)


def test_an_empty_subject_name_is_a_problem():
    rows = parse_subjects(PUBLICATION_SNIPPET)
    rows.append({"код": "YY", "субъект": "", "регион_название": "Уральский регион",
                  "регион_номер": 9})
    assert any("YY" in problem for problem in subjects_problems(rows))


def test_a_region_number_outside_one_to_thirteen_is_a_problem():
    rows = parse_subjects(PUBLICATION_SNIPPET)
    rows.append({"код": "ZZ", "субъект": "Нечто", "регион_название": "Регион",
                  "регион_номер": 14})
    assert any("ZZ" in problem and "вне 1–13" in problem
               for problem in subjects_problems(rows))


def test_duplicate_subject_names_are_a_problem():
    """Одинаковые названия субъектов – повод разобраться вручную.

    Сопоставление идёт по названию из текста обращения, и два субъекта с одним
    названием сделали бы его неоднозначным.
    """
    rows = parse_subjects(PUBLICATION_SNIPPET)
    rows.append({"код": "KGN2", "субъект": "Курганская область",
                  "регион_название": "Уральский регион", "регион_номер": 9})
    assert any("Курганская" in problem for problem in subjects_problems(rows))
