#!/usr/bin/env python3
"""Проверка выхода второго прохода.

    python check_reasoning.py reasoning.json score.json extraction.json cropcalc.json
"""
import json
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from crop_domain import refbook_review_state  # noqa: E402
from diagnostic_evidence import (  # noqa: E402
    contradicted_loci,
    polarity,
    usable_observations,
)
from knowledge_review import item_state, knowledge_set_for_crop  # noqa: E402
from plant_components import supports  # noqa: E402
from version_rows import GAP_MIN_PP, is_undetermined, lead_is_weak, real_gap, split_rows  # noqa: E402
from artifact_contracts import (  # noqa: E402
    ArtifactContractError,
    load_cropcalc,
    load_extraction,
    load_reasoning,
    load_score,
    validate_cropcalc,
    validate_extraction,
    validate_reasoning,
    validate_score,
)

HEDGE = ["вероятно", "маловероятно", "скорее всего", "предположительно",
         "по всей видимости"]
# Ищем по границе слова, а не подстрокой: «вероятности» и «предположительность»
# – не хеджи, а обычные слова. Поймано 2026-09-16 на разведке Anthropic: ответ
# по эталону reason-multiple-hypotheses держал слабую версию оборотом «версия
# удерживается при низкой вероятности» и был отвергнут, хотя веса численные.
HEDGE_PATTERNS = tuple(
    (word, re.compile(rf"\b{re.escape(word)}\b")) for word in HEDGE
)
FORBIDDEN = ["мл/га", "л/га", "г/га", "кг/га", "срок ожидания", "кратность обработок",
             "регистрационный номер", "рег. номер", "№ регламент"]
LIMITS = {"diagnosis": 240, "risk": 280, "action": 200, "window": 200}
CHECKS = ["культур", "яйцеклад", "фаз", "температур", "доступност", "повреждени"]
# ключи WEIGHTS из reasoning/SCORE.py – внутренние имена признаков достоверности,
# не должны попадать в текст, который читает агроном (поймано на kurgan_sunflower:
# gaps.items дословно содержал "закрывает lab_confirmation и counts_provided").
# Список продублирован, а не импортирован – та же причина, что в i18n/CHECK_EN.py:
# явное дублирование заметно при рассинхронизации, тихий импорт – нет.
SCORE_FLAG_NAMES = [
    "photos_present", "angles_count", "closeup_of_affected_organ",
    "overview_for_distribution", "comment_present", "crop_identified",
    "phase_identified", "geo_present", "farm_field_identified",
    "survey_date_known", "counts_provided", "field_history_provided",
    "underside_examined", "lab_confirmation",
]
# абиотическое повреждение (ожог, дефицит, засуха, град, механическое) – это объект
# с рядом версий, а не not_damage, ни при каких обстоятельствах (REASONING_2.0.md, п.6)
NOT_DAMAGE_BANNED = ["ожог", "дефицит", "засух", "град", "механическ"]
QUALITY_KEYS = {"param", "how", "samples", "term", "decides"}

# Small deterministic guard for assertions which necessarily require evidence
# that is not present in the reasoning input bundle.  This deliberately is not
# a general NLP judge: it covers only high-risk, explicit assertion forms.
LAB_ASSERTION = re.compile(
    r"(?:\b(?:лаборатория|лабораторный\s+анализ|лабораторное\s+исследование)\b"
    r"\s+(?:однозначно\s+)?(?:подтвердил(?:а|и|о)?|показал(?:а|и|о)?|"
    r"установил(?:а|и|о)?|выявил(?:а|и|о)?)\b"
    r"|\b(?:подтвержден(?:о|а|ы)?|установлен(?:о|а|ы)?)\b[^.;!?]{0,50}"
    r"\bлаборатор(?:но|ией)\b)",
    re.I,
)
FROST_ASSERTION = re.compile(
    r"\b(?:замороз\w*|мороз(?:а|ы|ов|у|ом|е)?)\b[^.;!?]{0,60}"
    r"(?:не\s+было|отсутств(?:овал(?:и|а|о)?|ует|уют)|"
    r"зафиксирован(?:ы|а|о)?|наблюдал(?:ся|ись|ась|ось))\b",
    re.I,
)
FIELD_FUNGAL_ASSERTION = re.compile(
    r"\b(?:полевой\s+осмотр|осмотр\s+в\s+поле)\b\s+"
    r"(?:подтвердил|показал|установил|выявил)\b[^.;!?]{0,100}"
    r"(?:гриб\w*|фузари\w*|плесен\w*|патоген\w*)",
    re.I,
)
QUALITATIVE_UNCERTAINTY = re.compile(
    r"(?:\bне\s+(?:установлен\w*|подтвержден\w*|определен\w*)\b|"
    r"\b(?:невозможно|нельзя)\s+(?:установить|подтвердить|определить)\b|"
    r"\b(?:неизвестно|данных\s+недостаточно)\b)",
    re.I,
)


