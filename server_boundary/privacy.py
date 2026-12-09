"""Fail closed sanitization and verification for content sent to Server B."""
from __future__ import annotations

import base64
import copy
import io
import json
import re
import unicodedata
import warnings
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from PIL import Image, ImageOps, UnidentifiedImageError
from pydantic import BaseModel

from llm_execution.contracts import LLMRequest, StageName
from llm_execution.providers import ProviderInputs
from outbound import (
    _CONFIG,
    _GENITIVE_NEAR_FIELD_RE,
    _clean_value,
    find_review_reasons,
    parse_intake_md,
    redact_known_strings,
    region_oblast_only,
)
from regions import load_subjects, normalize_place

from .contracts import (
    MediaSlot,
    PrivacyFailureEvidenceV1,
    PrivacyFailureFindingV1,
    RemoteLLMJobV1,
    SanitizedArtifactV1,
    SanitizedMediaV1,
)
from .errors import IntegrityError, PrivacyError
from .privacy_evidence import (
    AUTO_CLEAR,
    PRIVACY_REVIEW_REQUIRED,
    PrivacyRedactionEvidence,
    RedactedSpan,
)
from .security import canonical_json_bytes, sha256_bytes


TEXT_SANITIZER_VERSION = "outbound-deterministic-redaction-v4"
JSON_SANITIZER_VERSION = "structured-redaction-v2"
IMAGE_SANITIZER_VERSION = "pillow-jpeg-reencode-v2"
MAX_IMAGE_SOURCE_BYTES = 20 * 1024 * 1024
MAX_IMAGE_WIDTH = 4096
MAX_IMAGE_HEIGHT = 4096
MAX_IMAGE_PIXELS = 16_000_000
MAX_IMAGE_DECODED_BYTES = 64 * 1024 * 1024
SAFE_EXTRACTION_FIELDS = ("съёмка", "обращение", "тип")
SLOT_FILENAMES = {
    MediaSlot.PAPER: "paper.jpg",
    MediaSlot.FIELD: "field.jpg",
    MediaSlot.ROW: "row.jpg",
    MediaSlot.PLANT: "plant.jpg",
    MediaSlot.CLOSE: "close.jpg",
    MediaSlot.BACK: "back.jpg",
    MediaSlot.SPLIT: "split.jpg",
    MediaSlot.RULER: "ruler.jpg",
    MediaSlot.FRAME: "frame.jpg",
}

_ABSOLUTE_PATH_RE = re.compile(
    r"(?:^|[\s\"'(])(?:/(?!/)(?:[^/\s\"']+/)+[^/\s\"']+|[A-Za-z]:\\[^\s\"']+)",
    re.IGNORECASE,
)
_COORDINATE_RE = re.compile(
    r"\b(?:gps|latitude|longitude|lat|lon|координат[а-я]*|геометк[а-я]*)\b\s*[:=]",
    re.IGNORECASE,
)
_URL_RE = re.compile(
    r"(?:\bhttps?://|\bwww\.|\bfile://)[^\s<>]+",
    re.IGNORECASE,
)
_EMAIL_RE = re.compile(
    r"\b[\w.+-]{1,64}\s*(?:@|\(\s*at\s*\)|\[\s*at\s*\]|\bat\b)\s*"
    r"[\w-]{1,63}(?:\s*(?:\.|\(\s*dot\s*\)|\[\s*dot\s*\]|\bdot\b|\bточка\b)\s*"
    r"[A-Za-zА-Яа-яЁё]{2,24})+\b",
    re.IGNORECASE,
)
_PHONE_CANDIDATE_RE = re.compile(r"(?<!\w)(?:\+?\d[\d\s().-]{8,}\d)(?!\w)")
_COORDINATE_PAIR_RE = re.compile(
    r"(?<![\w.])([+-]?(?:\d{1,2}(?:\.\d+)|\d(?:\.\d+)?[eE][+-]?\d+))"
    r"\s*[,;]\s*([+-]?(?:\d{1,3}(?:\.\d+)|\d(?:\.\d+)?[eE][+-]?\d+))(?!\w|\.\d)"
)
_GEOGRAPHIC_DETAIL_RE = re.compile(
    r"(?<![\w-])(?:[А-ЯЁа-яё][А-ЯЁа-яё-]{2,40}\s+){1,2}"
    r"(?:район(?:е|а|у|ом)?|округ(?:е|а|у|ом)?)\b",
    re.IGNORECASE,
)
_OBVIOUS_PERSON_RE = re.compile(
    r"(?<![\w-])(?:[А-ЯЁ][а-яё]{2,}|[А-ЯЁ][а-яё]+-[А-ЯЁ][а-яё]+)\s+"
    r"(?:[А-ЯЁ][а-яё]{2,})(?:\s+[А-ЯЁ][а-яё]{2,})?(?![\w-])"
)
_SEED_TREATMENT_LINE_RE = re.compile(r"(?im)^\s*обработка\s+семян\s*:\s*(?P<items>[^\n]+)")
_DOSED_PRODUCT_RE = re.compile(
    r"\s*(?P<name>[А-ЯЁ][а-яё-]+(?:\s+[А-ЯЁ][а-яё-]+){1,3}\s+[А-ЯЁA-Z])"
    r"\s*[—–-]\s*\d+(?:[.,]\d+)?\s*л/т\s*"
)


def _obvious_person_matches(text: str):
    """Ignore name-shaped product labels only inside dosed seed-treatment items."""
    product_spans: list[tuple[int, int]] = []
    for line in _SEED_TREATMENT_LINE_RE.finditer(text):
        items = line.group("items")
        offset = line.start("items")
        for item in re.finditer(r"[^;]+", items):
            product = _DOSED_PRODUCT_RE.fullmatch(item.group())
            if product:
                product_spans.append((
                    offset + item.start() + product.start("name"),
                    offset + item.start() + product.end("name"),
                ))
    mixed = _normalize_mixed_script_tokens(text)
    for match in _OBVIOUS_PERSON_RE.finditer(mixed):
        if any(start <= match.start() and match.end() <= end for start, end in product_spans):
            continue
        yield match
