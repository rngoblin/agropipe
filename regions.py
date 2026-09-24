#!/usr/bin/env python3
"""Регионы допуска: две нумерации сайта и схлопывание одной в другую.

На сайте Госсорткомиссии **две системы нумерации регионов допуска**, и они не
совпадают (находка 25.09, записана в `TAILS.md`):

* **в перечнях сортов** и в фильтре поиска реестра регионов двенадцать,
  двенадцатый – «Дальневосточный». Именно эти номера стоят в таблицах сортов
  (`cultivars/<слаг>.yaml`) и будут стоять в региональных уточнениях
  справочника;
* **в таблице субъектов** (`gossortrf.ru/publication/`) их тринадцать: 12 –
  «Дальневосточный Северный», 13 – «Дальневосточный Южный».

Кейс из Приморья по таблице субъектов получает 13, а ни у одной позиции сортов
тринадцатого региона нет. Поэтому решение владельца 25.09: выгрузка субъектов
идёт **дословно, 1–13**, а схлопывание 13 в 12 живёт здесь, в одной названной
функции, и применяется **только** при сопоставлении с сортами и уточнениями.

Почему не схлопывать при выгрузке: если реестр когда-нибудь разделит и свои
перечни, дословная выгрузка останется верной, а схлопывание отменится правкой
одной функции. Почему не расширять контракты до 13: номер стал бы законным, но
тихо не совпадал бы ни с чем.
"""
from __future__ import annotations

# номера, которыми пользуются перечни сортов и региональные уточнения
LISTING_REGION_NUMBERS = tuple(range(1, 13))

# номера, которыми пользуется таблица субъектов
SUBJECT_TABLE_REGION_NUMBERS = tuple(range(1, 14))

# единственное расхождение двух нумераций
SOUTHERN_FAR_EAST = 13
FAR_EAST = 12


def collapse_to_listing_region(number: object) -> int:
    """Номер таблицы субъектов -> номер перечней сортов.

    Меняет только 13 на 12. Номер вне 1–13 – отказ, а не приведение к
    ближайшему: опечатка в таблице субъектов иначе дала бы регион, которого
    нет, и сопоставление молча ушло бы не туда.
    """
    if not isinstance(number, int) or isinstance(number, bool):
        raise ValueError(f"номер региона должен быть целым, получено {number!r}")
    if number not in SUBJECT_TABLE_REGION_NUMBERS:
        raise ValueError(
            f"номер региона {number} вне таблицы субъектов "
            f"({SUBJECT_TABLE_REGION_NUMBERS[0]}–{SUBJECT_TABLE_REGION_NUMBERS[-1]})"
        )
    return FAR_EAST if number == SOUTHERN_FAR_EAST else number


# --------------------------------------------------------- таблица субъектов

from dataclasses import dataclass, field  # noqa: E402
from pathlib import Path  # noqa: E402
import re  # noqa: E402

import yaml  # noqa: E402

from artifact_contracts import validate_subjects  # noqa: E402

SUBJECTS_PATH = Path(__file__).resolve().parent / "regions" / "subjects.yaml"

# Родовые слова названий субъектов. Снимаются, чтобы «Башкортостан» находился
# наравне с «Республика Башкортостан»: обе формы выводятся из названия
# механически, а не придумываются.
_TYPE_SUFFIXES = (
    " автономный округ", " автономная область", " народная республика",
    " область", " край", " республика",
)
_REPUBLIC_PREFIX = "республика "


def normalize_place(value: object) -> str:
    """Нижний регистр, «ё» в «е», сведённые пробелы. Латиницу не складывает."""
    return " ".join(str(value or "").lower().replace("ё", "е").split())


def subject_forms(subject: str) -> list[str]:
    """Полное название и его отличительная часть без родового слова."""
    full = normalize_place(subject)
    core = full
    if core.startswith(_REPUBLIC_PREFIX):
        core = core[len(_REPUBLIC_PREFIX):]
    for suffix in _TYPE_SUFFIXES:
        if core.endswith(suffix):
            core = core[: -len(suffix)]
            break
    core = core.strip()
    return [full] if core == full or not core else [full, core]


