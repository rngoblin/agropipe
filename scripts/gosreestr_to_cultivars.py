#!/usr/bin/env python3
"""Таблица сортов из выгрузки Госреестра: CSV -> cultivars/<слаг>.yaml.

Вход – CSV, снятый `scripts/gosreestr_export.py` (лежит вне репозитория, в
`~/agropipe-refbook-sources/gosreestr/`). Выход – файл таблицы сортов, который
читает только код на стороне A: в пакет второго прохода он не попадает
(`cultivars.py`, решение владельца 24.09).

Отбор, решения владельца 24.09:

* **товарные позиции** – всё, кроме линий и родительских компонентов. Это
  единственное правило на все культуры: записи с пустой категорией включаются,
  потому что реестр не заполняет категорию сортам – по всей пшенице она пуста
  у всех записей, а у кукурузы и подсолнечника такие записи идут с настоящими
  регионами допуска и годами включения;
* **группа спелости заполнена** – без неё запись бесполезна, ради неё таблица
  и нужна;
* **регионы номерами** – звёздочку генератор не истолковывает: что она
  означает, не выяснено, и позиция с ней просто не отбирается;
* **по регионам не фильтруем** – регион остаётся колонкой, отфильтровать можно
  при чтении.

`maturity_group` остаётся пустым **всегда**. Словарь «слово реестра -> ключ
справочника» заполняет владелец: в реестре нет ни одной цифры суммы
температур, только слово, и сводить слова с числами – агрономия, не код.

Примеры:

    # одна культура, посмотреть отбор, ничего не писать
    scripts/gosreestr_to_cultivars.py \\
        --csv ~/agropipe-refbook-sources/gosreestr/gosreestr_кукуруза_2026-09-23.csv \\
        --dry-run

    # все выгрузки каталога в cultivars/
    scripts/gosreestr_to_cultivars.py --export-dir ~/agropipe-refbook-sources/gosreestr
"""
from __future__ import annotations

import argparse
import csv
import json
import sys
from pathlib import Path

import yaml

REPO_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO_ROOT))

from artifact_contracts import ArtifactContractError, validate_cultivars  # noqa: E402
from crop_domain import cultivars_filename, normalize_cultivar_name  # noqa: E402

# Исходный материал селекции, а не товарные позиции. Пустая категория сюда не
# входит намеренно: реестр не заполняет категорию сортам.
EXCLUDED_CATEGORIES = frozenset({"линия", "родительский компонент"})

DEFAULT_SOURCE = ("Государственный реестр селекционных достижений, допущенных к "
                  "использованию, том 1 «Сорта растений», gossortrf.ru")


def regions_of(row: dict) -> list[int]:
    """Номера регионов допуска. Звёздочка и пустое значение дают пустой список."""
    raw = (row.get("регионы_допуска") or "").strip()
    if not raw or raw == "*":
        return []
    return [int(token) for token in raw.split() if token.isdigit()]


def is_selected(row: dict) -> bool:
    if (row.get("категория") or "").strip().lower() in EXCLUDED_CATEGORIES:
        return False
    if not (row.get("группа_спелости") or "").strip():
        return False
    return bool(regions_of(row))


def selection_report(rows: list[dict]) -> dict:
    """Сколько отпало и по какой причине. Причины считаются по порядку отбора."""
    report = {
        "всего": len(rows),
        "исключены_линии_и_компоненты": 0,
        "без_группы_спелости": 0,
        "без_регионов_номерами": 0,
        "отобрано": 0,
    }
    for row in rows:
        if (row.get("категория") or "").strip().lower() in EXCLUDED_CATEGORIES:
            report["исключены_линии_и_компоненты"] += 1
        elif not (row.get("группа_спелости") or "").strip():
            report["без_группы_спелости"] += 1
        elif not regions_of(row):
            report["без_регионов_номерами"] += 1
        else:
            report["отобрано"] += 1
    return report


def _int_or_none(value: object) -> int | None:
    text = str(value or "").strip()
    return int(text) if text.isdigit() else None


def entry_from_row(row: dict) -> dict:
    """Запись таблицы из строки выгрузки. `maturity_group` всегда пуст."""
    return {
        "registry_maturity": (row.get("группа_спелости") or "").strip(),
        "maturity_group": None,
        "regions": regions_of(row),
        "year": _int_or_none(row.get("год_включения")),
        "code": (row.get("код") or "").strip() or None,
    }


def build_table(rows: list[dict], *, crop: str, source: str, exported: str) -> dict:
    """Таблица из отобранных строк. Имена сортируются – файл коммитится."""
    entries: dict[str, dict] = {}
    seen: dict[str, str] = {}
    for row in sorted(rows, key=lambda item: (item.get("название") or "")):
        name = (row.get("название") or "").strip()
        if not name:
            continue
        key = normalize_cultivar_name(name)
        if key in seen:
            raise SystemExit(
                f"две записи неразличимы после нормализации: «{seen[key]}» и "
                f"«{name}» дают ключ «{key}». Выгрузка требует разбора вручную."
            )
        seen[key] = name
        entries[name] = entry_from_row(row)
    return {"crop": crop, "source": source, "exported": exported, "cultivars": entries}