_IDENTITY_RE = re.compile(
    r"\b(?:max[_\s-]?user[_\s-]?id|username|user[_\s-]?id|client[_\s-]?id|farm[_\s-]?id)\b",
    re.IGNORECASE,
)
_SECRET_RE = re.compile(
    r"\b(?:api[_\s-]?key|authorization|bearer|webhook[_\s-]?(?:token|secret)|delivery[_\s-]?token|password|credential)\b",
    re.IGNORECASE,
)
_HANDLE_RE = re.compile(r"(?<![\w@])@[A-Za-z0-9_]{3,32}\b")
_STRUCTURED_ORG_RE = re.compile(
    r"\b(?:ООО|АО|ЗАО|ПАО|КФХ|ИП)\b",
    re.IGNORECASE,
)
_NAMED_ORG_RE = re.compile(
    r"\b(?:хозяйство|агрофирма)\s+[«\"']?[А-ЯЁA-Z][\w-]+"
)
_SOURCE_FILENAME_RE = re.compile(
    r"\b[\w.-]+\.(?:jpe?g|png|webp|json|ya?ml|md|txt|pdf|docx?|xlsx?)\b",
    re.IGNORECASE,
)
_SECRET_VALUE_RE = re.compile(
    r"\b(?:bearer\s+[A-Za-z0-9._~-]+|sk-[A-Za-z0-9_-]{12,}|"
    r"(?:api[_ -]?key|token|secret|password)\s*[:=]\s*\S+)",
    re.IGNORECASE,
)
_EXIF_VALUE_RE = re.compile(
    r"\b(?:EXIF|DateTimeOriginal|GPSLatitude|GPSLongitude)\b",
    re.IGNORECASE,
)
_SAFE_BOUNDARY_FILENAME_RE = re.compile(
    r"^(?:paper|field|row|plant|close|back|split|ruler|frame|\d{3}|media_\d{3})\.jpg$",
    re.IGNORECASE,
)
_RESULT_PLACEHOLDER_RE = re.compile(
    r"\[(?:CLIENT|FARM|FIELD|CONTACT|PERSON|ORGANIZATION|A_ONLY_ID|ADDRESS|"
    r"LOCATION|LINK|LOCAL_PATH|SENSITIVE_VALUE)\]",
    re.IGNORECASE,
)
_FORBIDDEN_VALUE_KEYS = {
    "max_user_id",
    "username",
    "user_id",
    "phone",
    "email",
    "client_id",
    "client_identity",
    "client_name",
    "max_identity",
    "farm",
    "field",
    "farm_id",
    "operator",
    "operator_id",
    "webhook",
    "webhook_metadata",
    "delivery_token",
    "api_key",
    "token",
    "secret",
    "authorization",
    "credential",
    "credentials",
    "password",
    "lat",
    "lon",
    "latitude",
    "longitude",
    "gps",
    "coordinates",
    "absolute_path",
    "local_path",
    "file_path",
    "source_filename",
    "filename",
    "file",
    "exif",
    "date_time_original",
    "gps_latitude",
    "gps_longitude",
}


@dataclass(frozen=True)
class RedactionContext:
    """Known A-side identities. This object is never part of a wire model."""

    replacements: tuple[tuple[str, str], ...]

    @classmethod
    def from_intake_fields(cls, fields: dict[str, str]) -> "RedactionContext":
        roles = {
            "отправитель": "[CLIENT]",
            "клиент": "[CLIENT]",
            "хозяйство": "[FARM]",
            "поле": "[FIELD]",
            "представитель": "[CONTACT]",
            "контакт": "[CONTACT]",
            "email": "[CONTACT]",
            "телефон": "[CONTACT]",
            "max_user_id": "[A_ONLY_ID]",
            "username": "[A_ONLY_ID]",
        }
        rows = []
        for key, placeholder in roles.items():
            value = _clean_value(fields.get(key))
            if value and len(value.strip()) >= 2:
                rows.append((value.strip(), placeholder))
        rows.sort(key=lambda row: len(row[0]), reverse=True)
        return cls(tuple(rows))

    def redact(self, text: str) -> str:
        result = unicodedata.normalize("NFKC", text)
        for known, placeholder in self.replacements:
            pattern = _identity_pattern(known)
            result = pattern.sub(placeholder, result)
        return result


@dataclass(frozen=True)
class ImageSafetyLimits:
    max_source_bytes: int = MAX_IMAGE_SOURCE_BYTES
    max_width: int = MAX_IMAGE_WIDTH
    max_height: int = MAX_IMAGE_HEIGHT
    max_pixels: int = MAX_IMAGE_PIXELS
    max_decoded_bytes: int = MAX_IMAGE_DECODED_BYTES

    def __post_init__(self):
        if any(value <= 0 for value in (
            self.max_source_bytes,
            self.max_width,
            self.max_height,
            self.max_pixels,
            self.max_decoded_bytes,
        )):
            raise ValueError("image safety limits must be positive")


DEFAULT_IMAGE_LIMITS = ImageSafetyLimits()


_CYRILLIC_CONFUSABLES = {
    "а": "a", "А": "A", "е": "e", "Е": "E", "о": "o", "О": "O",
    "р": "p", "Р": "P", "с": "c", "С": "C", "х": "x", "Х": "X",
    "у": "y", "У": "Y", "к": "k", "К": "K", "м": "m", "М": "M",
    "т": "t", "Т": "T", "в": "b", "В": "B", "н": "h", "Н": "H",
}
_LATIN_TO_CYRILLIC = {
    latin.casefold(): cyrillic.casefold()
    for cyrillic, latin in _CYRILLIC_CONFUSABLES.items()
    if cyrillic.islower()
}


def _identity_pattern(value: str) -> re.Pattern[str]:
    chunks = []
    for char in unicodedata.normalize("NFKC", value):
        alternate = _CYRILLIC_CONFUSABLES.get(char)
        if alternate:
            chunks.append(f"[{re.escape(char + alternate)}]")
        elif char.isspace():
            chunks.append(r"\s+")
        else:
            chunks.append(re.escape(char))
    return re.compile("".join(chunks), re.IGNORECASE)


def normalize_privacy_text(text: str) -> str:
    normalized = unicodedata.normalize("NFKC", text)
    return re.sub(r"[\s\u200b\u200c\u200d\ufeff]+", " ", normalized)


def _normalize_mixed_script_tokens(text: str) -> str:
    def convert(match: re.Match[str]) -> str:
        token = match.group(0)
        has_cyrillic = bool(re.search(r"[А-Яа-яЁё]", token))
        has_latin = bool(re.search(r"[A-Za-z]", token))
        if not (has_cyrillic and has_latin):
            return token
        return "".join(_LATIN_TO_CYRILLIC.get(char.casefold(), char) for char in token)

    return re.sub(r"[A-Za-zА-Яа-яЁё-]+", convert, text)


def _contains_phone(text: str) -> bool:
    for match in _PHONE_CANDIDATE_RE.finditer(text):
        digits = re.sub(r"\D", "", match.group(0))
        if 10 <= len(digits) <= 15:
            return True
    return False


def _contains_coordinate_pair(text: str) -> bool:
    for match in _COORDINATE_PAIR_RE.finditer(text):
        raw_latitude, raw_longitude = match.group(1), match.group(2)
        precise_pair = all(
            "." in raw and len(raw.rsplit(".", 1)[1]) >= 3
            for raw in (raw_latitude, raw_longitude)
            if "e" not in raw.casefold()
        )
        explicit_numeric_form = (
            raw_latitude.startswith(("+", "-"))
            or raw_longitude.startswith(("+", "-"))
            or "e" in raw_latitude.casefold()
            or "e" in raw_longitude.casefold()
        )
        if not precise_pair and not explicit_numeric_form:
            continue
        try:
            latitude, longitude = float(raw_latitude), float(raw_longitude)
        except ValueError:
            continue
        if -90 <= latitude <= 90 and -180 <= longitude <= 180:
            return True
    return False


def encode_content(content: bytes) -> str:
    return base64.b64encode(content).decode("ascii")


def decode_content(encoded: str) -> bytes:
    try:
        return base64.b64decode(encoded.encode("ascii"), validate=True)
    except (UnicodeEncodeError, ValueError) as exc:
        raise IntegrityError("content is not valid base64") from exc


def _assert_no_direct_private_text(text: str, local_case_id: str | None = None) -> None:
    text = normalize_privacy_text(text)
    if local_case_id and normalize_privacy_text(local_case_id).casefold() in text.casefold():
        raise PrivacyError("local case identity is present in transferable content")
    if _URL_RE.search(text):
        raise PrivacyError("arbitrary URL is not allowed in transferable content")
    if _ABSOLUTE_PATH_RE.search(text):
        raise PrivacyError("local absolute filesystem path is present")
    if _COORDINATE_RE.search(text) or _contains_coordinate_pair(text):
        raise PrivacyError("explicit coordinate metadata is present")
    if _GEOGRAPHIC_DETAIL_RE.search(text):
        raise PrivacyError("geographic detail below the allowed region level is present")
    if _IDENTITY_RE.search(text):
        raise PrivacyError("client or messaging identity metadata is present")
    if _SECRET_RE.search(text):
        raise PrivacyError("credential or delivery secret metadata is present")
    if _HANDLE_RE.search(text):
        raise PrivacyError("username-like handle is present")
    if _EMAIL_RE.search(text):
        raise PrivacyError("email address is present")
    if _contains_phone(text):
        raise PrivacyError("phone number is present")
    contact_reasons = [
        reason for reason in find_review_reasons(text)
        if reason.startswith("похоже на телефон")
        or reason.startswith("похоже на адрес электронной почты")
    ]
    if contact_reasons:
        raise PrivacyError("contact data is present")


