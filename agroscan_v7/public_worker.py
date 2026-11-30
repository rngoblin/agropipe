"""Existing pipeline/report/outbox orchestration, disabled by service cutover gate."""

from . import delivery, report
from .budget import policy_for, _public_gate
from .lifecycle import Actor
from .max_pilot import authorize_delivery


def run_once(store, pipeline, transport_for_recipient, *, handoff_only=False):
    store.recover()
    delivery.recover(store)
    selected = None
    if handoff_only:
        with store.db() as db:
            selected = db.execute(
                "SELECT j.case_id FROM jobs j JOIN completed_handoffs h ON h.case_id=j.case_id WHERE j.state='READY' AND j.available<=? ORDER BY j.available LIMIT 1",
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
    with store.db() as db:
        if db.execute("SELECT delivery_hold FROM controls").fetchone()[0]:
            return progressed
        policy = policy_for(db)
        if policy.scope != "public_beta":
            return progressed
        _public_gate(store, db, policy)
        row = db.execute(
            "SELECT o.id,o.recipient FROM outbox o JOIN decisions d ON d.report_id=o.report_id JOIN reports r ON r.id=o.report_id WHERE o.state='READY' AND d.action='APPROVE' "
            + (
                "AND EXISTS(SELECT 1 FROM completed_handoffs h WHERE h.case_id=r.case_id) "
                if handoff_only
                else ""
            )
            + "ORDER BY o.id LIMIT 1"
        ).fetchone()
        if not row:
            return progressed
        prior = db.execute(
            "SELECT id FROM max_delivery_permits WHERE outbox_id=?", (row["id"],)
        ).fetchone()
    # The existing permit and outbox transaction enforce one send even on restart.
    permit = (
        prior[0]
        if prior
        else authorize_delivery(
            store,
            Actor("public-worker", "admin"),
            row["id"],
            expires=min(store.now() + 180, policy.evidence_expires),
            public_beta=True,
        )
    )
    return (
        delivery.run_once(
            store, transport_for_recipient(row["recipient"]), permit_id=permit
        )
        or progressed
    )
