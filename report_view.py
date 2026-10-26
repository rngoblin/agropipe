"""Детерминированная view-model одностраничного клиентского отчёта.

Собирается из уже проверенного `case.json` и статуса `diagnostic_presentation`.
Ничего не досочиняет: каждое поле – это либо дословная строка кейса, либо
локализованная константа из `i18n/`. Диагностические алгоритмы и политики
не трогаются: модуль только выбирает, что из готового кейса показать клиенту.

Правила, заданные R10-H4A/H4B:

- на клиентской странице нет новых назначений, действующих веществ,
  кратности, сроков ожидания и численных порогов обследования;
- проверенная история обработки семян владельца может быть показана как
  исходный факт с точными названиями и дозами, отдельно от наблюдений;
- раздел защиты показывает состояние, а не схему: назначения нет либо схема
  не выпускается до сверки регламента;
- если исходных данных не хватает на безопасную сводку, сборка падает
  `ReportDataError` с явной причиной, и публикация не выпускается.
"""
from __future__ import annotations

MAX_REPORT_PHOTOS = 4
MAX_REPORT_ACTIONS = 3
# R10-H5-D: разделы V5 на той же одной странице. Пределы – та же мера, что у
# кадров и действий: клиентская страница показывает ведущее, полное заключение
# остаётся полным. Версии при этом не усекаются по строкам ряда – на страницу
# выходит ведущая версия объекта, без веса (решение R10-H5-D1).
MAX_REPORT_OBSERVATIONS = 4
MAX_REPORT_OBJECTS = 3
MAX_REPORT_DOMAIN_ROWS = 2

FIELD_CONDITION_KEYS = {
    "INSUFFICIENT_EVIDENCE": "report_field_condition_insufficient",
    "DEVIATIONS_DETECTED": "report_field_condition_deviations",
    "NO_DEVIATIONS_DETECTED": "report_field_condition_none",
    "SIGNIFICANT_PROBLEM_CONFIRMED": "report_field_condition_confirmed",
}
COMPONENT_KEYS = {
    "лист": "report_component_leaf",
    "корневая_система": "report_component_root",
    "рост_и_развитие": "report_component_growth",
    "выровненность_посева": "report_component_uniformity",
    "фитосанитарное_состояние": "report_component_phyto",
}
COMPONENT_STATE_KEYS = {
    "DEVIATION_OBSERVED": "report_component_deviation",
    "NO_DEVIATION_OBSERVED": "report_component_clear",
    "NOT_ASSESSED": "report_component_not_assessed",
}
DOMAIN_STATUS_KEYS = {
    "CONDITIONAL": "report_domain_conditional",
    "INVESTIGATE": "report_domain_investigate",
    "NOT_RECOMMENDED": "report_domain_not_recommended",
    "INSUFFICIENT_EVIDENCE": "report_domain_insufficient",
}


class ReportDataError(ValueError):
    """Кейс не может дать безопасную одностраничную сводку."""


def _text(value) -> str:
    return str(value).strip() if value is not None else ""


def _photos(data: dict) -> list[dict]:
    """До четырёх разных кадров. Разные – по src, повтор не добирается."""
    seen = set()
    out = []
    for photo in data.get("photos") or []:
        src = _text(photo.get("src"))
        if not src or src in seen:
            continue
        seen.add(src)
        out.append({"id": _text(photo.get("id")), "cap": _text(photo.get("cap")), "src": src})
        if len(out) == MAX_REPORT_PHOTOS:
            break
    return out


def _actions(data: dict) -> list[dict]:
    """Шаги обследования дословно: что смотреть и как.

    `survey[].threshold` сознательно не переносится: численный порог без
    проверенного источника на клиентскую страницу не выходит (R09).

    Если обследование не назначено, действиями становятся пункты лестницы
    пробелов – дословно то, что кейс просит прислать или закрыть. Нет ни того,
    ни другого – раздел не выводится вовсе: придумывать действия нельзя.
    """
    out = []
    for item in data.get("survey") or []:
        what = _text(item.get("what"))
        if not what:
            continue
        out.append({"what": what, "how": _text(item.get("how"))})
        if len(out) == MAX_REPORT_ACTIONS:
            break
    if out:
        return out
    for item in (data.get("gaps") or {}).get("items") or []:
        what = _text(item)
        if not what:
            continue
        out.append({"what": what, "how": ""})
        if len(out) == MAX_REPORT_ACTIONS:
            break
    return out


