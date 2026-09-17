#!/usr/bin/env python3
"""Legacy-сборка исходящего пакета (TASK_outbound_package.md).

Путь Server A↔B использует ``server_boundary`` и не должен вызывать этот
builder. Он сохранён для локальной обратной совместимости, но его media
manifest использует только канонические имена и не раскрывает имена исходников.

Второй сервер видит только этот пакет: белый список полей из intake.md
(región обрезан до уровня области, свободный текст прогнан через п.3),
погоду/агропараметры без координат и уже вычищенные от EXIF кадры – под
псевдонимным идентификатором вместо имени папки кейса. Источник данных –
intake.md, а не case.json/reasoning.json: на будущем втором сервере пакет
уходит ДО первого прохода модели, reasoning.json туда ещё не существует
(обратный контракт, п.6 задачи – оба JSON приходят ОТТУДА, не уходят ТУДА).
Для уже готовых кейсов (нет второго сервера, гоняем ретроспективно) это
просто означает, что пакет строится из тех же материалов, из которых
когда-то строился и запрос к первому проходу.

    from outbound import build_package, PrivacyReviewRequired
    package, photo_paths = build_package(Path("cases/buguruslan_corn"))

Блокировка p.3 (PRIVACY_REVIEW_REQUIRED) – физический отказ собрать пакет,
не пометка: build_package() бросает исключение, пока файл-метка в папке
кейса не снят вызовом clear_review(). Пометка о проверке кадров на лица
(п.4) – наоборот, не блокирует, ставится один раз и не мешает следующим
сборкам (см. FaceCheckPending и _flag_face_check_once).

Известный и осознанно не закрытый разрыв (TAILS.md): автозамена и эвристики
ловят только то, что перечислено в п.3 задачи. Опечатка в топониме
("Китовский район" вместо заявленного "Кетовский") или отличие в форме
записи имени не поймает ни то, ни другое – в задаче прямо запрещено
"чистить свободный текст регулярками сверх п.3", гонка за все возможные
варианты написания сюда не входит.
"""
from __future__ import annotations

import hashlib
import json
import re
import secrets
from datetime import datetime
from pathlib import Path

import yaml
from PIL import Image

from artifact_contracts import (
    ArtifactContractError,
    OUTBOUND_SCHEMA,
    load_cropcalc,
    load_extraction,
    load_geo,
    load_weather,
    validate_outbound,
)
from state_atomicity import (
    AtomicWriteConflict,
    CorruptStateError,
    atomic_unlink,
    atomic_write_json,
    atomic_write_text,
)

HERE = Path(__file__).resolve().parent
CONFIG_PATH = HERE / "outbound_config.yaml"

TOKEN_FILENAME = "outbound_token.json"
PRIVACY_REVIEW_MARKER = "PRIVACY_REVIEW_REQUIRED"
PRIVACY_REVIEWED_FILENAME = ".privacy_reviewed"
FACE_CHECK_MARKER = "PHOTOS_FACE_CHECK_NOTE"

PHOTO_EXTS = (".jpg", ".jpeg", ".png", ".webp")


def _load_config() -> dict:
    return yaml.safe_load(CONFIG_PATH.read_text(encoding="utf-8"))


_CONFIG = _load_config()


class PrivacyReviewRequired(Exception):
    """build_package() отказывается собрать пакет: свободный текст кейса
    содержит то, что не ловится автозаменой точным совпадением (п.3), и
    метка PRIVACY_REVIEW_REQUIRED в папке кейса ещё не снята человеком."""


# ---------- псевдонимный идентификатор (п.2) ----------

