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
import uuid
from datetime import date, datetime, timezone
from decimal import Decimal, InvalidOperation
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from artifact_contracts import (  # noqa: E402
    ArtifactContractError,
    load_extraction,
    load_geo,
    load_reasoning,
    load_score,
    validate_case,
    validate_reasoning,
    validate_score,
)
from i18n.loader import load_lang
from survey_timing import survey_timing_from_mapping
from gaps import ladder
from diagnostic_presentation import diagnostic_status, diagnostic_footer
from field_condition import field_condition
from first_case_treatments import EXPECTED as FIRST_CASE_TREATMENTS, project as project_first_case_treatments
from state_atomicity import (
    AtomicWriteConflict,
    atomic_append_text,
    atomic_write_json,
    atomic_write_text,
    canonical_json_bytes,
    case_operation_lock,
    sha256_bytes,
    sha256_file,
)

HERE = Path(__file__).resolve().parent

FARM_KEYS = ("farm", "field", "area_ha", "sowing_date", "predecessor")
BUILD_INPUT_MANIFEST_SCHEMA = "agro.build-input-manifest/v1.0"
# The accepted first-case extraction records generic seed treatment and NPK,
# but omits the seven named products. Its exact byte identity was reviewed;
# any changed extraction with nonmatching treatment rows fails closed.
FIRST_CASE_ACCEPTED_EXTRACTION_SHA256 = "319d546faae8c65c4351596a8abdb4a4471e5d35a920a090df415076cde0b981"


def _input_row(path: Path, case_dir: Path, *, required: bool) -> dict:
    resolved = path.resolve(strict=False)
    try:
        logical = str(resolved.relative_to(case_dir.resolve()))
        scope = "case"
    except ValueError:
        try:
            logical = str(resolved.relative_to(HERE))
            scope = "release"
        except ValueError:
            logical = resolved.name
            scope = "explicit"
    exists = resolved.is_file()
    if required and not exists:
        raise ArtifactContractError(f"required build input is missing: {logical}")
    schema = None
    if exists and resolved.suffix == ".json":
        try:
            payload = json.loads(resolved.read_text(encoding="utf-8"))
            if isinstance(payload, dict) and isinstance(payload.get("schema"), str):
                schema = payload["schema"]
        except (OSError, UnicodeDecodeError, json.JSONDecodeError):
            schema = "invalid-json"
    return {
        "scope": scope,
        "logical_id": logical,
        "required": required,
        "exists": exists,
        "schema": schema,
        "sha256": sha256_file(resolved) if exists else None,
    }


def _build_input_snapshot(
    case_dir: Path,
    reasoning_path: Path,
    score_path: Path,
    lang: str,
) -> tuple[list[Path], list[dict]]:
    extraction_path = case_dir / "extraction.json"
    extraction = load_extraction(extraction_path)
    inputs: list[tuple[Path, bool]] = [
        (reasoning_path, True),
        (score_path, True),
        (extraction_path, True),
        (case_dir / "geo.json", False),
        (case_dir / "intake.md", False),
        (case_dir / "treatment_history.md", False),
        (case_dir / "agronomic_assessment.json", False),
        (HERE / "refbook" / "VERSION", False),
        (HERE / "i18n" / f"{lang}.yaml", True),
    ]
    seen = {path.resolve(strict=False) for path, _ in inputs}
    for frame in extraction.get("frames", []):
        filename = frame.get("file")
        if not filename or not frame.get("usable", True):
            continue
        photo = case_dir / "photos" / Path(filename).name
        resolved = photo.resolve(strict=False)
        if resolved not in seen:
            inputs.append((photo, False))
            seen.add(resolved)
    paths = [path for path, _ in inputs]
    rows = [_input_row(path, case_dir, required=required) for path, required in inputs]
    return paths, rows


def _recheck_input_snapshot(paths: list[Path], before: list[dict], case_dir: Path) -> None:
    after = [
        _input_row(path, case_dir, required=row["required"])
        for path, row in zip(paths, before, strict=True)
    ]
    if after != before:
        raise AtomicWriteConflict("authoritative build inputs changed during build")


