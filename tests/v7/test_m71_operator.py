import hashlib
import json
import os
import select
import signal
import subprocess
import sys
import unittest
from unittest.mock import patch
import test_m6 as m6
from agroscan_v7.canary_operator import status, detach
from agroscan_v7 import budget


class OperatorTests(unittest.TestCase):
    setUp = m6.M6Tests.setUp
    respond = m6.M6Tests.respond

    def test_observing_only_policy_blocks_reasoning(self):
        m6.M6Tests.authorize(self, observing_only=True)
        self.pipe.run_once()
        self.pipe.run_once()
        self.pipe.run_once()
        self.assertEqual(len(self.calls), 1)
        self.assertIsNotNone(self.store.checkpoint(self.case, "OBSERVING"))
        self.assertIsNone(self.store.checkpoint(self.case, "REASONING"))
        self.assertEqual(budget.summary(self.store)["calls"], 1)

    def test_status_is_read_only(self):
        before = hashlib.sha256(self.store.path.read_bytes()).hexdigest()
        value = status(self.store.path)
        self.assertTrue(value["read_only"])
        self.assertTrue(value["delivery_hold"])
        self.assertIsNone(value["last_recorded_provider_event"])
        self.assertEqual(
            before, hashlib.sha256(self.store.path.read_bytes()).hexdigest()
        )

    def test_detach_has_no_terminal_or_restart_and_exclusive_marker(self):
        with (
            patch.dict(os.environ, {"AGROSCAN_V7_QWEN_API_KEY": "synthetic"}),
            patch("agroscan_v7.canary_operator.subprocess.Popen") as popen,
        ):
            popen.return_value.pid = 123
            detach(self.store.path, self.root / "authority.json", "a" * 64)
            args, kw = popen.call_args
            self.assertTrue(kw["start_new_session"])
            self.assertEqual(kw["stdin"], subprocess.DEVNULL)
            self.assertNotIn("synthetic", repr(args))
            with self.assertRaises(FileExistsError):
                detach(self.store.path, self.root / "authority.json", "a" * 64)
            self.assertEqual(popen.call_count, 1)
        self.assertEqual(
            (self.root / "detached-output.log").stat().st_mode & 0o777, 0o600
        )

    def test_real_signals_while_mock_transport_waits_for_headers(self):
        script = r"""
import sys,os,json,time
sys.path.insert(0,'tests/v7')
import test_m6 as m
import httpx
from agroscan_v7 import budget
from agroscan_v7.canary_operator import termination_signals
x=m.M6Tests(); x.setUp(); x.authorize(); x.pipe.run_once()
def wait_headers(request):
    print('WAIT_HEADERS',flush=True)
    # A finite wait avoids losing the wake-up between printing and entering pause().
    deadline = time.monotonic() + 30
    while time.monotonic() < deadline:
        time.sleep(0.05)
    raise AssertionError('signal should interrupt')
x.provider._transport=httpx.MockTransport(wait_headers)
with termination_signals():
    x.pipe.run_once()
print(json.dumps({'state':x.store.inspect(x.case)['state'],'unknown':budget.summary(x.store)['unknown_micro'],'again':x.pipe.run_once(),'calls':budget.summary(x.store)['calls'],'detached':os.getsid(0)==os.getpid()}),flush=True)
x.doCleanups()
"""
        for sig in (signal.SIGINT, signal.SIGTERM):
            with self.subTest(sig=sig):
                child = subprocess.Popen(
                    [sys.executable, "-c", script],
                    stdin=subprocess.DEVNULL,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.PIPE,
                    text=True,
                    start_new_session=True,
                )
                try:
                    ready, _, _ = select.select([child.stdout], [], [], 45)
                    self.assertTrue(ready, "child did not enter the mock transport in 45 seconds")
                    self.assertEqual(child.stdout.readline().strip(), "WAIT_HEADERS")
                    child.send_signal(sig)
                    out, err = child.communicate(timeout=45)
                    self.assertEqual(child.returncode, 0, err)
                    value = json.loads(out)
                    self.assertEqual(value["state"], "UNKNOWN_PROVIDER_OUTCOME")
                    self.assertGreater(value["unknown"], 0)
                    self.assertFalse(value["again"])
                    self.assertEqual(value["calls"], 1)
                    self.assertTrue(value["detached"])
                finally:
                    if child.poll() is None:
                        child.kill()
                        child.communicate()
