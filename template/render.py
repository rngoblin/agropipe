#!/usr/bin/env python3
"""Сборка клиентского A4 отчёта из case.json.

    python render.py case.json [output_dir] [--with-legacy]

По умолчанию публикует только одностраничный клиентский PDF. Полное
заключение и лист решения доступны через явный --with-legacy; они используют
тот же case.json, без дополнительного вызова модели.

Лимит страниц мягкий: цель 6, ориентир SOFT_CEIL_V2=6 для v2 (SOFT_CEIL_V1=5
для v1, без изменений – BRIEF_v3_2_clean_service_text.md ограничен v2, см.
ниже). Порог – не потолок, а граница, после которой включается
детерминированное усечение вёрстки (см. ниже). Если содержание не
помещается даже после всех шагов усечения, документ выходит длиннее –
наблюдение, версия или противоречие не удаляются ради объёма.

Усечение решает render.py, а не второй проход: reasoning.json ничего не знает
о страницах и пишет столько, сколько требует материал.

Порядок усечения, строго в этом порядке, каждый шаг – только если предыдущие
не хватило:
  1. убрать раздел «Расчёт достоверности» – только v1
  2. убрать раздел «Проверки по справочникам» / «Расхождения»
  3. сжать фотополосу по высоте (число кадров не трогается) – только v1
  4. свернуть аргументацию версий до одной строки на версию
  5. уменьшить базовый кегль шагом 0,2pt, не ниже 9,0pt – только v1

BRIEF_v3_2_clean_service_text.md §7.1: шаг 1 существует только для v1 –
для v2 «Расчёт достоверности» исключён из усечения полностью, не «уходит
последним»: это единственный раздел, где видно, из чего сложилось число
в шапке, самый убедительный для клиента раздел раньше выпадал первым же
при малейшем перелиме. Шаги 3 и 5 тоже только v1 (другая причина): меняют
photo_h_mm/base_font_pt – zakluchenie.html.j2 (TEMPLATE_VERSION=v2) их не
читает, кегли и высоты там на закрытой шкале токенов брифа v3 §3. Для v2
реально работают только шаги 2 и 4. Часть кейсов, укладывавшихся в
SOFT_CEIL_V1 на v1 за счёт шагов 3/5, на v2 выйдут на страницу-две длиннее –
это не баг, см. RUNBOOK.md, раздел «Версия шаблона заключения».

Не режется ничем и никогда: полоса ИТОГ, применимость, все объекты, все версии
с вероятностями, противоречия, «чего делать не следует», раздел для клиента,
подвал с атрибуцией и оговоркой – и, для v2, «Расчёт достоверности» (см. шаг 1
выше).
"""
import copy
import hashlib
import json
import os
import re
import shutil
import sys
import uuid
from io import BytesIO
from pathlib import Path
from urllib.parse import unquote, urlparse

from jinja2 import Environment, FileSystemLoader, StrictUndefined
from PIL import Image

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from template.pdf_worker import render_html
from i18n.loader import load_lang  # noqa: E402
from template.artifacts import clean_case  # noqa: E402
from template.case_schema import Case  # noqa: E402
from pydantic import ValidationError  # noqa: E402
from case_state import (  # noqa: E402
    _write_publication_manifest_locked,
    begin_case_mutation,
    finish_case_mutation,
)
from state_atomicity import (  # noqa: E402
    atomic_unlink,
    atomic_write_bytes,
    atomic_write_text,
    case_operation_lock,
)
from version_rows import lead_established  # noqa: E402
from artifact_contracts import load_extraction, load_score  # noqa: E402
from diagnostic_presentation import diagnostic_status, diagnostic_footer  # noqa: E402
from report_view import ReportDataError, build_report_view  # noqa: E402

HERE = Path(__file__).parent
TARGET_PAGES = 6    # к чему стремимся – поднято с 3 после блока D (TASK_v3_1_close_executor_deploy.md),
                    # вровень с SOFT_CEIL_V2: "норма, но цель 3" не должна нагонять на каждом v2-прогоне
# BRIEF_v3_2_clean_service_text.md §7.1 – только v2 (весь бриф ограничен
# v2, TEMPLATE_VERSION=v1 обязан остаться прежним): порог поднят с 5 до 6
# вместе с исключением «Расчёта достоверности» из списка опускаемых
# разделов, шесть страниц вместо пяти признано нормальным исходом, не
# дефектом. SOFT_CEIL_V1 – старое значение, без изменений.
SOFT_CEIL_V1 = 5
SOFT_CEIL_V2 = 6
BASE_FONT_PT = 9.6
MIN_FONT_PT = 9.0
FONT_STEP = 0.2
COMPACT_PHOTO_MM = 12

# TASK_v3_1_close_executor_deploy.md, блок D2: v2 по умолчанию, v1 – откат
# через переменную окружения. Читается один раз здесь, в точке вызова
# WeasyPrint (RECON.md §2) – выбирается только имя файла шаблона, внутри
# шаблонов версийной логики нет.
TEMPLATE_VERSION = os.environ.get("TEMPLATE_VERSION", "v2")
ZAKLUCHENIE_TEMPLATE = "zakluchenie_v1.html.j2" if TEMPLATE_VERSION == "v1" else "zakluchenie.html.j2"


# TASK_polish_queue.md, блок A1: case.json несёт photos[].src – file:// URI
# на кадр в исходном размере (ужат resize_one под 1120px для извлечения
# моделью), а печатается кадр шириной около 48мм (.ph, zakluchenie.html.j2).
# 1120px там избыточны и раздувают вес PDF: на buguruslan_corn три кадра по
# ~100-128 КБ webp на диске давали 6.5 МБ в PDF – WeasyPrint вставляет webp
# перекодированием в поток без потерь, а не как есть; JPEG обычно проходит
# в PDF почти без переразметки. Печатная копия – здесь, в render.py, а не в
# build_case.py: tools/rerender_cases.sh намеренно перерендеривает уже
# собранные case.json, не вызывая build_case.py заново (не двигать
# meta.generated_at и не трогать reasoning/score) – с копией только на уровне
# render.py экономия веса действует и на старых case.json без пересборки
# кейса. Копия кладётся рядом с оригиналом, в photos/_print/, оригинал не
# трогается.
PRINT_PHOTOS_SUBDIR = "_print"
PRINT_MAX_SIDE = 700     # ориентир 150 dpi на печатную ширину кадра ~48-56мм
PRINT_JPEG_QUALITY = 78  # подобрано по факту, см. TASK_polish_queue.md, блок A1