def iso_to_ddmm(value, lang="ru"):
    """Источник правды – ISO YYYY-MM-DD (см. EXTRACTION_2.0.md, п.11.8).
    ДД.ММ.ГГГГ принимается на всякий случай, если вводные просочились как есть.
    Для lang != "ru" отдаём ISO как есть – ДД.ММ без года читается в английском
    документе как MM.DD (обратный порядок), это не формат отображения, а искажение
    даты (поймано на реальном кейсе nut_saratov, мастхед показывал "19.07" в EN)."""
    if not value:
        return None
    if re.fullmatch(r"\d{4}-\d{2}-\d{2}", value):
        if lang != "ru":
            return value
        y, m, d = value.split("-")
        return f"{d}.{m}"
    if re.fullmatch(r"\d{2}\.\d{2}\.\d{4}", value):
        d, m, y = value.split(".")
        return f"{y}-{m}-{d}" if lang != "ru" else f"{d}.{m}"
    return None


def merge_text(v, t):
    parts = []
    if v.get("pro"):
        parts.append(v["pro"].rstrip(".") + ".")
    if v.get("contra"):
        parts.append(t["pro_contra_against"] + " " + v["contra"].rstrip(".") + ".")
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


def build_farm(extraction, t, *, has_owner_treatments: bool = False):
    fc = extraction.get("field_context", {})
    flags = extraction.get("evidence_flags", {})
    if not flags.get("farm_field_identified"):
        missing = t["farm_missing"]
        if has_owner_treatments:
            parts = missing.rsplit(" · ", 1)
            if len(parts) == 2 and parts[1].casefold() == t["farm_label_treatments"].casefold():
                missing = parts[0]
        return {"provided": False, "missing": missing, "note": t["farm_note"], "rows": []}
    rows = []
    for key in FARM_KEYS:
        v = fc.get(key, {}).get("value")
        if v:
            rows.append({"param": t[f"farm_label_{key}"], "value": str(v)})
    treatments = fc.get("treatments") or []
    if treatments:
        rows.append({"param": t["farm_label_treatments"],
                     "value": "; ".join(format_treatment(x) for x in treatments)})
    return {"provided": True, "missing": "", "note": "", "rows": rows}


def owner_treatment_history(case_dir: Path, extraction: dict, lang: str) -> dict | None:
    """Copy only a verified owner projection into the report, never model output.

    The first-case projection already checks the seven approved pairs and
    privacy clearance. Both protected files must still agree at build time.
    """
    history_path = case_dir / "treatment_history.md"
    if not history_path.is_file() or lang != "ru":
        return None
    intake_path = case_dir / "intake.md"
    if not intake_path.is_file():
        raise ArtifactContractError("owner treatment history has no intake source")
    projected, intake_sha = project_first_case_treatments(intake_path.read_bytes(), case_dir.name)
    if history_path.read_bytes() != projected:
        raise ArtifactContractError("owner treatment projection differs from source intake")
    line = projected.decode("utf-8").strip()
    prefix = "обработка семян: "
    if not line.casefold().startswith(prefix):
        raise ArtifactContractError("owner treatment projection has unexpected structure")
    parts = line[len(prefix):].split("; ")
    rows = []
    for part in parts:
        match = re.fullmatch(r"(.+?)\s*[—–]\s*(\d+(?:[.,]\d+)?)\s*л/т", part.strip(), re.I)
        if not match:
            raise ArtifactContractError("owner treatment projection has invalid pair")
        rows.append({"param": match[1].strip(), "value": f"{match[2]} л/т"})
    if [(row["param"], Decimal(row["value"].split()[0].replace(",", "."))) for row in rows] != list(FIRST_CASE_TREATMENTS):
        raise ArtifactContractError("owner treatment projection has unexpected pairs")
    extraction_rows = (extraction.get("field_context") or {}).get("treatments") or []
    if extraction_rows:
        try:
            extracted = [(row["what"].strip(), Decimal(row["value"].strip().lower().removesuffix("л/т").strip().replace(",", "."))) for row in extraction_rows]
        except (KeyError, AttributeError, InvalidOperation):
            extracted = None
        extraction_path = case_dir / "extraction.json"
        accepted_generic = (case_dir.name == "2026-10-20_001" and
                            extraction_path.is_file() and
                            sha256_file(extraction_path) == FIRST_CASE_ACCEPTED_EXTRACTION_SHA256)
        if extracted != list(FIRST_CASE_TREATMENTS) and not accepted_generic:
            raise ArtifactContractError("extraction treatment conflicts with owner source")
    return {
        "provenance": "owner-provided",
        "intake_sha256": intake_sha,
        "projection_sha256": "sha256:" + sha256_file(history_path),
        "items": rows,
    }


