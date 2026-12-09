"""Reproducible synthetic MAX -> PDF -> approval -> delivery -> restore demo."""

import base64
import json
from . import access, lifecycle, delivery, report, __version__
from .store import Store, canonical
from .provider import QwenConfig, QwenProvider
from .fixtures import synthetic_case, transport
from .pipeline import Pipeline
from .budget import authorize_offline, OfflinePolicy, summary
from .max_adapter import MockMAX, MAXAdapter


def run(directory):
    store = Store.create(directory / "v7.sqlite")
    config = QwenConfig()
    authorize_offline(store, OfflinePolicy(config.digest, int(store.now()) + 3600))
    actor = lifecycle.Actor("synthetic-operator", "admin")
    grant = access.issue(store, actor, "10001", quota=3, expires=store.now() + 3600)
    images = synthetic_case()["photos"]
    remote = MockMAX(
        directory / "mock-max.sqlite",
        {
            f"https://fixtures.invalid/photo-{n + 1}": (
                base64.b64decode(p["base64"]),
                p["media_type"],
            )
            for n, p in enumerate(images)
        },
    )
    adapter = MAXAdapter(
        store, remote, webhook_secret="synthetic-offline-secret-not-production"
    )
    headers = {"X-Max-Bot-Api-Secret": "synthetic-offline-secret-not-production"}
    event = {
        "update_type": "message_created",
        "timestamp": 1795060000000,
        "message": {
            "sender": {"user_id": 10001, "is_bot": False},
            "recipient": {"user_id": 99999, "chat_type": "dialog"},
            "body": {
                "mid": "activation",
                "text": "/activate " + grant["token"],
                "attachments": [],
            },
        },
    }
    assert adapter.receive(canonical(event).encode(), headers)["status"] == "activated"
    samples = []
    for crop in ("sunflower", "corn", "winter_wheat"):
        event["message"]["body"] = {
            "mid": "synthetic-" + crop,
            "text": crop + "\nСинтетический пример. Требуется уточнить причину.",
            "attachments": [
                {
                    "type": "image",
                    "payload": {"url": f"https://fixtures.invalid/photo-{n + 1}"},
                }
                for n in range(4)
            ],
        }
        case = adapter.receive(canonical(event).encode(), headers)["case_id"]
        assert adapter.receive(canonical(event).encode(), headers)["case_id"] == case
        pipeline = Pipeline(store, QwenProvider(config, transport=transport()))
        while pipeline.run_once():
            pass
        report.run_once(store)
        report_id = store.checkpoint(case, "RENDERING")["report_id"]
        with store.db() as db:
            pdf = db.execute(
                "SELECT pdf FROM reports WHERE id=?", (report_id,)
            ).fetchone()[0]
        sample = directory / (crop + "-synthetic.pdf")
        sample.write_bytes(pdf)
        sample.chmod(0o600)
        lifecycle.decide(store, actor, report_id, "APPROVE")
        lifecycle.set_hold(store, actor, "delivery", False)
        # Reopen application and fake remote storage before sending.
        restarted = Store(store.path)
        new_remote = MockMAX(remote.path)
        delivery.run_once(restarted, new_remote)
        assert not delivery.run_once(restarted, new_remote)
        samples.append(
            {
                "crop": crop,
                "case_id": case,
                "state": restarted.inspect(case)["state"],
                "pdf": str(sample),
            }
        )
    restored = store.backup(directory / "restore.sqlite")
    assert all(restored.inspect(s["case_id"])["state"] == "SENT" for s in samples)
    assert not delivery.run_once(restored, remote)
    result = {
        "version": __version__,
        "samples": samples,
        "mock_deliveries": remote.count(),
        "accounting": summary(restored),
        "external_calls": 0,
        "production_changed": False,
        "restore_verified": True,
    }
    (directory / "evidence.json").write_text(
        json.dumps(result, ensure_ascii=False, indent=2) + "\n"
    )
    return result
