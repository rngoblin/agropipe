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
            attachment = {"type": "file", "payload": {"token": "file-token"}}
            if mode in ("processed", "wrong_size", "wrong_recipient"):
                attachment = {
                    "type": "file",
                    "filename": "agroscan.pdf",
                    "size": len(b"%PDF-test") if mode != "wrong_size" else 999,
                    "payload": {
                        "url": "https://fd.oneme.ru/test-file",
                        "token": "different-download-token",
                        "fileId": 5848433997,
                    },
                }
            return httpx.Response(
                200,
                json={
                    "message": {
                        "recipient": {
                            "user_id": 456 if mode == "wrong_recipient" else 123
                        },
                        "body": {
                            "mid": "m-1",
                            "attachments": [attachment],
                        },
                    }
                },
            )

        clock = [0.0]

        def sleep(seconds):
            clock[0] += seconds

        t = MAXHTTPTransport(
            "secret-test-only",
            client=httpx.Client(transport=httpx.MockTransport(handler)),
            media_hosts={"media.test"},
            recipient="123",
            clock=lambda: clock[0],
            sleep=sleep,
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

    def test_file_allocator_origin_cannot_be_used_for_media_downloads(self):
        transport, calls = self.make()
        url = "https://fu.oneme.ru/file-upload"
        self.assertEqual(transport._media_url(url, upload=True), url)
        for read in (transport.attachment, transport.audio):
            with self.assertRaisesRegex(Conflict, "max_media_origin_denied"):
                read(url)
        with self.assertRaisesRegex(Conflict, "max_media_origin_denied"):
            transport._media_url("https://fu.oneme.ru.example.test/file-upload", upload=True)
        self.assertEqual(calls, [])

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

    def test_observed_processed_file_ack_and_candidate_id(self):
        for mode in ("processed", "wrong_size", "wrong_recipient"):
            with self.subTest(mode=mode):
                transport, calls = self.make(mode)
                events = []
                transport.on_event = lambda _, event: events.append(event)
                if mode == "processed":
                    transport.send_pdf("op", "123", b"%PDF-test")
                    self.assertEqual(transport.receipt("op")["mid"], "m-1")
                else:
                    with self.assertRaises(Conflict):
                        transport.send_pdf("op", "123", b"%PDF-test")
                    with self.assertRaises(Conflict):
                        transport.receipt("op")
                self.assertEqual(
                    [
                        e["message_id"]
                        for e in events
                        if e["category"] == "message_identified"
                    ],
                    ["m-1"],
                )
                self.assertEqual(sum(r.url.path == "/messages" for r in calls), 1)
                with self.assertRaises(Conflict):
                    transport.send_pdf("op", "123", b"%PDF-test")

    def test_processing_delay_backoff_before_single_send(self):
        t, calls = self.make()
        now = [0.0]
        waits = []
        events = []
        uploads = []
        t.clock = lambda: now[0]

        def sleep(seconds):
            self.assertFalse(any(r.url.path == "/messages" for r in calls))
            waits.append(seconds)
            now[0] += seconds

        t.sleep = sleep
        t.on_upload = lambda *args: uploads.append(args)
        t.on_event = lambda _, event: events.append(event)
        t.send_pdf("op", "123", b"%PDF-test")
        self.assertEqual(waits, [1, 2, 4, 3])
        self.assertEqual(len(uploads), 1)
        self.assertEqual(sum(r.url.path == "/messages" for r in calls), 1)
        self.assertEqual(sum(r.url.host == "media.test" for r in calls), 1)
        categories = [e["category"] for e in events]
        self.assertLess(
            categories.index("processing_wait_complete_unverified"),
            categories.index("send_started"),
        )
        self.assertNotIn("ready", categories)

    def test_readiness_timeout_never_sends_or_reuploads(self):
        t, calls = self.make()
        now = [0.0]
        t.clock = lambda: now[0]
        t.sleep = lambda _: now.__setitem__(0, 31.0)
        with self.assertRaisesRegex(Conflict, "max_readiness_timeout"):
            t.send_pdf("op", "123", b"%PDF-test")
        self.assertEqual(len(calls), 2)
        with self.assertRaises(Conflict):
            t.send_pdf("op", "123", b"%PDF-test")
        self.assertEqual(len(calls), 2)

    def test_readiness_checkpoint_failure_never_sends(self):
        t, calls = self.make()

        def event(_, value):
            if value["category"] == "processing_wait_complete_unverified":
                raise OSError("disk failure")

        t.on_event = event
        with self.assertRaises(OSError):
            t.send_pdf("op", "123", b"%PDF-test")
        self.assertEqual(len(calls), 2)

    def test_readiness_settings_reject_unbounded_or_zero_delay(self):
        for settings in (
            {"settle_seconds": 0},
            {"readiness_timeout": 10},
            {"readiness_timeout": 46},
            {"initial_backoff": float("nan")},
        ):
            with self.assertRaises(Conflict):
                MAXHTTPTransport(
                    "test",
                    client=httpx.Client(),
                    media_hosts={"media.test"},
                    recipient="123",
                    **settings,
                )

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
