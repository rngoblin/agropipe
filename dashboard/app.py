#!/usr/bin/env python3
"""Authenticated loopback operator control plane for Server A."""
from __future__ import annotations

import re
import hashlib
import time
import uuid
from pathlib import Path
from urllib.parse import parse_qs, quote

from fastapi import FastAPI, HTTPException
from fastapi.responses import FileResponse, RedirectResponse, Response
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from starlette.requests import Request

import dashboard.config as config
import dashboard.data as data
import dashboard.health as health
import outcome
from dashboard.audit import AuditLog
from dashboard.auth import (
    LOGIN_COOKIE,
    SESSION_COOKIE,
    AuthManager,
    AuthSettings,
    load_auth_settings,
)
from dashboard.ingress import IngressReader
from dashboard.privacy import PrivacyBundleService
from dashboard.services import CaseCommandService, CommandError, IngressCommandService
from dashboard.thumbs import get_or_create_thumb_bytes
from path_safety import PathContainmentError, open_case_file, safe_case_path


HERE = Path(__file__).resolve().parent
_SAFE_NAME_RE = re.compile(r"^[^/\\]+$")
_PUBLIC_PATHS = {"/login", "/favicon.ico"}
_MAX_FORM_BYTES = 16 * 1024


def _humanage(hours: float | None) -> str:
    if hours is None:
        return "–"
    if hours < 24:
        h = int(hours)
        m = round((hours - h) * 60)
        if m == 60:
            h, m = h + 1, 0
        return f"{h} ч {m} мин" if h else f"{m} мин"
    return f"{hours / 24:.1f} дн"


def _dt(value) -> str:
    return value.strftime("%d.%m.%Y %H:%M:%S") if value else "–"


def _short_hash(value: str | None) -> str:
    return value[:12] if value else "–"


def _safe_recipient(value: int | str | None) -> str:
    cleaned = str(value or "")
    return f"MAX owner chat ···{cleaned[-4:]}" if cleaned else "–"


def _safe_case_dir(case_id: str) -> Path:
    if (
        not _SAFE_NAME_RE.fullmatch(case_id)
        or case_id in {"..", "."}
        or case_id.startswith(("_", "."))
    ):
        raise HTTPException(404, "Кейс не найден.")
    cases_root = config.CASES_DIR.resolve()
    candidate = config.CASES_DIR / case_id
    if candidate.is_symlink():
        raise HTTPException(404, "Кейс не найден.")
    try:
        case_dir = candidate.resolve(strict=True)
        case_dir.relative_to(cases_root)
    except (OSError, ValueError) as exc:
        raise HTTPException(404, "Кейс не найден.") from exc
    if not case_dir.is_dir():
        raise HTTPException(404, "Кейс не найден.")
    return case_dir


def _safe_filename(name: str) -> str:
    if not _SAFE_NAME_RE.fullmatch(name) or name in {"..", "."}:
        raise HTTPException(404, "Файл не найден.")
    return name


def _case_file_bytes(
    case_dir: Path,
    relative_path: str,
    *,
    expected_sha256: str | None = None,
) -> bytes:
    try:
        safe_case_path(case_dir, relative_path, reject_symlinks=True)
        with open_case_file(case_dir, relative_path) as (stream, _):
            content = stream.read()
    except PathContainmentError as exc:
        raise HTTPException(404, "Файл не найден.") from exc
    if expected_sha256 is not None and hashlib.sha256(content).hexdigest() != expected_sha256:
        raise HTTPException(409, "Артефакт изменился после публикации.")
    return content


async def _form(request: Request) -> dict[str, str]:
    content_type = request.headers.get("content-type", "").split(";", 1)[0].strip()
    if content_type != "application/x-www-form-urlencoded":
        raise HTTPException(415, "Поддерживается только обычная HTML-форма.")
    length = request.headers.get("content-length")
    if length and length.isdigit() and int(length) > _MAX_FORM_BYTES:
        raise HTTPException(413, "Форма слишком большая.")
    body = await request.body()
    if len(body) > _MAX_FORM_BYTES:
        raise HTTPException(413, "Форма слишком большая.")
    try:
        parsed = parse_qs(body.decode("utf-8"), keep_blank_values=True)
    except UnicodeDecodeError as exc:
        raise HTTPException(400, "Некорректная форма.") from exc
    return {key: values[-1] for key, values in parsed.items() if values}


def _source(request: Request) -> str:
    return request.client.host if request.client else "unknown"


