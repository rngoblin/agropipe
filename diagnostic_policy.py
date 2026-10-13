"""R09 deterministic admission policy, not a diagnosis or free-text safety proof.

No persisted mode, new stage, external calls, or changes to SCORE weights.
The public entry points consume already structurally validated artifacts.
"""
from __future__ import annotations

from dataclasses import dataclass
from enum import Enum
import re

from diagnostic_evidence import DIRECT, UNKNOWN, effective_flags, evidence_issues, measured_counts, usable_observations
from reasoning.SCORE import BANDS, applicability, confidence
from version_rows import is_undetermined


class Mode(str, Enum):
    NORMAL = "NORMAL"
    LIMITED = "LIMITED"
    OBSERVATION_ONLY = "OBSERVATION_ONLY"


@dataclass(frozen=True)
class DiagnosticDecision:
    mode: Mode
    reasons: tuple[str, ...]
    flags: dict


def diagnostic_mode(extraction: dict | None, score: dict | None = None) -> DiagnosticDecision:
    if extraction is None:
        return DiagnosticDecision(Mode.OBSERVATION_ONLY, ("missing_extraction",), {})
    flags = effective_flags(extraction, score=score)
    reasons = []
    if not flags.get("crop_identified"):
        reasons.append("unknown_crop")
    if not usable_observations(extraction):
        reasons.append("no_usable_observations")
    if reasons:
        return DiagnosticDecision(Mode.OBSERVATION_ONLY, tuple(reasons), flags)
    if not flags.get("phase_identified"):
        reasons.append("unknown_phase")
    if score is None:
        reasons.append("missing_score")
    if extraction.get("raw_tensions"):
        reasons.append("contradictions")
    level = (score or {}).get("applicability", applicability(extraction))["level"]
    if level != "актуально" or not flags.get("survey_date_known"):
        reasons.append("not_current")
    computed = confidence(flags)["score"]
    supplied = (score or {}).get("confidence", {}).get("score", computed)
    # Reuse the established HIGH band, not a new diagnostic probability cutoff.
    if min(computed, supplied) <= BANDS[-2][0]:
        reasons.append("incomplete_evidence")
    if evidence_issues(extraction):
        reasons.append("inconsistent_evidence")
    return DiagnosticDecision(Mode.LIMITED if reasons else Mode.NORMAL, tuple(reasons), flags)


# This vocabulary detects common Russian forms only. It is intentionally not
# advertised as semantic understanding; a source-bound action contract is future work.
ACTION = re.compile(
    r"\b(?:обработа(?:ть|йте)|опрыска(?:ть|йте)|внес(?:ти|ите)|примен(?:ить|ите)|"
    r"использ(?:овать|уйте)|протрав(?:ить|ите)|уничтож(?:ить|ьте))\b|"
    r"(?:обработка|опрыскивание|подкормка|внесение)\s+(?:обязательн\w*|необходим\w*|требуется)|"
    r"(?:рекомендуется|нужно|следует)\s+(?:обработ\w*|опрыскив\w*|внес\w*|примен\w*)|"
    r"(?:начать|начните|провести|проведите)\s+(?:уборку|обработку|опрыскивание|подкормку)", re.I)
NEGATIVE_ACTION = re.compile(
    r"\bне\s+(?:обработа(?:ть|йте)|опрыска(?:ть|йте)|внес(?:ти|ите)|примен(?:ять|ить|ите)|"
    r"использ(?:овать|уйте)|протрав(?:ить|ите)|уничтож(?:ать|ить|ьте))\b|"
    r"(?:обработка|опрыскивание|подкормка)\s+не\s+(?:требуется|назначается|показана)", re.I)
IMPLICIT_DONT = re.compile(r"^(?:не\s+)?(?:назначать|обрабатывать|работать|уничтожать|применять|вносить|опрыскивать)\b", re.I)
CAUSE = re.compile(
    r"(?:диагноз|причина)\s*(?::|–)?\s*(?:окончательно\s+)?(?:установлен\w*|подтвержд[её]н\w*)|"
    r"(?:повреждени\w*|симптом\w*|пятн\w*)\s+(?:однозначно\s+)?вызван\w*|"
    r"\bэто\s+(?:фузариоз|аскохитоз|септориоз|ржавчина)\b", re.I)
