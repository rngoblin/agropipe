"""Здоровье системы (TASK_dashboard.md, п.4.5) – тоже только чтение: статус
процесса, свежесть бэкапа, счёт кейсов по стадиям, свободное место."""
from __future__ import annotations

import os
import json
import shutil
import subprocess
import time
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path

import backup_cases
import dashboard.config as config
import case_state
from dashboard.data import CaseSummary, STAGE_ORDER, list_cases


PROCESS_STARTED_MONOTONIC = time.monotonic()


@dataclass
class BotStatus:
    method: str          # "systemctl" | "webhook.log" | "неизвестно"
    active: bool | None   # None – не удалось определить
    detail: str


def bot_status() -> BotStatus:
    try:
        result = subprocess.run(
            ["systemctl", "is-active", config.BOT_SERVICE_NAME],
            capture_output=True, text=True, timeout=3)
        state = result.stdout.strip()
        if state:
            return BotStatus(method="systemctl", active=(state == "active"), detail=state)
    except (FileNotFoundError, subprocess.SubprocessError):
        pass
    # Запасной путь – если systemctl недоступен (например, локальный
    # запуск не под systemd) – свежесть webhook.log как признак жизни.
    if config.WEBHOOK_LOG_PATH.is_file():
        mtime = datetime.fromtimestamp(config.WEBHOOK_LOG_PATH.stat().st_mtime)
        fresh_minutes = (datetime.now() - mtime).total_seconds() / 60
        return BotStatus(method="webhook.log", active=fresh_minutes < 60,
                          detail=f"последняя запись {fresh_minutes:.0f} мин. назад")
    return BotStatus(method="неизвестно", active=None,
                      detail="systemctl недоступен, webhook.log не найден")


@dataclass
class ServiceStatus:
    name: str
    active: bool | None
    state: str
    pid: int | None
    started_at: str | None


def service_status(name: str) -> ServiceStatus:
    try:
        result = subprocess.run(
            [
                "systemctl", "show", name,
                "-p", "ActiveState",
                "-p", "SubState",
                "-p", "MainPID",
                "-p", "ActiveEnterTimestamp",
            ],
            capture_output=True,
            text=True,
            timeout=3,
        )
        values = {}
        for line in result.stdout.splitlines():
            if "=" in line:
                key, value = line.split("=", 1)
                values[key] = value
        if values.get("ActiveState"):
            pid_raw = values.get("MainPID", "0")
            return ServiceStatus(
                name=name,
                active=values["ActiveState"] == "active",
                state=f"{values['ActiveState']} / {values.get('SubState', 'unknown')}",
                pid=int(pid_raw) if pid_raw.isdigit() and pid_raw != "0" else None,
                started_at=values.get("ActiveEnterTimestamp") or None,
            )
    except (FileNotFoundError, subprocess.SubprocessError, ValueError):
        pass
    return ServiceStatus(name=name, active=None, state="unknown", pid=None, started_at=None)


def services_status() -> list[ServiceStatus]:
    bot = service_status(config.BOT_SERVICE_NAME)
    dashboard = service_status(config.DASHBOARD_SERVICE_NAME)
    if dashboard.active is None:
        dashboard = ServiceStatus(
            name=config.DASHBOARD_SERVICE_NAME,
            active=True,
            state="active / current process",
            pid=os.getpid(),
            started_at=None,
        )
    return [bot, dashboard]


@dataclass
class VersionStatus:
    commit: str | None
    dirty: bool | None


def version_status() -> VersionStatus:
    try:
        commit = subprocess.run(
            ["git", "rev-parse", "HEAD"],
            cwd=config.REPO_ROOT,
            capture_output=True,
            text=True,
            timeout=3,
        )
        status = subprocess.run(
            ["git", "status", "-s", "-uno"],
            cwd=config.REPO_ROOT,
            capture_output=True,
            text=True,
            timeout=3,
        )
        if commit.returncode == 0 and status.returncode == 0:
            return VersionStatus(commit.stdout.strip(), bool(status.stdout.strip()))
    except (FileNotFoundError, subprocess.SubprocessError):
        pass
    return VersionStatus(None, None)


def dashboard_process_status() -> dict:
    return {
        "pid": os.getpid(),
        "uptime_seconds": max(0, int(time.monotonic() - PROCESS_STARTED_MONOTONIC)),
    }


def scanner_status() -> dict:
    return case_state.scan_cases(config.CASES_DIR)


def workflow_health_counts() -> dict[str, int]:
    counts = {"pending_mutations": 0, "sending": 0, "stuck": 0}
    if not config.CASES_DIR.is_dir():
        return counts
    for case_dir in config.CASES_DIR.iterdir():
        if not case_dir.is_dir() or case_dir.name.startswith(("_", ".")):
            continue
        counts["pending_mutations"] += int((case_dir / ".CASE_MUTATION.json").is_file())
        counts["sending"] += int((case_dir / "SENDING").is_file())
        counts["stuck"] += int((case_dir / "STUCK").is_file())
    return counts


@dataclass
class BackupStatus:
    name: str
    last_success: datetime | None
    age_hours: float | None


