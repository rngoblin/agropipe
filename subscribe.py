#!/usr/bin/env python3
"""Пересоздаёт подписку бота на вебхук MAX с учётом кнопок (message_callback).

Разовая ручная операция после деплоя или смены набора событий, не часть
обычного запуска. Меняет состояние на стороне MAX – не вызывается из кода,
только руками:

    .venv/bin/python subscribe.py
"""
import os
import sys
from pathlib import Path

import httpx
import yaml
from dotenv import load_dotenv

from webhook_ingress import validate_secret

HERE = Path(__file__).parent
load_dotenv(HERE / ".env")

TOKEN = os.environ["MAX_BOT_TOKEN"]
WEBHOOK_URL = os.environ.get("WEBHOOK_URL", "https://agropipeline.ru/webhook")
WEBHOOK_SECRET = os.environ.get("MAX_WEBHOOK_SECRET")
# TASK_loud_defaults.md, блок D: тот же ca_bundle из bot_config.yaml, что и
# intake.py – один источник, не разъезжаются на разных машинах.
_bot_config_path = HERE / "bot_config.yaml"
_bot_config = yaml.safe_load(_bot_config_path.read_text(encoding="utf-8")) if _bot_config_path.is_file() else {}
CA_BUNDLE = _bot_config.get("ca_bundle", "/etc/ssl/certs/ca-certificates.crt")

if __name__ == "__main__":
    try:
        WEBHOOK_SECRET = validate_secret(WEBHOOK_SECRET)
    except ValueError as exc:
        sys.exit(str(exc))
    if not Path(CA_BUNDLE).is_file():
        sys.exit(f"нет {CA_BUNDLE} – TLS до MAX не поднимется, см. bot_config.yaml: ca_bundle")
    r = httpx.post(
        "https://platform-api2.max.ru/subscriptions",
        headers={"Authorization": TOKEN},
        json={
            "url": WEBHOOK_URL,
            "update_types": ["message_created", "bot_started", "message_callback"],
            "secret": WEBHOOK_SECRET,
        },
        verify=CA_BUNDLE,
        timeout=20,
    )
    try:
        response = r.json()
    except ValueError:
        response = {}
    success = r.status_code == 200 and response.get("success") is True
    print(r.status_code, {"success": success})
    if not success:
        sys.exit(1)
