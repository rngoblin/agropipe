"""Read-only, signed B evidence for one rejected first-case reasoning job.

This never submits, reconciles, cancels, or reserves a provider job.  A missing
B record is useful only together with the A HTTP-400 evidence and the ordering
of ServerBService.handle: registration and budget claim precede SDK dispatch.
"""
from __future__ import annotations

import argparse
import ast
from datetime import date, datetime, timedelta, timezone
import hashlib
import hmac
import json
import os
from pathlib import Path
import re
import sqlite3
import stat

from .first_case_budget import (CALCULATION_ID, PROTECTED_CASE_ID,
                                CaseBudget, case_correlation)
from .first_case_recovery import _read_operator_file
from .security import canonical_json_bytes
from state_atomicity import atomic_write_json


SCHEMA = "agro.first-case-reasoning-b-rejection-proof/v1.0"
OLD_JOB = "job_aaffe8aa1202038f64eb1870b7e60326"
WRONG_CORRELATION = "corr_2c4f74f1d00552e808b9b7821004a044"
EXTRACTION_JOB = "job_b1632679fe2380ea17308dc9e269c4d2"
HISTORICAL_MICRO = 446_790
FIELDS = frozenset({
    "schema", "observed_at_utc", "release", "route_id", "route_sha256",
    "case_id", "authorized_case_id", "expected_correlation", "old_job_id",
    "old_request_checksum", "old_correlation", "jobs_inode", "ledger_inode",
    "jobs_integrity", "ledger_integrity", "jobs_count", "attempts_count",
    "telemetry_count", "old_job_rows", "old_attempt_rows", "old_tombstone_rows",
    "old_telemetry_rows", "active_jobs", "reasoning_budget_rows",
    "allowance_micro", "spent_micro", "valid_until", "b_local_date", "calculation_id",
    "signer_key_id",
})


class ReasoningProofStop(RuntimeError):
    pass


def _private_db(path):
    path = Path(path)
    if (not path.is_absolute() or path.is_symlink() or not path.is_file()
            or stat.S_IMODE(path.stat().st_mode) != 0o600
            or path.stat().st_uid != os.getuid()):
        raise ReasoningProofStop("B database owner or mode differs")
    return path


def _sign(material, key):
    return "hmac-sha256:" + hmac.new(
        key, b"agro.first-case-reasoning-b-rejection-proof/v1\0"
        + canonical_json_bytes(material), hashlib.sha256,
    ).hexdigest()