def get_or_create_token(case_dir: Path) -> str:
    """`case_XXXXXX`, XXXXXX – шесть случайных hex-символов (secrets.token_hex),
    никак не выведенных из имени папки, даты или региона – в отличие от
    "buguruslan_corn" или "2026-09-04_001", по токену нельзя догадаться ни
    о чём. Генерируется один раз и хранится в cases/<id>/outbound_token.json;
    этот файл – сама мапа "папка -> токен", он остаётся на первом сервере и
    никогда не входит в пакет."""
    path = case_dir / TOKEN_FILENAME
    if path.is_file():
        try:
            payload = json.loads(path.read_text(encoding="utf-8"))
            token = payload["token"]
        except (OSError, json.JSONDecodeError, KeyError, TypeError) as exc:
            raise CorruptStateError(path, str(exc)) from exc
        if not isinstance(token, str) or not re.fullmatch(r"case_[0-9A-F]{6}", token):
            raise CorruptStateError(path, "token имеет неверный формат")
        return token
    token = "case_" + secrets.token_hex(3).upper()
    try:
        atomic_write_json(
            path,
            {"token": token, "created_at": datetime.now().isoformat()},
            expected_sha256=None,
        )
        return token
    except AtomicWriteConflict:
        return get_or_create_token(case_dir)


# ---------- intake.md: поля + свободный хвост ----------

_FIELD_LINE_RE = re.compile(r"^([^:\n]{1,40}?):\s?(.*)$")
_INTAKE_HEADER_KEYS = {
    "съёмка", "обращение", "тип", "хозяйство", "поле", "культура",
    "гибрид/сорт", "фаза", "регион", "площадь", "дата сева",
    "предшественник", "обработки сезона", "норма высева", "цель уборки",
    "подсчёты", "exif", "геометка", "комментарий", "представитель",
    "контакт", "клиент", "email", "телефон", "max_user_id", "username",
    "отправитель", "кадров", "голосовое",
}


def parse_intake_md(text: str) -> tuple[dict, str]:
    """Верхний блок "ключ: значение" (пока строки узнаются) -> словарь по
    ключу в нижнем регистре; первая нераспознанная строка и всё, что после
    неё, – свободный хвост (комментарий, расшифровки голосовых). Тот же
    формат, что пишет intake.py._render_intake_md."""
    lines = text.splitlines()
    fields: dict[str, str] = {}
    i = 0
    while i < len(lines):
        line = lines[i]
        if not line.strip():
            if fields:
                i += 1
                break
            i += 1
            continue
        m = _FIELD_LINE_RE.match(line)
        if not m:
            break
        key = m.group(1).strip().lower()
        if key not in _INTAKE_HEADER_KEYS:
            break
        fields[key] = m.group(2).strip()
        i += 1
    tail = "\n".join(lines[i:]).strip()
    return fields, tail


_PLACEHOLDER_RE = re.compile(
    r"^(не заявлен[оа]?|не указан[оа]?|не проведен[оы]?|не проводил[иось]+|нет)$",
    re.IGNORECASE)
_SO_SLOV_PREFIX_RE = re.compile(r"^со слов\s+", re.IGNORECASE)


def _clean_value(v: str | None) -> str | None:
    """Заглушки intake.py ("не заявлено", "нет" и т.п.) – это то же самое,
    что отсутствие значения, наружу как строка не уходят, уходит null.
    "со слов X" (пометка провенанса, не часть значения) снимается тем же
    способом, что и "(со слов)" в _normalize_known_value – после снятия
    заглушка "со слов не заявлена" распознаётся как отсутствие значения,
    а "со слов кукуруза" остаётся значением "кукуруза"."""
    if v is None:
        return None
    v = _SO_SLOV_PREFIX_RE.sub("", v.strip()).strip()
    if not v or _PLACEHOLDER_RE.match(v):
        return None
    return v


_PROVENANCE_SUFFIX_RE = re.compile(r"\s*\((?:со слов|со слов заявителя)\)\s*$", re.IGNORECASE)
_QUOTES_RE = re.compile(r"[«»\"'“”]")


