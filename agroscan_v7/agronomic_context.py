"""Structured, attributed field history. Free text remains in the private intake."""

from datetime import date
import re


LABELS = {
    "sowing_date": "Дата сева",
    "survey_date": "Дата осмотра",
    "previous_crop": "Предшественник",
    "soil_texture": "Почва",
    "water_regime": "Водный режим",
    "thermal_event": "Погодное событие",
    "field_operation": "Последняя операция",
    "operation_date": "Дата последней операции",
    "water_event_date": "Дата полива или начала переувлажнения",
    "soil_moisture": "Состояние почвы при осмотре",
    "root_zone": "Прикорневая зона при осмотре",
}
FIELDS = {
    "дата сева": "sowing_date", "дата осмотра": "survey_date",
    "предшественник": "previous_crop", "почва": "soil_texture",
    "влага": "water_regime", "температурное событие": "thermal_event",
    "полевая операция": "field_operation",
    "дата операции": "operation_date",
    "дата увлажнения": "water_event_date",
    "влажность почвы": "soil_moisture",
    "корневая зона": "root_zone",
}
VOCABULARY = {
    "previous_crop": ("пшеница", "озимая пшеница", "кукуруза", "подсолнечник", "рапс", "соя", "горох", "ячмень", "пар"),
    "soil_texture": ("песчаная", "супесь", "суглинок", "глинистая"),
    "water_regime": ("засуха", "переувлажнение", "полив", "осадки", "сухая почва"),
    "thermal_event": ("заморозок", "жара", "град", "сильный ветер"),
    "soil_moisture": ("сухая", "влажная", "переувлажнённая"),
    "root_zone": ("уплотнение", "стояла вода", "рыхлая почва", "сухая почва"),
    "field_operation": ("посев", "подкормка", "обработка", "полив", "обработок не было"),
}
DATES = frozenset(("sowing_date", "survey_date", "operation_date", "water_event_date"))


def structured(context):
    """Retain recognised facts only, with their actual provenance."""
    result = {}
    for key in LABELS.keys() & context.keys():
        value = context[key].strip().casefold()
        if key in DATES:
            if re.fullmatch(r"\d{4}-\d{2}-\d{2}", value) is None:
                continue
            try:
                date.fromisoformat(value)
            except ValueError:
                continue
        elif value not in VOCABULARY[key]:
            continue
        result[key] = {"value": value, "source": "client_report"}
    if ("sowing_date" in result and "survey_date" in result
            and result["sowing_date"]["value"] > result["survey_date"]["value"]):
        result.pop("sowing_date")
        result.pop("survey_date")
    for event, field in (("operation_date", "field_operation"), ("water_event_date", "water_regime")):
        if event not in result:
            continue
        if field not in result or (result.get("survey_date") and result[event]["value"] > result["survey_date"]["value"]):
            result.pop(event)
    return result
