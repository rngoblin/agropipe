"""Local operator gate. No provider dispatch, MAX send or financial renewal."""

import argparse
import json
from pathlib import Path
from . import budget, completed_handoff as handoff
from .lifecycle import Actor, set_hold, audit
from .store import Store, Conflict


def main():
    p = argparse.ArgumentParser()
    p.add_argument("action", choices=("status", "prepare", "activate", "rollback"))
    p.add_argument("--db", required=True)
    p.add_argument("--root")
    p.add_argument("--ingress-db")
    p.add_argument("--guard-manifest")
    p.add_argument("--owner-approved", action="store_true")
    args = p.parse_args()
    s = Store(Path(args.db))
    actor = Actor("owner-handoff-command", "admin")
    if args.action == "prepare":
        if not args.root or not args.ingress_db:
            raise Conflict("source_paths_required")
        handoff.prepare(s, Path(args.root), Path(args.ingress_db))
    elif args.action == "activate":
        if not args.owner_approved:
            raise Conflict("separate_owner_approval_required")
        if not handoff.guard_ready(args.guard_manifest or ""):
            raise Conflict("legacy_guard_not_active")
        handoff.activate(s, guard_verified=True)
        # No expiry extension and no opening-balance reset. Each request is still
        # checked by reserve/dispatch; activation itself does not invoke a model.
        set_hold(s, actor, "inference", False)
        set_hold(s, actor, "delivery", False)
        with s.db(write=True) as db:
            audit(
                s, db, actor, "COMPLETED_HANDOFF_ACTIVATED", "v66-committed-assemblies"
            )
    elif args.action == "rollback":
        handoff.stop(s)
        with s.db(write=True) as db:
            audit(
                s, db, actor, "COMPLETED_HANDOFF_STOPPED", "ownership-and-data-retained"
            )
    with s.db() as db:
        row = db.execute(
            "SELECT 1 FROM sqlite_master WHERE name='completed_handoff_config'"
        ).fetchone()
        config = (
            db.execute("SELECT enabled,root FROM completed_handoff_config").fetchone()
            if row
            else None
        )
        controls = dict(
            db.execute("SELECT inference_hold,delivery_hold FROM controls").fetchone()
        )
        count = (
            db.execute("SELECT count(*) FROM completed_handoffs").fetchone()[0]
            if row
            else 0
        )
    print(
        json.dumps(
            {
                "handoff": dict(config) if config else None,
                "accepted": count,
                "controls": controls,
                "financial": budget.summary(s),
                "inference_calls": 0,
                "message_sends": 0,
            }
        )
    )


if __name__ == "__main__":
    main()