def _print_photo_uri(src_uri: str, missing: list) -> str:
    if not src_uri or not src_uri.startswith("file://"):
        return src_uri
    src = Path(unquote(urlparse(src_uri).path))
    if src.parent.name == PRINT_PHOTOS_SUBDIR:
        return src_uri
    if not src.is_file():
        # Находка вне очереди (TASK_polish_queue.md): case.json ссылается на
        # кадр, который на диске был при сборке, а сейчас пропал (перенос,
        # удаление, откат photos/_print без пересборки кейса) – раньше здесь
        # молча возвращался тот же (мёртвый) URI, WeasyPrint тихо не рисовал
        # картинку, ни строчки в выводе. Ловится тем же приёмом, что и в
        # build_case.py._photo_src – файл упомянут, но отсутствует.
        missing.append(src.name)
        return src_uri
    dst_dir = src.parent / PRINT_PHOTOS_SUBDIR
    dst = dst_dir / f"{src.stem}.jpg"
    if not (dst.is_file() and dst.stat().st_mtime >= src.stat().st_mtime):
        dst_dir.mkdir(parents=True, exist_ok=True)
        img = Image.open(src)
        if img.mode not in ("RGB", "L"):
            img = img.convert("RGB")
        img.thumbnail((PRINT_MAX_SIDE, PRINT_MAX_SIDE), Image.LANCZOS)
        output = BytesIO()
        img.save(output, "JPEG", quality=PRINT_JPEG_QUALITY, optimize=True)
        atomic_write_bytes(dst, output.getvalue())
    return dst.resolve().as_uri()


def _with_print_photos(data: dict, case_dir: Path) -> dict:
    photos = data.get("photos")
    if not photos:
        return data
    missing: list = []
    new_photos = [{**p, "src": _print_photo_uri(p.get("src"), missing)} for p in photos]
    if missing and case_dir.parent.name == "cases":
        # Марка только для настоящих кейсов (cases/<id>/) – у фикстур
        # песочницы experiments/visual-v2/fixtures/ своя папка без photos/,
        # и NEEDS_REVIEW там не нужен и не должен появляться в трекаемой
        # директории (см. build_case.py._flag_needs_review, тот же приём).
        print(f"! {len(missing)} кадр(ов) из case.json отсутствуют на диске: {', '.join(missing)} "
              f"– {case_dir / 'NEEDS_REVIEW'} создан, на доставку клиенту кейс не уйдёт")
        atomic_write_text(case_dir / "NEEDS_REVIEW",
            "case.json ссылается на кадры, которых нет на диске: " + ", ".join(missing) + "\n"
            "PDF собран с пустыми местами вместо этих фото – на доставку клиенту не уходит, "
            "пока кто-то не разберётся руками (template/render.py)\n")
    return {**data, "photos": new_photos}


def _clear_analysis_started(case_dir: Path) -> None:
    """Метка `ANALYSIS_STARTED` (mark_analysis_started.py, ставится вручную
    первой командой шага 3 РУНБУКА) существует, чтобы панель кейсов отличала
    "разбор идёт" от "собрали материал и забыли". Снимается появлением PDF –
    Снимается CLI только после публикации полного заключения и листа решения
    как одной зафиксированной версии. Та же марка-в-папке-кейса схема, что
    и NEEDS_REVIEW выше, только в обратную сторону. Молчит на фикстурах и
    временных каталогах, где метки и не было."""
    marker = case_dir / "ANALYSIS_STARTED"
    atomic_unlink(marker)


def _validate_pdf(path: Path) -> None:
    if not path.read_bytes().startswith(b"%PDF"):
        raise ValueError(f"рендер не создал PDF: {path}")


def _publish_rendered(html: str, doc, out_pdf: str) -> None:
    pdf_path = Path(out_pdf)
    atomic_write_text(pdf_path.with_suffix(".html"), html)
    atomic_write_bytes(pdf_path, doc.write_pdf(), validator=_validate_pdf)


# TASK_polish_queue.md, блок C4: расхождение с контрактом (RECON.md §4)
# должно остановить рендер понятной ошибкой, а не разойтись молча в кривой
# PDF – build_case.py проверяет это же на выходе, здесь та же схема на
# входе: ловит и случай, когда case.json собран старым build_case.py без
# этой проверки, и случай, когда файл на диске поправлен руками мимо кода.
def _validate_case(data: dict, case_path: str) -> None:
    try:
        Case.model_validate(data)
    except ValidationError as e:
        sys.exit(f"{case_path} не соответствует схеме (template/case_schema.py):\n{e}")


def _one_line(text: str) -> str:
    if not text:
        return text
    return re.split(r"(?<=[.!?])\s+", text.strip(), maxsplit=1)[0]


def _collapsed_objects(objects: list) -> list:
    objects = copy.deepcopy(objects)
    for o in objects:
        for v in o.get("versions", []):
            v["text"] = _one_line(v.get("text", ""))
    return objects


# TASK_polish_queue.md, блок C5: «Технология применения» из одних отрицаний
# («неприменимо в этом сезоне», «обработка по вегетации не проводится» и
# т.п.) в <ul> занимает непропорционально много места на кейс, где по факту
# нечего печатать построчно (реальный buguruslan_corn – 5 пунктов, треть
# страницы). Правило по ДАННЫМ, а не по названию раздела: если КАЖДЫЙ
# пункт списка сигнализирует неприменимость/перенос действия на другой
# сезон, схлопнуть список в один пункт – склейка исходных формулировок
# через «; », без потери текста и без придумывания новой фразы «общей
# причины» (правило 7 CLAUDE.md – ничего не достраивать).
#
# Закрытый набор маркеров ниже подобран по факту вокабуляра, реально
# встречающегося в reasoning.json восьми кейсов (тот же принцип, что
# PARTIAL_VALUES в reasoning/SCORE.py) – намеренно не расширяется общими
# словами вроде «не» или «нет», чтобы не схлопывать содержательные пункты
# (test_02, buguruslan_sunflower, kurgan_sunflower – ни один пункт не
# совпадает, раздел остаётся полным).
_TECH_NEGATION_RE = re.compile(
    r"неприменим|недостижим|не назнача|не провод|не требу|не оценива|не выполня"
    r"|на следующ\w* сезон|следующ\w* сев",
    re.IGNORECASE,
)