def _assert_free_text_safe(text: str, local_case_id: str | None = None) -> None:
    normalized = normalize_privacy_text(text)
    _assert_no_direct_private_text(normalized, local_case_id)
    if next(_obvious_person_matches(unicodedata.normalize("NFKC", text)), None):
        raise PrivacyError("free text contains an obvious natural-language identity")
    reasons = find_review_reasons(normalized)
    if reasons:
        raise PrivacyError("free text requires privacy review: " + "; ".join(reasons))


# Грубая эвристика outbound.py «имя собственное рядом с полем». На входе A за
# ней стоит человек, и она отказ. В ответе модели человека нет: там она только
# предупреждение, которое A пишет в timeline (result_privacy_warnings).
_NAME_HEURISTIC_REASON = "имя собственное"
NAME_HEURISTIC_RULE = "name_near_field_heuristic"
# Правило «два слова с заглавной подряд» (_OBVIOUS_PERSON_RE) на ответе модели –
# тоже предупреждение, не отказ (решение владельца 21.09, AUDIT_fable_2026-09-21.md,
# §1.4; TAILS.md Ф4): оно отвергало сорта, гибриды, республики и марки
# техники после оплаченного вызова. На входе A (assert_json_safe) и в пакетах
# обоих проходов правило остаётся жёстким отказом.
PERSON_RULE = "obvious_person_heuristic"


def _assert_structured_text_safe(
    text: str,
    local_case_id: str | None = None,
    *,
    name_heuristic_rejects: bool = True,
    person_rejects: bool = True,
) -> None:
    normalized = normalize_privacy_text(text)
    _assert_no_direct_private_text(normalized, local_case_id)
    if person_rejects and next(_obvious_person_matches(unicodedata.normalize("NFKC", text)), None):
        raise PrivacyError("structured free text contains an obvious identity")
    reasons = find_review_reasons(normalized)
    if any(
        reason.startswith("похоже на телефон")
        or reason.startswith("похоже на адрес электронной почты")
        or (name_heuristic_rejects and reason.startswith(_NAME_HEURISTIC_REASON))
        for reason in reasons
    ):
        raise PrivacyError("structured free text contains identity-like data")
    if _STRUCTURED_ORG_RE.search(normalized) or _NAMED_ORG_RE.search(normalized):
        raise PrivacyError("structured free text contains organization identity")
    if _SECRET_VALUE_RE.search(normalized):
        raise PrivacyError("structured free text contains secret-like data")
    if _EXIF_VALUE_RE.search(normalized):
        raise PrivacyError("structured free text contains EXIF-like metadata")
    for filename in _SOURCE_FILENAME_RE.finditer(normalized):
        if not _SAFE_BOUNDARY_FILENAME_RE.fullmatch(filename.group(0)):
            raise PrivacyError("structured free text contains a source filename")


def _has_meaningful_value(value: Any) -> bool:
    return value not in (None, "", False, [], {})


def _normalized_key(value: Any) -> str:
    raw = str(value)
    raw = re.sub(r"(.)([A-Z][a-z]+)", r"\1_\2", raw)
    raw = re.sub(r"([a-z0-9])([A-Z])", r"\1_\2", raw)
    return re.sub(r"[^a-z0-9а-яё]+", "_", raw.casefold()).strip("_")


def _forbidden_key_has_value(key: str, item: Any) -> bool:
    if key in {"exif_stripped", "exif_removed"} and item is True:
        return False
    if key in {"farm", "field"} and isinstance(item, dict):
        return _has_meaningful_value(item.get("value"))
    if key in {"file", "filename", "source_filename"} and isinstance(item, str):
        return not bool(_SAFE_BOUNDARY_FILENAME_RE.fullmatch(item))
    return _has_meaningful_value(item)


def _verified_region_value(value: str) -> bool:
    """Only a complete, catalogued subject is exempt from name heuristics."""
    subjects = load_subjects()
    return bool(subjects and normalize_place(value) in {
        normalize_place(subject) for subject in subjects["subjects"]
    })


def assert_json_safe(
    value: Any, local_case_id: str | None = None, *, _path: tuple[str, ...] = (),
) -> None:
    """Canonical recursive privacy check for every serializable JSON value."""
    if isinstance(value, BaseModel):
        value = value.model_dump(mode="json", by_alias=True)
    if isinstance(value, dict):
        for key, item in value.items():
            # JSON object names are content too. A schema may permit arbitrary
            # keys, so scanning values alone leaves a route for filenames or
            # URLs to cross the boundary as an object name.
            _assert_structured_text_safe(str(key), local_case_id)
            key_folded = _normalized_key(key)
            if (
                key_folded in _FORBIDDEN_VALUE_KEYS
                or key_folded.startswith("exif_")
            ) and _forbidden_key_has_value(key_folded, item):
                if key_folded in {"farm", "field"}:
                    raise PrivacyError(f"result contains prohibited {key_folded} identity")
                raise PrivacyError(f"forbidden metadata key contains data: {key}")
            assert_json_safe(item, local_case_id, _path=(*_path, str(key)))
    elif isinstance(value, (list, tuple)):
        for item in value:
            assert_json_safe(item, local_case_id, _path=(*_path, "[]"))
    elif isinstance(value, str):
        verified_region = (
            _path == ("identification", "region", "value")
            and _verified_region_value(value)
        )
        _assert_structured_text_safe(
            value, local_case_id,
            person_rejects=not verified_region,
            name_heuristic_rejects=not verified_region,
        )


class ResultPrivacyError(PrivacyError):
    """Fail-closed result rejection with content-free, signed diagnostics."""

    def __init__(self, evidence: PrivacyFailureEvidenceV1):
        self.evidence = evidence
        self.category = evidence.findings[0].category
        super().__init__(f"result privacy rejected: {self.category}")


def _json_value_metadata(value: Any) -> tuple[str, int | None, str]:
    if value is None:
        kind, length = "null", None
    elif isinstance(value, bool):
        kind, length = "boolean", None
    elif isinstance(value, (int, float)):
        kind, length = "number", None
    elif isinstance(value, str):
        kind, length = "string", len(value)
    elif isinstance(value, (list, tuple)):
        kind, length = "array", len(value)
    elif isinstance(value, dict):
        kind, length = "object", len(value)
    else:
        kind, length = "string", len(str(value))
        value = str(value)
    return kind, length, sha256_bytes(canonical_json_bytes(value))


def _path_key(key: Any) -> tuple[str, str]:
    text = str(key)
    if re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", text):
        return f".{text}", text
    return ".<key>", "<key>"