MAX_CAPTION = 140


def _photo_src(frame, case_dir, missing: list):
    file = frame.get("file")
    if file:
        p = case_dir / "photos" / Path(file).name
        if p.is_file():
            return p.resolve().as_uri()
        # TASK_polish_queue.md, блок вне очереди (находка A1): раньше файл,
        # упомянутый в extraction.json, но отсутствующий на диске, тихо
        # схлопывался в src: null – к моменту рендера этот случай уже
        # неотличим от «кадр без фото», хотя это реальная дыра в материале
        # (nut_saratov: 4 кадра в extraction.json, ни одного файла в photos/).
        missing.append(file)
        print(f"! кадр {file!r} упомянут в extraction.json, но отсутствует в {case_dir / 'photos'}")
    return None


def build_photos(extraction, case_dir, lang="ru", missing: list | None = None):
    if missing is None:
        missing = []
    # Подписи собираются из extraction.observations[].what – это первый
    # проход, TRANSLATE_2.0.md его не переводит (только reasoning.json,
    # см. i18n/TRANSLATE_2.0.md §2). Расширять перевод на extraction.json –
    # отдельное решение, не принятое; для lang != "ru" подписи осознанно
    # опускаются (кадр остаётся под номером F1/F2), а не остаются кириллицей.
    obs_by_id = {o["id"]: o for o in extraction.get("observations", [])}
    photos = []
    for i, frame in enumerate(extraction.get("frames", []), start=1):
        if not frame.get("usable", True):
            continue
        if lang != "ru":
            photos.append({"id": f"F{i}", "cap": "",
                           "src": _photo_src(frame, case_dir, missing)})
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
        photos.append({"id": f"F{i}", "cap": cap, "src": _photo_src(frame, case_dir, missing)})
    return photos


def _flag_needs_review(case_dir: Path, missing: list) -> None:
    """Отсутствие файла, на который ссылается кейс, должно быть громким –
    не только принт, но и файл-метка в самой папке кейса: intake.py
    (_deliver_once) отказывается доставлять кейс с NEEDS_REVIEW, как
    сейчас отказывается с STUCK. Пишется только для настоящих кейсов
    (cases/<id>/), не для фикстур песочницы experiments/visual-v2/fixtures/,
    у которых нет папки photos/ и марка там не нужна."""
    if not missing or case_dir.parent.name != "cases":
        return
    print(f"! {len(missing)} кадр(ов) отсутствуют в photos/ – {case_dir / 'NEEDS_REVIEW'} создан, "
          f"на доставку клиенту кейс не уйдёт")
    atomic_write_text(case_dir / "NEEDS_REVIEW",
        "кадры из extraction.json отсутствуют в photos/: " + ", ".join(missing) + "\n"
        "заключение собрано с пустыми местами вместо этих фото – на доставку клиенту "
        "не уходит, пока кто-то не разберётся руками (build_case.py)\n")


def _flag_needs_review_date_mismatch(case_dir: Path, appl: dict) -> None:
    """TASK_exif_extract.md, п.4: заявленная и извлечённая из EXIF даты
    расходятся больше чем на сутки – кейс на ручной просмотр, тем же
    механизмом, что и пропавшие кадры (_flag_needs_review выше). Не тот
    же вызов – разные условия, разный текст, но один и тот же файл-метка:
    два действительных случая пометки не должны требовать двух проверок
    от intake.py, поэтому дописывается в уже существующий NEEDS_REVIEW,
    если пропавшие кадры его уже создали."""
    if not appl.get("date_mismatch") or case_dir.parent.name != "cases":
        return
    msg = (f"дата съёмки: заявлено {appl.get('date_survey_claimed')}, по EXIF кадра "
           f"{appl.get('date_survey')} – расхождение больше суток, взято значение из EXIF, "
           f"обе даты видны в заключении – на доставку клиенту не уходит, пока кто-то "
           f"не сверит руками (build_case.py)\n")
    print(f"! расхождение дат больше суток – {case_dir / 'NEEDS_REVIEW'} создан/дополнен, "
          f"на доставку клиенту кейс не уйдёт")
    atomic_append_text(case_dir / "NEEDS_REVIEW", msg)


