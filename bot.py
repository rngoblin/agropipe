"""Попугай. Принимает вебхук MAX, отвечает тем же текстом.
Всё входящее пишется в webhook.log целиком: формат Update
на слово не берём, смотрим по факту."""
import json
import os
from pathlib import Path

import httpx
from dotenv import load_dotenv
from fastapi import FastAPI, Request

HERE = Path(__file__).parent
load_dotenv(HERE / ".env")

API = "https://platform-api2.max.ru"
CA_BUNDLE = "/etc/ssl/certs/ca-certificates.crt"
TOKEN = os.environ["MAX_BOT_TOKEN"]
LOG = HERE / "webhook.log"

app = FastAPI()


def _log(kind, payload):
    with LOG.open("a", encoding="utf-8") as f:
        f.write(f"--- {kind}\n{json.dumps(payload, ensure_ascii=False, indent=2)}\n")


@app.get("/webhook")
def health():
    return {"ok": True}


@app.post("/webhook")
async def webhook(request: Request):
    body = await request.json()
    _log("headers", dict(request.headers))
    _log("update", body)

    if body.get("update_type") != "message_created":
        return {"ok": True}

    msg = body.get("message") or {}
    text = (msg.get("body") or {}).get("text")
    user_id = (msg.get("sender") or {}).get("user_id")

    if user_id and text:
        try:
            r = httpx.post(f"{API}/messages",
                           params={"user_id": user_id},
                           headers={"Authorization": TOKEN},
                           json={"text": f"Попугай: {text}"},
                           timeout=20,
                           verify=CA_BUNDLE)
            _log("send", {"status": r.status_code, "body": r.text[:500]})
        except httpx.HTTPError as e:
            _log("send_error", {"error": str(e)})

    return {"ok": True}
