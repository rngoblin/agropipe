"""Authorized ProxyAPI probe tests: all HTTP is simulated, sockets forbidden."""

import hashlib
import json
import os
import sqlite3
from unittest.mock import patch
import unittest
import httpx
import test_readiness as readiness
from agroscan_v7 import probe, probe_billing


class ProxyProbeTests(unittest.TestCase):
    setUp = readiness.ReadinessTests.setUp
    tearDown = readiness.ReadinessTests.tearDown
    invoke = readiness.ReadinessTests.invoke

    def authorization(self):
        os.environ["AGROSCAN_V7_QWEN_PROVIDER"] = "proxyapi"
        os.environ["AGROSCAN_V7_QWEN_ENDPOINT"] = (
            "https://api.proxyapi.ru/v1/chat/completions"
        )
        auth = readiness.ReadinessTests.authorization(self)
        auth.update(
            schema="agro.v7.live-probe-authorization/v3",
            provider="proxyapi",
            currency="RUB",
            provider_hard_cap_verified=False,
            region="UNVERIFIED",
            deployment_scope="UNVERIFIED",
            cap_micro=10_000_000,
            experimental_budget_micro=10_000_000,
            input_rate=300_000_000,
            output_rate=900_000_000,
        )
        return auth

    def response(self, request):
        return httpx.Response(
            200,
            json={
                "id": "proxy-123",
                "model": "qwen/qwen4-max",
                "choices": [
                    {
                        "finish_reason": "stop",
                        "message": {
                            "role": "assistant",
                            "content": json.dumps(readiness.VISUAL),
                        },
                    }
                ],
                "usage": {
                    "prompt_tokens": 100,
                    "completion_tokens": 40,
                    "total_tokens": 140,
                },
            },
        )

    def test_success_reservation_and_single_dispatch(self):
        auth = self.authorization()

        def handler(req):
            with sqlite3.connect(auth["ledger_path"]) as db:
                row = db.execute("SELECT state,reserved_micro FROM probe").fetchone()
                self.assertEqual(row, ("UNKNOWN", 10_000_000))
            return self.response(req)

        result, factory = self.invoke(auth, handler)
        factory.assert_called_once_with(retries=0)
        self.assertTrue(result["interpretation_matches"])
        self.assertEqual(result["currency"], "RUB")
        self.assertEqual(result["reported_micro"], 66000)
        self.assertEqual(result["retained_exposure_micro"], 10_000_000)
        self.assertEqual(result["billing_status"], "UNRECONCILED")
        with self.assertRaises(FileExistsError):
            self.invoke(auth, handler)

    def test_ambiguous_timeout_and_crash_never_retry(self):
        for failure in [httpx.ReadTimeout("synthetic"), RuntimeError("crash")]:
            with self.subTest(failure=type(failure).__name__):
                auth = self.authorization()
                auth["ledger_path"] += type(failure).__name__

                def handler(req):
                    raise failure

                if isinstance(failure, RuntimeError):
                    with self.assertRaises(RuntimeError):
                        self.invoke(auth, handler)
                else:
                    result, _ = self.invoke(auth, handler)
                    self.assertEqual(result["state"], "UNKNOWN")
                with sqlite3.connect(auth["ledger_path"]) as db:
                    self.assertEqual(
                        db.execute("SELECT state,reserved_micro FROM probe").fetchone(),
                        ("UNKNOWN", 10_000_000),
                    )
                with self.assertRaises(FileExistsError):
                    self.invoke(auth, self.response)

    def test_wrong_currency_old_authority_and_budget_refused_before_transport(self):
        original = self.authorization()
        for updates in [
            {"currency": "USD"},
            {"schema": "agro.v7.live-probe-authorization/v2"},
            {"cap_micro": 10_000_001},
            {"cap_micro": 1},
            {"input_rate": 1},
            {"provider_hard_cap_verified": True},
            {"provider": "alibaba"},
        ]:
            with (
                self.subTest(updates=updates),
                patch.object(probe.httpx, "HTTPTransport") as factory,
            ):
                auth = dict(original, **updates)
                path = self.root / "invalid.json"
                raw = json.dumps(auth).encode()
                path.write_bytes(raw)
                path.chmod(0o600)
                with self.assertRaises(probe.ProbeHold):
                    probe.execute(str(path), hashlib.sha256(raw).hexdigest())
                factory.assert_not_called()

    def test_http_rejection_retains_exposure(self):
        auth = self.authorization()
        result, factory = self.invoke(
            auth,
            lambda req: httpx.Response(
                400,
                json={
                    "error": {"code": "invalid_request_error", "message": "untrusted"}
                },
            ),
        )
        self.assertEqual(result["http_status"], 400)
        self.assertEqual(result["state"], "UNKNOWN")
        self.assertEqual(result["retained_exposure_micro"], 10_000_000)
        self.assertNotIn("untrusted", json.dumps(result))
        factory.assert_called_once_with(retries=0)

    def test_billing_currency_bound_to_authority(self):
        auth = self.authorization()
        result, _ = self.invoke(auth, self.response)
        evidence = dict(
            schema="agro.v7.probe-billing-evidence/v1",
            attempt_id=result["attempt_id"],
            request_sha256=result["request_sha256"],
            provider_id=result["request_id"],
            currency="RUB",
            billed_micro=66000,
            billing_record_sha256="a" * 64,
            attested_by="synthetic",
        )
        review = probe_billing.compare(auth["ledger_path"], evidence)
        self.assertEqual(review["currency"], "RUB")
        self.assertFalse(review["externally_verified"])
        evidence["currency"] = "USD"
        with self.assertRaisesRegex(probe.ProbeHold, "billing_currency_mismatch"):
            probe_billing.compare(auth["ledger_path"], evidence)