def _normalize_known_value(v: str) -> str:
    """Снимает артефакты рендера intake.md ("(со слов)", кавычки «») с
    известного значения поля, прежде чем искать его в свободном тексте.
    Это не чистка текста сверх п.3 – текст не трогается, нормализуется
    только образец для поиска, тот же принцип, что и "точное совпадение"
    в задаче: ищем настоящее значение, а не его конкретную запись в файле."""
    v = _PROVENANCE_SUFFIX_RE.sub("", v)
    v = _QUOTES_RE.sub("", v)
    return " ".join(v.split())


# ---------- регион на уровне области (п.1: "не координаты, не населённый пункт") ----------

_OBLAST_SUFFIXES = ("область", "край")
_OBLAST_PREFIX = "республика "


def region_oblast_only(region: str | None) -> str | None:
    """"Оренбургская область, Бугуруслан" -> "Оренбургская область".
    "Республика Башкортостан, село Байрамгулово" -> "Республика Башкортостан".
    Ни один сегмент не похож на область/край/республику – null, а не
    попытка угадать (п.7 CLAUDE.md: ничего не достраивать)."""
    if not region:
        return None
    for seg in (s.strip() for s in region.split(",")):
        low = seg.lower()
        if low.startswith(_OBLAST_PREFIX) or any(low.endswith(suf) for suf in _OBLAST_SUFFIXES):
            return seg
    return None


# ---------- п.3: автозамена точным совпадением + эвристики ручного просмотра ----------

_DIGIT_RUN_RE = re.compile(r"\+?\d[\d\-\s()]{7,}\d")
_EMAIL_RE = re.compile(r"[\w.+-]+@[\w-]+\.[\w.-]+")
_ORG_MARKER_RE = re.compile(
    r"\b(ООО|АО|ЗАО|ПАО|КФХ|ИП)\b|хозяйств[оа]|агрофирм[ае]",
    re.IGNORECASE)
# Без учёта регистра – только «поле»/«участок». Имя обязано начинаться с
# заглавной: с общим IGNORECASE «середины поля» было неотличимо от «поле
# Иванова» (первый прогон owner-test, 17.09).
_GENITIVE_NEAR_FIELD_RE = re.compile(
    r"\b[А-ЯЁ][а-яё]+(?:ов[аи]?|ев[аи]?|ин[аы]?|ого|ей)\b\s+(?i:поля|участк[ае])"
    r"|(?i:пол[еяю]|участк[ае])\s+[А-ЯЁ][а-яё]+(?:ов[аи]?|ев[аи]?|ин[аы]?|ого|ей)\b")


def _replace_whole_occurrence(text: str, needle: str, marker: str) -> tuple[str, bool]:
    """Заменяет needle только там, где он не приклеен к соседнему слову –
    дефис считается частью слова (составные названия вида "Заря-Агро").
    Найдено на разборе вопроса про кеш подписи: "ООО Заря" как известное
    значение поля "хозяйство" при обычном str.replace частично съедало
    более длинное название "ООО Заря-Агро", оставляя "-Агро" в тексте
    пакета молча – и при этом эвристика на маркер организационной формы
    после замены уже не видела "ООО", чтобы поймать остаток. Не найдя
    точное совпадение целиком, здесь оставляем текст как есть – это хуже
    для автозамены (совпадение с более длинным именем не поймано), но
    безопаснее: "ООО Заря-Агро" остаётся видимым для эвристики ниже,
    вместо того чтобы полурастворить его в тексте без следа."""
    pattern = re.compile(r"(?<![\w-])" + re.escape(needle) + r"(?![\w-])")
    new_text, n = pattern.subn(marker, text)
    return new_text, n > 0


