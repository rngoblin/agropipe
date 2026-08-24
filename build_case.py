#!/usr/bin/env python3
"""Сборка case.json из reasoning.json + score.json + папки кейса.

    python build_case.py cases/nut_saratov

reasoning.json и score.json по умолчанию берутся из этой же папки кейса;
пути можно переопределить вторым и третьим аргументом.

Достоверность и таблица весов – из score.json. Подписи к фотографиям –
из extraction.json внутри папки кейса (связка frames.contains <-> observations,
см. EXTRACTION_2.0.md п.3), сами файлы кадров ищутся в подпапке photos/ по
имени файла из frames[].file. Поле meta.presenter – из intake.md, ключ
«представитель». Всё остальное – из reasoning.json. Ключи meta, farm, footer
в схему reasoning не входят и reasoning их не пишет – код достраивает их сам,
без ручного ввода.
"""
import json
import re
import sys
from datetime import date
from pathlib import Path

HERE = Path(__file__).resolve().parent

EXECUTOR = "ООО «Пестициды РУ»"

FARM_MISSING = ("Хозяйство · ИНН · контактное лицо · поле и его номер · площадь, га · "
                 "сорт · дата и норма сева · предшественник · обработки сезона")
FARM_NOTE = ("Заполняется до выпуска финальной версии. "
             "До заполнения экономический расчёт невозможен.")
FARM_LABELS = {
    "farm": "Хозяйство", "field": "Поле", "area_ha": "Площадь, га",
    "sowing_date": "Дата сева", "predecessor": "Предшественник",
}

URGENCY = {
    "актуально": "в пределах срока применения",
    "справочно": "требует подтверждения выездом",
    "недействительно": "требует выезда",
    "не определена": "требует выезда",
}


def iso_to_ddmm(value):
    """Источник правды – ISO YYYY-MM-DD (см. EXTRACTION_2.0.md, п.11.8).
    ДД.ММ.ГГГГ принимается на всякий случай, если вводные просочились как есть."""
    if not value:
        return None
    if re.fullmatch(r"\d{4}-\d{2}-\d{2}", value):
        y, m, d = value.split("-")
        return f"{d}.{m}"
    if re.fullmatch(r"\d{2}\.\d{2}\.\d{4}", value):
        d, m, y = value.split(".")
        return f"{d}.{m}"
    return None


def merge_text(v):
    parts = []
    if v.get("pro"):
        parts.append(v["pro"].rstrip(".") + ".")
    if v.get("contra"):
        parts.append("Против: " + v["contra"].rstrip(".") + ".")
    return " ".join(parts)


def format_treatment(t):
    """Обработка сезона – человеческий текст, не Python-репр объекта."""
    if not isinstance(t, dict):
        return str(t)
    what = (t.get("what") or "").strip()
    val = (t.get("value") or "").strip()
    text = f"{what}: {val}" if what and val else (what or val)
    if t.get("note"):
        text += f" ({t['note']})"
    return text


def build_farm(extraction):
    fc = extraction.get("field_context", {})
    flags = extraction.get("evidence_flags", {})
    if not flags.get("farm_field_identified"):
        return {"provided": False, "missing": FARM_MISSING, "note": FARM_NOTE, "rows": []}
    rows = []
    for key, label in FARM_LABELS.items():
        v = fc.get(key, {}).get("value")
        if v:
            rows.append({"param": label, "value": str(v)})
    treatments = fc.get("treatments") or []
    if treatments:
        rows.append({"param": "Обработки сезона", "value": "; ".join(format_treatment(t) for t in treatments)})
    return {"provided": True, "missing": "", "note": "", "rows": rows}


MAX_CAPTION = 140


def build_photos(extraction, case_dir):
    obs_by_id = {o["id"]: o for o in extraction.get("observations", [])}
    photos = []
    for i, frame in enumerate(extraction.get("frames", []), start=1):
        if not frame.get("usable", True):
            continue
        cap_parts = [obs_by_id[oid]["what"] for oid in frame.get("contains", []) if oid in obs_by_id]
        kept, total = [], 0
        for part in cap_parts:
            if kept and total + len(part) > MAX_CAPTION:
                break
            kept.append(part)
            total += len(part)
        cap = "; ".join(kept)
        if len(kept) < len(cap_parts):
            cap += "…"
        if cap:
            cap = cap[0].upper() + cap[1:]
        src = None
        file = frame.get("file")
        if file:
            p = case_dir / "photos" / Path(file).name
            if p.is_file():
                src = p.resolve().as_uri()
        photos.append({"id": f"F{i}", "cap": cap, "src": src})
    return photos


def build_footer(objects, applicability_level):
    clauses = ["Составлено по фотоматериалу без выезда"]
    established = [o for o in objects if o.get("versions") and o["versions"][0]["p"] >= 50]
    if not established:
        clauses.append("вид ни по одному объекту не определён")
    elif len(established) == len(objects):
        clauses.append("вид определён по всем объектам")
    else:
        clauses.append("вид определён не по всем объектам")
    if applicability_level != "актуально":
        clauses.append("рекомендации условны")
        clauses.append("документ не является основанием для назначения обработки")
    return " · ".join(clauses)


