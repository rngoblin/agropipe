#!/usr/bin/env python3
"""Пересоздаёт подписку бота на вебхук MAX с учётом кнопок (message_callback).

Разовая ручная операция после деплоя или смены набора событий, не часть
обычного запуска. Меняет состояние на стороне MAX – не вызывается из кода,
только руками:

    .venv/bin/python subscribe.py
"""
import os
from pathlib import Path

import httpx
from dotenv import load_dotenv

HERE = Path(__file__).parent
load_dotenv(HERE / ".env")

TOKEN = os.environ["MAX_BOT_TOKEN"]
WEBHOOK_URL = os.environ.get("WEBHOOK_URL", "https://agropipeline.ru/webhook")
CA_BUNDLE = "/etc/ssl/certs/ca-certificates.crt"

if __name__ == "__main__":
    r = httpx.post(
        "https://platform-api2.max.ru/subscriptions",
        headers={"Authorization": TOKEN},
        json={"url": WEBHOOK_URL, "update_types": ["message_created", "bot_started", "message_callback"]},
        verify=CA_BUNDLE,
        timeout=20,
    )
    print(r.status_code, r.text)