def result_privacy_evidence(
    stage: StageName, value: dict[str, Any]
) -> PrivacyFailureEvidenceV1 | None:
    """Locate every result finding without retaining a rejected string."""
    findings: list[PrivacyFailureFindingV1] = []

    def add(path: str, field: str, rule: str, category: str, item: Any) -> None:
        value_type, value_length, value_sha256 = _json_value_metadata(item)
        findings.append(PrivacyFailureFindingV1(
            json_path=path,
            schema_field=field,
            rule=rule,
            category=category,
            stage=stage,
            value_type=value_type,
            value_length=value_length,
            value_sha256=value_sha256,
        ))

    def scan(item: Any, path: str, field: str) -> None:
        if isinstance(item, BaseModel):
            item = item.model_dump(mode="json", by_alias=True)
        if isinstance(item, dict):
            for key, child in item.items():
                suffix, child_field = _path_key(key)
                child_path = path + suffix
                try:
                    _assert_structured_text_safe(str(key))
                except PrivacyError as exc:
                    add(path + ".<key>", "<key>", "object_key", privacy_error_code(exc), key)
                key_folded = _normalized_key(key)
                if (
                    key_folded in _FORBIDDEN_VALUE_KEYS
                    or key_folded.startswith("exif_")
                ) and _forbidden_key_has_value(key_folded, child):
                    category = (
                        f"{key_folded}_identity"
                        if key_folded in {"farm", "field"}
                        else "forbidden_metadata_key"
                    )
                    finding_path = child_path
                    finding_field = child_field
                    finding_value = child
                    if key_folded in {"farm", "field"} and isinstance(child, dict):
                        finding_path += ".value"
                        finding_field = "value"
                        finding_value = child.get("value")
                    add(finding_path, finding_field, "forbidden_value_key", category, finding_value)
                scan(child, child_path, child_field)
        elif isinstance(item, (list, tuple)):
            for index, child in enumerate(item):
                scan(child, f"{path}[{index}]", field)
        elif isinstance(item, str):
            # Exact content-free gap statements, not a general exemption for
            # geographic text. Names, appended text and other fields still scan.
            if (stage == StageName.REASONING
                    and re.fullmatch(r"\$\.gaps\.items\[\d+\]", path)
                    and normalize_privacy_text(item).casefold().strip() in {
                        "не указан район выращивания.",
                        "район выращивания не указан.",
                    }):
                return
            if _ADDRESS_RE.search(normalize_privacy_text(item)):
                add(path, field, "address_phrase", "address", item)
            if _RESULT_PLACEHOLDER_RE.search(item):
                add(path, field, "input_placeholder_echo", "placeholder_echo", item)
            try:
                _assert_structured_text_safe(
                    item, name_heuristic_rejects=False, person_rejects=False
                )
            except PrivacyError as exc:
                add(path, field, "structured_text", privacy_error_code(exc), item)

    scan(value, "$", "root")
    if stage == StageName.EXTRACTION:
        region = ((value.get("identification") or {}).get("region") or {})
        region_value = region.get("value") if isinstance(region, dict) else None
        if isinstance(region_value, str) and region_oblast_only(region_value) != region_value:
            add(
                "$.identification.region.value",
                "value",
                "region_oblast_only",
                "address",
                region_value,
            )
    if not findings:
        return None
    output_schema_id = (
        "agro.extraction/v2.0"
        if stage == StageName.EXTRACTION
        else "agro.reasoning/v2.0"
    )
    return PrivacyFailureEvidenceV1(
        stage=stage,
        output_schema_id=output_schema_id,
        finding_count=len(findings),
        findings=tuple(findings),
    )


def result_privacy_warnings(
    stage: StageName, value: dict[str, Any]
) -> tuple[PrivacyFailureFindingV1, ...]:
    """Result strings the rough name heuristic or the obvious-person rule
    flags: never a rejection, and, like rejection evidence, never the text
    itself."""
    warnings: list[PrivacyFailureFindingV1] = []

    def warn(path: str, field: str, rule: str, category: str, item: str) -> None:
        value_type, value_length, value_sha256 = _json_value_metadata(item)
        warnings.append(PrivacyFailureFindingV1(
            json_path=path,
            schema_field=field,
            rule=rule,
            category=category,
            stage=stage,
            value_type=value_type,
            value_length=value_length,
            value_sha256=value_sha256,
        ))

    def scan(item: Any, path: str, field: str) -> None:
        if isinstance(item, BaseModel):
            item = item.model_dump(mode="json", by_alias=True)
        if isinstance(item, dict):
            for key, child in item.items():
                suffix, child_field = _path_key(key)
                scan(child, path + suffix, child_field)
        elif isinstance(item, (list, tuple)):
            for index, child in enumerate(item):
                scan(child, f"{path}[{index}]", field)
        elif isinstance(item, str):
            normalized = normalize_privacy_text(item)
            reasons = find_review_reasons(normalized)
            if any(reason.startswith(_NAME_HEURISTIC_REASON) for reason in reasons):
                warn(path, field, NAME_HEURISTIC_RULE, "identity_like", item)
            if _OBVIOUS_PERSON_RE.search(_normalize_mixed_script_tokens(normalized)):
                warn(path, field, PERSON_RULE, "person", item)

    scan(value, "$", "root")
    return tuple(warnings)


def assert_result_privacy(stage: StageName, value: dict[str, Any]) -> None:
    evidence = result_privacy_evidence(stage, value)
    if evidence is not None:
        raise ResultPrivacyError(evidence)


def privacy_error_code(error: PrivacyError) -> str:
    """Return an audit-safe rule code without retaining the rejected value."""
    if isinstance(error, ResultPrivacyError):
        return error.category
    message = str(error)
    rules = (
        ("local case identity", "local_case_identifier"),
        ("arbitrary URL", "url"),
        ("absolute filesystem path", "absolute_path"),
        ("explicit coordinate metadata", "coordinates"),
        ("geographic detail", "address"),
        ("client or messaging identity", "identity_metadata"),
        ("credential or delivery secret", "secret_metadata"),
        ("username-like handle", "handle"),
        ("email address", "email"),
        ("phone number", "phone_or_tax_id"),
        ("contact data", "contact"),
        ("obvious natural-language identity", "person"),
        ("obvious identity", "person"),
        ("identity-like data", "identity_like"),
        ("organization identity", "organization"),
        ("secret-like data", "secret_metadata"),
        ("EXIF-like metadata", "exif"),
        ("source filename", "source_filename"),
        ("forbidden metadata key", "forbidden_metadata_key"),
        ("prohibited farm identity", "farm_identity"),
        ("prohibited field identity", "field_identity"),
        ("region detail", "address"),
        ("requires privacy review", "scanner_finding"),
    )
    for fragment, code in rules:
        if fragment in message:
            return code
    return "privacy_policy"


@dataclass(frozen=True)
class _RedactionCandidate:
    start: int
    end: int
    placeholder: str
    category: str
    rule_id: str
    priority: int


