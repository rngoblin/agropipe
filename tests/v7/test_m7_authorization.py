from dataclasses import replace
import hashlib
import unittest
from unittest.mock import patch
import httpx
import test_m6 as m6
from agroscan_v7 import budget, canary
from agroscan_v7.store import canonical


class LocalAuthorizationTests(unittest.TestCase):
    setUp = m6.M6Tests.setUp
    respond = m6.M6Tests.respond

    def document(self):
        value = canary.preflight(self.store, self.case, self.cfg)["authority_proposal"]
        value["policy"].update(
            expires=10000,
            approval_reference="explicit mock owner approval: case, two attempts, 70 RUB",
            permission_reference="synthetic fixture only",
            exposure_review_reference="local arithmetic checked; provider hard cap not independently verified",
            provider_key_budget_status="OWNER_REPORTED",
            external_overspend_risk_accepted=True,
            risk_acceptance_reference="mock owner accepts external overspend risk beyond local allocation",
        )
        return value

    def write(self, value):
        path = self.root / "authority-v2.json"
        raw = canonical(value).encode()
        path.write_bytes(raw)
        path.chmod(0o600)
        return path, hashlib.sha256(raw).hexdigest()

    def test_two_calls_with_truthful_risk_state_and_no_reuse(self):
        doc = self.document()
        path, sha = self.write(doc)
        with patch.object(
            httpx, "HTTPTransport", return_value=httpx.MockTransport(self.respond)
        ) as factory:
            result = canary.execute(self.store, path, sha, self.cfg)
            self.assertEqual(factory.call_count, 2)
            canary.execute(self.store, path, sha, self.cfg)
            self.assertEqual(factory.call_count, 2)
        self.assertIsNotNone(result["pdf_path"])
        self.assertEqual(result["accounting"]["opening_exposure_micro"], 10000000)
        self.assertEqual(result["accounting"]["retained_exposure_micro"], 71861200)
        with self.store.db() as db:
            policy = budget.policy_for(db)
            self.assertFalse(policy.maximum_exposure_verified)
            self.assertEqual(policy.provider_hard_spend_cap_status, "NOT_VERIFIED")
            self.assertEqual(policy.provider_key_budget_status, "OWNER_REPORTED")
            self.assertEqual(policy.case_micro, 70000000)
            self.assertEqual(db.execute("SELECT count(*) FROM outbox").fetchone()[0], 0)

    def test_missing_acceptance_or_false_verification_cannot_dispatch(self):
        for changes in (
            {"external_overspend_risk_accepted": False},
            {"external_overspend_risk_accepted": 1},
            {"risk_acceptance_reference": ""},
            {"provider_key_budget_status": "VERIFIED"},
            {"provider_hard_spend_cap_status": "VERIFIED"},
            {"maximum_exposure_verified": True},
            {"scope": "offline"},
            {"currency": "USD"},
            {"max_calls": 3},
            {"approval_reference": ""},
        ):
            with self.subTest(changes=changes):
                doc = self.document()
                doc["policy"].update(changes)
                path, sha = self.write(doc)
                with patch.object(httpx, "HTTPTransport") as factory:
                    with self.assertRaises(budget.FinancialHold):
                        budget.authorize_canary(self.store, path, sha)
                    factory.assert_not_called()
        with self.store.db() as db:
            self.assertEqual(
                db.execute("SELECT count(*) FROM budget_authority").fetchone()[0], 0
            )

    def test_new_risk_cannot_be_smuggled_through_old_schema(self):
        doc = self.document()
        doc["schema"] = "agro.v7.case-authority/v1"
        path, sha = self.write(doc)
        with self.assertRaisesRegex(budget.FinancialHold, "requires_v2"):
            budget.authorize_canary(self.store, path, sha)

    def test_v2_requires_explicit_status_fields(self):
        for field in (
            "maximum_exposure_verified",
            "provider_hard_spend_cap_status",
            "external_overspend_risk_accepted",
            "provider_key_budget_status",
            "risk_acceptance_reference",
        ):
            doc = self.document()
            doc["policy"].pop(field)
            path, sha = self.write(doc)
            with self.assertRaises(budget.FinancialHold):
                budget.authorize_canary(self.store, path, sha)

    def test_offline_install_cannot_grant_new_exception(self):
        policy = budget.BudgetPolicy(**self.document()["policy"])
        with self.assertRaises(budget.FinancialHold):
            budget.authorize_offline(self.store, policy)
        with self.assertRaises(budget.FinancialHold):
            replace(policy, scope="offline").validate()

    def test_local_exhaustion_still_stops_before_transport(self):
        doc = self.document()
        doc["policy"]["case_micro"] = 40000000
        path, sha = self.write(doc)
        with patch.object(httpx, "HTTPTransport") as factory:
            result = canary.execute(self.store, path, sha, self.cfg)
            factory.assert_not_called()
        self.assertEqual(result["accounting"]["calls"], 0)
        self.assertEqual(result["accounting"]["retained_exposure_micro"], 10000000)

    def test_timeout_retains_unknown_and_never_uses_second_slot(self):
        path, sha = self.write(self.document())

        def fail(req):
            raise httpx.ReadTimeout("mock timeout")

        with patch.object(
            httpx, "HTTPTransport", return_value=httpx.MockTransport(fail)
        ) as factory:
            result = canary.execute(self.store, path, sha, self.cfg)
            self.assertEqual(factory.call_count, 1)
            canary.execute(self.store, path, sha, self.cfg)
            self.assertEqual(factory.call_count, 1)
        self.assertEqual(result["case"]["state"], "UNKNOWN_PROVIDER_OUTCOME")
        self.assertEqual(result["accounting"]["unknown_micro"], 30930600)
        self.assertEqual(result["accounting"]["retained_exposure_micro"], 40930600)

    def test_long_phase_timeouts_keep_two_stage_pdf_lease_valid(self):
        self.cfg = replace(
            self.cfg,
            max_output_tokens=4096,
            connect_timeout_seconds=10,
            read_timeout_seconds=180,
            write_timeout_seconds=30,
            pool_timeout_seconds=10,
        )
        doc = self.document()
        path, sha = self.write(doc)

        def delayed(req):
            self.assertEqual(
                req.extensions["timeout"],
                {"connect": 10, "read": 180, "write": 30, "pool": 10},
            )
            # Simulate a response arriving well after the former 60s lease.
            self.clock[0] += 90
            return self.respond(req)

        with patch.object(
            httpx, "HTTPTransport", return_value=httpx.MockTransport(delayed)
        ):
            result = canary.execute(self.store, path, sha, self.cfg)
        self.assertEqual(len(self.calls), 2)
        self.assertEqual(result["case"]["state"], "AWAITING_APPROVAL")
        self.assertIsNotNone(result["pdf_path"])
        self.assertEqual(self.cfg.request_window_seconds + 30, 260)
