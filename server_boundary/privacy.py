"""Fail closed sanitization and verification for content sent to Server B."""
from __future__ import annotations

import base64
import copy
import io
import json
import re
from pathlib import Path
from typing import Any

from PIL import Image, ImageOps, UnidentifiedImageError
from pydantic import BaseModel

from llm_execution.contracts import LLMRequest, StageName
from llm_execution.providers import ProviderInputs
from outbound import (
    _CONFIG,
    _clean_value,
    find_review_reasons,
    parse_intake_md,
    redact_known_strings,
    region_oblast_only,
)

from .contracts import MediaSlot, SanitizedArtifactV1, SanitizedMediaV1
from .errors import IntegrityError, PrivacyError
from .security import canonical_json_bytes, sha256_bytes


TEXT_SANITIZER_VERSION = "outbound-allowlist-v1"
JSON_SANITIZER_VERSION = "structured-redaction-v1"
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
    r"^(?:paper|field|row|plant|close|back|split|ruler|frame|media_\d{3})\.jpg$",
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


def encode_content(content: bytes) -> str:
    return base64.b64encode(content).decode("ascii")


def decode_content(encoded: str) -> bytes:
    try:
        return base64.b64decode(encoded.encode("ascii"), validate=True)
    except (UnicodeEncodeError, ValueError) as exc:
        raise IntegrityError("content is not valid base64") from exc


def _assert_no_direct_private_text(text: str, local_case_id: str | None = None) -> None:
    if local_case_id and local_case_id in text:
        raise PrivacyError("local case identity is present in transferable content")
    if _ABSOLUTE_PATH_RE.search(text):
        raise PrivacyError("local absolute filesystem path is present")
    if _COORDINATE_RE.search(text):
        raise PrivacyError("explicit coordinate metadata is present")
    if _IDENTITY_RE.search(text):
        raise PrivacyError("client or messaging identity metadata is present")
    if _SECRET_RE.search(text):
        raise PrivacyError("credential or delivery secret metadata is present")
    if _HANDLE_RE.search(text):
        raise PrivacyError("username-like handle is present")
    contact_reasons = [
        reason for reason in find_review_reasons(text)
        if reason.startswith("похоже на телефон")
        or reason.startswith("похоже на адрес электронной почты")
    ]
    if contact_reasons:
        raise PrivacyError("contact data is present")


def _assert_free_text_safe(text: str, local_case_id: str | None = None) -> None:
    _assert_no_direct_private_text(text, local_case_id)
    reasons = find_review_reasons(text)
    if reasons:
        raise PrivacyError("free text requires privacy review: " + "; ".join(reasons))


def _assert_structured_text_safe(text: str, local_case_id: str | None = None) -> None:
    _assert_no_direct_private_text(text, local_case_id)
    reasons = find_review_reasons(text)
    if any(
        reason.startswith("похоже на телефон")
        or reason.startswith("похоже на адрес электронной почты")
        or reason.startswith("имя собственное")
        for reason in reasons
    ):
        raise PrivacyError("structured free text contains identity-like data")
    if _STRUCTURED_ORG_RE.search(text) or _NAMED_ORG_RE.search(text):
        raise PrivacyError("structured free text contains organization identity")
    if _SECRET_VALUE_RE.search(text):
        raise PrivacyError("structured free text contains secret-like data")
    if _EXIF_VALUE_RE.search(text):
        raise PrivacyError("structured free text contains EXIF-like metadata")
    filename = _SOURCE_FILENAME_RE.search(text)
    if filename and not _SAFE_BOUNDARY_FILENAME_RE.fullmatch(filename.group(0)):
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


def assert_json_safe(value: Any, local_case_id: str | None = None) -> None:
    """Canonical recursive privacy check for every serializable JSON value."""
    if isinstance(value, BaseModel):
        value = value.model_dump(mode="json", by_alias=True)
    if isinstance(value, dict):
        for key, item in value.items():
            key_folded = _normalized_key(key)
            if (
                key_folded in _FORBIDDEN_VALUE_KEYS
                or key_folded.startswith("exif_")
            ) and _forbidden_key_has_value(key_folded, item):
                if key_folded in {"farm", "field"}:
                    raise PrivacyError(f"result contains prohibited {key_folded} identity")
                raise PrivacyError(f"forbidden metadata key contains data: {key}")
            assert_json_safe(item, local_case_id)
    elif isinstance(value, (list, tuple)):
        for item in value:
            assert_json_safe(item, local_case_id)
    elif isinstance(value, str):
        _assert_structured_text_safe(value, local_case_id)


def assert_result_privacy(stage: StageName, value: dict[str, Any]) -> None:
    assert_json_safe(value)
    if stage != StageName.EXTRACTION:
        return
    field_context = value.get("field_context")
    if isinstance(field_context, dict):
        for key in ("farm", "field"):
            item = field_context.get(key)
            if isinstance(item, dict) and _has_meaningful_value(item.get("value")):
                raise PrivacyError(f"result contains prohibited {key} identity")
    identification = value.get("identification")
    if isinstance(identification, dict):
        region = identification.get("region")
        if isinstance(region, dict) and isinstance(region.get("value"), str):
            if region_oblast_only(region["value"]) != region["value"]:
                raise PrivacyError("result contains region detail below the allowed level")


