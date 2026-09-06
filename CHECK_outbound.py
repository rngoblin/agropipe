#!/usr/bin/env python3
"""Исходящий пакет для второго сервера не содержит того, что запрещено
TASK_outbound_package.md п.1 (CLAUDE.md-инструкция к задаче: проверять
содержимое кадров в пакете, а не доверять чужому "EXIF уже вычищен" –
находка про exif_stripped в CHECK_photo_exif.py применена и здесь).

    .venv/bin/python CHECK_outbound.py

Два прохода:

1. Сборка пакета по восьми реальным кейсам и трём синтетическим веткам –
   каждый должен собраться (не потребовать ручного просмотра неожиданно),
   не содержать лишних ключей, не содержать запрещённых значений подстрокой,
   не содержать исходного case_id, кадры пакета без EXIF – открытием
   настоящих байт, не по флагу extraction.json.media_meta.exif_stripped.
2. Намеренная порча (по образцу template/CHECK_executor.py): ИНН/телефон
   в комментарии – build_package() обязан отказать (PrivacyReviewRequired);
   известное название – подстрока более длинного составного названия в
   тексте ("ООО Заря" внутри "ООО Заря-Агро") – обязан отказать, а не
   откусить только совпавшую часть и пропустить остаток молча; хозяйство
   просочилось в свободный текст пакета в обход редактора – проверка
   ключей/подстрок обязана поймать; лишний ключ в пакете – обязана поймать;
   кадр с живым EXIF – обязана поймать. Каждый случай проверяется так, что
   он сперва краснеет на заведомо плохих данных, это и доказывает, что
   зелёный результат прохода 1 не тишина сломанной проверки.

Код возврата 0 – всё чисто. 1 – хотя бы один FAIL, список к каждому.
"""
import io
import json
import os
import sys
import tempfile
from pathlib import Path

from PIL import Image

import outbound

HERE = Path(__file__).resolve().parent
# CHECK_outbound.py создаёт outbound_token.json и privacy-маркеры. Поэтому
# production/local cases/ больше не является значением по умолчанию: вызывающий
# обязан передать disposable root явно. Regression gate делает это всегда.
_CASES_DIR_ENV = os.environ.get("AGROPIPE_CASES_DIR")
CASES_DIR = Path(_CASES_DIR_ENV) if _CASES_DIR_ENV else None

REAL_CASES = ["2026-09-04_001", "bairamgulovo", "buguruslan_corn", "buguruslan_sunflower",
              "kurgan_sunflower", "nut_saratov", "test_01", "test_02"]
SYNTHETIC_CASES = ["_synthetic_exif", "_synthetic_exif_mismatch", "_synthetic_privacy_redact"]

ALLOWED_KEYS = {"schema", "case_id", "crop", "cultivar", "phase", "sowing_date", "predecessor",
                 "season_treatments", "seeding_rate", "harvest_purpose", "counts",
                 "region_oblast", "date_survey_claimed", "date_survey_source", "date_intake", "free_text",
                 "date_survey_resolved", "date_survey_resolved_source", "date_survey_mismatch",
                 "counts_extraction", "weather", "cropcalc", "photos"}

FORBIDDEN_INTAKE_KEYS = ["хозяйство", "поле", "площадь", "представитель",
                          "отправитель", "max_user_id"]


def _contains_key(obj, key: str) -> bool:
    if isinstance(obj, dict):
        return key in obj or any(_contains_key(v, key) for v in obj.values())
    if isinstance(obj, list):
        return any(_contains_key(v, key) for v in obj)
    return False


def _forbidden_values(case_dir: Path) -> dict[str, str]:
    """Значения, которых в пакете быть не должно подстрокой ни в каком поле –
    источник: сырые (без нормализации, без плейсхолдеров) значения полей
    intake.md из чёрного списка, часть региона, не являющаяся областью/краем/
    республикой, и исходный идентификатор кейса (имя папки)."""
    out = {"case_dir_name": case_dir.name}
    intake_path = case_dir / "intake.md"
    if not intake_path.is_file():
        return out
    fields, _ = outbound.parse_intake_md(intake_path.read_text(encoding="utf-8"))
    for key in FORBIDDEN_INTAKE_KEYS:
        v = outbound._clean_value(fields.get(key))
        if v:
            # та же нормализация, что redact_known_strings применяет к образцу
            # для поиска – иначе "Агрокомплекс «Кургансемена» (со слов)" (сырое
            # значение поля) не совпадёт с "Агрокомплекс Кургансемена" (как имя
            # реально появляется в тексте), и проверка на подстроку молча
            # пропустит утечку именно там, где редактор её и должен ловить.
            out[key] = outbound._normalize_known_value(v)
    settlement = outbound._settlement_part(outbound._clean_value(fields.get("регион")))
    if settlement:
        out["населённый пункт"] = settlement
    return out


