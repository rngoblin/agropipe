"""Server A operator entrypoint for the closed seven-day pilot."""

import argparse
from dataclasses import asdict
import hashlib
import json
import os
from pathlib import Path
import stat
from types import SimpleNamespace
from urllib.parse import quote, urlsplit

import httpx

from agroscan_v7 import access, budget, closed_e2e, closed_pilot, lifecycle, service, technical_recovery, texts
from agroscan_v7.commercial import CRM, CRM_PATH
from agroscan_v7.ingress_bridge import IngressBridge
from agroscan_v7.max_http import API, MAXHTTPTransport, valid_message_id
from agroscan_v7.private_files import private_read
from agroscan_v7.store import Conflict, Store, canonical
from agroscan_v7.voice import LocalVoice


ROOT = Path("/run/agro-v7-pilot")
STATE = ROOT / "state"
ROUTE = ROOT / "route" / "route.sqlite"
DATABASE = STATE / "data.sqlite"
ORIGIN = "https://isolated-crm.test"
OPERATOR = lifecycle.Actor("closed-pilot-operator", "admin")


def private_text(path):
    return private_read(path, 8192).decode().strip()


def config_file(name, content):
    path = STATE / name
    temp = path.with_suffix(path.suffix + ".new")
    with temp.open("x", encoding="utf-8") as file:
        file.write(canonical(content))
    temp.replace(path)
    return path