def sanitize_intake(raw: bytes, local_case_id: str) -> tuple[bytes, dict[str, str]]:
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise PrivacyError("intake is not UTF-8") from exc
    fields, tail = parse_intake_md(text)
    rows = []
    for key in SAFE_EXTRACTION_FIELDS:
        value = _clean_value(fields.get(key))
        if value:
            rows.append(f"{key}: {value}")
    for entry in _CONFIG["intake_fields"]:
        value = _clean_value(fields.get(entry["key"]))
        if value:
            rows.append(f"{entry['key']}: {value}")
    coarse_region = region_oblast_only(_clean_value(fields.get("регион")))
    if coarse_region:
        rows.append(f"регион: {coarse_region}")
    redacted_tail, _ = redact_known_strings(tail, fields)
    if redacted_tail:
        _assert_free_text_safe(redacted_tail, local_case_id)
        rows.extend(("", redacted_tail))
    sanitized = ("\n".join(rows).rstrip() + "\n").encode("utf-8")
    _assert_free_text_safe(sanitized.decode("utf-8"), local_case_id)
    return sanitized, fields


def sanitize_transcript(raw: bytes, intake_fields: dict[str, str], local_case_id: str) -> bytes:
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise PrivacyError("transcript is not UTF-8") from exc
    redacted, _ = redact_known_strings(text, intake_fields)
    _assert_free_text_safe(redacted, local_case_id)
    return (redacted.rstrip() + "\n").encode("utf-8")


def _null_evidence_value(container: dict[str, Any], key: str) -> None:
    value = container.get(key)
    if isinstance(value, dict):
        value["value"] = None
        if "confidence" in value:
            value["confidence"] = 0
        if "source" in value:
            value["source"] = None


def _sanitize_extraction_json(value: dict[str, Any]) -> dict[str, Any]:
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
            known_fields["регион"] = region["value"]
            coarse = region_oblast_only(region["value"])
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
    sanitized = _sanitize_extraction_json(value) if role == "extraction" else copy.deepcopy(value)
    assert_json_safe(sanitized, local_case_id)
    return canonical_json_bytes(sanitized)


def sanitize_image(raw: bytes) -> bytes:
    try:
        with Image.open(io.BytesIO(raw)) as source:
            source.load()
            image = ImageOps.exif_transpose(source).convert("RGB")
    except (UnidentifiedImageError, OSError, ValueError) as exc:
        raise PrivacyError("media cannot be decoded as a supported image") from exc
    output = io.BytesIO()
    image.save(output, format="JPEG", quality=90, optimize=True)
    sanitized = output.getvalue()
    try:
        with Image.open(io.BytesIO(sanitized)) as check:
            if check.format != "JPEG" or len(check.getexif()) != 0:
                raise PrivacyError("re-encoded image still contains metadata")
    except (UnidentifiedImageError, OSError, ValueError) as exc:
        raise PrivacyError("re-encoded image verification failed") from exc
    return sanitized


def _slot_from_path(value: str) -> MediaSlot:
    stem = Path(value).stem.casefold()
    try:
        return MediaSlot(stem)
    except ValueError:
        return MediaSlot.OTHER


def sanitize_provider_inputs(
    request: LLMRequest,
    inputs: ProviderInputs,
    *,
    media_privacy_approved: bool,
) -> tuple[tuple[SanitizedArtifactV1, ...], tuple[SanitizedMediaV1, ...]]:
    intake_fields: dict[str, str] = {}
    artifact_rows = []
    for position, artifact in enumerate(inputs.artifacts, start=1):
        if artifact.role == "intake":
            content, intake_fields = sanitize_intake(artifact.content, request.case_id)
            sanitizer_version = TEXT_SANITIZER_VERSION
        elif artifact.role == "transcript":
            content = sanitize_transcript(artifact.content, intake_fields, request.case_id)
            sanitizer_version = TEXT_SANITIZER_VERSION
        elif artifact.media_type == "application/json":
            content = sanitize_json_artifact(artifact.content, artifact.role, request.case_id)
            sanitizer_version = JSON_SANITIZER_VERSION
        else:
            _assert_no_direct_private_text(artifact.content.decode("utf-8"), request.case_id)
            content = artifact.content
            sanitizer_version = JSON_SANITIZER_VERSION
        artifact_rows.append(SanitizedArtifactV1(
            position=position,
            role=artifact.role,
            media_type=artifact.media_type,
            content_base64=encode_content(content),
            size_bytes=len(content),
            sha256=sha256_bytes(content),
            sanitizer_version=sanitizer_version,
        ))

    if inputs.ordered_media and not media_privacy_approved:
        raise PrivacyError("media requires explicit A-side privacy approval")
    media_rows = []
    for media in inputs.ordered_media:
        content = sanitize_image(media.content)
        media_rows.append(SanitizedMediaV1(
            position=media.position,
            slot=_slot_from_path(media.relative_path),
            media_type="image/jpeg",
            content_base64=encode_content(content),
            size_bytes=len(content),
            sha256=sha256_bytes(content),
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
            _assert_no_direct_private_text(text)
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
    except (UnidentifiedImageError, OSError, ValueError) as exc:
        raise PrivacyError("wire media cannot be verified") from exc
    return content


def verify_remote_job_privacy(
    artifacts: tuple[SanitizedArtifactV1, ...],
    media: tuple[SanitizedMediaV1, ...],
) -> tuple[tuple[bytes, ...], tuple[bytes, ...]]:
    artifact_bytes = tuple(verify_sanitized_artifact(item) for item in artifacts)
    media_bytes = tuple(verify_sanitized_media(item) for item in media)
    return artifact_bytes, media_bytes