def load_subjects(path: Path | None = None) -> dict | None:
    """Таблица субъектов либо None, если файла нет.

    Нет файла – штатное состояние: регион кейса тогда не разрешается, действуют
    базовые значения справочника.
    """
    target = Path(path) if path is not None else SUBJECTS_PATH
    if not target.is_file():
        return None
    return validate_subjects(yaml.safe_load(target.read_text(encoding="utf-8")),
                              str(target))


@dataclass(frozen=True)
class RegionResolution:
    """Итог разрешения региона кейса.

    `candidates` – все субъекты, названные в тексте. Один – регион разрешён;
    ноль или несколько – не разрешён, действуют базовые значения, и выбирать
    первый нельзя: ложное уточнение хуже отсутствующего, потому что выглядит
    адресным (решение владельца 25.09, пункт 6).
    """

    text: str
    candidates: list[str] = field(default_factory=list)
    subject: str | None = None
    region: int | None = None
    listing_region: int | None = None

    @property
    def ambiguous(self) -> bool:
        return len(self.candidates) > 1


def resolve_region(text: object, table: dict | None) -> RegionResolution:
    """Субъект и номер региона из текста по таблице субъектов.

    Сопоставление по **границам слов**, а не подстрокой: в таблице «омская»
    лежит внутри «костромская» и «томская», и подстрочное совпадение сделало бы
    ясный кейс из Костромы неоднозначным. Из вложенных совпадений остаётся
    более длинное: «ямало-ненецкий» не превращается в двух кандидатов с
    «ненецким», потому что дефис сам является границей слова.
    """
    haystack = normalize_place(text)
    if not haystack or not table:
        return RegionResolution(text=str(text or ""))

    spans: list[tuple[int, int, str]] = []
    for subject in table.get("subjects") or {}:
        for form in subject_forms(subject):
            for match in re.finditer(rf"\b{re.escape(form)}\b", haystack):
                spans.append((match.start(), match.end(), subject))

    # убрать совпадения, целиком накрытые более длинным
    kept = [
        (start, end, subject) for start, end, subject in spans
        if not any(other_start <= start and end <= other_end
                    and (other_end - other_start) > (end - start)
                    for other_start, other_end, _ in spans)
    ]
    candidates = sorted({subject for _, _, subject in kept})
    if len(candidates) != 1:
        return RegionResolution(text=str(text or ""), candidates=candidates)

    subject = candidates[0]
    number = (table["subjects"][subject] or {}).get("region")
    return RegionResolution(
        text=str(text or ""),
        candidates=candidates,
        subject=subject,
        region=number,
        listing_region=collapse_to_listing_region(number) if number else None,
    )


def cross_check(intake_text: object, extraction_region: object,
                 table: dict | None) -> dict:
    """Сверка региона приёма с регионом извлечения.

    Расхождение фиксируется, а не решается молча: текст приёма печатает
    оператор, извлечение читает модель, и кто прав – из данных не следует.
    Регион остаётся тем, что разрешён из приёма.
    """
    intake = resolve_region(intake_text, table)
    model = resolve_region(extraction_region, table)
    if model.subject is None:
        agrees = None
    else:
        agrees = model.subject == intake.subject
    return {
        "intake_subject": intake.subject,
        "extraction_subject": model.subject,
        "agrees": agrees,
    }


def region_ambiguity_details(geo: dict) -> dict | None:
    """Подробности для события timeline либо None, если неоднозначности нет.

    Ни одного кандидата – это отсутствие данных, а не неоднозначность, и
    события не даёт.
    """
    candidates = list(geo.get("region_candidates") or [])
    if geo.get("region_number") is not None or len(candidates) < 2:
        return None
    return {"candidates": candidates, "count": len(candidates)}
