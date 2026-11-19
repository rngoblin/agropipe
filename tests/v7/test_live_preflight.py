from concurrent.futures import ThreadPoolExecutor
import hashlib
import json
from pathlib import Path
import sqlite3
import unittest
from unittest.mock import patch
import httpx
from agroscan_v7 import probe, probe_billing
from agroscan_v7.fixtures import envelope
from agroscan_v7.provider import QwenProvider, QwenConfig, build_request
from agroscan_v7.store import canonical
import test_readiness as readiness

VISUAL = readiness.VISUAL


class LivePreflightTests(unittest.TestCase):
    # Reuse the socket-disabled private fixture, without inheriting its tests.
    setUp = readiness.ReadinessTests.setUp
    tearDown = readiness.ReadinessTests.tearDown
    authorization = readiness.ReadinessTests.authorization
    invoke = readiness.ReadinessTests.invoke

    def test_exact_payload_export_is_safe_and_never_dispatches(self):
        directory = self.root / "review"
        with patch.object(
            probe.httpx,
            "HTTPTransport",
            side_effect=AssertionError("dispatch forbidden"),
        ):
            result = probe.export_preflight(directory)
        raw = (directory / "request.json").read_bytes()
        self.assertEqual(hashlib.sha256(raw).hexdigest(), result["request_sha256"])
        self.assertLessEqual(len(raw), 65536)
        self.assertEqual(result["decision"], "NO_GO")
        self.assertEqual(result["reservation_state"], "NOT_RESERVED")
        self.assertTrue(
            probe.validate_visual_response(
                json.loads((directory / "expected.json").read_bytes())
            )
        )
        self.assertNotIn(
            b"synthetic-not-a-real-secret",
            b"".join(p.read_bytes() for p in directory.iterdir()),
        )
        self.assertEqual(
            result["image_sha256"],
            hashlib.sha256((directory / "synthetic.jpg").read_bytes()).hexdigest(),
        )
        with self.assertRaises(FileExistsError):
            probe.export_preflight(directory)

    def test_probe_authority_attempt_and_outcome_are_immutable(self):
        auth = self.authorization()
        result, _ = self.invoke(
            auth, lambda _: httpx.Response(200, json=envelope(VISUAL))
        )
        self.assertEqual(result["evidence_source"], "offline_simulation")
        self.assertEqual(result["http_status"], 200)
        self.assertEqual(result["reported_model"], "qwen4-max")
        self.assertEqual(result["structured_result"], VISUAL)
        self.assertEqual(result["billing_status"], "UNRECONCILED")
        self.assertEqual(result["retained_exposure_micro"], 32349)
        with sqlite3.connect(auth["ledger_path"]) as db:
            for table in ("authority", "attempt", "outcome"):
                with self.assertRaises(sqlite3.IntegrityError):
                    db.execute(f"DELETE FROM {table}")
            with self.assertRaises(sqlite3.IntegrityError):
                db.execute("UPDATE attempt SET request_hash='forged'")
            with self.assertRaises(sqlite3.IntegrityError):
                db.execute("UPDATE outcome SET state='REPORTED'")
            self.assertEqual(
                db.execute("SELECT count(*) FROM attempt").fetchone()[0], 1
            )

    def test_concurrent_executors_dispatch_once(self):
        auth = self.authorization()
        path = self.root / "single-approval.json"
        raw = canonical(auth).encode()
        path.write_bytes(raw)
        path.chmod(0o600)
        digest = hashlib.sha256(raw).hexdigest()
        calls = []

        def handler(request):
            calls.append(request)
            return httpx.Response(200, json=envelope(VISUAL))

        def run():
            try:
                return probe.execute(str(path), digest)["state"]
            except FileExistsError:
                return "duplicate_refused"

        with patch.object(
            probe.httpx, "HTTPTransport", return_value=httpx.MockTransport(handler)
        ):
            with ThreadPoolExecutor(max_workers=2) as pool:
                results = list(pool.map(lambda _: run(), range(2)))
        self.assertEqual(sorted(results), ["REPORTED", "duplicate_refused"])
        self.assertEqual(len(calls), 1)

    def test_v1_or_changed_expected_facts_cannot_authorize(self):
        for delta in (
            {"schema": "agro.v7.live-probe-authorization/v1"},
            {"expected_sha256": "0" * 64},
            {"prompt_version": "other"},
            {"experimental_budget_micro": 10_000_001},
            {"experimental_budget_micro": True},
        ):
            auth = self.authorization()
            auth.update(delta)
            with self.assertRaises(probe.ProbeHold):
                self.invoke(auth, lambda _: self.fail("must not dispatch"))
            self.assertFalse(Path(auth["ledger_path"]).exists())

    def test_missing_credential_never_reserves_or_dispatches(self):
        auth = self.authorization()
        with patch.dict("os.environ", {"AGROSCAN_V7_QWEN_API_KEY": ""}):
            with self.assertRaises(probe.ProbeHold):
                self.invoke(auth, lambda _: self.fail("must not dispatch"))
        self.assertFalse(Path(auth["ledger_path"]).exists())

    def test_error_metadata_is_sanitized(self):
        request = build_request(self.cfg, prompt="JSON", context={})
        response = QwenProvider(
            self.cfg,
            transport=httpx.MockTransport(
                lambda _: httpx.Response(
                    401,
                    headers={"x-request-id": "request-123"},
                    json={
                        "error": {
                            "code": "invalid_api_key",
                            "message": "SECRET-RAW-ERROR",
                        }
                    },
                )
            ),
        ).execute(request)
        self.assertEqual(response.http_status, 401)
        self.assertEqual(response.provider_error_code, "invalid_api_key")
        self.assertEqual(response.transport_request_id, "request-123")
        self.assertEqual(response.content, "")
        self.assertNotIn("SECRET-RAW-ERROR", repr(response))
        self.assertIsNone(response.usage)

    def test_missing_usage_still_preserves_safe_provider_identity(self):
        data = envelope(VISUAL)
        del data["usage"]
        result, _ = self.invoke(
            self.authorization(), lambda _: httpx.Response(200, json=data)
        )
        self.assertEqual(result["state"], "UNKNOWN")
        self.assertEqual(result["request_id"], data["id"])
        self.assertEqual(result["http_status"], 200)
        self.assertEqual(result["retained_exposure_micro"], 32349)
        self.assertEqual(result["billing_status"], "UNRECONCILED")

    def test_reasoning_metadata_and_invalid_schema_separate_from_billing(self):
        data = envelope({"malicious": "SECRET-MODEL-OUTPUT"})
        data["usage"]["completion_tokens_details"] = {"reasoning_tokens": 12}
        result, _ = self.invoke(
            self.authorization(), lambda _: httpx.Response(200, json=data)
        )
        self.assertEqual(result["reasoning_tokens"], 12)
        self.assertFalse(result["schema_valid"])
        self.assertIsNone(result["structured_result"])
        self.assertEqual(result["state"], "REPORTED")
        self.assertNotIn("SECRET-MODEL-OUTPUT", canonical(result))

    def test_billing_comparison_cannot_verify_or_release_cost(self):
        auth = self.authorization()
        result, _ = self.invoke(
            auth, lambda _: httpx.Response(200, json=envelope(VISUAL))
        )
        evidence = {
            "schema": "agro.v7.probe-billing-evidence/v1",
            "attempt_id": result["attempt_id"],
            "request_sha256": result["request_sha256"],
            "provider_id": result["request_id"],
            "currency": "USD",
            "billed_micro": result["reported_micro"],
            "billing_record_sha256": "a" * 64,
            "attested_by": "test-only",
        }
        before = Path(auth["ledger_path"]).read_bytes()
        comparison = probe_billing.compare(auth["ledger_path"], evidence)
        self.assertEqual(comparison["amount_difference_micro"], 0)
        self.assertFalse(comparison["externally_verified"])
        self.assertFalse(comparison["ledger_changed"])
        self.assertEqual(comparison["retained_exposure_micro"], 32349)
        self.assertEqual(before, Path(auth["ledger_path"]).read_bytes())
        evidence["billed_micro"] = 50000
        self.assertEqual(
            probe_billing.compare(auth["ledger_path"], evidence)[
                "retained_exposure_micro"
            ],
            50000,
        )
        evidence["attempt_id"] = "another"
        with self.assertRaises(probe.ProbeHold):
            probe_billing.compare(auth["ledger_path"], evidence)

    def test_credential_echo_cannot_be_logged_as_request_id(self):
        cfg = QwenConfig(api_key="synthetic-secret")
        data = envelope(VISUAL, ident="synthetic-secret")
        response = QwenProvider(
            cfg,
            transport=httpx.MockTransport(
                lambda _: httpx.Response(
                    200, headers={"x-request-id": "synthetic-secret"}, json=data
                )
            ),
        ).execute(build_request(cfg, prompt="JSON", context={}))
        self.assertEqual(response.category, "invalid_envelope")
        self.assertIsNone(response.request_id)
        self.assertIsNone(response.transport_request_id)
        self.assertNotIn("synthetic-secret", repr(response))
