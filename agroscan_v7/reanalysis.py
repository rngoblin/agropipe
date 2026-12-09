"""Re-evaluate an intake revision from recorded outputs, without transport."""

import argparse
import json
from pathlib import Path

from . import access, quality
from .contracts import observations, reasoning_v2
from .lifecycle import Actor, audit
from .pipeline import normalize
from .provider import strict_json
from .store import Conflict, Store, canonical


def migrate(db):
    columns = {row["name"] for row in db.execute("PRAGMA table_info(analysis_retries)")}
    legacy = bool(columns and "cycle" not in columns)
    if legacy:
        db.execute("ALTER TABLE analysis_retries RENAME TO analysis_retries_v6")
    db.execute(
        "CREATE TABLE IF NOT EXISTS analysis_retries("
        "case_id TEXT NOT NULL, cycle INTEGER NOT NULL CHECK(cycle>0), revision INTEGER NOT NULL,"
        "created REAL NOT NULL, PRIMARY KEY(case_id,cycle), UNIQUE(case_id,revision),"
        "FOREIGN KEY(case_id,revision) REFERENCES intake_revisions(case_id,revision))"
    )
    if legacy:
        db.execute("INSERT INTO analysis_retries SELECT case_id,1,revision,created FROM analysis_retries_v6")
        db.execute("DROP TABLE analysis_retries_v6")
    db.execute(
        "CREATE TABLE IF NOT EXISTS intake_reanalyses("
        "case_id TEXT NOT NULL, revision INTEGER NOT NULL, payload_sha256 TEXT NOT NULL,"
        "evidence_sha256 TEXT NOT NULL, result TEXT NOT NULL, created REAL NOT NULL,"
        "PRIMARY KEY(case_id,revision), UNIQUE(case_id,payload_sha256),"
        "FOREIGN KEY(case_id,revision) REFERENCES intake_revisions(case_id,revision))"
    )
    for action in ("UPDATE", "DELETE"):
        db.execute(
            f"CREATE TRIGGER IF NOT EXISTS reanalysis_no_{action.lower()} BEFORE {action} "
            "ON intake_reanalyses BEGIN SELECT RAISE(ABORT,'immutable'); END"
        )
        db.execute(
            f"CREATE TRIGGER IF NOT EXISTS analysis_retry_no_{action.lower()} BEFORE {action} "
            "ON analysis_retries BEGIN SELECT RAISE(ABORT,'immutable'); END"
        )


def schedule(store, case, config):
    """Advance the existing case once per new evidence revision."""
    from . import budget, clarifications, intake
    from .commercial import _inference_authorized, binding_for

    with store.db(write=True) as db:
        binding = binding_for(db, case)
        if (not binding or not binding["charged"] or binding["error"]
                or not _inference_authorized(store, db, config.digest, case=case)):
            return False
        access.require_active(db, binding["identity"])
        case_state = db.execute("SELECT state FROM cases WHERE id=?", (case,)).fetchone()[0]
        if case_state != "QUALITY_INPUT_RECEIVED":
            return False
        latest = db.execute(
            "SELECT revision,payload,state,issues FROM intake_revisions WHERE case_id=? "
            "ORDER BY revision DESC LIMIT 1", (case,),
        ).fetchone()
        baseline = intake.analysis_input(db, case)
        if (not latest or latest["state"] != "review_pending" or json.loads(latest["issues"])
                or not intake.new_evidence(baseline, json.loads(latest["payload"]))):
            return False
        try:
            budget.round_capacity(db, budget.policy_for(db), config, case, 2, store.now())
        except budget.FinancialHold as exc:
            if str(exc) not in ("case_call_limit", "budget_exhausted", "external_budget_exhausted"):
                return False
            intake.pause(store, db, case, "financial_limit")
            clarifications.prepare(store, db, case)
            return True
        cycle = db.execute("SELECT coalesce(max(cycle),0)+1 FROM jobs WHERE case_id=?",
                           (case,)).fetchone()[0]
        if not db.execute("INSERT OR IGNORE INTO analysis_retries VALUES(?,?,?,?)",
                          (case, cycle, latest["revision"], store.now())).rowcount:
            return False
        store._job(db, case, "NORMALIZING", cycle=cycle)
        db.execute("UPDATE cases SET state='RECEIVED',updated=? WHERE id=?", (store.now(), case))
        store._audit(db, case, "REANALYSIS_SCHEDULED", str(latest["revision"]))
        return True