def _collapse_technology(technology: list) -> list:
    if len(technology) < 2:
        return technology
    if all(_TECH_NEGATION_RE.search(item) for item in technology):
        return ["; ".join(technology)]
    return technology


def _with_constant_executor(data: dict, t: dict, fallback_label: str) -> dict:
    """TASK_v3_1_close_executor_deploy.md, блок B1: исполнитель – t["executor_name"]
    (i18n/ru.yaml / en.yaml, уже единственный источник для build_case.py), не
    meta.executor из case.json. render() читает case.json с диска отдельно от
    build_case.py – старый case.json, записанный до смены юрлица, иначе печатал
    бы старое юрлицо при повторном рендере без пересборки кейса. Не падает и не
    спрашивает – пишет предупреждение и продолжает с константой."""
    meta = data.get("meta", {})
    old = meta.get("executor")
    executor = t["executor_name"]
    if old and old != executor:
        case_label = meta.get("case_id") or fallback_label
        print(f"! meta.executor кейса {case_label!r} = {old!r} расходится с "
              f"константой {executor!r} – используется константа")
    return {**data, "meta": {**meta, "executor": executor}}


# BRIEF_v3_2_clean_service_text.md §3: латинский слаг кейса (buguruslan_corn)
# – техническая метка, из футера убран. Заменяющая строка человекочитаема:
# культура · населённый пункт (или регион целиком, если города нет) ·
# дата сборки – та же пара "Культура"/"Регион" из case["crop"], что уже
# читает case_slug() ниже (тот вариант – латиница для имени файла, этот –
# для печати; используют один источник данных, не расходятся молча).
def _page_footer_line(data: dict) -> str:
    crop_rows = data.get("crop", [])
    culture = _lookup(crop_rows, "Культура") or _lookup(crop_rows, "Crop") or ""
    culture = culture.split(",")[0].strip()
    region = _lookup(crop_rows, "Регион") or _lookup(crop_rows, "Region") or ""
    locality = region.split(",")[-1].strip() if region else ""
    date = (data.get("meta", {}) or {}).get("generated_at") or ""
    return " · ".join(p for p in (culture, locality, date) if p)


# BRIEF_v3_2 §6: колофон "составлено" дублировал слово из собственного ключа
# ("составлено" + "Составлено по фотоматериалу…"). footer_no_visit – код-
# контролируемая константа (i18n), всегда первым словом строки footer –
# для EN она другая ("Compiled..."), startswith просто не сработает там,
# и это верно: дублирования в EN нет, чинить нечего.
_FOOTER_DUP_PREFIX = "Составлено "


def _colophon_footer(footer: str) -> str:
    if not footer or not footer.startswith(_FOOTER_DUP_PREFIX):
        return footer
    rest = footer[len(_FOOTER_DUP_PREFIX):]
    return (rest[:1].lower() + rest[1:]) if rest else rest


def _presentation_context(data: dict, case_path: str, t: dict):
    """Optional validated evidence; legacy/missing artifacts fail conservatively.

    Adapt only a copy used for rendering, including archived footer text and v1.
    The persisted case and the accepted REASONING remain untouched.
    """
    case_dir = Path(case_path).resolve().parent
    artifacts = []
    for name, loader in (("extraction.json", load_extraction), ("score.json", load_score)):
        try:
            artifacts.append(loader(case_dir / name))
        except (OSError, ValueError):
            artifacts.append(None)
    status = diagnostic_status(data, *artifacts)
    data = dict(data)
    verdict = dict(data.get("verdict", {}))
    label = t[status.label_key]
    original = verdict.get("diagnosis", "")
    verdict["diagnosis"] = original if original.startswith(label) else f"{label}. {original}"
    data["verdict"] = verdict
    data["footer"] = diagnostic_footer(status, verdict.get("applicability", {}).get("level", ""), t)
    return data, status