def _canonical_survey_timing(case_dir: Path, applicability: dict):
    """Возвращает timing из geo.json и не допускает stale score.json.

    Для старых кейсов без geo.json сохраняется прежний путь через applicability
    и extraction fallback в build(). Если geo.json уже создан, score обязан
    нести тот же versioned contract целиком.
    """
    score_timing = survey_timing_from_mapping(applicability)
    geo_path = case_dir / "geo.json"
    if not geo_path.is_file():
        return score_timing
    geo_timing = survey_timing_from_mapping(
        load_geo(geo_path))
    if score_timing.as_json_dict() != geo_timing.as_json_dict():
        raise SystemExit(
            f"score.json timing расходится с canonical {geo_path}: перезапустите "
            f"reasoning/SCORE.py после geo.py")
    return geo_timing


def build_footer(objects, applicability_level, t, *, reasoning=None, extraction=None, score=None):
    status = diagnostic_status(reasoning or {"objects": objects}, extraction, score)
    return diagnostic_footer(status, applicability_level, t)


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


# Решение владельца B2: номер поля можно показать в документе, но он остаётся
# на стороне А. EXTRACTION обязан держать field пустым (EXTRACTION_2.0.md,
# правило 0), поэтому источник здесь ровно один – анкета приёма, и
# происхождение проставляется явно, а не угадывается потребителем.
_FIELD_NOT_STATED = {"", "не заявлено", "не заявлен", "не заявлена", "-", "–"}


def read_field_ref(case_dir):
    intake_path = Path(case_dir) / "intake.md"
    if not intake_path.is_file():
        return None
    for line in intake_path.read_text(encoding="utf-8").splitlines():
        if ":" not in line:
            continue
        key, _, value = line.partition(":")
        if key.strip() != "поле":
            continue
        value = value.strip()
        if value.casefold() in _FIELD_NOT_STATED:
            return None
        return {"value": value, "source": "intake",
                "provenance": "declared_by_sender_server_a"}
    return None


_ANGLES_RE = re.compile(r"^(\d+) ракурса(, нужно 3)?$")


def build_confidence_table(rows, t):
    """rows – score.json.confidence.rows, "name"/"basis" всегда по-русски
    (SCORE.py их не переводит, задача не его). flag – ключ WEIGHTS, добавлен
    в SCORE.py именно для этого лукапа. angles_count – особый случай,
    basis не входит в закрытый список score_basis, разбирается регуляркой."""
    out = []
    for r in rows:
        flag = r.get("flag")
        name = t["score_criterion"].get(flag, r["name"]) if flag else r["name"]
        basis = r["basis"]
        m = _ANGLES_RE.match(basis)
        if m:
            key = "score_basis_angles_low" if m.group(2) else "score_basis_angles_ok"
            basis = t[key].format(n=m.group(1))
        else:
            basis = t["score_basis"].get(basis, basis)
        out.append({**r, "name": name, "basis": basis})
    return out


def build_confidence_ladder(evidence_flags, t, *, score=None):
    """gaps.py.ladder() – флаг/трудозатраты/прирост/итог, языконезависимо.
    Здесь только перевод в отображаемые строки: имя признака – та же
    таблица score_criterion, что уже используют заголовки confidence_table
    (задача 6 english_version), трудозатраты – новый словарь effort_label.
    TASK_screening.md, задача 1: подключение лестницы к разделу «что
    закрывает неопределённость» – аддитивно, само поле gaps (лид и items
    второго прохода) не заменяет, пока это отдельное решение не принято."""
    out = []
    for s in ladder(evidence_flags, score=score):
        out.append({
            "flag": s["flag"],
            "name": t["score_criterion"].get(s["flag"], s["flag"]),
            "effort": t["effort_label"].get(s["effort"], s["effort"]),
            "gain": s["gain"],
            "total_after": s["total_after"],
        })
    return out


