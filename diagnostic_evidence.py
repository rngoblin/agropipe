"""R09: ephemeral evidence reconciliation; never edits an input artifact."""
from __future__ import annotations

import re

from survey_timing import survey_timing_from_mapping

DIRECT = {"photo", "voice", "text"}
# R10-H5-E: происхождение свидетельства не смешивается. Фото – увидено в кадре,
# голос и текст – заявлено хозяйством, `inferred` не устанавливает ничего.
OBSERVED = {"photo"}
REPORTED = {"voice", "text"}
UNDERSIDE = re.compile(r"изнанк|(?:нижн\w*|обратн\w*|тыльн\w*)\s+сторон", re.I)
UNKNOWN = re.compile(r"не\s+(?:извест|определ|установ)|неизвест|unknown", re.I)
LAB_RESULT = r"(?:лаборатор\w* анализ|анализ)\s+(?:подтверд\w*|выявил\w*|показал\w*)|подтвержден\w* лаборатор"


def identified(extraction: dict, key: str) -> bool:
    fact = extraction.get("identification", {}).get(key, {})
    return bool(
        extraction.get("evidence_flags", {}).get(f"{key}_identified")
        and isinstance(fact.get("value"), str) and fact["value"].strip()
        and not UNKNOWN.search(fact["value"])
        and fact.get("source") in DIRECT and fact.get("confidence", 0) > 0
        and fact.get("basis", "").strip()
    )


def measured_counts(extraction: dict) -> list[dict]:
    return [row for row in extraction.get("counts", [])
            if row.get("source") in DIRECT and row.get("what", "").strip()
            and row.get("value") is not None and (row.get("unit") or "").strip()]


def usable_observations(extraction: dict) -> list[dict]:
    frames = extraction.get("frames", [])
    return [o for o in extraction.get("observations", [])
            if o.get("confidence", 0) > 0 and o.get("what", "").strip()
            and o.get("appearance", "").strip() and o.get("source") in DIRECT
            and (o["source"] != "photo" or any(
                f.get("usable") and f.get("slot") in o.get("frames", [])
                and o.get("id") in f.get("contains", []) for f in frames))]


def polarity(observation: dict) -> dict:
    """Полярность наблюдения или пустое отображение, если она не оценивалась."""
    return observation.get("polarity") or {}


def locus_classes(extraction: dict) -> list[list[str]]:
    """R10-H5-E: классы эквивалентности наблюдений по `same_locus_as`.

    Тождество осмотренного объекта и признака заявляет первый проход, а код
    только замыкает заявление: отношение симметрично и транзитивно. Текст
    `location` для этого не читается – сопоставление по прозе было бы
    сопоставлением по ключевым словам. Висячая и собственная ссылка отсекаются
    на входе (CHECK_EXTRACTION), здесь они просто никого не объединяют.
    """
    parent: dict[str, str] = {}

    def find(node: str) -> str:
        while parent.setdefault(node, node) != node:
            node = parent[node]
        return node

    def union(left: str, right: str) -> None:
        a, b = find(left), find(right)
        if a != b:
            parent[b] = a

    observations = extraction.get("observations", [])
    ids = [o["id"] for o in observations if o.get("id")]
    for observation_id in ids:
        find(observation_id)
    for observation in observations:
        other = observation.get("same_locus_as")
        if other in parent and other != observation.get("id"):
            union(observation["id"], other)

    classes: dict[str, list[str]] = {}
    for observation_id in ids:
        classes.setdefault(find(observation_id), []).append(observation_id)
    return [members for members in classes.values()]


