#!/usr/bin/env python3
"""Таблица сортов: загрузка и поиск позиции по названию.

Таблица «название позиции -> группа спелости» лежит в `cultivars/<слаг>.yaml`,
по файлу на культуру, и **в пакет второго прохода не попадает**: справочник
`refbook/<культура>.yaml` предназначен модели и уходит на B целиком, а эта
таблица нужна только коду на стороне A (решение владельца 24.09,
`TASK_crop_expansion.md`). Разделение держится тем, что на файл таблицы никто
не ссылается в сборке пакета: `llm_execution/stages.py` добавляет ровно один
файл справочника по имени из `crop_domain.REFBOOK_FILES`.

Оговорка, записанная в `TAILS.md`: «не едет в пакет» не то же, что «нет на B».
Выкладка отдаёт Server B весь checkout, поэтому файл на диске B лежит.

Модуль делает две вещи и ничего больше: читает файл через структурный контракт
и ищет в нём позицию по нормализованному имени. Никакой агрономии здесь нет:
группы спелости и границы сумм температур живут в справочнике.
"""
from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

import yaml

from artifact_contracts import validate_cultivars
from crop_domain import cultivars_filename, normalize_cultivar_name

CULTIVARS_DIR = Path(__file__).resolve().parent / "cultivars"


def load_cultivars(crop_value: object) -> dict | None:
    """Таблица сортов культуры либо None, если её нет.

    "Нет таблицы" – штатное состояние: культура вне `CROP_SLUGS` или файла нет
    на диске. Группа спелости тогда не определяется, вегетация остаётся
    протоколом. А вот таблица, которая есть, но не проходит структурный
    контракт, – отказ на загрузке, по образцу `CROPCALC.load_refbook`.
    """
    filename = cultivars_filename(crop_value)
    if not filename:
        return None
    path = CULTIVARS_DIR / filename
    if not path.is_file():
        return None
    return validate_cultivars(yaml.safe_load(path.read_text(encoding="utf-8")), str(path))


@dataclass(frozen=True)
class CultivarLookup:
    """Итог поиска позиции по названию.

    `matches` – сколько записей таблицы дали это нормализованное имя. Ноль или
    больше одного означает «позиция не опознана»: угадывать нельзя, ложная
    группа спелости хуже отсутствующей. Число нужно и для события в timeline,
    чтобы на живых кейсах были числа, а не догадки.
    """

    searched: str
    normalized: str
    matches: int
    name: str | None = None
    entry: dict | None = None

    @property
    def found(self) -> bool:
        return self.matches == 1 and self.entry is not None


def lookup_cultivar(table: dict | None, cultivar_value: object) -> CultivarLookup:
    """Найти позицию в таблице по названию из извлечения.

    Совпадение только по нормализованному имени: регистр, «ё», кавычки и
    лишние пробелы не важны, ничего другого не складывается. Ни нечёткого
    сравнения, ни поиска по началу строки, ни отбрасывания цифр – это
    приписало бы одному гибриду группу спелости другого.
    """
    searched = str(cultivar_value or "")
    normalized = normalize_cultivar_name(searched)
    if not normalized or not table:
        return CultivarLookup(searched=searched, normalized=normalized, matches=0)

    hits = [(name, entry) for name, entry in (table.get("cultivars") or {}).items()
            if normalize_cultivar_name(name) == normalized]
    if len(hits) == 1:
        name, entry = hits[0]
        return CultivarLookup(searched=searched, normalized=normalized, matches=1,
                               name=name, entry=entry)
    return CultivarLookup(searched=searched, normalized=normalized, matches=len(hits))


def cultivar_miss_details(extraction: dict, table: dict | None) -> dict | None:
    """Подробности промаха для события timeline либо None, если промаха нет.

    Промах – это «позиция названа, но не опознана». Если гибрид в материалах не
    назван вовсе, событию сообщать не о чем: таблица тут ни при чём.

    `table_present` различает два случая, которые нельзя смешивать: таблицы для
    культуры нет вовсе (закрывается заведением файла) и таблица есть, а имени в
    ней нет (закрывается дописыванием позиции). По числам должно быть видно,
    что делать.
    """
    identification = extraction.get("identification", {}) or {}
    cultivar = (identification.get("cultivar") or {}).get("value")
    if not str(cultivar or "").strip():
        return None
    found = lookup_cultivar(table, cultivar)
    if found.found:
        return None
    return {
        "cultivar": found.searched,
        "crop": (identification.get("crop") or {}).get("value"),
        "matches": found.matches,
        "table_present": table is not None,
    }
