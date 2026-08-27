#!/usr/bin/env python3
"""Сборка screening_case.json из screening.json + кадров папки кейса.

    python build_screening.py cases/<id>

В отличие от build_case.py здесь нет связки frames.contains <-> observations –
скрининг не знает про мнемонику и слоты (TASK_screening.md, задача 2), поэтому
миниатюры собираются просто из всех файлов cases/<id>/photos/, по имени.

"Кадр выводится миниатюрой. Пустого прямоугольника вместо фото быть не должно
ни при каких условиях: нет кадра – нет скрининга" (TASK_screening.md,
задача 4). Поэтому, в отличие от build_case.py (там нет фото – плейсхолдер
с номером кадра), здесь нет фото – SystemExit: скрининг без кадра не жанр,
а пустая записка, рендерить нечего.

"Определяется" (блок 2, левая колонка) – не текст модели, а то, какие поля
identified оказались не null: список из закрытого словаря (crop/phase),
не свободный текст (совпадает с духом "достоверность считает код" –
здесь тот же принцип применён к перечню того, что распозналось).
"""
import json
import sys
from datetime import date
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from i18n.loader import load_lang
from gaps import ladder

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "reasoning"))
from SCORE import confidence  # noqa: E402

IMG_EXT = {".jpg", ".jpeg", ".png", ".heic", ".webp"}
IDENTIFIED_ORDER = ("crop", "phase")


def build(screening: dict, case_dir: Path, lang: str = "ru") -> dict:
    t = load_lang(lang)

    photos_dir = case_dir / "photos"
    files = sorted(p for p in photos_dir.glob("*") if p.suffix.lower() in IMG_EXT) \
        if photos_dir.is_dir() else []
    if not files:
        raise SystemExit(f"нет фото в {photos_dir} – скрининг без кадра не выпускается")

    identified = screening.get("identified", {})
    determined = [t["identified_label"][key] for key in IDENTIFIED_ORDER
                  if (identified.get(key) or {}).get("value") is not None]

    evidence_flags = screening.get("evidence_flags", {})
    ladder_steps = [{
        "name": t["score_criterion"].get(s["flag"], s["flag"]),
        "effort": t["effort_label"].get(s["effort"], s["effort"]),
        "total_after": s["total_after"],
    } for s in ladder(evidence_flags)]

    crop_value = (identified.get("crop") or {}).get("value")

    return {
        "meta": {
            "case_id": case_dir.name,
            "crop": crop_value or t["crop_not_identified"],
            "generated_at": date.today().isoformat() if lang != "ru" else date.today().strftime("%d.%m.%Y"),
            "executor": t["executor_name"],
        },
        "observed": screening.get("observed", []),
        "determined": determined,
        "cannot_determine": screening.get("cannot_determine", []),
        "next_frames": screening.get("next_frames", []),
        "photos": [{"src": p.resolve().as_uri(), "id": f"F{i}"} for i, p in enumerate(files, start=1)],
        "score_now": confidence(evidence_flags)["score"],
        "ladder": ladder_steps,
    }


if __name__ == "__main__":
    if len(sys.argv) < 2:
        sys.exit("python build_screening.py <папка кейса> [screening.json] [lang]")
    case_dir_ = Path(sys.argv[1])
    screening_path_ = Path(sys.argv[2]) if len(sys.argv) > 2 else case_dir_ / "screening.json"
    lang_ = sys.argv[3] if len(sys.argv) > 3 else "ru"
    screening_ = json.loads(screening_path_.read_text(encoding="utf-8"))
    data = build(screening_, case_dir_, lang_)
    out = case_dir_ / ("screening_case.json" if lang_ == "ru" else f"screening_case_{lang_}.json")
    out.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"OK -> {out}")

    # Скрининг – "ответ за минуту" (TASK_screening.md): одна команда даёт и
    # промежуточный JSON, и готовый PDF, в отличие от build_case.py/render.py
    # основного конвейера, которые нарочно разнесены на два вызова
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "template"))
    from render import render_screening  # noqa: E402
    suffix = "" if lang_ == "ru" else f"_{lang_}"
    pdf_out = case_dir_ / f"screening{suffix}.pdf"
    render_screening(data, str(pdf_out), lang=lang_)
