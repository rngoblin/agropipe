"""Existing pipeline/report/outbox orchestration, disabled by service cutover gate."""

from . import access, delivery, quality, release, report
from .budget import policy_for, _public_gate
from .lifecycle import Actor
from .max_pilot import authorize_delivery
from .commercial import case_filter
import os


def run_once(store, pipeline, transport_for_recipient, *, handoff_only=False):
    store.recover()
    delivery.recover(store)
    selected = None
    if handoff_only:
        with store.db() as db:
            selected = db.execute(
                "SELECT j.case_id FROM jobs j JOIN completed_handoffs h ON h.case_id=j.case_id WHERE j.state='READY' AND j.available<=?"
                + case_filter(db, "j.case_id", False) + " ORDER BY j.available LIMIT 1",
                (store.now(),),
            ).fetchone()
    progressed = False
    if not handoff_only or selected:
        prior_case = pipeline.case_id
        try:
            if selected:
                pipeline.case_id = selected[0]
            progressed = pipeline.run_once()
            progressed = (
                report.run_once(store, case_id=selected[0] if selected else None)
                or progressed
            )
        finally:
            pipeline.case_id = prior_case
    progressed = release.run_once(store, handoff_only=handoff_only) or progressed
    with store.db() as db:
        if db.execute("SELECT delivery_hold FROM controls").fetchone()[0]:
            return progressed
        policy = policy_for(db)
        if policy.scope != "public_beta":
            return progressed
        _public_gate(store, db, policy)
        row = db.execute(
            delivery.READY_REPORT
            + " AND EXISTS (SELECT 1 FROM jobs q JOIN attempts a ON a.job_id=q.id "
            "JOIN outcomes o ON o.attempt_id=a.id WHERE q.case_id=r.case_id "
            "AND q.stage='VALIDATING' AND o.status='SUCCEEDED' "
            "AND json_extract(o.result,'$.quality_gate.status')='PASS' "
            "AND json_extract(o.result,'$.quality_gate.schema')=? "
            "AND json_extract(o.result,'$.quality_gate.catalog_sha256')=?) "
            "AND (d.actor<>? OR ?=1) "
            + (
                "AND EXISTS(SELECT 1 FROM completed_handoffs h WHERE h.case_id=r.case_id) "
                if handoff_only
                else ""
            )
            + case_filter(db, "r.case_id", False)
            + " ORDER BY r.created,o.id LIMIT 1",
            (
                int(access.mode() == "open_beta"), store.now(), quality.VERSION,
                quality.digest(quality.load_catalog()), release.ACTOR,
                int(os.environ.get(release.FLAG) == "1"),
            ),
        ).fetchone()
        if not row:
            return progressed
    permit = authorize_delivery(
        store,
        Actor("public-worker", "admin"),
        row["id"],
        expires=min(store.now() + 180, policy.evidence_expires),
        public_beta=True,
    )
    return (
        delivery.run_once(
            store, transport_for_recipient(row["recipient"]), permit_id=permit
        )
        or progressed
    )
