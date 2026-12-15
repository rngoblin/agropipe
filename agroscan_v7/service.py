"""Loopback v7 service; live intake and completed-case handoff default closed."""

import argparse
import logging
import os
import sqlite3
import threading
import time
from contextlib import asynccontextmanager
import httpx
from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse
from starlette.concurrency import run_in_threadpool
from .store import Store, Conflict
from .max_pilot import initialize, Receiver
from .max_adapter import MAXAdapter
from .max_http import MAXHTTPTransport
from .budget import summary


def create_app(
    store,
    receiver,
    *,
    enabled=False,
    release="unknown",
    pipeline=None,
    transport_for_recipient=None,
    completed_bridge=None,
    commercial_flow=None,
    manage_finance=False,
    worker_interval=1,
    worker_timeout=600,
):
    onboarding_only = bool(getattr(getattr(receiver, "adapter", None), "onboarding_only", False))
    if onboarding_only and any(executor is not None for executor in (
        completed_bridge, commercial_flow, pipeline, transport_for_recipient,
    )):
        raise Conflict("onboarding_executor_conflict")
    if enabled and completed_bridge is not None:
        raise Conflict("max_ingress_ownership_conflict")
    if commercial_flow is not None and (
        not enabled or pipeline is not None or transport_for_recipient is not None
        or completed_bridge is not None
        or commercial_flow.profile is not receiver.adapter.commercial_profile
        or commercial_flow.profile is None
    ):
        raise Conflict("commercial_runtime_ownership_conflict")
    if manage_finance:
        from . import pilot_finance

        if commercial_flow is None or commercial_flow.profile.budget_scope != "closed_pilot":
            raise Conflict("finance_closed_pilot_required")
    worker_required = enabled or completed_bridge is not None
    lock = threading.Lock()
    worker = {"state": "starting" if worker_required else "disabled", "errors": 0}
    last_progress = time.monotonic()
    thread = None

    def mark(state):
        nonlocal last_progress
        with lock:
            worker["state"] = state
            last_progress = time.monotonic()
            if state == "error":
                worker["errors"] += 1

    @asynccontextmanager
    async def lifespan(app):
        nonlocal thread
        stop = threading.Event()

        def work():
            try:
                while not stop.is_set():
                    try:
                        if manage_finance:
                            pilot_finance.tick(store, commercial_flow.provider.config)
                        if enabled:
                            receiver.work_once()
                            if commercial_flow is not None:
                                receiver._dialogue_reply_once()
                        if commercial_flow is not None:
                            commercial_flow.run_once()
                        handoff_active = False
                        if completed_bridge is not None:
                            handoff_active = completed_bridge.enabled()
                            if handoff_active:
                                completed_bridge.run_once()
                        if pipeline is not None and (enabled or handoff_active):
                            from .public_worker import run_once as public_once

                            public_once(
                                store,
                                pipeline,
                                transport_for_recipient,
                                handoff_only=handoff_active,
                            )
                    except Exception:
                        mark("error")  # Do not log arbitrary exception text.
                    else:
                        mark("running")
                    stop.wait(worker_interval)
            finally:
                mark("stopped")

        if worker_required:
            mark("starting")
            thread = threading.Thread(target=work, daemon=True, name="agroscan-v7-worker")
            thread.start()
        try:
            yield
        finally:
            stop.set()
            if thread is not None:
                thread.join(timeout=2)
                mark("stopped")

    api = FastAPI(lifespan=lifespan)

    @api.get("/livez")
    def live():
        return {"status": "alive"}

    @api.get("/health")
    def health():
        with lock:
            worker_status = dict(worker)
            if worker_status["state"] in ("starting", "running"):
                if thread is None or not thread.is_alive():
                    worker_status["state"] = "stopped"
                elif time.monotonic() - last_progress >= worker_timeout:
                    worker_status["state"] = "stalled"
        try:
            with store.db() as db:
                controls = dict(
                    db.execute("SELECT inference_hold,delivery_hold FROM controls").fetchone()
                )
                db.execute("SELECT count(*) FROM cases").fetchone()
            handoff_enabled = completed_bridge.enabled() if completed_bridge else False
            financial_hold = summary(store)["live_hold"]
        except (sqlite3.Error, Conflict, OSError, TypeError):
            return JSONResponse({"status": "unavailable", "reason": "storage"}, status_code=503)
        ready = worker_status["state"] in ("running", "disabled")
        dashboard_intake_open = (
            manage_finance and enabled and commercial_flow.profile.dashboard_admission
            and worker_status["state"] == "running" and not financial_hold and not any(controls.values())
        )
        return JSONResponse({
            "status": "ready" if ready else "unavailable",
            "release": release,
            "ingress_connected": False,
            "intake_enabled": enabled and not onboarding_only,
            "onboarding_only": onboarding_only,
            "completed_handoff_enabled": handoff_enabled,
            "handoff_rejected": getattr(completed_bridge, "rejected", 0),
            "worker": worker_status,
            "controls": controls,
            "financial_hold": financial_hold,
            "dashboard_intake_open": dashboard_intake_open,
            "inference_executor": pipeline is not None or commercial_flow is not None,
            "delivery_executor": transport_for_recipient is not None or commercial_flow is not None,
            "commercial_executor": commercial_flow is not None,
        }, status_code=200 if ready else 503)

    @api.post("/internal/max")
    async def accept(request: Request):
        if not enabled:
            return JSONResponse({"error": "cutover_not_authorized"}, status_code=503)
        raw = bytearray()
        async for chunk in request.stream():
            raw.extend(chunk)
            if len(raw) > 100_000:
                return JSONResponse({"error": "too_large"}, status_code=413)
        try:
            result = await run_in_threadpool(receiver.accept, bytes(raw), dict(request.headers))
            if result.get("route") == "v66":
                return JSONResponse({"error": "wrong_route"}, status_code=409)
            return result
        except Conflict as exc:
            if str(exc) in ("crm_unavailable", "commercial_route_unavailable", "max_contact_unavailable",
                            "onboarding_only", "onboarding_requires_both_holds"):
                return JSONResponse({"error": "dependency_unavailable"}, status_code=503)
            return JSONResponse({"error": "intake_rejected"}, status_code=403)
        except Exception:
            return JSONResponse({"error": "storage_unavailable"}, status_code=503)

    return api