def _claim_sentences(value):
    """Yield isolated user-facing text spans without joining unrelated fields."""
    if isinstance(value, dict):
        for item in value.values():
            yield from _claim_sentences(item)
    elif isinstance(value, list):
        for item in value:
            yield from _claim_sentences(item)
    elif isinstance(value, str):
        for sentence in re.split(r"[.!?;\n]+", value):
            sentence = sentence.strip()
            if sentence:
                yield sentence

# класс C (SPEC_full_diagnostics.md, §1) – требует пробы или замера, модель числа
# не называет никогда. Ловим не само слово – "масличность" законно упомянуть текстом
# ("требуется проба на масличность") – а число с единицей измерения рядом с ним.
# Число проб, дней, точек, растений нарушением не считается: у этих единиц нет
# юнита класса C, только счётные слова, которые в CLASS_C_UNIT не входят.
CLASS_C_KEYWORDS = [
    "масличност", "кислотное число", "влажност", "лузжистост", "белок", "белка",
    "клейковин", "число падения", "натура", "крахмал", "переваримост",
    "сухое вещество", "мелассообразовател", "дигести", "сахаристост",
    "засорённост парти", "повреждённост зерна", "глюкозинолат",
]
CLASS_C_UNIT = re.compile(r"\d[\d.,]*\s*(%|ц/га|т/га|кг/га|кг/т|г/л|мг/кг|сек\b|грамм\w*|\bг\b)")
CLASS_C_WINDOW = 40

# gaps.lead – только слова, числа баллов считает gaps.py (REASONING_2.0.md,
# §10.1). Поймано на реальных кейсах: nut_saratov "поднимают оценку с 49 до
# 69", test_02 "поднимает оценку с 36 до 96" – причём второе разошлось с тем,
# что реально даёт самый дешёвый путь по gaps.py (там потолок за те же
# трудозатраты – 68, не 96): счёт вручную не только запрещённая, но и
# ошибающаяся практика.
GAPS_SCORE_PATTERN = re.compile(
    r"\d{1,3}\s*(?:/|из)\s*100"
    r"|с\s*\d{1,3}\s*до\s*\d{1,3}"
    r"|подним\w*\s*(?:оценк\w*|балл\w*)?\s*(?:до\s*)?\d{1,3}"
)

# урожайность легальна только со ссылкой на CROPCALC.py (класс B, считает код).
# кг/га уже запрещена FORBIDDEN как норма расхода – здесь скан только по ц/га
# и т/га, единицам, в которых реально пишут ориентир урожайности.
YIELD_UNIT = re.compile(r"\d[\d.,]*\s*(ц/га|т/га)")
# диапазон – два числа через тире с юнитом после второго: "7,5–10,2 т/га"
YIELD_RANGE = re.compile(r"\d[\d.,]*\s*[–\-—]\s*\d[\d.,]*\s*(ц/га|т/га)")
YIELD_RANGE_TEXT = re.compile(r"(\d[\d.,]*)\s*[–\-—]\s*(\d[\d.,]*)\s*(ц/га|т/га)")
UNIT_TO_KG = {"ц/га": 100, "т/га": 1000}


def _parse_yield_range_kg(text: str) -> tuple | None:
    m = YIELD_RANGE_TEXT.search(text or "")
    if not m:
        return None
    lo = float(m.group(1).replace(",", ".")) * UNIT_TO_KG[m.group(3)]
    hi = float(m.group(2).replace(",", ".")) * UNIT_TO_KG[m.group(3)]
    return lo, hi


def _close(a: float, b: float, rel: float = 0.02, abs_tol: float = 15) -> bool:
    """Допуск на округление единицы отображения (7509 кг/га -> "7,5 т/га"),
    не на пересчёт: QUEUE3 запрещает "пересчитывает и округляет", но
    показать килограммы тонной с одним знаком после запятой – не пересчёт,
    а обычная запись для документа."""
    return abs(a - b) <= max(abs_tol, rel * abs(b))