def read_presenter(case_dir):
    intake_path = case_dir / "intake.md"
    if not intake_path.is_file():
        return ""
    for line in intake_path.read_text(encoding="utf-8").splitlines():
        if ":" not in line:
            continue
        key, _, value = line.partition(":")
        if key.strip() == "представитель":
            value = value.strip()
            return "" if value in ("", "не заявлено") else value
    return ""


def build_title(crop_rows):
    by_param = {r["param"]: r["value"] for r in crop_rows}
    crop = by_param.get("Культура", "").split(",")[0].strip()
    phase = by_param.get("Фаза", "").split(",")[0].strip()
    parts = [p for p in (crop, phase) if p]
    return " · ".join(parts) if parts else "Без названия"


def build(reasoning, score, case_dir):
    extraction_path = case_dir / "extraction.json"
    if not extraction_path.is_file():
        raise SystemExit(f"нет extraction.json в {case_dir}")
    extraction = json.loads(extraction_path.read_text(encoding="utf-8"))

    conf = score["confidence"]
    appl = score["applicability"]

    objects = []
    for o in reasoning.get("objects", []):
        versions = []
        for v in o.get("versions", []):
            v2 = dict(v)
            v2["text"] = merge_text(v)
            versions.append(v2)
        o2 = dict(o)
        o2["versions"] = versions
        objects.append(o2)

    timing = extraction.get("timing", {})
    schema = reasoning.get("schema", "")
    prompt_version = schema.split("/")[-1] if "/" in schema else schema

    refbook_version_file = HERE / "refbook" / "VERSION"
    refbook_version = (refbook_version_file.read_text(encoding="utf-8").strip()
                        if refbook_version_file.is_file() else "не указан")

    return {
        "meta": {
            "case_id": case_dir.name,
            "title": build_title(reasoning.get("crop", [])),
            "event_type": extraction.get("event_type"),
            "version": "0.1",
            "status": "черновик",
            "date_survey": iso_to_ddmm(timing.get("date_survey", {}).get("value")),
            "date_intake": iso_to_ddmm(timing.get("date_intake", {}).get("value")),
            "lag_days": timing.get("lag_days"),
            "urgency": URGENCY.get(appl["level"], "требует выезда"),
            "executor": EXECUTOR,
            "presenter": read_presenter(case_dir),
            "prompt_version": prompt_version,
            "refbook_version": refbook_version,
            "generated_at": date.today().strftime("%d.%m.%Y"),
        },
        "verdict": {
            "diagnosis": reasoning["verdict"]["diagnosis"],
            "confidence": conf["score"],
            "confidence_band": conf["band"],
            "risk": reasoning["verdict"]["risk"],
            "action": reasoning["verdict"]["action"],
            "window": reasoning["verdict"]["window"],
            "applicability": appl,
        },
        "farm": build_farm(extraction),
        "crop": reasoning.get("crop", []),
        "observed": reasoning.get("observed", {}),
        "objects": objects,
        "conflicts": reasoning.get("conflicts", []),
        "consistency": reasoning.get("consistency", []),
        "survey": reasoning.get("survey", []),
        "protection": reasoning.get("protection", []),
        "protection_note": reasoning.get("protection_note", ""),
        "technology": reasoning.get("technology", []),
        "donts": reasoning.get("donts", []),
        "gaps": reasoning.get("gaps", {}),
        "economics": reasoning.get("economics", {}),
        "client_note": reasoning.get("client_note", []),
        "not_damage": reasoning.get("not_damage", {}),
        "quality_protocol": reasoning.get("quality_protocol", []),
        "yield_potential": reasoning.get("yield_potential", {}),
        "vegetation": reasoning.get("vegetation", {}),
        "harvest_readiness": reasoning.get("harvest_readiness", {}),
        "photos": build_photos(extraction, case_dir),
        "footer": build_footer(reasoning.get("objects", []), appl["level"]),
        "confidence_table": conf["rows"],
    }


if __name__ == "__main__":
    if len(sys.argv) < 2:
        sys.exit("python build_case.py <папка кейса>")
    case_dir_ = Path(sys.argv[1])
    reasoning_path_ = Path(sys.argv[2]) if len(sys.argv) > 2 else case_dir_ / "reasoning.json"
    score_path_ = Path(sys.argv[3]) if len(sys.argv) > 3 else case_dir_ / "score.json"
    reasoning_ = json.loads(reasoning_path_.read_text(encoding="utf-8"))
    score_ = json.loads(score_path_.read_text(encoding="utf-8"))
    case = build(reasoning_, score_, case_dir_)
    out = case_dir_ / "case.json"
    out.write_text(json.dumps(case, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"OK -> {out}")