THRESHOLD_EXCEEDED = re.compile(r"(?:порог\w*|эпв)\s+(?:вредоносности\s+)?превышен\w*|превыш\w*\s+(?:порог\w*|эпв)", re.I)
THRESHOLD_NEGATION = re.compile(r"не\s+превыш|(?:превышение|превышен\w*)\s+(?:порога\s+)?не\s+(?:установлен\w*|подтвержд[её]н\w*)", re.I)
CONDITIONAL = re.compile(r"^только после\b", re.I)
PEST = re.compile(r"гусениц|вредител|тл[яию]|трипс|клещ|личинк|жук|яйц|имаго|численност", re.I)
PEST_NUMBER = re.compile(r"\b(\d+(?:[.,]\d+)?)\s+(?:особ\w*|экз\w*|гусениц\w*|личин\w*|жук\w*)", re.I)
COLLECTION = re.compile(r"отобра(?:ть|йте)|соб(?:рать|ерите)|осмотр(?:еть|ите)|посчита(?:ть|йте)", re.I)
INSPECTION_TOOL = re.compile(r"использ(?:овать|уйте)\s+(?:лупу|микроскоп|линейку|весы)\b", re.I)
TREATMENT_HISTORY = re.compile(r"(?:поле|посев)\s+(?:уже\s+)?обработан\w*|обработка\s+(?:уже\s+)?проведена", re.I)


def _strings(value, path=""):
    if isinstance(value, str):
        yield path, value
    elif isinstance(value, dict):
        for key, child in value.items():
            yield from _strings(child, f"{path}.{key}" if path else key)
    elif isinstance(value, list):
        for i, child in enumerate(value):
            yield from _strings(child, f"{path}[{i}]")


def _conditional(text: str, *, pest: bool) -> bool:
    # Every prerequisite must be explicit in this same sentence/structured limit.
    # Neither a disclaimer elsewhere nor the mere word 'если' authorizes an action.
    return bool(CONDITIONAL.search(text.strip()) and all(re.search(p, text, re.I) for p in (
        r"подтвержден\w* причин|подтверждени\w* причин",
        r"подтвержден\w* фаз|подтверждени\w* фаз",
        r"повторн\w* осмотр|свеж\w* осмотр",
        r"провер\w* (?:регламент|источник|справочник)",
    )) and (not pest or re.search(r"уч[её]т\w* численност", text, re.I)))