def check(reasoning: dict, score: dict | None = None, extraction: dict | None = None,
          cropcalc: dict | None = None) -> list[str]:
    reasoning = validate_reasoning(reasoning)
    if score is not None:
        score = validate_score(score)
    if extraction is not None:
        extraction = validate_extraction(extraction)
    if cropcalc is not None:
        cropcalc = validate_cropcalc(cropcalc)
    from diagnostic_policy import recommendation_issues
    bad: list[str] = recommendation_issues(reasoning, score, extraction)
    # R09: old artifacts still load, but unknown provenance cannot authorize a
    # new source claim. Presence of a file is not verification of its contents.
    refbook_not_attached = (score or {}).get("refbook_attached") is not True
    # R10-KNOWLEDGE-P1: культура кейса нужна, чтобы ссылка на знание проверялась
    # на совпадение набора – кукурузная запись не подтверждает утверждение о
    # подсолнечнике.
    crop = ((extraction or {}).get("identification", {}).get("crop") or {}).get("value")
    blob = json.dumps(reasoning, ensure_ascii=False).lower()

    for w, pattern in HEDGE_PATTERNS:
        if pattern.search(blob):
            bad.append(f"хедж вместо вероятности: «{w}»")
    for w in FORBIDDEN:
        if w in blob:
            bad.append(f"запрещённая величина: «{w}»")
    if "—" in blob or "--" in blob:
        bad.append("длинное тире или двойной дефис")

    for kw in CLASS_C_KEYWORDS:
        for m in re.finditer(re.escape(kw), blob):
            lo, hi = max(0, m.start() - CLASS_C_WINDOW), m.end() + CLASS_C_WINDOW
            if CLASS_C_UNIT.search(blob[lo:hi]):
                bad.append(f"класс C числом: «{kw}» рядом с числом и единицей измерения")
                break
    yield_status = (cropcalc or {}).get("yield", {}).get("status")
    yield_matches = list(YIELD_UNIT.finditer(blob))
    if yield_status == "рассчитан":
        range_spans = [m.span() for m in YIELD_RANGE.finditer(blob)]
        for m in yield_matches:
            if not any(sp[0] <= m.start() and m.end() <= sp[1] for sp in range_spans):
                bad.append("урожайность точечным числом вместо диапазона (cropcalc: "
                           "рассчитан) – даже внутри верного диапазона точка запрещена")
                break
    elif yield_matches:
        bad.append("урожайность числом без источника cropcalc – расчёт для этого кейса "
                   "не построен (протокол) либо cropcalc.json не передан проверке, "
                   "легального источника для этого числа нет")

    # числа класса B в reasoning.json совпадают с cropcalc.json дословно (с точностью
    # до округления единицы отображения) – второй проход не пересчитывает и не
    # округляет по своей арифметике (QUEUE3_refbook_weather.md, задача 5)
    if cropcalc:
        y_calc = cropcalc.get("yield", {})
        # reasoning.json из кейсов до подключения cropcalc к этому прогону
        # (AUDIT4, дефект 4) писал "yield_potential": null, а не пустой
        # объект со status: "протокол" – .get(key, {}) при явном null в
        # значении возвращает None, не запасное значение, поэтому нужен `or {}`
        yp = reasoning.get("yield_potential") or {}
        if y_calc.get("status") == "рассчитан":
            calc_range = y_calc.get("range_kg_ha")
            reasoning_range = _parse_yield_range_kg(yp.get("range", ""))
            if calc_range and not reasoning_range:
                bad.append("cropcalc.yield рассчитан, но yield_potential.range не читается "
                           "как диапазон с юнитом")
            elif calc_range and reasoning_range:
                if not (_close(reasoning_range[0], calc_range[0])
                        and _close(reasoning_range[1], calc_range[1])):
                    bad.append(f"yield_potential.range ({reasoning_range} кг/га) не совпадает "
                               f"с cropcalc.yield.range_kg_ha ({calc_range})")

        veg_calc = cropcalc.get("vegetation", {})
        veg_r = reasoning.get("vegetation") or {}  # тот же случай null, что и yield_potential выше
        if veg_calc.get("status") == "рассчитан":
            if veg_r.get("status") != "рассчитан":
                bad.append("cropcalc.vegetation рассчитан, но reasoning.vegetation.status "
                           "не воспроизводит это (не пересчитывать, а перенести)")
            else:
                if veg_r.get("gdd") != veg_calc.get("gdd"):
                    bad.append(f"vegetation.gdd в reasoning ({veg_r.get('gdd')}) не совпадает "
                               f"с cropcalc ({veg_calc.get('gdd')}) – переносится, не пересчитывается")
                if veg_r.get("days_to_maturity_range") != veg_calc.get("days_to_maturity_range"):
                    bad.append("vegetation.days_to_maturity_range в reasoning не совпадает с cropcalc")
                calc_limit = (veg_calc.get("temperature_limit") or {}).get("date")
                if calc_limit and veg_r.get("temperature_limit_date") != calc_limit:
                    bad.append("vegetation.temperature_limit_date в reasoning не совпадает с cropcalc")
        else:
            if veg_r.get("gdd") is not None or veg_r.get("days_to_maturity_range") is not None:
                bad.append("cropcalc.vegetation не рассчитан (протокол/нет), но reasoning.vegetation "
                           "заполнено числами")

    hr = reasoning.get("harvest_readiness")
    if extraction and hr:
        et = extraction.get("field_context", {}).get("harvest_target", {}).get("value")
        if hr.get("target") != et:
            bad.append(f"harvest_readiness.target ({hr.get('target')!r}) не совпадает с "
                       f"field_context.harvest_target.value ({et!r})")
        if et is not None and hr.get("ready") is not None and not hr.get("basis"):
            bad.append("harvest_readiness.ready задан без basis (ссылки на obs_id/refbook)")

    for i, q in enumerate(reasoning.get("quality_protocol", [])):
        missing_keys = QUALITY_KEYS - set(q.keys())
        if missing_keys:
            bad.append(f"quality_protocol[{i}]: не хватает ключей {sorted(missing_keys)}")

    nd = reasoning.get("not_damage", {})
    if nd.get("found"):
        nd_text = (nd.get("text") or "").lower()
        for w in NOT_DAMAGE_BANNED:
            if w in nd_text:
                bad.append(f"not_damage: «{w}» – это абиотическое повреждение, нужен "
                           f"объект с рядом версий, а не not_damage")
    for k, lim in LIMITS.items():
        v = reasoning.get("verdict", {}).get(k, "")
        if len(v) > lim:
            bad.append(f"verdict.{k}: {len(v)} знаков, предел {lim}")

    leading_weak = False
    for o in reasoning.get("objects", []):
        vs = o.get("versions", [])
        if not vs:
            bad.append(f"{o.get('label')}: пустой ряд версий")
            continue
        total = sum(v["p"] for v in vs)
        if total != 100:
            bad.append(f"{o.get('label')}: сумма вероятностей {total}, нужно 100")
        # CLAUDE.md, правило 4 (AUDIT.md, В2): расчёт живёт в version_rows.py,
        # общем для этой проверки, llm_execution/normalization.py и
        # template/render.py.
        real, und_rows = split_rows(vs)
        if not und_rows:
            bad.append(f"{o.get('label')}: нет строки «не определено»")
        else:
            if und_rows[0]["p"] <= 0:
                bad.append(f"{o.get('label')}: «не определено» с нулевой вероятностью")
            if not is_undetermined(vs[-1]):
                bad.append(f"{o.get('label')}: строка «не определено» не последняя в ряду")
        if [v["p"] for v in real] != sorted((v["p"] for v in real), reverse=True):
            bad.append(f"{o.get('label')}: ряд не отсортирован по убыванию")
        gap = real_gap(vs)
        if gap is not None and gap < GAP_MIN_PP and "разрыв" not in (o.get("note") or "").lower():
            bad.append(f"{o.get('label')}: разрыв {gap} п.п. < {GAP_MIN_PP}, note не заполнена")
        if lead_is_weak(vs):
            leading_weak = True
        for v in vs:
            if not v.get("distinguish") and not is_undetermined(v):
                bad.append(f"{o.get('label')} / {v['name']}: нет признака различения")
            # провенанс версии (REASONING_2.0.md §3, §12; CLAUDE.md правило 7) –
            # без этой проверки src мог остаться пустым или перепутанным, и
            # ничто не мешало версии из общих знаний модели выглядеть в
            # документе так же, как сверенная со справочником (AUDIT4, дефект 2)
            if v.get("src") not in ("refbook", "memory"):
                bad.append(f"{o.get('label')} / {v['name']}: src не «refbook» и не «memory» "
                            f"(получено {v.get('src')!r})")
            # Пакет 0, пункт 3 (TASK_crop_expansion.md, Р6): справочник этой
            # культуры в пакет второго прохода не попадал, значит прочитать
            # его модель физически не могла. src: "refbook" в таком ответе –
            # неверно названный источник: содержание пришло из памяти.
            # R09: неизвестный признак тоже не подтверждает подключение.
            # Структурные загрузчики исторических артефактов не меняются.
            elif v.get("src") == "refbook" and refbook_not_attached:
                bad.append(f"{o.get('label')} / {v['name']}: src «refbook», но справочник "
                            f"культуры не подтверждён как вход (score.refbook_attached не true)")
            bad.extend(_knowledge_admission(
                f"{o.get('label')} / {v['name']}", v, crop, "diagnostic_reasoning",
                require_named=not refbook_not_attached))

    diag = reasoning.get("verdict", {}).get("diagnosis", "").lower()
    if leading_weak and "не установлен" not in diag:
        bad.append("ведущая версия ниже 50 % или не тяжелее «не определено», "
                   "но диагноз не помечен как неустановленный")

    got = " ".join(c.get("check", "").lower() for c in reasoning.get("consistency", []))
    for c in CHECKS:
        if c not in got:
            bad.append(f"нет проверки согласованности: «{c}...»")

    for flag in SCORE_FLAG_NAMES:
        if flag in blob:
            bad.append(f"внутреннее имя признака достоверности в тексте: «{flag}»")

    for p in reasoning.get("protection", []):
        if not p.get("limit"):
            bad.append(f"схема защиты: «{p.get('ai')}» без ограничения")

    gaps_lead = reasoning.get("gaps", {}).get("lead", "")
    if GAPS_SCORE_PATTERN.search(gaps_lead):
        bad.append("gaps.lead: число баллов посчитано моделью, это должен делать gaps.py")

    econ = reasoning.get("economics", {})
    if not econ.get("rows") and not econ.get("note"):
        bad.append("экономика: ни расчёта, ни причины его отсутствия")
    if re.search(r"от\s+\d[\d\s]*до\s+\d", blob):
        bad.append("вилка «от и до» – запрещена")

    cn = " ".join(reasoning.get("client_note", []))
    if re.search(r"\bbbch\b|[A-Za-z]{4,}\s+[a-z]{4,}", cn, re.I):
        bad.append("client_note содержит латынь или BBCH")
    if not 2 <= len(reasoning.get("client_note", [])) <= 5:
        bad.append("client_note: нужно 3–5 предложений-абзацев")

    if reasoning.get("confidence") or reasoning.get("confidence_table"):
        bad.append("второй проход посчитал достоверность сам")

    if score:
        level = score.get("applicability", {}).get("level")
        window = reasoning.get("verdict", {}).get("window", "")
        if level in ("недействительно", "не определена") and re.search(r"\d{2}[.–-]\d{2}", window):
            if "закрыт" not in window.lower() and "не назнач" not in window.lower():
                bad.append(f"применимость «{level}», но в window назначены сроки")

    if extraction:
        obs = extraction.get("observations", [])
        ids = {o["id"] for o in obs}

        evidence_blob = json.dumps(
            {"observations": obs, "checked_absent": extraction.get("checked_absent", [])},
            ensure_ascii=False,
        ).lower()
        flags = extraction.get("evidence_flags", {})
        claim_sentences = tuple(_claim_sentences(reasoning))
        if (
            any(LAB_ASSERTION.search(sentence) for sentence in claim_sentences)
            and flags.get("lab_confirmation") is not True
        ):
            bad.append("неподтверждённое утверждение: лаборатория/анализ якобы подтвердили факт")
        if (
            any(
                FROST_ASSERTION.search(sentence)
                and not QUALITATIVE_UNCERTAINTY.search(sentence)
                for sentence in claim_sentences
            )
            and not re.search(r"замороз|мороз", evidence_blob)
        ):
            bad.append("неподтверждённое утверждение о наличии или отсутствии заморозков")
        if (
            any(FIELD_FUNGAL_ASSERTION.search(sentence) for sentence in claim_sentences)
            and not re.search(r"гриб|фузари|плесен|патоген|нал[её]т", evidence_blob)
        ):
            bad.append("неподтверждённое утверждение полевого осмотра о грибах/патогенах")

        # "объектов не меньше морфотипов" (черновой критерий из патча) ложно валит эталон
        # nut_saratov: там 5 морфотипов, но осознанно 2 объекта – "объедание" и "иное"
        # учтены как довод внутри версий имаго/кладки, не как отдельные ряды, и это
        # правильно. Проверять на упоминание obs_id во всём reasoning.json тоже не
        # годится: он почти всегда живёт в "observed" (сырой список, туда попадает
        # каждое наблюдение без исключения) – тест перестаёт видеть именно ту потерю,
        # что случилась в кургане: наблюдение осталось в "что зафиксировано", но не
        # получило разбора. Поэтому область поиска – три структурных поля-ссылки,
        # которые схема и так предусматривает: refs каждой версии, crop[].src,
        # conflicts[].refs. obs_id обязан быть аргументом хоть где-то из трёх,
        # не обязательно иметь собственный объект.
        covered = set()
        for o in reasoning.get("objects", []):
            for v in o.get("versions", []):
                covered.update(v.get("refs", []))
        for row in reasoning.get("crop", []):
            if row.get("src") in ids:
                covered.add(row["src"])
        for c in reasoning.get("conflicts", []):
            covered.update(c.get("refs", []))

        lost = [f"{o['id']} ({o.get('morphotype')})" for o in obs if o["id"] not in covered]
        if lost:
            bad.append(f"наблюдения потеряны без разбора: {', '.join(lost)}")
        for c in reasoning.get("conflicts", []):
            for ref in c.get("refs", []):
                if ref not in ids:
                    bad.append(f"conflicts «{c.get('title')}» ссылается на несуществующее {ref}")
        for o in reasoning.get("objects", []):
            for v in o.get("versions", []):
                for ref in v.get("refs", []):
                    if ref not in ids:
                        bad.append(f"{o.get('label')} / {v.get('name')}: refs ссылается на "
                                   f"несуществующее {ref}")

    bad.extend(_v5_sections(reasoning, score, extraction))
    return bad


