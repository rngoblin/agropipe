"""Reproduce the PHP/MySQL contract on the isolated Docker fixture in README.md."""

import base64
import hashlib
import json
import re
from concurrent.futures import ThreadPoolExecutor

import httpx
from weasyprint import HTML


ORIGIN = "http://agro-v7-stage67-http:8080"
ENDPOINT = ORIGIN + "/api/agroscan-v1.php"
SCHEMA = "agro.v7.crm/v1"
AUTH = {"Authorization": "Bearer " + 48 * "T"}
MAIN = {"schema": SCHEMA, "bot": "90001", "max_user": "10001"}


def expect(response, status):
    assert response.status_code == status, (status, response.status_code)
    return response


def run():
    with httpx.Client(trust_env=False, timeout=15) as web:
        entitlement = ENDPOINT + "?resource=entitlement"
        expect(web.post(entitlement, json=MAIN), 401)
        expect(web.post(entitlement, headers=AUTH, json={**MAIN, "max_user": "40004"}), 403)
        expect(web.post(entitlement, headers=AUTH, json={**MAIN, "max_user": "30003"}), 403)
        expect(web.post(entitlement, headers=AUTH, json={**MAIN, "max_user": "50005"}), 403)
        member = expect(web.post(entitlement, headers=AUTH, json=MAIN), 200).json()
        assert (member["plan"], member["remaining"]) == ("FIRST_FREE", 3)
        binding = {**MAIN, "company": member["company"], "employee": member["employee"]}

        def update(key, seq, state, *, charge=True, revision=2, status=200, identity=binding, **extra):
            return expect(web.put(
                ENDPOINT, params={"resource": "case", "key": key},
                headers={**AUTH, "Idempotency-Key": f"{key}:{seq}"},
                content=json.dumps({
                    **identity, "sequence": seq, "revision": revision, "status": state,
                    "charge": charge, **extra,
                }),
            ), status)

        # Match the production bridge's application/json wire format without ambient cookies.
        web.headers["Content-Type"] = "application/json"
        case = "a" * 32
        draft = update(case, 1, "CLARIFY", charge=False, revision=1).json()
        remote_id = draft["case"]
        assert draft["charged"] is False
        assert expect(web.post(entitlement, headers=AUTH, json=MAIN), 200).json()["remaining"] == 3
        first = update(case, 2, "RUNNING").json()
        assert first["charged"] is True and first["case"] == remote_id
        assert update(case, 2, "RUNNING").json() == first
        update(case, 2, "HOLD", status=409)
        update(case, 4, "AWAITING_AUTHORITY", status=409)
        note = {"id": "f" * 64, "text": "Семь листьев. <b>Тестовая запись</b>",
                "fields": {"crop": "corn", "growth_stage": "7 листьев"}, "unclear": "weather"}
        update(case, 3, "AWAITING_AUTHORITY", voice_notes=[note])
        update(case, 3, "AWAITING_AUTHORITY", voice_notes=[note])
        update(case, 4, "AWAITING_AUTHORITY", status=409, voice_notes=[{**note, "text": "Подмена"}])
        for user in ("10002", "20002"):
            other_max = {**MAIN, "max_user": user}
            other = expect(web.post(entitlement, headers=AUTH, json=other_max), 200).json()
            update(case, 4, "HOLD", status=403, identity={
                **other_max, "company": other["company"], "employee": other["employee"],
            })
        pdf = HTML(string="<p>Synthetic AGROSCAN report</p>").write_pdf()
        report = {"id": "d" * 32, "sha256": hashlib.sha256(pdf).hexdigest(),
                  "pdf_base64": base64.b64encode(pdf).decode()}
        update(case, 4, "DELIVERED", status=400, report={**report, "sha256": "0" * 64})
        delivered = update(case, 4, "DELIVERED", report=report).json()
        assert update(case, 4, "DELIVERED", report=report).json() == delivered
        update(case, 5, "HOLD", status=409)
        assert expect(web.post(entitlement, headers=AUTH, json=MAIN), 200).json()["remaining"] == 2

        # Two copies of the same request consume one paid slot in the real CRM.
        with ThreadPoolExecutor(max_workers=2) as pool:
            results = list(pool.map(lambda _: update("b" * 32, 1, "RUNNING").json(), range(2)))
        assert results[0] == results[1]
        assert expect(web.post(entitlement, headers=AUTH, json=MAIN), 200).json()["remaining"] == 1

        path = ORIGIN + "/admin/"
        pdf_url = path + f"?page=v7_pdf&id={remote_id}"
        expect(web.get(pdf_url), 303)

        def login(email):
            web.cookies.clear()
            form = expect(web.get(path + "?page=login"), 200).text
            csrf = re.search(r'name="csrf" value="([a-f0-9]+)"', form)[1]
            expect(web.post(path + "?page=login", data={
                "email": email, "password": "synthetic-crm-fixture-password", "csrf": csrf,
            }, headers={"Content-Type": "application/x-www-form-urlencoded"}), 303)

        login("manager@example.invalid")
        expect(web.get(pdf_url), 403)
        login("owner@example.invalid")
        page = expect(web.get(path + f"?page=case&id={remote_id}"), 200).text
        assert f"?page=v7_pdf&id={remote_id}" in page
        assert page.count("Тестовая запись") == 1
        assert "Голосовые сообщения" in page and "&lt;b&gt;Тестовая запись&lt;/b&gt;" in page
        assert expect(web.get(pdf_url), 200).content == pdf

        # The existing CRM form and the integration use the same paid counter.
        csrf = re.search(r'name="csrf" value="([a-f0-9]+)"', page)[1]
        expect(web.post(path, data={
            "action": "case_create", "csrf": csrf, "title": "Synthetic manual case",
            "client_id": member["company"], "creation_key": "e" * 64,
        }, headers={"Content-Type": "application/x-www-form-urlencoded"}), 303)
        assert expect(web.post(entitlement, headers=AUTH, json=MAIN), 200).json()["remaining"] == 0
        update("c" * 32, 1, "RUNNING", status=422)
    print("PASS PHP/MySQL contract, idempotency, shared quota, tenant boundaries and private PDF")


if __name__ == "__main__":
    run()
