"""Case-bound field records from authenticated MAX intake; no provider data."""

from datetime import date
import hashlib
import math
import re
from statistics import mean

from . import agro_math, measured_calculations as calc
from .store import canonical

YIELD = "замер урожайности"
WEATHER = "замер погоды"
MATURITY = "паспорт спелости"
ECONOMICS = "учёт уборки"
LABELS = {YIELD, WEATHER, MATURITY, ECONOMICS}
WEATHER_SOURCES = {"метеостанция поля", "районная метеостанция"}
# Bounds are corruption checks on units, not biological recommendations.
SAMPLE_BOUNDS = {
    "winter_wheat": ((1, 1500), (1, 150), (5, 120)),
    "corn": ((0.1, 25), (1, 40), (1, 100), (20, 800)),
    "sunflower": ((0.1, 25), (1, 4000), (5, 250)),
}
SOURCE = re.compile(r"[а-яёa-z0-9][а-яёa-z0-9 -]{1,39}", re.I)
NUM = re.compile(r"-?\d{1,8}(?:[.,]\d{1,3})?")


def _number(text):
    if not NUM.fullmatch(text):
        raise ValueError("measurement_number")
    return float(text.replace(",", "."))


def _identifier(text):
    if not SOURCE.fullmatch(text):
        raise ValueError("measurement_identifier")
    return text.casefold()


def parse_line(key, value):
    fields = [part.strip() for part in value.split(";")]
    if key == YIELD:
        source, day, plot, *numbers = fields
        if source.casefold() != "полевой журнал" or len(numbers) not in (3, 4):
            raise ValueError("measurement_sample_source")
        item = {"date": calc._day(day).isoformat(), "plot": _identifier(plot),
                "values": [_number(number) for number in numbers]}
        return "yield", plot.casefold(), item
    if key == WEATHER:
        source, station, day, low, high, base = fields
        source = source.casefold()
        if source not in WEATHER_SOURCES:
            raise ValueError("weather_source")
        item = {"date": calc._day(day).isoformat(), "tmin_c": _number(low), "tmax_c": _number(high)}
        base_c = _number(base)
        if not (-60 <= item["tmin_c"] <= item["tmax_c"] <= 60 and 0 <= base_c <= 25):
            raise ValueError("weather_order")
        return "weather", day, {"source": source, "station": _identifier(station), "base_c": base_c, **item}
    if key == MATURITY:
        source, variety, base, low, high = fields
        if source.casefold() != "паспорт сорта":
            raise ValueError("maturity_reference")
        item = {"variety": _identifier(variety), "base": _number(base),
                "gdd_min": _number(low), "gdd_max": _number(high)}
        return "maturity", "record", item
    if key != ECONOMICS:
        raise ValueError("measurement_fields")
    source, day, harvest, price, cost = fields
    if source.casefold() != "журнал уборки":
        raise ValueError("economics_source")
    item = {"date": calc._day(day).isoformat(), "harvest_kg_ha": _number(harvest),
            "sale_rub_t": _number(price), "direct_rub_ha": _number(cost)}
    return "economics", "record", item


def merge(previous, incoming):
    result = {kind: dict(rows) for kind, rows in previous.items()}
    for kind, rows in incoming.items():
        group = result.setdefault(kind, {})
        for key, row in rows.items():
            if key in group and group[key] != row:
                raise ValueError("measurement_conflict")
            group[key] = row
        if len(group) > {"yield": 30, "weather": 366, "maturity": 1, "economics": 1}[kind]:
            raise ValueError("measurement_limit")
    return result


def _stage(normalized):
    from . import phenology

    return phenology.reported_stage(normalized, normalized["crop"])


def results(data, normalized, visual=None):
    """Evaluate validated structure with explicit scope for participant records."""
    output = {}
    crop = normalized["crop"]
    if crop not in SAMPLE_BOUNDS or (visual and visual["crop"] not in (crop, "UNKNOWN")):
        return output
    context = normalized["context"]
    survey, sowing = context.get("survey_date"), context.get("sowing_date")
    stage = (visual.get("stage") or {}).get("code") if visual and visual["crop"] == crop else None
    stage = stage or _stage(normalized)
    plots = list(data.get("yield", {}).values())
    bounds = SAMPLE_BOUNDS[crop]
    # Filled reproductive organs and measured grain mass are prerequisites.
    if survey and stage and stage[0] in "89" and len(plots) >= 5 and all(
        row["date"] == survey and len(row["values"]) == len(bounds)
        and all(low <= value <= high for value, (low, high) in zip(row["values"], bounds))
        for row in plots
    ):
        output["measured_yield_kg_ha"] = round(mean(
            agro_math.yield_kg_ha(row["values"][0], math.prod(row["values"][1:-1]), row["values"][-1])
            for row in plots
        ), 1)
        output["yield_samples"] = len(plots)
    weather = sorted(data.get("weather", {}).values(), key=lambda row: row["date"])
    if weather and sowing and survey and len({(row["source"], row["station"], row["base_c"]) for row in weather}) == 1:
        source = weather[0]["source"]
        gdd_input = {"from": sowing, "to": survey, "base_c": weather[0]["base_c"],
                     "days": [{key: row[key] for key in ("date", "tmin_c", "tmax_c")} for row in weather],
                     "source_sha256": _digest(weather)}
        try:
            gdd, daily_rate = calc._calculate_weather(gdd_input)
        except (ValueError, KeyError, TypeError):
            pass
        else:
            output.update(gdd_c_days=gdd, gdd_base_c=gdd_input["base_c"],
                          weather_scope="field" if source == "метеостанция поля" else "district")
            maturity = data.get("maturity", {}).get("record")
            if (maturity and sowing != survey and stage and stage[0] in "567"
                    and maturity["base"] == gdd_input["base_c"]
                    and 1 <= maturity["gdd_min"] <= maturity["gdd_max"] <= 10000 and daily_rate):
                output["maturity_days"] = list(agro_math.days_to_maturity_range(gdd, maturity, daily_rate))
    item = data.get("economics", {}).get("record")
    if item and sowing and survey and sowing <= item["date"] <= survey and stage and stage[0] in "89" and all(
        0 <= item[key] <= bound
        for key, bound in (("harvest_kg_ha", 30_000), ("sale_rub_t", 1_000_000), ("direct_rub_ha", 2_000_000))
    ):
        output["gross_margin_rub_ha"] = round(item["sale_rub_t"] * item["harvest_kg_ha"] / 1000 - item["direct_rub_ha"], 2)
    return {**output, "origin": "authenticated_client", "input_sha256": _digest(data)} if output else {}


def _digest(value):
    return hashlib.sha256(canonical(value).encode()).hexdigest()


def report_values(case, normalized, data, visual):
    # A private evidence record may replace the same client-reported result.
    # Do not blend different provenance in one unlabelled calculation.
    return calc.load(case, normalized) or results(data, normalized, visual)