def _protection_state(data: dict, t: dict) -> dict:
    """Состояние защиты, без самой схемы."""
    if data.get("protection"):
        return {"state": "unverified", "text": t["report_protection_unverified"]}
    return {"state": "none", "text": t["report_protection_none"]}


def _limitations(data: dict, footer: str, t: dict) -> list[str]:
    """Ограничения: консервативный футер плюс полоса достоверности.

    Футер уже собран `diagnostic_presentation.diagnostic_footer` и несёт
    оговорки о дистанционном разборе и применимости. Сокращать его нельзя.
    """
    out = []
    footer = _text(footer)
    if footer:
        out.append(footer if footer.endswith(".") else footer + ".")
    band = _text((data.get("verdict") or {}).get("confidence_band"))
    if band:
        out.append(f"{t['report_confidence_band']}: {band}.")
    return out


def _field_condition(data: dict, t: dict) -> dict | None:
    """Состояние посева и состояние компонентов растения.

    Статус считает код (`field_condition.py`), здесь он только переводится в
    строку интерфейса. Незнакомый статус раздела не рисует вовсе: показать
    клиенту непереведённый машинный код хуже, чем не показать ничего.
    """
    node = data.get("field_condition") or {}
    key = FIELD_CONDITION_KEYS.get(_text(node.get("status")))
    components = []
    for row in data.get("plant_health") or []:
        label = COMPONENT_KEYS.get(_text(row.get("component")))
        state = COMPONENT_STATE_KEYS.get(_text(row.get("status")))
        if not label or not state:
            continue
        components.append({
            "label": t[label],
            "state": t[state],
            # Причина, по которой компонент не оценён, – дословно из кейса.
            # Границу осмотра страница говорит один раз, строкой `scope_text`:
            # повторять её у каждого компонента значит занимать место тем же
            # утверждением. Числового индекса здоровья здесь нет и быть не
            # может: его запрещает контракт второго прохода.
            "note": _text(row.get("missing")) if row.get("status") == "NOT_ASSESSED" else "",
        })
    if not key and not components:
        return None
    return {
        "status_text": t[key] if key else "",
        "scope_text": t["report_scope_selected_frames"],
        "components": components,
    }


def _observations(data: dict) -> list[str]:
    """Что видно на кадрах – дословные строки наблюдений кейса."""
    out = []
    for line in (data.get("observed") or {}).get("left") or []:
        text = _text(line)
        if not text:
            continue
        out.append(text)
        if len(out) == MAX_REPORT_OBSERVATIONS:
            break
    return out


def _hypotheses(data: dict) -> list[dict]:
    """Рабочие версии: объект и его ведущая версия, без веса.

    Вес гипотезы – внутренний порядок ранжирования, а не вероятность диагноза
    (R09.1), поэтому на клиентскую страницу он не выходит (R10-H5-D1).
    """
    out = []
    for obj in data.get("objects") or []:
        versions = obj.get("versions") or []
        if not versions:
            continue
        lead = _text(versions[0].get("name"))
        label = _text(obj.get("label"))
        if not lead or not label:
            continue
        out.append({"label": label, "lead": lead,
                    # Preserve accepted comparative evidence for review renderers.
                    # Numeric ranking is deliberately not a client probability.
                    "comparisons": [
                        {key: row.get(key, [] if key == "refs" else "")
                         for key in ("name", "pro", "contra", "distinguish", "refs")}
                        for row in versions if _text(row.get("name"))
                    ]})
        if len(out) == MAX_REPORT_OBJECTS:
            break
    return out


