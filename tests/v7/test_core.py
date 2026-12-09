"""Hermetic core tests; stdlib only, no legacy fixtures/config or external I/O."""

from concurrent.futures import ThreadPoolExecutor
import json
from pathlib import Path
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from agroscan_v7.store import Store, Conflict
from agroscan_v7.worker import run_once


class CoreTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name).resolve()
        self.clock = [1000.0]
        self.store = Store.create(self.root / "v7.sqlite", now=lambda: self.clock[0])

    def tearDown(self):
        self.temp.cleanup()

    def accept(self, message="one"):
        return self.store.accept(
            source="fixture", message_id=message, payload={"photos": [], "text": "тест"}
        )

    def test_replay_conflict_and_source_scope(self):
        case = self.accept()
        self.assertEqual(case, self.accept())
        with self.assertRaises(Conflict):
            self.store.accept(
                source="fixture", message_id="one", payload={"text": "different"}
            )
        self.assertNotEqual(
            case, self.store.accept(source="another-bot", message_id="one", payload={})
        )
        self.assertEqual(len(self.store.inspect(case)["jobs"]), 1)

    def test_concurrent_ingress_and_claim(self):
        with ThreadPoolExecutor(max_workers=8) as pool:
            cases = list(pool.map(lambda _: self.accept(), range(16)))
            claims = list(pool.map(lambda _: self.store.claim(), range(16)))
        self.assertEqual(len(set(cases)), 1)
        self.assertEqual(sum(c is not None for c in claims), 1)

    def test_atomic_rollback_of_ingress(self):
        with self.store.db(write=True) as db:
            db.execute(
                "CREATE TRIGGER reject_job BEFORE INSERT ON jobs BEGIN SELECT RAISE(ABORT,'test'); END"
            )
        with self.assertRaises(sqlite3.IntegrityError):
            self.accept()
        with self.store.db() as db:
            self.assertEqual(db.execute("SELECT count(*) FROM cases").fetchone()[0], 0)
            self.assertEqual(db.execute("SELECT count(*) FROM audit").fetchone()[0], 0)

    def test_checkpoint_restart_and_immutable_attempt(self):
        case = self.accept()
        job = self.store.claim()
        self.store.complete(
            job["lease"], {"schema": "fixture/v1", "observation": "test"}
        )
        restarted = Store(self.store.path, now=lambda: self.clock[0])
        self.assertEqual(
            restarted.checkpoint(case, "NORMALIZING")["observation"], "test"
        )
        self.assertEqual(restarted.inspect(case)["state"], "OBSERVING")
        with self.assertRaises(Conflict):
            restarted.complete(job["lease"], {"schema": "fixture/v1"})
        for table in ("attempts", "outcomes", "audit"):
            with self.assertRaises(sqlite3.IntegrityError):
                with restarted.db(write=True) as db:
                    db.execute("DELETE FROM " + table)

    def test_local_expiry_fencing_backoff_and_exhaustion(self):
        case = self.accept()
        original = self.store.claim(lease_seconds=1)
        for attempt in range(3):
            self.clock[0] += 2
            self.assertEqual(self.store.recover(), 1)
            if attempt == 0:
                with self.assertRaises(Conflict):
                    self.store.complete(original["lease"], {"schema": "fixture/v1"})
            if attempt < 2:
                self.assertIsNone(self.store.claim())
                self.clock[0] += 60
                self.assertIsNotNone(self.store.claim(lease_seconds=1))
        self.assertEqual(self.store.inspect(case)["state"], "FAILED")
        self.assertIsNone(self.store.claim())

    def test_unstarted_external_job_can_safely_retry(self):
        case = self.accept()
        job = self.store.claim()
        self.store.complete(job["lease"], {"schema": "fixture/v1"})
        self.store.claim(lease_seconds=1)
        self.clock[0] += 2
        self.store.recover()
        self.assertEqual(self.store.inspect(case)["state"], "RETRY_WAIT")
        self.clock[0] += 1000
        self.assertIsNotNone(self.store.claim())
        self.assertIsNotNone(self.store.checkpoint(case, "NORMALIZING"))

    def test_worker_exception_redacted_and_preserved(self):
        case = self.accept()

        def fail(*args):
            raise ValueError("SECRET-provider-body")

        with self.assertRaisesRegex(RuntimeError, "^stage_failed$"):
            run_once(self.store, {"NORMALIZING": fail})
        self.assertNotIn("SECRET", json.dumps(self.store.inspect(case)))
        self.assertEqual(self.store.inspect(case)["state"], "RETRY_WAIT")

    def test_invalid_result_never_advances(self):
        case = self.accept()
        job = self.store.claim()
        for value in ({}, [], {"schema": "v1", "value": float("nan")}):
            with self.assertRaises(ValueError):
                self.store.complete(job["lease"], value)
        self.assertIsNone(self.store.checkpoint(case, "NORMALIZING"))
        self.assertEqual(self.store.inspect(case)["state"], "NORMALIZING")

    def test_backup_restore_wal_and_unknown(self):
        case = self.accept()
        job = self.store.claim()
        self.store.complete(job["lease"], {"schema": "fixture/v1"})
        external = self.store.claim()
        self.store.fail(external["lease"])
        restored = self.store.backup(self.root / "backup.sqlite")
        self.assertEqual(restored.inspect(case), self.store.inspect(case))
        self.assertIsNone(restored.claim())
        with self.assertRaises(FileExistsError):
            self.store.backup(self.root / "backup.sqlite")
        self.assertEqual((self.root / "backup.sqlite").stat().st_mode & 0o777, 0o600)

    def test_reject_unrelated_future_schema_and_symlink(self):
        path = self.root / "foreign.sqlite"
        db = sqlite3.connect(path)
        db.execute("CREATE TABLE legacy(id)")
        db.close()
        path.chmod(0o600)
        with self.assertRaises(Conflict):
            with Store(path).db():
                pass
        with self.assertRaises(FileExistsError):
            Store.create(path)
        link = self.root / "link"
        link.symlink_to(self.store.path)
        with self.assertRaises(ValueError):
            Store(link)
        with self.store.db(write=True) as db:
            db.execute("PRAGMA user_version=99")
        with self.assertRaises(Conflict):
            self.store.claim()

    def test_subprocess_crash_recovery(self):
        case = self.accept()
        script = "from agroscan_v7.store import Store; import os,sys; Store(sys.argv[1],now=lambda:1000).claim(lease_seconds=1); os._exit(7)"
        result = subprocess.run(
            [sys.executable, "-c", script, str(self.store.path)], capture_output=True
        )
        self.assertEqual(result.returncode, 7)
        self.clock[0] += 2
        self.assertEqual(self.store.recover(), 1)
        self.assertEqual(self.store.inspect(case)["state"], "RETRY_WAIT")

    def test_generic_worker_cannot_bypass_inference_accounting(self):
        case = self.accept()
        run_once(self.store, {"NORMALIZING": lambda *_: {"schema": "fixture/v1"}})
        job = self.store.claim()
        with self.assertRaisesRegex(Conflict, "inference_requires_atomic_settlement"):
            self.store.complete(job["lease"], {"schema": "fixture/v1"})
        self.assertIsNone(self.store.checkpoint(case, "OBSERVING"))

    def test_lease_validation(self):
        self.accept()
        for value in (0, -1, True, float("nan"), float("inf")):
            with self.assertRaises(ValueError):
                self.store.claim(lease_seconds=value)


if __name__ == "__main__":
    unittest.main()
