"""Loopback v7 service; live intake and completed-case handoff default closed."""

import argparse
import logging
import os
import threading
from contextlib import asynccontextmanager
import httpx
from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse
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
):
    @asynccontextmanager
    async def lifespan(app):
        stop = threading.Event()

        def work():
            while not stop.wait(1):
                if enabled or completed_bridge is not None:
                    try:
                        if enabled:
                            receiver.work_once()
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
                        pass  # Durable state is authoritative; no sensitive logs.

        thread = threading.Thread(target=work, daemon=True)
        thread.start()
        yield
        stop.set()
        thread.join(timeout=2)

    api = FastAPI(lifespan=lifespan)

    @api.get("/health")
    def health():
        with store.db() as db:
            controls = dict(
                db.execute(
                    "SELECT inference_hold,delivery_hold FROM controls"
                ).fetchone()
            )
            db.execute("SELECT count(*) FROM cases").fetchone()
        return {
            "status": "ready",
            "release": release,
            "ingress_connected": False,
            "intake_enabled": enabled,
            "completed_handoff_enabled": completed_bridge.enabled()
            if completed_bridge
            else False,
            "controls": controls,
            "financial_hold": summary(store)["live_hold"],
            "inference_executor": pipeline is not None,
            "delivery_executor": transport_for_recipient is not None,
        }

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
            result = receiver.accept(bytes(raw), dict(request.headers))
            if result.get("route") == "v66":
                return JSONResponse({"error": "wrong_route"}, status_code=409)
            return result
        except Conflict:
            return JSONResponse({"error": "intake_rejected"}, status_code=403)
        except Exception:
            return JSONResponse({"error": "storage_unavailable"}, status_code=503)

    return api


def public_authority_ready(store):
    """An expired authority disables executors, not health/inspection startup."""
    from .budget import FinancialHold, policy_for, _public_gate

    try:
        with store.db() as db:
            policy = policy_for(db)
            if policy.scope != "public_beta" or policy.expires <= store.now():
                return False
            _public_gate(store, db, policy)
        return True
    except FinancialHold:
        return False


def main():
    import uvicorn

    parser = argparse.ArgumentParser()
    parser.add_argument("--db", required=True)
    parser.add_argument("--port", type=int, default=8077)
    parser.add_argument("--release", required=True)
    args = parser.parse_args()
    for name in ("httpx", "httpcore"):
        logging.getLogger(name).setLevel(logging.WARNING)
    store = Store(args.db)
    # No network operation in constructors. The closed endpoint cannot trigger a download.
    secret = os.environ["AGROSCAN_V7_BRIDGE_SECRET"]
    user = os.environ["AGROSCAN_V7_MAX_USER_ID"]
    bot = os.environ["AGROSCAN_V7_MAX_BOT_ID"]
    initialize(store, user, bot)
    client = httpx.Client()
    transport = MAXHTTPTransport(
        os.environ.get("AGROSCAN_V7_MAX_BOT_TOKEN", "UNCONFIGURED"),
        client=client,
        media_hosts={"st.max.ru", "api.max.ru"},
        recipient=user,
    )
    public_worker = os.environ.get(
        "AGROSCAN_V7_PUBLIC_WORKER"
    ) == "1" and public_authority_ready(store)
    receiver = Receiver(
        store,
        MAXAdapter(
            store,
            transport,
            webhook_secret=secret,
            bot_scope=bot,
            pilot_user=None if public_worker else user,
            public_beta=public_worker,
        ),
    )
    pipeline = None
    if public_worker:
        from .provider import QwenConfig, QwenProvider
        from .pipeline import Pipeline
        from dataclasses import replace

        config = replace(
            QwenConfig.from_env(),
            connect_timeout_seconds=10,
            read_timeout_seconds=180,
            write_timeout_seconds=30,
            pool_timeout_seconds=10,
        )
        pipeline = Pipeline(store, QwenProvider.for_public_beta(config, store))

    def for_recipient(recipient):
        return MAXHTTPTransport(
            os.environ.get("AGROSCAN_V7_MAX_BOT_TOKEN", "UNCONFIGURED"),
            client=client,
            media_hosts={"st.max.ru", "api.max.ru"},
            recipient=recipient,
        )

    from .completed_handoff import Bridge, guard_ready

    completed_bridge = Bridge(
        store,
        guard_verified=lambda: guard_ready(
            os.environ.get("AGROSCAN_V7_LEGACY_GUARD_MANIFEST", "")
        ),
    )
    api = create_app(
        store,
        receiver,
        enabled=False,
        release=args.release,
        pipeline=pipeline,
        transport_for_recipient=for_recipient if public_worker else None,
        completed_bridge=completed_bridge,
    )
    uvicorn.run(api, host="127.0.0.1", port=args.port, access_log=False)


if __name__ == "__main__":
    main()
