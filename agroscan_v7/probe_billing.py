"""Read-only comparison of a probe with owner-supplied billing evidence.

A local statement is not authenticated provider access. Never marks reconciliation
verified, releases exposure or authorizes another dispatch.
"""

import argparse
import hashlib
import json
from pathlib import Path
import re
import sqlite3
from .probe import PROBE_APP_ID, ProbeHold
from .provider import strict_json
from .store import canonical


def compare(ledger, evidence):
    ledger = Path(ledger)
    if (
        not ledger.is_absolute()
        or ledger.is_symlink()
        or not ledger.is_file()
        or ledger.stat().st_mode & 0o077
        or any(p.is_symlink() for p in ledger.parents)
        or ledger.parent.stat().st_mode & 0o077
    ):
        raise ProbeHold("private_ledger_required")
    required = {
        "schema",
        "attempt_id",
        "request_sha256",
        "provider_id",
        "currency",
        "billed_micro",
        "billing_record_sha256",
        "attested_by",
    }
    if (
        not isinstance(evidence, dict)
        or set(evidence) != required
        or evidence["schema"] != "agro.v7.probe-billing-evidence/v1"
    ):
        raise ProbeHold("billing_evidence_schema")
    if (
        evidence["currency"] not in ("USD", "RUB")
        or type(evidence["billed_micro"]) is not int
        or evidence["billed_micro"] < 0
        or any(
            not isinstance(evidence[k], str)
            or not evidence[k].strip()
            or len(evidence[k]) > 160
            for k in (
                "attempt_id",
                "request_sha256",
                "provider_id",
                "billing_record_sha256",
                "attested_by",
            )
        )
        or not re.fullmatch(r"[0-9a-f]{64}", evidence["billing_record_sha256"])
    ):
        raise ProbeHold("billing_evidence_fields")
    with sqlite3.connect(ledger.as_uri() + "?mode=ro", uri=True) as db:
        db.row_factory = sqlite3.Row
        if (
            db.execute("PRAGMA application_id").fetchone()[0] != PROBE_APP_ID
            or db.execute("PRAGMA user_version").fetchone()[0] != 2
        ):
            raise ProbeHold("unsupported_probe_ledger")
        authority = strict_json(
            db.execute("SELECT document FROM authority WHERE id=1").fetchone()[0]
        )
        currency = authority.get("currency", "USD")
        if evidence["currency"] != currency:
            raise ProbeHold("billing_currency_mismatch")
        attempt = db.execute("SELECT * FROM attempt").fetchone()
        record = db.execute("SELECT * FROM probe").fetchone()
    if (
        not attempt
        or not record
        or evidence["attempt_id"] != attempt["attempt_id"]
        or evidence["request_sha256"] != attempt["request_hash"]
    ):
        raise ProbeHold("billing_attempt_mismatch")
    result = strict_json(record["result"]) if record["result"] else {}
    calculated = result.get("reported_micro")
    identity = (
        bool(result.get("request_id"))
        and result["request_id"] == evidence["provider_id"]
    )
    return {
        "schema": "agro.v7.probe-billing-review/v1",
        "currency": currency,
        "ledger_state": record["state"],
        "reserved_micro": record["reserved_micro"],
        "usage_calculated_micro": calculated,
        "statement_charge_micro": evidence["billed_micro"],
        "provider_id_matches": identity,
        "amount_difference_micro": evidence["billed_micro"] - calculated
        if calculated is not None
        else None,
        "retained_exposure_micro": max(
            record["reserved_micro"], calculated or 0, evidence["billed_micro"]
        ),
        "requires_review": not identity
        or calculated != evidence["billed_micro"]
        or record["state"] != "REPORTED",
        "statement_sha256": hashlib.sha256(canonical(evidence).encode()).hexdigest(),
        "externally_verified": False,
        "billing_status": "UNRECONCILED",
        "ledger_changed": False,
        "live_hold": True,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--ledger", type=Path, required=True)
    parser.add_argument("--evidence", type=Path, required=True)
    args = parser.parse_args()
    try:
        if args.evidence.stat().st_size > 16000:
            raise ProbeHold("billing_evidence_size")
        result = compare(args.ledger, strict_json(args.evidence.read_bytes()))
    except (ValueError, OSError, sqlite3.Error):
        parser.exit(
            2,
            "Billing comparison refused; verify private ledger and statement identity.\n",
        )
    print(json.dumps(result, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