def redact_known_strings(text: str, intake_fields: dict) -> tuple[str, list[str]]:
    """Автозамена точным совпадением (п.3, часть "автоматически"). Возвращает
    (текст с заменами, список сработавших меток) – список нужен только для
    журнала/отладки, в пакет не входит."""
    applied: list[str] = []
    for entry in _CONFIG["redact_known_fields"]:
        raw = _clean_value(intake_fields.get(entry["key"]))
        if not raw:
            continue
        needle = _normalize_known_value(raw)
        if not needle:
            continue
        text, hit = _replace_whole_occurrence(text, needle, entry["marker"])
        if hit:
            applied.append(entry["key"])
    settlement = _settlement_part(intake_fields.get("регион"))
    if settlement:
        text, hit = _replace_whole_occurrence(text, settlement, "[населённый пункт]")
        if hit:
            applied.append("регион (населённый пункт)")
    return text, applied


def _settlement_part(region: str | None) -> str | None:
    """Часть строки региона, которая НЕ область/край/республика – ровно то,
    что запрещено п.1 и что нужно вычистить из свободного текста, если оно
    там дословно повторено."""
    if not region:
        return None
    for seg in (s.strip() for s in region.split(",")):
        low = seg.lower()
        if not (low.startswith(_OBLAST_PREFIX) or any(low.endswith(suf) for suf in _OBLAST_SUFFIXES)):
            return seg
    return None


_OWN_MARKER_RE = re.compile(
    r"\[(?:хозяйство|поле|населённый пункт|CLIENT|FARM|PERSON|ORGANIZATION|"
    r"FIELD|CONTACT|A_ONLY_ID|ADDRESS|LOCATION)\]",
    re.IGNORECASE,
)
_OWN_ORG_CONTEXT_RE = re.compile(
    r"\b(?:хозяйств[а-яё]*|агрофирм[а-яё]*)\s+"
    r"\[(?:хозяйство|FARM|ORGANIZATION)\]",
    re.IGNORECASE,
)


def find_review_reasons(text: str) -> list[str]:
    """Эвристики "на ручной просмотр" (п.3, часть "на ручной просмотр") –
    применяются уже ПОСЛЕ redact_known_strings, к оставшемуся тексту.
    Собственные маркеры-плейсхолдеры вида "[хозяйство]" вырезаны перед
    проверкой: слово "хозяйство" внутри своего же плейсхолдера – не новая
    находка, а след уже сработавшей автозамены, флагить его второй раз
    было бы самообманом (нашла на этом кейсе – kurgan_sunflower)."""
    text = _OWN_ORG_CONTEXT_RE.sub("", text)
    text = _OWN_MARKER_RE.sub("", text)
    reasons = []
    # "последовательность подряд" считается по цифрам, разделители (пробел,
    # дефис, скобки) не в счёт – "8 912 345 67 89" и "89123456789" должны
    # ловиться одинаково. 10-12 и 13 – обе границы п.3 (телефон/ИНН и
    # ИНН юрлица), проверяются одной эвристикой, деление на два порога
    # ничего не меняет в действии (в обоих случаях – ручной просмотр).
    for m in _DIGIT_RUN_RE.finditer(text):
        digit_count = sum(ch.isdigit() for ch in m.group())
        if 10 <= digit_count <= 13:
            reasons.append("похоже на телефон или ИНН: последовательность из "
                            f"{digit_count} цифр подряд")
            break
    if _EMAIL_RE.search(text):
        reasons.append("похоже на адрес электронной почты")
    if _ORG_MARKER_RE.search(text):
        reasons.append("слово-маркер организационной формы (ООО/АО/КФХ/ИП/хозяйство/агрофирма)")
    if _GENITIVE_NEAR_FIELD_RE.search(text):
        reasons.append("имя собственное в родительном падеже рядом со словом «поле»/«участок» "
                        "(грубая проверка, ложные срабатывания допустимы)")
    return reasons


