#!/usr/bin/env python3
"""Выгрузка Госреестра селекционных достижений (том 1, сорта растений) в CSV.

Источник: https://gossortrf.ru/registry/gosudarstvennyy-reestr-selektsionnykh-
dostizheniy-dopushchennykh-k-ispolzovaniyu-tom-1-sorta-rasteni/

Зачем: исходные данные для справочников культур (`refbook/<культура>.yaml`,
раздел `cultivars`). Сегодня `cultivars` пуст в обоих файлах, и группа спелости
конкретного гибрида не берётся ниоткуда – вегетация остаётся протоколом даже
при полной погоде (`TASK_crop_expansion.md`, раздел 3). Госреестр даёт эту
связку «название -> группа спелости» из первоисточника.

**Скрипт ничего не записывает в репозиторий.** Выгрузка идёт в каталог вне
репозитория (по умолчанию `~/agropipe-refbook-sources/gosreestr/`): это сырой
внешний источник, он версионируется отдельно от кода, как и `cases/`.

Как устроен поиск, проверено разведкой 23.09.2026:

* обычный GET, ответ HTML, ни AJAX, ни JSON API;
* культура – `arrFilter_pf[CULTURE_NAME]`, **полным названием культуры**, не
  подстрокой: регистр и «ё» не важны («кукуруза» = «Кукуруза», «Пшеница
  твёрдая яровая» = «Пшеница твердая яровая»), но усечённое «Кукуруз» не
  находит ничего, и «Пшеница» тоже – в реестре нет культуры «Пшеница», есть
  «Пшеница мягкая озимая», «Пшеница мягкая яровая», «Пшеница твердая яровая»
  и так далее, каждая отдельной культурой. Проверено запросами 23.09.2026;
* категория – `arrFilter_pf[CHARACT_1][]`, числовой id;
* срок созревания (группа спелости) – `arrFilter_pf[CHARACT_4][]`, числовой id;
* регион допуска – `arrFilter_pf[REGIONS][]`, номер региона 1–12;
* обязательный `set_filter=Y`, пагинация `PAGEN_1`;
* счётчик найденного – строка `Найдено: N`.

Значения фильтров (какие бывают категории и группы спелости) скрипт **читает
из самой формы** при каждом запуске, а не держит списком в коде: иначе через
год они разойдутся с реестром молча.

Группа спелости берётся **из строки списка**, а не обходом карточек и не
перебором фильтра по группам: список отдаёт её в колонке «Срок созревания
(гр. спелости)». Это дешевле обоих вариантов – один проход по страницам
культуры.

Оригинатора в списке нет, он только на карточке. Поэтому `--with-originator`
заходит на карточку каждой записи и по умолчанию выключен: для кукурузы это
2406 дополнительных запросов против 115 без него.

Регионы допуска пишутся дословно, как их отдал реестр: номера через пробел
либо `*`. Звёздочку скрипт не переводит в «нет регионов» сам – у родительских
линий она стоит вместо допуска, и толковать её должен человек, а не выгрузка.

Примеры:

    # пробный прогон: одна культура, одна группа спелости, на экран
    scripts/gosreestr_export.py --crop Кукуруза --maturity среднеранний \\
        --max-pages 1 --dry-run

    # полная выгрузка по нескольким культурам
    scripts/gosreestr_export.py --crop Кукуруза --crop Подсолнечник

    # с оригинатором (заметно дольше: запрос на каждую запись)
    scripts/gosreestr_export.py --crop Пшеница --with-originator
"""
from __future__ import annotations

import argparse
import csv
import html
import json
import re
import sys
import time
from dataclasses import dataclass, field
from datetime import date, datetime, timezone
from pathlib import Path
from urllib.parse import urljoin

import httpx

BASE = "https://gossortrf.ru"
REGISTRY_PATH = ("/registry/gosudarstvennyy-reestr-selektsionnykh-dostizheniy-"
                 "dopushchennykh-k-ispolzovaniyu-tom-1-sorta-rasteni/")
REGISTRY_URL = BASE + REGISTRY_PATH

