from dataclasses import replace
import json
import unittest
from unittest.mock import patch
import httpx
import test_m7_failure as failure
from agroscan_v7 import budget, diagnostics
from agroscan_v7.provider import QwenProvider


class DiagnosticTests(unittest.TestCase):
    setUp = failure.ObservingFailureTests.setUp
    respond = failure.ObservingFailureTests.respond
    authorize = failure.ObservingFailureTests.authorize
    start_with = failure.ObservingFailureTests.start_with
    value = failure.ObservingFailureTests.value
    metadata = failure.ObservingFailureTests.metadata

    def test_length_raw_restricted_and_redacted_separate_from_metadata(self):
        v = self.value()
        v["choices"][0]["finish_reason"] = "length"
        v["choices"][0]["message"]["content"] = (
            "partial "
            + self.cfg.api_key
            + " user@example.com data:image/png;base64,AAAA +7 (000) 000-00-00"
        )
        self.start_with(lambda _: httpx.Response(
            200, json=v, headers={"x-request-id": "000-000-0000"}
        ))
        m = self.metadata()
        entry = m["diagnostic"]
        p = self.root / "response-diagnostics" / entry["file"]
        self.assertEqual(p.stat().st_mode & 0o777, 0o600)
        self.assertEqual(p.parent.stat().st_mode & 0o777, 0o700)
        raw = p.read_text()
        for private in (self.cfg.api_key, "user@example.com", "AAAA", "000-00-00", "partial"):
            self.assertNotIn(private, raw)
        self.assertTrue(json.loads(raw)["body_omitted"])
        self.assertNotIn("partial", json.dumps(m))
        self.assertIsNone(m["transport_request_id"])
        self.assertEqual(m["finish_reason"], "length")
        self.assertEqual(m["validation_outcome"], "not_validated")

    def test_partial_json_saved_on_schema_failure(self):
        v = self.value()
        v["choices"][0]["message"]["content"] = '{"schema":'
        self.start_with(lambda _: httpx.Response(200, json=v))
        self.assertEqual(self.metadata()["diagnostic"]["status"], "STORED")
        self.assertEqual(self.metadata()["validation_outcome"], "invalid_evidence")

    def test_reasoning_only_does_not_become_observations(self):
        v = self.value()
        v["choices"][0]["message"].update(
            content="", reasoning_content="synthetic reasoning"
        )
        self.start_with(lambda _: httpx.Response(200, json=v))
        self.assertEqual(self.metadata()["category"], "empty_completion")
        self.assertEqual(self.metadata()["diagnostic"]["status"], "STORED")
        self.assertIsNone(self.store.checkpoint(self.case, "OBSERVING"))

    def test_missing_usage_retains_body_and_finish_but_unknown_billing(self):
        v = self.value()
        del v["usage"]
        v["choices"][0]["finish_reason"] = "length"
        self.start_with(lambda _: httpx.Response(200, json=v))
        self.assertEqual(self.metadata()["finish_reason"], "length")
        self.assertEqual(self.metadata()["diagnostic"]["status"], "STORED")
        self.assertGreater(budget.summary(self.store)["unknown_micro"], 0)

    def test_disk_failure_does_not_erase_billing_or_retry(self):
        v = self.value()
        v["choices"][0]["finish_reason"] = "length"
        with patch.object(diagnostics, "save", side_effect=OSError("private error")):
            self.start_with(lambda _: httpx.Response(200, json=v))
        self.assertEqual(self.metadata()["diagnostic"]["status"], "PERSIST_FAILED")
        self.assertEqual(budget.summary(self.store)["reported_micro"], 2938200)
        self.assertFalse(self.pipe.run_once())

    def test_bounds_retention_and_symlink_refusal(self):
        body = diagnostics.summarize_body(diagnostics.MAX_BYTES + 100)
        self.assertEqual(json.loads(body)["received_bytes"], diagnostics.MAX_BYTES)
        self.assertTrue(json.loads(body)["byte_count_capped"])
        e = diagnostics.save(self.store.path, "a" * 32, body)
        p = self.root / "response-diagnostics" / e["file"]
        self.assertEqual(
            diagnostics.purge(
                self.store.path,
                now=p.stat().st_mtime + diagnostics.RETENTION_SECONDS + 1,
            ),
            1,
        )
        p.symlink_to(self.store.path)
        with self.assertRaises(OSError):
            diagnostics.save(self.store.path, "a" * 32, b"no")
        with patch.object(diagnostics, "MAX_TOTAL_BYTES", 1):
            with self.assertRaises(OSError):
                diagnostics.save(self.store.path, "b" * 32, b"oversized")

    def test_interruption_with_partial_body_is_saved_and_never_retried(self):
        class Interrupted(httpx.SyncByteStream):
            def __iter__(self):
                yield b'{"choices":['
                raise KeyboardInterrupt()

        self.start_with(lambda _: httpx.Response(200, stream=Interrupted()))
        self.assertEqual(self.metadata()["diagnostic"]["status"], "STORED")
        self.assertEqual(self.metadata()["category"], "interrupted")
        self.store.recover()
        self.assertFalse(self.pipe.run_once())

    def test_budget_variants_offline(self):
        for limit, expected in [(2048, 31852200), (4096, 33695400), (8192, 37381800)]:
            with self.subTest(limit=limit):
                config = replace(self.cfg, max_output_tokens=limit)
                policy = budget.BudgetPolicy(
                    config.digest,
                    expires=10000,
                    provider="proxyapi",
                    model=config.model,
                    currency="RUB",
                    input_rate=300000000,
                    output_rate=900000000,
                )
                self.assertEqual(
                    budget.cost(policy, 100000, config.output_reservation_tokens),
                    expected,
                )
                v = self.value()
                provider = QwenProvider(
                    config,
                    transport=httpx.MockTransport(
                        lambda _: httpx.Response(200, json=v)
                    ),
                )
                from agroscan_v7.provider import build_request

                response = provider.execute(
                    build_request(config, prompt="Return JSON", context={})
                )
                self.assertEqual(response.category, "success")
                self.assertEqual(response.usage.output_tokens, 1024)
