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


def acceptance_gate(run: EvalRun, evidence: dict[str, dict]) -> dict:
    """Every attestation needs PASS and an evidence reference; missing is pending."""
    rows = run.results
    checks = {
        'completion_reliability': len(rows) == 10 and all(
            sum(row.stage.value == stage for row in rows) == 5
            for stage in ('extraction', 'reasoning')
        ) and all(row.execution_status == 'success' and not row.timing.ambiguous
                  and not row.timing.timeout and row.timing.attempts == 1
                  and row.timing.retries == 0 for row in rows),
        'structural_validity': len(rows) == 10 and all(row.schema_pass for row in rows),
        'semantic_validity': len(rows) == 10 and all(row.semantic_pass for row in rows),
    }
    for name in REQUIRED_EVIDENCE:
        item = evidence.get(name, {})
        checks[name] = item.get('status') == 'PASS' and bool(str(item.get('reference') or '').strip())
    # Findings remain visible. Human adjudication may clear an actual rubric
    # false positive, but cannot waive an execution/structural/semantic failure.
    unresolved = []
    adjudications = evidence.get('finding_adjudications', {})
    for row in rows:
        for finding in row.findings:
            item = adjudications.get(finding.finding_id, {})
            cleared = (finding.kind not in {FindingKind.EXECUTION, FindingKind.STRUCTURAL,
                                           FindingKind.SEMANTIC, FindingKind.PRIVACY}
                       and item.get('decision') == 'FALSE_POSITIVE'
                       and all(str(item.get(k) or '').strip() for k in ('reviewer', 'reason', 'reference')))
            if not cleared:
                unresolved.append(finding.finding_id)
    checks['all_findings_resolved'] = not unresolved
    return {'status': 'PASS' if all(checks.values()) else 'BLOCKED',
            'checks': checks, 'unresolved_findings': unresolved}
