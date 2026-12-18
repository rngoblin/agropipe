"""Small FastAPI control plane. Bearer auth, no cookies, all mutations audited."""

import base64
import hashlib
import hmac
from pathlib import Path
from urllib.parse import urlsplit
from fastapi import FastAPI, Request, HTTPException
from fastapi.responses import HTMLResponse, JSONResponse, Response
from . import access, budget, case_status, commercial, dashboard_crm, delivery, lifecycle, operations, pilot_finance, technical_recovery
from . import activity, dashboard_routes
from .store import Conflict


def create_app(store, transport, credentials, *, max_adapter=None, management=None, bot=None,
               public_origin=None, runtime_crm=None, recovery_config=None, admission_profile=None):
    """credentials: token -> Actor, injected by owner; never load legacy secrets."""
    if not credentials or any(not isinstance(t, str) or not 32 <= len(t) <= 128 for t in credentials):
        raise ValueError("strong_admin_credentials_required")
    if len({actor.name for actor in credentials.values()}) != len(credentials):
        raise ValueError("distinct_dashboard_accounts_required")
    if management is not None:
        origin = urlsplit(public_origin or "")
        if (type(management) is not dashboard_crm.Management or type(runtime_crm) is not commercial.CRM
                or len([a for a in credentials.values() if a.role == "admin"]) != 2 or max_adapter is not None
                or origin.scheme != "https" or not origin.hostname or origin.username is not None
                or origin.password is not None or origin.path or origin.query or origin.fragment):
            raise ValueError("protected_dashboard_required")
        access.identity(bot)
    verifiers = {
        hashlib.sha256(t.encode()).digest(): actor for t, actor in credentials.items()
    }
    for actor in verifiers.values():
        actor.require()
    app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)

    @app.middleware("http")
    async def secure(request, call_next):
        # No ambient cookie authentication: custom bearer header on every API call.
        request_origin = f"{request.url.scheme}://{request.url.netloc}"
        if public_origin and request_origin != public_origin:
            return Response("HTTPS origin required", 403, headers={"Cache-Control": "no-store"})
        path = request.scope["path"].removeprefix(request.scope.get("root_path", ""))
        if path not in ("/", "/dashboard.js", "/webhook"):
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
                if origin and origin != request_origin:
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
            "default-src 'self'; img-src 'self' blob:; style-src 'self' 'unsafe-inline'; script-src 'self'; "
            "frame-src 'self' blob:; frame-ancestors 'none'; base-uri 'none'; form-action 'none'"

        )
        response.headers["Referrer-Policy"] = "no-referrer"
        response.headers["X-Robots-Tag"] = "noindex, nofollow"
        if public_origin:
            response.headers["Strict-Transport-Security"] = "max-age=31536000"
        return response

    @app.exception_handler(Conflict)
    async def conflict(request, exc):
        if str(exc) in ("invalid_phone", "phone_conflict", "max_conflict", "binding_conflict",
                            "company_archived", "archive_test_only", "company_not_archived", "invalid_category"):
            return JSONResponse({"error": str(exc)}, status_code=409)
        status = 503 if str(exc) == "crm_unavailable" else 409
        return Response("Operation rejected", status)

    @app.get("/", response_class=HTMLResponse)
    def index():
        return (Path(__file__).parent / "dashboard.html").read_text()

    @app.get("/dashboard.js")
    def script():
        return Response(Path(__file__).with_name("dashboard.js").read_text(), media_type="text/javascript")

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
    def status(request: Request):
        result = operations.overview(store)
        actor = request.state.actor
        result.update(account={"name": actor.name, "role": actor.role}, managed=management is not None)
        if management is not None:
            result.pop("authorization", None)
            financial = pilot_finance.view(store, recovery_config)
            result["finance_control"] = financial if actor.role == "admin" else {
                "enabled": financial["enabled"], "active": financial.get("active", False),
                "reasons": financial["reasons"],
            }
            if actor.role != "admin":
                result.pop("budget", None)
                if result["commercial"]:
                    result["commercial"].pop("provider_cost", None)
        return result

    @app.post("/api/finance")
    async def finance_control(request: Request):
        from starlette.concurrency import run_in_threadpool

        actor = request.state.actor
        if actor.role != "admin":
            raise HTTPException(403)
        if management is None:
            raise HTTPException(404)
        value = await json_body(request, 4096)
        with store.db() as db:
            if pilot_finance.state(db) is None:
                return JSONResponse({"error": "finance_worker_unavailable"}, status_code=409)
        try:
            if value == {"action": "refresh"}:
                return await run_in_threadpool(pilot_finance.refresh, store, recovery_config)
            return await run_in_threadpool(pilot_finance.command, store, actor, recovery_config, value)
        except budget.FinancialHold as exc:
            return JSONResponse({"error": str(exc)}, status_code=409)

    @app.get("/api/activity")
    def engagement(request: Request, period: str = "day", company: str = "", employee: str = "", category: str = ""):
        actor = request.state.actor
        if actor.role != "admin":
            raise HTTPException(403)
        if management is None:
            raise HTTPException(404)
        try:
            return activity.snapshot(store, bot, activity.directory(management, actor, bot),
                                     period=period, company=company, employee=employee, category=category)
        except Conflict as exc:
            if str(exc) != "activity_unavailable":
                raise
            raise HTTPException(503, "Activity journal unavailable") from None
        except ValueError:
            raise HTTPException(422, "Invalid activity filter") from None

    @app.get("/api/audit")
    def audit_history(request: Request):
        request.state.actor.require("admin")
        with store.db() as db:
            return [dict(row) for row in db.execute(
                "SELECT actor,action,reference,occurred FROM admin_audit ORDER BY rowid DESC LIMIT 100"
            )]

    @app.post("/api/clients")
    async def clients(request: Request):
        actor = request.state.actor
        actor.require("admin")
        if management is None:
            raise HTTPException(404)
        value = await json_body(request, 8192)
        from starlette.concurrency import run_in_threadpool

        return await run_in_threadpool(manage, actor, value)

    def manage(actor, value):
        answer = management.request(actor, bot, value)
        action = value["action"]
        if action in dashboard_crm.WRITE_FIELDS:
            with store.db(write=True) as db:
                # The CRM separately records the mutation and idempotency key in its transaction.
                logged = db.execute("SELECT 1 FROM admin_audit WHERE reference=? AND action=? AND actor=? LIMIT 1",
                                    (value["request_id"], "CRM_ADMIN_" + action.upper(), actor.name)).fetchone()
                if not logged:
                    lifecycle.audit(store, db, actor, "CRM_ADMIN_" + action.upper(), value["request_id"])
        if admission_profile is not None and action in dashboard_routes.ACCESS_WRITES:
            try:
                directory = management.request(actor, bot, {"action": "company", "company": value["company"]})
            except Conflict:
                # CRM already committed the administrative action. Preserve its receipt.
                answer["max_access_sync"] = "route_unavailable"
            else:
                routes = dashboard_routes.reconcile(store, admission_profile, actor, directory, value["request_id"])
                answer["max_access_sync"] = "route_unavailable" if "route_unavailable" in routes.values() else "checked"
        if action not in ("company", "metrics"):
            return answer
        company = value["company"] if action == "company" else None
        with store.db() as db:
            policy = budget.policy_for(db)
            if company is not None:
                answer["members"] = dashboard_crm.member_routes(
                    db, policy, store.now(), answer["company"], answer["members"],
                    financial_hold=budget.summary(store)["live_hold"], entitlement=answer.get("entitlement"),
                )
                answer["quota_history"] = dashboard_crm.quota_history(db, company, bot, answer)
                answer["cases"] = [case_status.view(row, store.now()) for row in db.execute(
                    f"SELECT c.id,c.state,c.created,c.updated,b.remote_id,b.error,b.failures,{case_status.HOLD} AS held "
                    "FROM commercial_cases b "
                    "JOIN cases c ON c.id=b.case_id WHERE b.company=? AND b.bot=? ORDER BY c.created DESC LIMIT 100",
                    (company, bot),
                )]
        # Company details never wait for ProxyAPI or change routing.
        balance = pilot_finance.cached_balance(store)
        if action == "metrics":
            with store.db() as db:
                uses_managed_balance = pilot_finance.state(db) is not None
            if not uses_managed_balance:
                balance = dashboard_crm.balance_view(store, recovery_config, policy)
        finance = dashboard_crm.financial_view(store, balance=balance, company=company)
        # Present only a margin for the measured period when the full spend is attributable.
        if action == "metrics" and finance["fully_reconciled"]:
            finance["revenue_minus_ai_micro"] = answer["metrics"]["revenue_kopeks"] * 10_000 - finance["totals"]["confirmed_micro"]
        if action == "metrics":
            finance.pop("by_case")
        answer["finance"] = finance
        return answer

    @app.get("/api/cases/{case}")
    def case_detail(case: str, request: Request):
        result = operations.detail(store, case)
        result["photos"] = operations.photo_listing(store, case)
        if management is not None:
            with store.db() as db:
                binding = commercial.binding_for(db, case)
                result["technical_recovery"] = bool(recovery_config and binding and (
                    commercial.operation_retryable(db, case) or technical_recovery.candidate(db, case)))
                if binding:
                    result["crm"] = {key: binding[key] for key in ("company", "employee", "remote_id", "charged", "error")}
            if request.state.actor.role == "admin":
                balance = pilot_finance.cached_balance(store)
                finance = dashboard_crm.financial_view(store, balance=balance, case=case)
                result["finance"] = finance["by_case"].get(case, {})
            else:
                result.pop("costs", None)
        return result

    @app.get("/api/cases/{case}/photos/{photo}")
    def photo(case: str, photo: str):
        item = operations.case_photo(store, case, photo)
        if not item:
            raise HTTPException(404)
        return Response(base64.b64decode(item["data_uri"].split(",", 1)[1]), media_type="image/jpeg")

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
        if management is not None:
            raise HTTPException(404)
        return access.listing(store)

    @app.post("/api/command")
    async def command(request: Request):
        try:
            value = await json_body(request, 4096)
            command = value["command"]
            actor = request.state.actor
            if management is not None and (command in ("issue", "revoke", "approve", "reconcile")
                                           or command == "hold" and value.get("enabled") is not True):
                raise Conflict("commercial_dashboard_safety_control")
            if command == "technical_retry":
                actor.require("admin")
                if management is None or recovery_config is None:
                    raise Conflict("technical_recovery_unavailable")
                from starlette.concurrency import run_in_threadpool

                return await run_in_threadpool(retry, actor, value["case_id"])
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

    def retry(actor, case):
        with store.db() as db:
            binding = commercial.binding_for(db, case)
            if not binding or binding["bot"] != bot:
                raise Conflict("technical_recovery_unavailable")
            recipient = binding["identity"]
        entitlement = runtime_crm.resolve(bot, recipient, store.now())
        with store.db(write=True) as db:
            commercial.require_binding(db, case, entitlement, bot, recipient)
            if commercial.operation_retryable(db, case):
                stage = commercial.retry_operation(store, db, case, recovery_config, entitlement=entitlement,
                                                    bot=bot, recipient=recipient, actor=actor.name)
            else:
                stage = technical_recovery.schedule(store, db, case, recovery_config, recipient=recipient, actor=actor.name)
            lifecycle.audit(store, db, actor, "DASHBOARD_TECHNICAL_RETRY", case)
        return {"status": "ok", "stage": stage}

    return app


async def json_body(request, limit):
    from .provider import strict_json

    raw = bytearray()
    async for chunk in request.stream():
        raw.extend(chunk)
        if len(raw) > limit:
            raise HTTPException(413)
    try:
        value = strict_json(bytes(raw))
        if not isinstance(value, dict):
            raise ValueError()
        return value
    except (ValueError, KeyError, TypeError):
        raise HTTPException(400, "Invalid JSON") from None
