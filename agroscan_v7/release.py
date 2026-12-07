"""Opt-in release using private evidence from a frozen scientific control trial."""

import hashlib
import os
import stat
from pathlib import Path

from . import access, budget, lifecycle, quality
from .agronomic_eval import sha256
from .intake import REGION
from .provider import LIVE_MODEL, LIVE_PROVIDER, strict_json
from .scientific_validation import REPORT
from .store import Conflict, Store


FLAG = "AGROSCAN_V7_AUTO_RELEASE"
ACTOR = "quality-gate"
QUALIFICATION = "agro.v7.auto-release-qualification/v2"


def system_digest():
    root = Path(__file__).parent
    names = ("__init__.py", "release.py", "quality.py", "lifecycle.py", "report.py", "report_composer.py",
             "provider.py", "max_adapter.py", "completed_handoff.py", "images.py", "intake.py",
             "delivery.py", "max_pilot.py", "budget.py", "store.py", "public_worker.py", "service.py",
             "commercial.py", "commercial_profile.py", "ingress_bridge.py",
             "clarifications.py", "reanalysis.py", "voice.py", "max_http.py", "closed_e2e.py",
             "conversation.py", "texts.py", "client_report.py", "max_start.py", "contracts.py", "phenology.py",
             "scientific_validation.py", "agronomic_eval.py", "knowledge_cards.py", "safe_report.py",
             "premium_report.py", "premium_report.css", "professional_assessment.py", "report_differential.py",
             "measured_calculations.py", "agro_math.py",
             "../transcribe.py", "../audio_safety.py")
    return quality.digest({
        "templates": budget.template_digest(),
        "files": {name: hashlib.sha256((root / name).read_bytes()).hexdigest() for name in names},
    })


def _read_private(path, expected, limit):
    if (
        not path.is_absolute() or any(parent.is_symlink() for parent in path.parents)
        or path.parent.stat().st_mode & 0o077 or not sha256(expected)
    ):
        raise ValueError()
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, "rb") as stream:
        info = os.fstat(stream.fileno())
        if not stat.S_ISREG(info.st_mode) or info.st_mode & 0o077:
            raise ValueError()
        raw = stream.read(limit + 1)
    if len(raw) > limit or hashlib.sha256(raw).hexdigest() != expected:
        raise ValueError()
    return strict_json(raw)


def _approval(store):
    if os.environ.get(FLAG) != "1":
        return None
    path = Path(os.environ.get("AGROSCAN_V7_AUTO_RELEASE_APPROVAL", ""))
    expected = os.environ.get("AGROSCAN_V7_AUTO_RELEASE_APPROVAL_SHA256", "")
    try:
        record = _read_private(path, expected, 16_384)
        catalog = quality.load_catalog()
        if (
            record.get("schema") != QUALIFICATION
            or record.get("control_outcome") != "PASS"
            or not sha256(record.get("control_report_sha256"))
            or not sha256(record.get("criteria_sha256"))
            or not sha256(record.get("model_config_sha256"))
            or record.get("database_path") != str(store.path)
            or record.get("system_sha256") != system_digest()
            or record.get("catalog_sha256") != quality.digest(catalog)
            or type(record.get("expires")) is not int or record["expires"] <= store.now()
        ):
            raise ValueError()
        report = _read_private(path.parent / "control-report.json", record["control_report_sha256"], 256_000)
        if (
            report.get("schema") != REPORT or report.get("split") != "control"
            or (report.get("provider"), report.get("model")) != (LIVE_PROVIDER, LIVE_MODEL)
            or not all(sha256(report.get(key)) for key in ("corpus_sha256", "science_sha256",
                           "case_input_bundle_sha256", "predictions_sha256"))
            or report.get("control") != {"outcome": "PASS", "blockers": []}
            or any(report.get(key) != record[key] for key in (
                "criteria_sha256", "system_sha256", "catalog_sha256", "model_config_sha256"))
            or report["dialogue"]["pass"] is not True or not report["rules"]
            or report["rules"].keys() != catalog["rules"].keys()
            or any(not regions or not all(REGION.fullmatch(region) and item.get("pass") is True
                                         for region, item in regions.items())
                   for regions in report["rules"].values())
        ):
            raise ValueError()
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        raise Conflict("automatic_release_approval_required") from None
    return {**record, "rules": report["rules"]}


def _require_qualified_region(db, report_id, approval):
    evidence = quality.require_report(db, report_id)
    case = db.execute("SELECT case_id FROM reports WHERE id=?", (report_id,)).fetchone()[0]
    normalized = Store._checkpoint(db, case, "NORMALIZING", None) or {}
    region = normalized.get("context", {}).get("region")
    rule = evidence["quality_gate"].get("conclusion", {}).get("rule_id")
    if region not in approval["rules"].get(rule, {}):
        raise Conflict("automatic_release_region_unqualified")
    return evidence


