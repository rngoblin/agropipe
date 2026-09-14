from __future__ import annotations

import json
from pathlib import Path

import pytest
from PIL import Image
from pydantic import BaseModel

import outbound
from server_boundary.contracts import SanitizedArtifactV1
from server_boundary.errors import PrivacyError
from server_boundary.privacy import (
    JSON_SANITIZER_VERSION,
    TEXT_SANITIZER_VERSION,
    assert_json_safe,
    encode_content,
    privacy_error_code,
    sanitize_json_artifact,
    verify_sanitized_artifact,
)
from server_boundary.security import canonical_json_bytes, sha256_bytes


REPOSITORY_ROOT = Path(__file__).resolve().parent.parent


@pytest.mark.privacy
@pytest.mark.parametrize(
    ("message", "code"),
    [
        ("structured free text contains organization identity", "organization"),
        ("structured free text contains a source filename", "source_filename"),
        ("explicit coordinate metadata is present", "coordinates"),
        ("unexpected privacy failure", "privacy_policy"),
    ],
)
def test_privacy_failure_codes_are_stable_and_content_free(message, code):
    assert privacy_error_code(PrivacyError(message)) == code


@pytest.mark.privacy
@pytest.mark.parametrize(
    "payload",
    [
        {"client_identity": "Клиент Секрет"},
        {"a": {"b": {"c": {"d": {"farm": "Рассвет"}}}}},
        {"items": [{"items": [{"email": "agronom@example.org"}]}]},
        {"note": "Исходник находится в /srv/agropipe/private/case.json"},
        {"note": r"Исходник C:\\Clients\\Rassvet\\case.json"},
        {"note": "Телефон 8 912 345 67 89"},
        {"note": "Материал подготовило ООО Ромашка"},
        {"note": "хозяйство Ромашка, поле Северное"},
        {"note": "GPS: 55.751, 37.617"},
        {"metadata": {"DateTimeOriginal": "2026:09:07 10:00:00"}},
        {"debug": "provider token: sk-abcdefghijklmnop"},
        {"source": "IMG_0042.JPG"},
        {"operator": "nikita"},
        {"webhook_metadata": {"request": "opaque"}},
    ],
    ids=[
        "top-level-client",
        "five-level-farm",
        "nested-list-email",
        "posix-path",
        "windows-path",
        "phone",
        "legal-organization",
        "named-farm",
        "gps",
        "exif-metadata",
        "secret-like",
        "source-filename",
        "operator",
        "webhook",
    ],
)
def test_recursive_privacy_validator_rejects_structured_leaks(payload):
    with pytest.raises(PrivacyError):
        assert_json_safe(payload, "private_case_identity")


@pytest.mark.privacy
def test_pydantic_dump_is_checked_recursively():
    class DebugArtifact(BaseModel):
        note: str

    with pytest.raises(PrivacyError, match="organization"):
        assert_json_safe(DebugArtifact(note="КФХ Иванов"))


@pytest.mark.privacy
def test_a_and_b_apply_the_same_recursive_json_privacy_gate():
    payload = {"reasoning": {"client_note": ["Связаться: hidden@example.org"]}}
    content = canonical_json_bytes(payload)
    with pytest.raises(PrivacyError):
        sanitize_json_artifact(content, "reasoning", "local_case")

    wire = SanitizedArtifactV1(
        position=1,
        role="reasoning",
        media_type="application/json",
        content_base64=encode_content(content),
        size_bytes=len(content),
        sha256=sha256_bytes(content),
        sanitizer_version=JSON_SANITIZER_VERSION,
    )
    with pytest.raises(PrivacyError):
        verify_sanitized_artifact(wire)


@pytest.mark.privacy
def test_b_rechecks_free_text_even_when_marked_sanitized():
    content = "Материал хозяйство Ромашка.\n".encode("utf-8")
    wire = SanitizedArtifactV1(
        position=1,
        role="transcript",
        media_type="text/plain",
        content_base64=encode_content(content),
        size_bytes=len(content),
        sha256=sha256_bytes(content),
        sanitizer_version=TEXT_SANITIZER_VERSION,
    )
    with pytest.raises(PrivacyError):
        verify_sanitized_artifact(wire)


@pytest.mark.privacy
def test_benign_agronomy_text_and_canonical_metadata_pass():
    assert_json_safe({
        "recommendation": (
            "Обработка не требуется. Уборку можно планировать по общей "
            "технологической готовности хозяйства."
        ),
        "survey": "Проверить границы поля и влажность зерна.",
        "frames": [{"file": "field.jpg"}],
        "exif_stripped": True,
        "geo_in_exif": False,
    })
    for filename in (
        "extraction_kukuruza_zerno.json",
        "reasoning_kukuruza_zerno.json",
    ):
        assert_json_safe(json.loads(
            (REPOSITORY_ROOT / "fixtures" / filename).read_text(encoding="utf-8")
        ))


@pytest.mark.privacy
def test_legacy_outbound_manifest_never_exposes_source_filenames(tmp_path):
    case_dir = tmp_path / "private_client_case"
    photos = case_dir / "photos"
    photos.mkdir(parents=True)
    source_name = "customer_alpha_north_field.png"
    Image.new("RGB", (8, 8), color="green").save(photos / source_name, "PNG")

    package, paths = outbound.build_package(case_dir)

    assert paths == [photos / source_name]
    assert package["photos"] == [{"id": "F1", "filename": "media_001.jpg"}]
    assert source_name not in json.dumps(package, ensure_ascii=False)