USER_AGENT = ("agropipe-refbook-export/1.0 "
              "(agronomy reference data collection; contact: operator)")

DEFAULT_OUT_DIR = Path.home() / "agropipe-refbook-sources" / "gosreestr"

# имена параметров фильтра – единственное, что зашито, потому что это адресация,
# а не данные; их значения читаются из формы (см. fetch_filter_options)
PARAM_CULTURE = "arrFilter_pf[CULTURE_NAME]"
PARAM_CATEGORY = "arrFilter_pf[CHARACT_1][]"
PARAM_MATURITY = "arrFilter_pf[CHARACT_4][]"
PARAM_REGION = "arrFilter_pf[REGIONS][]"
PARAM_SET_FILTER = "set_filter"
PARAM_PAGE = "PAGEN_1"

CSV_COLUMNS = [
    "название",
    "культура",
    "категория",
    "группа_спелости",
    "регионы_допуска",
    "оригинатор",
    "год_включения",
    "код",
    "адрес_карточки",
]


# --------------------------------------------------------------------- разбор

_ROW_RE = re.compile(r'<li id="bx_\d+_\d+">(.*?)</li>', re.S)
_FOUND_RE = re.compile(r"Найдено:\s*(\d+)")
_HREF_RE = re.compile(r'href="([^"]+)"')
_CELL_RE = {
    "culture": re.compile(r'results-table-cell__culture">(.*?)</span>', re.S),
    "code": re.compile(r'results-table-cell__code">([^<]*)<'),
    "name": re.compile(r'results-table-cell__name">([^<]*)<'),
    "year": re.compile(r'results-table-cell__year">([^<]*)<'),
}
_REGION_RE = re.compile(r'results-table-region">([^<]*)<')
_TAG_RE = re.compile(r"<[^>]+>")


def _clean(raw: str | None) -> str:
    """Снять теги, развернуть сущности, свести пробелы."""
    if raw is None:
        return ""
    return re.sub(r"\s+", " ", html.unescape(_TAG_RE.sub(" ", raw))).strip()


def _popup_value(row_html: str, slot: int) -> str:
    """Значение характеристики N из всплывающей подписи строки.

    Слоты фиксированы разметкой списка: 1 – категория, 2 – направление
    использования, 3 – период потребления, 4 – срок созревания (группа
    спелости), 5 – тип растения, 6 – условия выращивания, 7 – форма.
    """
    match = re.search(
        rf'params__value_{slot}">.*?popup__value_{slot}">([^<]*)<',
        row_html, re.S,
    )
    return _clean(match.group(1)) if match else ""


def parse_found_count(page_html: str) -> int | None:
    """Число записей по фильтру из строки «Найдено: N», иначе None."""
    match = _FOUND_RE.search(page_html)
    return int(match.group(1)) if match else None


def parse_rows(page_html: str, base_url: str = REGISTRY_URL) -> list[dict[str, str]]:
    """Записи одной страницы списка.

    Возвращает поля, которые список действительно отдаёт. Оригинатора среди
    них нет – он только на карточке.
    """
    rows = []
    for row_html in _ROW_RE.findall(page_html):
        href = _HREF_RE.search(row_html)
        culture_raw = _CELL_RE["culture"].search(row_html)
        culture_text = _clean(culture_raw.group(1) if culture_raw else "")
        regions = [_clean(value) for value in _REGION_RE.findall(row_html)]
        rows.append({
            "название": _clean(_CELL_RE["name"].search(row_html).group(1))
                        if _CELL_RE["name"].search(row_html) else "",
            "культура": culture_text,
            "категория": _popup_value(row_html, 1),
            "группа_спелости": _popup_value(row_html, 4),
            "регионы_допуска": " ".join(token for token in regions if token),
            "оригинатор": "",
            "год_включения": _clean(_CELL_RE["year"].search(row_html).group(1))
                              if _CELL_RE["year"].search(row_html) else "",
            "код": _clean(_CELL_RE["code"].search(row_html).group(1))
                    if _CELL_RE["code"].search(row_html) else "",
            "адрес_карточки": urljoin(base_url, href.group(1)) if href else "",
        })
    return rows