def credential(name):
    # LoadCredential mounts a root-owned 0440 file for the service user.
    directory = Path(os.environ["CREDENTIALS_DIRECTORY"])
    if directory.parent != Path("/run/credentials") or name not in ("max", "qwen"):
        raise Conflict("pilot_credential_directory_invalid")
    info = directory.lstat()
    if not stat.S_ISDIR(info.st_mode) or info.st_uid != 0 or info.st_mode & 0o027:
        raise Conflict("pilot_credential_directory_invalid")
    descriptor = os.open(directory / name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(descriptor, "rb") as file:
        info = os.fstat(file.fileno())
        if (not stat.S_ISREG(info.st_mode) or info.st_uid != 0 or stat.S_IMODE(info.st_mode) not in (0o400, 0o440)
                or not 1 <= info.st_size <= 8192):
            raise Conflict("pilot_credential_file_invalid")
        return file.read(8193).decode().strip()


def qwen():
    os.environ["AGROSCAN_V7_QWEN_API_KEY"] = credential("qwen")
    return service.worker_config()


def max_check(token, bot):
    def endpoint(raw):
        value = urlsplit(raw)
        if any((value.username, value.password, value.query, value.fragment)):
            raise Conflict("max_subscription_scope_mismatch")
        return value.scheme, value.hostname, value.port or 443, value.path

    with httpx.Client(timeout=8, follow_redirects=False, trust_env=False) as client:
        responses = [client.get(API + endpoint, headers={"Authorization": token})
                     for endpoint in ("/me", "/subscriptions")]
    me, listing = (response.json() for response in responses if response.status_code == 200)
    expected = private_text(STATE / "webhook-origin")
    if str(me["user_id"]) != bot or [endpoint(s["url"]) for s in listing["subscriptions"]] != [endpoint(expected)]:
        raise Conflict("max_subscription_scope_mismatch")


def prepare(store, release, bot, subject):
    if lifecycle.controls(store) != {"inference_hold": 1, "delivery_hold": 1}:
        raise Conflict("activation_requires_both_holds")
    LocalVoice.from_file(STATE / "voice.json")
    max_check(credential("max"), bot)
    crm_file = config_file("crm.json", {"schema": "agro.v7.crm/v1", "endpoint": ORIGIN + CRM_PATH,
                          "token_file": str(STATE / "crm-token"), "tls_ca_file": str(STATE / "crm-ca.crt"),
                          "unix_socket": "/run/agro-v7-pilot-crm/https.sock"})
    entitlement = CRM.from_profile(crm_file, allowed_origin=ORIGIN).resolve(bot, subject, store.now())
    if not entitlement.expires or entitlement.remaining < budget.PILOT_CASES:
        raise Conflict("initial_pilot_quota_unavailable")
    config = qwen()
    expires = int(store.now()) + closed_pilot.DURATION
    if entitlement.expires < expires:
        raise Conflict("pilot_crm_expires_too_soon")
    headroom = budget.PILOT_LIMIT_MICRO
    reserve = budget.token_cost(closed_e2e.INPUT_RATE, closed_e2e.OUTPUT_RATE,
                                config.max_input_tokens, config.output_reservation_tokens)
    policy = budget.BudgetPolicy(
        config.digest, expires, global_micro=headroom, daily_micro=headroom, request_micro=reserve,
        case_micro=reserve * budget.PILOT_CALLS, max_calls=budget.PILOT_CALLS, provider="proxyapi",
        currency="RUB", scope="closed_pilot", model=config.model, input_rate=closed_e2e.INPUT_RATE,
        output_rate=closed_e2e.OUTPUT_RATE, pricing_version="proxyapi-qwen4-max-rub",
        budget_id="agroscan-v7-pilot-2026-12-07", template_sha256=budget.template_digest(),
        database_path=str(DATABASE), external_headroom_micro=headroom, evidence_expires=expires,
        maximum_exposure_verified=True, approval_reference="owner: AGROSCAN V7 PILOT GO 2026-12-07",
        permission_reference="one-time cap 6100 RUB, qwen/qwen4-max, balance permission",
        exposure_review_reference="verified zero debit and request reservations before activation",
    )
    with store.db() as db:
        installed = db.execute("SELECT 1 FROM sqlite_master WHERE name='closed_pilot_authority'").fetchone()
    if not installed:
        authority = config_file("approval.json", {"schema": closed_pilot.VERSION, "policy": asdict(policy),
                                "bot": bot, "members": {subject: entitlement.company}, "crm_origin": ORIGIN,
                                "key_sha256": hashlib.sha256(config.api_key.encode()).hexdigest()})
        closed_pilot.install(store, authority, hashlib.sha256(authority.read_bytes()).hexdigest(), config)
    snapshot = closed_e2e.verify_billing(store, config)
    with store.db() as db:
        policy = closed_pilot.current_policy(db)
        members = closed_pilot.members_for(db)
    if members.get(subject) != entitlement.company or entitlement.expires < policy.expires:
        raise Conflict("pilot_roster_scope_mismatch")
    IngressBridge(Store(ROUTE), secret=private_text(STATE / "bridge-secret"), pilot_user=None)
    route = config_file("route.json", {"schema": "agro.v7.max-route/v1", "route_db": str(ROUTE),
                       "accept_new_v7": True, "legacy_new_events": False, "exclusive_v7": True,
                       "bot": bot, "v7_users": sorted(members), "legacy_users": [],
                       "internal_secret_file": str(STATE / "bridge-secret")})
    config_file("commercial.json", {"schema": "agro.v7.commercial-runtime/v1", "database_path": str(DATABASE),
                "release": release, "bot": bot, "route_profile": str(route), "crm_profile": str(crm_file),
                "crm_origin": ORIGIN})
    print("PILOT_PREFLIGHT_HELD", policy.expires, snapshot["limit_micro"], snapshot["billed_micro"], len(members))


def serve(release, bot, subject):
    import uvicorn

    config = qwen()
    os.environ.update({
        "AGROSCAN_ACCESS_MODE": "open_beta", "AGROSCAN_V7_BRIDGE_SECRET": private_text(STATE / "bridge-secret"),
        "AGROSCAN_V7_MAX_BOT_TOKEN": credential("max"), "AGROSCAN_V7_MAX_USER_ID": subject,
        "AGROSCAN_V7_MAX_BOT_ID": bot, "AGROSCAN_V7_DIRECT_MAX": "1", "AGROSCAN_V7_PUBLIC_WORKER": "1",
        "AGROSCAN_V7_COMMERCIAL_RUNTIME": "1", "AGROSCAN_V7_AUTO_RELEASE": "0", "AGROSCAN_V7_CLOSED_SAFE_PDF": "1",
        "AGROSCAN_V7_RECOMMENDATION_COUNTRY": "RU",
    })
    app = service.build_app(SimpleNamespace(db=str(DATABASE), release=release,
                            voice_config=str(STATE / "voice.json"),
                            commercial_config=str(STATE / "commercial.json"), closed_pilot=True,
                            technical_profile=STATE / "technical-recipient"))
    dashboard_profile = STATE / "dashboard.json"
    if dashboard_profile.exists():
        from agroscan_v7.dashboard_server import load_profile

        app.mount("/dashboard-v7", load_profile(dashboard_profile, recovery_config=config))
    uvicorn.run(app, host="127.0.0.1", port=8077, access_log=False)


def notify(store, bot, subject):
    token = credential("max")
    max_check(token, bot)
    with store.db(write=True) as db:
        if any(db.execute("SELECT inference_hold,delivery_hold FROM controls").fetchone()):
            raise Conflict("pilot_paused")
        budget.require_worker_authority(store, db, closed_pilot.current_policy(db), recipient=subject)
        if db.execute("SELECT 1 FROM admin_audit WHERE action='PILOT_INVITATION_SENDING'").fetchone():
            raise Conflict("pilot_invitation_already_attempted")
        lifecycle.audit(store, db, OPERATOR, "PILOT_INVITATION_SENDING", "first participant")
    with httpx.Client(trust_env=False, follow_redirects=False, timeout=8) as client:
        transport = MAXHTTPTransport(token, client=client, media_hosts={"st.max.ru"}, recipient=subject)
        reply = transport.send_notice(subject, texts.PILOT_NOTICE + "\n\n" + texts.TEXT["welcome"])["message"]
        mid = reply["body"]["mid"]
        if str(reply["recipient"]["user_id"]) != subject or not valid_message_id(mid):
            raise Conflict("pilot_invitation_receipt_mismatch")
        lookup = client.get(API + "/messages/" + quote(mid, safe=""), headers={"Authorization": token})
        lookup.raise_for_status()
        item = lookup.json()
        message = item.get("message", item)
        if str(message["recipient"]["user_id"]) != subject or message["body"]["mid"] != mid:
            raise Conflict("pilot_invitation_receipt_mismatch")
    with store.db(write=True) as db:
        lifecycle.audit(store, db, OPERATOR, "PILOT_INVITATION_ACK", "first participant")
    print("PILOT_WELCOME_CONFIRMED_IN_MAX")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", choices=("prepare", "serve", "arm", "hold", "status", "balance", "notify",
                                           "upgrade-check", "rebind", "rollback-bind", "retry-analysis", "prove-unsubmitted", "resume-unsubmitted", "configure-menu"))
    args = parser.parse_args()
    os.umask(0o077)
    store = Store(DATABASE)
    release = private_text(STATE / "release")
    bot, subject = (access.identity(private_text(STATE / item)) for item in ("bot-id", "first-recipient"))
    if args.command == "prepare":
        prepare(store, release, bot, subject)
    elif args.command == "serve":
        serve(release, bot, subject)
    elif args.command == "configure-menu":
        from agroscan_v7.bot_menu import configure
        import time
        with httpx.Client(transport=httpx.HTTPTransport(retries=0,trust_env=False),trust_env=False) as client:
            result=configure(client,credential('max'),bot,
                             backup=STATE / ('menu-before-'+str(time.time_ns())+'.json'))
        print('PILOT_MENU_VERIFIED',canonical(result))
    elif args.command == "notify":
        notify(store, bot, subject)
    elif args.command == "balance":
        print(canonical(closed_e2e.verify_billing(store, qwen())))
    elif args.command in ("prove-unsubmitted", "resume-unsubmitted"):
        from agroscan_v7 import unsubmitted
        case = os.environ["PILOT_RECOVERY_CASE"]
        recipient = access.identity(os.environ["PILOT_RECOVERY_RECIPIENT"])
        if args.command == "prove-unsubmitted":
            print("PILOT_UNSUBMITTED_PROVED", unsubmitted.record(store, case, recipient))
        else:
            config = qwen()
            closed_e2e.verify_billing(store, config, before_dispatch=True)
            crm = CRM.from_profile(STATE / "crm.json", allowed_origin=ORIGIN)
            entitlement = crm.resolve(bot, recipient, store.now())
            closed_pilot.require_member(store, recipient, entitlement.company)
            print("PILOT_UNSUBMITTED_QUEUED", unsubmitted.schedule(store, case, recipient, config))
    elif args.command == "retry-analysis":
        config = qwen()
        case = os.environ["PILOT_RECOVERY_CASE"]
        crm = CRM.from_profile(STATE / "crm.json", allowed_origin=ORIGIN)
        entitlement = crm.resolve(bot, subject, store.now())
        from agroscan_v7.commercial import require_binding

        closed_pilot.require_member(store, subject, entitlement.company)
        closed_e2e.verify_billing(store, config, before_dispatch=True)
        with store.db(write=True) as db:
            require_binding(db, case, entitlement, bot, subject)
            stage = technical_recovery.schedule(store, db, case, config, recipient=subject, actor="operator")
        print("PILOT_TECHNICAL_RECOVERY_QUEUED", stage)
    elif args.command == "status":
        closed_pilot_status(store)
    elif args.command == "upgrade-check":
        with store.db() as db:
            policy, billed, calls = closed_pilot.upgrade_snapshot(store, db)
        print("PILOT_UPGRADE_QUIESCENT", policy.template_sha256, policy.expires, billed, calls)
    elif args.command in ("rebind", "rollback-bind"):
        target = os.environ["PILOT_TARGET_RELEASE"]
        receipt = closed_pilot.rebind_revision(
            store, OPERATOR, qwen(), previous_template=os.environ["PILOT_PREVIOUS_TEMPLATE"],
            release=target, rollback=args.command == "rollback-bind",
        )
        # A failed write is handled by the launcher before either hold is released.
        profile = json.loads(private_text(STATE / "commercial.json"))
        config_file("commercial.json", {**profile, "release": target})
        tmp = STATE / "release.upgrade"
        with tmp.open("x", encoding="ascii") as output:
            output.write(target + "\n")
        tmp.replace(STATE / "release")
        print("PILOT_REVISION_REBOUND", canonical(receipt))
    else:
        arm = args.command == "arm"
        with store.db(write=True) as db:
            if arm:
                budget.require_worker_authority(store, db, closed_pilot.current_policy(db))
                if tuple(db.execute("SELECT inference_hold,delivery_hold FROM controls").fetchone()) != (1, 1):
                    raise Conflict("activation_requires_both_holds")
            db.execute("UPDATE controls SET inference_hold=?,delivery_hold=? WHERE id=1", (int(not arm), int(not arm)))
            lifecycle.audit(store, db, OPERATOR, "PILOT_ARMED" if arm else "PILOT_STOP", "both holds")
        print("PILOT_ARMED" if arm else "PILOT_HOLD_HOLD")


def closed_pilot_status(store):
    with store.db() as db:
        policy = closed_pilot.current_policy(db)
        counts = dict(db.execute("SELECT state,count(*) FROM cases GROUP BY state"))
        jobs = dict(db.execute("SELECT state,count(*) FROM jobs GROUP BY state"))
        errors = dict(db.execute("SELECT error,count(*) FROM commercial_cases WHERE error IS NOT NULL GROUP BY error"))
        try:
            settled = closed_e2e._billed_micro(db, policy)
        except budget.FinancialHold:
            settled = None
    data = budget.summary(store)
    print(canonical(dict(data, cases=counts, jobs=jobs, crm_errors=errors, ledger_billed_micro=settled,
                         controls=lifecycle.controls(store))))


if __name__ == "__main__":
    try:
        main()
    except (Conflict, KeyError, ValueError, OSError, httpx.HTTPError) as exc:
        # Provider bodies, URLs and request headers must stay out of service logs.
        raise SystemExit(type(exc).__name__ + (": " + str(exc) if isinstance(exc, Conflict) else "")) from None
