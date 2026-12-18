"""Phone onboarding with disposable PHP/MySQL data and no MAX or model traffic."""

from concurrent.futures import ThreadPoolExecutor
import secrets
import time

import httpx
from fastapi.testclient import TestClient

from agroscan_v7 import commercial, dashboard, dashboard_crm, lifecycle
from test_commercial import CommercialTests


CRM = "http://agro-v7-phone-php:8080"
BOT = "90001"
MACHINE, ADMIN = "T" * 48, "D" * 48


def run():
    fixture = CommercialTests()
    fixture.setUp()
    try:
        with httpx.Client(timeout=12, trust_env=False) as wire:
            def php(token):
                def request(req):
                    return wire.request(req.method, CRM + req.url.raw_path.decode(), content=req.content,
                                        headers={"Authorization": "Bearer " + token,
                                                 "Content-Type": "application/json"})
                return httpx.MockTransport(request)

            bridge = commercial.CRM(php(MACHINE))
            dash_token = secrets.token_urlsafe(34)
            accounts = {dash_token: lifecycle.Actor("owner-one", "admin"),
                        secrets.token_urlsafe(34): lifecycle.Actor("owner-two", "admin")}
            app = dashboard.create_app(fixture.store, None, accounts,
                                       management=dashboard_crm.Management(php(ADMIN)), runtime_crm=bridge, bot=BOT,
                                       public_origin="https://dashboard.test")
            panel = TestClient(app, base_url="https://dashboard.test", headers={"Authorization": "Bearer " + dash_token})

            def call(action, expected=200, **values):
                if action in dashboard_crm.WRITE_FIELDS:
                    values.setdefault("request_id", secrets.token_hex(16))
                reply = panel.post("/api/clients", json={"action": action, **values})
                assert reply.status_code == expected, (action, expected, reply.status_code, reply.text)
                return reply.json() if expected == 200 else None

            def link(user, phone, *, token=MACHINE, bot=BOT, **extra):
                return wire.post(CRM + commercial.CRM_PATH, params={"resource": "phone-link"},
                                 json={"schema": commercial.VERSION, "bot": bot, "max_user": user,
                                       "phone": phone, **extra}, headers={"Authorization": "Bearer " + token})

            def links(company, phone, user):
                result = link(user, phone)
                assert result.status_code == 200, result.status_code
                body = result.json()
                assert body["company"] == company
                assert link(user, phone).json() == body
                assert link(str(int(user) + 1), phone).status_code == 403
                return bridge.resolve(BOT, user, time.time())

            creation = {"name": "New contact", "company_name": "New fixture", "phone": "8 (202) 555-0170",
                        "request_id": secrets.token_hex(16)}
            new = call("create_company", **creation)
            assert new == call("create_company", **creation) and new["phone_pending"]
            company = new["company"]
            invite = call("company", company=company)["members"][0]
            assert invite["max_user"] is None and invite["v7_route"] == "awaiting_phone"
            call("create_company", 409, **{**creation, "request_id": secrets.token_hex(16), "phone": "+72025550170"})
            call("create_company", 409, name="Duplicate", company_name="Duplicate", phone="+72025550182")
            call("create_company", 409, name="Invalid", company_name="Invalid", phone="invalid")
            plan = {"company": company, "name": "New contact", "phone": "+72025550170", "kind": "trial",
                    "plan": "TEST", "quota": 2, "expires_at": int(time.time()) + 86400,
                    "request_id": secrets.token_hex(16)}
            with_plan = call("provision_phone", **plan)
            assert with_plan == call("provision_phone", **plan) and with_plan["employee"] == new["employee"]
            assert link("44001", "+72025550170", token=ADMIN).status_code == 401
            assert link("44001", "+72025550170", bot="90002").status_code == 403
            assert link("44001", "+72025550170", company="202").status_code == 403
            assert link("44001", "+72025550189").status_code == 403
            assert links(company, "+72025550170", "44001").remaining == 3
            assert len(call("company", company=company)["payments"]) == 1

            before = call("company", company="202")
            assert links("202", "+72025550182", "20002").employee == "3"
            after = call("company", company="202")
            assert before["members"] == after["members"] and before["entitlement"] == after["entitlement"]

            before = call("company", company="101")
            call("provision_phone", 409, company="101", name="Possible duplicate", phone="+72025550183", kind="existing")
            provision = call("provision_phone", company="101", name="Another employee", phone="+72025550184", kind="existing")
            assert link("20002", "+72025550184").status_code == 403
            with ThreadPoolExecutor() as pool:
                races = list(pool.map(lambda user: (user, link(user, "+72025550184").status_code), ("44003", "44004")))
            winners = [user for user, status in races if status == 200]
            assert len(winners) == 1, races
            loser, _ = next(pair for pair in races if pair[0] != winners[0])
            assert link(loser, "+72025550184").status_code == 403
            after = call("company", company="101")
            assert before["payments"] == after["payments"] and before["entitlement"] == after["entitlement"]
            assert after["entitlement"]["used"] == 1 and after["entitlement"]["remaining"] == 1
            call("employee_access", company="101", employee=provision["employee"], enabled=False)
            assert link(winners[0], "+72025550184").status_code == 403
            assert link(loser, "+72025550184").status_code == 403
            before_paid_entitlement = call("company", company="202")["entitlement"]
            invoice = call("provision_phone", company="202", name="Existing employee", phone="+72025550182",
                           kind="paid", plan="MONTH", reference="PHONE-FIXTURE-INVOICE")
            paid = call("company", company="202")
            assert paid["payments"][0]["status"] == "PENDING" and str(paid["payments"][0]["id"]) == invoice["payment"]
            assert paid["entitlement"] == before_paid_entitlement
            # Separate employee identities share the same company entitlement.
            assert call("company", company="101")["company"]["v7_category"] == "commercial"
            assert call("company", company=company)["company"]["v7_category"] == "test"
            employee = call("employee", company=company, name="Field inspector", phone="8 (202) 555-0191")
            second = links(company, "+72025550191", "44010")
            assert second.remaining == 3 and second.employee == employee["employee"]
            for query in ("Field inspector", "8 (202) 555-0191", "+72025550170", "New fixture"):
                assert company in [str(item["id"]) for item in call("directory", query=query)["companies"]]
            call("employee", 409, company=company, name="Duplicate", phone="+72025550191")
            call("employee", 409, company="202", name="Duplicate identity", max_user="44010")
            call("employee", company=company, employee=employee["employee"], name="Updated inspector",
                 phone="+72025550191", max_user="44010")
            call("employee_access", company=company, employee=employee["employee"], enabled=False)
            assert link("44010", "+72025550191").status_code == 403
            assert bridge.resolve(BOT, "44001", time.time()).remaining == 3
            current = call("company", company=company)
            call("archive_company", 409, company="101")
            call("archive_company", company=company)
            archived = call("company", company=company)
            assert archived["company"]["v7_category"] == "archived" and not archived["company"]["enabled"]
            assert archived["payments"] == current["payments"] and archived["entitlement"] == current["entitlement"]
            assert [m["active"] for m in archived["members"]] == [m["active"] for m in current["members"]]
            assert link("44001", "+72025550170").status_code == 403
            call("company_access", 409, company=company, enabled=True)
            call("employee", 409, company=company, name="Archived", phone="+72025550192")
            call("restore_company", company=company)
            assert not call("company", company=company)["company"]["enabled"]
            call("company_access", company=company, enabled=True)
            assert bridge.resolve(BOT, "44001", time.time()).remaining == 3
            assert link("44010", "+72025550191").status_code == 403
            call("company_category", company=company, category="internal")
            assert call("company", company=company)["company"]["v7_category"] == "internal"
            print("PASS company categories, contact/employee search, duplicate prevention, archive and shared quota")
            print("PASS phone onboarding, tariff and quota preservation, bound and unbound clients, competing claims and revocation")
    finally:
        fixture.doCleanups()


if __name__ == "__main__":
    run()