def attest(jobs_path, ledger_path, *, old_request_checksum, release,
           route_id, route_sha256, route_catalog, expected_jobs_inode,
           expected_ledger_inode, signer_key_id, signer_secret, now=None):
    """Read a consistent B snapshot and sign only counts, identities and hashes."""
    if (not isinstance(old_request_checksum, str)
            or not re.fullmatch(r"sha256:[0-9a-f]{64}", old_request_checksum)
            or not re.fullmatch(r"[0-9a-f]{40}", release)
            or not route_id or not re.fullmatch(r"sha256:[0-9a-f]{64}", route_sha256)
            or not signer_key_id.startswith("b-owner-test-")
            or not isinstance(signer_secret, bytes) or len(signer_secret) < 32):
        raise ReasoningProofStop("B proof inputs invalid")
    jobs_path, ledger_path = _private_db(jobs_path), _private_db(ledger_path)
    if (jobs_path.stat().st_ino != expected_jobs_inode
            or ledger_path.stat().st_ino != expected_ledger_inode):
        raise ReasoningProofStop("B database inode differs from reviewed baseline")
    from .b_routes import load_catalog
    routes = load_catalog(route_catalog, release=release)
    if (set(routes) != {route_id}
            or routes[route_id].route.sha256 != route_sha256):
        raise ReasoningProofStop("B route catalog differs from reviewed release")
    snapshot = CaseBudget.status_snapshot(ledger_path)
    allowance = snapshot["allowance"]
    stages = snapshot["stages"] + snapshot.get("recovery_stages", [])
    spent = sum(row["actual_micro"] for row in stages)
    if (allowance["correlation"] != case_correlation(PROTECTED_CASE_ID)
            or allowance["limit_micro"] != 10_000_000
            or allowance["calculation_id"] != CALCULATION_ID
            or allowance["stopped"] or spent != HISTORICAL_MICRO
            or date.today() > date.fromisoformat(allowance["valid_until"])
            or len(stages) != 2
            or {row["job"] for row in stages} != {
                "job_3861940a6e264c02ce4c39124abb95c6", EXTRACTION_JOB}
            or any(row["stage"] != "extraction" for row in stages)
            or {(row["job"], row["state"]) for row in stages} != {
                ("job_3861940a6e264c02ce4c39124abb95c6", "accounted"),
                (EXTRACTION_JOB, "succeeded")}
            or len(snapshot.get("recovery_audit", [])) != 1):
        raise ReasoningProofStop("B allowance or historical spending differs")
    db = sqlite3.connect(jobs_path.as_uri() + "?mode=ro", uri=True)
    try:
        db.execute("BEGIN")
        integrity = db.execute("PRAGMA integrity_check").fetchone()[0]
        values = {
            "jobs_count": db.execute("SELECT COUNT(*) FROM jobs").fetchone()[0],
            "attempts_count": db.execute("SELECT COUNT(*) FROM attempts").fetchone()[0],
            "telemetry_count": db.execute("SELECT COUNT(*) FROM llm_telemetry").fetchone()[0],
            "old_job_rows": db.execute("SELECT COUNT(*) FROM jobs WHERE job_id=?", (OLD_JOB,)).fetchone()[0],
            "old_attempt_rows": db.execute("SELECT COUNT(*) FROM attempts WHERE job_id=?", (OLD_JOB,)).fetchone()[0],
            "old_tombstone_rows": db.execute("SELECT COUNT(*) FROM job_tombstones WHERE job_id=?", (OLD_JOB,)).fetchone()[0],
            "old_telemetry_rows": db.execute("SELECT COUNT(*) FROM llm_telemetry WHERE job_id=?", (OLD_JOB,)).fetchone()[0],
            "active_jobs": db.execute("SELECT COUNT(*) FROM jobs WHERE state IN ('accepted','running','ambiguous')").fetchone()[0],
        }
    finally:
        db.close()
    if (integrity != "ok" or values["jobs_count"] != 4
            or values["attempts_count"] != 4 or values["telemetry_count"] != 4
            or any(values[k] for k in ("old_job_rows", "old_attempt_rows",
                                       "old_tombstone_rows", "old_telemetry_rows", "active_jobs"))):
        raise ReasoningProofStop("B has unresolved or missing job history")
    observed = now or datetime.now(timezone.utc)
    if observed.tzinfo is None or observed.utcoffset() != timedelta(0):
        raise ReasoningProofStop("B proof time must be UTC")
    material = {
        "schema": SCHEMA, "observed_at_utc": observed.isoformat(),
        "release": release, "route_id": route_id, "route_sha256": route_sha256,
        "case_id": "2026-10-20_001", "authorized_case_id": PROTECTED_CASE_ID,
        "expected_correlation": case_correlation(PROTECTED_CASE_ID),
        "old_job_id": OLD_JOB, "old_request_checksum": old_request_checksum,
        "old_correlation": WRONG_CORRELATION,
        "jobs_inode": jobs_path.stat().st_ino, "ledger_inode": ledger_path.stat().st_ino,
        "jobs_integrity": integrity, "ledger_integrity": "ok", **values,
        "reasoning_budget_rows": 0, "allowance_micro": allowance["limit_micro"],
        "spent_micro": spent, "valid_until": allowance["valid_until"],
        "b_local_date": date.today().isoformat(),
        "calculation_id": CALCULATION_ID, "signer_key_id": signer_key_id,
    }
    return {**material, "signature": _sign(material, signer_secret)}


def verify(proof, *, b_keys, old_request_checksum, release, route_id,
           route_sha256, now=None):
    if not isinstance(proof, dict) or set(proof) != FIELDS | {"signature"}:
        raise ReasoningProofStop("B proof fields differ")
    key = b_keys.get(proof["signer_key_id"])
    if (not isinstance(key, bytes) or len(key) < 32
            or not hmac.compare_digest(str(proof["signature"]),
                                       _sign({k: proof[k] for k in FIELDS}, key))):
        raise ReasoningProofStop("B proof signature invalid")
    current = now or datetime.now(timezone.utc)
    try:
        observed = datetime.fromisoformat(proof["observed_at_utc"])
    except (TypeError, ValueError) as exc:
        raise ReasoningProofStop("B proof time invalid") from exc
    if (observed.tzinfo is None or observed.utcoffset() != timedelta(0)
            or not timedelta(0) <= current - observed <= timedelta(minutes=5)
            or proof["release"] != release or proof["route_id"] != route_id
            or proof["route_sha256"] != route_sha256
            or proof["case_id"] != "2026-10-20_001"
            or proof["authorized_case_id"] != PROTECTED_CASE_ID
            or proof["expected_correlation"] != case_correlation(PROTECTED_CASE_ID)
            or proof["old_job_id"] != OLD_JOB
            or proof["old_request_checksum"] != old_request_checksum
            or proof["old_correlation"] != WRONG_CORRELATION
            or proof["jobs_integrity"] != "ok" or proof["ledger_integrity"] != "ok"
            or proof["jobs_count"] != 4 or proof["attempts_count"] != 4
            or proof["telemetry_count"] != 4
            or any(proof[k] != 0 for k in ("old_job_rows", "old_attempt_rows",
                                             "old_tombstone_rows", "old_telemetry_rows",
                                             "active_jobs", "reasoning_budget_rows"))
            or proof["allowance_micro"] != 10_000_000
            or proof["spent_micro"] != HISTORICAL_MICRO
            or date.fromisoformat(proof["b_local_date"])
            > date.fromisoformat(proof["valid_until"])
            or proof["calculation_id"] != CALCULATION_ID):
        raise ReasoningProofStop("B rejection evidence differs or expired")
    return proof