SUBJECTS_URL = BASE + "/publication/"

SUBJECTS_COLUMNS = ["код", "субъект", "регион_название", "регион_номер"]

_SUBJECT_NAME_RE = re.compile(r'region\["([A-Z0-9_]+)"\]\s*=\s*"([^"]*)"')
_SUBJECT_TYPE_RE = re.compile(r'region_type\["([A-Z0-9_]+)"\]\s*=\s*"([^"]*)"')
_SUBJECT_NUM_RE = re.compile(r'region_num\["([A-Z0-9_]+)"\]\s*=\s*"reg(\d+)"')


def parse_subjects(page_html: str) -> list[dict]:
    """Сопоставление «субъект РФ -> регион допуска» со страницы публикаций.

    Лежит на странице готовым, в скрипте: `region[КОД]`, `region_type[КОД]`,
    `region_num[КОД]`. Ни браузера, ни разбора вёрстки не нужно.

    Номера отдаются **дословно, 1–13**: в таблице субъектов Дальний Восток
    разделён на Северный (12) и Южный (13), а в перечнях сортов это один
    регион 12. Схлопывание – не здесь, а в `regions.collapse_to_listing_region`
    (решение владельца 25.09, `TAILS.md`).
    """
    names = dict(_SUBJECT_NAME_RE.findall(page_html))
    types = dict(_SUBJECT_TYPE_RE.findall(page_html))
    numbers = dict(_SUBJECT_NUM_RE.findall(page_html))
    rows = [
        {
            "код": code,
            "субъект": _clean(name),
            "регион_название": _clean(types.get(code, "")),
            "регион_номер": int(numbers[code]) if code in numbers else None,
        }
        for code, name in names.items()
    ]
    return sorted(rows, key=lambda row: (row["регион_номер"] or 0, row["субъект"]))


def subjects_problems(rows: list[dict]) -> list[str]:
    """Что не так с выгрузкой субъектов. Пустой список – выгрузка пригодна.

    Проверяется то, из-за чего субъект тихо выпал бы из сопоставления: нет
    номера, пустое название, номер вне 1–13, одинаковые названия у двух
    субъектов (сопоставление идёт по названию из текста обращения).
    """
    problems = []
    seen: dict[str, str] = {}
    for row in rows:
        code = row.get("код") or "<без кода>"
        if not (row.get("субъект") or "").strip():
            problems.append(f"{code}: пустое название субъекта")
            continue
        if row.get("регион_номер") is None:
            problems.append(f"{code} «{row['субъект']}»: нет номера региона")
        elif row["регион_номер"] not in range(1, 14):
            problems.append(
                f"{code} «{row['субъект']}»: номер региона {row['регион_номер']} вне 1–13")
        key = row["субъект"].casefold()
        if key in seen:
            problems.append(
                f"название субъекта повторяется: «{row['субъект']}» "
                f"у кодов {seen[key]} и {code}")
        seen[key] = code
    return problems


def parse_filter_options(page_html: str, param_name: str) -> dict[str, str]:
    """Отображение «человеческое название -> id» для одного списка формы.

    Читается из формы, а не задаётся в коде: реестр правит свои словари, и
    зашитый список разошёлся бы с ним молча.
    """
    pattern = re.compile(
        rf'<select[^>]*name="{re.escape(param_name)}"(.*?)</select>', re.S)
    block = pattern.search(page_html)
    if not block:
        return {}
    options = {}
    for value, text in re.findall(r'<option[^>]*value="([^"]*)"[^>]*>(.*?)</option>',
                                   block.group(1), re.S):
        label = _clean(text)
        if value and label:
            options[label] = value
    return options