def public_authority_ready(store, *, closed_e2e=False, closed_pilot=False, manage_finance=False):
    """An expired authority disables executors, not health/inspection startup."""
    from .budget import FinancialHold, policy_for, require_worker_authority

    try:
        with store.db() as db:
            policy = policy_for(db)
            scope = "closed_pilot" if closed_pilot else "closed_e2e" if closed_e2e else "public_beta"
            if policy.scope != scope:
                return False
            if closed_pilot and manage_finance:
                from .pilot_finance import require_binding

                require_binding(store, db)
            else:
                if policy.expires <= store.now():
                    return False
                require_worker_authority(store, db, policy)
        return True
    except FinancialHold:
        return False


def main():
    import uvicorn

    parser = argparse.ArgumentParser()
    parser.add_argument("--db", required=True)
    parser.add_argument("--port", type=int, default=8077)
    parser.add_argument("--release", required=True)
    parser.add_argument("--voice-config")
    parser.add_argument("--commercial-config")
    scope = parser.add_mutually_exclusive_group()
    scope.add_argument("--closed-e2e", action="store_true")
    scope.add_argument("--closed-pilot", action="store_true")
    args = parser.parse_args()
    api = build_app(args)
    uvicorn.run(api, host="127.0.0.1", port=args.port, access_log=False)


def worker_config():
    from .provider import QwenConfig
    from dataclasses import replace

    return replace(
        QwenConfig.from_env(live=True),
        connect_timeout_seconds=10,
        read_timeout_seconds=180,
        write_timeout_seconds=30,
        pool_timeout_seconds=10,
    )


def build_onboarding_app(store, *, release, commercial_config, bot, subject, secret, token):
    """Serve the existing private MAX ingress with CRM linking and no inference executor."""
    from .commercial_profile import CommercialProfile

    for name in ("httpx", "httpcore"):
        logging.getLogger(name).setLevel(logging.WARNING)
    profile = CommercialProfile.load(commercial_config, store, release=release,
                                     bot=bot, secret=secret, closed_pilot=True)
    client = httpx.Client(transport=httpx.HTTPTransport(retries=0, trust_env=False),
                          trust_env=False, follow_redirects=False)

    def transport_for(recipient):
        return MAXHTTPTransport(token, client=client, media_hosts={"st.max.ru"}, recipient=recipient)

    adapter = MAXAdapter(store, transport_for(subject), webhook_secret=secret, bot_scope=bot,
                         public_beta=True, crm=profile.crm, commercial_profile=profile,
                         dialogue=True, release=release, onboarding_only=True)
    receiver = Receiver(store, adapter, notice_transport=transport_for)
    return create_app(store, receiver, enabled=True, release=release)


