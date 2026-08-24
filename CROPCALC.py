#!/usr/bin/env python3
"""Ориентир урожайности. Считает код, не модель.

    python CROPCALC.py extraction.json cropcalc.json

Класс B (SPEC_full_diagnostics.md, §5). Формула одна для всех культур после
приведения к общему виду: масса зерна с растения = число_зёрен_на_растение
× масса_1000 / 1000 (г); масса с гектара = масса с растения × густоту
(раст/м²) × 10000 (м²/га) / 1000 (г->кг). После сокращения:

    урожайность (кг/га) = густота × число_зёрен_на_растение × масса_1000 / 100

"число зёрен на растение" – один подсчёт (подсолнечник: озернённость корзинки;
колосовые: зёрен в колосе) либо произведение двух (кукуруза: рядов зерна
× зёрен в ряду). Единственная культура без прямого подсчёта густоты –
колосовые, там вместо неё продуктивных стеблей/м² – тот же множитель по
смыслу и по месту в формуле.

Не подсчитан хоть один обязательный компонент – протокол недостающих
подсчётов, а не число (SPEC §5, §8). Компоненты ищутся в extraction.counts[]
по machine-readable metric; для counts с metric == "иное" – резервный
словарь подстрок по человеческому what (FALLBACK_KEYWORDS).

Масса 1000 – отдельный случай, единственный компонент, который нельзя ни
сфотографировать, ни измерить линейкой. Три источника по приоритету:
  1. counts[] с metric == "масса_1000" и source == "photo" – взвешена и
     показана на кадре, никакой оговорки не требует.
  2. counts[] с metric == "масса_1000" и source in (voice, text) – названа
     со слов, оговорка "принята по паспорту, не взвешена".
  3. refbook/mass_1000.json по культуре и гибриду, если справочник вообще
     существует (пока нет – см. TAILS.md, очередь 3) – та же оговорка.
Не нашлась ни в одном из трёх – компонент отсутствует, расчёт не выполняется.

Диапазон ±15% – условная пометка, не выведена из погрешностей компонентов.
У нас нет эмпирических данных о дисперсии ни одного из измерений, а вывести
диапазон из "предполагаемых" погрешностей компонентов – то же угадывание
с видом расчёта, от которого предостерегает SPEC §1, только применённое
к границам, а не к самому числу. Единственная неопределённость, которую
можно назвать не гадая – измерение сделано в одной точке поля, а не по
сетке проб, и это первой строкой уходит в assumptions.
"""
import json
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent

CEREALS = {"пшеница", "ячмень", "рожь", "овёс", "тритикале", "полба"}

# метрики, которые формула берёт напрямую из counts[]; масса_1000 обрабатывается
# отдельно через mass_1000() из-за собственной трёхуровневой логики источников
REQUIRED = {
    "подсолнечник": ["густота", "озернённость"],
    "кукуруза":     ["густота", "рядов_зерна", "зёрен_в_ряду"],
    "колосовые":    ["продуктивных_стеблей", "зёрен_в_колосе"],
}

FORMULA_TEXT = {
    "подсолнечник": "густота × озернённость корзинки × масса 1000 / 100",
    "кукуруза":     "густота × рядов зерна × зёрен в ряду × масса 1000 / 100",
    "колосовые":    "продуктивных стеблей × зёрен в колосе × масса 1000 / 100",
}

MISSING_LABELS = {
    "густота": "густота стояния",
    "озернённость": "озернённость корзинки",
    "рядов_зерна": "число рядов зерна",
    "зёрен_в_ряду": "зёрен в ряду",
    "продуктивных_стеблей": "продуктивных стеблей на м²",
    "зёрен_в_колосе": "зёрен в колосе",
    "масса_1000": "масса 1000 зёрен/семян",
}

# резервный путь только для counts с metric == "иное" – закрытый словарь
# в extraction.counts[].metric первичен, подстроки подстраховывают то, что
# первый проход не смог классифицировать (EXTRACTION_2.0.md, §11, п.9)
FALLBACK_KEYWORDS = {
    "густота": ["густот"],
    "озернённость": ["озернённост", "семянок"],
    "рядов_зерна": ["ряд"],       # проверяется после исключения "в ряду"
    "зёрен_в_ряду": ["в ряду"],
    "продуктивных_стеблей": ["продуктивных стебл", "стеблей"],
    "зёрен_в_колосе": ["в колосе"],
    "масса_1000": ["масса", "1000", "тысяч"],
}

RANGE_PCT = 0.15


def crop_family(crop_value) -> str | None:
    v = (crop_value or "").lower()
    if "подсолнечник" in v:
        return "подсолнечник"
    if "кукуруз" in v:
        return "кукуруза"
    if any(c in v for c in CEREALS):
        return "колосовые"
    return None


def _by_metric(counts: list, metric: str) -> dict | None:
    for c in counts:
        if c.get("metric") == metric and c.get("value") is not None:
            return c
    return None


def _by_keyword_fallback(counts: list, metric: str) -> dict | None:
    for c in counts:
        if c.get("metric") != "иное" or c.get("value") is None:
            continue
        what = (c.get("what") or "").lower()
        if metric == "рядов_зерна" and "в ряду" in what:
            continue  # это зёрен_в_ряду, не рядов_зерна – проверяем первым
        if any(k in what for k in FALLBACK_KEYWORDS.get(metric, [])):
            return c
    return None