def contradicted_loci(extraction: dict, usable: list[dict] | None = None) -> list[str]:
    """R10-H5-E: наблюдения, чей локус прочитан и как отклонение, и как норма.

    Это настоящее противоречие – один объект и один признак. Сосуществование
    (отклонение на одном локусе, норма на другом) противоречием не является и
    сюда не попадает. Ни одна сторона не удаляется: функция только называет
    спорные записи, решение принимает потребитель.
    """
    if usable is None:
        usable = usable_observations(extraction)
    marked = {o["id"]: polarity(o).get("value") for o in usable if o.get("id")}
    contradicted: list[str] = []
    for members in locus_classes(extraction):
        inside = [member for member in members if member in marked]
        values = {marked[member] for member in inside}
        if "отклонение" in values and "норма" in values:
            contradicted.extend(inside)
    return list(dict.fromkeys(contradicted))


def resolved_flags(flags: dict, geo: dict | None = None) -> dict:
    result = dict(flags)
    if geo is not None:
        result["geo_present"] = geo.get("precision") in ("точная", "заявленная")
        result["survey_date_known"] = survey_timing_from_mapping(geo).date_survey is not None
    return result


def flags_from_score(flags: dict, score: dict | None) -> dict:
    """Reconstruct scored evidence for the gaps ladder, including partial credit."""
    result = dict(flags)
    for row in (score or {}).get("confidence", {}).get("rows", []):
        flag, got, weight = row.get("flag"), row["got"], row["weight"]
        if flag not in result:
            continue  # legacy rows without flag remain readable
        if flag == "angles_count":
            result[flag] = max(3, result.get(flag, 0)) if got == weight else 0
        elif flag in {"overview_for_distribution", "comment_present"}:
            result[flag] = "full" if got == weight else "partial" if got else "none"
        else:
            result[flag] = got == weight
    return result


def supporting_statement(extraction: dict, pattern: str) -> bool:
    return any(o.get("source") in DIRECT and o.get("confidence", 0) > 0
               and re.search(pattern, " ".join(o.get(k, "") for k in ("what", "appearance", "note")), re.I)
               for o in usable_observations(extraction))


def effective_flags(extraction: dict, *, geo: dict | None = None,
                    score: dict | None = None) -> dict:
    flags = dict(extraction.get("evidence_flags", {}))
    for key in ("crop", "phase"):
        flags[f"{key}_identified"] = identified(extraction, key)
    flags["counts_provided"] = bool(flags.get("counts_provided") and measured_counts(extraction))
    if flags.get("lab_confirmation") and not supporting_statement(extraction, LAB_RESULT):
        flags["lab_confirmation"] = False
    # Only geo/date are resolved downstream. A high persisted score cannot promote
    # missing crop/phase/count evidence into facts.
    scored = flags_from_score(flags, score)
    for key in ("geo_present", "survey_date_known"):
        flags[key] = scored.get(key, False)
    return resolved_flags(flags, geo)


def evidence_issues(extraction: dict) -> list[str]:
    bad = []
    flags = extraction.get("evidence_flags", {})
    for key in ("crop", "phase"):
        if flags.get(f"{key}_identified") and not identified(extraction, key):
            bad.append(f"R09 identification.{key}: флаг требует прямого основания; inferred/пустое значение недостаточно")
    if flags.get("counts_provided") and not measured_counts(extraction):
        bad.append("R09 counts_provided: нет измеренных counts с единицей и прямым источником")
    if flags.get("lab_confirmation") and not supporting_statement(extraction, LAB_RESULT):
        bad.append("R09 lab_confirmation: нет прямого наблюдения с результатом анализа")
    not_checked = extraction.get("not_checked", [])
    for absent in extraction.get("checked_absent", []):
        where = absent.get("what", "") + " " + absent.get("where", "")
        if UNDERSIDE.search(where) and (not flags.get("underside_examined") or any(
            UNDERSIDE.search(row["what"]) for row in not_checked
        )):
            bad.append("R09 checked_absent: обратная сторона не осмотрена")
        key = absent["what"].casefold().strip().rstrip(".")
        if any(key == row["what"].casefold().strip().rstrip(".") for row in not_checked):
            bad.append("R09 checked_absent: объект указан в not_checked")
    if flags.get("underside_examined") and any(UNDERSIDE.search(row["what"]) for row in not_checked):
        bad.append("R09 underside_examined противоречит not_checked")
    return bad