def parse_card_originator(card_html: str) -> str:
    """Оригинатор с карточки записи.

    На карточке это подпись «Оригинатор(ы)» и следующий за ней текст.
    """
    plain = [line.strip() for line in _TAG_RE.sub("\n", card_html).splitlines()
             if line.strip()]
    for index, line in enumerate(plain):
        if line.startswith("Оригинатор"):
            for candidate in plain[index + 1:index + 4]:
                cleaned = _clean(candidate)
                if cleaned and not cleaned.startswith(("Патент", "Номер", "Дата")):
                    return cleaned
            return ""
    return ""


# ------------------------------------------------------------------- загрузка

@dataclass
class Fetcher:
    """GET с паузой и повтором. Пауза – перед каждым запросом, включая первый."""

    pause: float = 1.5
    retries: int = 4
    timeout: float = 30.0
    verbose: bool = True
    requests_made: int = 0
    _client: httpx.Client | None = field(default=None, repr=False)

    def __enter__(self) -> "Fetcher":
        self._client = httpx.Client(
            headers={"User-Agent": USER_AGENT, "Accept-Language": "ru,en;q=0.5"},
            timeout=self.timeout,
            follow_redirects=True,
        )
        return self

    def __exit__(self, *exc_info) -> None:
        if self._client is not None:
            self._client.close()

    def get(self, url: str, params: list[tuple[str, str]] | None = None) -> str:
        assert self._client is not None, "Fetcher используется вне контекста"
        last_error: Exception | None = None
        for attempt in range(1, self.retries + 1):
            time.sleep(self.pause if attempt == 1 else self.pause * attempt)
            try:
                response = self._client.get(url, params=params)
                self.requests_made += 1
                if response.status_code >= 500:
                    raise httpx.HTTPStatusError(
                        f"HTTP {response.status_code}",
                        request=response.request, response=response)
                response.raise_for_status()
                return response.text
            except (httpx.HTTPError, httpx.StreamError) as error:
                last_error = error
                if self.verbose:
                    print(f"    попытка {attempt}/{self.retries} не удалась: {error}",
                          file=sys.stderr)
        raise RuntimeError(f"не удалось получить {url}: {last_error}")


def fetch_filter_options(fetcher: Fetcher) -> dict[str, dict[str, str]]:
    page = fetcher.get(REGISTRY_URL)
    return {
        "категория": parse_filter_options(page, PARAM_CATEGORY),
        "группа_спелости": parse_filter_options(page, PARAM_MATURITY),
        "регион": parse_filter_options(page, PARAM_REGION),
    }


def resolve_option(options: dict[str, str], wanted: str, what: str) -> str:
    """Название или готовый id -> id. Название сверяется без регистра."""
    if wanted in options.values():
        return wanted
    lowered = {label.lower(): value for label, value in options.items()}
    if wanted.lower() in lowered:
        return lowered[wanted.lower()]
    partial = [label for label in options if wanted.lower() in label.lower()]
    if len(partial) == 1:
        return options[partial[0]]
    raise SystemExit(
        f"{what} «{wanted}» не найдено в форме реестра.\n"
        f"Доступные значения: " + ", ".join(sorted(options)) or "(список пуст)")


def crop_query(crop: str, category_id: str | None, maturity_id: str | None,
                region_id: str | None, page: int | None) -> list[tuple[str, str]]:
    params = [(PARAM_CULTURE, crop), (PARAM_SET_FILTER, "Y")]
    if category_id:
        params.append((PARAM_CATEGORY, category_id))
    if maturity_id:
        params.append((PARAM_MATURITY, maturity_id))
    if region_id:
        params.append((PARAM_REGION, region_id))
    if page and page > 1:
        params.append((PARAM_PAGE, str(page)))
    return params