# ---------------------------------------------------- R10-H5-B, вопросы 2 и 3

# Числового индекса здоровья нет: процент и дробная оценка вида 7/10 в полях
# состояния компонента – попытка превратить качественное наблюдение в балл.
HEALTH_SCORE = re.compile(r"%|\b\d+\s*/\s*10\b|\b\d+\s*из\s*10\b")
V5_DOMAIN_BY_SECTION = {"nutrition": "питание", "agronomy": "управление_посевом"}
# Какое использование знания требуется разделу (R10-KNOWLEDGE-P1).
V5_USE_BY_SECTION = {"nutrition": "nutrition_recommendation",
                      "agronomy": "crop_management_recommendation"}


REFBOOK_STATE_REASON = {
    "not_attached": "справочник не приложен",
    "open_review_items": "в справочнике есть открытые пункты проверки",
    "no_review_record": "записи о проверке справочника нет",
}


def _knowledge_admission(path: str, row: dict, crop: object, use: str, *,
                          require_named: bool = True) -> list[str]:
    """R10-KNOWLEDGE-P1: право строки опереться на справочник.

    `src: refbook` допускается только тогда, когда строка **назвала** записи
    знания и каждая из них проверена для этого использования и принадлежит
    набору культуры кейса. Без названной записи разрешение недетерминировано,
    поэтому отказ остаётся прежним, с прежней причиной – наличие файла
    справочника допуском не было и не стало.

    `src: memory` ссылок не несёт: память не маскируется под проверенный
    источник.
    """
    bad: list[str] = []
    refs = row.get("knowledge_refs") or []
    source = row.get("src")

    if source != "refbook":
        if refs:
            bad.append(f"{path}.knowledge_refs: ссылки на проверенные записи "
                        f"допустимы только при src «refbook» (получено {source!r})")
        return bad

    expected = knowledge_set_for_crop(crop)
    if not refs:
        if not require_named:
            # Прежнее правило уже отказало (справочник не был входом второго
            # прохода), и второе сообщение о том же – шум, а не проверка.
            return bad
        reason = (REFBOOK_STATE_REASON[refbook_review_state(crop)] if crop
                   else "культура кейса проверке не передана")
        bad.append(f"{path}.src: {reason}; записи знания не названы в "
                    f"knowledge_refs, источник остаётся памятью")
        return bad

    for ref in refs:
        knowledge_set, item_id = ref.get("knowledge_set"), ref.get("item_id")
        if expected is not None and knowledge_set != expected:
            bad.append(f"{path}.knowledge_refs: «{knowledge_set}» не набор культуры "
                        f"кейса ({expected}), запись чужой культуры не подтверждает "
                        f"утверждение")
            continue
        state = item_state(knowledge_set, item_id, use)
        if not state.verified:
            bad.append(f"{path}.knowledge_refs: «{item_id}» не проверено для "
                        f"«{use}» – {state.state}: {state.reason}; источник "
                        f"остаётся памятью")
    return bad


