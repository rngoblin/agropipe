import json
import unittest
import httpx
from agroscan_v7.max_http import MAXHTTPTransport
from agroscan_v7.store import Conflict


class WireTests(unittest.TestCase):
    def make(self, mode="success"):
        calls = []

        def handler(r):
            calls.append(r)
            if r.url.host == "media.test":
                self.assertNotIn("authorization", r.headers)
                if r.method == "GET":
                    return httpx.Response(
                        200, content=b"x", headers={"Content-Type": "image/jpeg"}
                    )
                return httpx.Response(200, json={"token": "file-token"})
            self.assertEqual(r.headers["authorization"], "secret-test-only")
            if r.url.path == "/uploads":
                self.assertEqual(r.url.params["type"], "file")
                return httpx.Response(200, json={"url": "https://media.test/upload"})
            self.assertEqual(r.url.path, "/messages")
            self.assertEqual(
                json.loads(r.content)["attachments"][0]["payload"]["token"],
                "file-token",
            )
            if mode == "timeout":
                raise httpx.ReadTimeout("secret-test-only signed-url", request=r)
            if mode == "not_ready":
                return httpx.Response(400, json={"code": "attachment.not.ready"})
            return httpx.Response(
                200,
                json={
                    "message": {
                        "recipient": {"user_id": 123},
                        "body": {
                            "mid": "m-1",
                            "attachments": [
                                {"type": "file", "payload": {"token": "file-token"}}
                            ],
                        },
                    }
                },
            )

        t = MAXHTTPTransport(
            "secret-test-only",
            client=httpx.Client(transport=httpx.MockTransport(handler)),
            media_hosts={"media.test"},
            recipient="123",
        )
        return t, calls

    def test_upload_send_binding_and_no_duplicate(self):
        t, calls = self.make()
        self.assertEqual(t.attachment("https://media.test/photo")[1], "image/jpeg")
        t.send_pdf("op", "123", b"%PDF-test")
        self.assertEqual(t.receipt("op")["mid"], "m-1")
        with self.assertRaises(Conflict):
            t.send_pdf("op", "123", b"%PDF-test")
        self.assertEqual(len(calls), 4)
        with self.assertRaises(Conflict):
            t.attachment("http://127.0.0.1/secret")
        with self.assertRaises(Conflict):
            t.send_pdf("other", "456", b"%PDF-test")
        self.assertEqual(len(calls), 4)

    def test_ambiguous_send_and_not_ready_never_retry(self):
        for mode in ("timeout", "not_ready"):
            t, calls = self.make(mode)
            with self.assertRaises(Conflict) as error:
                t.send_pdf("op", "123", b"%PDF-test")
            self.assertNotIn("secret-test-only", str(error.exception))
            with self.assertRaises(Conflict):
                t.receipt("op")
            with self.assertRaises(Conflict):
                t.send_pdf("op", "123", b"%PDF-test")
            self.assertEqual(len(calls), 3)

    def test_client_defaults_cannot_leak_credentials_to_media(self):
        client = httpx.Client(
            headers={"Authorization": "must-not-leak"},
            transport=httpx.MockTransport(lambda r: self.fail("network")),
        )
        with self.assertRaisesRegex(Conflict, "dedicated_max_client_required"):
            MAXHTTPTransport(
                "token", client=client, media_hosts={"media.test"}, recipient="123"
            )

    def test_rejection_diagnostics_are_specific_and_redacted(self):
        t, calls = self.make("not_ready")
        events = []
        t.on_event = lambda operation, event: events.append(event)
        with self.assertRaisesRegex(Conflict, "^max_http_rejected$"):
            t.send_pdf("op", "123", b"%PDF-test")
        self.assertEqual(events[-1]["phase"], "send_message")
        self.assertEqual(events[-1]["http_status"], 400)
        self.assertEqual(events[-1]["provider_code"], "attachment.not.ready")
        self.assertNotIn("secret-test-only", json.dumps(events))
        self.assertNotIn("file-token", json.dumps(events))
        self.assertEqual(len(calls), 3)

    def test_diagnostic_failure_stops_before_next_http_operation(self):
        t, calls = self.make()

        def fail(operation, event):
            raise OSError("disk unavailable")

        t.on_event = fail
        with self.assertRaises(OSError):
            t.send_pdf("op", "123", b"%PDF-test")
        self.assertEqual(len(calls), 1)
