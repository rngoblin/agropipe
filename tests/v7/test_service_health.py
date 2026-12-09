import tempfile
import threading
import time
import unittest
from pathlib import Path
from types import SimpleNamespace

from fastapi.testclient import TestClient

from agroscan_v7.service import create_app
from agroscan_v7.store import Store


class ServiceHealthTests(unittest.TestCase):
    def setUp(self):
        root = tempfile.TemporaryDirectory()
        self.addCleanup(root.cleanup)
        self.store = Store.create(Path(root.name).resolve() / "health.sqlite")

    def wait_for_state(self, client, state):
        deadline = time.monotonic() + 3
        while time.monotonic() < deadline:
            response = client.get("/health")
            if response.json()["worker"]["state"] == state:
                return response
            time.sleep(0.01)
        self.fail(f"worker did not enter {state}")

    def test_worker_stall_and_recovery(self):
        entered = threading.Event()
        resume = threading.Event()

        def working():
            entered.set()
            resume.wait(5)

        app = create_app(self.store, SimpleNamespace(work_once=working),
                         enabled=True, worker_interval=0.01, worker_timeout=0.15)
        with TestClient(app) as client:
            try:
                self.assertTrue(entered.wait(2))
                self.assertEqual(self.wait_for_state(client, "stalled").status_code, 503)
                self.assertEqual(client.get("/livez").status_code, 200)
            finally:
                resume.set()
            self.assertEqual(self.wait_for_state(client, "running").status_code, 200)
        self.assertEqual(client.get("/health").json()["worker"]["state"], "stopped")
        self.assertEqual(client.get("/health").status_code, 503)

    def test_worker_errors_are_visible_without_exception_text(self):
        def failing():
            raise RuntimeError("private synthetic marker")

        app = create_app(self.store, SimpleNamespace(work_once=failing), enabled=True)
        with TestClient(app) as client:
            response = self.wait_for_state(client, "error")
            self.assertEqual(response.status_code, 503)
            self.assertGreater(response.json()["worker"]["errors"], 0)
            self.assertNotIn("private synthetic marker", response.text)

    def test_storage_unavailable_fails_readiness(self):
        with TestClient(create_app(self.store, None)) as client:
            self.store.path.chmod(0o644)
            self.assertEqual(client.get("/health").status_code, 503)
            self.assertEqual(client.get("/livez").status_code, 200)