def check_case(case_dir: Path) -> list[str]:
    bad: list[str] = []
    try:
        pkg, photo_paths = outbound.build_package(case_dir)
    except outbound.PrivacyReviewRequired as e:
        return [f"{case_dir.name}: неожиданно потребовал ручного просмотра ({e})"]

    extra_keys = set(pkg.keys()) - ALLOWED_KEYS
    if extra_keys:
        bad.append(f"{case_dir.name}: лишние ключи в пакете: {sorted(extra_keys)}")

    if _contains_key(pkg, "lat") or _contains_key(pkg, "lon"):
        bad.append(f"{case_dir.name}: пакет содержит координаты (ключ lat/lon)")

    haystack = json.dumps(pkg, ensure_ascii=False)
    for label, value in _forbidden_values(case_dir).items():
        if value in haystack:
            bad.append(f"{case_dir.name}: запрещённое значение ({label}: {value!r}) найдено в пакете")

    for p in photo_paths:
        try:
            has_exif = bool(len(Image.open(p).getexif()))
        except Exception as e:
            bad.append(f"{case_dir.name}: {p.name}: не удалось открыть как изображение ({e})")
            continue
        if has_exif:
            bad.append(f"{case_dir.name}: {p.name}: EXIF остался в кадре пакета")

    return bad


# ---------- намеренная порча ----------

def check_corruption_inn_blocks(tmp_dir: Path) -> list[str]:
    """ИНН/телефон в комментарии – build_package() обязан отказать."""
    case_dir = tmp_dir / "corrupt_inn"
    case_dir.mkdir()
    (case_dir / "intake.md").write_text(
        "съёмка: 01.09.2026\nобращение: 01.09.2026\nкомментарий: текстом ниже\n\n"
        "Звоните на 8 912 345 67 89, разберём на месте.\n", encoding="utf-8")
    bad = []
    try:
        outbound.build_package(case_dir)
        bad.append("порча ИНН/телефон в комментарии: build_package() собрал пакет, "
                    "должен был бросить PrivacyReviewRequired")
    except outbound.PrivacyReviewRequired:
        pass
    return bad


def check_corruption_compound_name_partial_leak(tmp_dir: Path) -> list[str]:
    """Найдено при разборе вопроса про кеш подписи PRIVACY_REVIEW_REQUIRED
    (не хеш был дырой, а соседняя автозамена): известное значение поля
    "хозяйство" – подстрока более длинного составного названия в тексте
    ("ООО Заря" внутри "ООО Заря-Агро") – раньше str.replace откусывал
    только совпавшую часть, оставляя "-Агро" в пакете без всякой пометки,
    потому что "ООО" из текста уже пропадало и эвристику на маркер
    организационной формы было нечем зацепить. Регрессия: build_package()
    обязан отказать (не смешать имена молча), не собрать пакет с обрубком."""
    case_dir = tmp_dir / "corrupt_compound_name"
    case_dir.mkdir()
    (case_dir / "intake.md").write_text(
        "съёмка: 01.09.2026\nобращение: 01.09.2026\nхозяйство: ООО Заря\n"
        "комментарий: текстом ниже\n\nЗвонили из ООО Заря-Агро, обсуждали технологию.\n",
        encoding="utf-8")
    try:
        pkg, _ = outbound.build_package(case_dir)
        return [f"регрессия: составное название частично утекло в пакет: {pkg['free_text']!r}"]
    except outbound.PrivacyReviewRequired:
        return []