def _canonical_report_view(data: dict, t: dict, status=None) -> dict:
    """Build presentation-only values for the canonical v2 report.

    The view uses validated ``case.json``, optional validated evidence status,
    and localization constants.  It must not add diagnostic facts or mutate the
    authoritative case payload.
    """
    objects = data.get("objects") or []
    versions = objects[0].get("versions", []) if objects else []
    lead = versions[0] if versions else {
        "name": data.get("verdict", {}).get("diagnosis") or t["diagnosis"],
        "p": None,
    }
    status = status or diagnostic_status(data)
    established = status.established

    window = (data.get("verdict", {}).get("window") or "").strip()
    deadline_title, separator, deadline_reason = window.partition(".")
    if not separator:
        deadline_title, deadline_reason = window, ""

    missing = data.get("not_checked") or []
    survey = data.get("survey") or []
    limitations = []
    if missing and missing[0].get("what"):
        limitations.append(missing[0]["what"].strip())
    if survey and survey[0].get("what"):
        limitations.append(survey[0]["what"].strip())
    confidence_note = (
        t["canonical_key_limitations"] + ": " + "; ".join(limitations) + "."
        if limitations
        else t["canonical_limitations_in_section"]
    )

    crop_rows = data.get("crop") or []
    crop_state_names = {value.casefold() for value in t["canonical_crop_state_params"]}
    crop_state_rows = [
        row for row in crop_rows
        if (row.get("param") or "").strip().casefold() in crop_state_names
    ]
    context_rows = [
        row for row in crop_rows
        if (row.get("param") or "").strip().casefold() not in crop_state_names
    ]
    photos = data.get("photos") or []
    photo_ids = [photo.get("id") for photo in photos if photo.get("id")]
    if photo_ids:
        photo_range = photo_ids[0] if len(photo_ids) == 1 else f"{photo_ids[0]}–{photo_ids[-1]}"
        material_source = f"{t['canonical_photo_materials']} {photo_range}"
    else:
        material_source = t["canonical_request_materials"]

    meta = data.get("meta") or {}
    source_rows = [
        {
            "param": t["canonical_case_source"],
            "value": material_source,
            "basis": t["canonical_case_source_basis"],
        },
        {
            "param": t["canonical_context"],
            "value": (
                f"{t['survey_word'].casefold()} {meta.get('date_survey') or '–'} · "
                f"{t['intake_word'].casefold()} {meta.get('date_intake') or '–'}"
            ),
            "basis": t["canonical_context_basis"],
        },
        *context_rows,
    ]

    confidence_band = t["confidence_band"].get(
        data.get("verdict", {}).get("confidence_band"),
        data.get("verdict", {}).get("confidence_band") or "–",
    )
    passed_values = {"пройдена", "passed", str(t["passed_label"]).casefold()}
    discrepancies = [
        row for row in (data.get("consistency") or [])
        if str(row.get("result") or "").strip().casefold() not in passed_values
    ]
    return {
        "lead": lead,
        "established": established,
        "diagnostic_label": t[status.label_key],
        "lead_note": (objects[0].get("note") or "").strip() if objects else "",
        "objects_established": [status.established for o in objects],
        "alternatives": versions[1:],
        "confidence_band_short": confidence_band.split(".", 1)[0],
        "confidence_note": confidence_note,
        "deadline_title": deadline_title,
        "deadline_reason": deadline_reason.strip(),
        "source_rows": source_rows,
        "crop_state_rows": crop_state_rows,
        "analyst": t["analyst_name"],
        "status": t["not_approved"].strip(". "),
        "discrepancies": discrepancies,
    }


