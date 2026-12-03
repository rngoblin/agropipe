"""Small FastAPI control plane. Bearer auth, no cookies, all mutations audited."""

import base64
import hashlib
import hmac
from pathlib import Path
from fastapi import FastAPI, Request, HTTPException
from fastapi.responses import HTMLResponse, Response
from . import access, delivery, lifecycle, operations
from .store import Conflict


def create_app(store, transport, credentials, *, max_adapter=None):
    """credentials: token -> Actor, injected by owner; never load legacy secrets."""
    if not credentials or any(len(t) < 32 for t in credentials):
        raise ValueError("strong_admin_credentials_required")
    verifiers = {
        hashlib.sha256(t.encode()).digest(): actor for t, actor in credentials.items()
    }
    for actor in verifiers.values():
        actor.require()
    app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)

    @app.middleware("http")
    async def secure(request, call_next):
        # No ambient cookie authentication: custom bearer header on every API call.
        if request.url.path not in ("/", "/webhook"):
            scheme, _, token = request.headers.get("authorization", "").partition(" ")
            if scheme.lower() != "bearer" or not token:
                return Response("Unauthorized", 401)
            actor = next(
                (
                    a
                    for digest, a in verifiers.items()
                    if hmac.compare_digest(
                        digest, hashlib.sha256(token.encode()).digest()
                    )
                ),
                None,
            )
            if actor is None:
                return Response("Unauthorized", 401)
            request.state.actor = actor
            if request.method != "GET":
                origin = request.headers.get("origin")
                if origin and origin != str(request.base_url).rstrip("/"):
                    return Response("Forbidden origin", 403)
                if (
                    request.headers.get("content-type", "").split(";")[0]
                    != "application/json"
                ):
                    return Response("JSON required", 415)
        response = await call_next(request)
        response.headers["Cache-Control"] = "no-store"
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["Content-Security-Policy"] = (
            "default-src 'self'; img-src 'self' blob:; style-src 'self' 'unsafe-inline'; script-src 'self' 'unsafe-inline'; frame-src 'self' blob:; frame-ancestors 'none'"
        )
        return response

    @app.exception_handler(Conflict)
    async def conflict(request, exc):
        return Response("Operation rejected", 409)

    @app.get("/", response_class=HTMLResponse)
    def index():
        return (Path(__file__).parent / "dashboard.html").read_text()

    @app.post("/webhook")
    async def webhook(request: Request):
        if max_adapter is None:
            raise HTTPException(404)
        try:
            length = int(request.headers.get("content-length", "0"))
        except ValueError:
            raise HTTPException(400) from None
        if length < 0:
            raise HTTPException(400)
        if length > 100000:
            raise HTTPException(413)
        raw = bytearray()
        async for chunk in request.stream():
            raw.extend(chunk)
            if len(raw) > 100000:
                raise HTTPException(413)
        return max_adapter.receive(bytes(raw), dict(request.headers))

    @app.get("/api/status")
    def status():
        return operations.overview(store)

    @app.get("/api/cases/{case}")
    def case_detail(case: str):
        return operations.detail(store, case)

    @app.get("/api/cases/{case}/photos/{photo}")
    def photo(case: str, photo: str):
        normalized = store.checkpoint(case, "NORMALIZING") or {}
        item = next((p for p in normalized.get("images", []) if p["id"] == photo), None)
        if not item:
            raise HTTPException(404)
        return Response(
            base64.b64decode(item["data_uri"].split(",")[1]), media_type="image/jpeg"
        )

    @app.get("/api/reports/{report_id}")
    def pdf(report_id: str):
        with store.db() as db:
            row = db.execute(
                "SELECT pdf FROM reports WHERE id=?", (report_id,)
            ).fetchone()
        if not row:
            raise HTTPException(404)
        return Response(row[0], media_type="application/pdf")

    @app.get("/api/access")
    def grants(request: Request):
        request.state.actor.require("admin")
        return access.listing(store)

    @app.post("/api/command")
    async def command(request: Request):
        raw = bytearray()
        async for chunk in request.stream():
            raw.extend(chunk)
            if len(raw) > 4096:
                raise HTTPException(413)
        raw = bytes(raw)
        try:
            from .provider import strict_json

            value = strict_json(raw)
            command = value["command"]
            actor = request.state.actor
            if command == "hold":
                lifecycle.set_hold(store, actor, value["kind"], value["enabled"])
            elif command in ("approve", "reject"):
                lifecycle.decide(store, actor, value["report_id"], command.upper())
            elif command == "revise":
                lifecycle.revise(store, actor, value["case_id"])
            elif command == "retry":
                lifecycle.retry_local(store, actor, value["case_id"])
            elif command == "reconcile":
                delivery.reconcile(store, actor, value["outbox_id"], transport)
            elif command == "issue":
                return access.issue(
                    store,
                    actor,
                    value["client"],
                    quota=value["quota"],
                    expires=value["expires"],
                )
            elif command == "revoke":
                access.revoke(store, actor, value["grant_id"])
            elif command == "recover":
                actor.require()
                store.recover()
                delivery.recover(store)
                with store.db(write=True) as db:
                    lifecycle.audit(store, db, actor, "RECOVERY_SCAN", "all")
            else:
                raise Conflict("unknown_command")
        except (KeyError, TypeError, ValueError) as exc:
            if isinstance(exc, Conflict):
                raise
            raise Conflict("invalid_command") from None
        return {"status": "ok"}

    return app
