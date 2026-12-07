"""Transactional cases, fenced jobs and immutable attempts on dedicated storage."""

from contextlib import contextmanager
import hashlib
import json
import math
import os
from pathlib import Path
import secrets
import sqlite3
import time
import uuid

APP_ID = 0x41475237
SCHEMA_VERSION = 7
STAGES = ("NORMALIZING", "OBSERVING", "REASONING", "VALIDATING", "RENDERING")
EXTERNAL = frozenset(("OBSERVING", "REASONING"))


class Conflict(ValueError):
    """Safe category only: never include case payload or provider error text."""


def canonical(value):
    return json.dumps(
        value,
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=False,
        allow_nan=False,
    )


def positive(value):
    if type(value) not in (int, float) or not math.isfinite(value) or value <= 0:
        raise ValueError("positive_finite_value_required")
    return value


class Store:
    def __init__(self, path, *, now=time.time):
        self.path = Path(path)
        self.now = now
        if not self.path.is_absolute() or self.path.is_symlink():
            raise ValueError("absolute_dedicated_path_required")
        if any(p.is_symlink() for p in self.path.parents):
            raise ValueError("symlink_parent_forbidden")
        if not self.path.parent.is_dir() or self.path.parent.stat().st_mode & 0o077:
            raise ValueError("private_parent_required")

    @classmethod
    def create(cls, path, *, now=time.time):
        store = cls(path, now=now)
        fd = os.open(store.path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
        os.close(fd)
        # Incomplete initialization remains a refusal, never silently reinitialized.
        db = sqlite3.connect(store.path)
        try:
            db.execute("PRAGMA journal_mode=WAL")
            db.execute("PRAGMA synchronous=FULL")
            db.executescript("""BEGIN IMMEDIATE;
                CREATE TABLE cases(id TEXT PRIMARY KEY, event_key TEXT UNIQUE NOT NULL,
                  payload_hash TEXT NOT NULL, payload TEXT NOT NULL, state TEXT NOT NULL,
                  created REAL NOT NULL, updated REAL NOT NULL);
                CREATE TABLE jobs(id TEXT PRIMARY KEY, case_id TEXT NOT NULL REFERENCES cases(id),
                  stage TEXT NOT NULL, state TEXT NOT NULL, available REAL NOT NULL,
                  lease TEXT, deadline REAL, attempts INTEGER NOT NULL DEFAULT 0,
                  max_attempts INTEGER NOT NULL CHECK(max_attempts BETWEEN 1 AND 10),
                  UNIQUE(case_id,stage));
                CREATE TABLE attempts(id TEXT PRIMARY KEY, job_id TEXT NOT NULL REFERENCES jobs(id),
                  number INTEGER NOT NULL, lease TEXT NOT NULL UNIQUE, started REAL NOT NULL,
                  UNIQUE(job_id,number));
                CREATE TABLE outcomes(attempt_id TEXT PRIMARY KEY REFERENCES attempts(id),
                  status TEXT NOT NULL, result TEXT, finished REAL NOT NULL);
                CREATE TABLE audit(seq INTEGER PRIMARY KEY, case_id TEXT NOT NULL REFERENCES cases(id),
                  event TEXT NOT NULL, reference TEXT NOT NULL, occurred REAL NOT NULL);
                CREATE INDEX claimable_jobs ON jobs(state,available);
                CREATE TRIGGER attempts_no_update BEFORE UPDATE ON attempts BEGIN SELECT RAISE(ABORT,'immutable'); END;
                CREATE TRIGGER attempts_no_delete BEFORE DELETE ON attempts BEGIN SELECT RAISE(ABORT,'immutable'); END;
                CREATE TRIGGER outcomes_no_update BEFORE UPDATE ON outcomes BEGIN SELECT RAISE(ABORT,'immutable'); END;
                CREATE TRIGGER outcomes_no_delete BEFORE DELETE ON outcomes BEGIN SELECT RAISE(ABORT,'immutable'); END;
                CREATE TRIGGER audit_no_update BEFORE UPDATE ON audit BEGIN SELECT RAISE(ABORT,'immutable'); END;
                CREATE TRIGGER audit_no_delete BEFORE DELETE ON audit BEGIN SELECT RAISE(ABORT,'immutable'); END;
                PRAGMA application_id=1095193143;
                PRAGMA user_version=1;
                COMMIT;""")
        finally:
            db.close()
        store.migrate()
        return store

    @contextmanager
    def db(self, *, write=False, _migration=False):
        if (
            any(p.is_symlink() for p in self.path.parents)
            or not self.path.is_file()
            or self.path.is_symlink()
            or self.path.stat().st_mode & 0o077
        ):
            raise Conflict("private_database_required")
        db = sqlite3.connect(self.path.as_uri() + "?mode=rw", uri=True, timeout=5)
        db.row_factory = sqlite3.Row
        try:
            db.execute("PRAGMA foreign_keys=" + ("OFF" if _migration else "ON"))
            db.execute("PRAGMA synchronous=FULL")
            if write:
                db.execute("BEGIN IMMEDIATE")
            if db.execute("PRAGMA application_id").fetchone()[
                0
            ] != APP_ID or db.execute("PRAGMA user_version").fetchone()[0] not in (
                1,
                2,
                3,
                4,
                5,
                6,
                SCHEMA_VERSION,
            ):
                raise Conflict("unsupported_database")
            yield db
            if write:
                db.commit()
        finally:
            db.close()

    def _audit(self, db, case, event, reference):
        db.execute(
            "INSERT INTO audit(case_id,event,reference,occurred) VALUES(?,?,?,?)",
            (case, event, reference, self.now()),
        )

    def _job(self, db, case, stage, max_attempts=3, *, cycle=0):
        ident = uuid.uuid4().hex
        db.execute(
            "INSERT INTO jobs(id,case_id,stage,state,available,max_attempts,cycle) VALUES(?,?,?,?,?,?,?)",
            (ident, case, stage, "READY", self.now(), max_attempts, cycle),
        )
        if db.execute("PRAGMA user_version").fetchone()[0] >= 2:
            db.execute("UPDATE jobs SET tracked_dispatch=1 WHERE id=?", (ident,))
        return ident

    def accept(self, *, source, message_id, payload):
        if (
            not isinstance(source, str)
            or not source
            or len(source) > 80
            or not isinstance(message_id, str)
            or not message_id
            or len(message_id) > 256
            or not isinstance(payload, dict)
        ):
            raise ValueError("invalid_event")
        raw = canonical(payload)
        if len(raw.encode()) > 12_000_000:
            raise ValueError("event_too_large")
        key = hashlib.sha256(canonical([source, message_id]).encode()).hexdigest()
        digest = hashlib.sha256(raw.encode()).hexdigest()
        with self.db(write=True) as db:
            return self._accept(db, key, digest, raw)

    def _accept(self, db, key, digest, raw):
        old = db.execute(
            "SELECT id,payload_hash FROM cases WHERE event_key=?", (key,)
        ).fetchone()
        if old:
            if old["payload_hash"] != digest:
                raise Conflict("event_content_conflict")
            return old["id"]
        ident = uuid.uuid4().hex
        db.execute(
            "INSERT INTO cases VALUES(?,?,?,?,?,?,?)",
            (ident, key, digest, raw, "RECEIVED", self.now(), self.now()),
        )
        self._job(db, ident, STAGES[0])
        self._audit(db, ident, "RECEIVED", key)
        return ident

    def claim(self, *, lease_seconds=60, stages=STAGES, case_id=None, commercial=False):
        from .commercial import case_filter

        positive(lease_seconds)
        if not stages or not set(stages) <= set(STAGES):
            raise ValueError("invalid_stages")
        with self.db(write=True) as db:
            marks = ",".join("?" for _ in stages)
            job = db.execute(
                "SELECT * FROM jobs WHERE state='READY' AND available<=? "
                f"AND stage IN ({marks}) AND (? IS NULL OR case_id=?)"
                + case_filter(db, "jobs.case_id", commercial)
                + " ORDER BY available,id LIMIT 1",
                (self.now(), *stages, case_id, case_id),
            ).fetchone()
            if job is None:
                return None
            if job["attempts"] >= job["max_attempts"]:
                raise Conflict("attempt_limit_invariant")
            case_state = db.execute(
                "SELECT state FROM cases WHERE id=?", (job["case_id"],)
            ).fetchone()[0]
            expected = "RECEIVED" if job["stage"] == "NORMALIZING" else job["stage"]
            if case_state not in (expected, "RETRY_WAIT"):
                raise Conflict("case_transition_conflict")
            lease, attempt = secrets.token_hex(24), uuid.uuid4().hex
            number = job["attempts"] + 1
            db.execute(
                "UPDATE jobs SET state='RUNNING',lease=?,deadline=?,attempts=? WHERE id=?",
                (lease, self.now() + lease_seconds, number, job["id"]),
            )
            db.execute(
                "INSERT INTO attempts VALUES(?,?,?,?,?)",
                (attempt, job["id"], number, lease, self.now()),
            )
            db.execute(
                "UPDATE cases SET state=?,updated=? WHERE id=?",
                (job["stage"], self.now(), job["case_id"]),
            )
            self._audit(db, job["case_id"], "CLAIMED", attempt)
            return dict(job, lease=lease, attempt_id=attempt, attempts=number)

    def _leased(self, db, lease):
        job = db.execute(
            "SELECT * FROM jobs WHERE lease=? AND state='RUNNING'", (lease,)
        ).fetchone()
        if job is None or job["deadline"] <= self.now():
            raise Conflict("stale_lease")
        state = db.execute(
            "SELECT state FROM cases WHERE id=?", (job["case_id"],)
        ).fetchone()[0]
        if state != job["stage"]:
            raise Conflict("case_transition_conflict")
        return job

    def _outcome(self, db, job, status, result=None):
        attempt = db.execute(
            "SELECT id FROM attempts WHERE lease=?", (job["lease"],)
        ).fetchone()[0]
        db.execute(
            "INSERT INTO outcomes VALUES(?,?,?,?)",
            (attempt, status, result, self.now()),
        )
        self._audit(db, job["case_id"], status, attempt)

    def complete(self, lease, result, *, quality_state=None):
        if (
            not isinstance(result, dict)
            or not isinstance(result.get("schema"), str)
            or not result["schema"]
        ):
            raise ValueError("versioned_result_required")
        raw = canonical(result)
        if len(raw.encode()) > 12_000_000:
            raise ValueError("result_too_large")
        with self.db(write=True) as db:
            job = self._leased(db, lease)
            if job["stage"] in EXTERNAL or job["stage"] == "RENDERING":
                raise Conflict("inference_requires_atomic_settlement")
            if quality_state is not None and (
                job["stage"] != "VALIDATING"
                or quality_state not in ("QUALITY_CLARIFY", "QUALITY_HOLD")
                or quality_state != "QUALITY_" + result.get("quality_gate", {}).get("status", "")
            ):
                raise Conflict("invalid_quality_transition")
            self._complete(db, job, raw, quality_state=quality_state)

    def defer_reasoning_for_crop(self, lease):
        """Record a local clarification checkpoint, without a provider reservation."""
        with self.db(write=True) as db:
            job = self._leased(db, lease)
            case, cycle = job["case_id"], job["cycle"]
            if job["stage"] != "REASONING" or db.execute(
                "SELECT 1 FROM provider_calls WHERE job_id=?", (job["id"],)
            ).fetchone():
                raise Conflict("reasoning_already_started")
            normalized = self._checkpoint(db, case, "NORMALIZING", cycle)
            observed = self._checkpoint(db, case, "OBSERVING", cycle)
            if not normalized or not observed or (
                normalized["crop"] != "UNKNOWN" and normalized["crop"] == observed["data"]["crop"]
            ):
                raise Conflict("crop_clarification_not_required")
            result = {
                "schema": "agro.v7.deferred-reasoning/v1",
                "observation_attempt": observed["provenance"]["attempt_id"],
            }
            self._complete(db, job, canonical(result))

    def _complete(self, db, job, raw, *, quality_state=None):
        self._outcome(db, job, "SUCCEEDED", raw)
        db.execute(
            "UPDATE jobs SET state='DONE',lease=NULL,deadline=NULL WHERE id=?",
            (job["id"],),
        )
        index = STAGES.index(job["stage"]) + 1
        state = quality_state or (STAGES[index] if index < len(STAGES) else "AWAITING_APPROVAL")
        if quality_state is None and index < len(STAGES):
            self._job(db, job["case_id"], state, cycle=job["cycle"])
        db.execute(
            "UPDATE cases SET state=?,updated=? WHERE id=?",
            (state, self.now(), job["case_id"]),
        )
        if state == "QUALITY_CLARIFY":
            from .clarifications import prepare
            from .intake import analysis_input, pause

            if (analysis_input(db, job["case_id"]) or {}).get("finalize"):
                pause(self, db, job["case_id"], "materials_exhausted")
            prepare(self, db, job["case_id"])

    def _stop(self, db, job, *, uncertain):
        from .budget import expire_call

        dispatch_uncertain = expire_call(self, db, job)
        uncertain = uncertain and dispatch_uncertain
        self._outcome(db, job, "UNKNOWN" if uncertain else "INTERRUPTED")
        state = (
            "UNKNOWN"
            if uncertain
            else ("FAILED" if job["attempts"] >= job["max_attempts"] else "READY")
        )
        db.execute(
            "UPDATE jobs SET state=?,available=?,lease=NULL,deadline=NULL WHERE id=?",
            (state, self.now() + min(60, 2 ** job["attempts"]), job["id"]),
        )
        case_state = {
            "UNKNOWN": "UNKNOWN_PROVIDER_OUTCOME",
            "FAILED": "FAILED",
            "READY": "RETRY_WAIT",
        }[state]
        db.execute(
            "UPDATE cases SET state=?,updated=? WHERE id=?",
            (case_state, self.now(), job["case_id"]),
        )

    def fail(self, lease):
        """Recover unstarted work; dispatched or legacy-uncertain calls require review."""
        with self.db(write=True) as db:
            job = self._leased(db, lease)
            self._stop(db, job, uncertain=job["stage"] in EXTERNAL)

    def defer_validation_billing(self, lease):
        """Recheck delayed billing locally without creating a provider job."""
        with self.db(write=True) as db:
            job = self._leased(db, lease)
            if job["stage"] != "VALIDATING":
                raise Conflict("validation_stage_required")
            if job["attempts"] >= job["max_attempts"]:
                self._block(db, job, "financial_hold")
                return
            self._outcome(db, job, "BILLING_PENDING")
            db.execute("UPDATE jobs SET state='READY',available=?,lease=NULL,deadline=NULL WHERE id=?",
                       (self.now() + 10 * job["attempts"], job["id"]))

    def recover(self):
        with self.db(write=True) as db:
            jobs = db.execute(
                "SELECT * FROM jobs WHERE state='RUNNING' AND deadline<=?",
                (self.now(),),
            ).fetchall()
            for job in jobs:
                self._stop(db, job, uncertain=job["stage"] in EXTERNAL)
            return len(jobs)

    def inspect(self, case):
        with self.db() as db:
            row = db.execute(
                "SELECT id,state,created,updated FROM cases WHERE id=?", (case,)
            ).fetchone()
            if row is None:
                raise Conflict("case_missing")
            return dict(
                row,
                jobs=[
                    dict(r)
                    for r in db.execute(
                        "SELECT id,stage,state,attempts,cycle FROM jobs WHERE case_id=? ORDER BY rowid",
                        (case,),
                    )
                ],
                history=[
                    dict(r)
                    for r in db.execute(
                        "SELECT event,reference,occurred FROM audit WHERE case_id=? ORDER BY seq",
                        (case,),
                    )
                ],
            )

    def checkpoint(self, case, stage, *, cycle=None):
        with self.db() as db:
            return self._checkpoint(db, case, stage, cycle)

    @staticmethod
    def _checkpoint(db, case, stage, cycle):
        row = db.execute(
            "SELECT o.result FROM outcomes o JOIN attempts a ON a.id=o.attempt_id "
            "JOIN jobs j ON j.id=a.job_id WHERE j.case_id=? AND j.stage=? "
            "AND j.cycle=coalesce(?,(SELECT max(cycle) FROM jobs WHERE case_id=?)) "
            "AND o.status='SUCCEEDED' ORDER BY a.number DESC LIMIT 1",
            (case, stage, cycle, case),
        ).fetchone()
        if row:
            return json.loads(row[0])
        from .technical_recovery import source_cycle

        source = source_cycle(db, case, stage, cycle)
        return Store._checkpoint(db, case, stage, source) if source is not None else None

    def backup(self, destination):
        target = Store(destination, now=self.now)
        fd = os.open(target.path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
        os.close(fd)
        with self.db() as source:
            dest = sqlite3.connect(target.path)
            try:
                source.backup(dest)
            finally:
                dest.close()
        with target.db() as db:
            if (
                db.execute("PRAGMA integrity_check").fetchone()[0] != "ok"
                or db.execute("PRAGMA foreign_key_check").fetchall()
            ):
                raise Conflict("backup_integrity_failed")
        return target

    def migrate(self):
        """Explicit transactional migration; never opens a foreign database."""
        from .budget import SCHEMA
        from .intake import migrate as migrate_intake
        from .clarifications import migrate as migrate_clarifications
        from .reanalysis import migrate as migrate_reanalysis
        from .commercial import migrate as migrate_commercial

        with self.db(write=True, _migration=True) as db:
            version = db.execute("PRAGMA user_version").fetchone()[0]
            if version == 1:
                for statement in SCHEMA:
                    db.execute(statement)
                db.execute("PRAGMA user_version=2")
            if version < 3:
                from .lifecycle import SCHEMA as lifecycle_schema

                for statement in lifecycle_schema:
                    db.execute(statement)
                db.execute("PRAGMA user_version=3")
            if version < 4:
                from .budget import SCHEMA_V4

                for statement in SCHEMA_V4:
                    db.execute(statement)
                db.execute("PRAGMA user_version=4")
            if version < 5:
                # Preserve all historical permits and uses while allowing a new ID
                # for an expired, unused permit. No data or dispatch history is reset.
                from .max_pilot import create_permit_table

                if db.execute(
                    "SELECT 1 FROM sqlite_master WHERE type='table' AND name='max_delivery_permits'"
                ).fetchone():
                    db.execute("ALTER TABLE max_delivery_permits RENAME TO previous_permits")
                    create_permit_table(db)
                    db.execute("INSERT INTO max_delivery_permits SELECT * FROM previous_permits")
                    db.execute("DROP TABLE previous_permits")
                    create_permit_table(db)
                db.execute("PRAGMA user_version=5")
            if version < 7:
                # The v6 constraint allowed only cycles 0 and 1. Carry forward
                # job IDs, leases, attempts and dispatches without reopening any.
                columns = ("id,case_id,stage,state,available,lease,deadline,attempts,"
                           "max_attempts,tracked_dispatch")
                had_cycle = any(r["name"] == "cycle" for r in db.execute("PRAGMA table_info(jobs)"))
                db.execute("""CREATE TABLE jobs_v7(
                    id TEXT PRIMARY KEY, case_id TEXT NOT NULL REFERENCES cases(id),
                    stage TEXT NOT NULL, state TEXT NOT NULL, available REAL NOT NULL,
                    lease TEXT, deadline REAL, attempts INTEGER NOT NULL DEFAULT 0,
                    max_attempts INTEGER NOT NULL CHECK(max_attempts BETWEEN 1 AND 10),
                    tracked_dispatch INTEGER NOT NULL DEFAULT 0,
                    cycle INTEGER NOT NULL DEFAULT 0 CHECK(cycle>=0),
                    UNIQUE(case_id,stage,cycle))""")
                if had_cycle:
                    columns += ",cycle"
                db.execute(f"INSERT INTO jobs_v7({columns}) SELECT {columns} FROM jobs")
                db.execute("DROP TABLE jobs")
                db.execute("ALTER TABLE jobs_v7 RENAME TO jobs")
                db.execute("CREATE INDEX claimable_jobs ON jobs(state,available)")
            migrate_intake(db)
            migrate_clarifications(db)
            migrate_reanalysis(db)
            migrate_commercial(db)
            if db.execute("PRAGMA foreign_key_check").fetchone():
                raise Conflict("migration_foreign_key_check_failed")
            db.execute(f"PRAGMA user_version={SCHEMA_VERSION}")

    def payload(self, case, *, cycle=0):
        with self.db() as db:
            row = db.execute(
                "SELECT r.payload FROM analysis_retries a JOIN intake_revisions r "
                "ON r.case_id=a.case_id AND r.revision=a.revision WHERE a.case_id=? AND a.cycle=?",
                (case,cycle),
            ).fetchone() if cycle > 0 else db.execute(
                "SELECT coalesce((SELECT payload FROM intake_revisions "
                "WHERE case_id=c.id AND state='accepted' ORDER BY revision DESC LIMIT 1),c.payload) "
                "FROM cases c WHERE c.id=?", (case,)
            ).fetchone()
            if row is None:
                raise Conflict("case_missing")
            return json.loads(row[0])

    def block(self, lease, category, result=None):
        # Caller supplies a fixed internal category, not provider exception text.
        with self.db(write=True) as db:
            job = self._leased(db, lease)
            self._block(db, job, category, result)

    def _block(self, db, job, category, result=None):
        self._outcome(db, job, category, canonical(result) if result else None)
        db.execute(
            "UPDATE jobs SET state='FAILED',lease=NULL,deadline=NULL WHERE id=?",
            (job["id"],),
        )
        db.execute(
            "UPDATE cases SET state='BLOCKED',updated=? WHERE id=?",
            (self.now(), job["case_id"]),
        )
        if category in ("invalid_evidence", "output_limit"):
            from .technical_recovery import retry_failed

            if retry_failed(db, job["case_id"]):
                from .clarifications import prepare

                prepare(self, db, job["case_id"])
