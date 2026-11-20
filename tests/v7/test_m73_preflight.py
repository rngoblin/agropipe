import json
import unittest
from unittest.mock import patch
import httpx
import test_m7_failure as failure
from agroscan_v7 import budget, maintenance
from agroscan_v7.provider import (
    build_request,
    ProviderContractError,
    Request,
)
from agroscan_v7.store import canonical


class PreflightTests(unittest.TestCase):
    setUp = failure.ObservingFailureTests.setUp
    respond = failure.ObservingFailureTests.respond
    authorize = failure.ObservingFailureTests.authorize
    value = failure.ObservingFailureTests.value

    def test_crash_before_domain_validation_preserves_usage_and_raw(self):
        self.authorize()
        self.pipe.run_once()
        v = self.value()
        self.provider._transport = httpx.MockTransport(
            lambda _: httpx.Response(200, json=v)
        )
        with patch(
            "agroscan_v7.pipeline.observations",
            side_effect=SystemExit("crash before validation"),
        ):
            with self.assertRaises(SystemExit):
                self.pipe.run_once()
        files = list((self.root / "response-diagnostics").glob("*.receipt.json"))
        self.assertEqual(len(files), 1)
        receipt = json.loads(files[0].read_text())
        self.assertEqual(receipt["usage"]["input_tokens"], 6722)
        self.assertEqual(receipt["validation_outcome"], "PENDING")
        self.assertNotIn("content", receipt)
        self.assertEqual(receipt["diagnostic"]["status"], "STORED")
        self.assertTrue((files[0].parent / receipt["diagnostic"]["file"]).exists())
        self.clock[0] += 200
        self.store.recover()
        self.assertGreater(budget.summary(self.store)["unknown_micro"], 0)
        self.assertFalse(self.pipe.run_once())

    def test_budget_evidence_and_mismatch_never_grant_authority(self):
        kwargs = {"new_reserve_micro": 33695400, "aggregate_micro": 105556600}
        self.assertEqual(
            maintenance.provider_budget_review(None, **kwargs)["decision"], "NO_GO"
        )
        evidence = {
            "provider": "proxyapi",
            "currency": "RUB",
            "source": "owner_reported",
            "limit_micro": 200000000,
            "remaining_micro": 200000000,
        }
        self.assertEqual(
            maintenance.provider_budget_review(evidence, **kwargs)["decision"], "NO_GO"
        )
        evidence["source"] = "authenticated_balance"
        self.assertEqual(
            maintenance.provider_budget_review(evidence, **kwargs)["decision"], "PASS"
        )
        evidence["remaining_micro"] = 1000000
        self.assertEqual(
            maintenance.provider_budget_review(evidence, **kwargs)["reason"],
            "provider_budget_insufficient",
        )
        evidence["remaining_micro"] = 200000000
        evidence["limit_micro"] = 80000000
        self.assertEqual(
            maintenance.provider_budget_review(evidence, **kwargs)["decision"], "NO_GO"
        )
        with self.store.db() as db:
            self.assertEqual(
                db.execute("SELECT count(*) FROM budget_authority").fetchone()[0], 0
            )

    def test_unsupported_reasoning_and_max_tokens_alias_rejected_offline(self):
        request = build_request(self.cfg, prompt="Return JSON", context={})
        for changes in ({"reasoning_effort": "none"}, {"max_tokens": 4096}):
            body = json.loads(request.body_json)
            body.update(changes)
            with self.assertRaises(ProviderContractError):
                self.provider.execute(
                    Request(canonical(body), request.estimated_input_tokens)
                )

    def test_4096_profile_changes_authority_binding(self):
        from dataclasses import replace

        larger = replace(self.cfg, max_output_tokens=4096)
        self.assertNotEqual(larger.digest, self.cfg.digest)
        body = json.loads(
            build_request(larger, prompt="Return JSON", context={}).body_json
        )
        self.assertEqual(body["max_completion_tokens"], 4096)
        self.assertEqual(body["reasoning_effort"], "minimal")
        self.assertNotIn("max_tokens", body)