_ORG_IDENTITY_RE = re.compile(
    r"(?<![\w-])(?i:ООО|АО|ЗАО|ПАО|КФХ|ИП)\b"
    r"(?:\s+(?:[«\"'“][^\n»\"'”]{1,80}[»\"'”]|"
    r"[А-ЯЁA-Z][\w.-]*(?:\s+[А-ЯЁA-Z][\w.-]*){0,3}))?",
)
_FARM_IDENTITY_RE = re.compile(
    r"\b(?i:хозяйств[оа]|агрофирм[ае])\b"
    r"(?:\s+(?:[«\"'“][^\n»\"'”]{1,80}[»\"'”]|"
    r"[А-ЯЁA-Z][\w.-]*(?:\s+[А-ЯЁA-Z][\w.-]*){0,3}))?",
)
_FIELD_IDENTITY_RE = re.compile(
    r"\b(?i:пол[еяю]|участ(?:ок|ка|ке))\s+"
    r"(?:№\s*)?(?:[«\"'“][^\n»\"'”]{1,80}[»\"'”]|[А-ЯЁA-Z][\w.-]*)",
)
_ADDRESS_RE = re.compile(
    r"\b(?:адрес|улица|ул\.|село|деревня|пос[её]лок)\s*[:=]?\s+[^\n,;]{2,80}",
    re.IGNORECASE,
)
_IDENTITY_VALUE_RE = re.compile(
    r"\b(?:max[_\s-]?user[_\s-]?id|username|user[_\s-]?id|"
    r"client[_\s-]?id|farm[_\s-]?id)\b\s*(?::|=|\s)\s*[^\s,;]+",
    re.IGNORECASE,
)
_COORDINATE_VALUE_RE = re.compile(
    r"\b(?:gps|latitude|longitude|lat|lon|координат[а-я]*|геометк[а-я]*)"
    r"\b\s*[:=]\s*[^\n;]+",
    re.IGNORECASE,
)
_PATH_VALUE_RE = re.compile(
    r"(?<![\w/])(?:/(?!/)(?:[^/\s\"']+/)+[^/\s\"']+|[A-Za-z]:\\[^\s\"']+)",
    re.IGNORECASE,
)


def _privacy_finding_codes(text: str, local_case_id: str | None = None) -> tuple[str, ...]:
    """Stable scanner codes. Sensitive matches are never returned."""
    normalized = normalize_privacy_text(text)
    findings: list[str] = []

    def add(code: str, condition: bool) -> None:
        if condition and code not in findings:
            findings.append(code)

    add(
        "local_case_identifier",
        bool(local_case_id and normalize_privacy_text(local_case_id).casefold() in normalized.casefold()),
    )
    add("url", bool(_URL_RE.search(normalized)))
    add("absolute_path", bool(_ABSOLUTE_PATH_RE.search(normalized)))
    add(
        "coordinates",
        bool(_COORDINATE_RE.search(normalized) or _contains_coordinate_pair(normalized)),
    )
    add("address", bool(_GEOGRAPHIC_DETAIL_RE.search(normalized)))
    add("identity_metadata", bool(_IDENTITY_RE.search(normalized)))
    add("secret_metadata", bool(_SECRET_RE.search(normalized)))
    add("handle", bool(_HANDLE_RE.search(normalized)))
    add("email", bool(_EMAIL_RE.search(normalized)))
    add("phone_or_tax_id", _contains_phone(normalized))
    add("person", bool(next(_obvious_person_matches(unicodedata.normalize("NFKC", text)), None)))
    add(
        "organization",
        bool(_STRUCTURED_ORG_RE.search(normalized) or _NAMED_ORG_RE.search(normalized)),
    )
    for reason in find_review_reasons(normalized):
        if reason.startswith("похоже на телефон"):
            add("phone_or_tax_id", True)
        elif reason.startswith("похоже на адрес электронной почты"):
            add("email", True)
        elif reason.startswith("слово-маркер организационной формы"):
            add("organization", True)
        elif reason.startswith("имя собственное"):
            add("field_identity", True)
        else:
            add("legacy_scanner_finding", True)
    return tuple(findings)


def _add_candidates(
    rows: list[_RedactionCandidate],
    text: str,
    pattern: re.Pattern[str],
    *,
    placeholder: str,
    category: str,
    rule_id: str,
    priority: int,
) -> None:
    for match in pattern.finditer(text):
        start, end = match.span()
        while start < end and text[start].isspace():
            start += 1
        if start < end:
            rows.append(_RedactionCandidate(
                start=start,
                end=end,
                placeholder=placeholder,
                category=category,
                rule_id=rule_id,
                priority=priority,
            ))


def _add_coordinate_pair_candidates(
    rows: list[_RedactionCandidate], text: str
) -> None:
    for match in _COORDINATE_PAIR_RE.finditer(text):
        raw_latitude, raw_longitude = match.group(1), match.group(2)
        precise_pair = all(
            "." in raw and len(raw.rsplit(".", 1)[1]) >= 3
            for raw in (raw_latitude, raw_longitude)
            if "e" not in raw.casefold()
        )
        explicit_numeric_form = (
            raw_latitude.startswith(("+", "-"))
            or raw_longitude.startswith(("+", "-"))
            or "e" in raw_latitude.casefold()
            or "e" in raw_longitude.casefold()
        )
        if not precise_pair and not explicit_numeric_form:
            continue
        try:
            latitude, longitude = float(raw_latitude), float(raw_longitude)
        except ValueError:
            continue
        if -90 <= latitude <= 90 and -180 <= longitude <= 180:
            rows.append(_RedactionCandidate(
                start=match.start(),
                end=match.end(),
                placeholder="[LOCATION]",
                category="coordinates",
                rule_id="coordinate_pair",
                priority=90,
            ))


def _add_phone_candidates(rows: list[_RedactionCandidate], text: str) -> None:
    for match in _PHONE_CANDIDATE_RE.finditer(text):
        digit_count = len(re.sub(r"\D", "", match.group(0)))
        if 10 <= digit_count <= 15:
            rows.append(_RedactionCandidate(
                start=match.start(),
                end=match.end(),
                placeholder="[CONTACT]",
                category="phone_or_tax_id",
                rule_id="phone",
                priority=90,
            ))


def _known_category(placeholder: str) -> str:
    return {
        "[CLIENT]": "person",
        "[FARM]": "organization",
        "[PERSON]": "person",
        "[ORGANIZATION]": "organization",
        "[FIELD]": "field_identity",
        "[CONTACT]": "contact",
        "[A_ONLY_ID]": "identity_metadata",
        "[ADDRESS]": "address",
    }.get(placeholder, "identity")