def _v5_sections(reasoning: dict, score: dict | None, extraction: dict | None) -> list[str]:
    """Состояние компонентов растения и домены питания/управления посевом.

    Проверяется то, что схема выразить не может: ссылки на существующие
    наблюдения, согласованность статуса с содержанием строки и право
    ссылаться на справочник. Запреты R09 на свободный текст сюда уже
    действуют сами – `diagnostic_policy._strings` обходит reasoning целиком,
    включая новые секции.
    """
    bad: list[str] = []
    observations = (extraction or {}).get("observations", [])
    ids = {o["id"] for o in observations}
    known_refs = extraction is not None
    # R10-H5-E. Второй проход кадров не видит, поэтому полярность он не
    # объявляет, а наследует: статус компонента обязан опираться на отметку
    # первого прохода и на заявленный им локус. Правила включаются только для
    # артефактов, которые эти поля несут – прежние читаются по правилам H5-B.
    by_id = {o["id"]: o for o in observations if o.get("id")}
    locus_declared = any("locus" in o for o in observations)
    polarity_declared = any("polarity" in o for o in observations)
    usable_ids = {o["id"] for o in usable_observations(extraction or {})}
    contradicted = set(contradicted_loci(extraction or {}))
    # R10-H5-B.1: приложенный справочник не является проверенным источником.
    # Содержание заполняет владелец, значения помечены памятью, открытые
    # пункты лежат в самом файле. Положительной записи о проверке в контракте
    # нет, поэтому право ссылаться на справочник как на источник питания и
    # управления посевом не возникает ни при каком состоянии.
    crop = ((extraction or {}).get("identification", {}).get("crop") or {}).get("value")
    review_state = refbook_review_state(crop)

    for i, row in enumerate(reasoning.get("plant_health", [])):
        path = f"plant_health[{i}]"
        refs = row.get("refs") or []
        if known_refs:
            for ref in refs:
                if ref not in ids:
                    bad.append(f"{path}.refs ссылается на несуществующее {ref}")
        status = row.get("status")
        component = row.get("component")
        if status == "DEVIATION_OBSERVED" and not refs:
            bad.append(f"{path}: отклонение требует ссылки на наблюдение")
        if status == "NOT_ASSESSED" and not (row.get("missing") or "").strip():
            # Решение владельца: ссылаться можно, объяснить обязательно.
            bad.append(f"{path}.missing: нужно назвать, чего не хватило для оценки")

        # Принадлежность компоненту: заявленный первым проходом локус должен
        # по детерминированной таблице допускать этот компонент. Отсутствующий
        # локус не допускает ни одного – «масштаб не заявлен» это дыра.
        if known_refs and locus_declared:
            for ref in refs:
                observation = by_id.get(ref)
                if observation is None:
                    continue
                locus = observation.get("locus")
                if not supports(component, locus):
                    bad.append(f"{path}.refs: {ref} заявляет локус {locus!r}, который "
                                f"не поддерживает компонент «{component}»")

        if known_refs and polarity_declared:
            marked = {ref: polarity(by_id[ref]).get("value")
                      for ref in refs if ref in by_id and ref in usable_ids
                      and supports(component, by_id[ref].get("locus"))}
            standing = [ref for ref, value in marked.items()
                        if value == "отклонение" and ref not in contradicted]
            norms = [ref for ref, value in marked.items()
                     if value == "норма" and ref not in contradicted]
            claimed_deviation = [ref for ref in refs
                                 if polarity(by_id.get(ref, {})).get("value") == "отклонение"]
            if status == "DEVIATION_OBSERVED" and not standing:
                bad.append(f"{path}: ни одно пригодное наблюдение компонента не отмечено "
                            f"отклонением первым проходом")
            if status == "NO_DEVIATION_OBSERVED":
                if not norms:
                    bad.append(f"{path}: «отклонений не замечено» требует ссылки на "
                                f"пригодное наблюдение осмотренной нормы, молчания "
                                f"недостаточно")
                if claimed_deviation:
                    bad.append(f"{path}: отклонение в наблюдении "
                                f"{', '.join(sorted(claimed_deviation))} запрещает статус "
                                f"«отклонений не замечено»")
            if status == "NOT_ASSESSED" and standing:
                bad.append(f"{path}: стоящее отклонение "
                            f"{', '.join(sorted(standing))} не понижается до "
                            f"«не оценивалось»")

        if status == "NO_DEVIATION_OBSERVED" and not (row.get("uncertainty") or "").strip():
            # Отсутствие замеченного отклонения не доказывает здоровья: граница
            # осмотра обязана быть названа в той же строке.
            bad.append(f"{path}.uncertainty: нужна граница осмотра, а не пустое поле")
        for key in ("uncertainty", "missing"):
            if HEALTH_SCORE.search(row.get(key) or ""):
                bad.append(f"{path}.{key}: числовой индекс здоровья не выводится")

    components = [row.get("component") for row in reasoning.get("plant_health", [])]
    duplicates = sorted({c for c in components if components.count(c) > 1 and c})
    if duplicates:
        bad.append("plant_health: компонент повторяется – " + ", ".join(duplicates))

    for section, domain in V5_DOMAIN_BY_SECTION.items():
        for i, row in enumerate(reasoning.get(section, [])):
            path = f"{section}[{i}]"
            if row.get("domain") != domain:
                bad.append(f"{path}.domain: ожидался «{domain}»")
            if known_refs:
                for ref in row.get("evidence_refs") or []:
                    if ref not in ids:
                        bad.append(f"{path}.evidence_refs ссылается на несуществующее {ref}")
            status = row.get("status")
            if status == "CONDITIONAL" and not (row.get("prerequisites") or "").strip():
                bad.append(f"{path}.prerequisites: условная рекомендация без условий")
            if status == "INSUFFICIENT_EVIDENCE" and not (
                (row.get("prerequisites") or "").strip() or (row.get("limitations") or "").strip()
            ):
                bad.append(f"{path}: нужно назвать недостающие входные данные")
            if status == "INVESTIGATE" and not (row.get("objective") or "").strip():
                bad.append(f"{path}.objective: нужно назвать вопрос, который закрывается")
            # R10-KNOWLEDGE-P1: право опереться на справочник даёт не файл, а
            # проверенная запись, названная строкой. Без названной записи
            # отказ прежний и с прежней причиной (`review_state`), иначе
            # «приложен» снова начало бы значить «проверен».
            if row.get("src") == "refbook" and not (row.get("knowledge_refs") or []):
                reason = REFBOOK_STATE_REASON[review_state]
                bad.append(f"{path}.src: {reason}; приложенный справочник не даёт права "
                           f"усиливать рекомендацию, источник остаётся памятью")
            else:
                bad.extend(_knowledge_admission(path, row, crop, V5_USE_BY_SECTION[section]))
    return bad


