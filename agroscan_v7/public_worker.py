"""Existing pipeline/report/outbox orchestration, disabled by service cutover gate."""

from . import delivery, report
from .budget import policy_for, _public_gate
from .lifecycle import Actor
from .max_pilot import authorize_delivery


def run_once(store, pipeline, transport_for_recipient):
    store.recover()
    delivery.recover(store)
    progressed = pipeline.run_once()
    progressed = report.run_once(store) or progressed
    with store.db() as db:
        if db.execute("SELECT delivery_hold FROM controls").fetchone()[0]:
            return progressed
        policy = policy_for(db)
        if policy.scope != "public_beta":
            return progressed
        _public_gate(store, db, policy)
        row = db.execute(
            "SELECT o.id,o.recipient FROM outbox o JOIN decisions d ON d.report_id=o.report_id WHERE o.state='READY' AND d.action='APPROVE' ORDER BY o.id LIMIT 1"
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