def build_app(args):
    from .commercial import Flow
    from .commercial_profile import CommercialProfile
    from .completed_handoff import Bridge, guard_ready

    for name in ("httpx", "httpcore"):
        logging.getLogger(name).setLevel(logging.WARNING)
    store = Store(args.db)
    voice = None
    if args.voice_config:
        from .voice import LocalVoice

        voice = LocalVoice.from_file(args.voice_config)
    # No network operation in constructors. The closed endpoint cannot trigger a download.
    secret = os.environ["AGROSCAN_V7_BRIDGE_SECRET"]
    user = os.environ["AGROSCAN_V7_MAX_USER_ID"]
    bot = os.environ["AGROSCAN_V7_MAX_BOT_ID"]
    direct = os.environ.get("AGROSCAN_V7_DIRECT_MAX") == "1"
    commercial = os.environ.get("AGROSCAN_V7_COMMERCIAL_RUNTIME") == "1"
    closed_e2e = getattr(args, "closed_e2e", False)
    closed_pilot = getattr(args, "closed_pilot", False)
    manage_finance = getattr(args, "manage_finance", False)
    if closed_pilot and closed_e2e:
        raise Conflict("isolated_runtime_scope_conflict")
    if commercial != bool(args.commercial_config):
        raise Conflict("explicit_commercial_profile_required")
    if (closed_e2e or closed_pilot) and not commercial:
        raise Conflict("closed_e2e_commercial_profile_required")
    if (closed_e2e or closed_pilot) and not public_authority_ready(
        store, closed_e2e=closed_e2e, closed_pilot=closed_pilot, manage_finance=manage_finance,
    ):
        raise Conflict("closed_e2e_runtime_not_authorized")
    if not commercial and direct and CommercialProfile.is_bound(store):
        raise Conflict("commercial_runtime_profile_required")
    initialize(store, user, bot)
    client = httpx.Client(
        transport=httpx.HTTPTransport(retries=0, trust_env=False),
        trust_env=False, follow_redirects=False,
    )
    max_token = os.environ.get("AGROSCAN_V7_MAX_BOT_TOKEN", "UNCONFIGURED")
    transport = MAXHTTPTransport(
        max_token,
        client=client,
        media_hosts={"st.max.ru", "api.max.ru"},
        recipient=user,
    )
    public_worker = os.environ.get(
        "AGROSCAN_V7_PUBLIC_WORKER"
    ) == "1" and public_authority_ready(
        store, closed_e2e=closed_e2e, closed_pilot=closed_pilot, manage_finance=manage_finance,
    )
    profile = None
    completed_bridge = Bridge(
        store,
        guard_verified=lambda: guard_ready(
            os.environ.get("AGROSCAN_V7_LEGACY_GUARD_MANIFEST", "")
        ),
    )
    if direct and completed_bridge.enabled():
        raise Conflict("max_ingress_ownership_conflict")
    if direct and public_worker and max_token == "UNCONFIGURED":
        raise Conflict("max_transport_unconfigured")
    if commercial:
        if (not direct or not public_worker or not max_token.isascii()
                or not 20 <= len(max_token) <= 512 or any(ord(char) < 33 or ord(char) > 126 for char in max_token)):
            raise Conflict("commercial_runtime_not_authorized")
        profile = CommercialProfile.load(args.commercial_config, store, release=args.release,
                                         bot=bot, secret=secret,
                                         closed_recipient=user if closed_e2e else None, closed_pilot=closed_pilot)

    if manage_finance and (profile is None or not profile.dashboard_admission):
        raise Conflict("finance_closed_pilot_required")
    if manage_finance:
        # Add only the V7 runtime projections, without altering the ledger format.
        store.migrate()

    pipeline = provider = None
    if public_worker:
        from .provider import QwenProvider
        from .pipeline import Pipeline

        config = worker_config()
        if manage_finance:
            from .pilot_finance import install

            install(store, config)
            # Same reservation-only transport as for_isolated_scope, with a held startup
            # when the existing financial authority has expired.
            provider = QwenProvider.for_canary(config)
        elif closed_pilot:
            provider = QwenProvider.for_isolated_scope(config, store, "closed_pilot")
        else:
            provider = (QwenProvider.for_closed_e2e(config, store) if closed_e2e
                        else QwenProvider.for_public_beta(config, store))
        if profile is None:
            pipeline = Pipeline(store, provider)
        else:
            profile.bind(store)

    def for_recipient(recipient):
        return MAXHTTPTransport(
            max_token,
            client=client,
            media_hosts={"st.max.ru", "api.max.ru"},
            recipient=recipient,
        )

    receiver = Receiver(
        store,
        MAXAdapter(
            store, transport, webhook_secret=secret, bot_scope=bot,
            pilot_user=None if public_worker else user, public_beta=public_worker,
            crm=profile.crm if profile else None, commercial_profile=profile, voice=voice, dialogue=True,
            recovery_config=provider.config if closed_pilot and provider else None,
            technical_profile=getattr(args, "technical_profile", None), release=args.release,
            finance_bootstrap=manage_finance,
        ),
        notice_transport=for_recipient if profile else None,
    )

    flow = Flow(store, profile.crm, provider, for_recipient, profile=profile,
                finance_bootstrap=manage_finance) if profile else None
    app = create_app(
        store,
        receiver,
        enabled=direct and public_worker,
        release=args.release,
        pipeline=pipeline,
        transport_for_recipient=for_recipient if public_worker and not profile else None,
        completed_bridge=None if direct else completed_bridge,
        commercial_flow=flow,
        manage_finance=manage_finance,
    )
    app.state.commercial_profile = profile
    return app


if __name__ == "__main__":
    main()