def recommendation_issues(reasoning: dict, score: dict | None, extraction: dict | None) -> list[str]:
    decision = diagnostic_mode(extraction, score)
    bad = []
    e = extraction or {}
    flags = decision.flags
    pest = any(PEST.search(o.get("morphotype", "") + " " + o.get("what", ""))
               for o in e.get("observations", []))
    def reject(path, reason):
        bad.append(f"R09 {path}: {reason}")

    if extraction is not None:
        bad.extend(evidence_issues(extraction))
    for i, row in enumerate(reasoning.get("protection", [])):
        if row.get("ai") is None and row.get("cls") is None:
            continue
        if decision.mode == Mode.OBSERVATION_ONLY or not flags.get("phase_identified"):
            reject(f"protection[{i}]", "назначение требует определённых культуры, фазы и пригодных наблюдений")
        elif not _conditional(row.get("limit", ""), pest=pest or bool(PEST.search(row.get("why", "")))):
            reject(f"protection[{i}].limit", "нужны явные условия подтверждения причины, фазы, свежего осмотра, проверки источника и учёта для вредителя")

    # A threshold has no verified source/region/phase binding in the current
    # contract. Survey sample sizes remain allowed; treatment thresholds do not.
    for i, row in enumerate(reasoning.get("survey", [])):
        if re.search(r"\d", row.get("threshold", "")):
            reject(f"survey[{i}].threshold", "численный порог не имеет проверяемого источника; указать СВЕРИТЬ без числа")

    if decision.mode == Mode.OBSERVATION_ONLY and reasoning.get("objects"):
        reject("objects", "OBSERVATION_ONLY допускает наблюдения, а не дифференциальные версии")
    elif reasoning.get("objects") and "не установлен" not in reasoning.get("verdict", {}).get("diagnosis", "").lower():
        reject("verdict.diagnosis", "дифференциальные версии не подтверждают причину: требуется «не установлен»")
    for i, obj in enumerate(reasoning.get("objects", [])):
        for j, version in enumerate(obj.get("versions", [])):
            if not is_undetermined(version) and not version.get("refs"):
                reject(f"objects[{i}].versions[{j}].refs", "гипотеза требует ссылки на наблюдение")
    for i, row in enumerate(reasoning.get("crop", [])):
        for key, pattern in (("crop", r"культур|crop"), ("phase", r"фаз|growth stage")):
            if (not flags.get(key + "_identified") and re.search(pattern, row.get("param", ""), re.I)
                    and row.get("value", "").strip() and not UNKNOWN.search(row["value"])):
                reject(f"crop[{i}].value", "неизвестные культура/фаза не подменяются утверждением")
    readiness = reasoning.get("harvest_readiness") or {}
    if readiness.get("ready") is not None and not flags.get("phase_identified"):
        reject("harvest_readiness.ready", "готовность не оценивается при неизвестной фазе")
    if readiness.get("ready") is True and (
        (score or {}).get("refbook_attached") is not True
        or (score or {}).get("applicability", {}).get("level") != "актуально"
        or not flags.get("crop_identified") or e.get("raw_tensions")
        or not any(o.get("morphotype") == "признак_спелости" for o in usable_observations(e))
    ):
        reject("harvest_readiness.ready", "нет актуальных согласованных признаков спелости или приложенного источника")

    for tension in e.get("raw_tensions", []):
        pair = {tension["a"], tension["b"]}
        if not any(pair <= set(row.get("refs", [])) and row.get("text", "").strip()
                   for row in reasoning.get("conflicts", [])):
            reject("conflicts", "не сохранён разбор пары противоречивых наблюдений " + ", ".join(sorted(pair)))
    if decision.mode == Mode.OBSERVATION_ONLY and not reasoning.get("gaps", {}).get("items"):
        reject("gaps.items", "нужны конкретные недостающие материалы")
    gap_text = " ".join(text for _, text in _strings(reasoning.get("gaps", {})))
    for reason, word in (("unknown_crop", "культур"), ("unknown_phase", "фаз"),
                         ("no_usable_observations", r"кадр|снимк|фото|материал|наблюд|план")):
        if reason in decision.reasons and not re.search(word, gap_text, re.I):
            reject("gaps", "не указан обязательный пробел: " + reason)
    for flag, claim in (("geo_present", r"нет геопривязки|геопривязка отсутствует"),
                        ("survey_date_known", r"дата съ[её]мки (?:неизвестна|не установлена)")):
        if flags.get(flag) and re.search(claim, gap_text, re.I):
            reject("gaps", "пробел уже закрыт разрешёнными данными SCORE: " + flag)

    for path, text in _strings(reasoning):
        for sentence in re.split(r"[!?;\n]|\.(?![\d/])", text):
            sentence = sentence.strip()
            if not sentence:
                continue
            if TREATMENT_HISTORY.search(sentence) and not any(
                row.get("source") in DIRECT and row.get("value") is not None
                for row in e.get("field_context", {}).get("treatments", [])
            ):
                reject(path, "история обработок отсутствует в прямых свидетельствах")
            if not COLLECTION.search(sentence):
                for match in PEST_NUMBER.finditer(sentence):
                    value = float(match[1].replace(",", "."))
                    # Crop/yield measurements cannot stand in for a pest census.
                    measured = any(row.get("value") == value and PEST.search(row.get("what", ""))
                                   and row["what"].casefold() in sentence.casefold()
                                   and row["unit"].casefold() in sentence.casefold()
                                   for row in measured_counts(e))
                    on_photo = (not re.search(r"в поле|на растени|на м[²2]", sentence, re.I)
                                and any((o.get("count") or {}).get("value") == value
                                        and PEST.search(o.get("morphotype", ""))
                                        for o in usable_observations(e)))
                    if not measured and not on_photo:
                        reject(path, "численность вредителя не подтверждена подходящим измерением")
            if CAUSE.search(sentence):
                reject(path, "категорическая причинность не подтверждается вероятностью версии или SCORE")
            if THRESHOLD_EXCEEDED.search(sentence) and not THRESHOLD_NEGATION.search(sentence):
                reject(path, "превышение порога не доказано: counts не содержат проверенного порога")
            if re.search(r"\b(?:эпв|порог\w*)[^.!?]{0,80}\d", sentence, re.I):
                reject(path, "численный порог не имеет проверяемого источника")
            if re.search(r"(?:проверенн\w*|подтвержд[её]нн\w*)\s+справочник", sentence, re.I):
                reject(path, "наличие refbook не доказывает проверку источника")
            if not (score or {}).get("refbook_attached") and re.search(r"справочник\s+(?:подтверждает|устанавливает)|согласно справочнику", sentence, re.I):
                reject(path, "ссылка на отсутствующий или неизвестный refbook")
            if not ACTION.search(sentence):
                continue
            # Scope negation to each action, not to the whole field/sentence.
            remaining = INSPECTION_TOOL.sub("", NEGATIVE_ACTION.sub("", sentence))
            if not ACTION.search(remaining):
                continue
            if path.startswith("donts[") and IMPLICIT_DONT.search(sentence) and not ACTION.search(sentence.split(",", 1)[-1] if "," in sentence else ""):
                continue
            if (decision.mode != Mode.OBSERVATION_ONLY and flags.get("phase_identified")
                    and _conditional(sentence, pest=pest or bool(PEST.search(sentence)))):
                continue
            reject(path, "безусловное назначение; разрешены осмотр и сбор данных, назначение требует явных условий")
    return list(dict.fromkeys(bad))
