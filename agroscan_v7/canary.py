"""Prepare an isolated case offline; execute only with a pinned owner authority.

Uses the existing Store, Pipeline, budget and PDF path. Never calls MAX delivery.
"""

import argparse
from dataclasses import asdict
import hashlib
import json
import os
from pathlib import Path

from . import budget, report
from .canary_operator import termination_signals
from .pipeline import Pipeline, normalize, knowledge
from .provider import QwenConfig, QwenProvider, build_request, strict_json
from .store import Store, Conflict, canonical


def configuration(output_tokens=1024):
    base = QwenConfig.from_env()
    if base.provider != "proxyapi":
        raise Conflict("proxyapi_profile_required")
    return QwenConfig(
        provider=base.provider,
        endpoint=base.endpoint,
        model=base.model,
        api_key=base.api_key,
        connect_timeout_seconds=10,
        read_timeout_seconds=180,
        write_timeout_seconds=30,
        pool_timeout_seconds=10,
        max_input_tokens=100000,
        max_output_tokens=output_tokens,
    )


def preflight(store, case_id, config):
    payload = store.payload(case_id)
    normalized = normalize(payload)
    root = Path(__file__).parent
    prompt = (root / "prompts/observations-v1.txt").read_text()
    request = build_request(
        config,
        prompt=prompt,
        context={
            "crop_context": normalized["crop"],
            "client_text": normalized["client_text"],
            "context": normalized["context"],
            "knowledge": knowledge(normalized["crop"]),
        },
        images=normalized["images"],
    )
    policy = budget.BudgetPolicy(
        config.digest,
        expires=0,
        provider="proxyapi",
        model=config.model,
        currency="RUB",
        scope="canary",
        authorization_basis="local_limit_with_accepted_external_risk",
        budget_id="m6-two-stage-canary",
        global_micro=80_000_000,
        opening_exposure_micro=10_000_000,
        daily_micro=80_000_000,
        case_micro=70_000_000,
        request_micro=35_000_000,
        input_rate=300_000_000,
        output_rate=900_000_000,
        pricing_version="proxyapi-2026-11-19-RUB-300-900",
        case_id=case_id,
        case_sha256=hashlib.sha256(canonical(payload).encode()).hexdigest(),
        database_path=str(store.path),
        template_sha256=budget.template_digest(),
        observation_request_sha256=request.digest,
    )
    allowance = budget.cost(
        policy, config.max_input_tokens, config.output_reservation_tokens
    )
    exposure = budget.summary(store)
    if exposure["calls"] == 0 and exposure["retained_exposure_micro"] == 0:
        exposure = dict(exposure, currency="RUB")
    return {
        "schema": "agro.v7.two-stage-preflight/v1",
        "decision": "NO_GO",
        "live_hold": True,
        "case_id": case_id,
        "image_count": len(normalized["images"]),
        "currency": "RUB",
        "provider": config.provider,
        "model": config.model,
        "endpoint": config.endpoint,
        "credential_present": bool(config.api_key),
        "maximum_external_calls": 2,
        "current_case_exposure": exposure,
        "stages": {
            stage: {
                "input_bound": config.max_input_tokens,
                "output_bound": config.output_reservation_tokens,
                "requested_output_tokens": config.max_output_tokens,
                "estimated_upper_micro": allowance,
                "currency": "RUB",
            }
            for stage in ("OBSERVING", "REASONING")
        },
        "total_estimated_upper_micro": 2 * allowance,
        "proposed_case_budget_micro": policy.case_micro,
        "provider_hard_cap_verified": False,
        "delivery_hold": True,
        "observation_request_sha256": request.digest,
        "reasoning_request_binding": "validated observation checkpoint + pinned templates and configuration; bytes depend on stage 1",
        "authority_proposal": {
            "schema": "agro.v7.case-authority/v2",
            "policy": asdict(policy),
        },
        "blockers": [
            "new_owner_authorization_required",
            "explicit_external_risk_acceptance_required",
            "expert_expectations_unavailable",
        ],
    }


def execute(store, authorization, approval_sha256, config):
    budget.authorize_canary(store, authorization, approval_sha256)
    with store.db() as db:
        policy = budget.policy_for(db)
        if policy.config_hash != config.digest or policy.expires <= store.now():
            raise budget.FinancialHold("authority_scope_mismatch")
        count = db.execute("SELECT count(*) FROM cases").fetchone()[0]
        if count != 1:
            raise budget.FinancialHold("isolated_single_case_required")
        # Delivery must remain held, even though this command has no delivery path.
        if not db.execute("SELECT delivery_hold FROM controls").fetchone()[0]:
            raise budget.FinancialHold("delivery_hold_required")
    runner = Pipeline(store, QwenProvider.for_canary(config), case_id=policy.case_id)
    store.recover()
    for _ in range(4):
        if policy.observing_only and store.checkpoint(policy.case_id, "OBSERVING"):
            break
        if not runner.run_once():
            break
    report.run_once(store, case_id=policy.case_id)
    pdf_path = None
    with store.db() as db:
        rendered = db.execute(
            "SELECT pdf,digest FROM reports WHERE case_id=? ORDER BY revision DESC LIMIT 1",
            (policy.case_id,),
        ).fetchone()
    if rendered:
        target = store.path.parent / (policy.case_id + ".pdf")
        if target.is_symlink():
            raise Conflict("private_pdf_required")
        if target.exists():
            if (
                target.stat().st_mode & 0o077
                or hashlib.sha256(target.read_bytes()).hexdigest() != rendered["digest"]
            ):
                raise Conflict("pdf_export_conflict")
        else:
            fd = os.open(target, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            with os.fdopen(fd, "wb") as out:
                out.write(rendered["pdf"])
        pdf_path = str(target)
    return {
        "pdf_path": pdf_path,
        "case": store.inspect(policy.case_id),
        "accounting": budget.summary(store),
        "delivery_hold": True,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--database", type=Path, required=True)
    parser.add_argument("--output-tokens", type=int, choices=(1024, 4096), default=1024)
    sub = parser.add_subparsers(dest="command", required=True)
    prep = sub.add_parser("prepare")
    prep.add_argument("--payload", type=Path, required=True)
    check = sub.add_parser("check")
    check.add_argument("--case", required=True)
    run = sub.add_parser("execute")
    run.add_argument("--authorization", type=Path, required=True)
    run.add_argument("--approval-sha256", required=True)
    args = parser.parse_args()
    try:
        cfg = configuration(args.output_tokens)
        if args.command == "prepare":
            if args.payload.stat().st_size > 12_000_000:
                raise Conflict("payload_size")
            payload = strict_json(args.payload.read_bytes())
            normalize(payload)
            store = Store.create(args.database)
            case = store.accept(
                source="owner-canary", message_id="single-case", payload=payload
            )
            result = preflight(store, case, cfg)
        else:
            store = Store(args.database)
            result = (
                preflight(store, args.case, cfg)
                if args.command == "check"
                else execute(store, args.authorization, args.approval_sha256, cfg)
            )
    except Exception:
        # Transport/OS exception messages may contain headers or payloads.
        # Reservation remains durable; recovery decides UNKNOWN without retry.
        parser.exit(
            2,
            "Canary refused; verify private files, authority, holds and case state. No automatic retry.\n",
        )
    print(json.dumps(result, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    try:
        with termination_signals():
            main()
    except KeyboardInterrupt:
        raise SystemExit(
            "Canary interrupted; preserve database and inspect status. No automatic retry."
        ) from None