def redact_privacy_text(
    text: str,
    intake_fields: dict[str, str],
    local_case_id: str,
    *,
    protected_spans: tuple[tuple[int, int], ...] = (),
) -> tuple[str, tuple[RedactedSpan, ...], tuple[str, ...]]:
    """Apply deterministic, non-LLM redaction and return audit-safe spans."""
    normalized = unicodedata.normalize("NFKC", text)
    candidates: list[_RedactionCandidate] = []
    context = RedactionContext.from_intake_fields(intake_fields)
    for known, placeholder in context.replacements:
        _add_candidates(
            candidates,
            normalized,
            _identity_pattern(known),
            placeholder=placeholder,
            category=_known_category(placeholder),
            rule_id="known_intake_identity",
            priority=100,
        )

    region = _clean_value(intake_fields.get("регион"))
    coarse_region = region_oblast_only(region)
    if region:
        for segment in (item.strip() for item in region.split(",")):
            if segment and segment != coarse_region:
                _add_candidates(
                    candidates,
                    normalized,
                    _identity_pattern(segment),
                    placeholder="[ADDRESS]",
                    category="address",
                    rule_id="known_settlement",
                    priority=100,
                )

    if local_case_id:
        _add_candidates(
            candidates,
            normalized,
            _identity_pattern(local_case_id),
            placeholder="[A_ONLY_ID]",
            category="local_case_identifier",
            rule_id="local_case_identifier",
            priority=100,
        )
    _add_candidates(candidates, normalized, _URL_RE, placeholder="[LINK]", category="url", rule_id="url", priority=95)
    _add_candidates(candidates, normalized, _EMAIL_RE, placeholder="[CONTACT]", category="email", rule_id="email", priority=95)
    _add_phone_candidates(candidates, normalized)
    _add_candidates(candidates, normalized, _COORDINATE_VALUE_RE, placeholder="[LOCATION]", category="coordinates", rule_id="coordinate_label", priority=95)
    _add_coordinate_pair_candidates(candidates, normalized)
    _add_candidates(candidates, normalized, _PATH_VALUE_RE, placeholder="[LOCAL_PATH]", category="absolute_path", rule_id="absolute_path", priority=95)
    # Intake metadata may occur after a blank line, outside the parsed header.
    _add_candidates(candidates, normalized,
        re.compile(r"(?im)^\s*отправитель\s*:\s*[^\n]+"),
        placeholder="[CLIENT]", category="identity_metadata", rule_id="sender_metadata_line", priority=100)
    _add_candidates(candidates, normalized, _IDENTITY_VALUE_RE, placeholder="[A_ONLY_ID]", category="identity_metadata", rule_id="identity_metadata", priority=95)
    _add_candidates(candidates, normalized, _SECRET_VALUE_RE, placeholder="[SENSITIVE_VALUE]", category="secret_metadata", rule_id="secret_value", priority=100)
    _add_candidates(candidates, normalized, _SECRET_RE, placeholder="[SENSITIVE_VALUE]", category="secret_metadata", rule_id="secret_marker", priority=80)
    _add_candidates(candidates, normalized, _HANDLE_RE, placeholder="[CONTACT]", category="handle", rule_id="messaging_handle", priority=90)
    _add_candidates(candidates, normalized, _ADDRESS_RE, placeholder="[ADDRESS]", category="address", rule_id="address_phrase", priority=85)
    _add_candidates(candidates, normalized, _GEOGRAPHIC_DETAIL_RE, placeholder="[ADDRESS]", category="address", rule_id="geographic_detail", priority=85)
    _add_candidates(candidates, normalized, _ORG_IDENTITY_RE, placeholder="[ORGANIZATION]", category="organization", rule_id="legal_form_organization", priority=90)
    _add_candidates(candidates, normalized, _FARM_IDENTITY_RE, placeholder="[ORGANIZATION]", category="organization", rule_id="farm_marker_organization", priority=85)
    _add_candidates(candidates, normalized, _FIELD_IDENTITY_RE, placeholder="[FIELD]", category="field_identity", rule_id="field_phrase", priority=85)
    _add_candidates(candidates, normalized, _GENITIVE_NEAR_FIELD_RE, placeholder="[FIELD]", category="field_identity", rule_id="field_genitive", priority=85)
    for match in _obvious_person_matches(normalized):
        candidates.append(_RedactionCandidate(
            start=match.start(), end=match.end(), placeholder="[PERSON]",
            category="person", rule_id="obvious_person", priority=70,
        ))

    selected: list[_RedactionCandidate] = []
    for row in sorted(candidates, key=lambda item: (-item.priority, item.start, -(item.end - item.start))):
        if any(row.start < end and start < row.end for start, end in protected_spans):
            continue
        if any(row.start < existing.end and existing.start < row.end for existing in selected):
            continue
        selected.append(row)
    selected.sort(key=lambda item: item.start)

    output: list[str] = []
    spans: list[RedactedSpan] = []
    cursor = 0
    for row in selected:
        output.append(normalized[cursor:row.start])
        output.append(row.placeholder)
        matched = normalized[row.start:row.end]
        spans.append(RedactedSpan(
            start=row.start,
            end=row.end,
            category=row.category,
            placeholder=row.placeholder,
            rule_id=row.rule_id,
            matched_sha256=sha256_bytes(matched.encode("utf-8")),
        ))
        cursor = row.end
    output.append(normalized[cursor:])
    result = "".join(output)
    hard_review = tuple(sorted({
        row.category for row in selected if row.category == "secret_metadata"
    }))
    return result, tuple(spans), hard_review


def _redaction_evidence(
    *,
    case_id: str,
    source_revision: str,
    stage: str,
    role: str,
    created_at: datetime,
    raw: bytes,
    sanitized_text: str,
    spans: tuple[RedactedSpan, ...],
    hard_review: tuple[str, ...],
) -> PrivacyRedactionEvidence:
    try:
        raw_text = raw.decode("utf-8")
        before = _privacy_finding_codes(raw_text, case_id)
    except UnicodeDecodeError:
        before = ("invalid_utf8",)
    after = _privacy_finding_codes(sanitized_text, case_id)
    reasons = tuple(sorted(set((*after, *hard_review))))
    disposition = AUTO_CLEAR if not reasons else PRIVACY_REVIEW_REQUIRED
    return PrivacyRedactionEvidence(
        case_id=case_id,
        source_revision=source_revision,
        stage=stage,
        role=role,
        created_at=created_at,
        raw_text_sha256=sha256_bytes(raw),
        sanitized_text=sanitized_text,
        sanitized_text_sha256=sha256_bytes(sanitized_text.encode("utf-8")),
        findings_before=before,
        findings_after=after,
        redacted_spans=spans,
        disposition=disposition,
        reason_codes=reasons,
    )


def _invalid_utf8_evidence(
    *,
    case_id: str,
    source_revision: str,
    stage: str,
    role: str,
    created_at: datetime,
    raw: bytes,
) -> PrivacyRedactionEvidence:
    return PrivacyRedactionEvidence(
        case_id=case_id,
        source_revision=source_revision,
        stage=stage,
        role=role,
        created_at=created_at,
        raw_text_sha256=sha256_bytes(raw),
        sanitized_text="",
        sanitized_text_sha256=sha256_bytes(b""),
        findings_before=("invalid_utf8",),
        findings_after=("invalid_utf8",),
        redacted_spans=(),
        disposition=PRIVACY_REVIEW_REQUIRED,
        reason_codes=("invalid_utf8",),
    )


def sanitize_intake_with_evidence(
    raw: bytes,
    local_case_id: str,
    *,
    source_revision: str,
    stage: str,
    created_at: datetime,
) -> tuple[bytes, dict[str, str], PrivacyRedactionEvidence]:
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError:
        return b"", {}, _invalid_utf8_evidence(
            case_id=local_case_id,
            source_revision=source_revision,
            stage=stage,
            role="intake",
            created_at=created_at,
            raw=raw,
        )
    fields, _ = parse_intake_md(text)
    header_key_spans: list[tuple[int, int]] = []
    cursor = 0
    for line in text.splitlines(keepends=True):
        if not line.strip():
            if header_key_spans:
                break
            cursor += len(line)
            continue
        match = re.match(r"^([^:\n]{1,40}?):", line)
        if match is None or match.group(1).strip().casefold() not in {
            key.casefold() for key in fields
        }:
            break
        header_key_spans.append((cursor + match.start(1), cursor + match.end(1)))
        cursor += len(line)
    # Redact the complete source before selecting allowed fields. This keeps
    # agronomic facts that share a line with an identity while ensuring that
    # a whitelisted header value cannot bypass span-level redaction.
    redacted_text, spans, hard_review = redact_privacy_text(
        text,
        fields,
        local_case_id,
        protected_spans=tuple(header_key_spans),
    )
    redacted_fields, redacted_tail = parse_intake_md(redacted_text)
    rows = []
    for key in SAFE_EXTRACTION_FIELDS:
        value = _clean_value(redacted_fields.get(key))
        if value:
            rows.append(f"{key}: {value}")
    for entry in _CONFIG["intake_fields"]:
        value = _clean_value(redacted_fields.get(entry["key"]))
        if value:
            rows.append(f"{entry['key']}: {value}")
    coarse_region = region_oblast_only(_clean_value(redacted_fields.get("регион")))
    if coarse_region:
        rows.append(f"регион: {coarse_region}")
    if redacted_tail:
        rows.extend(("", redacted_tail))
    sanitized_text = unicodedata.normalize("NFKC", "\n".join(rows)).rstrip() + "\n"
    evidence = _redaction_evidence(
        case_id=local_case_id,
        source_revision=source_revision,
        stage=stage,
        role="intake",
        created_at=created_at,
        raw=raw,
        sanitized_text=sanitized_text,
        spans=spans,
        hard_review=hard_review,
    )
    return sanitized_text.encode("utf-8"), fields, evidence