def filter_consistency(consistency, objects, protection):
    """REASONING_2.0.md §6 перечисляет ровно шесть проверок в фиксированном
    порядке: 1-3 про вредный объект (культура/яйцекладка/фаза), 4-5 про
    действующее вещество (температура/доступность), 6 – про ложный признак
    повреждения, не завязана на объект вовсе. Модель обязана явно разобрать
    все шесть даже когда объекта нет (CHECK_REASONING.py это требует – проверка
    должна быть НАЗВАНА и её неприменимость проговорена, а не тихо пропущена
    во втором проходе), но читателю показывать «ПРОЙДЕНА: вредный объект против
    типа яйцекладки» в кейсе без единого вредного объекта – нечего (AUDIT3,
    п.8.4: bairamgulovo, кукуруза без объектов, всё равно печатала все шесть).
    Позиция, а не текст заголовка: check переводится задачей 3
    (i18n/TRANSLATE_2.0.md) и по-английски не содержит русских слов."""
    out = []
    for i, c in enumerate(consistency):
        if i < 3 and not objects:
            continue
        if 3 <= i < 5 and not protection:
            continue
        out.append(c)
    return out


def active_protection_rows(protection):
    """Return only rows that carry an actual active-ingredient recommendation."""
    return [
        row for row in protection
        if row.get("ai") is not None and row.get("cls") is not None
    ]


def protection_note_for_report(protection, protection_note):
    """Keep an explicit no-treatment explanation when only a marker carries it."""
    if isinstance(protection_note, str) and protection_note.strip():
        return protection_note
    for row in protection:
        if row.get("ai") is None and row.get("cls") is None:
            return row.get("why", "")
    return protection_note


def build_title(crop_rows, t):
    # crop[].param переводится задачей 3 (TRANSLATE_2.0.md): "Культура" ->
    # "Crop" в EN. Ищем оба варианта, а не жёстко русский – иначе заголовок
    # английского документа теряет культуру и фазу молча.
    by_param = {r["param"]: r["value"] for r in crop_rows}
    crop = (by_param.get("Культура") or by_param.get("Crop") or "").split(",")[0].strip()
    phase = (by_param.get("Фаза") or by_param.get("Growth stage") or "").split(",")[0].strip()
    parts = [p for p in (crop, phase) if p]
    return " · ".join(parts) if parts else t["title_untitled"]


def _urgency_text(level: str, t: dict, case_dir: Path) -> str:
    """TASK_loud_defaults.md, блок B. appl["level"] – не строка от модели,
    её вычисляет reasoning/SCORE.py.applicability() из закрытого набора
    (4 значения); свободные слова от модели сюда не попадают. meta.urgency –
    декоративный однострочный бейдж в шапке документа ("в пределах срока
    применения" / "требует выезда"), не источник истины: реальная
    рекомендация по срокам – verdict.applicability.note, которая тут же
    рядом (appl_note_key) читается без запасного варианта и падает сама,
    если уровня нет в словаре языка. Поэтому неизвестный уровень здесь не
    роняет сборку кейса – достаточно предупредить и подставить самый
    осторожный вариант (тот же текст, что для "недействительно"/
    "не определена": "требует выезда"), не смягчающий картину."""
    key = "urgency_" + level.replace(" ", "_")
    if key in t:
        return t[key]
    fallback = t["urgency_не_определена"]
    print(f"! {case_dir.name}: meta.urgency – неизвестный applicability.level "
          f"{level!r}, нет ключа {key!r} в языковом файле, подставлено "
          f"{fallback!r}")
    return fallback


