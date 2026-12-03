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
import re
import secrets
from pathlib import Path
import sqlite3
import time
import httpx
from PIL import Image, ImageDraw
from .provider import QwenConfig, build_request, _exchange, strict_json
from .images import normalize_images
from .budget import token_cost
from .store import canonical


ROOT = Path(__file__).parent
PROMPT_VERSION = "visual-probe-v2.txt"
PROBE_APP_ID = 0x41515035


class ProbeHold(ValueError):
    pass


def prepare():
    base = QwenConfig.from_env()
    cfg = QwenConfig(
        endpoint=base.endpoint,
        model=base.model,
        provider=base.provider,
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
    prompt = (ROOT / "prompts" / PROMPT_VERSION).read_text()
    request = build_request(
        cfg,
        prompt=prompt,
        context={
            "synthetic": True,
            "prompt_version": PROMPT_VERSION,
            "client_text": "Describe the shapes, colors and relative positions in the image.",
        },
        images=images,
    )
    if len(request.body_json.encode()) > 65536:
        raise ProbeHold("probe_payload_limit")
    return cfg, request


def validate_visual_response(value):
    if not isinstance(value, dict) or set(value) != {"schema", "background", "objects"}:
        raise ProbeHold("probe_schema")
    color = lambda v: isinstance(v, str) and re.fullmatch(r"[a-z]{1,32}", v)
    if value["schema"] != "agro.v7.visual-probe/v1" or not color(value["background"]):
        raise ProbeHold("probe_schema")
    items = value["objects"]
    if not isinstance(items, list) or len(items) != 2:
        raise ProbeHold("probe_schema")
    for item in items:
        if (
            not isinstance(item, dict)
            or set(item) != {"shape", "color", "position"}
            or item["shape"] not in ("circle", "square")
            or item["position"] not in ("left", "right")
            or not color(item["color"])
        ):
            raise ProbeHold("probe_schema")
    expected = strict_json((ROOT / "visual_probe_expected.json").read_bytes())
    order = lambda objects: sorted(canonical(x) for x in objects)
    return value["background"] == expected["background"] and order(items) == order(
        expected["objects"]
    )


def check():
    config, request = prepare()
    body = strict_json(request.body_json)
    image = next(
        p["image_url"]["url"]
        for p in body["messages"][1]["content"]
        if p["type"] == "image_url"
    )
    return {
        "mode": "check_only",
        "decision": "NO_GO",
        "live_hold": True,
        "provider": config.provider,
        "currency": "RUB" if config.provider == "proxyapi" else "USD",
        "cost_is_verified_cap": False,
        "model": config.model,
        "endpoint": config.endpoint,
        "region": "UNVERIFIED" if config.provider == "proxyapi" else "ap-southeast-1",
        "deployment_scope": "UNVERIFIED"
        if config.provider == "proxyapi"
        else "International",
        "credential_present": bool(config.api_key),
        "credential_verified": False,
        "endpoint_configured": config.endpoint != QwenConfig.endpoint,
        "config_sha256": config.digest,
        "request_sha256": request.digest,
        "prompt_version": PROMPT_VERSION,
        "prompt_sha256": hashlib.sha256(
            (ROOT / "prompts" / PROMPT_VERSION).read_bytes()
        ).hexdigest(),
        "expected_sha256": hashlib.sha256(
            (ROOT / "visual_probe_expected.json").read_bytes()
        ).hexdigest(),
        "image_sha256": hashlib.sha256(
            base64.b64decode(image.split(",", 1)[1])
        ).hexdigest(),
        "request_bytes": len(request.body_json.encode()),
        "maximum_request_bytes": 65536,
        "input_bound": config.max_input_tokens,
        "estimated_input_tokens": request.estimated_input_tokens,
        "requested_output_tokens": config.max_output_tokens,
        "output_bound": config.output_reservation_tokens,
        "calculated_maximum_micro": token_cost(
            300000000 if config.provider == "proxyapi" else 1500000,
            900000000 if config.provider == "proxyapi" else 4500000,
            config.max_input_tokens,
            config.output_reservation_tokens,
        ),
        "provider_hard_cap_verified": False,
        "synthetic_only": True,
        "reservation_state": "NOT_RESERVED",
        "authorized_dispatches": 0,
        "automatic_retries": 0,
        "privacy_clearance_verified": False,
        "account_access_verified": False,
        "evidence_levels": {
            "offline": "PASS",
            "provider_connectivity": "NOT_TESTED",
            "billable_multimodal": "NOT_TESTED",
            "external_billing": "NOT_VERIFIED",
        },
        "blockers": [
            "owner_authorization_missing",
            "account_and_region_unverified",
            "privacy_clearance_missing",
            "provider_hard_cap_unverified",
        ]
        + (
            [
                "proxyapi_visual_support_unverified",
                "proxyapi_case_accounting_not_enabled",
            ]
            if config.provider == "proxyapi"
            else []
        )
        + ([] if config.api_key else ["credential_missing"])
        + (
            []
            if config.endpoint != QwenConfig.endpoint
            else ["workspace_endpoint_missing"]
        ),
    }


def export_preflight(directory):
    """Export exact synthetic bytes for review, never an executable approval."""
    report = check()
    _, request = prepare()
    directory = Path(directory)
    directory.mkdir(mode=0o700, parents=False, exist_ok=False)
    body = strict_json(request.body_json)
    uri = next(
        p["image_url"]["url"]
        for p in body["messages"][1]["content"]
        if p["type"] == "image_url"
    )
    items = {
        "request.json": request.body_json.encode(),
        "synthetic.jpg": base64.b64decode(uri.split(",", 1)[1]),
        "expected.json": (ROOT / "visual_probe_expected.json").read_bytes(),
        "schema.json": (ROOT / "visual_probe_schema.json").read_bytes(),
        "preflight.json": (
            json.dumps(report, ensure_ascii=False, indent=2) + "\n"
        ).encode(),
    }
    for name, raw in items.items():
        dest = directory / name
        dest.write_bytes(raw)
        dest.chmod(0o600)
    return report


def execute(authorization_path, approval_sha256):
    """Explicit authorization required; tests replace HTTPTransport before entry."""
    cfg, request = prepare()
    proxy = cfg.provider == "proxyapi"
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
        "budget_id",
        "experimental_budget_micro",
        "prompt_version",
        "prompt_sha256",
        "expected_sha256",
    }
    if proxy:
        required |= {"provider", "currency", "provider_hard_cap_verified"}
    if (
        not isinstance(auth, dict)
        or set(auth) != required
        or auth["schema"]
        != (
            "agro.v7.live-probe-authorization/v3"
            if proxy
            else "agro.v7.live-probe-authorization/v2"
        )
    ):
        raise ProbeHold("authorization_schema")
    if proxy and (
        auth["provider"] != "proxyapi"
        or auth["currency"] != "RUB"
        or auth["provider_hard_cap_verified"] is not False
    ):
        raise ProbeHold("provider_currency_scope_mismatch")
    pinned = check()
    if (
        any(
            auth[k] != pinned[k]
            for k in ("prompt_version", "prompt_sha256", "expected_sha256")
        )
        or not cfg.api_key
        or "offline." in cfg.endpoint
        or auth["model"] != ("qwen/qwen4-max" if proxy else "qwen4-max")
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
        "budget_id",
    ):
        if not isinstance(auth[key], str) or not auth[key].strip():
            raise ProbeHold("missing_review_evidence")
    if (
        type(auth["expires"]) is not int
        or not time.time() < auth["expires"] < time.time() + 86400
    ):
        raise ProbeHold("authorization_expired")
    if proxy:
        if auth["region"] != "UNVERIFIED" or auth["deployment_scope"] != "UNVERIFIED":
            raise ProbeHold("probe_region_not_reviewed")
    elif (
        auth["region"] != "ap-southeast-1"
        or auth["deployment_scope"] != "International"
        or ".ap-southeast-1.maas.aliyuncs.com/" not in cfg.endpoint
    ):
        raise ProbeHold("probe_region_not_reviewed")
    for key in ("cap_micro", "input_rate", "output_rate", "experimental_budget_micro"):
        if type(auth[key]) is not int or auth[key] <= 0:
            raise ProbeHold("invalid_budget")
    if auth["input_rate"] < (300000000 if proxy else 1500000) or auth["output_rate"] < (
        900000000 if proxy else 4500000
    ):
        raise ProbeHold("tariff_below_documented_floor")
    bound = token_cost(
        auth["input_rate"],
        auth["output_rate"],
        cfg.max_input_tokens,
        cfg.output_reservation_tokens,
    )
    if not (
        bound <= auth["cap_micro"] <= (10_000_000 if proxy else 100000)
        and auth["cap_micro"] <= auth["experimental_budget_micro"] <= 10_000_000
    ):
        raise ProbeHold("probe_cap_exceeded")
    # ProxyAPI hard cap is unverified: retain the full approved 10 RUB exposure.
    reserved = auth["cap_micro"] if proxy else bound
    ledger = Path(auth["ledger_path"])
    if (
        not ledger.is_absolute()
        or ledger.is_symlink()
        or not ledger.parent.is_dir()
        or any(p.is_symlink() for p in ledger.parents)
        or ledger.parent.stat().st_mode & 0o077
    ):
        raise ProbeHold("private_ledger_required")
    wire_transport = httpx.HTTPTransport(retries=0)
    if type(wire_transport) is not httpx.MockTransport:
        try:
            cfg.require_live_profile()
        except ValueError:
            wire_transport.close()
            raise ProbeHold("proxyapi_profile_required") from None
    # Exclusive creation makes the authorization one-shot across crashes/restarts.
    fd = os.open(ledger, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
    os.close(fd)
    attempt_id = secrets.token_hex(16)
    with sqlite3.connect(ledger) as db:
        db.execute("PRAGMA synchronous=FULL")
        db.execute("PRAGMA foreign_keys=ON")
        db.execute(f"PRAGMA application_id={PROBE_APP_ID}")
        db.execute("PRAGMA user_version=2")
        db.execute(
            "CREATE TABLE authority(id INTEGER PRIMARY KEY CHECK(id=1),sha256 TEXT NOT NULL,document TEXT NOT NULL)"
        )
        db.execute(
            "CREATE TABLE attempt(id INTEGER PRIMARY KEY CHECK(id=1),attempt_id TEXT NOT NULL UNIQUE,request_hash TEXT NOT NULL,request_json TEXT NOT NULL,reserved_micro INTEGER NOT NULL,created REAL NOT NULL)"
        )
        db.execute(
            "CREATE TABLE outcome(attempt_id TEXT PRIMARY KEY REFERENCES attempt(attempt_id),state TEXT NOT NULL,result TEXT NOT NULL,created REAL NOT NULL)"
        )
        # Read-only compatibility view: intent persists UNKNOWN until one outcome.
        db.execute(
            "CREATE VIEW probe AS SELECT a.sha256 AS authority_hash,t.request_hash,t.reserved_micro,coalesce(o.state,'UNKNOWN') AS state,o.result FROM authority a JOIN attempt t ON t.id=a.id LEFT JOIN outcome o ON o.attempt_id=t.attempt_id"
        )
        for table in ("authority", "attempt", "outcome"):
            for verb in ("UPDATE", "DELETE"):
                db.execute(
                    f"CREATE TRIGGER {table}_no_{verb.lower()} BEFORE {verb} ON {table} BEGIN SELECT RAISE(ABORT,'immutable'); END"
                )
        db.execute(
            "INSERT INTO authority VALUES(1,?,?)", (approval_sha256, canonical(auth))
        )
        db.execute(
            "INSERT INTO attempt VALUES(1,?,?,?,?,?)",
            (attempt_id, request.digest, request.body_json, reserved, time.time()),
        )
    # Durable UNKNOWN precedes all possible network side effects. No HTTP retries.
    response = _exchange(cfg, request, wire_transport, _authorized_probe=proxy)
    result = {
        "evidence_source": "offline_simulation"
        if isinstance(wire_transport, httpx.MockTransport)
        else "provider_response",
        "provider": cfg.provider,
        "currency": "RUB" if proxy else "USD",
        "provider_hard_cap_verified": False,
        "planning_estimate_micro": bound,
        "attempt_id": attempt_id,
        "request_sha256": request.digest,
        "prompt_version": PROMPT_VERSION,
        "http_status": response.http_status,
        "reported_model": response.reported_model,
        "reasoning_tokens": response.reasoning_tokens,
        "transport_request_id": response.transport_request_id,
        "provider_error_code": response.provider_error_code,
        "response_body_sha256": response.body_sha256,
        "response_content_sha256": response.content_hash,
        "billing_status": "UNRECONCILED",
        "externally_confirmed_micro": None,
        "reserved_micro": reserved,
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
    result["retained_exposure_micro"] = max(reserved, result.get("reported_micro", 0))
    result["structured_result"] = (
        strict_json(response.content) if result["schema_valid"] else None
    )
    with sqlite3.connect(ledger) as db:
        db.execute("PRAGMA foreign_keys=ON")
        db.execute(
            "INSERT INTO outcome VALUES(?,?,?,?)",
            (attempt_id, state, canonical(result), time.time()),
        )
    return dict(result, state=state)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--execute", action="store_true")
    parser.add_argument("--export", type=Path)
    parser.add_argument("--authorization")
    parser.add_argument("--approval-sha256")
    args = parser.parse_args()
    if args.execute and args.export:
        parser.error("export and execute are mutually exclusive")
    try:
        if args.execute:
            if not args.authorization or not args.approval_sha256:
                parser.error("explicit pinned authorization required")
            result = execute(args.authorization, args.approval_sha256)
        else:
            result = export_preflight(args.export) if args.export else check()
    except Exception:
        parser.exit(
            2,
            "Probe refused or interrupted; inspect the private ledger. No automatic retry.\n",
        )
    print(json.dumps(result, ensure_ascii=False))


if __name__ == "__main__":
    main()
