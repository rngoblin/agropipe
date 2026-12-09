"""Пороги и пути панели – читаются из общей конфигурации бота, не заданы
свои (TASK_dashboard.md, п.3: "пороги... берутся из той же конфигурации,
что использует intake.py, не дублируются"). Панель не импортирует intake.py
целиком (там асинхронный клиент MAX, сетевые вызовы при импорте по духу
недопустимы для read-only процесса другого назначения) – читает тот же
bot_config.yaml напрямую, тем же способом.

CASES_DIR переопределяется переменной окружения AGROPIPE_CASES_DIR – нужно
для нагрузочной проверки п.6 приёмки (30 кейсов) без замусоривания
настоящей cases/, и вообще для любого запуска панели не из корня репозитория.
"""
import os
from pathlib import Path

import yaml
from dotenv import dotenv_values
from runtime_paths import bot_env_path

REPO_ROOT = Path(__file__).resolve().parent.parent
CASES_DIR = Path(os.environ.get("AGROPIPE_CASES_DIR", REPO_ROOT / "cases"))
DRAFTS_DIR = CASES_DIR / "_draft"
TEMPLATE_FONTS_DIR = REPO_ROOT / "template" / "fonts"
THUMB_CACHE_DIR = Path(os.environ.get(
    "AGROPIPE_THUMB_CACHE_DIR", REPO_ROOT / "dashboard" / ".cache" / "thumbs"))
STATE_DIR = Path(os.environ.get("AGROPIPE_STATE_DIR", REPO_ROOT / ".state"))
INGRESS_DB_PATH = Path(os.environ.get(
    "AGROPIPE_INGRESS_DB", STATE_DIR / "webhook_ingress.sqlite3"))
AUDIT_LOG_PATH = Path(os.environ.get(
    "DASHBOARD_AUDIT_LOG", STATE_DIR / "dashboard_audit.jsonl"))
AUDIT_LOG_WARN_BYTES = int(os.environ.get(
    "DASHBOARD_AUDIT_LOG_WARN_BYTES", str(50 * 1024 * 1024)))
OFFHOST_BACKUP_STATUS_PATH = Path(os.environ.get(
    "AGROPIPE_OFFHOST_BACKUP_STATUS", STATE_DIR / "offhost_backup_status.json"))
OFFHOST_BACKUP_STALE_HOURS = int(os.environ.get(
    "AGROPIPE_OFFHOST_BACKUP_STALE_HOURS", "26"))

_BOT_CONFIG_PATH = REPO_ROOT / "bot_config.yaml"
_BOT_ENV_PATH = bot_env_path(REPO_ROOT)


def _load_bot_config() -> dict:
    if not _BOT_CONFIG_PATH.is_file():
        return {}
    return yaml.safe_load(_BOT_CONFIG_PATH.read_text(encoding="utf-8")) or {}


_BOT_CONFIG = _load_bot_config()


def _load_owner_user_id() -> int | None:
    file_values = dotenv_values(_BOT_ENV_PATH) if _BOT_ENV_PATH.is_file() else {}
    raw = os.environ.get("OWNER_USER_ID", file_values.get("OWNER_USER_ID"))
    value = str(raw).strip() if raw is not None else ""
    return int(value) if value.isdigit() else None


OWNER_USER_ID = _load_owner_user_id()

STALE_CASE_HOURS = _BOT_CONFIG.get("stale_case_hours", 48)
DRAFT_ABANDONED_HOURS = _BOT_CONFIG.get("draft_abandoned_hours", 6)
DRAFT_STALE_HOURS = _BOT_CONFIG.get("draft_stale_hours", 24)

BOT_SERVICE_NAME = os.environ.get("AGROPIPE_BOT_SERVICE", "agropipe-bot")
DASHBOARD_SERVICE_NAME = os.environ.get(
    "AGROPIPE_DASHBOARD_SERVICE", "agropipe-dashboard"
)
WEBHOOK_LOG_PATH = Path(os.environ.get("AGROPIPE_WEBHOOK_LOG", REPO_ROOT / "webhook.log"))
DISK_FREE_MIN_BYTES = 1 * 1024 * 1024 * 1024  # тот же порог, что DISK_FREE_MIN_BYTES в intake.py

# TASK_outcome_and_health.md, блок B3: heartbeat.txt пишет run_delivery_loop
# (intake.py) раз в час – тот же путь, переопределяемый той же переменной
# окружения, что и WEBHOOK_LOG_PATH выше, по той же причине (нагрузочная
# проверка, запуск не из корня репозитория).
HEARTBEAT_PATH = Path(os.environ.get("AGROPIPE_HEARTBEAT_PATH", REPO_ROOT / "heartbeat.txt"))
HEARTBEAT_STALE_HOURS = _BOT_CONFIG.get("heartbeat_stale_hours", 2)
