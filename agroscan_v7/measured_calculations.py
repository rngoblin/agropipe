"""Opt-in calculations from a private, case- and input-bound evidence record."""

from datetime import date, timedelta
from decimal import Decimal
import hashlib
import math
import os
from pathlib import Path
import re
import stat

from . import agro_math
from .provider import strict_json
from .store import canonical

FLAG = "AGROSCAN_V7_MEASURED_EVIDENCE_DIR"
LEGACY_FLAG = "AGROSCAN_V7_MEASUREMENT_DIR"
SCHEMA = "agro.v7.measured-agronomy/v1"
YIELD_FIELDS = {
    "winter_wheat": ("productive_stems_m2", "kernels_per_spike"),
    "corn": ("plants_m2", "rows_per_ear", "kernels_per_row"),
    "sunflower": ("plants_m2", "seeds_per_head"),
}
SHA256 = re.compile(r"[a-f0-9]{64}")


def input_digest(normalized):
    value = {"crop": normalized["crop"], "context": normalized["context"],
             "photos": [item["source_sha256"] for item in normalized["images"]]}
    return hashlib.sha256(canonical(value).encode()).hexdigest()


def _number(value, low, high):
    if type(value) not in (int, float) or not low <= value <= high or not math.isfinite(value):
        raise ValueError("invalid_measurement")
    return value


def _keys(data, expected):
    if not isinstance(data, dict) or set(data) != set(expected):
        raise ValueError("measurement_fields")


def _day(value):
    parsed = date.fromisoformat(value)
    if parsed.isoformat() != value:
        raise ValueError("measurement_date")
    return parsed


def _calculate_yield(crop, saved):
    metrics = YIELD_FIELDS[crop]
    _keys(saved, (*metrics, "thousand_grain_g", "samples", "evidence_sha256"))
    if not SHA256.fullmatch(saved["evidence_sha256"]):
        raise ValueError("measurement_source")
    if type(saved["samples"]) is not int or saved["samples"] < 5:
        raise ValueError("measurement_sample")
    density, *kernels = (_number(saved[key], 0.01, 10000) for key in metrics)
    mass = _number(saved["thousand_grain_g"], 0.01, 2000)
    return round(agro_math.yield_kg_ha(density, math.prod(kernels), mass), 1)


def _calculate_weather(saved):
    _keys(saved, ("from", "to", "base_c", "days", "source_sha256"))
    start, end = _day(saved["from"]), _day(saved["to"])
    if not SHA256.fullmatch(saved["source_sha256"]) or not 0 <= (end-start).days < 366:
        raise ValueError("weather_source")
    rows = saved["days"]
    if not isinstance(rows, list) or len(rows) != (end-start).days + 1:
        raise ValueError("weather_coverage")
    for day, row in enumerate(rows):
        _keys(row, ("date", "tmin_c", "tmax_c"))
        if _day(row["date"]) != start + timedelta(days=day):
            raise ValueError("weather_coverage")
        if _number(row["tmin_c"], -60, 60) > _number(row["tmax_c"], -60, 60):
            raise ValueError("weather_order")
    base = _number(saved["base_c"], 0, 25)
    weather = {"complete": True, "days": rows}
    return agro_math.gdd_accumulated(weather, base), agro_math.last_decade_rate(weather, base)


def evaluate(record, case, normalized):
    _keys(record, ("schema", "case", "input_sha256", "crop", "measurements"))
    crop = normalized["crop"]
    if (record["schema"] != SCHEMA or record["case"] != case or record["input_sha256"] != input_digest(normalized)
            or record["crop"] != crop or crop not in YIELD_FIELDS):
        raise ValueError("measurement_binding")
    data = record["measurements"]
    if not isinstance(data, dict) or data.keys() - {"yield", "weather", "maturity", "economics"}:
        raise ValueError("measurement_fields")
    result = {}
    if "yield" in data:
        result["measured_yield_kg_ha"] = _calculate_yield(crop, data["yield"])
    if "weather" in data:
        dates = normalized["context"]
        if (dates.get("sowing_date"), dates.get("survey_date")) != (data["weather"].get("from"), data["weather"].get("to")):
            raise ValueError("weather_case_dates")
        gdd, daily_rate = _calculate_weather(data["weather"])
        result["gdd_c_days"] = gdd
        if "maturity" in data:
            group = data["maturity"]
            _keys(group, ("gdd_min", "gdd_max", "reference_sha256"))
            if (not SHA256.fullmatch(group["reference_sha256"])
                    or _number(group["gdd_min"], 1, 10000) > _number(group["gdd_max"], 1, 10000)):
                raise ValueError("maturity_reference")
            if daily_rate:
                result["maturity_days"] = list(agro_math.days_to_maturity_range(gdd, group, daily_rate))
    if "economics" in data:
        item = data["economics"]
        _keys(item, ("sale_rub_t", "direct_rub_ha", "harvest_kg_ha", "source_sha256"))
        if not SHA256.fullmatch(item["source_sha256"]):
            raise ValueError("economics_source")
        price, cost, harvest = (Decimal(str(_number(item[key], 0, 10_000_000)))
                                for key in ("sale_rub_t", "direct_rub_ha", "harvest_kg_ha"))
        result["gross_margin_rub_ha"] = float(round(price * harvest / 1000 - cost, 2))
    return result


def _checked_file(path, limit):
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, "rb") as stream:
        info = os.fstat(stream.fileno())
        if not stat.S_ISREG(info.st_mode) or info.st_mode & 0o077:
            raise ValueError("measurement_file_permissions")
        raw = stream.read(limit + 1)
    if len(raw) > limit:
        raise ValueError("measurement_file_size")
    return raw


def load(case, normalized):
    canonical_root, legacy_root = os.getenv(FLAG), os.getenv(LEGACY_FLAG)
    if canonical_root and legacy_root and canonical_root != legacy_root:
        return {}
    root = canonical_root or legacy_root
    if not root or not re.fullmatch(r"[a-f0-9]{32}", case):
        return {}
    # Deployment operators control the directory. MAX text and model outputs
    # cannot write records or change their expected digest.
    path = Path(root)
    if (not path.is_absolute() or path.resolve() != path or
            not path.is_dir() or path.stat().st_mode & 0o077):
        return {}
    try:
        manifest = _checked_file(path / (case + ".sha256"), 65)
        raw = _checked_file(path / (case + ".json"), 160_000)
        digest = hashlib.sha256(raw).hexdigest()
        if manifest.strip() != digest.encode("ascii"):
            return {}
        record = strict_json(raw)
        calculated = evaluate(record, case, normalized)
        sources = path / "sources"
        if not calculated or sources.resolve() != sources or sources.stat().st_mode & 0o077:
            return {}
        for group in record["measurements"].values():
            for key, expected in group.items():
                if key.endswith("_sha256"):
                    if not SHA256.fullmatch(expected):
                        return {}
                    evidence = _checked_file(sources / expected, 2_000_000)
                    if hashlib.sha256(evidence).hexdigest() != expected:
                        return {}
        return {**calculated, "source_sha256": digest}
    except (OSError, ValueError, TypeError, KeyError, OverflowError):
        return {}