def render(case_path: str, out_pdf: str, lang: str = "ru") -> int:
    base_data = json.loads(Path(case_path).read_text(encoding="utf-8"))
    _validate_case(base_data, case_path)
    _check_src_values(case_path, base_data.get("objects", []))
    # TASK_exif_extract.md: case.json собранные до этой задачи (реальные
    # кейсы и фикстуры песочницы) не несут meta.date_survey_source/
    # date_mismatch_note вовсе – StrictUndefined уронит рендер на пустом
    # месте, если не задать дефолт здесь же, рядом с остальными (target,
    # omitted_sections выше по этому же файлу).
    base_data.setdefault("meta", {}).setdefault("date_survey_source", None)
    base_data["meta"].setdefault("date_mismatch_note", None)
    # то же самое для признака подключённости справочника: кейсы, собранные
    # до пакета 0 (пункт 3), его не несут, а шаблон читает meta напрямую
    base_data["meta"].setdefault("refbook_attached", None)
    base_data = _with_print_photos(base_data, Path(case_path).resolve().parent)
    t = load_lang(lang)
    base_data = _with_constant_executor(base_data, t, case_path)
    base_data, diagnostic = _presentation_context(base_data, case_path, t)
    # BRIEF_v3_2_clean_service_text.md: весь бриф скопирован на v2 –
    # "Песочница и zakluchenie_v1.html.j2 не трогаются" означает не только
    # файл шаблона, но и его вывод (приёмка требует байт-в-байт прежний
    # результат при TEMPLATE_VERSION=v1). Чистка текста, подпись футера и
    # колофона – новое поведение только для v2, той же гвардой, что уже
    # закрывает photo_h_mm/base_font_pt ниже.
    if TEMPLATE_VERSION != "v1":
        base_data = clean_case(base_data, case_label=case_path, field_key_label=t.get("field_key_label"))
        base_data["page_footer"] = _page_footer_line(base_data)
        base_data["colophon_footer"] = _colophon_footer(base_data.get("footer", ""))
        base_data["technology"] = _collapse_technology(base_data.get("technology", []))
        base_data["view"] = _canonical_report_view(base_data, t, diagnostic)

    # Общее правило (AUDIT3_adversarial.md, п.8.2): ни одно значение не выводится
    # сырым. None не должен утекать в вёрстку ни строкой "None" (test_02, реальный
    # случай – дата съёмки неизвестна, в шапке печаталось буквально "None"), ни
    # немой пустотой – короткое тире, явно видимое отсутствие, единым местом для
    # всего шаблона. Там, где отсутствие уже объяснено текстом (appl_note_*,
    # farm.missing и т.п.), до finalize дело не доходит вовсе – эта заглушка
    # только для мест, которые сами по себе не формулируют отсутствие.
    env = Environment(loader=FileSystemLoader(HERE), autoescape=True,
                       undefined=StrictUndefined,
                       finalize=lambda v: "–" if v is None else v)
    template = env.get_template(ZAKLUCHENIE_TEMPLATE)

    def attempt(overrides: dict):
        # TASK_loud_defaults.md, блок C: StrictUndefined вскрыл, что render.py
        # никогда не передавал target, хотя zakluchenie.html.j2 (v2) читает
        # его для переключения target-web/target-print. Ни один вызывающий
        # код в репозитории не рендерит для web (grep не нашёл target="web"
        # нигде) – render.py делает только PDF через WeasyPrint. "print" –
        # не заглушка, а честное имя того, что и так всегда происходило.
        # omitted_sections – по той же причине: overrides выставляет его,
        # только когда усечение реально что-то убрало (см. ниже, п.375-376),
        # обычный документ (без усечения) никогда не проходит через ту
        # ветку – раньше это тихо читалось как пусто, теперь нужен явный [].
        data = {
            **base_data,
            "t": t,
            "report_lang": lang,
            "target": "print",
            "omitted_sections": [],
            **overrides,
        }
        html = template.render(**data)
        doc = render_html(html, HERE)
        return html, doc

    overrides: dict = {}
    steps: list[str] = []
    # AUDIT3, п.8.6: усечение убирало разделы 17/18 целиком, номер следующего
    # раздела прыгал (10 -> 14) без единого слова читателю – скептик решает,
    # что часть документа потерялась, а не что она осознанно опущена ради
    # объёма. Только confidence_table/consistency реально снимают целый
    # пронумерованный раздел – сжатие фотополосы, свёртка версий и кегль
    # меняют вёрстку внутри разделов, номера не трогают, в эту заметку не идут.
    #
    # BRIEF_v3_2_clean_service_text.md §7.1: для v2 «Расчёт достоверности»
    # исключён из усечения полностью – раньше уходил здесь первым шагом,
    # самый убедительный для клиента раздел (единственное место, где видно,
    # из чего сложилось число в шапке) выпадал первым же при малейшем
    # перелиме. Порог для v2 поднят вместе с этим (6 страниц, не 5). Весь
    # бриф – только v2 (см. шапку файла): v1 обязан остаться прежним,
    # поэтому здесь ветка, а не общая замена SOFT_CEIL/шага – под
    # TEMPLATE_VERSION=v1 каскад ведёт себя ровно как до этого брифа.
    soft_ceil = SOFT_CEIL_V1 if TEMPLATE_VERSION == "v1" else SOFT_CEIL_V2
    omitted_sections: list[str] = []
    html, doc = attempt(overrides)
    pages = len(doc.pages)

    if TEMPLATE_VERSION == "v1" and pages > soft_ceil:
        overrides["confidence_table"] = []
        html, doc = attempt(overrides)
        pages = len(doc.pages)
        steps.append("убран расчёт достоверности")
        omitted_sections.append(t["sec_confidence_table"])

    if pages > soft_ceil:
        overrides["consistency"] = []
        html, doc = attempt(overrides)
        pages = len(doc.pages)
        steps.append("убраны проверки по справочникам")
        # v2 показывает этот раздел под другим именем ("Расхождения",
        # BRIEF_v3_2 §4) – заметка об опущенном разделе должна называть
        # его так, как он называется в САМОМ документе, не старым именем v1.
        omitted_sections.append(t["sec_consistency"] if TEMPLATE_VERSION == "v1"
                                 else t["sec_discrepancies"])

    if pages > soft_ceil:
        if TEMPLATE_VERSION == "v2":
            # TASK_v3_1_close_executor_deploy.md, блок D (добавка после
            # приёмки): zakluchenie.html.j2 (v2) не читает photo_h_mm –
            # кегли и высоты там на закрытой шкале токенов брифа v3 §3.
            # Явный пропуск с записью в лог, не молчаливый no-op попыткой
            # attempt() – и не считается шагом усечения ниже.
            print("! шаг «сжать фотополосу» неприменимо для v2 "
                  "(photo_h_mm не читается новым шаблоном) – пропущен")
        else:
            overrides["photo_h_mm"] = COMPACT_PHOTO_MM
            html, doc = attempt(overrides)
            pages = len(doc.pages)
            steps.append("сжата фотополоса")

    if pages > soft_ceil:
        overrides["objects"] = _collapsed_objects(base_data.get("objects", []))
        html, doc = attempt(overrides)
        pages = len(doc.pages)
        steps.append("аргументация версий свёрнута до одной строки")

    font = BASE_FONT_PT
    if pages > soft_ceil and TEMPLATE_VERSION == "v2":
        # см. комментарий выше про photo_h_mm – та же причина, base_font_pt
        # тоже не читается v2 (html{font-size} на фиксированной шкале).
        print("! шаг «уменьшить кегль» неприменимо для v2 "
              "(base_font_pt не читается новым шаблоном) – пропущен")
    else:
        while pages > soft_ceil and font > MIN_FONT_PT:
            font = round(font - FONT_STEP, 1)
            overrides["base_font_pt"] = font
            html, doc = attempt(overrides)
            pages = len(doc.pages)
        if font < BASE_FONT_PT:
            steps.append(f"кегль уменьшен до {font}pt")

    if omitted_sections:
        overrides["omitted_sections"] = omitted_sections
        html, doc = attempt(overrides)
        pages = len(doc.pages)

    _publish_rendered(html, doc, out_pdf)

    if pages > soft_ceil:
        print(f"{pages} стр., усечение исчерпано, содержание сохранено")
    elif steps:
        print(f"OK: {pages} стр. (потребовалось усечение: {'; '.join(steps)}) -> {out_pdf}")
    elif pages > TARGET_PAGES:
        print(f"~ {pages} стр. Норма, но цель {TARGET_PAGES}. Проверить, всё ли нужно.")
    else:
        print(f"OK: {pages} стр. -> {out_pdf}")
    return pages


# ---------------------------------------------------------------- лист решения

CLIENT_REPORT_SUFFIX = "otchet"   # <слаг>_otchet.pdf – то, что получает клиент

LIST_BASE_FONT_PT = 9.2
LIST_MIN_FONT_PT = 7.6   # ниже уже нечитаемо на телефоне – не занижать в обход правила


def _lookup(rows: list, param: str, key: str = "value"):
    for r in rows:
        if r.get("param") == param:
            return r.get(key)
    return None


KNOWN_VERSION_SRC = {"refbook", "memory"}


def _check_src_values(case_label: str, objects: list) -> None:
    """TASK_loud_defaults.md, блок C. v.src уже проверяется на границе
    (reasoning/CHECK_REASONING.py:218-219: обязан быть "refbook" или
    "memory"), но шаблоны сами по себе никак не защищены, если проверка
    была обойдена или появится третий легитимный источник раньше, чем о нём
    узнают шаблоны: if/elif без else просто не печатал бейдж, молча.
    Шаблоны теперь ставят видимую пометку (src unknown/ver-src unknown) –
    здесь же, отдельно, запись в лог: пометка в документе видна только
    тому, кто откроет PDF, а строка в терминале в момент сборки видна
    сразу. o.src (list.html.j2, _object_summary() ниже) не проверяется
    отдельно – это тот же v.src ведущей версии, уже покрыт этим циклом."""
    for o in objects:
        for v in o.get("versions", []):
            src = v.get("src")
            if src not in KNOWN_VERSION_SRC:
                print(f"! {case_label}: версия {v.get('name')!r} объекта "
                      f"{o.get('label')!r} – неизвестный src {src!r}, "
                      f"ожидались {sorted(KNOWN_VERSION_SRC)}")


