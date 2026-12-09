"""Prepare and preflight a photo-only ProxyAPI control without sending requests."""

import argparse
import base64
import json
from io import BytesIO
from pathlib import Path
from PIL import Image

from agroscan_v7.pipeline import inference_request, normalize
from agroscan_v7.provider import LIVE_ENDPOINT, LIVE_MODEL, LIVE_PROVIDER, QwenConfig


def prepare(photos, target):
    if not 2 <= len(photos) <= 4 or len(set(photos)) != len(photos):
        raise ValueError("two to four distinct photo paths required")
    media_types = {"JPEG": "image/jpeg", "PNG": "image/png", "WEBP": "image/webp"}
    inputs = []
    for index, file in enumerate(photos, 1):
        if not file.is_file() or file.stat().st_size > 2_000_000:
            raise ValueError("invalid input frame")
        raw = file.read_bytes()
        with Image.open(BytesIO(raw)) as photo:
            media = media_types[photo.format]
        inputs.append({"id": f"photo-{index}", "media_type": media, "base64": base64.b64encode(raw).decode()})
    payload = {"crop": "UNKNOWN", "context": {}, "photos": inputs, "text": ""}
    original = normalize(payload)
    sanitized = [{"id": item["id"], "media_type": "image/jpeg",
                  "base64": item["data_uri"].split(",", 1)[1]} for item in original["images"]]
    payload = {**payload, "photos": sanitized}
    normalized = {**normalize(payload), "visual_first": True, "extended_phenology": True}
    config = QwenConfig(provider=LIVE_PROVIDER, endpoint=LIVE_ENDPOINT, model=LIVE_MODEL)
    request, _, _, _ = inference_request(config, normalized)
    target.mkdir(mode=0o700, exist_ok=False)
    result = {
        "provider": LIVE_PROVIDER, "model": LIVE_MODEL, "prepared_stage": "OBSERVING",
        "requests_sent": 0, "observing_request_sha256": request.digest,
        "estimated_input_tokens": request.estimated_input_tokens,
        "max_input_tokens": config.max_input_tokens,
        "original_photo_sha256": [item["source_sha256"] for item in original["images"]],
        "sanitized_photo_sha256": [item["source_sha256"] for item in normalized["images"]],
    }
    for name, value in (("photos-only.json", payload), ("preflight.json", result)):
        path = target / name
        path.touch(mode=0o600, exist_ok=False)
        path.write_text(json.dumps(value, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("photos", type=Path, nargs="+")
    args = parser.parse_args()
    print(json.dumps(prepare(args.photos, args.out), ensure_ascii=False))


if __name__ == "__main__":
    main()