def _domain_rows(data: dict, section: str, t: dict) -> list[dict]:
    """Строки питания или управления посевом: цель, действие, состояние.

    Нормы, препараты и сроки сюда не попадают по построению: контракт второго
    прохода их не несёт, а `CHECK_REASONING` отвергает попытку их записать.
    """
    out = []
    for row in data.get(section) or []:
        objective = _text(row.get("objective"))
        action = _text(row.get("action"))
        state = DOMAIN_STATUS_KEYS.get(_text(row.get("status")))
        if not objective or not state:
            continue
        out.append({"objective": objective, "action": action, "state": t[state],
                    "limits": _text(row.get("prerequisites")) or _text(row.get("limitations"))})
        if len(out) == MAX_REPORT_DOMAIN_ROWS:
            break
    return out


def _overwintering(data: dict, t: dict) -> dict:
    """Перезимовка и ограничения оценки.

    Проверенной методики перезимовки в конвейере нет, профиля озимой культуры
    тоже: раздел говорит это прямо и не выдумывает ни баллов, ни прогноза.
    Рядом – дословная причина из расчёта вегетации, если он не построен.
    """
    vegetation = data.get("vegetation") or {}
    note = _text(vegetation.get("note")) if vegetation.get("status") == "протокол" else ""
    return {"text": t["report_overwintering_not_assessed"], "note": note}


def _owner_history(data: dict) -> list[str]:
    history = data.get("owner_treatment_history")
    if not history:
        return []
    if history.get("provenance") != "owner-provided":
        raise ReportDataError("owner treatment provenance is invalid")
    rows = history.get("items")
    if not isinstance(rows, list) or not rows:
        raise ReportDataError("owner treatment history is empty")
    return [f"{_text(row.get('param'))} — {_text(row.get('value'))}" for row in rows]


def build_report_view(data: dict, status, footer: str, t: dict) -> dict:
    """Собрать view-model или упасть с явной причиной.

    `data` – проверенный `case.json` до адаптации verdict'а: заголовком
    служит отдельный статус, поэтому диагноз берётся исходный, без префикса.
    """
    diagnosis = _text((data.get("verdict") or {}).get("diagnosis"))
    if not diagnosis:
        raise ReportDataError("verdict.diagnosis пуст – безопасную сводку собрать не из чего")

    photos = _photos(data)
    if not photos:
        raise ReportDataError("в кейсе нет кадров – одностраничный отчёт без них не выпускается")

    limitations = _limitations(data, footer, t)
    if not limitations:
        raise ReportDataError("нет ни футера, ни полосы достоверности – ограничения потерялись бы")

    meta = data.get("meta") or {}
    crop_rows = data.get("crop") or []
    crop = ""
    for row in crop_rows:
        if (row.get("param") or "").strip() in ("Культура", "Crop"):
            crop = _text(row.get("value"))
            break
    return {
        "status_label": t[status.label_key],
        "established": status.established,
        "crop": crop or t["crop_not_identified"],
        "case_id": _text(meta.get("case_id")),
        "date_survey": _text(meta.get("date_survey")) or t["report_date_unknown"],
        "conclusion": diagnosis,
        "photos": photos,
        # R10-H5-D: разделы питания и управления посевом – это и есть «что
        # делать» версии V5. Когда они есть, прежний общий блок действий
        # повторял бы их теми же словами, поэтому показывается один из двух.
        # Кейсы без разделов V5 рисуются как прежде.
        "actions": [] if (data.get("nutrition") or data.get("agronomy")) else _actions(data),
        "protection": _protection_state(data, t),
        "limitations": limitations,
        # R10-H5-D. Разделы V5. Пустой раздел не рисуется: отсутствие данных
        # показывается их отсутствием, а не придуманной строкой.
        "field_condition": _field_condition(data, t),
        "observations": _observations(data),
        "hypotheses": _hypotheses(data),
        "nutrition": _domain_rows(data, "nutrition", t),
        "agronomy": _domain_rows(data, "agronomy", t),
        "overwintering": _overwintering(data, t),
        "owner_treatment_history": _owner_history(data),
    }
