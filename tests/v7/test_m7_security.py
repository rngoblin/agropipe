from dataclasses import asdict
from io import StringIO
import json
import logging
import unittest
from unittest.mock import patch
import httpx
from agroscan_v7 import canary, probe
from agroscan_v7.provider import QwenConfig, QwenProvider, build_request


class DiagnosticSecurityTests(unittest.TestCase):
    def setUp(self):
        self.secret = "sk-OFFLINE-credential-sentinel-73a9"
        self.payload = "PRIVATE-PHOTO-PAYLOAD-SENTINEL"
        self.cfg = QwenConfig(api_key=self.secret)
        self.req = build_request(
            self.cfg, prompt="Return JSON", context={"text": self.payload}
        )

    def response(self, content):
        return httpx.Response(
            200,
            json={
                "id": "safe-id",
                "model": self.cfg.model,
                "choices": [
                    {
                        "finish_reason": "stop",
                        "message": {"role": "assistant", "content": content},
                    }
                ],
                "usage": {
                    "prompt_tokens": 10,
                    "completion_tokens": 5,
                    "total_tokens": 15,
                },
            },
            extensions={"reason_phrase": self.secret.encode()},
        )

    def test_http_debug_and_reason_phrase_never_reach_handlers(self):
        captured = StringIO()
        handler = logging.StreamHandler(captured)
        logs = [
            logging.getLogger(n)
            for n in (
                "httpx",
                "httpcore.http11",
                "httpcore.connection",
                "httpcore.http2",
            )
        ]
        for logger in logs:
            level = logger.level
            logger.setLevel(logging.DEBUG)
            logger.addHandler(handler)
            self.addCleanup(logger.setLevel, level)
            self.addCleanup(logger.removeHandler, handler)

        def respond(req):
            for logger in logs:
                logger.debug("headers=%s body=%s", dict(req.headers), req.content)
            return self.response("{}")

        result = QwenProvider(self.cfg, transport=httpx.MockTransport(respond)).execute(
            self.req
        )
        self.assertEqual(result.category, "success")
        self.assertEqual(captured.getvalue(), "")
        logs[0].info("outside-v7-still-visible")
        self.assertIn("outside-v7-still-visible", captured.getvalue())
        self.assertNotIn(self.secret, captured.getvalue())
        self.assertNotIn(self.payload, captured.getvalue())

    def test_successful_credential_echo_is_rejected_but_usage_retained(self):
        result = QwenProvider(
            self.cfg,
            transport=httpx.MockTransport(
                lambda r: self.response(json.dumps({"note": self.secret}))
            ),
        ).execute(self.req)
        self.assertEqual(result.category, "credential_echo")
        self.assertEqual(result.content, "")
        self.assertEqual(result.usage.input_tokens, 10)
        self.assertNotIn(self.secret, json.dumps(asdict(result)))

    def test_transport_exception_bodies_are_discarded(self):
        for cls, category in [
            (httpx.ReadTimeout, "timeout"),
            (httpx.RemoteProtocolError, "network_error"),
        ]:

            def fail(req):
                raise cls(self.secret + " " + self.payload, request=req)

            result = QwenProvider(
                self.cfg, transport=httpx.MockTransport(fail)
            ).execute(self.req)
            self.assertEqual(result.category, category)
            self.assertNotIn(self.secret, repr(result))
            self.assertNotIn(self.payload, repr(result))
        self.assertNotIn(self.secret, repr(self.cfg))
        self.assertNotIn(self.payload, repr(self.req))

    def test_canary_cli_never_prints_unexpected_exception(self):
        stdout, stderr = StringIO(), StringIO()
        with (
            patch(
                "sys.argv",
                ["canary", "--database", "/unused", "check", "--case", "unused"],
            ),
            patch.object(
                canary,
                "configuration",
                side_effect=RuntimeError(self.secret + " " + self.payload),
            ),
            patch("sys.stdout", stdout),
            patch("sys.stderr", stderr),
        ):
            with self.assertRaises(SystemExit) as stop:
                canary.main()
        self.assertEqual(stop.exception.code, 2)
        self.assertNotIn(self.secret, stdout.getvalue() + stderr.getvalue())
        self.assertNotIn(self.payload, stdout.getvalue() + stderr.getvalue())
        self.assertNotIn("Traceback", stderr.getvalue())

    def test_probe_cli_never_prints_unexpected_exception(self):
        stderr = StringIO()
        with (
            patch("sys.argv", ["probe"]),
            patch.object(probe, "check", side_effect=RuntimeError(self.secret)),
            patch("sys.stderr", stderr),
        ):
            with self.assertRaises(SystemExit):
                probe.main()
        self.assertNotIn(self.secret, stderr.getvalue())
        self.assertNotIn("Traceback", stderr.getvalue())

    def test_error_headers_and_body_are_not_reported(self):
        result = QwenProvider(
            self.cfg,
            transport=httpx.MockTransport(
                lambda r: httpx.Response(
                    500,
                    headers={
                        "x-request-id": self.secret,
                        "authorization": "Bearer " + self.secret,
                    },
                    json={"error": {"code": self.payload, "message": self.secret}},
                )
            ),
        ).execute(self.req)
        encoded = json.dumps(asdict(result))
        self.assertNotIn(self.secret, encoded)
        self.assertNotIn(self.payload, encoded)
        self.assertEqual(result.category, "server_error")
        self.assertIsNone(result.transport_request_id)

    def test_json_escaped_credential_echo_is_not_persistable(self):
        escaped = "".join("\\u%04x" % ord(c) for c in self.secret)
        content = '{"note":"' + escaped + '"}'
        result = QwenProvider(
            self.cfg, transport=httpx.MockTransport(lambda r: self.response(content))
        ).execute(self.req)
        self.assertEqual(result.category, "credential_echo")
        self.assertEqual(result.content, "")
        self.assertIsNotNone(result.usage)

    def test_dashboard_exception_response_does_not_reflect_details(self):
        import asyncio
        from agroscan_v7.dashboard import create_app
        from agroscan_v7.lifecycle import Actor
        from agroscan_v7.store import Conflict

        app = create_app(None, None, {"a" * 32: Actor("test", "admin")})
        response = asyncio.run(
            app.exception_handlers[Conflict](
                None, Conflict(self.secret + " " + self.payload)
            )
        )
        self.assertEqual(response.status_code, 409)
        self.assertNotIn(self.secret.encode(), response.body)
        self.assertNotIn(self.payload.encode(), response.body)