def build(reasoning, score, case_dir, lang="ru"):
    reasoning = validate_reasoning(reasoning)
    score = validate_score(score)
    extraction_path = case_dir / "extraction.json"
    if not extraction_path.is_file():
        raise SystemExit(f"нет extraction.json в {case_dir}")
    extraction = load_extraction(extraction_path)
    t = load_lang(lang)

    conf = score["confidence"]
    appl = dict(score["applicability"])
    survey_timing = _canonical_survey_timing(case_dir, appl)
    appl_note_key = "appl_note_" + appl["level"].replace(" ", "_")
    lag_days = appl.get("lag_days")
    if lag_days is not None and lag_days < 0:
        # reasoning/SCORE.py: дата съёмки позже даты обращения – уровень
        # «не определена», но причина другая, и документ её называет.
        appl_note_key = "appl_note_дата_позже_обращения"
    appl["note"] = t[appl_note_key].format(lag=lag_days, days=abs(lag_days or 0))

    objects = []
    for o in reasoning.get("objects", []):
        versions = []
        for v in o.get("versions", []):
            v2 = dict(v)
            v2["text"] = merge_text(v, t)
            versions.append(v2)
        o2 = dict(o)
        o2["versions"] = versions
        objects.append(o2)

    timing = extraction.get("timing", {})
    schema = reasoning.get("schema", "")
    prompt_version = schema.split("/")[-1] if "/" in schema else schema

    refbook_version_file = HERE / "refbook" / "VERSION"
    refbook_version = (refbook_version_file.read_text(encoding="utf-8").strip()
                        if refbook_version_file.is_file() else t["refbook_not_specified"])

    missing_photos: list = []
    photos = build_photos(extraction, case_dir, lang, missing_photos)
    _flag_needs_review(case_dir, missing_photos)
    _flag_needs_review_date_mismatch(case_dir, appl)

    # TASK_exif_extract.md, п.4-5: appl["date_survey"]/["lag_days"] –
    # разрешённые reasoning/SCORE.py значения (приоритет EXIF), не сырые
    # timing.* модели – документ обязан показывать ту же дату/лаг, по
    # которым посчитана применимость выше, а не расходящуюся пару.
    # Без geo.json (старый кейс) appl.get("date_survey") пуст – тогда
    # запасной вариант ровно тот, что был всегда. С geo.json запасного
    # варианта нет: дата, не разрешённая кодом (ответ «не знаю»), в документ
    # не подставляется из переноса модели (AUDIT_fable_2026-09-21.md, §3.1).
    resolved_date_survey = survey_timing.resolved_iso
    if resolved_date_survey is None and not (case_dir / "geo.json").is_file():
        resolved_date_survey = timing.get("date_survey", {}).get("value")
    date_survey_claimed_ddmm = (iso_to_ddmm(survey_timing.claimed_iso, lang)
                                 if survey_timing.claimed_iso else None)
    date_mismatch_note = (t["date_mismatch_note"].format(claimed=date_survey_claimed_ddmm)
                           if survey_timing.date_mismatch and date_survey_claimed_ddmm else None)

    reasoning_protection = reasoning.get("protection", [])
    protection = active_protection_rows(reasoning_protection)
    protection_note = protection_note_for_report(
        reasoning_protection, reasoning.get("protection_note", "")
    )
    owner_history = owner_treatment_history(case_dir, extraction, lang)
    return {
        "meta": {
            "case_id": case_dir.name,
            "title": build_title(reasoning.get("crop", []), t),
            "event_type": extraction.get("event_type"),
            "version": "0.1",
            "status": t["status_draft"],
            "date_survey": iso_to_ddmm(resolved_date_survey, lang),
            "date_survey_source": survey_timing.date_survey_source,
            "date_mismatch_note": date_mismatch_note,
            "date_intake": iso_to_ddmm(timing.get("date_intake", {}).get("value"), lang),
            "lag_days": appl.get("lag_days"),
            "urgency": _urgency_text(appl["level"], t, case_dir),
            "executor": t["executor_name"],
            "presenter": read_presenter(case_dir),
            "prompt_version": prompt_version,
            "refbook_version": refbook_version,
            # Признак считает SCORE.py, документ его только показывает
            # (TASK_crop_expansion.md, Р9: статус ставит код, вёрстка печатает).
            "refbook_attached": score.get("refbook_attached"),
            "generated_at": date.today().isoformat() if lang != "ru" else date.today().strftime("%d.%m.%Y"),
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
        "farm": build_farm(extraction, t, has_owner_treatments=owner_history is not None),
        "owner_treatment_history": owner_history,
        "crop": reasoning.get("crop", []),
        "observed": reasoning.get("observed", {}),
        "objects": objects,
        "conflicts": reasoning.get("conflicts", []),
        "consistency": filter_consistency(reasoning.get("consistency", []),
                                           reasoning.get("objects", []),
                                           protection),
        "survey": reasoning.get("survey", []),
        "protection": protection,
        "protection_note": protection_note,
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
        # AUDIT4, дефект 3: extraction.checked_absent/not_checked – доказательство
        # осмотра и дыра осмотра (CLAUDE.md, правило 5) – раньше строились первым
        # проходом, проверялись CHECK_EXTRACTION.py и на этом терялись: build()
        # их не передавал дальше, и путь до документа зависел от того, перескажет
        # ли их своими словами второй проход. Теперь передаются как есть – их
        # присутствие в документе не зависит от модели. Как и подписи фото
        # (build_photos выше) – текст первого прохода, TRANSLATE_2.0.md его не
        # переводит, для lang != "ru" не выводится вовсе, а не остаётся кириллицей.
        "checked_absent": extraction.get("checked_absent", []) if lang == "ru" else [],
        "not_checked": extraction.get("not_checked", []) if lang == "ru" else [],
        "photos": photos,
        "footer": build_footer(reasoning.get("objects", []), appl["level"], t,
                               reasoning=reasoning, extraction=extraction, score=score),
        "confidence_table": build_confidence_table(conf["rows"], t),
        "confidence_ladder": build_confidence_ladder(extraction.get("evidence_flags", {}), t, score=score),
        # R10-H5-B. Статус посева считает код, а не модель: произвольной строке
        # второго прохода здесь доверять нельзя (то же правило, что и для
        # достоверности). Остальные три узла – сквозной перенос проверенного
        # второго прохода, без интерпретации.
        "field_condition": field_condition(extraction, score, reasoning),
        "field_ref": read_field_ref(case_dir),
        "plant_health": reasoning.get("plant_health", []),
        "nutrition": reasoning.get("nutrition", []),
        "agronomy": reasoning.get("agronomy", []),
    }


def build_and_publish(
    case_dir: Path,
    reasoning_path: Path | None = None,
    score_path: Path | None = None,
    lang: str = "ru",
) -> Path:
    """Build from one verified input snapshot and publish it atomically."""
    case_dir = Path(case_dir)
    reasoning_path = reasoning_path or case_dir / "reasoning.json"
    score_path = score_path or case_dir / "score.json"
    out = case_dir / ("case.json" if lang == "ru" else f"case_{lang}.json")
    manifest_path = case_dir / "build_input_manifest.json"
    with case_operation_lock(case_dir):
        expected_sha256 = sha256_file(out) if out.is_file() else None
        expected_manifest_sha256 = (
            sha256_file(manifest_path) if manifest_path.is_file() else None
        )
        input_paths, input_rows = _build_input_snapshot(
            case_dir, reasoning_path, score_path, lang
        )
        reasoning = load_reasoning(reasoning_path)
        score = load_score(score_path)
        case = build(reasoning, score, case_dir, lang)
        validate_case(case, str(out))
        _recheck_input_snapshot(input_paths, input_rows, case_dir)
        atomic_write_json(
            out,
            case,
            expected_sha256=expected_sha256,
            payload_validator=validate_case,
        )
        manifest = {
            "schema": BUILD_INPUT_MANIFEST_SCHEMA,
            "build_id": "build_" + uuid.uuid4().hex,
            "built_at": datetime.now(timezone.utc).isoformat(),
            "language": lang,
            "case_file": out.name,
            "case_sha256": sha256_file(out),
            "input_manifest_hash": sha256_bytes(canonical_json_bytes(input_rows)),
            "inputs": input_rows,
        }
        atomic_write_json(
            manifest_path,
            manifest,
            expected_sha256=expected_manifest_sha256,
        )
    return out


if __name__ == "__main__":
    if len(sys.argv) < 2:
        sys.exit("python build_case.py <папка кейса> [reasoning.json] [score.json] [lang]")
    case_dir_ = Path(sys.argv[1])
    reasoning_path_ = Path(sys.argv[2]) if len(sys.argv) > 2 else case_dir_ / "reasoning.json"
    score_path_ = Path(sys.argv[3]) if len(sys.argv) > 3 else case_dir_ / "score.json"
    lang_ = sys.argv[4] if len(sys.argv) > 4 else "ru"
    try:
        out = build_and_publish(case_dir_, reasoning_path_, score_path_, lang_)
    except ArtifactContractError as exc:
        sys.exit(f"artifact contract error: {exc}")
    except AtomicWriteConflict as exc:
        sys.exit(
            "stale case revision: case output changed while it was being built; "
            f"nothing was overwritten, rerun build_case.py ({exc})"
        )
    print(f"OK -> {out}")
