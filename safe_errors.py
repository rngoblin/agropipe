"""Production-safe error categories and recursive log redaction."""
from __future__ import annotations

import hashlib
import re
from typing import Any
from urllib.parse import urlsplit, urlunsplit


_URL_RE = re.compile(r"https?://[^\s<>\"']+", re.IGNORECASE)
_EMAIL_RE = re.compile(r"[\w.+-]+\s*@\s*[\w.-]+\.[A-Za-zА-Яа-я]{2,}")
_PHONE_RE = re.compile(r"(?<!\w)(?:\+?\d[\d\s().-]{8,}\d)(?!\w)")
_BEARER_RE = re.compile(r"\bBearer\s+[A-Za-z0-9._~+/-]+=*", re.IGNORECASE)
_SECRET_RE = re.compile(
    r"(?i)\b(api[_ -]?key|token|secret|password|authorization|hmac)\b"
    r"\s*[:=]\s*[^\s,;]+"
)
_POSIX_PATH_RE = re.compile(r"(?<!:)\B/(?:[^/\s]+/)+[^\s,;]+")
_WINDOWS_PATH_RE = re.compile(r"\b[A-Za-z]:\\(?:[^\\\s]+\\)+[^\s,;]+")
_RAW_KEYS = {
    "trace", "traceback", "response_body", "body", "authorization",
    "text", "error", "raw_exception",
}
_SAFE_CATEGORY_RE = re.compile(r"^[a-z][a-z0-9_]{0,63}$")
_LOCAL_IDENTITY_KEYS = {
    "case_id", "client_id", "client_name", "farm", "field",
    "user_id", "max_user_id", "username", "operator_contact",
}


def strip_url_secrets(value: str) -> str:
    try:
        parsed = urlsplit(value)
    except ValueError:
        return "[redacted-url]"
    if parsed.scheme not in {"http", "https"} or not parsed.hostname:
        return "[redacted-url]"
    hostname = parsed.hostname
    try:
        port = parsed.port
    except ValueError:
        return "[redacted-url]"
    if port is not None:
        hostname = f"{hostname}:{port}"
    return urlunsplit((parsed.scheme, hostname, parsed.path, "", ""))


def redact_sensitive_text(value: str, *, limit: int = 512) -> str:
    text = _URL_RE.sub(lambda match: strip_url_secrets(match.group(0)), value)
    text = _BEARER_RE.sub("[redacted-secret]", text)
    text = _SECRET_RE.sub("[redacted-secret]", text)
    text = _EMAIL_RE.sub("[redacted-contact]", text)
    text = _PHONE_RE.sub("[redacted-contact]", text)
    text = _WINDOWS_PATH_RE.sub("[redacted-path]", text)
    text = _POSIX_PATH_RE.sub("[redacted-path]", text)
    return text[:limit]


def safe_error_category(value: str | None, fallback: str = "operation_failed") -> str:
    candidate = (value or "").strip().casefold().replace("-", "_")
    return candidate if _SAFE_CATEGORY_RE.fullmatch(candidate) else fallback


def safe_exception_payload(exc: BaseException) -> dict[str, str]:
    return {
        "category": safe_error_category(type(exc).__name__),
        "message": "operation failed; inspect local debug output if explicitly enabled",
    }


def sanitize_log_record(value: Any, *, key: str | None = None) -> Any:
    lowered_key = key.casefold() if key is not None else ""
    if lowered_key in _RAW_KEYS:
        return "[redacted-diagnostic]"
    if lowered_key in _LOCAL_IDENTITY_KEYS and value is not None:
        digest = hashlib.sha256(str(value).encode("utf-8")).hexdigest()[:16]
        return "local_ref_" + digest
    if any(word in lowered_key for word in (
        "authorization", "secret", "token", "credential", "headers", "hmac"
    )):
        return "[redacted]"
    if isinstance(value, dict):
        return {
            str(item_key): sanitize_log_record(item, key=str(item_key))
            for item_key, item in value.items()
        }
    if isinstance(value, (list, tuple)):
        return [sanitize_log_record(item) for item in value]
    if isinstance(value, str):
        return redact_sensitive_text(value)
    if value is None or isinstance(value, (bool, int, float)):
        return value
    return safe_error_category(type(value).__name__)