def _lead_established(versions: list) -> bool:
    """Compatibility adapter: hypothesis weights cannot confirm a cause."""
    return lead_established(versions)


def _object_summary(objects: list, status=None) -> list:
    """Leading hypotheses with the shared conservative confirmation status."""
    status = status or diagnostic_status({"objects": objects})
    out = []
    for o in objects:
        vs = o.get("versions", [])
        if not vs:
            out.append({"label": o.get("label", ""), "name": "-", "p": 0,
                        "established": False, "src": None})
            continue
        lead = vs[0]
        out.append({"label": o.get("label", ""), "name": lead.get("name", ""),
                    "p": lead.get("p", 0), "established": status.established,
                    "src": lead.get("src")})
    return out


def _slug(text) -> str | None:
    if not text:
        return None
    text = re.split(r"[,(;]", str(text))[0].strip()
    text = re.sub(r"\s+", "_", text)
    text = re.sub(r"[^\w-]", "", text, flags=re.UNICODE)
    return text.lower() or None


def case_slug(data: dict) -> str:
    """<культура>_<регион>_<дата> для имён файлов на выдачу. crop[].param
    переводится задачей 3 (i18n/TRANSLATE_2.0.md) – в английском кейсе
    строка называется "Crop"/"Region", а не "Культура"/"Регион", пробуем
    оба варианта, лишь бы не потерять слаг молча.

    TASK_polish_queue.md, блок A2: незаявленное поле выпадает из имени вместе
    со своим разделителем, не заменяется плейсхолдером – "x" в названии
    файла ("подсолнечник_x_04-09-2026_zakluchenie.pdf") показывает клиенту
    дыру в данных, которую он сам не заявлял. Если после выпадения не
    осталось ни культуры, ни региона (в имени только дата) – добавляется
    номер кейса, иначе разные безымянные обращения одного дня схлопнутся
    в один файл."""
    crop_rows = data.get("crop", [])
    culture = _slug(_lookup(crop_rows, "Культура") or _lookup(crop_rows, "Crop"))
    region = _slug(_lookup(crop_rows, "Регион") or _lookup(crop_rows, "Region"))
    date = (data.get("meta", {}).get("generated_at") or "").replace(".", "-")
    parts = [p for p in (culture, region, date) if p]
    if not culture and not region:
        case_id = _slug((data.get("meta", {}) or {}).get("case_id"))
        if case_id:
            parts.append(case_id)
    return "_".join(parts) if parts else "case"


def render_list(case_path: str, out_pdf: str, full_pages: int, lang: str = "ru") -> int:
    base_data = json.loads(Path(case_path).read_text(encoding="utf-8"))
    _validate_case(base_data, case_path)
    _check_src_values(case_path, base_data.get("objects", []))
    base_data = _with_print_photos(base_data, Path(case_path).resolve().parent)
    t = load_lang(lang)
    # TASK_v3_1_close_executor_deploy.md, блок D5: найдено при перегенерации
    # cases/ – лист решения (list.html.j2) читает meta.executor из case.json
    # так же напрямую, как раньше это делал render(); блок B1 правил только
    # render(), сюда не дотянулся. Та же подстановка константы.
    base_data = _with_constant_executor(base_data, t, case_path)
    base_data, diagnostic = _presentation_context(base_data, case_path, t)
    # см. render() выше – тот же слой чистки, тот же вход (case.json), та же
    # гварда: TEMPLATE_VERSION=v1 обязан остаться прежним вывод целиком,
    # включая лист решения (list.html.j2 не версийный сам по себе, но
    # запускается тем же вызовом render.py, что и v1-заключение).
    if TEMPLATE_VERSION != "v1":
        base_data = clean_case(base_data, case_label=case_path, field_key_label=t.get("field_key_label"))

    env = Environment(loader=FileSystemLoader(HERE), autoescape=True,
                       undefined=StrictUndefined,
                       finalize=lambda v: "–" if v is None else v)
    template = env.get_template("list.html.j2")

    crop_rows = base_data.get("crop", [])
    farm_rows = base_data.get("farm", {}).get("rows", [])
    context = {
        **base_data,
        "t": t,
        "line": {
            "farm": _lookup(farm_rows, "Хозяйство") or _lookup(farm_rows, "Farm") or t["farm_not_stated"],
            "field": _lookup(farm_rows, "Поле") or _lookup(farm_rows, "Field"),
            "crop": _lookup(crop_rows, "Культура") or _lookup(crop_rows, "Crop") or t["crop_not_identified"],
            "phase": _lookup(crop_rows, "Фаза") or _lookup(crop_rows, "Growth stage"),
        },
        "objects_summary": _object_summary(base_data.get("objects", []), diagnostic),
        # action_main – полное предложение verdict.action; survey_items – голые
        # именные группы из survey[].what (дословно, без пересказа – то же, что
        # в полном заключении). Раньше шли одним <ul>, и предложение обрывалось
        # на именные группы без глагола (AUDIT3, п.8.5) – разделены, у списка
        # survey_items своя связывающая фраза t.survey_items_intro в шаблоне.
        "action_main": base_data.get("verdict", {}).get("action", ""),
        "survey_items": [s.get("what", "") for s in base_data.get("survey", []) if s.get("what")][:4],
        "donts_top": base_data.get("donts", [])[:3],
        "gaps_top": base_data.get("gaps", {}).get("items", [])[:3],
        "photos_top": base_data.get("photos", [])[:6],
        "full_pages": full_pages,
    }

    def attempt(font_pt: float):
        html = template.render(**{**context, "base_font_pt": font_pt})
        doc = render_html(html, HERE)
        return html, doc

    font = LIST_BASE_FONT_PT
    html, doc = attempt(font)
    pages = len(doc.pages)
    while pages > 1 and font > LIST_MIN_FONT_PT:
        font = round(font - FONT_STEP, 1)
        html, doc = attempt(font)
        pages = len(doc.pages)

    _publish_rendered(html, doc, out_pdf)

    if pages > 1:
        print(f"! лист решения {pages} стр. даже при кегле {font}pt – сокращать формулировки "
              f"в reasoning.json, растягивать лист на вторую страницу нельзя")
    else:
        note = f" (кегль {font}pt)" if font < LIST_BASE_FONT_PT else ""
        print(f"OK: 1 стр.{note} -> {out_pdf}")
    return pages