def backup_status() -> list[BackupStatus]:
    """Перечисляет назначения из backup_config.yaml (backup_cases.load_
    destinations – та же функция, что использует сам backup_cases.py, не
    вторая её копия), а не только те, для которых уже есть файл-метка
    успеха – так видно и назначение, для которого бэкап ещё ни разу не
    прошёл. Имя "default" (backup_config.yaml нет вовсе, ровно одно
    назначение по умолчанию – backup_cases.load_destinations) само по себе
    ничего не говорит панели, показываем путь назначения вместо него;
    настоящие имена из конфигурации ("local", "server") остаются как есть."""
    try:
        destinations, _ = backup_cases.load_destinations()
    except SystemExit:
        return []
    out = []
    for dest in destinations:
        marker = config.REPO_ROOT / f".backup_state_last_success_{dest.name}"
        when = None
        if marker.is_file():
            try:
                when = datetime.fromisoformat(marker.read_text(encoding="utf-8").strip())
            except (OSError, ValueError):
                when = None
        label = dest.name if dest.name != "default" else str(dest.path)
        age = (datetime.now() - when).total_seconds() / 3600 if when else None
        out.append(BackupStatus(name=label, last_success=when, age_hours=age))
    return out


@dataclass
class OffHostBackupStatus:
    state: str
    safe: bool
    backup_id: str | None
    created_at: datetime | None
    verified_at: datetime | None
    age_hours: float | None
    destination_class: str | None
    encrypted_size: int | None
    warning: str | None


def _aware_datetime(value: object) -> datetime | None:
    if not isinstance(value, str):
        return None
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    if parsed.tzinfo is None:
        return None
    return parsed.astimezone(timezone.utc)


def offhost_backup_status(now: datetime | None = None) -> OffHostBackupStatus:
    now = now or datetime.now(timezone.utc)
    path = config.OFFHOST_BACKUP_STATUS_PATH
    if not path.is_file():
        return OffHostBackupStatus(
            "missing", False, None, None, None, None, None, None,
            "verified off-host backup отсутствует",
        )
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return OffHostBackupStatus(
            "invalid", False, None, None, None, None, None, None,
            "off-host status повреждён",
        )
    if not isinstance(payload, dict) or payload.get("schema") != "agro.offhost-backup-status/v1.0":
        return OffHostBackupStatus(
            "invalid", False, None, None, None, None, None, None,
            "off-host status имеет неизвестную schema",
        )
    verified = payload.get("last_verified")
    if not isinstance(verified, dict):
        warning = payload.get("last_error_code") or "verified backup отсутствует"
        return OffHostBackupStatus(
            "failed", False, None, None, None, None, None, None, str(warning),
        )
    created_at = _aware_datetime(verified.get("created_at"))
    verified_at = _aware_datetime(verified.get("verified_at"))
    if created_at is None or verified_at is None:
        return OffHostBackupStatus(
            "invalid", False, None, None, None, None, None, None,
            "off-host timestamps невалидны",
        )
    if (
        (created_at - now).total_seconds() > 300
        or (verified_at - now).total_seconds() > 300
        or (created_at - verified_at).total_seconds() > 300
    ):
        return OffHostBackupStatus(
            "invalid", False, None, None, None, None, None, None,
            "off-host timestamps несовместимы с текущим временем",
        )
    age = max(0.0, (now - created_at).total_seconds() / 3600)
    stale = age >= config.OFFHOST_BACKUP_STALE_HOURS
    last_failed = payload.get("last_attempt_result") == "failure"
    warning = str(payload.get("last_error_code")) if last_failed else None
    state = "stale" if stale else ("verified_with_warning" if last_failed else "verified")
    return OffHostBackupStatus(
        state=state,
        safe=not stale,
        backup_id=str(verified.get("backup_id")) if verified.get("backup_id") else None,
        created_at=created_at,
        verified_at=verified_at,
        age_hours=age,
        destination_class=(
            str(verified.get("destination_class"))
            if verified.get("destination_class") else None
        ),
        encrypted_size=(
            int(verified["encrypted_size"])
            if isinstance(verified.get("encrypted_size"), int) else None
        ),
        warning=warning,
    )


def stage_counts(cases: list[CaseSummary] | None = None) -> dict[str, int]:
    cases = list_cases() if cases is None else cases
    counts = {stage: 0 for stage in STAGE_ORDER}
    for c in cases:
        counts[c.stage] = counts.get(c.stage, 0) + 1
    return counts


@dataclass
class DiskStatus:
    free_bytes: int
    total_bytes: int
    low: bool


def disk_status() -> DiskStatus:
    usage = shutil.disk_usage(config.CASES_DIR if config.CASES_DIR.exists() else config.REPO_ROOT)
    return DiskStatus(free_bytes=usage.free, total_bytes=usage.total,
                       low=usage.free < config.DISK_FREE_MIN_BYTES)


@dataclass
class HeartbeatStatus:
    age_hours: float | None   # None – heartbeat.txt ещё ни разу не писался
    stale: bool


def heartbeat_status() -> HeartbeatStatus:
    """B3 (TASK_outcome_and_health.md): свежесть отметки run_delivery_loop –
    бот (веб-сервер) может отвечать, а этот фоновый цикл встать молча."""
    if not config.HEARTBEAT_PATH.is_file():
        return HeartbeatStatus(age_hours=None, stale=True)
    age = (datetime.now() - datetime.fromtimestamp(
        config.HEARTBEAT_PATH.stat().st_mtime)).total_seconds() / 3600
    return HeartbeatStatus(age_hours=age, stale=age >= config.HEARTBEAT_STALE_HOURS)
