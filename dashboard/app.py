#!/usr/bin/env python3
"""Панель просмотра конвейера – только чтение (TASK_dashboard.md).

    .venv/bin/uvicorn dashboard.app:app --host 127.0.0.1 --port 8080

Отдельный процесс от bot.py (п.1 задачи: падение одного не должно ронять
другой), слушает только 127.0.0.1 – аутентификации нет вообще, её роль
играет ssh-туннель (RUNBOOK.md, раздел "Панель просмотра"). Ни одного POST,
ни одной записи в cases/ – только Path.read_text/glob/stat в dashboard/data.py
и dashboard/health.py, единственная запись панели – кеш превью в
dashboard/.cache/ (thumbs.py), вне cases/.
"""
import re
from pathlib import Path

from fastapi import FastAPI, HTTPException
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from starlette.requests import Request

import dashboard.config as config
import dashboard.data as data
import dashboard.health as health
import outcome
from dashboard.thumbs import get_or_create_thumb

HERE = Path(__file__).resolve().parent

def _humanage(hours: float | None) -> str:
    """Единый формат на весь экран (не по одному на шаблон): до суток –
    часы и минуты (0 ч не пишется, это тот же формат при h=0, не третий
    отдельный случай), от суток – дни с одним знаком после запятой."""
    if hours is None:
        return "—"
    if hours < 24:
        h = int(hours)
        m = round((hours - h) * 60)
        if m == 60:  # округление минут не должно перепрыгивать в 60
            h, m = h + 1, 0
        return f"{h} ч {m} мин" if h else f"{m} мин"
    return f"{hours / 24:.1f} дн"


def _dt(value) -> str:
    return value.strftime("%d.%m %H:%M") if value else "—"


app = FastAPI(title="Панель конвейера")
templates = Jinja2Templates(directory=str(HERE / "templates"))
templates.env.filters["humanage"] = _humanage
templates.env.filters["dt"] = _dt
templates.env.filters["outcome_method"] = lambda code: outcome.METHOD_LABELS.get(code, code)
templates.env.filters["outcome_status_label"] = lambda code: outcome.STATUS_LABELS.get(code, code)
app.mount("/static", StaticFiles(directory=str(HERE / "static")), name="static")
if config.TEMPLATE_FONTS_DIR.is_dir():
    app.mount("/fonts", StaticFiles(directory=str(config.TEMPLATE_FONTS_DIR)), name="fonts")

_SAFE_NAME_RE = re.compile(r"^[^/\\]+$")


def _safe_case_dir(case_id: str) -> Path:
    """Ни один сегмент имени не должен позволять выйти из cases/ – case_id
    приходит из URL. Тот же принцип, что и с filename ниже: разрешено
    только "простое имя", без разделителей пути и без "..".."""
    if not _SAFE_NAME_RE.match(case_id) or case_id in ("..", ".") or case_id == "_draft":
        raise HTTPException(404, "кейс не найден")
    case_dir = config.CASES_DIR / case_id
    if not case_dir.is_dir():
        raise HTTPException(404, "кейс не найден")
    return case_dir


def _safe_filename(name: str) -> str:
    if not _SAFE_NAME_RE.match(name) or name in ("..", "."):
        raise HTTPException(404, "файл не найден")
    return name


@app.get("/")
def home(request: Request):
    board = data.attention_board()
    return templates.TemplateResponse(request, "home.html.j2", {"board": board})


@app.get("/cases")
def cases_list(request: Request, stage: str | None = None, sort: str = "age"):
    all_cases = data.list_cases()
    stage_counts = {s: sum(1 for c in all_cases if c.stage == s) for s in data.STAGE_ORDER}
    cases = [c for c in all_cases if c.stage == stage] if stage else all_cases
    if sort == "age":
        cases.sort(key=lambda c: c.stage_age_hours if c.stage_age_hours is not None else -1, reverse=True)
    elif sort == "id":
        cases.sort(key=lambda c: c.case_id)
    drafts = data.list_drafts()
    return templates.TemplateResponse(request, "cases.html.j2", {
        "cases": cases, "drafts": drafts,
        "stage_order": data.STAGE_ORDER, "active_stage": stage, "sort": sort,
        "stage_counts": stage_counts, "total_count": len(all_cases),
        "show_culture": any(c.culture for c in cases),
        "show_region": any(c.region for c in cases),
    })


@app.get("/cases/{case_id}")
def case_card(request: Request, case_id: str):
    _safe_case_dir(case_id)
    detail = data.case_detail(case_id)
    if detail is None:
        raise HTTPException(404, "кейс не найден")
    return templates.TemplateResponse(request, "case_detail.html.j2", {
        "case_id": case_id, "detail": detail,
    })


@app.get("/cases/{case_id}/photo/{filename}")
def case_photo(case_id: str, filename: str):
    case_dir = _safe_case_dir(case_id)
    filename = _safe_filename(filename)
    path = case_dir / "photos" / filename
    if not path.is_file():
        raise HTTPException(404, "кадр не найден")
    return FileResponse(path)


@app.get("/cases/{case_id}/thumb/{filename}")
def case_thumb(case_id: str, filename: str):
    case_dir = _safe_case_dir(case_id)
    filename = _safe_filename(filename)
    path = case_dir / "photos" / filename
    thumb = get_or_create_thumb(path)
    if thumb is None:
        raise HTTPException(404, "превью не собралось")
    return FileResponse(thumb, media_type="image/jpeg")


@app.get("/cases/{case_id}/pdf/{which}")
def case_pdf(case_id: str, which: str):
    case_dir = _safe_case_dir(case_id)
    if which == "zakluchenie":
        pdfs = sorted(case_dir.glob("*_zakluchenie.pdf"))
    elif which == "list":
        pdfs = sorted(case_dir.glob("*_list.pdf"))
    else:
        raise HTTPException(404, "нет такого PDF")
    if not pdfs:
        raise HTTPException(404, "PDF ещё не собран")
    return FileResponse(pdfs[0], media_type="application/pdf")


@app.get("/clients")
def clients(request: Request):
    return templates.TemplateResponse(request, "clients.html.j2", {
        "clients": data.clients_summary(),
    })


@app.get("/outcomes")
def outcomes(request: Request):
    return templates.TemplateResponse(request, "outcomes.html.j2", {
        "stats": data.outcome_stats(),
    })


@app.get("/health")
def health_page(request: Request):
    return templates.TemplateResponse(request, "health.html.j2", {
        "bot": health.bot_status(),
        "backups": health.backup_status(),
        "stage_counts": health.stage_counts(),
        "stage_order": data.STAGE_ORDER,
        "disk": health.disk_status(),
        "heartbeat": health.heartbeat_status(),
    })