def evaluate_recording(store, actor, case, recording):
    """Keep replay evidence separate from production checkpoints and release."""
    actor.require("admin")
    if (
        set(recording) != {"schema", "revision", "payload_sha256", "observations", "assessment"}
        or recording["schema"] != "agro.v7.reanalysis-recording/v1"
        or type(recording["revision"]) is not int
    ):
        raise ValueError("invalid_extension_recording")
    evidence = quality.digest(recording)
    with store.db(write=True) as db:
        row = db.execute(
            "SELECT r.*,a.identity,c.state AS case_state FROM intake_revisions r "
            "JOIN cases c ON c.id=r.case_id JOIN admissions a ON a.case_id=r.case_id "
            "WHERE r.case_id=? ORDER BY r.revision DESC LIMIT 1", (case,)
        ).fetchone()
        if (
            not row or row["case_state"] != "QUALITY_INPUT_RECEIVED"
            or row["state"] != "review_pending" or row["revision"] != recording["revision"]
        ):
            raise Conflict("reanalysis_revision_unavailable")
        access.require_active(db, row["identity"])
        payload = json.loads(row["payload"])
        payload_digest = quality.digest(payload)
        if payload_digest != recording["payload_sha256"]:
            raise Conflict("reanalysis_payload_mismatch")
        old = db.execute(
            "SELECT revision,evidence_sha256,result FROM intake_reanalyses "
            "WHERE case_id=? AND payload_sha256=?", (case, payload_digest)
        ).fetchone()
        if old:
            if old["revision"] != row["revision"] or old["evidence_sha256"] != evidence:
                raise Conflict("reanalysis_already_recorded")
            return json.loads(old["result"])
        normalized = normalize(payload)
        obs = observations(recording["observations"], photo_ids=[item["id"] for item in normalized["images"]])
        reason = reasoning_v2(recording["assessment"], accepted_observations=obs)
        gate = quality.evaluate(normalized, obs, reason)
        gate.pop("projection", None)
        result = {
            "kind": "offline_recording", "revision": row["revision"],
            "quality_gate": gate, "external_calls": 0, "release_eligible": False,
        }
        db.execute(
            "INSERT INTO intake_reanalyses VALUES(?,?,?,?,?,?)",
            (case, row["revision"], payload_digest, evidence, canonical(result), store.now())
        )
        audit(store, db, actor, "OFFLINE_REANALYSIS", f"{case}:{row['revision']}")
        return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--database", type=Path, required=True)
    parser.add_argument("--case", required=True)
    parser.add_argument("--actor", required=True)
    parser.add_argument("--recording", type=Path, required=True)
    args = parser.parse_args()
    try:
        path = args.recording
        if (
            not path.is_absolute() or path.is_symlink() or not path.is_file()
            or any(parent.is_symlink() for parent in path.parents)
            or path.parent.stat().st_mode & 0o077 or path.stat().st_mode & 0o077
            or path.stat().st_size > 1_000_000
        ):
            raise ValueError()
        result = evaluate_recording(
            Store(args.database), Actor(args.actor, "admin"), args.case, strict_json(path.read_bytes())
        )
    except (OSError, ValueError, KeyError, TypeError):
        parser.exit(2, "Reanalysis refused. Check the private recording and exact intake revision.\n")
    print(canonical(result))


if __name__ == "__main__":
    main()