def create_app(
    auth_settings: AuthSettings | None = None,
    *,
    now=time.time,
) -> FastAPI:
    application = FastAPI(title="Agropipe Operator Control Plane", docs_url=None, redoc_url=None)
    templates = Jinja2Templates(directory=str(HERE / "templates"))
    templates.env.filters["humanage"] = _humanage
    templates.env.filters["dt"] = _dt
    from datetime import datetime, timezone
    templates.env.filters["epoch"] = lambda value: datetime.fromtimestamp(value, timezone.utc).strftime("%d.%m.%Y %H:%M UTC")
    templates.env.filters["short_hash"] = _short_hash
    templates.env.filters["safe_recipient"] = _safe_recipient
    templates.env.filters["outcome_method"] = lambda code: outcome.METHOD_LABELS.get(code, code)
    templates.env.filters["outcome_status_label"] = lambda code: outcome.STATUS_LABELS.get(code, code)
    settings = auth_settings or load_auth_settings()
    auth = AuthManager(settings, now=now)
    audit = AuditLog(
        config.AUDIT_LOG_PATH,
        warning_bytes=config.AUDIT_LOG_WARN_BYTES,
    )
    commands = CaseCommandService(
        config.CASES_DIR,
        audit,
        trusted_admin_operator=settings.username,
        trusted_owner_max_user_id=config.OWNER_USER_ID,
    )
    ingress = IngressReader(config.INGRESS_DB_PATH)
    ingress_commands = IngressCommandService(config.INGRESS_DB_PATH, audit)
    privacy_bundles = PrivacyBundleService(config.CASES_DIR, audit)
    application.state.auth = auth
    application.state.audit = audit
    application.state.commands = commands
    application.state.ingress = ingress
    application.state.ingress_commands = ingress_commands
    application.state.privacy_bundles = privacy_bundles
    application.state.templates = templates
    application.mount("/static", StaticFiles(directory=str(HERE / "static")), name="static")
    if config.TEMPLATE_FONTS_DIR.is_dir():
        application.mount("/fonts", StaticFiles(directory=str(config.TEMPLATE_FONTS_DIR)), name="fonts")

    def render(
        request: Request,
        template: str,
        context: dict | None = None,
        *,
        status_code: int = 200,
    ):
        session = getattr(request.state, "session", None)
        values = {
            "operator": session.operator if session else None,
            "csrf_token": session.csrf_token if session else None,
            "auth_configured": settings.configured,
            **(context or {}),
        }
        return templates.TemplateResponse(
            request, template, values, status_code=status_code
        )

    def audit_auth(operator: str, action: str, result: str, code: str) -> None:
        try:
            audit.append(
                action_id="action_" + uuid.uuid4().hex,
                operator=operator,
                action=action,
                result=result,
                message_code=code,
            )
        except Exception:
            pass

    def csrf_or_error(request: Request, supplied: str) -> None:
        session = request.state.session
        if not auth.sessions.csrf_valid(session, supplied):
            raise HTTPException(403, "Проверка CSRF не пройдена.")

    def apply_audit_attention(cases: list[data.CaseSummary]) -> None:
        unresolved, error = audit.unresolved_actions()
        if error is not None:
            return
        affected = {
            row.get("case_id") for row in unresolved if row.get("case_id")
        }
        for case in cases:
            if case.case_id in affected:
                case.attention_state = "NEEDS_ATTENTION"
                case.attention_reasons = tuple(dict.fromkeys((
                    *case.attention_reasons,
                    "unresolved_audit_action",
                )))

    @application.middleware("http")
    async def security_boundary(request: Request, call_next):
        path = request.url.path
        public = path in _PUBLIC_PATHS or path.startswith(("/static/", "/fonts/"))
        session = auth.sessions.get(request.cookies.get(SESSION_COOKIE))
        if not public and session is None:
            response = RedirectResponse("/login", status_code=303)
        else:
            if session is not None:
                request.state.session = session
            response = await call_next(request)
        response.headers["Cache-Control"] = "no-store"
        response.headers["Pragma"] = "no-cache"
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["X-Frame-Options"] = "DENY"
        response.headers["Referrer-Policy"] = "no-referrer"
        response.headers["Permissions-Policy"] = "camera=(), microphone=(), geolocation=()"
        response.headers["Content-Security-Policy"] = (
            "default-src 'self'; img-src 'self' data:; media-src 'self'; "
            "style-src 'self'; form-action 'self'; frame-ancestors 'none'; object-src 'none'"
        )
        return response

    @application.exception_handler(HTTPException)
    async def http_error(request: Request, exc: HTTPException):
        if request.url.path == "/login":
            return Response(str(exc.detail), status_code=exc.status_code, media_type="text/plain")
        return render(
            request,
            "error.html.j2",
            {"error_code": f"http_{exc.status_code}", "message": str(exc.detail)},
            status_code=exc.status_code,
        )

    @application.exception_handler(Exception)
    async def internal_error(request: Request, exc: Exception):
        return render(
            request,
            "error.html.j2",
            {
                "error_code": "temporary_operational_error",
                "message": "Операция временно недоступна. Внутренние детали скрыты.",
            },
            status_code=500,
        )

    @application.get("/login")
    def login_page(request: Request):
        if auth.sessions.get(request.cookies.get(SESSION_COOKIE)) is not None:
            return RedirectResponse("/", status_code=303)
        challenge_id = request.cookies.get(LOGIN_COOKIE)
        login_csrf = auth.sessions.existing_login_challenge(challenge_id)
        if login_csrf is None:
            challenge_id, login_csrf = auth.sessions.new_login_challenge()
        response = render(request, "login.html.j2", {"login_csrf": login_csrf})
        response.set_cookie(
            LOGIN_COOKIE,
            challenge_id,
            max_age=600,
            httponly=True,
            secure=settings.cookie_secure,
            samesite="strict",
            path="/",
        )
        return response

    @application.get("/favicon.ico")
    def favicon():
        return Response(status_code=204)

    @application.post("/login")
    async def login_submit(request: Request):
        values = await _form(request)
        supplied_csrf = values.get("csrf_token", "")
        challenge_id = request.cookies.get(LOGIN_COOKIE)
        if not auth.sessions.consume_login_challenge(challenge_id, supplied_csrf):
            raise HTTPException(403, "Проверка формы не пройдена. Откройте страницу входа заново.")
        if not settings.configured:
            return render(
                request,
                "login.html.j2",
                {"login_csrf": "", "login_error": "Аутентификация ещё не настроена."},
                status_code=503,
            )
        username = values.get("username", "")[:80]
        password = values.get("password", "")[:1024]
        ok, retry_after = auth.authenticate(_source(request), username, password)
        if not ok:
            audit_auth(username or "unknown", "login", "failure", "invalid_credentials")
            challenge_id, login_csrf = auth.sessions.new_login_challenge()
            status = 429 if retry_after else 401
            response = render(
                request,
                "login.html.j2",
                {
                    "login_csrf": login_csrf,
                    "login_error": (
                        "Слишком много попыток. Вход временно заблокирован."
                        if retry_after
                        else "Неверные учётные данные."
                    ),
                },
                status_code=status,
            )
            if retry_after:
                response.headers["Retry-After"] = str(retry_after)
            response.set_cookie(
                LOGIN_COOKIE,
                challenge_id,
                max_age=600,
                httponly=True,
                secure=settings.cookie_secure,
                samesite="strict",
                path="/",
            )
            return response
        session = auth.sessions.create(settings.username or username)
        audit_auth(session.operator, "login", "success", "authenticated")
        response = RedirectResponse("/", status_code=303)
        response.set_cookie(
            SESSION_COOKIE,
            session.token,
            max_age=settings.session_ttl_seconds,
            httponly=True,
            secure=settings.cookie_secure,
            samesite="strict",
            path="/",
        )
        response.delete_cookie(LOGIN_COOKIE, path="/")
        return response

    @application.post("/logout")
    async def logout(request: Request):
        values = await _form(request)
        csrf_or_error(request, values.get("csrf_token", ""))
        operator = request.state.session.operator
        auth.sessions.revoke(request.cookies.get(SESSION_COOKIE))
        audit_auth(operator, "logout", "success", "session_revoked")
        response = RedirectResponse("/login", status_code=303)
        response.delete_cookie(SESSION_COOKIE, path="/")
        return response

    @application.get("/")
    def overview(request: Request):
        cases = data.list_cases()
        apply_audit_attention(cases)
        drafts = data.list_drafts()
        case_counts = {
            "drafts": len(drafts),
            "active": sum(case.operator_state == "ACTIVE" for case in cases),
            "waiting_operator": sum(
                case.stage_code == "awaiting_approval" for case in cases
            ),
            "approved": sum(case.approval_state == "CURRENT" for case in cases),
            "sending": sum(
                case.delivery_state == "SENDING" for case in cases
            ),
            "sent": sum(case.delivery_state in {"SENT", "CONFIRMED_MANUALLY"} for case in cases),
            "error": sum(
                case.stage_code in {"stuck", "corrupt"} for case in cases
            ),
        }
        ingress_snapshot = ingress.snapshot(limit=10)
        scan = health.scanner_status()
        return render(request, "home.html.j2", {
            "board": data.attention_board(cases, drafts),
            "cases": cases,
            "drafts": drafts,
            "stage_counts": health.stage_counts(cases),
            "case_counts": case_counts,
            "services": health.services_status(),
            "ingress": ingress_snapshot,
            "disk": health.disk_status(),
            "version": health.version_status(),
            "scan": scan,
            "backups": health.backup_status(),
            "offhost_backup": health.offhost_backup_status(),
            "server_b_status": "NOT_CONFIGURED",
            "auto_refresh_seconds": 7,
        })

    @application.get("/cases")
    def cases_list(
        request: Request,
        view: str = "active",
        stage: str | None = None,
        classification: str | None = None,
        q: str = "",
        sort: str = "attention",
        page: int = 1,
        notice: str | None = None,
    ):
        all_cases = data.list_cases(include_archived=True)
        apply_audit_attention(all_cases)
        stage_counts = {s: sum(1 for case in all_cases if case.technical_stage == s) for s in {
            case.technical_stage for case in all_cases
        }}
        cases = all_cases
        view_filters = {
            "active": lambda case: case.operator_state != "ARCHIVED",
            "attention": lambda case: case.operator_state != "ARCHIVED" and case.attention_state == "NEEDS_ATTENTION",
            "ready": lambda case: case.ready_to_send,
            "privacy": lambda case: case.operator_state != "ARCHIVED" and case.privacy_state in {"REPORT_REVIEW_REQUIRED", "REVIEW_REQUIRED", "STALE", "INVALID"},
            "approval": lambda case: case.operator_state != "ARCHIVED" and case.technical_stage == "APPROVAL_REQUIRED",
            "sending": lambda case: case.delivery_state == "SENDING",
            "delivery_problem": lambda case: case.delivery_state == "AMBIGUOUS",
            "sent": lambda case: case.delivery_state in {"SENT", "CONFIRMED_MANUALLY"},
            "on_hold": lambda case: case.operator_state == "ON_HOLD",
            "archived": lambda case: case.operator_state == "ARCHIVED",
            "test": lambda case: case.classification == "test",
            "all": lambda case: True,
        }
        if view not in view_filters:
            view = "active"
        cases = [case for case in cases if view_filters[view](case)]
        if stage:
            cases = [case for case in cases if case.technical_stage == stage]
        if classification:
            cases = [case for case in cases if case.classification == classification]
        query = q.strip().casefold()[:100]
        if query:
            cases = [
                case for case in cases
                if query in " ".join(filter(None, [case.case_id, case.culture, case.region])).casefold()
            ]
        if sort == "newest":
            cases.sort(key=lambda case: case.created_at or data.datetime.min, reverse=True)
        elif sort == "oldest_waiting":
            cases.sort(key=lambda case: case.updated_at or data.datetime.min)
        elif sort == "last_activity":
            cases.sort(key=lambda case: case.updated_at or data.datetime.min, reverse=True)
        elif sort == "stage":
            cases.sort(key=lambda case: (case.technical_stage, case.case_id))
        else:
            sort = "attention"
            cases.sort(key=lambda case: (
                0 if case.attention_state == "NEEDS_ATTENTION" else (
                    1 if case.ready_to_send else 2
                ),
                -(case.updated_at.timestamp() if case.updated_at else 0),
            ))
        filtered_count = len(cases)
        per_page = 50
        pages = max(1, (filtered_count + per_page - 1) // per_page)
        page = min(max(1, page), pages)
        cases = cases[(page - 1) * per_page:page * per_page]
        return render(request, "cases.html.j2", {
            "cases": cases,
            "drafts": data.list_drafts(),
            "stage_counts": stage_counts,
            "active_stage": stage,
            "active_classification": classification,
            "active_view": view,
            "query": q[:100],
            "sort": sort,
            "total_count": len(all_cases),
            "filtered_count": filtered_count,
            "page": page,
            "pages": pages,
            "notice": notice,
            "auto_refresh_seconds": 7,
        })

    @application.get("/cases/{case_id}")
    def case_card(request: Request, case_id: str, notice: str | None = None):
        _safe_case_dir(case_id)
        detail = data.case_detail(case_id)
        if detail is None:
            raise HTTPException(404, "Кейс не найден.")
        unresolved, audit_error = audit.unresolved_actions()
        return render(request, "case_detail.html.j2", {
            "case_id": case_id,
            "detail": detail,
            "notice": notice,
            "privacy_bundles": privacy_bundles.list_case_bundles(case_id),
            "privacy_redactions": privacy_bundles.list_case_redactions(case_id),
            "unresolved_audit_actions": [
                row for row in unresolved if row.get("case_id") == case_id
            ] if audit_error is None else [],
        })

    @application.get("/cases/{case_id}/photo/{filename}")
    def case_photo(case_id: str, filename: str):
        case_dir = _safe_case_dir(case_id)
        filename = _safe_filename(filename)
        if filename not in data.case_photos(case_dir):
            raise HTTPException(404, "Кадр не найден.")
        content = _case_file_bytes(case_dir, f"photos/{filename}")
        return Response(content, media_type="image/jpeg")

    @application.get("/cases/{case_id}/thumb/{filename}")
    def case_thumb(case_id: str, filename: str):
        case_dir = _safe_case_dir(case_id)
        filename = _safe_filename(filename)
        if filename not in data.case_photos(case_dir):
            raise HTTPException(404, "Кадр не найден.")
        content = _case_file_bytes(case_dir, f"photos/{filename}")
        thumb = get_or_create_thumb_bytes(content)
        if thumb is None:
            raise HTTPException(404, "Превью не собрано.")
        return FileResponse(thumb, media_type="image/jpeg")

    @application.get("/cases/{case_id}/audio/{index}")
    def case_audio(case_id: str, index: int):
        case_dir = _safe_case_dir(case_id)
        rows = data.case_audio(case_dir)
        selected = next((row for row in rows if row["index"] == index), None)
        if selected is None:
            raise HTTPException(404, "Аудиозапись не найдена.")
        content = _case_file_bytes(case_dir, selected["relative"])
        return Response(content, media_type="audio/mpeg")

    @application.get("/cases/{case_id}/artifact/{filename}")
    def case_artifact(case_id: str, filename: str, revision: str):
        case_dir = _safe_case_dir(case_id)
        filename = _safe_filename(filename)
        try:
            publication = data.case_state.load_publication(case_dir)
        except Exception as exc:
            raise HTTPException(409, "Текущая публикация не прошла проверку.") from exc
        if publication is None or publication["revision"] != revision:
            raise HTTPException(409, "Публикация изменилась. Обновите страницу.")
        row = next(
            (item for item in publication["artifacts"] if item["filename"] == filename),
            None,
        )
        if row is None:
            raise HTTPException(404, "Артефакт не найден.")
        content = _case_file_bytes(
            case_dir,
            filename,
            expected_sha256=row["sha256"],
        )
        return Response(content, media_type="application/pdf")

    @application.get("/privacy")
    def privacy_page(request: Request):
        return render(
            request,
            "privacy.html.j2",
            {
                "bundles": privacy_bundles.list_bundles(),
                "redactions": privacy_bundles.list_redactions(),
            },
        )

    @application.get("/privacy-redactions/{case_id}/{evidence_id}")
    def privacy_redaction_detail(
        request: Request,
        case_id: str,
        evidence_id: str,
    ):
        try:
            evidence = privacy_bundles.inspect_redaction(case_id, evidence_id)
        except CommandError as exc:
            return render(
                request,
                "error.html.j2",
                {"error_code": exc.code, "message": exc.message},
                status_code=exc.status_code,
            )
        return render(
            request,
            "privacy_redaction_detail.html.j2",
            {"evidence": evidence},
        )

    @application.get("/privacy/{case_id}/{bundle_id}")
    def privacy_bundle_detail(
        request: Request,
        case_id: str,
        bundle_id: str,
        notice: str | None = None,
    ):
        try:
            bundle = privacy_bundles.inspect(case_id, bundle_id)
        except CommandError as exc:
            return render(
                request,
                "error.html.j2",
                {"error_code": exc.code, "message": exc.message},
                status_code=exc.status_code,
            )
        return render(
            request,
            "privacy_detail.html.j2",
            {"bundle": bundle, "notice": notice},
        )

    @application.get("/privacy/{case_id}/{bundle_id}/media/{position}")
    def privacy_bundle_media(case_id: str, bundle_id: str, position: int):
        try:
            content, media_type = privacy_bundles.media_bytes(
                case_id, bundle_id, position
            )
        except CommandError as exc:
            raise HTTPException(exc.status_code, exc.message) from exc
        return Response(content, media_type=media_type)

    @application.post("/privacy/{case_id}/{bundle_id}/clearance")
    async def privacy_bundle_clearance(
        request: Request,
        case_id: str,
        bundle_id: str,
    ):
        values = await _form(request)
        csrf_or_error(request, values.get("csrf_token", ""))
        if values.get("confirm") != "approve_privacy_clearance":
            raise HTTPException(422, "Требуется явное подтверждение privacy clearance.")
        try:
            result = privacy_bundles.approve(
                operator=request.state.session.operator,
                case_id=case_id,
                bundle_id=bundle_id,
                expected_bundle_sha256=values.get("expected_bundle_sha256", ""),
                expected_policy_version=values.get("expected_policy_version", ""),
                expected_state_token=values.get("expected_state_token", ""),
            )
        except CommandError as exc:
            return render(
                request,
                "error.html.j2",
                {"error_code": exc.code, "message": exc.message},
                status_code=exc.status_code,
            )
        if result.audit_incomplete:
            return state_changed_audit_incomplete(
                request,
                target=result.clearance_id,
            )
        return RedirectResponse(
            "/privacy/"
            f"{quote(case_id, safe='')}/{quote(bundle_id, safe='')}"
            "?notice=privacy_clearance_created",
            status_code=303,
        )

    def command_error(request: Request, case_id: str, exc: CommandError):
        return render(request, "error.html.j2", {
            "error_code": exc.code,
            "message": exc.message,
            "case_id": case_id,
        }, status_code=exc.status_code)

    def state_changed_audit_incomplete(request: Request, *, target: str):
        return render(request, "error.html.j2", {
            "error_code": "STATE_CHANGED_AUDIT_COMPLETION_FAILED",
            "message": (
                "Состояние уже изменено, но финальная запись audit не подтверждена. "
                "Не повторяйте действие. Проверьте текущее состояние и страницу аудита "
                f"перед reconciliation: {target}."
            ),
        }, status_code=200)

    @application.post("/cases/{case_id}/classify")
    async def classify_case(request: Request, case_id: str):
        values = await _form(request)
        csrf_or_error(request, values.get("csrf_token", ""))
        if values.get("confirm") != "classify":
            raise HTTPException(422, "Требуется явное подтверждение.")
        try:
            result = commands.classify(
                operator=request.state.session.operator,
                case_id=case_id,
                classification=values.get("classification", ""),
                expected_state_token=values.get("expected_state_token", ""),
            )
        except CommandError as exc:
            return command_error(request, case_id, exc)
        if result.audit_incomplete:
            return state_changed_audit_incomplete(request, target=case_id)
        return RedirectResponse(
            f"/cases/{case_id}?notice={result.code}", status_code=303
        )

    async def operator_state_transition(
        request: Request,
        case_id: str,
        *,
        confirmation: str,
        target_state: str,
    ):
        values = await _form(request)
        csrf_or_error(request, values.get("csrf_token", ""))
        if values.get("confirm") != confirmation:
            raise HTTPException(422, "Требуется явное подтверждение перехода.")
        try:
            result = commands.transition_operator_state(
                operator=request.state.session.operator,
                case_id=case_id,
                target_state=target_state,
                expected_operator_state=values.get("expected_operator_state", ""),
                expected_state_token=values.get("expected_state_token", ""),
                reason=values.get("reason", ""),
            )
        except CommandError as exc:
            return command_error(request, case_id, exc)
        if result.audit_incomplete:
            return state_changed_audit_incomplete(request, target=case_id)
        return RedirectResponse(
            f"/cases/{quote(case_id, safe='')}?notice={result.code}", status_code=303
        )

    @application.post("/cases/{case_id}/hold")
    async def hold_case(request: Request, case_id: str):
        return await operator_state_transition(
            request, case_id, confirmation="hold", target_state="ON_HOLD"
        )

    @application.post("/cases/{case_id}/resume")
    async def resume_case(request: Request, case_id: str):
        return await operator_state_transition(
            request, case_id, confirmation="resume", target_state="ACTIVE"
        )

    @application.post("/cases/{case_id}/archive")
    async def archive_case(request: Request, case_id: str):
        return await operator_state_transition(
            request, case_id, confirmation="archive", target_state="ARCHIVED"
        )

    @application.post("/cases/{case_id}/restore")
    async def restore_case(request: Request, case_id: str):
        return await operator_state_transition(
            request, case_id, confirmation="restore", target_state="ACTIVE"
        )

    @application.post("/cases/{case_id}/note")
    async def add_case_note(request: Request, case_id: str):
        values = await _form(request)
        csrf_or_error(request, values.get("csrf_token", ""))
        if values.get("confirm") != "add_note":
            raise HTTPException(422, "Требуется явное подтверждение заметки.")
        try:
            result = commands.add_note(
                operator=request.state.session.operator,
                case_id=case_id,
                expected_state_token=values.get("expected_state_token", ""),
                note=values.get("note", ""),
            )
        except CommandError as exc:
            return command_error(request, case_id, exc)
        if result.audit_incomplete:
            return state_changed_audit_incomplete(request, target=case_id)
        return RedirectResponse(
            f"/cases/{quote(case_id, safe='')}?notice={result.code}", status_code=303
        )

    @application.post("/cases/{case_id}/privacy-review-clear")
    async def clear_case_privacy_review(request: Request, case_id: str):
        values = await _form(request)
        csrf_or_error(request, values.get("csrf_token", ""))
        if values.get("confirm") != "clear_privacy_review":
            raise HTTPException(422, "Требуется явное подтверждение privacy review.")
        try:
            result = commands.clear_privacy_review(
                operator=request.state.session.operator,
                case_id=case_id,
                expected_operator_state=values.get("expected_operator_state", ""),
                expected_state_token=values.get("expected_state_token", ""),
            )
        except CommandError as exc:
            return command_error(request, case_id, exc)
        if result.audit_incomplete:
            return state_changed_audit_incomplete(request, target=case_id)
        return RedirectResponse(
            f"/cases/{quote(case_id, safe='')}?notice={result.code}", status_code=303
        )

    @application.post("/cases/{case_id}/permanent-delete")
    async def permanently_delete_case(request: Request, case_id: str):
        values = await _form(request)
        csrf_or_error(request, values.get("csrf_token", ""))
        if values.get("confirm") != "permanent_delete_test":
            raise HTTPException(422, "Требуется явное подтверждение удаления.")
        try:
            result = commands.permanently_delete_test_case(
                operator=request.state.session.operator,
                case_id=case_id,
                expected_operator_state=values.get("expected_operator_state", ""),
                expected_state_token=values.get("expected_state_token", ""),
                confirmation=values.get("case_id_confirmation", ""),
                reason=values.get("reason", ""),
            )
        except CommandError as exc:
            return command_error(request, case_id, exc)
        if result.audit_incomplete:
            return state_changed_audit_incomplete(request, target=result.action_id)
        return RedirectResponse(
            f"/cases?view=archived&notice={result.code}", status_code=303
        )

    @application.post('/cases/{case_id}/retry-quality')
    async def retry_quality(request: Request,case_id: str):
        values=await _form(request)
        csrf_or_error(request,values.get('csrf_token',''))
        if values.get('confirm')!='retry_quality':raise HTTPException(422,'Explicit quality retry required')
        try:
            result=commands.retry_quality(operator=request.state.session.operator,case_id=case_id,
                expected_state_token=values.get('expected_state_token',''))
        except CommandError as exc:return command_error(request,case_id,exc)
        if result.audit_incomplete:return state_changed_audit_incomplete(request,target=case_id)
        return RedirectResponse(f'/cases/{case_id}?notice={result.code}',status_code=303)

    @application.post("/cases/{case_id}/approve")
    async def approve_case(request: Request, case_id: str):
        values = await _form(request)
        csrf_or_error(request, values.get("csrf_token", ""))
        if values.get("confirm") != "approve":
            raise HTTPException(422, "Требуется явное подтверждение одобрения.")
        try:
            result = commands.approve(
                operator=request.state.session.operator,
                case_id=case_id,
                expected_state_token=values.get("expected_state_token", ""),
                expected_revision=values.get("expected_revision", ""),
                expected_artifact_sha256=values.get("expected_artifact_sha256", ""),
            )
        except CommandError as exc:
            return command_error(request, case_id, exc)
        if result.audit_incomplete:
            return state_changed_audit_incomplete(request, target=case_id)
        return RedirectResponse(
            f"/cases/{case_id}?notice={result.code}", status_code=303
        )

    @application.post("/cases/{case_id}/send")
    async def send_case(request: Request, case_id: str):
        values = await _form(request)
        csrf_or_error(request, values.get("csrf_token", ""))
        if values.get("confirm") != "send":
            raise HTTPException(422, "Требуется явное подтверждение отправки.")
        try:
            result = commands.request_send(
                operator=request.state.session.operator,
                case_id=case_id,
                expected_state_token=values.get("expected_state_token", ""),
                expected_revision=values.get("expected_revision", ""),
                expected_artifact_sha256=values.get("expected_artifact_sha256", ""),
            )
        except CommandError as exc:
            return command_error(request, case_id, exc)
        if result.audit_incomplete:
            return state_changed_audit_incomplete(request, target=case_id)
        return RedirectResponse(
            f"/cases/{case_id}?notice={result.code}", status_code=303
        )

    @application.post("/cases/{case_id}/approve-test")
    async def approve_test_case(request: Request, case_id: str):
        values = await _form(request)
        csrf_or_error(request, values.get("csrf_token", ""))
        if values.get("confirm") != "approve_test_owner":
            raise HTTPException(422, "Требуется явное подтверждение TEST approval.")
        try:
            result = commands.approve_test_owner(
                operator=request.state.session.operator,
                case_id=case_id,
                expected_state_token=values.get("expected_state_token", ""),
                expected_revision=values.get("expected_revision", ""),
                expected_artifact_sha256=values.get("expected_artifact_sha256", ""),
            )
        except CommandError as exc:
            return command_error(request, case_id, exc)
        if result.audit_incomplete:
            return state_changed_audit_incomplete(request, target=case_id)
        return RedirectResponse(
            f"/cases/{case_id}?notice={result.code}", status_code=303
        )

    @application.post("/cases/{case_id}/approve-and-send-test")
    async def approve_and_send_test_case(request: Request, case_id: str):
        values = await _form(request)
        csrf_or_error(request, values.get("csrf_token", ""))
        if values.get("confirm") != "approve_and_send_test_owner":
            raise HTTPException(422, "Требуется явное подтверждение TEST delivery.")
        try:
            result = commands.approve_and_request_test_owner_send(
                operator=request.state.session.operator,
                case_id=case_id,
                expected_state_token=values.get("expected_state_token", ""),
                expected_revision=values.get("expected_revision", ""),
                expected_artifact_sha256=values.get("expected_artifact_sha256", ""),
            )
        except CommandError as exc:
            return command_error(request, case_id, exc)
        if result.audit_incomplete:
            return state_changed_audit_incomplete(request, target=case_id)
        return RedirectResponse(
            f"/cases/{case_id}?notice={result.code}", status_code=303
        )

    @application.post("/cases/{case_id}/send-test")
    async def send_test_case(request: Request, case_id: str):
        values = await _form(request)
        csrf_or_error(request, values.get("csrf_token", ""))
        if values.get("confirm") != "send_test_owner":
            raise HTTPException(422, "Требуется явное подтверждение TEST delivery.")
        try:
            result = commands.request_test_owner_send(
                operator=request.state.session.operator,
                case_id=case_id,
                expected_state_token=values.get("expected_state_token", ""),
                expected_revision=values.get("expected_revision", ""),
                expected_artifact_sha256=values.get("expected_artifact_sha256", ""),
            )
        except CommandError as exc:
            return command_error(request, case_id, exc)
        if result.audit_incomplete:
            return state_changed_audit_incomplete(request, target=case_id)
        return RedirectResponse(
            f"/cases/{case_id}?notice={result.code}", status_code=303
        )

    @application.post("/cases/{case_id}/mark-delivered")
    async def mark_delivered(request: Request, case_id: str):
        values = await _form(request)
        csrf_or_error(request, values.get("csrf_token", ""))
        if values.get("confirm") != "mark_delivered":
            raise HTTPException(422, "Требуется явное подтверждение сверки.")
        try:
            result = commands.mark_delivered(
                operator=request.state.session.operator,
                case_id=case_id,
                expected_state_token=values.get("expected_state_token", ""),
                expected_revision=values.get("expected_revision", ""),
                expected_artifact_sha256=values.get("expected_artifact_sha256", ""),
                expected_attempt_id=values.get("expected_attempt_id", ""),
                reason=values.get("reason", ""),
            )
        except CommandError as exc:
            return command_error(request, case_id, exc)
        if result.audit_incomplete:
            return state_changed_audit_incomplete(request, target=case_id)
        return RedirectResponse(
            f"/cases/{case_id}?notice={result.code}", status_code=303
        )

    @application.post("/cases/{case_id}/reconcile-audit")
    async def reconcile_audit_action(request: Request, case_id: str):
        values = await _form(request)
        csrf_or_error(request, values.get("csrf_token", ""))
        if values.get("confirm") != "reconcile_audit":
            raise HTTPException(422, "Требуется явное подтверждение reconciliation.")
        try:
            result = commands.reconcile_audit_action(
                operator=request.state.session.operator,
                target_action_id=values.get("target_action_id", ""),
                case_id=case_id,
                expected_state_token=values.get("expected_state_token", ""),
            )
        except CommandError as exc:
            return command_error(request, case_id, exc)
        return RedirectResponse(
            f"/cases/{case_id}?notice={result.code}", status_code=303
        )

    @application.get("/inbox")
    def inbox_page(request: Request):
        return render(request, "inbox.html.j2", {"ingress": ingress.snapshot(limit=200)})

    @application.post("/inbox/requeue")
    async def requeue_ingress(request: Request):
        values = await _form(request)
        csrf_or_error(request, values.get("csrf_token", ""))
        if values.get("confirm") != "requeue":
            raise HTTPException(422, "Требуется явное подтверждение повторной обработки.")
        opaque_id = values.get("opaque_id", "")[:40]
        try:
            result = ingress_commands.requeue(
                operator=request.state.session.operator,
                event_key=values.get("event_key_token", ""),
                opaque_id=opaque_id,
                expected_state_token=values.get("expected_state_token", ""),
            )
        except CommandError as exc:
            return render(request, "error.html.j2", {
                "error_code": exc.code,
                "message": exc.message,
            }, status_code=exc.status_code)
        if result.audit_incomplete:
            return state_changed_audit_incomplete(request, target=opaque_id)
        return RedirectResponse("/inbox?notice=ingress_requeued", status_code=303)

    @application.post("/system/scan")
    async def run_scan(request: Request):
        values = await _form(request)
        csrf_or_error(request, values.get("csrf_token", ""))
        if values.get("confirm") != "scan":
            raise HTTPException(422, "Требуется явное подтверждение запуска проверки.")
        try:
            action_id, _ = commands.run_scan(operator=request.state.session.operator)
        except CommandError as exc:
            return render(request, "error.html.j2", {
                "error_code": exc.code,
                "message": exc.message,
            }, status_code=exc.status_code)
        return RedirectResponse(f"/system?scan_action={action_id}", status_code=303)

    @application.get("/system")
    def system_page(request: Request, scan_action: str | None = None):
        return render(request, "system.html.j2", {
            "services": health.services_status(),
            "dashboard_process": health.dashboard_process_status(),
            "version": health.version_status(),
            "disk": health.disk_status(),
            "heartbeat": health.heartbeat_status(),
            "backups": health.backup_status(),
            "offhost_backup": health.offhost_backup_status(),
            "scan": health.scanner_status(),
            "ingress": ingress.snapshot(limit=10),
            "scan_action": scan_action,
            "workflow_counts": health.workflow_health_counts(),
            "server_b_status": "NOT_CONFIGURED",
        })

    @application.get("/health")
    def health_alias():
        return RedirectResponse("/system", status_code=303)

    @application.get("/audit")
    def audit_page(request: Request, page: int = 1):
        all_rows, error = audit.recent(500)
        per_page = 100
        pages = max(1, (len(all_rows) + per_page - 1) // per_page)
        page = min(max(1, page), pages)
        rows = all_rows[(page - 1) * per_page:page * per_page]
        return render(request, "audit.html.j2", {
            "rows": rows,
            "audit_error": error,
            "audit_diagnostics": audit.diagnostics(),
            "page": page,
            "pages": pages,
            "total_rows": len(all_rows),
        })

    def access_store(request):
        import client_access
        if request.state.session.operator != settings.username:
            raise HTTPException(403, 'Требуется администратор.')
        if not client_access.enabled():
            raise HTTPException(503, 'Клиентский доступ выключен.')
        return client_access.AccessStore(config.INGRESS_DB_PATH, now=now)

    def access_page(request, issued=None):
        try:
            overview = access_store(request).overview()
        except ValueError as exc:
            raise HTTPException(503, str(exc)) from None
        return render(request, 'access.html.j2', {**overview, 'issued':issued,
            'action_id':uuid.uuid4().hex, 'form_time':int(now())})

    @application.get('/access')
    async def access_get(request: Request):
        return access_page(request)

    @application.post('/access/invitations')
    async def access_issue(request: Request):
        values = await _form(request)
        csrf_or_error(request, values.get('csrf_token',''))
        access = access_store(request)
        try:
            base = int(values['form_time'])
            days, hours = int(values['days']), int(values['hours'])
            if not 1 <= days <= 366 or not 1 <= hours <= 168 or abs(int(now())-base)>3600:
                raise ValueError('invalid_invitation_duration')
            issued = access.issue(actor=request.state.session.operator, action_id=values['action_id'],
                target_id=values['target_id'], quota=1 if values.get('mode')=='premium_unlimited' else int(values.get('quota','1')), mode=values.get('mode','quota'),
                activate_before=base+min(hours*3600,days*86400), expires=base+days*86400)
        except (ValueError, KeyError):
            raise HTTPException(400, 'Проверьте MAX ID, квоту и сроки. Для новой выдачи обновите страницу.') from None
        return access_page(request, issued)

    @application.post('/access/revoke')
    async def access_revoke(request: Request):
        values = await _form(request)
        csrf_or_error(request, values.get('csrf_token',''))
        try:
            access_store(request).revoke(values.get('id'),kind=values.get('kind'),actor=request.state.session.operator)
        except ValueError:
            raise HTTPException(400, 'Не удалось отозвать доступ.') from None
        return RedirectResponse('/access',status_code=303)

    @application.post('/access/release')
    async def access_release(request: Request):
        values = await _form(request)
        csrf_or_error(request, values.get('csrf_token',''))
        try:
            access_store(request).release(values.get('case_id'),actor=request.state.session.operator)
        except ValueError:
            raise HTTPException(409, 'Возврат разрешён только до начала обработки.') from None
        return RedirectResponse('/access',status_code=303)

    @application.get("/clients")
    def clients(request: Request):
        return render(request, "clients.html.j2", {"clients": data.clients_summary()})

    @application.get("/outcomes")
    def outcomes(request: Request):
        return render(request, "outcomes.html.j2", {"stats": data.outcome_stats()})

    return application


app = create_app()
