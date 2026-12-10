"""Minimal operator queries and one-step worker; no shell or legacy config."""

import re

from . import __version__, budget, case_status, report, delivery
from .lifecycle import controls
from .commercial import has_registry, overview as commercial_overview


def overview(store):
    with store.db() as db:
        commercial_columns = (", b.error,b.failures" if has_registry(db) else "")
        commercial_join = "LEFT JOIN commercial_cases b ON b.case_id=c.id" if commercial_columns else ""
        cases = [case_status.view(row, store.now()) if commercial_columns and row["failures"] is not None
                 else {k: row[k] for k in ("id", "state", "created", "updated")} for row in db.execute(
            f"SELECT c.id,c.state,c.created,c.updated,{case_status.HOLD} AS held{commercial_columns} "
            f"FROM cases c {commercial_join} ORDER BY c.created DESC"
        )]
        queue = [
            dict(r)
            for r in db.execute(
                "SELECT stage,state,count(*) AS count FROM jobs GROUP BY stage,state"
            )
        ]
        workers = [dict(r) for r in db.execute("SELECT * FROM worker_status")]
        auth = db.execute("SELECT policy FROM budget_authority WHERE id=1").fetchone()
        last = db.execute(
            "SELECT max(updated) FROM cases WHERE state='SENT'"
        ).fetchone()[0]
        integrity = db.execute("PRAGMA quick_check").fetchone()[0]
        commercial = commercial_overview(db, store.now()) if db.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='commercial_cases'"
        ).fetchone() else None
    return {
        "version": __version__,
        "cases": cases,
        "queue": queue,
        "commercial": commercial,
        "workers": workers,
        "budget": budget.summary(store),
        "holds": controls(store),
        "database": integrity,
        "last_sent": last,
        "authorization": __import__("json").loads(auth[0]) if auth else None,
        "provider": "Qwen: default mock; separately authorized isolated ProxyAPI canary",
        "delivery": "mock only",
        "live_inference_hold": True,
        "live_delivery_hold": True,
    }


def detail(store, case):
    from .intake import pending_request, response
    import json

    result = store.inspect(case)
    with store.db() as db:
        commercial = db.execute(
            f"SELECT b.error,b.failures,{case_status.HOLD} AS held FROM commercial_cases b "
            "JOIN cases c ON c.id=b.case_id WHERE c.id=?", (case,),
        ).fetchone() if has_registry(db) else None
        if commercial:
            result["status"] = case_status.view({**result, **dict(commercial)}, store.now())["status"]
        result["reports"] = [
            dict(r)
            for r in db.execute(
                "SELECT id,revision,digest FROM reports WHERE case_id=? ORDER BY revision",
                (case,),
            )
        ]
        result["deliveries"] = [
            dict(r)
            for r in db.execute(
                "SELECT o.id,o.state,o.receipt FROM outbox o JOIN reports r ON r.id=o.report_id WHERE r.case_id=?",
                (case,),
            )
        ]
        result["costs"] = [
            dict(r)
            for r in db.execute(
                "SELECT c.currency,c.provider,c.scope,c.model,c.pricing_version,c.estimated_micro,c.reserved_micro,s.actual_micro,s.status FROM provider_calls c JOIN jobs j ON j.id=c.job_id LEFT JOIN call_settlements s ON s.job_id=c.job_id WHERE j.case_id=?",
                (case,),
            )
        ]
        latest = db.execute(
            "SELECT revision,state,issues FROM intake_revisions "
            "WHERE case_id=? ORDER BY revision DESC LIMIT 1", (case,),
        ).fetchone()
        if latest:
            result["intake"] = {"revision": latest["revision"], **response(
                case, latest["state"], json.loads(latest["issues"])
            )}
        clarification = pending_request(db, case)
        if clarification:
            result["clarification"] = clarification
        result["reanalyses"] = [dict(row) for row in db.execute(
            "SELECT revision,payload_sha256,evidence_sha256,created,"
            "json_extract(result,'$.quality_gate.status') AS gate "
            "FROM intake_reanalyses WHERE case_id=? ORDER BY revision", (case,)
        )]
    result["evidence"] = store.checkpoint(case, "VALIDATING")
    return result


def photo_listing(store, case):
    from .intake import archived_photos

    normalized = store.checkpoint(case, "NORMALIZING") or {}
    current = [{"id": item["id"], "archived": False} for item in normalized.get("images", ())]
    with store.db() as db:
        frames = archived_photos(db, case)
    return current + [{"id": f"archive-{index}", "archived": True}
                      for index in range(1, len(frames) + 1)]


def case_photo(store, case, photo):
    from .intake import archived_photos
    from .images import InvalidImage, normalize_images

    if match := re.fullmatch(r"archive-([1-9][0-9]{0,2})", photo):
        with store.db() as db:
            frames = archived_photos(db, case)
        index = int(match[1]) - 1
        if index < len(frames):
            try:
                return normalize_images([{**frames[index], "id": "photo-1"}])[0]
            except InvalidImage:
                return None
        return None
    normalized = store.checkpoint(case, "NORMALIZING") or {}
    return next((item for item in normalized.get("images", ()) if item["id"] == photo), None)


def step(store, pipeline, max_transport):
    from .maintenance import capacity
    from .store import Conflict

    if capacity(store)["storage_low"]:
        raise Conflict("storage_low")
    store.recover()
    delivery.recover(store)
    with store.db(write=True) as db:
        db.execute(
            "INSERT INTO worker_status VALUES('offline-worker',?,'running') ON CONFLICT(name) DO UPDATE SET last_seen=excluded.last_seen,phase=excluded.phase",
            (store.now(),),
        )
    progress = (
        pipeline.run_once()
        or report.run_once(store)
        or delivery.run_once(store, max_transport)
    )
    with store.db(write=True) as db:
        db.execute(
            "UPDATE worker_status SET last_seen=?,phase='idle' WHERE name='offline-worker'",
            (store.now(),),
        )
    return progress
