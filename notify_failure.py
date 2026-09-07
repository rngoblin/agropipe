#!/usr/bin/env python3
"""Уведомление владельцу при аварийном завершении agropipe-bot
(TASK_outcome_and_health.md, блок B1) – запускается `systemd` через
`OnFailure=` (deploy/agropipe-bot-notify.service), отдельным процессом от
бота: если упал сам бот, отправлять уведомление через него нечем. Прямой
вызов к API MAX (intake.MaxAPI), не через веб-хук бота.

`systemd` вызывает `OnFailure=` только когда юнит переходит в состояние
"failed" (ненулевой код выхода или необработанный сигнал) – не на штатный
`systemctl restart`/`stop` (там Result=success), так что деплой сам по
себе уведомление не шлёт, разбирать это здесь не нужно – это делает
systemd своей стандартной семантикой.

    .venv/bin/python notify_failure.py agropipe-bot.service

Дедупликация – файл-маркер рядом со скриптом (`.failure_notify_last`, тот
же приём, что `.disk_low_notified` в intake.py): при длящемся сбое (частый
рестарт-луп, RestartSec=5 в юните) уведомления не должны сыпаться на
каждый цикл.
"""
import asyncio
import os
import sys
import time
from pathlib import Path

from dotenv import load_dotenv

HERE = Path(__file__).parent
load_dotenv(HERE / ".env")

import intake  # noqa: E402 (после load_dotenv – OWNER_USER_ID/CA_BUNDLE читаются при импорте)
from state_atomicity import atomic_write_text  # noqa: E402

DEBOUNCE_SECONDS = 15 * 60   # не чаще одного уведомления за это окно
MARKER_PATH = HERE / ".failure_notify_last"


def _debounced() -> bool:
    if not MARKER_PATH.is_file():
        return False
    try:
        last = float(MARKER_PATH.read_text(encoding="utf-8").strip())
    except (OSError, ValueError):
        return False
    return (time.time() - last) < DEBOUNCE_SECONDS


async def notify(unit: str) -> int:
    if not intake.OWNER_USER_ID:
        print("OWNER_USER_ID не задан, уведомление не отправлено", file=sys.stderr)
        return 1
    token = os.environ.get("MAX_BOT_TOKEN")
    if not token:
        print("MAX_BOT_TOKEN не задан, уведомление не отправлено", file=sys.stderr)
        return 1
    if _debounced():
        print("уведомление подавлено (дедупликация, длящийся сбой)", file=sys.stderr)
        return 0

    api = intake.MaxAPI(token)
    try:
        await api.send_text(
            int(intake.OWNER_USER_ID),
            f"{unit}: аварийное завершение. journalctl -u {unit} -n 50")
        atomic_write_text(MARKER_PATH, str(time.time()))
    finally:
        await api.aclose()
    return 0


if __name__ == "__main__":
    unit_name = sys.argv[1] if len(sys.argv) > 1 else "служба"
    sys.exit(asyncio.run(notify(unit_name)))