# ------------------------------------------- одностраничный клиентский отчёт

REPORT_BASE_FONT_PT = 10.2
REPORT_MIN_FONT_PT = 8.6   # ниже клиент читать не станет – не занижать ради страницы
REPORT_PHOTO_BASE_MM = 56.3
REPORT_PHOTO_MIN_MM = 38.0
REPORT_PHOTO_STEP_MM = 3.0


def render_report(case_path: str, out_pdf: str, lang: str = "ru") -> int:
    """Клиентский отчёт: ровно одна страница A4 или явный отказ.

    R10-H4B. Содержание даёт `report_view.build_report_view` – дословные строки
    кейса и локализованные константы, без новых диагностических утверждений.
    Если страница не собирается при минимальном кегле и минимальной высоте
    кадра, рендер падает: усекать наблюдения и ограничения ради объёма нельзя
    (CLAUDE.md, правило 10), а молча отдать клиенту две страницы – тем более.
    """
    base_data = json.loads(Path(case_path).read_text(encoding="utf-8"))
    _validate_case(base_data, case_path)
    history = base_data.get("owner_treatment_history")
    if history:
        root = Path(case_path).resolve().parent
        intake_path = root / "intake.md"
        projection_path = root / "treatment_history.md"
        if (intake_path.is_symlink() or projection_path.is_symlink()
                or not intake_path.is_file() or not projection_path.is_file()
                or history.get("provenance") != "owner-provided"
                or history.get("intake_sha256") != "sha256:" + hashlib.sha256(intake_path.read_bytes()).hexdigest()
                or history.get("projection_sha256") != "sha256:" + hashlib.sha256(projection_path.read_bytes()).hexdigest()):
            raise ReportDataError("owner treatment source and case projection differ")
    # V3 is bound to accepted sources and the existing build manifest.
    # Legacy artifacts retain their existing rendering; no silent downgrade.
    from agronomy.pipeline import read_for_render
    import client_access
    from showcase_runtime import record as showcase_record
    case_dir = Path(case_path).resolve().parent
    showcase = not client_access.is_client_case(case_dir) and showcase_record(case_dir) is not None
    import closed_beta
    beta = closed_beta.enabled() and client_access.is_client_case(case_dir)
    assessment_input = read_for_render(case_dir,allow_unmapped=showcase or beta)
    if assessment_input is None and client_access.is_client_case(case_dir):
        raise ReportDataError('client publication requires verified V3 assessment')
    if assessment_input is not None:
        if lang != "ru":
            raise ReportDataError("assessment V3 currently requires Russian")
        from agronomy.render import render_assessment
        assessment, extraction, reasoning, photos = assessment_input
        html, doc = render_assessment(assessment, extraction, reasoning, photos=photos,automatic=not showcase,allow_unmapped=beta)
        _publish_rendered(html, doc, out_pdf)
        return 1
    _check_src_values(case_path, base_data.get("objects", []))
    base_data = _with_print_photos(base_data, Path(case_path).resolve().parent)
    t = load_lang(lang)
    base_data = _with_constant_executor(base_data, t, case_path)
    # статус и консервативный футер берём тем же общим адаптером, что полное
    # заключение и лист; сам verdict.diagnosis остаётся исходным – префикс
    # статуса на этой странице стоит отдельным заголовком
    adapted, diagnostic = _presentation_context(base_data, case_path, t)
    view = build_report_view(base_data, diagnostic, adapted.get("footer", ""), t)

    env = Environment(loader=FileSystemLoader(HERE), autoescape=True,
                      undefined=StrictUndefined,
                      finalize=lambda v: "–" if v is None else v)
    template = env.get_template("report.html.j2")
    context = {"t": t, "meta": base_data.get("meta", {}), "view": view,
               "report_lang": "ru" if lang == "ru" else "en"}

    def attempt(font_pt: float, photo_mm: float):
        html = template.render(**context, base_font_pt=font_pt, photo_h_mm=photo_mm)
        doc = render_html(html, HERE)
        return html, doc

    font, photo_mm = REPORT_BASE_FONT_PT, REPORT_PHOTO_BASE_MM
    html, doc = attempt(font, photo_mm)
    pages = len(doc.pages)
    # сначала ужимается кадр: читаемость текста дороже размера фотографии
    while pages > 1 and photo_mm > REPORT_PHOTO_MIN_MM:
        photo_mm = round(photo_mm - REPORT_PHOTO_STEP_MM, 1)
        html, doc = attempt(font, photo_mm)
        pages = len(doc.pages)
    while pages > 1 and font > REPORT_MIN_FONT_PT:
        font = round(font - FONT_STEP, 1)
        html, doc = attempt(font, photo_mm)
        pages = len(doc.pages)

    if pages != 1:
        raise ReportDataError(
            f"клиентский отчёт {pages} стр. при кегле {font}pt и кадре {photo_mm}мм – "
            f"сокращать формулировки в reasoning.json, усекать наблюдения и "
            f"ограничения ради одной страницы нельзя"
        )

    _publish_rendered(html, doc, out_pdf)
    note = "" if font == REPORT_BASE_FONT_PT and photo_mm == REPORT_PHOTO_BASE_MM else \
        f" (кегль {font}pt, кадр {photo_mm}мм)"
    print(f"OK: клиентский отчёт 1 стр.{note} -> {out_pdf}")
    return pages


# ---------------------------------------------------------------- скрининг

SCREENING_BASE_FONT_PT = 9.8
SCREENING_MIN_FONT_PT = 8.0


