import asyncio
import base64
from concurrent.futures import ThreadPoolExecutor
import hashlib
import json
import os
from pathlib import Path
import socket
import ssl
import subprocess
from statistics import median
import sys
import tarfile
import tempfile
import time
import unittest
from unittest.mock import patch

import certifi
import httpx

from agroscan_v7 import budget, operations
from agroscan_v7.commercial import CRM
from agroscan_v7.ingress_bridge import IngressBridge, MAXForwarder
from agroscan_v7.maintenance import backup
from agroscan_v7.max_adapter import MAXAdapter, MockMAX
from agroscan_v7.max_http import MAXHTTPTransport
from agroscan_v7.store import Conflict, Store, canonical
from agroscan_v7.voice import FILES, LocalVoice
import test_commercial as commercial_fixture
import test_intelligent_diagnostics as guided
import test_public_budget as public_fixture


ROOT = Path(__file__).resolve().parents[2]
MAX_EVENT = Path(__file__).parent / "fixtures/max-message.json"
WEBHOOK_SECRET = "synthetic-webhook-secret-for-rc1"
HEADERS = {"X-Max-Bot-Api-Secret": WEBHOOK_SECRET}


class RC1Tests(unittest.TestCase):
    def setUp(self):
        private = self.enterContext(tempfile.TemporaryDirectory())
        self.root = Path(private).resolve()

    def commercial_fixture(self, **policy):
        fixture = commercial_fixture.CommercialTests()
        self.addCleanup(fixture.doCleanups)
        fixture.policy_overrides = policy
        fixture.setUp()
        return fixture

    def test_repeat_round_same_case_same_quota_current_evidence_after_reopen(self):
        fixture = self.commercial_fixture(max_calls=4, case_micro=140_000_000)
        fixture.outputs[0]["missing_evidence"] = ["Нужен дополнительный снимок."]
        fixture.outputs[1]["hypotheses"][0]["confidence"] = "medium"
        case = fixture.accept("initial")
        fixture.advance(case)
        self.assertEqual(fixture.store.inspect(case)["state"], "QUALITY_CLARIFY")
        fixture.outputs = guided.control_outputs()
        fixture.approval()
        fixture.accept("supplement", text=f"/supplement {case}\nПогода: ясно")
        fixture.flow.store = Store(fixture.store.path, now=lambda: fixture.now[0])
        fixture.advance(case)
        self.assertEqual(fixture.store.inspect(case)["state"], "DELIVERY_ACCEPTED")
        self.assertEqual((fixture.crm.charges, fixture.remote.count(), len(fixture.model_calls)), (1, 1, 4))
        self.assertEqual(fixture.store.checkpoint(case, "VALIDATING", cycle=0)["quality_gate"]["status"],
                         "CLARIFY")
        self.assertEqual(fixture.store.checkpoint(case, "VALIDATING")["quality_gate"]["status"], "PASS")
        self.assertEqual(fixture.crm.records[case]["revision"], 2)
        with fixture.store.db() as db:
            self.assertEqual(db.execute("SELECT count(*) FROM cases").fetchone()[0], 1)
            self.assertEqual(db.execute("SELECT count(*) FROM analysis_retries").fetchone()[0], 1)
            self.assertEqual(db.execute("SELECT count(*) FROM provider_calls").fetchone()[0], 4)
        self.assertFalse(fixture.flow.tick(case))

    def test_synthetic_burst_through_single_financial_executor(self):
        fixture = self.commercial_fixture()
        fixture.approval()
        fixture.crm.remaining["org-a"] = 8
        start = time.perf_counter()
        with ThreadPoolExecutor(max_workers=4) as pool:
            events = list(pool.map(lambda number: fixture.post(f"load-{number}"), range(8)))
        self.assertEqual(len({event["event_id"] for event in events}), 8)
        while fixture.receiver.work_once():
            pass
        with fixture.store.db() as db:
            cases = [row[0] for row in db.execute("SELECT id FROM cases")]
        self.assertEqual(len(cases), 8)
        latencies = []
        for case in cases:
            fixture.now[0] += 1
            fixture.advance(case)
            latencies.append(time.perf_counter() - start)
        self.assertEqual((fixture.crm.charges, fixture.remote.count(), len(fixture.model_calls)),
                         (8, 8, 16))
        metrics = operations.overview(fixture.store)["commercial"]
        self.assertEqual(metrics["crm_charged"], 8)
        self.assertEqual(metrics["crm_errors"], [])
        self.assertEqual(metrics["provider_cost"][0]["calls"], 16)
        self.assertGreater(metrics["provider_cost"][0]["reported_micro"], 0)
        self.assertTrue(all(row["status"] == "DELIVERED" for row in fixture.crm.records.values()))
        if os.environ.get("AGROSCAN_RC1_LOAD_EVIDENCE") == "1":
            print(f"RC1_LOAD cases=8 max_ingress_concurrency=4 model_calls=16 "
                  f"elapsed_seconds={latencies[-1]:.3f} median_seconds={median(latencies):.3f}")

    def test_iterative_rounds_use_new_evidence_and_one_quota(self):
        fixture = self.commercial_fixture(max_calls=8, case_micro=310_000_000)
        fixture.outputs[0]["missing_evidence"] = ["Нужен дополнительный снимок."]
        fixture.outputs[1]["hypotheses"][0]["confidence"] = "medium"
        case = fixture.accept("initial")
        fixture.advance(case)
        fixture.accept("unchanged", text=f"/supplement {case}", photos=False)
        fixture.advance(case)
        self.assertEqual(len(fixture.model_calls), 2)
        for mid, text in (("weather", "Погода: ясно"), ("history", "Обработки: десять дней назад"),
                          ("distribution", "Распределение: в низинах")):
            fixture.accept(mid, text=f"/supplement {case}\n{text}", photos=False)
            fixture.advance(case)
            self.assertEqual(fixture.store.checkpoint(case, "VALIDATING")["quality_gate"]["status"], "CLARIFY")
        self.assertEqual((fixture.crm.charges, fixture.remote.count(), len(fixture.model_calls)), (1, 0, 8))
        for index in range(4):
            self.assertEqual(fixture.store.checkpoint(case, "VALIDATING", cycle=index)["quality_gate"]["status"],
                             "CLARIFY")
        context = fixture.store.checkpoint(case, "NORMALIZING")["context"]
        self.assertEqual((context["weather"], context["management_history"], context["field_distribution"]),
                         ("ясно", "десять дней назад", "в низинах"))
        fixture.accept("budget-met", text=f"/supplement {case}\nПогода: прошёл дождь", photos=False)
        fixture.advance(case)
        self.assertEqual(fixture.store.inspect(case)["state"], "QUALITY_PAUSED")
        self.assertEqual((fixture.crm.charges, fixture.remote.count(), len(fixture.model_calls)), (1, 0, 8))

    def test_repeat_budget_remains_cumulative_and_exhaustion_disallows_dispatch(self):
        fixture = self.commercial_fixture(max_calls=4)
        fixture.outputs[0]["missing_evidence"] = ["Нужен дополнительный снимок."]
        fixture.outputs[1]["hypotheses"][0]["confidence"] = "medium"
        case = fixture.accept("initial")
        fixture.advance(case)
        fixture.accept("changed", text=f"/supplement {case}\nПогода: ясно")
        fixture.advance(case)
        self.assertEqual(fixture.store.inspect(case)["state"], "QUALITY_PAUSED")
        self.assertEqual((fixture.crm.charges, fixture.remote.count(), len(fixture.model_calls)), (1, 0, 2))
        with fixture.store.db() as db:
            self.assertEqual(db.execute("SELECT count(*) FROM dispatch_receipts").fetchone()[0], 2)

    def test_existing_public_ledger_requires_pinned_template_upgrade_under_holds(self):
        source = public_fixture.PublicBudgetTests()
        source.setUp()
        self.addCleanup(source.doCleanups)
        previous = "1" * 64
        source.install(template_sha256=previous)
        with source.store.db(write=True) as db:
            db.execute("UPDATE controls SET inference_hold=1,delivery_hold=1")
        with self.assertRaisesRegex(budget.FinancialHold, "public_renewal_template_mismatch"):
            budget.authorize_public_beta(source.store, source.policy, expected_exposure_micro=172947400)
        budget.authorize_public_beta(
            source.store, source.policy, expected_exposure_micro=172947400,
            expected_previous_template_sha256=previous,
        )
        with source.store.db() as db:
            self.assertEqual(tuple(db.execute("SELECT inference_hold,delivery_hold FROM controls").fetchone()), (1, 1))
            self.assertEqual(db.execute("SELECT count(*) FROM public_beta_authority").fetchone()[0], 2)

    def test_v5_backup_then_migrate_v7_keeps_jobs_and_rolls_back_held(self):
        checkout = self.root / "previous"
        checkout.mkdir()
        archive = self.root / "previous.tar"
        with archive.open("wb") as stream:
            # Use the Stage 6–7 tree so that author metadata changes do not break the fixture.
            subprocess.run(
                ["git", "archive", "9fabf408ca3b14f414ca26b0ed2a8f6ec6563250", "agroscan_v7"],
                cwd=ROOT, stdout=stream, check=True,
            )
        with tarfile.open(archive) as tree:
            tree.extractall(checkout, filter="data")
        old_path = self.root / "previous.sqlite"
        seeded = subprocess.run(
            [sys.executable, "-c", """
import sys
from pathlib import Path
from agroscan_v7.store import Store
from agroscan_v7 import budget
from agroscan_v7.fixtures import synthetic_case, transport
from agroscan_v7.pipeline import Pipeline
from agroscan_v7.provider import QwenConfig, QwenProvider

s = Store.create(Path(sys.argv[1]), now=lambda: 1000)
c = s.accept(source='fixture', message_id='one', payload=synthetic_case())
config = QwenConfig()
budget.authorize_offline(s, budget.OfflinePolicy(config.digest, 2000))
pipe = Pipeline(s, QwenProvider(config, transport=transport()))
while pipe.run_once():
    pass
print(c)
""", str(old_path)], cwd=checkout, text=True, capture_output=True, check=True,
            env={**os.environ, "PYTHONPATH": str(checkout)},
        )
        case = seeded.stdout.strip()
        old = Store(old_path, now=lambda: 1000)
        with old.db() as db:
            self.assertEqual(db.execute("PRAGMA user_version").fetchone()[0], 5)
        held = self.root / "held-v5.sqlite"
        backup(old, held, restore=True)
        copy = old.backup(self.root / "candidate.sqlite")
        copy.migrate()
        copy.migrate()
        self.assertEqual(len(copy.inspect(case)["jobs"]), 5)
        with copy.db() as db:
            self.assertEqual(db.execute("PRAGMA user_version").fetchone()[0], 7)
            self.assertEqual(db.execute("SELECT count(*) FROM dispatch_receipts").fetchone()[0], 2)
            self.assertEqual(db.execute("PRAGMA foreign_key_check").fetchall(), [])
        with Store(held).db() as db:
            self.assertEqual(db.execute("PRAGMA user_version").fetchone()[0], 5)
            self.assertEqual(tuple(db.execute("SELECT inference_hold,delivery_hold FROM controls").fetchone()),
                             (1, 1))

    def test_v6_migration_keeps_the_original_repeat_revision(self):
        checkout = self.root / "v6"
        checkout.mkdir()
        packed = self.root / "v6.tar"
        with packed.open("wb") as stream:
            subprocess.run(
                ["git", "archive", "739a51412a37bbf6acc01c7cb00feffb8b41ad6c", "agroscan_v7"],
                cwd=ROOT, stdout=stream, check=True,
            )
        with tarfile.open(packed) as archive:
            archive.extractall(checkout, filter="data")
        original = self.root / "v6.sqlite"
        result = subprocess.run(
            [sys.executable, "-c", """
from pathlib import Path
import sys
from agroscan_v7.fixtures import synthetic_case
from agroscan_v7.store import Store, canonical

s = Store.create(Path(sys.argv[1]), now=lambda: 10)
payload = synthetic_case()
case = s.accept(source='fixture', message_id='v6', payload=payload)
payload["context"]["weather"] = "ясно"
with s.db(write=True) as db:
    db.execute("INSERT INTO intake_revisions VALUES(?,?,?,?,?,?,?)",
               (case, 2, "repeat", "fixture", canonical(payload), "review_pending", "[]"))
    db.execute("INSERT INTO analysis_retries VALUES(?,?,?)", (case, 2, 10))
    job = s._job(db, case, "NORMALIZING", cycle=1)
print(case, job)
""", str(original)], cwd=checkout, env={**os.environ, "PYTHONPATH": str(checkout)},
            text=True, capture_output=True, check=True,
        )
        case, job = result.stdout.split()
        replica = Store(original).backup(self.root / "v7.sqlite")
        replica.migrate()
        replica.migrate()
        self.assertEqual(replica.payload(case, cycle=1)["context"]["weather"], "ясно")
        with replica.db() as db:
            self.assertEqual(db.execute("PRAGMA user_version").fetchone()[0], 7)
            self.assertEqual(db.execute("SELECT id FROM jobs WHERE cycle=1").fetchone()[0], job)
            self.assertEqual(tuple(db.execute("SELECT cycle,revision FROM analysis_retries").fetchone()), (1, 2))
            self.assertEqual(db.execute("PRAGMA foreign_key_check").fetchall(), [])
        with Store(original).db() as db:
            self.assertEqual(db.execute("PRAGMA user_version").fetchone()[0], 6)

    def test_exclusive_routing_preserves_old_owners_and_retry_never_falls_through(self):
        store = Store.create(self.root / "routing.sqlite")
        event = json.loads(MAX_EVENT.read_bytes())
        event["message"]["recipient"]["user_id"] = 90001
        event["message"]["sender"]["user_id"] = 20002
        raw = canonical(event).encode()
        calls = []

        def responder(request):
            calls.append(request.url)
            self.assertEqual(str(request.url), MAXForwarder.URL)
            if len(calls) == 1:
                return httpx.Response(503)
            mid = json.loads(request.content)["message"]["body"]["mid"]
            acknowledged = "previous-event" if len(calls) == 2 else mid
            key = hashlib.sha256(canonical(["90001", acknowledged]).encode()).hexdigest()
            return httpx.Response(200, json={
                "route": "v7", "status": "duplicate", "event_id": key,
            })

        target = httpx.MockTransport(responder)

        def forwarder(enabled):
            return MAXForwarder(IngressBridge(
                store, secret=WEBHOOK_SECRET, pilot_user="10001", enabled=enabled,
                v7_users=["20002"], legacy_users=["30003"], bot_id="90001",
            ), WEBHOOK_SECRET, transport=target)

        self.assertIsNone(asyncio.run(forwarder(True).forward(raw, HEADERS, legacy_owned=True)))
        event["message"]["body"]["mid"] = "after-cutover"
        raw = canonical(event).encode()
        with self.assertRaisesRegex(Conflict, "v7_ingress_retry_required"):
            asyncio.run(forwarder(True).forward(raw, HEADERS))
        with self.assertRaisesRegex(Conflict, "v7_ingress_retry_required"):
            asyncio.run(forwarder(False).forward(raw, HEADERS))
        self.assertEqual(asyncio.run(forwarder(False).forward(raw, HEADERS)), "persisted")
        event["message"]["body"]["mid"] = "after-rollback"
        with self.assertRaisesRegex(Conflict, "v7_ingress_paused"):
            asyncio.run(forwarder(False).forward(canonical(event).encode(), HEADERS))
        self.assertEqual(len(calls), 3)

    def test_crm_production_configuration_has_tls_no_redirect_and_private_token(self):
        key = self.root / "token"
        key.write_text("Z" * 48)
        with self.assertRaisesRegex(Conflict, "crm_credentials_invalid"):
            CRM.for_deployment(key)
        key.chmod(0o600)
        config = self.root / "crm.json"
        document = {"schema": "agro.v7.crm/v1", "endpoint": "https://other.invalid",
                    "token_file": str(key)}
        config.write_text(json.dumps(document))
        config.chmod(0o600)
        with self.assertRaisesRegex(Conflict, "crm_profile_invalid"):
            CRM.from_profile(config)
        document["endpoint"] = "https://agroscan.pro/api/agroscan-v1.php"
        config.write_text(json.dumps(document))
        calls = []

        def responder(request):
            calls.append(request.url)
            self.assertEqual(request.headers["Authorization"], "Bearer " + 48 * "Z")
            return httpx.Response(307, headers={"Location": "https://other.invalid"})

        adapter = CRM.from_profile(config)
        with patch("agroscan_v7.commercial.httpx.HTTPTransport", return_value=httpx.MockTransport(responder)):
            with self.assertRaisesRegex(Conflict, "crm_unavailable"):
                adapter.resolve("1", "2", 1000)
        self.assertEqual([str(u) for u in calls], [
            "https://agroscan.pro/api/agroscan-v1.php?resource=entitlement"
        ])

    def test_isolated_crm_has_explicit_tls_and_private_unix_socket(self):
        token = self.root / "crm-token"
        token.write_text("Z" * 48)
        token.chmod(0o600)
        ca = self.root / "crm-ca.pem"
        end = "-----END CERTIFICATE-----"
        ca.write_text(Path(certifi.where()).read_text().split(end, 1)[0] + end + "\n")
        ca.chmod(0o600)
        profile = self.root / "crm.json"
        profile.touch(mode=0o600)
        endpoint_socket = self.root / "private.sock"
        origin = "https://isolated-crm.test"
        config = {"schema": "agro.v7.crm/v1", "endpoint": origin + "/api/agroscan-v1.php",
                  "token_file": str(token), "tls_ca_file": str(ca), "unix_socket": str(endpoint_socket)}

        def responder(request):
            self.assertEqual(request.url.host, "isolated-crm.test")
            self.assertEqual(request.headers["Authorization"], "Bearer " + "Z" * 48)
            return httpx.Response(200, json={"schema": "agro.v7.crm/v1", "state": "ACTIVE",
                                              "company": "1", "employee": "2", "plan": "FIRST_FREE",
                                              "remaining": 1, "expires_at": None})

        with socket.socket(socket.AF_UNIX) as listener:
            listener.bind(str(endpoint_socket))
            profile.write_text(json.dumps(config))
            adapter = CRM.from_profile(profile, allowed_origin=origin)
            with patch("agroscan_v7.commercial.httpx.HTTPTransport", return_value=httpx.MockTransport(responder)) as transport:
                self.assertEqual(adapter.resolve("1", "2", 1000).remaining, 1)
            args = transport.call_args.kwargs
            self.assertEqual((args["uds"], args["retries"], args["trust_env"]), (str(endpoint_socket), 0, False))
            self.assertTrue(args["verify"].check_hostname)
            self.assertEqual(args["verify"].verify_mode, ssl.CERT_REQUIRED)
            self.assertEqual(len(args["verify"].get_ca_certs()), 1)

            for bad in ({**config, "endpoint": "https://agroscan.pro/api/agroscan-v1.php"},
                        {**config, "unix_socket": str(token)},
                        {**config, "tls_ca_file": str(token)}):
                profile.write_text(json.dumps(bad))
                allowed = "https://agroscan.pro" if bad["endpoint"] != config["endpoint"] else origin
                with self.assertRaisesRegex(Conflict, "crm_profile_invalid"):
                    CRM.from_profile(profile, allowed_origin=allowed)

    def voice_event(self, voice, audio, *, mime="audio/ogg", video=False):
        store = Store.create(self.root / "voice.sqlite")
        remote = MockMAX(self.root / "max.sqlite", {"https://fixtures.invalid/voice": (audio, mime)})
        event = json.loads(MAX_EVENT.read_bytes())
        event["message"]["body"].update(text=None, attachments=[{
            "type": "audio", "payload": {"url": "https://fixtures.invalid/voice"},
        }])
        if video:
            event["message"]["body"]["attachments"].append({
                "type": "video", "payload": {"url": "https://fixtures.invalid/should-not-be-requested"},
            })
        adapter = MAXAdapter(store, remote, webhook_secret=WEBHOOK_SECRET, voice=voice)
        return store, adapter.receive(canonical(event).encode(), HEADERS)

    def test_max_image_cdn_is_exact_https_and_photo_only(self):
        observed = []

        def replies(request):
            observed.append(request)
            if request.url.path == "/redirect":
                return httpx.Response(302, headers={"Location": "https://elsewhere.invalid/a"})
            return httpx.Response(200, headers={"Content-Type": "image/jpeg"}, content=b"jpeg")

        with httpx.Client(transport=httpx.MockTransport(replies), trust_env=False) as client:
            max_api = MAXHTTPTransport("fixture", client=client, recipient="10001", media_hosts={"m.invalid"})
            self.assertEqual(max_api.attachment("https://i.oneme.ru/i?r=example"), (b"jpeg", "image/jpeg"))
            for url in ("https://other.oneme.ru/i", "https://i.oneme.ru.evil.invalid/i",
                        "http://i.oneme.ru/i", "https://i.oneme.ru:8443/i", "https://name@i.oneme.ru/i"):
                with self.subTest(url=url), self.assertRaisesRegex(Conflict, "max_media_origin_denied"):
                    max_api.attachment(url)
            with self.assertRaisesRegex(Conflict, "max_media_origin_denied"):
                max_api.audio("https://i.oneme.ru/i")
            with self.assertRaisesRegex(Conflict, "max_attachment_unavailable"):
                max_api.attachment("https://i.oneme.ru/redirect")
        self.assertEqual([request.method for request in observed], ["GET", "GET"])
        self.assertTrue(all("Authorization" not in request.headers for request in observed))

    def test_voice_http_spoofing_and_transcript_privacy(self):
        transport = httpx.MockTransport(lambda req: httpx.Response(
            200, headers={"Content-Type": "text/html"}, content=b"OggS"
        ))
        with httpx.Client(transport=transport, trust_env=False) as client:
            max_api = MAXHTTPTransport("fixture", client=client, recipient="10001", media_hosts={"m.invalid"})
            with self.assertRaisesRegex(Conflict, "max_media_origin_denied"):
                max_api.audio("https://other.invalid/stream")
            with self.assertRaisesRegex(Conflict, "max_attachment_type"):
                max_api.audio("https://m.invalid/stream")
        with patch.dict("os.environ", {"AGROSCAN_ACCESS_MODE": "open_beta"}):
            calls = []

            def transcript(audio, mime):
                calls.append((audio, mime))
                return "Пятна на листьях."

            store, result = self.voice_event(transcript, b"OggSsynthetic", video=True)
            self.assertEqual(result["status"], "clarify")
            self.assertEqual(calls, [(b"OggSsynthetic", "audio/ogg")])
            with store.db() as db:
                row = db.execute("SELECT payload FROM intake_revisions").fetchone()
                self.assertIn("Пятна", row[0])
                self.assertNotIn(base64.b64encode(b"OggSsynthetic").decode(), row[0])

    def test_transcript_retains_uncertain_text_without_turning_it_into_facts(self):
        from types import SimpleNamespace
        from agroscan_v7.conversation import voice_materials
        from agroscan_v7.voice import from_segments

        speech = from_segments((
            SimpleNamespace(text="Четыре листа. Вчера был дождь.", avg_logprob=-0.3, no_speech_prob=0.1),
            SimpleNamespace(text="Обработка гербицидом", avg_logprob=-1.3, no_speech_prob=0.2),
        ))
        spoken, payload, note = voice_materials(speech)
        self.assertIn("4 листа", spoken)
        self.assertIn("дождь", payload["context"]["weather"])
        self.assertNotIn("management_history", payload["context"])
        self.assertIn("гербицидом", note["text"])
        self.assertEqual(note["unclear"], "management_history")

    def test_actual_russian_voice_pipeline_when_local_fixture_is_installed(self):
        if not (fixture := os.environ.get("AGROSCAN_RC1_VOICE_FIXTURE")):
            self.skipTest("local hashed model and synthetic voice fixture are optional in core CI")
        fixture = Path(fixture).resolve()
        model = fixture / "model"
        # Published pinned synthetic test bundle checksums, never derived from downloaded input.
        hashes = {
            "config.json": "a73a28cdfe1c43ccc7202fa333d1f89c202477271407ae9a7f19afa52039cac8",
            "tokenizer.json": "fb7b63191e9bb045082c79fd742a3106a12c99513ab30df4a0d47fa6cb6fd0ab",  # gitleaks:allow public file SHA-256
            "vocabulary.txt": "34ce3fe1c5041027b3f8d42912270993f986dbc4bb34cf27f951e34a1e453913",
            "model.bin": "dcb76c6586fc06cbdac6dd21f14cfd129cc4cdd9dce19bf4ffa62e59cbe6e6d1",
        }
        self.assertEqual(set(hashes), FILES)
        voice = LocalVoice(model, hashes)
        with self.assertRaisesRegex(Conflict, "voice_unusable"):
            voice(b"OggSbad", "audio/ogg")
        with patch.dict("os.environ", {"AGROSCAN_ACCESS_MODE": "open_beta"}):
            store, result = self.voice_event(voice, (fixture / "voice.ogg").read_bytes())
        self.assertEqual(result["status"], "clarify")
        with store.db() as db:
            text = json.loads(db.execute("SELECT payload FROM intake_revisions").fetchone()[0])["text"].lower()
        self.assertRegex(text, "пятн|листь|пол")