def sanitize_intake(raw: bytes, local_case_id: str) -> tuple[bytes, dict[str, str]]:
    sanitized, fields, evidence = sanitize_intake_with_evidence(
        raw,
        local_case_id,
        source_revision=sha256_bytes(raw),
        stage="standalone",
        created_at=datetime(1970, 1, 1, tzinfo=timezone.utc),
    )
    if evidence.disposition != AUTO_CLEAR:
        raise PrivacyError("privacy redaction requires A-side review")
    _assert_free_text_safe(sanitized.decode("utf-8"), local_case_id)
    return sanitized, fields


def sanitize_transcript_with_evidence(
    raw: bytes,
    intake_fields: dict[str, str],
    local_case_id: str,
    *,
    source_revision: str,
    stage: str,
    created_at: datetime,
) -> tuple[bytes, PrivacyRedactionEvidence]:
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError:
        evidence = _invalid_utf8_evidence(
            case_id=local_case_id,
            source_revision=source_revision,
            stage=stage,
            role="transcript",
            created_at=created_at,
            raw=raw,
        )
        return b"", evidence
    redacted, spans, hard_review = redact_privacy_text(
        text, intake_fields, local_case_id
    )
    sanitized_text = redacted.rstrip() + "\n"
    evidence = _redaction_evidence(
        case_id=local_case_id,
        source_revision=source_revision,
        stage=stage,
        role="transcript",
        created_at=created_at,
        raw=raw,
        sanitized_text=sanitized_text,
        spans=spans,
        hard_review=hard_review,
    )
    return sanitized_text.encode("utf-8"), evidence


def sanitize_transcript(raw: bytes, intake_fields: dict[str, str], local_case_id: str) -> bytes:
    sanitized, evidence = sanitize_transcript_with_evidence(
        raw,
        intake_fields,
        local_case_id,
        source_revision=sha256_bytes(raw),
        stage="standalone",
        created_at=datetime(1970, 1, 1, tzinfo=timezone.utc),
    )
    if evidence.disposition != AUTO_CLEAR:
        raise PrivacyError("privacy redaction requires A-side review")
    _assert_free_text_safe(sanitized.decode("utf-8"), local_case_id)
    return sanitized


def _null_evidence_value(container: dict[str, Any], key: str) -> None:
    value = container.get(key)
    if isinstance(value, dict):
        value["value"] = None
        if "confidence" in value:
            value["confidence"] = 0
        if "source" in value:
            value["source"] = None


def _sanitize_extraction_json(value: dict[str, Any], local_case_id: str) -> dict[str, Any]:
    sanitized = copy.deepcopy(value)
    known_fields: dict[str, str] = {}
    field_context = sanitized.get("field_context")
    if isinstance(field_context, dict):
        for json_key, intake_key in (("farm", "хозяйство"), ("field", "поле")):
            item = field_context.get(json_key)
            if isinstance(item, dict) and isinstance(item.get("value"), str):
                known_fields[intake_key] = item["value"]
        _null_evidence_value(field_context, "farm")
        _null_evidence_value(field_context, "field")
    identification = sanitized.get("identification")
    if isinstance(identification, dict):
        region = identification.get("region")
        if isinstance(region, dict) and isinstance(region.get("value"), str):
            raw_region = region["value"]
            known_fields["регион"] = raw_region
            _assert_no_direct_private_text(normalize_privacy_text(raw_region), local_case_id)
            coarse = region_oblast_only(raw_region)
            # Coarsening may discard a personal name. Reject it before the
            # original value is replaced, while allowing the catalogued subject.
            if coarse and raw_region.startswith(coarse):
                tail = raw_region[len(coarse):]
                if next(_obvious_person_matches(tail), None):
                    raise PrivacyError("region field contains an obvious identity")
            if coarse:
                region["value"] = coarse
            else:
                _null_evidence_value(identification, "region")
    frames = sanitized.get("frames")
    if isinstance(frames, list):
        for index, frame in enumerate(frames, start=1):
            if not isinstance(frame, dict):
                continue
            try:
                slot = MediaSlot(str(frame.get("slot", "")).casefold())
            except ValueError:
                slot = MediaSlot.OTHER
            frame["file"] = SLOT_FILENAMES.get(slot, f"media_{index:03d}.jpg")

    def redact_tree(item: Any) -> Any:
        if isinstance(item, dict):
            return {key: redact_tree(child) for key, child in item.items()}
        if isinstance(item, list):
            return [redact_tree(child) for child in item]
        if isinstance(item, str):
            return redact_known_strings(item, known_fields)[0]
        return item

    return redact_tree(sanitized)


def sanitize_json_artifact(raw: bytes, role: str, local_case_id: str) -> bytes:
    try:
        value = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise PrivacyError(f"{role} is not valid UTF-8 JSON") from exc
    if not isinstance(value, dict):
        raise PrivacyError(f"{role} must be a JSON object")
    sanitized = _sanitize_extraction_json(value, local_case_id) if role == "extraction" else copy.deepcopy(value)
    assert_json_safe(sanitized, local_case_id)
    return canonical_json_bytes(sanitized)


def _decoded_image_budget(
    width: int,
    height: int,
    limits: ImageSafetyLimits = DEFAULT_IMAGE_LIMITS,
) -> tuple[int, int]:
    pixels = width * height
    decoded_bytes = pixels * 4
    if width > limits.max_width or height > limits.max_height:
        raise PrivacyError("image dimensions exceed the configured limit")
    if pixels > limits.max_pixels or decoded_bytes > limits.max_decoded_bytes:
        raise PrivacyError("decoded image resource budget exceeded")
    return pixels, decoded_bytes


def sanitize_image_with_info(
    raw: bytes,
    limits: ImageSafetyLimits = DEFAULT_IMAGE_LIMITS,
) -> tuple[bytes, int, int, int, int]:
    if len(raw) > limits.max_source_bytes:
        raise PrivacyError("source image exceeds the configured byte limit")
    try:
        with warnings.catch_warnings():
            warnings.simplefilter("error", Image.DecompressionBombWarning)
            with Image.open(io.BytesIO(raw)) as source:
                width, height = source.size
                pixels, decoded_bytes = _decoded_image_budget(width, height, limits)
                source.load()
                image = ImageOps.exif_transpose(source).convert("RGB")
                image.info.clear()
                width, height = image.size
                pixels, decoded_bytes = _decoded_image_budget(width, height, limits)
    except (UnidentifiedImageError, OSError, ValueError) as exc:
        raise PrivacyError("media cannot be decoded as a supported image") from exc
    except (Image.DecompressionBombWarning, Image.DecompressionBombError) as exc:
        raise PrivacyError("image decompression bomb rejected") from exc
    output = io.BytesIO()
    image.save(output, format="JPEG", quality=90, optimize=True, exif=b"")
    sanitized = output.getvalue()
    try:
        with Image.open(io.BytesIO(sanitized)) as check:
            check.load()
            if check.format != "JPEG" or len(check.getexif()) != 0:
                raise PrivacyError("re-encoded image still contains metadata")
            forbidden = {"exif", "xmp", "icc_profile", "comment", "photoshop"}
            if any(
                key.casefold() in forbidden and bool(value)
                for key, value in check.info.items()
            ):
                raise PrivacyError("re-encoded image still contains ancillary metadata")
            if check.size != (width, height):
                raise PrivacyError("re-encoded image dimensions changed unexpectedly")
    except (UnidentifiedImageError, OSError, ValueError) as exc:
        raise PrivacyError("re-encoded image verification failed") from exc
    return sanitized, width, height, pixels, decoded_bytes


