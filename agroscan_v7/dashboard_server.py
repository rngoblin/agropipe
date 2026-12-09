"""Loopback entry point for the existing dashboard behind trusted HTTPS."""

import argparse
import re
from pathlib import Path

from . import commercial, dashboard, dashboard_crm, lifecycle
from .private_files import private_read
from .provider import LIVE_ENDPOINT, LIVE_MODEL, LIVE_PROVIDER, QwenConfig, strict_json
from .store import Conflict, Store


def load_profile(path, *, recovery_config=None, admission_profile=None):
    profile = strict_json(private_read(path, 8192))
    required = {"schema", "database", "public_origin", "bot", "crm_origin", "crm_profile",
                "management_profile", "accounts"}
    if (not isinstance(profile, dict) or not required <= profile.keys() <= required | {"qwen_profile"}
            or profile["schema"] != "agro.v7.dashboard/v1"):
        raise ValueError("invalid_dashboard_profile")
    accounts = {}
    for entry in profile["accounts"]:
        if set(entry) != {"name", "role", "token_file"} or not re.fullmatch(r"[a-zA-Z0-9_-]{1,48}", entry["name"]):
            raise ValueError("invalid_dashboard_account")
        token = private_read(entry["token_file"], 129).decode("ascii").removesuffix("\n")
        if not re.fullmatch(r"[a-zA-Z0-9_-]{43,128}", token) or token in accounts:
            raise ValueError("invalid_dashboard_credentials")
        accounts[token] = lifecycle.Actor(entry["name"], entry["role"])

    destination = Path(profile["database"])
    if (not destination.is_absolute() or destination.resolve() != destination or not destination.is_file()
            or destination.stat().st_mode & 0o077 or destination.parent.stat().st_mode & 0o077):
        raise ValueError("private_dashboard_database_required")
    store = Store(destination)
    with store.db() as db:
        if not commercial.has_registry(db):
            raise Conflict("commercial_registry_required")

    runtime = commercial.CRM.from_profile(profile["crm_profile"], allowed_origin=profile["crm_origin"])
    management = dashboard_crm.Management.from_profile(profile["management_profile"], allowed_origin=profile["crm_origin"])
    if "qwen_profile" in profile and recovery_config is not None:
        raise ValueError("duplicate_dashboard_qwen_profile")
    qwen = load_qwen(profile["qwen_profile"]) if "qwen_profile" in profile else recovery_config
    if admission_profile is not None and admission_profile.dashboard_admission:
        if (admission_profile.bot != profile["bot"] or admission_profile.origin != profile["crm_origin"]
                or admission_profile.store_path != store.path):
            raise Conflict("dashboard_admission_scope_required")
    else:
        admission_profile = None
    return dashboard.create_app(store, None, accounts, management=management, runtime_crm=runtime,
                                bot=profile["bot"], public_origin=profile["public_origin"], recovery_config=qwen,
                                admission_profile=admission_profile)


def load_qwen(path):
    data = strict_json(private_read(path, 4096))
    if set(data) != {"key_file", "timing"}:
        raise ValueError("invalid_dashboard_qwen_profile")
    allowed = {"timeout_seconds", "connect_timeout_seconds", "read_timeout_seconds",
               "write_timeout_seconds", "pool_timeout_seconds", "max_input_tokens", "max_output_tokens"}
    if not isinstance(data["timing"], dict) or not data["timing"].keys() <= allowed:
        raise ValueError("invalid_dashboard_qwen_profile")
    key = private_read(data["key_file"], 513).decode("ascii").removesuffix("\n")
    config = QwenConfig(provider=LIVE_PROVIDER, endpoint=LIVE_ENDPOINT, model=LIVE_MODEL,
                        api_key=key, **data["timing"])
    config.require_live_profile()
    return config


def main():
    import uvicorn

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--profile", required=True)
    parser.add_argument("--port", type=int, default=8791)
    args = parser.parse_args()
    try:
        app = load_profile(args.profile)
    except (OSError, ValueError, TypeError, KeyError, Conflict):
        raise SystemExit("Dashboard profile rejected") from None
    uvicorn.run(app, host="127.0.0.1", port=args.port, proxy_headers=True,
                forwarded_allow_ips="127.0.0.1", access_log=False)


if __name__ == "__main__":
    main()