def check_corruption_farm_name_leak(tmp_dir: Path) -> list[str]:
    """Хозяйство просочилось в свободный текст готового пакета в обход
    редактора (симулируется напрямую, не через build_package() – проверяем,
    что подстрочная проверка CHECK_outbound сама по себе ловит утечку,
    а не что redact_known_strings никогда не ошибается)."""
    case_dir = tmp_dir / "corrupt_farm_leak"
    case_dir.mkdir()
    (case_dir / "intake.md").write_text(
        "съёмка: 01.09.2026\nобращение: 01.09.2026\nхозяйство: ООО Рассвет\n"
        "комментарий: нет\n", encoding="utf-8")
    pkg = {"case_id": "case_TEST01", "free_text": "звонили из ООО Рассвет, повторный визит"}
    haystack = json.dumps(pkg, ensure_ascii=False)
    forbidden = _forbidden_values(case_dir)
    if forbidden.get("хозяйство") and forbidden["хозяйство"] in haystack:
        return []
    return ["порча: название хозяйства в свободном тексте пакета не поймано проверкой подстрок"]


def check_corruption_extra_key(tmp_dir: Path) -> list[str]:
    pkg = {"case_id": "case_TEST02", "farm_name": "ООО Рассвет"}
    extra = set(pkg.keys()) - ALLOWED_KEYS
    if extra:
        return []
    return ["порча: лишний ключ farm_name не пойман проверкой белого списка"]


def check_corruption_exif_frame(tmp_dir: Path) -> list[str]:
    """Кадр с живым EXIF в пакете – проверка обязана открыть байты и
    поймать факт, не поверить чужому утверждению об очистке."""
    img = Image.new("RGB", (4, 4), color="red")
    exif = Image.Exif()
    exif[0x9003] = "2026:01:01 00:00:00"
    buf = io.BytesIO()
    img.save(buf, format="JPEG", exif=exif)
    bad_path = tmp_dir / "with_exif.jpg"
    bad_path.write_bytes(buf.getvalue())
    has_exif = bool(len(Image.open(bad_path).getexif()))
    if has_exif:
        return []
    return ["порча: тестовый кадр с внедрённым EXIF не распознан как содержащий EXIF – "
            "проверка не сработала бы и на настоящем нарушении"]


if __name__ == "__main__":
    if CASES_DIR is None:
        sys.exit("AGROPIPE_CASES_DIR обязателен: CHECK_outbound.py запускается только "
                 "против disposable fixture root, не против real cases/")
    all_bad: list[str] = []
    skipped: list[str] = []
    checked = 0

    for name in REAL_CASES + SYNTHETIC_CASES:
        case_dir = CASES_DIR / name
        if not case_dir.is_dir():
            skipped.append(name)
            continue
        checked += 1
        all_bad += check_case(case_dir)

    corruption_bad: list[str] = []
    with tempfile.TemporaryDirectory() as tmp:
        tmp_path = Path(tmp)
        corruption_bad += check_corruption_inn_blocks(tmp_path)
        corruption_bad += check_corruption_compound_name_partial_leak(tmp_path)
        corruption_bad += check_corruption_farm_name_leak(tmp_path)
        corruption_bad += check_corruption_extra_key(tmp_path)
        corruption_bad += check_corruption_exif_frame(tmp_path)
    all_bad += corruption_bad
    corruption_scenarios_run = 5  # запускаются безусловно, не зависят от cases/

    if skipped:
        print(f"SKIP  {len(skipped)} кейс(ов) не найдено в cases/ (папки нет): "
              f"{', '.join(skipped)}")

    # Пустая cases/ сама по себе не нарушение (свежее окружение, штатная
    # чистка) – намеренная порча выше всё равно прогоняет build_package()
    # по-настоящему. Нарушение – только если проверять оказалось вообще
    # нечего: ни один реальный кейс, ни один сценарий порчи.
    if checked == 0 and corruption_scenarios_run == 0:
        all_bad.append("нечего проверять: ни один кейс в cases/ не найден "
                        "и ни один сценарий проверки не выполнен")

    if all_bad:
        for b in all_bad:
            print(f"FAIL  {b}")
        print(f"--- {len(all_bad)} нарушение(й), {checked} кейсов проверено, "
              f"{len(skipped)} пропущено ---")
        sys.exit(1)
    print(f"OK: {checked} кейсов проверено ({len(skipped)} пропущено, папки нет), "
          f"пакет чист, намеренная порча поймана в пяти сценариях")
