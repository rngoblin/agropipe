import unittest
import httpx
from agroscan_v7.proxyapi_balance import inspect


class BalanceTests(unittest.TestCase):
    def test_get_only_and_filtered_result(self):
        calls = []

        def handle(req):
            calls.append(req)
            return httpx.Response(
                200,
                json={
                    "balance": 999.87,
                    "budget": {"limit": 1000, "used": 0.13},
                    "secret": "synthetic-key",
                },
            )

        value = inspect("synthetic-key", transport=httpx.MockTransport(handle))
        self.assertEqual(value["decision"], "PASS")
        self.assertEqual(value["remaining_micro"], 999870000)
        self.assertNotIn("synthetic-key", str(value))
        self.assertEqual(len(calls), 1)
        self.assertEqual(calls[0].method, "GET")
        self.assertEqual(str(calls[0].url), "https://api.proxyapi.ru/proxyapi/balance")

    def test_no_budget_insufficient_and_denied_stop(self):
        for body, status in [
            ({"balance": 1000}, 200),
            ({"balance": 1, "budget": {"limit": 1000, "used": 999}}, 200),
            ({"balance": 20, "budget": {"limit": 70, "used": 50}}, 200),
            ({"detail": "secret"}, 403),
            ({"balance": True}, 200),
        ]:
            with self.subTest(body=body):
                value = inspect(
                    "synthetic",
                    transport=httpx.MockTransport(
                        lambda req: httpx.Response(status, json=body)
                    ),
                )
                self.assertEqual(value["decision"], "NO_GO")
                self.assertNotIn("secret", str(value))

    def test_missing_key_does_not_request(self):
        def forbidden(req):
            raise AssertionError("no network without key")

        self.assertEqual(
            inspect("", transport=httpx.MockTransport(forbidden))["decision"], "NO_GO"
        )

    def test_key_remaining_covers_new_reserve_not_local_aggregate(self):
        value = inspect(
            "synthetic",
            transport=httpx.MockTransport(
                lambda req: httpx.Response(
                    200,
                    json={
                        "balance": 65.43688,
                        "budget": {"limit": 70, "used": 4.56312},
                    },
                )
            ),
        )
        self.assertEqual(value["decision"], "PASS")
        self.assertEqual(value["remaining_micro"], 65436880)
        self.assertEqual(value["aggregate_micro"], 105556600)
