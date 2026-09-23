"""Разбор страниц Госреестра: проверки на вставленной разметке, без сети.

Скрипт `scripts/gosreestr_export.py` тянет внешний сайт, поэтому проверяется
не он целиком, а его чистые функции разбора. Разметка в тестах – урезанная
копия настоящей страницы (снято 23.09.2026): структура и имена классов
подлинные, содержание сокращено до нескольких записей.

Данных выгрузки в репозитории нет и не будет: сюда попадает только столько
разметки, сколько нужно, чтобы зафиксировать форму ответа.
"""
from __future__ import annotations

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))

from gosreestr_export import (  # noqa: E402
    CSV_COLUMNS,
    crop_query,
    crop_slug,
    parse_card_originator,
    parse_filter_options,
    parse_found_count,
    parse_rows,
    resolve_option,
)


LIST_PAGE = """
<div class="registry__results">
  <span class="registry__results-found">Найдено: 995</span>
  <ul class="registry__results-table-list">
    <li id="bx_3218110189_177753">
      <a href="/registry/gosudarstvennyy-reestr-.../06-tsdkh-0766-kukuruza-7754937/"
         class="registry__results-table-link">
        <span class="registry__results-table-cell registry__results-table-cell__culture">
          Кукуруза                        <br/>(Зернокормовые)
        </span>
        <span class="registry__results-table-cell registry__results-table-cell__code">7754937</span>
        <span class="registry__results-table-cell registry__results-table-cell__name">06 ЦДХ 0766</span>
        <span class="registry__results-table-cell registry__results-table-cell__year">2023</span>
        <div class="registry__results-table-cell registry__results-table-cell__regions">
          <span class="registry__results-table-region">*</span>
        </div>
        <div class="registry__results-table-cell__params__value registry__results-table-cell__params__value_1">
          <span class="registry__results-table-mnemonik">ли</span>
          <span class="registry__results-table-popup registry__results-table-popup__value_1">линия</span>
        </div>
        <div class="registry__results-table-cell__params__value registry__results-table-cell__params__value_4">
          <span class="registry__results-table-mnemonik">4</span>
          <span class="registry__results-table-popup registry__results-table-popup__value_4">среднеранний</span>
        </div>
      </a>
    </li>
    <li id="bx_3218110189_177754">
      <a href="/registry/gosudarstvennyy-reestr-.../23-m-kukuruza-8558029/"
         class="registry__results-table-link">
        <span class="registry__results-table-cell registry__results-table-cell__culture">
          Кукуруза                        <br/>(Зернокормовые)
        </span>
        <span class="registry__results-table-cell registry__results-table-cell__code">8558029</span>
        <span class="registry__results-table-cell registry__results-table-cell__name">23 М</span>
        <span class="registry__results-table-cell registry__results-table-cell__year">2017</span>
        <div class="registry__results-table-cell registry__results-table-cell__regions">
          <span class="registry__results-table-region">5</span>
          <span class="registry__results-table-region">6</span>
        </div>
        <div class="registry__results-table-cell__params__value registry__results-table-cell__params__value_1">
          <span class="registry__results-table-popup registry__results-table-popup__value_1">простой гибрид</span>
        </div>
        <div class="registry__results-table-cell__params__value registry__results-table-cell__params__value_4">
          <span class="registry__results-table-popup registry__results-table-popup__value_4">среднеранний</span>
        </div>
      </a>
    </li>
  </ul>
</div>
"""

FORM_PAGE = """
<form id="filter_form" class="registry__filter-form" method="get">
  <input type="text" name="arrFilter_pf[CULTURE_NAME]" placeholder="Род, вид, культура"/>
  <select name="arrFilter_pf[CHARACT_1][]">
    <option value="">не выбрано</option>
    <option value="20">гибрид первого поколения</option>
    <option value="139">линия</option>
    <option value="33">простой гибрид</option>
  </select>
  <select name="arrFilter_pf[CHARACT_4][]">
    <option value="36">очень ранний</option>
    <option value="27">ранний (раннеспелый)</option>
    <option value="32">среднеранний</option>
    <option value="28">средний (среднеспелый)</option>
  </select>
  <select name="arrFilter_pf[REGIONS][]">
    <option value="5">ЦЧО (5) регион</option>
    <option value="9">Уральский (9) регион</option>
  </select>
  <input type="hidden" name="set_filter" value="Y"/>
</form>
"""

CARD_PAGE = """
<div class="card">
  <p>Категория: простой гибрид</p>
  <p>Срок созревания (гр. спелости): среднеранний</p>
  <p>Год включения в реестр допущенных</p><p>2017</p>
  <p>Регион(ы)</p><p>ЦЧО (5)</p>
  <p>Оригинатор(ы)</p>
  <p>MONSANTO TECHNOLOGY LLC (800 NORTH LINDBERGH BOULEVARD, ST.LOUIS 63167, MISSOURI, USA)</p>
  <p>Патент</p>
  <p>Номер заявки на охрану</p><p>72791</p>
</div>
"""


# ---------------------------------------------------------------- счётчик

def test_found_count_is_read_from_the_page():
    assert parse_found_count(LIST_PAGE) == 995


def test_missing_found_count_is_none_not_zero():
    """Нет счётчика – это «неизвестно», а не «ничего не найдено».

    На ноль скрипт останавливает обход, на None – продолжает до пустой
    страницы. Спутать их значило бы молча оборвать выгрузку.
    """
    assert parse_found_count("<div>пусто</div>") is None


# ------------------------------------------------------------------ строки

def test_rows_are_parsed_with_every_csv_column():
    rows = parse_rows(LIST_PAGE)
    assert len(rows) == 2
    for row in rows:
        assert set(row) == set(CSV_COLUMNS)