def _text_signature(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def clear_review(
    case_dir: Path,
    *,
    operator: str | None = None,
    operation_action_id: str | None = None,
) -> None:
    """Единственный санкционированный способ "снять" PRIVACY_REVIEW_REQUIRED
    (CLAUDE.md-инструкция к этой задаче: статус, не пометка – снимает
    только человек). Запоминает подпись проверенного текста: повторная
    сборка с тем же текстом не создаст метку заново, изменившийся текст –
    создаст, потому что это уже другой случай, который никто не смотрел."""
    marker = case_dir / PRIVACY_REVIEW_MARKER
    if not marker.is_file():
        return
    data = json.loads(marker.read_text(encoding="utf-8"))
    atomic_write_json(
        case_dir / PRIVACY_REVIEWED_FILENAME,
        {
            "signature": data["signature"],
            "cleared_at": datetime.now().isoformat(),
            "cleared_by": operator,
            "operation_action_id": operation_action_id,
        },
    )
    atomic_unlink(marker)


def _check_privacy_review(case_dir: Path, free_text_after_autoredact: str) -> None:
    reasons = find_review_reasons(free_text_after_autoredact)
    marker = case_dir / PRIVACY_REVIEW_MARKER
    if not reasons:
        return
    signature = _text_signature(free_text_after_autoredact)
    reviewed_path = case_dir / PRIVACY_REVIEWED_FILENAME
    if reviewed_path.is_file():
        reviewed = json.loads(reviewed_path.read_text(encoding="utf-8"))
        if reviewed.get("signature") == signature:
            atomic_unlink(marker)
            return  # этот же текст уже смотрели и сняли метку
    atomic_write_json(
        marker,
        {
            "reasons": reasons,
            "signature": signature,
            "created_at": datetime.now().isoformat(),
            "note": "исходящий пакет не собирается, пока человек не проверит свободный "
                    "текст кейса и не снимет метку через outbound.clear_review()",
        },
    )
    raise PrivacyReviewRequired(
        f"{case_dir.name}: свободный текст требует ручного просмотра ({'; '.join(reasons)}), "
        f"пакет не собран, метка {marker} создана")


# ---------- п.4: кадры, пометка на просмотр лиц (не блокирует) ----------

def _flag_face_check_once(case_dir: Path, photo_paths: list[Path]) -> None:
    marker = case_dir / FACE_CHECK_MARKER
    if marker.is_file() or not photo_paths:
        return
    atomic_write_text(
        marker,
        "первая сборка исходящего пакета для этого кейса – проверить, нет ли в кадре лиц "
        "(автоматически не распознаём, TASK_outbound_package.md п.4). Не блокирует сборку, "
        "кейс идёт как обычно.\n" + "\n".join(p.name for p in photo_paths) + "\n",
        expected_sha256=None,
    )


# ---------- погода / агропараметры без координат ----------

def _weather_summary(case_dir: Path) -> dict | None:
    path = case_dir / "weather.json"
    if not path.is_file():
        return None
    data = load_weather(path)
    out = {k: data[k] for k in _CONFIG["weather_pass_through"] if k in data}
    days = data.get("days", [])
    sums = {}
    for field in _CONFIG["weather_days_sum_fields"]:
        values = [d[field] for d in days if isinstance(d.get(field), (int, float))]
        if values:
            sums[f"{field}_sum"] = round(sum(values), 1)
    if sums:
        out["sums"] = sums
    return out or None


def _cropcalc_summary(case_dir: Path) -> dict | None:
    path = case_dir / "cropcalc.json"
    if not path.is_file():
        return None
    data = load_cropcalc(path)
    return {k: data[k] for k in _CONFIG["cropcalc_pass_through"] if k in data} or None


def _survey_timing_summary(case_dir: Path) -> dict:
    path = case_dir / "geo.json"
    if not path.is_file():
        return {
            "date_survey_resolved": None,
            "date_survey_resolved_source": None,
            "date_survey_mismatch": False,
        }
    data = load_geo(path)
    return {
        "date_survey_resolved": data.get("date_survey"),
        "date_survey_resolved_source": data.get("date_survey_source"),
        "date_survey_mismatch": bool(data.get("date_mismatch")),
    }


# ---------- подсчёты (observations[*].count из extraction.json, если есть) ----------

def _counts_from_extraction(case_dir: Path) -> list[dict] | None:
    path = case_dir / "extraction.json"
    if not path.is_file():
        return None
    data = load_extraction(path)
    counts = []
    for obs in data.get("observations", []):
        c = obs.get("count")
        if c and c.get("value") is not None:
            counts.append({"value": c.get("value"), "unit": c.get("unit"), "note": c.get("note")})
    return counts or None


# ---------- фото: уже вычищенные файлы из photos/ ----------

def _package_photos(case_dir: Path) -> list[Path]:
    photos_dir = case_dir / "photos"
    if not photos_dir.is_dir():
        return []
    return sorted(p for p in photos_dir.iterdir() if p.suffix.lower() in PHOTO_EXTS)


# ---------- сборка пакета ----------

def build_package(case_dir: Path) -> tuple[dict, list[Path]]:
    """(пакет для JSON, список путей к кадрам). Бросает PrivacyReviewRequired,
    если PRIVACY_REVIEW_REQUIRED уже стоит или свободный текст требует
    проверки впервые – в обоих случаях пакет физически не собирается."""
    if (case_dir / PRIVACY_REVIEW_MARKER).is_file():
        data = json.loads((case_dir / PRIVACY_REVIEW_MARKER).read_text(encoding="utf-8"))
        raise PrivacyReviewRequired(
            f"{case_dir.name}: PRIVACY_REVIEW_REQUIRED ещё не снят ({'; '.join(data['reasons'])}), "
            f"пакет не собран")

    intake_path = case_dir / "intake.md"
    fields, tail = ({}, "")
    if intake_path.is_file():
        fields, tail = parse_intake_md(intake_path.read_text(encoding="utf-8"))

    tail_redacted, _ = redact_known_strings(tail, fields)
    _check_privacy_review(case_dir, tail_redacted)

    token = get_or_create_token(case_dir)
    photo_paths = _package_photos(case_dir)
    _flag_face_check_once(case_dir, photo_paths)

    package: dict = {"schema": OUTBOUND_SCHEMA, "case_id": token}
    for entry in _CONFIG["intake_fields"]:
        package[entry["out"]] = _clean_value(fields.get(entry["key"]))
    package["region_oblast"] = region_oblast_only(_clean_value(fields.get("регион")))
    package["date_survey_claimed"] = _clean_value(fields.get("съёмка"))
    package["date_survey_source"] = (
        "intake" if package["date_survey_claimed"] is not None else None
    )
    package.update(_survey_timing_summary(case_dir))
    package["date_intake"] = _clean_value(fields.get("обращение"))
    package["free_text"] = tail_redacted or None
    package["counts_extraction"] = _counts_from_extraction(case_dir)
    package["weather"] = _weather_summary(case_dir)
    package["cropcalc"] = _cropcalc_summary(case_dir)
    package["photos"] = [
        {"id": f"F{i}", "filename": f"media_{i:03d}.jpg"}
        for i, _ in enumerate(photo_paths, 1)
    ]

    return validate_outbound(package), photo_paths


def package_size_bytes(package: dict, photo_paths: list[Path]) -> int:
    json_bytes = len(json.dumps(package, ensure_ascii=False).encode("utf-8"))
    photos_bytes = sum(p.stat().st_size for p in photo_paths)
    return json_bytes + photos_bytes


if __name__ == "__main__":
    import sys
    target = Path(sys.argv[1]) if len(sys.argv) > 1 else None
    if not target:
        print("использование: outbound.py cases/<id>")
        raise SystemExit(2)
    try:
        pkg, photos = build_package(target)
    except ArtifactContractError as exc:
        raise SystemExit(f"outbound contract error: {exc}") from exc
    print(json.dumps(pkg, ensure_ascii=False, indent=2))
    print(f"--- {len(photos)} кадр(ов), пакет целиком: "
          f"{package_size_bytes(pkg, photos) / 1024:.1f} КБ ---", file=sys.stderr)