def crop_of(rows: list[dict]) -> str:
    """Название культуры из колонки «Род и Вид», без пояснения в скобках.

    В выгрузке это «Пшеница мягкая озимая (Зерновые)»; в таблице нужна сама
    культура, потому что по ней идёт адресация файла.
    """
    values = {(row.get("культура") or "").split("(")[0].strip() for row in rows}
    values.discard("")
    if len(values) != 1:
        raise SystemExit(f"в выгрузке не одна культура, а {sorted(values)}")
    return values.pop()


def exported_of(csv_path: Path) -> str:
    """Дата выгрузки из .meta.json рядом с CSV, иначе из имени файла."""
    meta_path = csv_path.with_suffix(".meta.json")
    if meta_path.is_file():
        snapshot = json.loads(meta_path.read_text(encoding="utf-8")).get("снято", "")
        if snapshot[:10]:
            return snapshot[:10]
    stem = csv_path.stem
    tail = stem.rsplit("_", 1)[-1]
    if len(tail) == 10 and tail[4] == "-" and tail[7] == "-":
        return tail
    raise SystemExit(f"не удалось определить дату выгрузки для {csv_path.name}")


def read_rows(csv_path: Path) -> list[dict]:
    with csv_path.open(encoding="utf-8") as handle:
        return list(csv.DictReader(handle))


def convert(csv_path: Path, out_dir: Path, *, dry_run: bool, show: int) -> dict:
    rows = read_rows(csv_path)
    crop = crop_of(rows)
    report = selection_report(rows)
    selected = [row for row in rows if is_selected(row)]
    table = build_table(selected, crop=crop, source=DEFAULT_SOURCE,
                         exported=exported_of(csv_path))

    try:
        validate_cultivars(table, f"cultivars/{cultivars_filename(crop) or '?'}")
    except ArtifactContractError as error:
        raise SystemExit(f"собранная таблица не проходит контракт: {error}")

    filename = cultivars_filename(crop)
    if filename is None:
        raise SystemExit(
            f"культура «{crop}» не заведена в crop_domain.CROP_SLUGS – "
            f"добавьте слаг, иначе код не найдёт таблицу"
        )

    print(f"\n{csv_path.name}")
    print(f"   культура            : {crop}  -> cultivars/{filename}")
    for key, value in report.items():
        print(f"   {key:30}: {value}")
    maturity_words = sorted({entry["registry_maturity"]
                              for entry in table["cultivars"].values()})
    print(f"   слов реестра о спелости: {len(maturity_words)}")
    for word in maturity_words:
        count = sum(1 for entry in table["cultivars"].values()
                     if entry["registry_maturity"] == word)
        print(f"       {count:6}  {word}")

    for name in list(table["cultivars"])[:show]:
        entry = table["cultivars"][name]
        print(f"       {name[:30]:32} {entry['registry_maturity'][:24]:26} "
              f"рег={entry['regions']} год={entry['year']}")

    if not dry_run:
        out_dir.mkdir(parents=True, exist_ok=True)
        path = out_dir / filename
        header = (
            f"# Таблица сортов культуры «{crop}».\n"
            f"#\n"
            f"# Читает только код на стороне A: в пакет второго прохода этот файл\n"
            f"# не попадает (cultivars.py). Справочник refbook/<культура>.yaml, который\n"
            f"# уходит модели целиком, таблицы сортов не содержит.\n"
            f"#\n"
            f"# Собрано {Path(__file__).name} из выгрузки Госреестра, отбор: товарные\n"
            f"# позиции (без линий и родительских компонентов), группа спелости\n"
            f"# заполнена, регионы номерами. Позиций: {len(table['cultivars'])}.\n"
            f"#\n"
            f"# maturity_group пуст у всех записей: словарь «слово реестра -> ключ\n"
            f"# maturity_groups справочника» заполняет владелец. Пустое значение\n"
            f"# читается как «группа не определена», вегетация остаётся протоколом.\n"
        )
        path.write_text(
            header + yaml.safe_dump(table, allow_unicode=True, sort_keys=False,
                                     default_flow_style=False),
            encoding="utf-8")
        print(f"   записано            : {path}  ({path.stat().st_size} байт)")
    return report


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Таблица сортов из выгрузки Госреестра.",
        formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--csv", type=Path, action="append", metavar="ФАЙЛ",
                        help="CSV выгрузки, можно повторять")
    parser.add_argument("--export-dir", type=Path, metavar="КАТАЛОГ",
                        help="взять все gosreestr_*.csv из каталога")
    parser.add_argument("--out-dir", type=Path, default=REPO_ROOT / "cultivars",
                        help="куда положить таблицы, по умолчанию cultivars/")
    parser.add_argument("--dry-run", action="store_true",
                        help="ничего не писать, показать отбор")
    parser.add_argument("--show", type=int, default=5, metavar="N",
                        help="сколько записей показать, по умолчанию 5")
    args = parser.parse_args(argv)

    paths: list[Path] = list(args.csv or [])
    if args.export_dir:
        paths += sorted(p for p in args.export_dir.glob("gosreestr_*.csv"))
    if not paths:
        parser.error("нужен --csv либо --export-dir")

    reports = {}
    for path in paths:
        reports[path.name] = convert(path, args.out_dir, dry_run=args.dry_run,
                                      show=args.show)
    total = sum(report["отобрано"] for report in reports.values())
    print(f"\n=== итог: файлов {len(reports)}, отобрано позиций {total}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
