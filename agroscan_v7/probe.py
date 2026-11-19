"""Future one-shot paid diagnostic. Default is configuration CHECK ONLY.

Normal runtime never imports this command; offline tests replace the HTTP transport. --execute needs an exact pinned
private authorization document and an unused, authorization-bound ledger path.
"""

import argparse
import base64
import hashlib
from io import BytesIO
import json
import os
from pathlib import Path
import sqlite3
import time
import httpx
from PIL import Image, ImageDraw
from .provider import QwenConfig, build_request, _exchange, strict_json
from .images import normalize_images
from .budget import token_cost
from .store import canonical


class ProbeHold(ValueError):
    pass


def prepare():
    base = QwenConfig.from_env()
    cfg = QwenConfig(
        endpoint=base.endpoint,
        api_key=base.api_key,
        max_input_tokens=20000,
        max_output_tokens=512,
    )
    picture = Image.new("RGB", (384, 256), "white")
    draw = ImageDraw.Draw(picture)
    draw.ellipse((32, 72, 144, 184), fill="red")
    draw.rectangle((240, 72, 352, 184), fill="blue")
    out = BytesIO()
    picture.save(out, format="PNG")
    images = normalize_images(
        [
            {
                "id": "photo-1",
                "media_type": "image/png",
                "base64": base64.b64encode(out.getvalue()).decode(),
            }
        ]
    )
    prompt = (
        "Inspect the supplied image, not this text. Return only JSON with exactly "
        "schema='agro.v7.visual-probe/v1', background (color name), and objects "
        "(array of exactly two objects, each with shape, color, position). "
        "Use lowercase English color names, circle or square for shape and left "
        "or right for position. Report only what is visible. No extra fields."
    )
    request = build_request(
        cfg,
        prompt=prompt,
        context={
            "synthetic": True,
            "client_text": "Describe the shapes, colors and relative positions in the image.",
        },
        images=images,
    )
    return cfg, request


def validate_visual_response(value):
    if not isinstance(value, dict) or set(value) != {"schema", "background", "objects"}:
        raise ProbeHold("probe_schema")
    if value["schema"] != "agro.v7.visual-probe/v1" or not isinstance(
        value["background"], str
    ):
        raise ProbeHold("probe_schema")
    items = value["objects"]
    if not isinstance(items, list) or len(items) != 2:
        raise ProbeHold("probe_schema")
    for item in items:
        if (
            not isinstance(item, dict)
            or set(item) != {"shape", "color", "position"}
            or any(not isinstance(v, str) or len(v) > 32 for v in item.values())
        ):
            raise ProbeHold("probe_schema")
    return value["background"] == "white" and sorted(
        (x["shape"], x["color"], x["position"]) for x in items
    ) == [("circle", "red", "left"), ("square", "blue", "right")]


def check():
    config, request = prepare()
    return {
        "mode": "check_only",
        "live_hold": True,
        "model": config.model,
        "endpoint": config.endpoint,
        "credential_present": bool(config.api_key),
        "config_sha256": config.digest,
        "request_sha256": request.digest,
        "input_bound": config.max_input_tokens,
        "requested_output_tokens": config.max_output_tokens,
        "output_bound": config.output_reservation_tokens,
    }


