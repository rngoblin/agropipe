#!/usr/bin/env python3
"""Таблица субъектов из выгрузки Госсорткомиссии: CSV -> regions/subjects.yaml.

Вход – CSV, снятый `scripts/gosreestr_export.py --subjects` (лежит вне
репозитория). Выход – файл, который читает код на стороне A, разрешая регион
кейса из текста приёма. В пакет второго прохода он не попадает, как и таблица
сортов.

Номера переносятся **дословно, 1–13**. Схлопывание 13 в 12 делает
`regions.collapse_to_listing_region` и только при сопоставлении с сортами и
региональными уточнениями (решение владельца 25.09, `TAILS.md`).

Ни одно значение не пишется по памяти: и названия субъектов, и номера приходят
из выгрузки.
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

from artifact_contracts import ArtifactContractError, validate_subjects  # noqa: E402

DEFAULT_SOURCE = "https://gossortrf.ru/publication/"


def build_table(rows: list[dict], *, source: str, exported: str) -> dict:
    """Таблица из строк выгрузки. Субъекты сортируются – файл коммитится."""
    subjects: dict[str, dict] = {}
    for row in sorted(rows, key=lambda item: (item.get("субъект") or "")):
        name = (row.get("субъект") or "").strip()
        number = (row.get("регион_номер") or "").strip()
        if not name:
            raise SystemExit("в выгрузке есть строка без названия субъекта")
        if not number.isdigit():
            raise SystemExit(f"«{name}»: номер региона не число ({number!r})")
        if name in subjects:
            raise SystemExit(f"субъект «{name}» встречается в выгрузке дважды")
        subjects[name] = {
            "region": int(number),
            "region_name": (row.get("регион_название") or "").strip(),
        }
    return {"source": source, "exported": exported, "subjects": subjects}


def exported_of(csv_path: Path) -> str:
    meta_path = csv_path.with_suffix(".meta.json")
    if meta_path.is_file():
        snapshot = json.loads(meta_path.read_text(encoding="utf-8")).get("снято", "")
        if snapshot[:10]:
            return snapshot[:10]
    tail = csv_path.stem.rsplit("_", 1)[-1]
    if len(tail) == 10 and tail[4] == "-" and tail[7] == "-":
        return tail
    raise SystemExit(f"не удалось определить дату выгрузки для {csv_path.name}")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Таблица субъектов из выгрузки Госсорткомиссии.")
    parser.add_argument("--csv", type=Path, required=True, metavar="ФАЙЛ",
                        help="CSV, снятый gosreestr_export.py --subjects")
    parser.add_argument("--out", type=Path,
                        default=REPO_ROOT / "regions" / "subjects.yaml",
                        help="куда положить таблицу, по умолчанию regions/subjects.yaml")
    parser.add_argument("--dry-run", action="store_true",
                        help="ничего не писать, показать сводку")
    args = parser.parse_args(argv)

    with args.csv.open(encoding="utf-8") as handle:
        rows = list(csv.DictReader(handle))
    table = build_table(rows, source=DEFAULT_SOURCE, exported=exported_of(args.csv))

    try:
        validate_subjects(table, str(args.out))
    except ArtifactContractError as error:
        raise SystemExit(f"собранная таблица не проходит контракт: {error}")

    by_region: dict[int, int] = {}
    for entry in table["subjects"].values():
        by_region[entry["region"]] = by_region.get(entry["region"], 0) + 1
    print(f"субъектов: {len(table['subjects'])}, регионов: {len(by_region)}, "
          f"выгрузка {table['exported']}")
    for number in sorted(by_region):
        name = next(entry["region_name"] for entry in table["subjects"].values()
                     if entry["region"] == number)
        print(f"   {number:>3}  {by_region[number]:>3} субъектов  {name}")

    if not args.dry_run:
        args.out.parent.mkdir(parents=True, exist_ok=True)
        header = (
            "# Сопоставление «субъект РФ -> регион допуска».\n"
            "#\n"
            "# Читает только код на стороне A, разрешая регион кейса из текста приёма.\n"
            "# В пакет второго прохода не попадает, как и таблица сортов.\n"
            "#\n"
            f"# Собрано {Path(__file__).name} из выгрузки Госсорткомиссии, ничего по\n"
            "# памяти. Номера дословно с сайта, 1–13: в таблице субъектов Дальний\n"
            "# Восток разделён на Северный (12) и Южный (13), а в перечнях сортов это\n"
            "# один регион 12. Схлопывание делает regions.collapse_to_listing_region\n"
            "# и только при сопоставлении (TAILS.md, 25.09).\n"
        )
        args.out.write_text(
            header + yaml.safe_dump(table, allow_unicode=True, sort_keys=False,
                                     default_flow_style=False),
            encoding="utf-8")
        print(f"записано: {args.out} ({args.out.stat().st_size} байт)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
