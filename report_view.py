"""Детерминированная view-model одностраничного клиентского отчёта.

Собирается из уже проверенного `case.json` и статуса `diagnostic_presentation`.
Ничего не досочиняет: каждое поле – это либо дословная строка кейса, либо
локализованная константа из `i18n/`. Диагностические алгоритмы и политики
не трогаются: модуль только выбирает, что из готового кейса показать клиенту.

Правила, заданные R10-H4A/H4B:

- на клиентской странице нет торговых наименований, действующих веществ,
  норм расхода, кратности, сроков ожидания и численных порогов обследования;
- раздел защиты показывает состояние, а не схему: назначения нет либо схема
  не выпускается до сверки регламента;
- если исходных данных не хватает на безопасную сводку, сборка падает
  `ReportDataError` с явной причиной, и публикация не выпускается.
"""
from __future__ import annotations

MAX_REPORT_PHOTOS = 4
MAX_REPORT_ACTIONS = 3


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
        "actions": _actions(data),
        "protection": _protection_state(data, t),
        "limitations": limitations,
    }
