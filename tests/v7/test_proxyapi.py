"""Proxy profile tests never use a real HTTP transport or credential."""

import json
import os
import unittest
from unittest.mock import patch

import httpx
from agroscan_v7 import probe
from agroscan_v7.budget import FinancialHold, reserve
from agroscan_v7.provider import (
    QwenConfig,
    QwenProvider,
    ProviderContractError,
    _exchange,
)


class ProxyTests(unittest.TestCase):
    def setUp(self):
        env = patch.dict(
            os.environ,
            {
                "AGROSCAN_V7_QWEN_PROVIDER": "proxyapi",
                "AGROSCAN_V7_QWEN_API_KEY": "synthetic-key",
            },
            clear=True,
        )
        env.start()
        self.addCleanup(env.stop)

    def test_preflight_rubles_no_authority(self):
        report = probe.check()
        self.assertEqual(
            report["endpoint"], "https://api.proxyapi.ru/v1/chat/completions"
        )
        self.assertEqual(report["model"], "qwen/qwen4-max")
        self.assertEqual(report["currency"], "RUB")
        self.assertEqual(report["calculated_maximum_micro"], 6469800)
        self.assertEqual(report["authorized_dispatches"], 0)
        self.assertTrue(report["live_hold"])
        self.assertIn("proxyapi_visual_support_unverified", report["blockers"])
        self.assertNotIn("synthetic-key", json.dumps(report))

    def test_mock_wire_contract(self):
        cfg, request = probe.prepare()

        def handler(req):
            self.assertEqual(str(req.url), cfg.endpoint)
            self.assertEqual(req.headers["authorization"], "Bearer synthetic-key")
            body = json.loads(req.content)
            self.assertEqual(body["model"], "qwen/qwen4-max")
            self.assertEqual(body["reasoning_effort"], "minimal")
            self.assertNotIn("enable_thinking", body)
            self.assertTrue(
                any(p["type"] == "image_url" for p in body["messages"][1]["content"])
            )
            return httpx.Response(
                200,
                json={
                    "id": "proxy-1",
                    "model": cfg.model,
                    "choices": [
                        {
                            "finish_reason": "stop",
                            "message": {
                                "role": "assistant",
                                "content": (
                                    probe.ROOT / "visual_probe_expected.json"
                                ).read_text(),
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

        response = QwenProvider(cfg, transport=httpx.MockTransport(handler)).execute(
            request
        )
        self.assertEqual(response.category, "success")
        self.assertTrue(probe.validate_visual_response(json.loads(response.content)))

    def test_impossible_cache_count_has_no_settleable_usage(self):
        from agroscan_v7.fixtures import envelope

        cfg, request = probe.prepare()
        data = envelope({}, input_tokens=100)
        data["model"] = cfg.model
        data["usage"]["prompt_tokens_details"] = {"cached_tokens": 101}
        provider = QwenProvider(cfg, transport=httpx.MockTransport(
            lambda req: httpx.Response(200, json=data)
        ))
        response = provider.execute(request)
        self.assertEqual(response.category, "invalid_envelope")
        self.assertIsNone(response.usage)

    def test_live_and_old_accounting_rejected_before_io(self):
        cfg, request = probe.prepare()
        with self.assertRaisesRegex(probe.ProbeHold, "private_authorization_required"):
            probe.execute("/does-not-exist", "unused")
        with self.assertRaisesRegex(ProviderContractError, "proxyapi_live_hold"):
            _exchange(cfg, request, None)
        import tempfile
        from pathlib import Path
        from agroscan_v7.store import Store
        from agroscan_v7.fixtures import synthetic_case
        from agroscan_v7.pipeline import Pipeline

        with tempfile.TemporaryDirectory() as root:
            store = Store.create(Path(root).resolve() / "v7.sqlite")
            store.accept(
                source="test", message_id="no-authority", payload=synthetic_case()
            )
            Pipeline(
                store,
                QwenProvider(cfg, transport=httpx.MockTransport(lambda req: None)),
            ).run_once()
            job = store.claim(lease_seconds=60)
            with self.assertRaisesRegex(FinancialHold, "financial_hold"):
                reserve(store, job["lease"], request, cfg)

    def test_cross_provider_and_placeholder_rejected(self):
        for endpoint in [
            QwenConfig.endpoint,
            "https://api.proxyapi.ru.evil.example/v1/chat/completions",
            "https://<WorkspaceId>.ap-southeast-1.maas.aliyuncs.com/compatible-mode/v1/chat/completions",
        ]:
            with (
                self.subTest(endpoint=endpoint),
                patch.dict(os.environ, {"AGROSCAN_V7_QWEN_ENDPOINT": endpoint}),
            ):
                with self.assertRaises(ProviderContractError):
                    QwenConfig.from_env()
        with self.assertRaises(ProviderContractError):
            QwenConfig(endpoint="https://api.proxyapi.ru/v1/chat/completions")
        with self.assertRaises(ProviderContractError):
            QwenConfig(
                endpoint="https://<WorkspaceId>.ap-southeast-1.maas.aliyuncs.com/compatible-mode/v1/chat/completions"
            )

    def test_live_default_and_wire_gate_reject_alternate_providers(self):
        with patch.dict(os.environ, {"AGROSCAN_V7_QWEN_API_KEY": "synthetic-key"}, clear=True):
            self.assertEqual(QwenConfig.from_env(live=True).model, "qwen/qwen4-max")
        for provider in ("alibaba", "anthropic", "openai"):
            with self.subTest(provider=provider), patch.dict(
                os.environ, {"AGROSCAN_V7_QWEN_PROVIDER": provider}
            ), self.assertRaisesRegex(ProviderContractError, "proxyapi_profile_required"):
                QwenConfig.from_env(live=True)
        direct = QwenConfig(endpoint="https://dashscope.aliyuncs.com/compatible-mode/v1/chat/completions",
                            api_key="synthetic-key")
        with self.assertRaisesRegex(ProviderContractError, "proxyapi_profile_required"):
            QwenProvider.for_canary(direct)
        with patch("agroscan_v7.provider.httpx.Client") as client:
            with self.assertRaisesRegex(ProviderContractError, "proxyapi_profile_required"):
                _exchange(direct, None, None, _authorized_probe=True)
            client.assert_not_called()