def require_current_decision(store, db, report_id, *, required=False):
    auto = db.execute(
        "SELECT reference FROM admin_audit WHERE action='AUTO_APPROVE' AND reference LIKE ?",
        (report_id + ":%",),
    ).fetchone()
    if required and not auto:
        raise Conflict("automatic_release_hold")
    if auto:
        approval = _approval(store)
        if not approval or auto["reference"] != report_id + ":" + approval["control_report_sha256"]:
            raise Conflict("automatic_release_hold")
        _require_qualified_region(db, report_id, approval)


def require_delivery_evidence(store, db, report_id, *, auto_required, restricted_allowed=False):
    from . import safe_report

    if safe_report.is_restricted(db, report_id):
        if not restricted_allowed:
            raise Conflict("safe_document_hold")
        safe_report.require_report(store, db, report_id)
        return
    quality.require_report(db, report_id)
    require_current_decision(store, db, report_id, required=auto_required)


def run_once(store, *, handoff_only=False, commercial_case=None):
    from .commercial import case_filter

    approval = _approval(store)
    if approval is None:
        return False
    scope = (
        "AND EXISTS(SELECT 1 FROM completed_handoffs h WHERE h.case_id=c.id) "
        if handoff_only else ""
    )
    with store.db() as db:
        row = db.execute(
            "SELECT r.id FROM reports r JOIN cases c ON c.id=r.case_id "
            "JOIN jobs j ON j.case_id=c.id AND j.stage='VALIDATING' "
            "JOIN attempts a ON a.job_id=j.id JOIN outcomes o ON o.attempt_id=a.id "
            "JOIN admissions admission ON admission.case_id=c.id "
            "JOIN grants grant ON grant.id=admission.grant_id "
            "WHERE c.state='AWAITING_APPROVAL' AND o.status='SUCCEEDED' "
            "AND json_extract(o.result,'$.quality_gate.status')='PASS' "
            "AND json_extract(o.result,'$.quality_gate.catalog_sha256')=? "
            "AND json_extract(o.result,'$.provenance.reasoning_attempt.config_sha256')=? "
            "AND (?=1 OR grant.expires>?) "
            "AND NOT EXISTS(SELECT 1 FROM grants g WHERE g.identity=admission.identity AND g.revoked=1) "
            "AND NOT EXISTS(SELECT 1 FROM decisions d WHERE d.report_id=r.id) "
            "AND r.revision=(SELECT max(revision) FROM reports WHERE case_id=c.id) "
            + scope + case_filter(db, "c.id", commercial_case is not None)
            + " AND (? IS NULL OR c.id=?) ORDER BY r.created,r.id LIMIT 1",
            (approval["catalog_sha256"], approval["model_config_sha256"],
             int(access.mode() == "open_beta"), store.now(), commercial_case, commercial_case),
        ).fetchone()
    if not row:
        return False

    def qualify(db, report, identity):
        # Retain authority, delivery HOLD, revocation and evidence checks in the
        # same transaction as the decision. The flag never grants spending.
        policy = budget.policy_for(db)
        if (
            os.environ.get(FLAG) != "1"
            or approval["expires"] <= store.now()
            or db.execute("SELECT delivery_hold FROM controls").fetchone()[0]
            or policy.scope not in budget.COMMERCIAL_SCOPES or policy.expires <= store.now()
            or (policy.scope in budget.ISOLATED_SCOPES and commercial_case is None)
            or approval["model_config_sha256"] != policy.config_hash
        ):
            raise Conflict("automatic_release_hold")
        budget.require_worker_authority(store, db, policy, case=commercial_case, recipient=identity)
        access.require_active(db, identity)
        if access.mode() != "open_beta" and not db.execute(
            "SELECT 1 FROM admissions a JOIN grants g ON g.id=a.grant_id "
            "WHERE a.case_id=? AND g.identity=? AND g.expires>?",
            (report["case_id"], identity, store.now()),
        ).fetchone():
            raise Conflict("automatic_release_client_grant_expired")
        evidence = _require_qualified_region(db, report["id"], approval)
        if evidence["quality_gate"]["catalog_sha256"] != approval["catalog_sha256"] or any(
            evidence["provenance"][stage]["config_sha256"] != approval["model_config_sha256"]
            for stage in ("observation_attempt", "reasoning_attempt")
        ):
            raise Conflict("automatic_release_evidence_mismatch")
        return approval["control_report_sha256"]

    lifecycle.decide(
        store, lifecycle.Actor(ACTOR, "admin"), row["id"], "APPROVE",
        qualification=qualify,
    )
    return True
