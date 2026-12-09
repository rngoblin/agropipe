"""Provider-independent CROPCALC arithmetic shared by both diagnostic paths."""


def yield_kg_ha(density, kernels_per_unit, thousand_grain_g):
    return density * kernels_per_unit * thousand_grain_g / 100


def _daily_mean(d: dict) -> float:
    return (d["tmax_c"] + d["tmin_c"]) / 2


def gdd_accumulated(weather: dict, base_temp_c: float) -> float | None:
    if not weather.get("complete"):
        return None
    return round(sum(max(0.0, _daily_mean(d) - base_temp_c) for d in weather["days"]), 1)


def last_decade_rate(weather: dict, base_temp_c: float) -> float | None:
    days = sorted(weather.get("days", []), key=lambda d: d["date"])[-10:]
    if len(days) < 10:
        return None
    return round(sum(max(0.0, _daily_mean(d) - base_temp_c) for d in days) / 10, 2)


def days_to_maturity_range(gdd_now: float, group: dict, daily_rate: float) -> tuple | None:
    if daily_rate <= 0:
        return None
    lo = max(0, round((group["gdd_min"] - gdd_now) / daily_rate))
    hi = max(0, round((group["gdd_max"] - gdd_now) / daily_rate))
    return (min(lo, hi), max(lo, hi))