def collect_crop(
    fetcher: Fetcher,
    crop: str,
    *,
    category_id: str | None = None,
    maturity_id: str | None = None,
    region_id: str | None = None,
    max_pages: int | None = None,
) -> tuple[list[dict[str, str]], int | None, int]:
    """Все страницы одной культуры. Возвращает (записи, найдено, страниц).

    Остановка: пустая страница, либо страница, повторяющая предыдущую по
    кодам записей (Bitrix на PAGEN за последней страницей отдаёт последнюю
    снова, и наивный цикл не кончился бы никогда), либо собрано не меньше,
    чем обещал счётчик, либо исчерпан `--max-pages`.
    """
    collected: list[dict[str, str]] = []
    seen_codes: set[str] = set()
    found: int | None = None
    page = 1
    previous_signature: tuple[str, ...] | None = None

    while True:
        page_html = fetcher.get(
            REGISTRY_URL,
            crop_query(crop, category_id, maturity_id, region_id, page),
        )
        if found is None:
            found = parse_found_count(page_html)
        rows = parse_rows(page_html)
        signature = tuple(row["код"] for row in rows)

        if not rows:
            break
        if signature == previous_signature:
            break
        previous_signature = signature

        new_rows = [row for row in rows if row["код"] not in seen_codes]
        for row in new_rows:
            seen_codes.add(row["код"])
        collected.extend(new_rows)

        if fetcher.verbose:
            print(f"    страница {page}: строк {len(rows)}, новых {len(new_rows)}, "
                  f"всего {len(collected)}"
                  + (f" из {found}" if found else ""), file=sys.stderr)

        if found is not None and len(collected) >= found:
            break
        if max_pages is not None and page >= max_pages:
            break
        page += 1

    return collected, found, page


def fill_originators(fetcher: Fetcher, rows: list[dict[str, str]]) -> int:
    filled = 0
    for index, row in enumerate(rows, start=1):
        if not row["адрес_карточки"]:
            continue
        card = fetcher.get(row["адрес_карточки"])
        row["оригинатор"] = parse_card_originator(card)
        if row["оригинатор"]:
            filled += 1
        if fetcher.verbose and index % 25 == 0:
            print(f"    карточек пройдено {index}/{len(rows)}", file=sys.stderr)
    return filled


# ----------------------------------------------------------------------- вывод

def crop_slug(crop: str) -> str:
    slug = re.sub(r"\s+", "-", crop.strip().lower())
    return re.sub(r"[^\w-]", "", slug, flags=re.UNICODE) or "kultura"


def prepare_out_dir(path: Path) -> None:
    """Каталог выгрузки – 0700, как `~/agropipe-runs`.

    Это сырой внешний источник рядом с рабочими данными, и лежать он должен
    с теми же правами, что остальное непубличное.
    """
    path.mkdir(parents=True, exist_ok=True)
    path.chmod(0o700)


def write_csv(rows: list[dict[str, str]], path: Path) -> None:
    prepare_out_dir(path.parent)
    with path.open("w", encoding="utf-8", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=CSV_COLUMNS)
        writer.writeheader()
        for row in rows:
            writer.writerow({column: row.get(column, "") for column in CSV_COLUMNS})


def write_meta(path: Path, payload: dict) -> None:
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n",
                     encoding="utf-8")


# ------------------------------------------------------------------------- CLI

def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Выгрузка Госреестра сортов в CSV, по списку культур.",
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument("--subjects", action="store_true",
                        help="выгрузить сопоставление «субъект РФ -> регион допуска» "
                             "и выйти; номера дословно, 1–13")
    parser.add_argument("--crop", action="append", metavar="КУЛЬТУРА",
                        help="культура, можно повторять; полное название культуры "
                             "как в реестре, не подстрока (регистр и «ё» не важны)")
    parser.add_argument("--maturity", metavar="ГРУППА",
                        help="фильтр по сроку созревания (название из формы либо id)")
    parser.add_argument("--category", metavar="КАТЕГОРИЯ",
                        help="фильтр по категории (название из формы либо id)")
    parser.add_argument("--region", metavar="РЕГИОН",
                        help="фильтр по региону допуска (название из формы либо номер)")
    parser.add_argument("--max-pages", type=int, metavar="N",
                        help="не больше N страниц на культуру (для пробного прогона)")
    parser.add_argument("--with-originator", action="store_true",
                        help="заходить на карточку каждой записи за оригинатором "
                             "(запрос на запись, заметно дольше)")
    parser.add_argument("--pause", type=float, default=1.5, metavar="СЕК",
                        help="пауза перед каждым запросом, по умолчанию 1.5")
    parser.add_argument("--retries", type=int, default=4, metavar="N",
                        help="попыток на запрос, по умолчанию 4")
    parser.add_argument("--out-dir", type=Path, default=DEFAULT_OUT_DIR,
                        help=f"каталог выгрузки, по умолчанию {DEFAULT_OUT_DIR}")
    parser.add_argument("--dry-run", action="store_true",
                        help="ничего не писать на диск, показать первые 10 строк")
    parser.add_argument("--show", type=int, default=10, metavar="N",
                        help="сколько строк показать на экране, по умолчанию 10")
    parser.add_argument("--list-options", action="store_true",
                        help="показать значения фильтров из формы и выйти")
    return parser