def render_screening(data: dict, out_pdf: str, lang: str = "ru") -> int:
    """data – результат screening.build_screening.build(), не путь к файлу:
    в отличие от render()/render_list(), скрининг не хранит промежуточный
    case.json обязательным контрактом – build_screening.py его пишет для
    отладки, но render_screening() принимает уже готовый словарь."""
    t = load_lang(lang)
    # TASK_v3_1_close_executor_deploy.md, блок D (добавка после приёмки):
    # build_screening.py и так пишет meta.executor из t["executor_name"]
    # свежо в этом же вызове, устаревшим не читает – но render_list()
    # показал, что полагаться на "источник и так корректен" недостаточно,
    # когда есть более одной точки рендера. Та же защита здесь, для
    # единообразия и на случай будущего вызывающего кода с другими данными.
    data = _with_constant_executor(data, t, "screening")
    # TASK_loud_defaults.md, блок C (добавка после приёмки, 05.09.2026):
    # screening.html.j2 не входил в "три шаблона" находки по букве задачи,
    # но это тот же рендер, отдающий документ наружу – оставлять его
    # единственным без StrictUndefined значит через месяц ловить там ровно
    # то же самое, что уже нашлось в остальных трёх.
    env = Environment(loader=FileSystemLoader(HERE), autoescape=True,
                       undefined=StrictUndefined,
                       finalize=lambda v: "–" if v is None else v)
    template = env.get_template("screening.html.j2")

    def attempt(font_pt: float):
        html = template.render(**{**data, "t": t, "base_font_pt": font_pt})
        doc = render_html(html, HERE)
        return html, doc

    font = SCREENING_BASE_FONT_PT
    html, doc = attempt(font)
    pages = len(doc.pages)
    while pages > 1 and font > SCREENING_MIN_FONT_PT:
        font = round(font - FONT_STEP, 1)
        html, doc = attempt(font)
        pages = len(doc.pages)

    _publish_rendered(html, doc, out_pdf)

    if pages > 1:
        print(f"! скрининг {pages} стр. даже при кегле {font}pt – сокращать "
              f"формулировки, скрининг на вторую страницу не растягивается")
    else:
        note = f" (кегль {font}pt)" if font < SCREENING_BASE_FONT_PT else ""
        print(f"OK: 1 стр.{note} -> {out_pdf}")
    return pages


def render_publication(src: str, out_dir: Path, *, include_legacy: bool = False) -> tuple[int, int]:
    out_dir.mkdir(parents=True, exist_ok=True)
    case_data = json.loads(Path(src).read_text(encoding="utf-8"))
    slug = case_slug(case_data)
    case_path = Path(src).resolve()
    case_dir = case_path.parent
    publish_case = out_dir.resolve() == case_dir
    if not publish_case:
        report_pdf = out_dir / f"{slug}_{CLIENT_REPORT_SUFFIX}.pdf"
        full_pages = list_pages = 0
        if include_legacy:
            zakl_pdf = out_dir / f"{slug}_zakluchenie.pdf"
            list_pdf = out_dir / f"{slug}_list.pdf"
            full_pages = render(src, str(zakl_pdf))
            list_pages = render_list(src, str(list_pdf), full_pages)
        render_report(src, str(report_pdf))
        return full_pages, list_pages

    with case_operation_lock(case_dir):
        if (case_dir / "REASONING_MANUAL_REVIEW.json").exists():
            raise ValueError("manual review blocks publication")
        begin_case_mutation(case_dir, "render_publication")
        staging = case_dir / f".render_{uuid.uuid4().hex}"
        staging.mkdir(mode=0o700)
        report_pdf = staging / f"{slug}_{CLIENT_REPORT_SUFFIX}.pdf"
        try:
            full_pages = list_pages = 0
            artifacts = []
            if include_legacy:
                zakl_pdf = staging / f"{slug}_zakluchenie.pdf"
                list_pdf = staging / f"{slug}_list.pdf"
                full_pages = render(src, str(zakl_pdf))
                list_pages = render_list(src, str(list_pdf), full_pages)
                artifacts.extend([
                    ("zakluchenie_pdf", zakl_pdf),
                    ("zakluchenie_html", zakl_pdf.with_suffix(".html")),
                    ("list_pdf", list_pdf),
                    ("list_html", list_pdf.with_suffix(".html")),
                ])
            # R10-H4B: клиентский артефакт публикации – одностраничный отчёт.
            # Он рендерится последним и падает сам, если страница не собралась;
            # манифест в этом случае не пишется вовсе (требование 8 задачи).
            render_report(src, str(report_pdf))
            if list_pages <= 1:
                _write_publication_manifest_locked(
                    case_dir,
                    case_path,
                    [
                        ("report_pdf", report_pdf),
                        ("report_html", report_pdf.with_suffix(".html")),
                        *artifacts,
                    ],
                )
                finish_case_mutation(case_dir)
                _clear_analysis_started(case_dir)
            return full_pages, list_pages
        except Exception as exc:
            from agronomy.standard import AssessmentStop
            if isinstance(exc, AssessmentStop):
                from state_atomicity import atomic_write_json
                atomic_write_json(case_dir / 'RENDER_MANUAL_REVIEW.json', {
                    'schema': 'agro.render-review/v1',
                    'reason': 'a4_overflow' if 'exceeds one A4' in str(exc) else 'assessment_review_required',
                    'action': 'Review source-bound assessment and layout; no provider retry.',
                }, expected_sha256=None)
                finish_case_mutation(case_dir)
            raise
        finally:
            shutil.rmtree(staging, ignore_errors=True)


if __name__ == "__main__":
    src = sys.argv[1] if len(sys.argv) > 1 else "case_sample.json"
    args = [value for value in sys.argv[2:] if value != "--with-legacy"]
    if len(args) > 1:
        sys.exit("usage: render.py case.json [output_dir] [--with-legacy]")
    out_dir = Path(args[0]) if args else Path(src).parent
    full_pages, list_pages = render_publication(
        src, out_dir, include_legacy="--with-legacy" in sys.argv[2:]
    )
    # у полного заключения потолок мягкий (см. render выше), у листа – жёсткий:
    # перелив листа даже при минимальном кегле означает, что формулировки не
    # сократили, и это должно останавливать пайплайн, а не проходить молча
    sys.exit(0 if list_pages <= 1 else 1)