def test_row_fields_come_from_the_list_not_from_guesses():
    first, second = parse_rows(LIST_PAGE)

    assert first["название"] == "06 ЦДХ 0766"
    assert first["культура"] == "Кукуруза (Зернокормовые)"
    assert first["категория"] == "линия"
    assert first["группа_спелости"] == "среднеранний"
    assert first["год_включения"] == "2023"
    assert first["код"] == "7754937"
    assert first["адрес_карточки"].startswith("https://gossortrf.ru/registry/")
    assert first["адрес_карточки"].endswith("06-tsdkh-0766-kukuruza-7754937/")

    assert second["название"] == "23 М"
    assert second["категория"] == "простой гибрид"
    assert second["код"] == "8558029"


def test_regions_are_kept_verbatim_including_the_asterisk():
    """Звёздочку скрипт не истолковывает.

    У родительских линий реестр ставит `*` вместо номеров регионов. Что это
    значит – «нет допуска» или «все» – решает человек по первоисточнику, а не
    выгрузка: подмена звёздочки пустой строкой стёрла бы различие.
    """
    first, second = parse_rows(LIST_PAGE)
    assert first["регионы_допуска"] == "*"
    assert second["регионы_допуска"] == "5 6"


def test_originator_is_empty_in_list_rows():
    """Оригинатора в списке нет, и строка не притворяется, что он есть."""
    for row in parse_rows(LIST_PAGE):
        assert row["оригинатор"] == ""


def test_a_page_without_rows_gives_an_empty_list():
    assert parse_rows("<ul class='registry__results-table-list'></ul>") == []


# -------------------------------------------------------- значения фильтров

def test_filter_options_are_read_from_the_form():
    categories = parse_filter_options(FORM_PAGE, "arrFilter_pf[CHARACT_1][]")
    assert categories["линия"] == "139"
    assert categories["простой гибрид"] == "33"

    maturity = parse_filter_options(FORM_PAGE, "arrFilter_pf[CHARACT_4][]")
    assert maturity["среднеранний"] == "32"
    assert maturity["ранний (раннеспелый)"] == "27"


def test_the_placeholder_option_is_dropped_entirely():
    """Заглушка «не выбрано» с пустым значением в словарь не попадает.

    Иначе `--category "не выбрано"` дал бы пустой id, фильтр не применился бы,
    и выгрузка по категории оказалась бы выгрузкой по всей культуре.
    """
    categories = parse_filter_options(FORM_PAGE, "arrFilter_pf[CHARACT_1][]")
    assert "не выбрано" not in categories
    assert all(value for value in categories.values())


def test_unknown_select_gives_an_empty_mapping():
    assert parse_filter_options(FORM_PAGE, "arrFilter_pf[NOPE][]") == {}


@pytest.mark.parametrize("wanted,expected", [
    ("среднеранний", "32"),
    ("СРЕДНЕРАННИЙ", "32"),
    ("32", "32"),
    ("очень ранний", "36"),
])
def test_option_is_resolved_by_name_id_or_case_insensitive_name(wanted, expected):
    options = parse_filter_options(FORM_PAGE, "arrFilter_pf[CHARACT_4][]")
    assert resolve_option(options, wanted, "группа спелости") == expected


def test_a_unique_partial_name_resolves():
    options = parse_filter_options(FORM_PAGE, "arrFilter_pf[CHARACT_4][]")
    assert resolve_option(options, "среднеран", "группа спелости") == "32"


def test_an_unknown_option_stops_the_run_and_lists_what_exists():
    """Опечатка в названии группы – остановка с перечнем, а не пустая выгрузка.

    Незнакомое значение нельзя молча отбросить: фильтр просто не применился бы,
    и выгрузка по «среднеранним» оказалась бы выгрузкой по всей культуре.
    """
    options = parse_filter_options(FORM_PAGE, "arrFilter_pf[CHARACT_4][]")
    with pytest.raises(SystemExit) as exc:
        resolve_option(options, "среднеспелая", "группа спелости")
    assert "среднеранний" in str(exc.value)


def test_an_ambiguous_partial_name_stops_the_run():
    options = parse_filter_options(FORM_PAGE, "arrFilter_pf[CHARACT_4][]")
    with pytest.raises(SystemExit):
        resolve_option(options, "ранний", "группа спелости")


# ------------------------------------------------------------------ карточка

def test_originator_is_read_from_the_card():
    assert parse_card_originator(CARD_PAGE).startswith("MONSANTO TECHNOLOGY LLC")


def test_a_card_without_an_originator_gives_an_empty_string():
    assert parse_card_originator("<div><p>Категория: линия</p></div>") == ""


# --------------------------------------------------------------------- запрос

def test_query_carries_set_filter_and_only_the_given_filters():
    params = crop_query("Кукуруза", None, None, None, None)
    assert ("set_filter", "Y") in params
    assert ("arrFilter_pf[CULTURE_NAME]", "Кукуруза") in params
    assert len(params) == 2


def test_query_adds_each_filter_under_its_own_parameter():
    params = crop_query("Кукуруза", "33", "32", "5", 3)
    assert ("arrFilter_pf[CHARACT_1][]", "33") in params
    assert ("arrFilter_pf[CHARACT_4][]", "32") in params
    assert ("arrFilter_pf[REGIONS][]", "5") in params
    assert ("PAGEN_1", "3") in params


def test_the_first_page_carries_no_pagination_parameter():
    assert all(name != "PAGEN_1" for name, _ in crop_query("Кукуруза", None, None, None, 1))


def test_crop_slug_keeps_cyrillic_and_drops_punctuation():
    assert crop_slug("Кукуруза") == "кукуруза"
    assert crop_slug("Пшеница озимая") == "пшеница-озимая"
    assert crop_slug("Лён-долгунец") == "лён-долгунец"
