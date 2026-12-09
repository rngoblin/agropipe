"""Offline only: interruption, completion limits and persistence boundaries."""

import json
import unittest
from unittest.mock import patch
import httpx
import test_m6 as m6
from agroscan_v7 import budget
from agroscan_v7.fixtures import envelope, observation_fixture


class ObservingFailureTests(unittest.TestCase):
    setUp = m6.M6Tests.setUp
    respond = m6.M6Tests.respond
    authorize = m6.M6Tests.authorize

    def start_with(self, handler):
        self.authorize()
        self.provider._transport = httpx.MockTransport(handler)
        self.pipe.run_once()
        self.pipe.run_once()

    def value(self):
        v = envelope(observation_fixture())
        v["model"] = self.cfg.model
        v["usage"] = {
            "prompt_tokens": 6722,
            "completion_tokens": 1024,
            "total_tokens": 7746,
            "completion_tokens_details": {"reasoning_tokens": 100},
        }
        return v

    def metadata(self):
        with self.store.db() as db:
            return json.loads(
                db.execute("SELECT document FROM provider_metadata").fetchone()[0]
            )

    def test_length_persists_finish_usage_without_accepting_partial_json(self):
        v = self.value()
        v["choices"][0]["finish_reason"] = "length"
        v["choices"][0]["message"]["content"] = '{"schema":'
        self.start_with(lambda _: httpx.Response(200, json=v))
        m = self.metadata()
        self.assertEqual(m["finish_reason"], "length")
        self.assertEqual(m["category"], "output_limit")
        self.assertEqual(m["reasoning_tokens"], 100)
        self.assertEqual(budget.summary(self.store)["reported_micro"], 2938200)
        self.assertIsNone(self.store.checkpoint(self.case, "OBSERVING"))
        self.assertFalse(self.pipe.run_once())

    def test_missing_finish_preserves_usage_but_never_accepts_result(self):
        v = self.value()
        del v["choices"][0]["finish_reason"]
        self.start_with(lambda _: httpx.Response(200, json=v))
        self.assertEqual(self.metadata()["category"], "invalid_finish_reason")
        self.assertEqual(budget.summary(self.store)["reported_micro"], 2938200)
        self.assertIsNone(self.store.checkpoint(self.case, "OBSERVING"))

    def test_incomplete_json_with_stop_fails_domain_validation(self):
        v = self.value()
        v["choices"][0]["message"]["content"] = '{"schema":'
        self.start_with(lambda _: httpx.Response(200, json=v))
        self.assertEqual(self.metadata()["finish_reason"], "stop")
        self.assertEqual(self.metadata()["validation_code"], "invalid_json")
        self.assertNotIn("content", self.metadata())
        with self.store.db() as db:
            self.assertEqual(
                db.execute("SELECT category FROM call_settlements").fetchone()[0],
                "invalid_evidence",
            )
        self.assertIsNone(self.store.checkpoint(self.case, "OBSERVING"))
        self.assertFalse(self.pipe.run_once())
        self.assertEqual(budget.summary(self.store)["calls"], 1)

    def test_interrupt_durably_unknown_without_retry(self):
        calls = []

        def interrupt(req):
            calls.append(1)
            raise KeyboardInterrupt()

        self.start_with(interrupt)
        self.assertEqual(self.metadata()["category"], "interrupted")
        self.assertGreater(budget.summary(self.store)["unknown_micro"], 0)
        self.assertFalse(self.pipe.run_once())
        self.assertEqual(len(calls), 1)

    def test_response_body_loss_preserves_header_identity_and_unknown(self):
        class LostBody(httpx.SyncByteStream):
            def __iter__(self):
                yield b'{"id":'
                raise httpx.ReadError("synthetic lost response")

        self.start_with(
            lambda _: httpx.Response(
                200, headers={"x-request-id": "mock-transport"}, stream=LostBody()
            )
        )
        m = self.metadata()
        self.assertEqual(m["transport_request_id"], "mock-transport")
        self.assertEqual(m["category"], "network_error")
        self.assertIsNone(m["body_sha256"])
        self.assertGreater(budget.summary(self.store)["unknown_micro"], 0)
        self.assertFalse(self.pipe.run_once())

    def test_crash_after_response_before_commit_never_redispatches(self):
        self.authorize()
        self.pipe.run_once()
        with patch.object(
            budget, "finish", side_effect=SystemExit("mock crash before commit")
        ):
            with self.assertRaises(SystemExit):
                self.pipe.run_once()
        self.assertEqual(len(self.calls), 1)
        self.clock[0] += 200
        self.store.recover()
        self.assertGreater(budget.summary(self.store)["unknown_micro"], 0)
        self.assertFalse(self.pipe.run_once())
        self.assertEqual(len(self.calls), 1)
        self.assertIsNone(self.store.checkpoint(self.case, "OBSERVING"))
