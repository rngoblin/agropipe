"""Run the local offline operator console on 127.0.0.1; never deploys/registers MAX."""

import argparse
import base64
import os
from pathlib import Path
import threading
import uvicorn
from .store import Store, SCHEMA_VERSION
from .provider import QwenConfig, QwenProvider
from .fixtures import transport, synthetic_case
from .pipeline import Pipeline
from .max_adapter import MockMAX, MAXAdapter
from .dashboard import create_app
from .lifecycle import Actor
from .operations import step


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--directory", type=Path, required=True)
    parser.add_argument("--port", type=int, default=8077)
    args = parser.parse_args()
    if not 1024 <= args.port <= 65535:
        parser.error("invalid local port")
    admin = os.environ.get("AGROSCAN_V7_ADMIN_TOKEN", "")
    if len(admin) < 32:
        parser.error("AGROSCAN_V7_ADMIN_TOKEN of at least 32 characters required")
    directory = args.directory.resolve()
    store = Store(directory / "v7.sqlite")
    with store.db() as db:
        if db.execute("PRAGMA user_version").fetchone()[0] != SCHEMA_VERSION:
            parser.error("explicit v5 migration required")
    attachments = {
        f"https://fixtures.invalid/photo-{n + 1}": (
            base64.b64decode(p["base64"]),
            p["media_type"],
        )
        for n, p in enumerate(synthetic_case()["photos"])
    }
    remote = MockMAX(directory / "mock-max.sqlite", attachments)
    secret = os.environ.get("AGROSCAN_V7_MAX_WEBHOOK_SECRET")
    adapter = MAXAdapter(store, remote, webhook_secret=secret) if secret else None
    credentials = {admin: Actor("owner", "admin")}
    operator = os.environ.get("AGROSCAN_V7_OPERATOR_TOKEN")
    if operator:
        if operator == admin:
            parser.error("operator and admin credentials must differ")
        credentials[operator] = Actor("operator", "operator")
    app = create_app(store, remote, credentials, max_adapter=adapter)
    pipeline = Pipeline(store, QwenProvider(QwenConfig(), transport=transport()))
    stop = threading.Event()

    def work():
        while not stop.is_set():
            try:
                step(store, pipeline, remote)
            except Exception:
                # Never emit untrusted exception bodies or payloads.
                try:
                    with store.db(write=True) as db:
                        db.execute(
                            "UPDATE worker_status SET phase='error',last_seen=? WHERE name='offline-worker'",
                            (store.now(),),
                        )
                except Exception:
                    # Disk full/lock may also prevent heartbeat writes. Do not kill
                    # the worker while handling the original storage error.
                    pass
            stop.wait(1)

    thread = threading.Thread(target=work, daemon=True)
    thread.start()
    try:
        uvicorn.run(app, host="127.0.0.1", port=args.port, access_log=False)
    finally:
        stop.set()
        thread.join(timeout=125)


if __name__ == "__main__":
    main()