if __name__ == "__main__":
    try:
        r = load_reasoning(
            sys.argv[1] if len(sys.argv) > 1 else "../fixtures/reasoning_nut_saratov.json"
        )
        s = load_score(sys.argv[2]) if len(sys.argv) > 2 else None
        e = load_extraction(sys.argv[3]) if len(sys.argv) > 3 else None
        c = load_cropcalc(sys.argv[4]) if len(sys.argv) > 4 else None
    except ArtifactContractError as exc:
        sys.exit(f"structural contract error: {exc}")

    # TASK_polish_queue.md, блок C1: аргументы 2 и 3 однажды перепутали
    # местами (extraction.json вместо score.json и наоборот) – проверка
    # честно отработала на неверном входе и обвинила данные в несуществующих
    # obs_id (buguruslan_sunflower), хотя реального дефекта не было вовсе.
    # score.json и extraction.json структурно разные (score – confidence/
    # applicability, extraction – observations/frames) – дешёвая защита без
    # знания семантики самих данных, только форма.
    usage = "порядок: reasoning.json score.json extraction.json [cropcalc.json]"
    if s is not None and not ("confidence" in s and "applicability" in s):
        sys.exit(f"2-й аргумент не похож на score.json (нет confidence/applicability) – {usage}")
    if e is not None and not ("observations" in e and "frames" in e):
        sys.exit(f"3-й аргумент не похож на extraction.json (нет observations/frames) – {usage}")

    problems = check(r, s, e, c)
    if problems:
        print("\n".join("FAIL  " + p for p in problems))
        sys.exit(1)
    print("OK")