def execute(authorization_path, approval_sha256):
    """Explicit authorization required; tests replace HTTPTransport before entry."""
    cfg, request = prepare()
    path = Path(authorization_path)
    if (
        not path.is_absolute()
        or path.is_symlink()
        or not path.is_file()
        or path.stat().st_mode & 0o077
        or any(p.is_symlink() for p in path.parents)
        or path.stat().st_size > 16000
    ):
        raise ProbeHold("private_authorization_required")
    raw = path.read_bytes()
    if hashlib.sha256(raw).hexdigest() != approval_sha256:
        raise ProbeHold("approval_hash_mismatch")
    auth = strict_json(raw)
    required = {
        "schema",
        "model",
        "config_sha256",
        "request_sha256",
        "ledger_path",
        "authorized_by",
        "approval_reference",
        "region",
        "deployment_scope",
        "privacy_review_reference",
        "expires",
        "cap_micro",
        "input_rate",
        "output_rate",
        "pricing_version",
    }
    if (
        not isinstance(auth, dict)
        or set(auth) != required
        or auth["schema"] != "agro.v7.live-probe-authorization/v1"
    ):
        raise ProbeHold("authorization_schema")
    if (
        not cfg.api_key
        or "offline." in cfg.endpoint
        or auth["model"] != "qwen4-max"
        or cfg.model != auth["model"]
        or auth["config_sha256"] != cfg.digest
        or auth["request_sha256"] != request.digest
    ):
        raise ProbeHold("scope_mismatch")
    for key in (
        "authorized_by",
        "approval_reference",
        "region",
        "deployment_scope",
        "privacy_review_reference",
        "pricing_version",
    ):
        if not isinstance(auth[key], str) or not auth[key].strip():
            raise ProbeHold("missing_review_evidence")
    if (
        type(auth["expires"]) is not int
        or not time.time() < auth["expires"] < time.time() + 86400
    ):
        raise ProbeHold("authorization_expired")
    if (
        auth["region"] != "ap-southeast-1"
        or auth["deployment_scope"] != "International"
        or ".ap-southeast-1.maas.aliyuncs.com/" not in cfg.endpoint
    ):
        raise ProbeHold("probe_region_not_reviewed")
    for key in ("cap_micro", "input_rate", "output_rate"):
        if type(auth[key]) is not int or auth[key] <= 0:
            raise ProbeHold("invalid_budget")
    if auth["input_rate"] < 1500000 or auth["output_rate"] < 4500000:
        raise ProbeHold("tariff_below_documented_floor")
    bound = token_cost(
        auth["input_rate"],
        auth["output_rate"],
        cfg.max_input_tokens,
        cfg.output_reservation_tokens,
    )
    if not bound <= auth["cap_micro"] <= 100000:
        raise ProbeHold("probe_cap_exceeded")
    ledger = Path(auth["ledger_path"])
    if (
        not ledger.is_absolute()
        or ledger.is_symlink()
        or not ledger.parent.is_dir()
        or any(p.is_symlink() for p in ledger.parents)
        or ledger.parent.stat().st_mode & 0o077
    ):
        raise ProbeHold("private_ledger_required")
    # Exclusive creation makes the authorization one-shot across crashes/restarts.
    fd = os.open(ledger, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
    os.close(fd)
    with sqlite3.connect(ledger) as db:
        db.execute("PRAGMA synchronous=FULL")
        db.execute(
            "CREATE TABLE probe(authority_hash TEXT,request_hash TEXT,reserved_micro INTEGER,state TEXT,result TEXT)"
        )
        db.execute(
            "INSERT INTO probe VALUES(?,?,?,?,NULL)",
            (approval_sha256, request.digest, bound, "UNKNOWN"),
        )
    # Durable UNKNOWN precedes all possible network side effects. No HTTP retries.
    response = _exchange(cfg, request, httpx.HTTPTransport(retries=0))
    result = {
        "category": response.category,
        "request_id": response.request_id,
        "elapsed_seconds": response.elapsed,
        "input_tokens": response.usage.input_tokens if response.usage else None,
        "output_tokens": response.usage.output_tokens if response.usage else None,
        "schema_valid": False,
    }
    if response.category == "success":
        try:
            result["interpretation_matches"] = validate_visual_response(
                strict_json(response.content)
            )
            result["schema_valid"] = True
        except ValueError:
            pass
    state = "UNKNOWN"
    if response.usage:
        actual = token_cost(
            auth["input_rate"],
            auth["output_rate"],
            response.usage.input_tokens,
            response.usage.output_tokens,
        )
        result["reported_micro"] = actual
        state = (
            "REPORTED"
            if (
                actual <= bound
                and response.usage.input_tokens <= cfg.max_input_tokens
                and response.usage.output_tokens <= cfg.output_reservation_tokens
            )
            else "DISCREPANCY"
        )
    with sqlite3.connect(ledger) as db:
        db.execute("UPDATE probe SET state=?,result=?", (state, canonical(result)))
    return dict(result, state=state)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--execute", action="store_true")
    parser.add_argument("--authorization")
    parser.add_argument("--approval-sha256")
    args = parser.parse_args()
    if args.execute:
        if not args.authorization or not args.approval_sha256:
            parser.error("explicit pinned authorization required")
        result = execute(args.authorization, args.approval_sha256)
    else:
        result = check()
    print(json.dumps(result, ensure_ascii=False))


if __name__ == "__main__":
    main()
