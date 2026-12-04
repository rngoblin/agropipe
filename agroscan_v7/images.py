"""Decode bounded inline images and strip metadata; never fetch URLs or paths."""

import base64
import binascii
import hashlib
from io import BytesIO
import warnings
from PIL import Image, ImageOps


class InvalidImage(ValueError):
    pass


def normalize_images(items):
    if not isinstance(items, list) or not 1 <= len(items) <= 4:
        raise InvalidImage("photo_count")
    result = []
    ids = set()
    digests = set()
    for item in items:
        if not isinstance(item, dict) or set(item) != {"id", "media_type", "base64"}:
            raise InvalidImage("photo_contract")
        ident = item["id"]
        if ident not in ("photo-1", "photo-2", "photo-3", "photo-4") or ident in ids:
            raise InvalidImage("photo_identity")
        encoded = item["base64"]
        if not isinstance(encoded, str) or len(encoded) > 2_800_000:
            raise InvalidImage("photo_size")
        try:
            raw = base64.b64decode(encoded, validate=True)
            if not raw or len(raw) > 2_000_000:
                raise InvalidImage("photo_size")
            with warnings.catch_warnings():
                warnings.simplefilter("error", Image.DecompressionBombWarning)
                with Image.open(BytesIO(raw)) as probe:
                    media = {
                        "JPEG": "image/jpeg",
                        "PNG": "image/png",
                        "WEBP": "image/webp",
                    }.get(probe.format)
                    if (
                        media is None
                        or media != item["media_type"]
                        or getattr(probe, "n_frames", 1) != 1
                    ):
                        raise InvalidImage("photo_type")
                    if probe.width * probe.height > 16_000_000 or min(probe.size) < 32:
                        raise InvalidImage("photo_dimensions")
                    probe.verify()
                with Image.open(BytesIO(raw)) as source:
                    clean = ImageOps.exif_transpose(source).convert("RGB")
                    clean.thumbnail((1600, 1600))
                    # Pillow can inherit a source comment when encoding JPEG.
                    clean.info.clear()
                    out = BytesIO()
                    clean.save(out, format="JPEG", quality=85)
            data = out.getvalue()
            digest = hashlib.sha256(data).hexdigest()
        except (
            OSError,
            ValueError,
            binascii.Error,
            Image.DecompressionBombError,
            Image.DecompressionBombWarning,
        ):
            raise InvalidImage("invalid_image") from None
        if digest in digests:
            raise InvalidImage("duplicate_photo")
        ids.add(ident)
        digests.add(digest)
        result.append(
            {
                "id": ident,
                "sha256": digest,
                "source_sha256": hashlib.sha256(raw).hexdigest(),
                "data_uri": "data:image/jpeg;base64," + base64.b64encode(data).decode(),
            }
        )
    return result


def validate_inline(images):
    if not isinstance(images, (tuple, list)) or len(images) > 4:
        raise InvalidImage("photo_count")
    ids = set()
    hashes = set()
    for image in images:
        if not isinstance(image, dict) or set(image) != {
            "id",
            "sha256",
            "source_sha256",
            "data_uri",
        }:
            raise InvalidImage("inline_contract")
        uri = image["data_uri"]
        ident = image["id"]
        if ident not in ("photo-1", "photo-2", "photo-3", "photo-4") or ident in ids:
            raise InvalidImage("photo_identity")
        if (
            not isinstance(uri, str)
            or len(uri) > 2_800_000
            or not uri.startswith("data:image/jpeg;base64,")
        ):
            raise InvalidImage("inline_only")
        try:
            raw = base64.b64decode(uri.split(",", 1)[1], validate=True)
            digest = hashlib.sha256(raw).hexdigest()
            if digest != image["sha256"] or digest in hashes:
                raise InvalidImage("photo_digest")
            with Image.open(BytesIO(raw)) as photo:
                if (
                    photo.format != "JPEG"
                    or min(photo.size) < 32
                    or max(photo.size) > 1600
                    or photo.getexif()
                    or any(
                        marker != "APP0"
                        or len(segment) != 14
                        or not segment.startswith(b"JFIF\x00")
                        or segment[-2:] != b"\x00\x00"
                        for marker, segment in photo.applist
                    )
                ):
                    raise InvalidImage("photo_not_sanitized")
                photo.verify()
        except (OSError, ValueError, binascii.Error, Image.DecompressionBombError):
            raise InvalidImage("invalid_inline_image") from None
        ids.add(ident)
        hashes.add(digest)