def export_subjects(fetcher: "Fetcher", out_dir: Path, today: str,
                     *, dry_run: bool, show: int) -> int:
    """Сопоставление субъектов отдельным файлом с датой. Возврат – код выхода."""
    print(f"читаю таблицу субъектов: {SUBJECTS_URL}", file=sys.stderr)
    rows = parse_subjects(fetcher.get(SUBJECTS_URL))
    problems = subjects_problems(rows)

    by_region: dict[int | None, int] = {}
    for row in rows:
        by_region[row["регион_номер"]] = by_region.get(row["регион_номер"], 0) + 1
    print(f"\nсубъектов: {len(rows)}, регионов: {len(by_region)}")
    for number in sorted(by_region, key=lambda value: (value is None, value)):
        name = next((row["регион_название"] for row in rows
                      if row["регион_номер"] == number), "")
        print(f"   {str(number):>4}  {by_region[number]:>3} субъектов  {name}")
    for row in rows[:show]:
        print(f"      {row['код']:>5}  {row['субъект'][:40]:42} "
              f"регион {row['регион_номер']}")

    if problems:
        print("\nВЫГРУЗКА НЕПРИГОДНА:", file=sys.stderr)
        for problem in problems:
            print(f"   {problem}", file=sys.stderr)
        return 1
    print("\nпроверки пройдены: у каждого субъекта есть номер, пустых нет, "
          "названия не повторяются")

    if not dry_run:
        prepare_out_dir(out_dir)
        path = out_dir / f"gosreestr_subjects_{today}.csv"
        with path.open("w", encoding="utf-8", newline="") as handle:
            writer = csv.DictWriter(handle, fieldnames=SUBJECTS_COLUMNS)
            writer.writeheader()
            writer.writerows(rows)
        write_meta(path.with_suffix(".meta.json"), {
            "источник": SUBJECTS_URL,
            "снято": datetime.now(timezone.utc).isoformat(),
            "субъектов": len(rows),
            "регионов": len(by_region),
            "колонки": SUBJECTS_COLUMNS,
            "примечание_нумерация": (
                "Номера дословно из таблицы субъектов, 1–13. В перечнях сортов "
                "и в фильтре поиска регионов двенадцать, и двенадцатый – "
                "«Дальневосточный»; здесь 12 – «Дальневосточный Северный», "
                "13 – «Дальневосточный Южный». Схлопывание 13 в 12 делает "
                "regions.collapse_to_listing_region и только при сопоставлении "
                "с сортами и региональными уточнениями (TAILS.md, 25.09)."
            ),
        })
        print(f"записано: {path}", file=sys.stderr)
    return 0


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    today = date.today().isoformat()

    if args.subjects:
        with Fetcher(pause=args.pause, retries=args.retries) as fetcher:
            return export_subjects(fetcher, args.out_dir, today,
                                    dry_run=args.dry_run, show=args.show)
    if not args.crop:
        build_parser().error("нужен --crop либо --subjects")

    with Fetcher(pause=args.pause, retries=args.retries) as fetcher:
        print("читаю значения фильтров из формы реестра", file=sys.stderr)
        options = fetch_filter_options(fetcher)

        if args.list_options:
            for name, values in options.items():
                print(f"\n=== {name} ({len(values)})")
                for label, value in sorted(values.items()):
                    print(f"    {value:>5}  {label}")
            return 0

        category_id = (resolve_option(options["категория"], args.category, "категория")
                       if args.category else None)
        maturity_id = (resolve_option(options["группа_спелости"], args.maturity,
                                       "группа спелости") if args.maturity else None)
        region_id = (resolve_option(options["регион"], args.region, "регион")
                     if args.region else None)

        summary = []
        for crop in args.crop:
            print(f"\nкультура: {crop}", file=sys.stderr)
            rows, found, pages = collect_crop(
                fetcher, crop,
                category_id=category_id,
                maturity_id=maturity_id,
                region_id=region_id,
                max_pages=args.max_pages,
            )
            originators_filled = 0
            if args.with_originator and rows:
                print(f"    оригинаторы: {len(rows)} карточек", file=sys.stderr)
                originators_filled = fill_originators(fetcher, rows)

            record = {
                "культура_запрос": crop,
                "найдено_по_счётчику": found,
                "собрано": len(rows),
                "страниц": pages,
                "оригинаторов_заполнено": originators_filled,
                "csv": None,
            }

            if args.show and rows:
                print(f"\n  первые {min(args.show, len(rows))} строк:")
                for row in rows[:args.show]:
                    print("   ", " | ".join(
                        f"{column}={row[column]!r}" for column in
                        ("название", "культура", "категория", "группа_спелости",
                         "регионы_допуска", "год_включения", "код")))

            if not args.dry_run:
                filters = "_".join(part for part in (
                    crop_slug(crop),
                    crop_slug(args.category) if args.category else "",
                    crop_slug(args.maturity) if args.maturity else "",
                    crop_slug(args.region) if args.region else "",
                ) if part)
                csv_path = args.out_dir / f"gosreestr_{filters}_{today}.csv"
                write_csv(rows, csv_path)
                write_meta(csv_path.with_suffix(".meta.json"), {
                    "источник": REGISTRY_URL,
                    "снято": datetime.now(timezone.utc).isoformat(),
                    "культура_запрос": crop,
                    "фильтры": {
                        "категория": args.category,
                        "категория_id": category_id,
                        "группа_спелости": args.maturity,
                        "группа_спелости_id": maturity_id,
                        "регион": args.region,
                        "регион_id": region_id,
                        "max_pages": args.max_pages,
                    },
                    "найдено_по_счётчику": found,
                    "собрано": len(rows),
                    "страниц": pages,
                    "оригинатор_с_карточек": bool(args.with_originator),
                    "оригинаторов_заполнено": originators_filled,
                    "колонки": CSV_COLUMNS,
                    "примечание_регионы": (
                        "Значения дословно из реестра. Встречается «*» вместо "
                        "номеров регионов – чаще всего у родительских линий. "
                        "ЗНАЧЕНИЕ «*» НЕ ВЫЯСНЕНО: скрипт его не истолковывает "
                        "и не заменяет пустотой. Что оно означает – отсутствие "
                        "допуска, допуск во всех регионах или что-то третье – "
                        "нужно установить по первоисточнику, до этого строки со "
                        "звёздочкой нельзя считать ни тем, ни другим."
                    ),
                })
                record["csv"] = str(csv_path)
                print(f"\n  записано: {csv_path}", file=sys.stderr)

            summary.append(record)

        print(f"\n=== итог, запросов сделано {fetcher.requests_made}", file=sys.stderr)
        for record in summary:
            line = (f"  {record['культура_запрос']}: собрано {record['собрано']}"
                    f" из {record['найдено_по_счётчику']}, страниц {record['страниц']}")
            if record["csv"]:
                line += f", файл {Path(record['csv']).name}"
            print(line, file=sys.stderr)

        incomplete = [record for record in summary
                      if record["найдено_по_счётчику"] is not None
                      and record["собрано"] < record["найдено_по_счётчику"]
                      and args.max_pages is None]
        if incomplete:
            print("\n  ВНИМАНИЕ: собрано меньше, чем обещал счётчик – выгрузка "
                  "неполная, повторить", file=sys.stderr)
            return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
