"""Здоровье системы (TASK_dashboard.md, п.4.5) – тоже только чтение: статус
процесса, свежесть бэкапа, счёт кейсов по стадиям, свободное место."""
from __future__ import annotations

import shutil
import subprocess
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

import backup_cases
import dashboard.config as config
from dashboard.data import CaseSummary, STAGE_ORDER, list_cases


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
class BackupStatus:
    name: str
    last_success: datetime | None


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
        out.append(BackupStatus(name=label, last_success=when))
    return out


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
