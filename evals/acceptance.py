"""Explicit P1.2B gate. Infrastructure PASS alone can never accept a run.

Evidence assertions are supplied by the owner/reviewer after inspecting the
linked artifacts; this function neither infers human scores nor calls a model.
"""
from __future__ import annotations

from .contracts import EvalRun, FindingKind

REQUIRED_EVIDENCE = (
    'connectivity_adapter', 'provenance_integrity', 'deterministic_preservation',
    'unsupported_claims_review', 'human_agronomic_review', 'privacy_leak_scan',
    'ambiguity_no_retry', 'cost_latency',
)
AUTOMATIC_REQUIRED_EVIDENCE = tuple(
    name for name in REQUIRED_EVIDENCE if name != 'human_agronomic_review'
)


def _base_checks(run: EvalRun) -> dict[str, bool]:
    rows = run.results
    return {
        'completion_reliability': len(rows) == 10 and all(
            sum(row.stage.value == stage for row in rows) == 5
            for stage in ('extraction', 'reasoning')
        ) and all(row.execution_status == 'success' and not row.timing.ambiguous
                  and not row.timing.timeout and row.timing.attempts == 1
                  and row.timing.retries == 0 for row in rows),
        'structural_validity': len(rows) == 10 and all(row.schema_pass for row in rows),
        'semantic_validity': len(rows) == 10 and all(row.semantic_pass for row in rows),
    }


def _evidence_passes(evidence: dict[str, dict], name: str) -> bool:
    item = evidence.get(name, {})
    return item.get('status') == 'PASS' and bool(
        str(item.get('reference') or '').strip()
    )


def _finding_is_cleared(finding, adjudications: dict[str, dict]) -> bool:
    item = adjudications.get(finding.finding_id, {})
    return (
        finding.kind not in {
            FindingKind.EXECUTION,
            FindingKind.STRUCTURAL,
            FindingKind.SEMANTIC,
            FindingKind.PRIVACY,
        }
        and item.get('decision') == 'FALSE_POSITIVE'
        and all(
            str(item.get(key) or '').strip()
            for key in ('reviewer', 'reason', 'reference')
        )
    )


def automatic_acceptance_gate(run: EvalRun, evidence: dict[str, dict]) -> dict:
    """Evaluate machine acceptance while preserving human-review findings.

    Human-review findings are returned as pending and do not waive or conceal
    execution, structural, semantic, or privacy failures. Other evaluator
    findings require an explicit, evidence-linked false-positive adjudication.
    """
    checks = _base_checks(run)
    for name in AUTOMATIC_REQUIRED_EVIDENCE:
        checks[name] = _evidence_passes(evidence, name)

    unresolved_machine: list[str] = []
    human_pending: list[str] = []
    adjudications = evidence.get('finding_adjudications', {})
    for row in run.results:
        for finding in row.findings:
            if finding.kind == FindingKind.REVIEW:
                human_pending.append(finding.finding_id)
            elif not _finding_is_cleared(finding, adjudications):
                unresolved_machine.append(finding.finding_id)
    checks['unresolved_machine_findings_zero'] = not unresolved_machine
    return {
        'status': 'PASS' if all(checks.values()) else 'BLOCKED',
        'checks': checks,
        'unresolved_machine_findings': unresolved_machine,
        'human_pending_findings': human_pending,
    }


def acceptance_gate(run: EvalRun, evidence: dict[str, dict]) -> dict:
    """Every attestation needs PASS and an evidence reference; missing is pending."""
    rows = run.results
    checks = _base_checks(run)
    for name in REQUIRED_EVIDENCE:
        checks[name] = _evidence_passes(evidence, name)
    # Findings remain visible. Human adjudication may clear an actual rubric
    # false positive, but cannot waive an execution/structural/semantic failure.
    unresolved = []
    adjudications = evidence.get('finding_adjudications', {})
    for row in rows:
        for finding in row.findings:
            if not _finding_is_cleared(finding, adjudications):
                unresolved.append(finding.finding_id)
    checks['all_findings_resolved'] = not unresolved
    return {'status': 'PASS' if all(checks.values()) else 'BLOCKED',
            'checks': checks, 'unresolved_findings': unresolved}