def find_component(counts: list, metric: str) -> dict | None:
    return _by_metric(counts, metric) or _by_keyword_fallback(counts, metric)


def mass_1000(extraction: dict) -> tuple:
    """Три источника по приоритету. Возвращает (value, assumption | None)."""
    counts = extraction.get("counts", [])
    c = find_component(counts, "масса_1000")
    if c is not None:
        if c.get("source") == "photo":
            return float(c["value"]), None
        return float(c["value"]), "масса 1000 принята по паспорту, не взвешена"

    cultivar = extraction.get("identification", {}).get("cultivar", {}).get("value")
    fam = crop_family(extraction.get("identification", {}).get("crop", {}).get("value"))
    refbook_path = HERE / "refbook" / "mass_1000.json"
    if cultivar and fam and refbook_path.is_file():
        table = json.loads(refbook_path.read_text(encoding="utf-8"))
        v = table.get(fam, {}).get(cultivar)
        if v is not None:
            return float(v), f"масса 1000 принята по паспорту гибрида «{cultivar}», не взвешена"

    return None, None


def calc(extraction: dict) -> dict:
    crop_id = extraction.get("identification", {}).get("crop", {})
    fam = crop_family(crop_id.get("value"))
    counts = extraction.get("counts", [])

    if fam is None:
        return {
            "schema": "agro.cropcalc/v1.0",
            "crop_family": None,
            "yield": {
                "status": "не_построено",
                "range_kg_ha": None,
                "components": [],
                "missing": [],
                "assumptions": [],
                "formula": None,
                "note": (f"формула урожайности для культуры «{crop_id.get('value')}» "
                         f"не построена: SPEC_full_diagnostics.md §5 определяет её только "
                         f"для подсолнечника, кукурузы и колосовых"),
            },
        }

    found = {m: find_component(counts, m) for m in REQUIRED[fam]}
    missing_metrics = [m for m, c in found.items() if c is None]

    mass, mass_assumption = mass_1000(extraction)
    if mass is None:
        missing_metrics.append("масса_1000")

    components = [
        {"metric": m, "what": c["what"], "value": c["value"], "unit": c.get("unit"), "source": c.get("source")}
        for m, c in found.items() if c is not None
    ]

    if missing_metrics:
        return {
            "schema": "agro.cropcalc/v1.0",
            "crop_family": fam,
            "yield": {
                "status": "протокол",
                "range_kg_ha": None,
                "components": components,
                "missing": [MISSING_LABELS[m] for m in missing_metrics],
                "assumptions": [],
                "formula": FORMULA_TEXT[fam],
                "note": ("не хватает подсчётов: " + ", ".join(MISSING_LABELS[m] for m in missing_metrics)
                          + " – без них ориентир урожайности не считается"),
            },
        }

    density = float(found["густота"]["value"]) if fam != "колосовые" \
        else float(found["продуктивных_стеблей"]["value"])
    if fam == "подсолнечник":
        per_plant = float(found["озернённость"]["value"])
    elif fam == "кукуруза":
        per_plant = float(found["рядов_зерна"]["value"]) * float(found["зёрен_в_ряду"]["value"])
    else:
        per_plant = float(found["зёрен_в_колосе"]["value"])

    y = density * per_plant * mass / 100
    low, high = round(y * (1 - RANGE_PCT)), round(y * (1 + RANGE_PCT))

    assumptions = [
        "замер сделан в одной точке поля, не по сетке проб",
        "протокол сужения: пять рамок по диагонали поля вместо одной снизят разброс",
        f"диапазон ±{int(RANGE_PCT * 100)}% – условный ориентир, не выведен из погрешностей "
        f"компонентов, требует калибровки по фактическим уборкам",
    ]
    if mass_assumption:
        assumptions.append(mass_assumption)

    components.append({"metric": "масса_1000", "what": "масса 1000", "value": mass,
                        "unit": "г", "source": "cropcalc"})

    return {
        "schema": "agro.cropcalc/v1.0",
        "crop_family": fam,
        "yield": {
            "status": "рассчитан",
            "range_kg_ha": [low, high],
            "components": components,
            "missing": [],
            "assumptions": assumptions,
            "formula": FORMULA_TEXT[fam],
            "note": "",
        },
    }


if __name__ == "__main__":
    if len(sys.argv) < 2:
        sys.exit("python CROPCALC.py extraction.json [cropcalc.json]")
    extraction_ = json.loads(Path(sys.argv[1]).read_text(encoding="utf-8"))
    result = calc(extraction_)
    y = result["yield"]
    if y["status"] == "рассчитан":
        print(f"урожайность  {y['range_kg_ha'][0]}-{y['range_kg_ha'][1]} кг/га · {result['crop_family']}",
              file=sys.stderr)
    else:
        print(f"урожайность  {y['status']} · {y.get('note', '')}", file=sys.stderr)
    out = json.dumps(result, ensure_ascii=False, indent=2)
    if len(sys.argv) > 2:
        Path(sys.argv[2]).write_text(out, encoding="utf-8")
    else:
        print(out)
