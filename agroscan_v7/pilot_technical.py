"""Private, read-only diagnostics in the existing MAX pilot dialogue."""

from datetime import datetime, timezone

from . import access
from .private_files import private_read
from .store import STAGES

COMMAND = "/v7_status"
REPLY = "technical_status"
JOB_STATES = {"READY", "RUNNING", "SUCCEEDED", "FAILED", "BLOCKED", "CANCELLED"}
CATEGORIES = {
    "invalid_evidence", "output_limit", "provider_timeout", "provider_unavailable",
    "provider_http_error", "financial_hold",
}


def is_recipient(path, identity):
    if path is None:
        return False
    try:
        return access.identity(private_read(path, 64).decode().strip()) == identity
    except (OSError, ValueError):
        return False


def status(db, *, bot, identity, entitlement, release):
    """Project only fixed fields from cases owned by this exact CRM membership."""
    rows = db.execute(
        "SELECT c.id,c.state,c.updated,cc.charged,"
        "EXISTS(SELECT 1 FROM reports r JOIN outbox o ON o.report_id=r.id "
        "WHERE r.case_id=c.id AND o.state='API_ACCEPTED' AND o.recipient=a.identity) AS delivered "
        "FROM cases c JOIN admissions a ON a.case_id=c.id JOIN commercial_cases cc ON cc.case_id=c.id "
        "WHERE a.identity=? AND cc.bot=? AND cc.company=? AND cc.employee=? "
        "ORDER BY c.updated DESC,c.id LIMIT 3",
        (identity, bot, entitlement.company, entitlement.employee),
    ).fetchall()
    lines = [f"V7 · ревизия {release[:7]}"]
    if not rows:
        lines.append("У этого аккаунта пока нет обращений.")
    for row in rows:
        timestamp = datetime.fromtimestamp(row["updated"], timezone.utc).strftime("%d.%m %H:%M UTC")
        pdf = "доставлен" if row["delivered"] else "нет подтверждения доставки"
        quota = "учтена" if row["charged"] else "не учтена"
        lines.append(f'{timestamp} · {row["state"]} · квота {quota} · PDF — {pdf}')
        stages = db.execute(
            "SELECT j.stage,j.state,j.cycle,s.status AS settlement,s.category "
            "FROM jobs j LEFT JOIN call_settlements s ON s.job_id=j.id "
            "WHERE j.case_id=? ORDER BY j.cycle DESC,j.rowid DESC LIMIT 6", (row["id"],),
        ).fetchall()
        for stage in reversed(stages):
            if stage["stage"] not in STAGES or stage["state"] not in JOB_STATES:
                continue
            detail = stage["category"] if stage["category"] in CATEGORIES else stage["settlement"]
            suffix = f" ({detail})" if detail else ""
            lines.append(f'{stage["cycle"] + 1} · {stage["stage"]} {stage["state"]}{suffix}')
    return "\n".join(lines)