def _signing_from_file(path):
    lines = _read_operator_file(path, 16_384).splitlines()
    values = {}
    for line in lines:
        if line.startswith(("AGROPIPE_B_SIGNING_KEY_ID=", "AGROPIPE_B_SIGNING_SECRET_HEX=")):
            name, _, raw = line.partition("=")
            if name in values:
                raise ReasoningProofStop("duplicate B signing field")
            values[name] = ast.literal_eval(raw) if raw.startswith(("'", '"')) else raw
    try:
        return values["AGROPIPE_B_SIGNING_KEY_ID"], bytes.fromhex(values["AGROPIPE_B_SIGNING_SECRET_HEX"])
    except (KeyError, ValueError, TypeError) as exc:
        raise ReasoningProofStop("B signing material unavailable") from exc


def _provider_credential_from_file(path):
    lines = _read_operator_file(path, 65_536).splitlines()
    matches = [line.partition("=")[2].strip() for line in lines
               if line.startswith("ANTHROPIC_API_KEY=")]
    if len(matches) != 1:
        raise ReasoningProofStop("B provider credential reference unavailable")
    raw = matches[0]
    try:
        value = ast.literal_eval(raw) if raw.startswith(("'", '"')) else raw
    except (SyntaxError, ValueError) as exc:
        raise ReasoningProofStop("B provider credential reference malformed") from exc
    if not isinstance(value, str) or not value:
        raise ReasoningProofStop("B provider credential reference malformed")
    return value


def main(argv=None):
    parser = argparse.ArgumentParser(description="Read-only B reasoning rejection attestation")
    parser.add_argument("--jobs-database", type=Path, required=True)
    parser.add_argument("--ledger", type=Path, required=True)
    parser.add_argument("--hmac-file", type=Path, required=True)
    parser.add_argument("--provider-env-file", type=Path, required=True)
    parser.add_argument("--old-request-checksum", required=True)
    parser.add_argument("--route-catalog", type=Path, required=True)
    parser.add_argument("--expected-jobs-inode", type=int, required=True)
    parser.add_argument("--expected-ledger-inode", type=int, required=True)
    parser.add_argument("--release", required=True)
    parser.add_argument("--route-id", required=True)
    parser.add_argument("--route-sha256", required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args(argv)
    if (args.output.exists() or args.output.is_symlink()
            or not args.output.parent.is_dir()
            or stat.S_IMODE(args.output.parent.stat().st_mode) & 0o077):
        raise ReasoningProofStop("B proof output must be new in a private directory")
    key_id, secret = _signing_from_file(args.hmac_file)
    previous = os.environ.get("ANTHROPIC_API_KEY")
    os.environ["ANTHROPIC_API_KEY"] = _provider_credential_from_file(args.provider_env_file)
    try:
        proof = attest(args.jobs_database, args.ledger,
                       old_request_checksum=args.old_request_checksum,
                       release=args.release, route_id=args.route_id,
                       route_sha256=args.route_sha256,
                       route_catalog=args.route_catalog,
                       expected_jobs_inode=args.expected_jobs_inode,
                       expected_ledger_inode=args.expected_ledger_inode,
                       signer_key_id=key_id, signer_secret=secret)
    finally:
        if previous is None:
            os.environ.pop("ANTHROPIC_API_KEY", None)
        else:
            os.environ["ANTHROPIC_API_KEY"] = previous
    atomic_write_json(args.output, proof, expected_sha256=None, mode=0o600)
    print(json.dumps({"status": "B_REJECTION_PROOF_READY",
                      "proof_sha256": hashlib.sha256(canonical_json_bytes(proof)).hexdigest()},
                     sort_keys=True))


if __name__ == "__main__":
    main()
