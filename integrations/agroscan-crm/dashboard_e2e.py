"""Existing V7 dashboard with an isolated PHP/MySQL CRM and simulated MAX/Qwen."""

import hashlib
from pathlib import Path
import secrets
import ssl
import time

import httpx
from fastapi.testclient import TestClient

from agroscan_v7 import commercial, dashboard, dashboard_crm, lifecycle
from test_commercial import CommercialTests

ORIGIN = "https://isolated-crm.test"
BOT = "90001"
USER = "10001"
DASH = "https://dashboard.test"


def run():
    fixture = CommercialTests()
    fixture.setUp()
    try:
        with httpx.Client(verify=ssl.create_default_context(cafile="/tls/cert.pem"),
                          timeout=12, trust_env=False) as wire:
            def php(token_file):
                token = Path(token_file).read_text().strip()

                def forward(request):
                    response = wire.request(request.method, ORIGIN + request.url.raw_path.decode(),
                                            headers={"Authorization": "Bearer " + token, "Content-Type": "application/json",
                                                     **({"Idempotency-Key": request.headers["Idempotency-Key"]}
                                                        if "Idempotency-Key" in request.headers else {})},
                                            content=request.content)
                    return httpx.Response(response.status_code, content=response.content, headers=response.headers)

                return httpx.MockTransport(forward)

            fixture.bridge._transport = php("/secrets/machine")
            management = dashboard_crm.Management(php("/secrets/dashboard"))
            owners = [lifecycle.Actor("owner-one", "admin"), lifecycle.Actor("owner-two", "admin")]
            operator = lifecycle.Actor("test-operator", "operator")
            tokens = [secrets.token_urlsafe(34) for _ in range(3)]
            app = dashboard.create_app(fixture.store, None, dict(zip(tokens, (*owners, operator))),
                                       management=management, runtime_crm=fixture.bridge, bot=BOT, public_origin=DASH)
            panel = TestClient(app, base_url=DASH)
            headers = [{"Authorization": "Bearer " + t} for t in tokens]

            def call(action, *, owner=0, status=200, **values):
                if action in dashboard_crm.WRITE_FIELDS and "request_id" not in values:
                    values["request_id"] = secrets.token_hex(16)
                reply = panel.post("/api/clients", headers=headers[owner], json={"action": action, **values})
                assert reply.status_code == status, (action, status, reply.status_code, reply.text)
                return reply.json() if status == 200 else None

            assert panel.get("/api/status").status_code == 401
            assert panel.post("/api/clients", headers=headers[2], json={"action": "directory"}).status_code == 409
            assert panel.post("/api/clients", headers={**headers[0], "Origin": "https://other.invalid"},
                              json={"action": "directory"}).status_code == 403
            assert panel.post("/api/command", headers=headers[0],
                              json={"command": "hold", "kind": "inference", "enabled": False}).status_code == 409
            before = call("metrics")["metrics"]
            assert call("directory")["plans"]
            creation_key = secrets.token_hex(16)
            values = {"company_name": "Хозяйство тестовое", "name": "Основной контакт", "request_id": creation_key}
            company = call("create_company", **values)["company"]
            assert call("create_company", **values)["company"] == company
            call("create_company", status=409, **{**values, "name": "Другие данные"})
            second = call("create_company", owner=1, company_name="Независимая компания", name="Контакт")["company"]
            employee = call("employee", company=company, name="Сотрудник", max_user=USER)["employee"]
            call("employee", company=second, name="Чужой сотрудник", max_user=USER, status=409)
            call("employee", company=company, name="Попытка смены MAX", employee=employee, max_user="10009", status=409)
            call("employee", company=second, name="Недопустимый владелец", max_user="10010", technical=True, status=409)
            contact = call("employee", company=company, name="Контакт без MAX")["employee"]
            call("employee", company=company, employee=contact, name="Контакт с MAX", max_user="10011")
            assert fixture.bridge.resolve(BOT, USER, fixture.now[0]).remaining == 1

            fixture.approval()
            first = fixture.accept("dashboard-first", subject=int(USER))
            fixture.advance(first)
            assert fixture.store.inspect(first)["state"] == "DELIVERY_ACCEPTED"
            assert fixture.remote.count() == 1
            assert fixture.bridge.resolve(BOT, USER, fixture.now[0]).remaining == 0
            assert fixture.accept("dashboard-no-quota", subject=int(USER)) is None
            detail = panel.get("/api/cases/" + first, headers=headers[0]).json()
            assert detail["crm"]["charged"] == 1 and detail["deliveries"][0]["receipt"]
            report = detail["reports"][0]
            contents = panel.get("/api/reports/" + report["id"], headers=headers[0]).content
            assert hashlib.sha256(contents).hexdigest() == report["digest"]
            assert panel.get("/api/reports/" + report["id"]).status_code == 401
            assert panel.get("/api/cases/" + first + "/photos/archive-1", headers=headers[0]).status_code == 200

            invoice = call("assign_plan", company=company, plan="MONTH", reference="TEST-MONTH-001")["payment"]
            assert not fixture.bridge.resolve(BOT, USER, fixture.now[0]).can_start
            call("confirm_payment", company=second, payment=invoice, received=True, status=409)
            key = secrets.token_hex(16)
            call("confirm_payment", company=company, payment=invoice, received=True, request_id=key, owner=1)
            call("confirm_payment", company=company, payment=invoice, received=True, request_id=key, owner=1)
            assert fixture.bridge.resolve(BOT, USER, fixture.now[0]).remaining == 15

            paid = fixture.accept("dashboard-paid", subject=int(USER))
            fixture.advance(paid)
            assert fixture.store.inspect(paid)["state"] == "DELIVERY_ACCEPTED"
            assert fixture.post("dashboard-paid", subject=int(USER))["status"] == "duplicate"
            assert fixture.remote.count() == 2 and len(fixture.model_calls) == 4
            company_data = call("company", company=company)
            assert {case["id"] for case in company_data["cases"]} == {first, paid}
            assert not call("company", company=second)["cases"]
            assert company_data["entitlement"]["used"] == 2 and company_data["entitlement"]["remaining"] == 14
            old = next(p for p in company_data["payments"] if str(p["id"]) == invoice)
            assert int(old["used_cases"]) == 1
            call("update_allowance", company=company, payment=invoice, quota=0,
                 expires_at=int(time.time())+600, status=409)

            renewal = call("assign_plan", company=company, plan="MONTH", reference="TEST-MONTH-002",
                           renewal=True)["payment"]
            call("confirm_payment", company=company, payment=renewal, received=True)
            data = call("company", company=company)
            extension = next(p for p in data["payments"] if str(p["id"]) == renewal)
            assert extension["period_start"] == old["expires_at"] and extension["expires_at"] > old["expires_at"]
            assert fixture.bridge.resolve(BOT, USER, fixture.now[0]).remaining == 14

            call("employee_access", company=company, employee=employee, enabled=False)
            fixture.post("dashboard-revoked", subject=int(USER), status=403)
            call("employee_access", company=company, employee=employee, enabled=True)
            call("company_access", company=company, enabled=False)
            fixture.post("dashboard-company-revoked", subject=int(USER), status=403)
            call("company_access", company=company, enabled=True)
            assert fixture.bridge.resolve(BOT, USER, fixture.now[0]).can_start
            tech = call("employee", company=second, name="Владелец", max_user="90002", technical=True)["employee"]
            auth = fixture.bridge.resolve(BOT, "90002", fixture.now[0])
            assert auth.plan == "TECHNICAL" and auth.unlimited and auth.remaining == 0
            assert call("company", company=second)["entitlement"]["used"] == 0
            technical_case = fixture.accept("dashboard-technical", subject=90002)
            fixture.advance(technical_case)
            assert fixture.store.inspect(technical_case)["state"] == "DELIVERY_ACCEPTED"
            assert call("company", company=second)["entitlement"]["used"] == 0
            call("employee_access", company=second, employee=tech, enabled=False)
            call("grant_trial", company=second, plan="TEST", quota=3, expires_at=int(time.time())+3600)
            assert call("company", company=second)["entitlement"]["remaining"] == 4
            metrics = call("metrics")
            assert metrics["metrics"]["revenue_kopeks"] - before["revenue_kopeks"] == 2 * 4_499_000
            assert metrics["metrics"]["converted_companies"] - before["converted_companies"] == 1
            assert metrics["finance"].get("revenue_minus_ai_micro") is None
            # This tariff is seeded only in the isolated acceptance fixture.
            if any(row["code"] == "DASH_UNLIMITED" for row in call("directory")["plans"]):
                unlimited_company = call("create_company", company_name="Безлимит. Тест", name="Контакт")["company"]
                call("employee", company=unlimited_company, name="Сотрудник", max_user="10031")
                record = call("assign_plan", company=unlimited_company, plan="DASH_UNLIMITED",
                              reference="TEST-UNLIMITED-001")["payment"]
                call("confirm_payment", company=unlimited_company, payment=record, received=True)
                first_unlimited = fixture.accept("dashboard-unlimited-free", subject=10031)
                fixture.advance(first_unlimited)
                next_unlimited = fixture.accept("dashboard-unlimited-paid", subject=10031)
                fixture.advance(next_unlimited)
                assert fixture.store.inspect(next_unlimited)["state"] == "DELIVERY_ACCEPTED"
                entitlement = fixture.bridge.resolve(BOT, "10031", fixture.now[0])
                assert entitlement.unlimited and entitlement.can_start and entitlement.remaining == 0
                paid_row = call("company", company=unlimited_company)["payments"][0]
                assert int(paid_row["used_cases"]) == 0
                print("PASS unlimited tariff and owner access preserve quota accounting")
            audit = panel.get("/api/audit", headers=headers[0]).json()
            assert {row["actor"] for row in audit if row["action"].startswith("CRM_ADMIN_")} == {"owner-one", "owner-two"}
            print("PASS Dashboard / CRM, MAX and Qwen simulated: trial PDF, exhausted quota, payment, paid PDF, renewal, isolation, revocation, audit")
    finally:
        fixture.doCleanups()


if __name__ == "__main__":
    run()