def sanitize_image(
    raw: bytes,
    limits: ImageSafetyLimits = DEFAULT_IMAGE_LIMITS,
) -> bytes:
    return sanitize_image_with_info(raw, limits)[0]


def _slot_from_path(value: str) -> MediaSlot:
    stem = Path(value).stem.casefold()
    try:
        return MediaSlot(stem)
    except ValueError:
        return MediaSlot.OTHER


def canonical_media_filename(slot: MediaSlot, position: int) -> str:
    """Return the only provider-facing name for an ordered media item."""
    if position < 1:
        raise ValueError("media position must be positive")
    return SLOT_FILENAMES.get(slot, f"media_{position:03d}.jpg")


def sanitize_provider_inputs(
    request: LLMRequest,
    inputs: ProviderInputs,
    *,
    image_limits: ImageSafetyLimits = DEFAULT_IMAGE_LIMITS,
    redaction_records: list[PrivacyRedactionEvidence] | None = None,
) -> tuple[tuple[SanitizedArtifactV1, ...], tuple[SanitizedMediaV1, ...]]:
    intake_fields: dict[str, str] = {}
    artifact_rows = []
    records: list[PrivacyRedactionEvidence] = []
    for position, artifact in enumerate(inputs.artifacts, start=1):
        text_evidence: PrivacyRedactionEvidence | None = None
        if artifact.role in {"intake", "treatment_history"}:
            content, intake_fields, evidence = sanitize_intake_with_evidence(
                artifact.content,
                request.case_id,
                source_revision=request.case_revision,
                stage=request.stage.value,
                created_at=request.created_at,
            )
            records.append(evidence)
            text_evidence = evidence
            sanitizer_version = TEXT_SANITIZER_VERSION
        elif artifact.role == "transcript":
            content, evidence = sanitize_transcript_with_evidence(
                artifact.content,
                intake_fields,
                request.case_id,
                source_revision=request.case_revision,
                stage=request.stage.value,
                created_at=request.created_at,
            )
            records.append(evidence)
            text_evidence = evidence
            sanitizer_version = TEXT_SANITIZER_VERSION
        elif artifact.media_type == "application/json":
            content = sanitize_json_artifact(artifact.content, artifact.role, request.case_id)
            sanitizer_version = JSON_SANITIZER_VERSION
        else:
            text = artifact.content.decode("utf-8")
            _assert_free_text_safe(text, request.case_id)
            content = unicodedata.normalize("NFKC", text).encode("utf-8")
            sanitizer_version = JSON_SANITIZER_VERSION
        if text_evidence is not None and text_evidence.disposition != AUTO_CLEAR:
            continue
        artifact_rows.append(SanitizedArtifactV1(
            position=position,
            role=artifact.role,
            media_type=artifact.media_type,
            content_base64=encode_content(content),
            size_bytes=len(content),
            sha256=sha256_bytes(content),
            sanitizer_version=sanitizer_version,
        ))

    if redaction_records is not None:
        redaction_records.extend(records)
    if any(row.disposition != AUTO_CLEAR for row in records):
        raise PrivacyError("privacy redaction requires A-side review")

    media_rows = []
    for media in inputs.ordered_media:
        content, width, height, pixels, decoded_bytes = sanitize_image_with_info(
            media.content, image_limits
        )
        media_rows.append(SanitizedMediaV1(
            position=media.position,
            slot=_slot_from_path(media.relative_path),
            media_type="image/jpeg",
            content_base64=encode_content(content),
            size_bytes=len(content),
            sha256=sha256_bytes(content),
            width=width,
            height=height,
            decoded_pixels=pixels,
            decoded_memory_bytes=decoded_bytes,
            sanitizer_version=IMAGE_SANITIZER_VERSION,
        ))
    return tuple(artifact_rows), tuple(media_rows)


def verify_sanitized_artifact(artifact: SanitizedArtifactV1) -> bytes:
    content = decode_content(artifact.content_base64)
    if len(content) != artifact.size_bytes or sha256_bytes(content) != artifact.sha256:
        raise IntegrityError(f"artifact hash or size mismatch for role {artifact.role}")
    if artifact.media_type == "application/json":
        try:
            value = json.loads(content.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise PrivacyError(f"artifact {artifact.role} is not valid JSON") from exc
        assert_json_safe(value)
    else:
        try:
            text = content.decode("utf-8")
        except UnicodeDecodeError as exc:
            raise PrivacyError(f"artifact {artifact.role} is not UTF-8 text") from exc
        if artifact.role in {"intake", "transcript"}:
            _assert_free_text_safe(text)
        else:
            _assert_free_text_safe(text)
    return content


def verify_sanitized_media(media: SanitizedMediaV1) -> bytes:
    content = decode_content(media.content_base64)
    if len(content) != media.size_bytes or sha256_bytes(content) != media.sha256:
        raise IntegrityError(f"media hash or size mismatch at position {media.position}")
    try:
        with Image.open(io.BytesIO(content)) as image:
            image.load()
            if image.format != "JPEG":
                raise PrivacyError("wire media is not normalized JPEG")
            if len(image.getexif()) != 0:
                raise PrivacyError("wire media contains EXIF metadata")
            if image.size != (media.width, media.height):
                raise IntegrityError("wire media dimensions do not match the manifest")
            pixels, decoded_bytes = _decoded_image_budget(*image.size)
            if pixels != media.decoded_pixels or decoded_bytes != media.decoded_memory_bytes:
                raise IntegrityError("wire media decoded resource manifest mismatch")
            forbidden = {"exif", "xmp", "icc_profile", "comment", "photoshop"}
            if any(
                key.casefold() in forbidden and bool(value)
                for key, value in image.info.items()
            ):
                raise PrivacyError("wire media contains forbidden ancillary metadata")
    except (UnidentifiedImageError, OSError, ValueError) as exc:
        raise PrivacyError("wire media cannot be verified") from exc
    return content


def verify_remote_job_privacy(
    job: RemoteLLMJobV1,
) -> tuple[tuple[bytes, ...], tuple[bytes, ...]]:
    if job.outbound_bundle.privacy_policy_version != "agro.privacy/v1.0":
        raise PrivacyError("Server B does not support the bundle privacy policy")
    for artifact in job.input_artifacts:
        expected = (
            TEXT_SANITIZER_VERSION
            if artifact.role in {"intake", "transcript", "treatment_history"}
            else JSON_SANITIZER_VERSION
        )
        if artifact.sanitizer_version != expected:
            raise PrivacyError("Server B does not support the artifact sanitizer version")
    if any(item.sanitizer_version != IMAGE_SANITIZER_VERSION for item in job.ordered_media):
        raise PrivacyError("Server B does not support the media sanitizer version")
    if job.ordered_media and job.privacy_clearance.review_type not in {
        "human-reviewed", "owner-test-automated", "client-policy-automated"
    }:
        raise PrivacyError("Server B requires human or scoped owner-test clearance for media")
    artifact_bytes = tuple(
        verify_sanitized_artifact(item) for item in job.input_artifacts
    )
    media_bytes = tuple(verify_sanitized_media(item) for item in job.ordered_media)
    return artifact_bytes, media_bytes
