"""V7 RC1 against the isolated PHP fixture, with simulated model and MAX."""

import hashlib
import re

import httpx

from contract_e2e import AUTH, ORIGIN, expect
from agroscan_v7 import quality
from test_commercial import CommercialTests
from test_intelligent_diagnostics import control_outputs


def run():
    fixture = CommercialTests()
    fixture.policy_overrides = {"max_calls": 4, "case_micro": 140_000_000}
    try:
        fixture.setUp()
        with httpx.Client(trust_env=False, timeout=15) as web:
            synchronized = []

            def php(request):
                headers = {**AUTH, "Content-Type": "application/json"}
                if key := request.headers.get("Idempotency-Key"):
                    headers["Idempotency-Key"] = key
                reply = web.request(request.method, ORIGIN + request.url.raw_path.decode("ascii"),
                                    content=request.content, headers=headers)
                if request.method == "PUT" and reply.status_code == 200:
                    synchronized.append(reply.json())
                return httpx.Response(reply.status_code, content=reply.content)

            fixture.bridge._transport = httpx.MockTransport(php)
            member = fixture.bridge.resolve("90001", "20002", fixture.now[0])
            assert member.remaining == 1
            fixture.outputs[0]["missing_evidence"] = ["Нужен дополнительный снимок."]
            fixture.outputs[1]["hypotheses"][0]["confidence"] = "medium"
            case = fixture.accept("rc1-real-crm", subject=20002)
            fixture.advance(case)
            assert fixture.store.inspect(case)["state"] == "QUALITY_CLARIFY"
            assert fixture.bridge.resolve("90001", "20002", fixture.now[0]).remaining == 0
            fixture.outputs = control_outputs()
            fixture.approval()
            fixture.accept("rc1-supplement", subject=20002,
                           text=f"/supplement {case}\nПогода: ясно")
            fixture.advance(case)
            assert fixture.store.inspect(case)["state"] == "DELIVERY_ACCEPTED"
            assert fixture.crm.charges == 0 and len(fixture.model_calls) == 4 and fixture.remote.count() == 1
            assert len({ack["case"] for ack in synchronized}) == 1 and synchronized[-1]["charged"] is True
            assert fixture.bridge.resolve("90001", "20002", fixture.now[0]).remaining == 0
            case_url = ORIGIN + "/admin/"
            csrf_form = expect(web.get(case_url + "?page=login"), 200).text
            csrf = re.search(r'name="csrf" value="([a-f0-9]+)"', csrf_form)[1]
            expect(web.post(case_url + "?page=login", data={
                "email": "owner@example.invalid", "password": "synthetic-crm-fixture-password", "csrf": csrf,
            }), 303)
            remote_case = synchronized[-1]["case"]
            pdf = expect(web.get(case_url + f"?page=v7_pdf&id={remote_case}"), 200).content
            with fixture.store.db() as db:
                report_id, digest = db.execute("SELECT id,digest FROM reports WHERE case_id=?", (case,)).fetchone()
                assert quality.require_report(db, report_id)["quality_gate"]["status"] == "PASS"
            assert hashlib.sha256(pdf).hexdigest() == digest
            print("PASS MAX → PHP/MySQL CRM → model mock → CLARIFY → MAX → PASS → PDF → MAX ACK → CRM")
    finally:
        fixture.doCleanups()


if __name__ == "__main__":
    run()
