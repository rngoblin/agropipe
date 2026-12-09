#!/usr/bin/env bash
# Offline only. Python child processes inherit the network guard.
set -euo pipefail
cd "$(dirname "$0")/.."
OUT="${1:?usage: PYTHON=/path/to/python scripts/v6_preparation_acceptance.sh /absolute/output}"
[[ "$OUT" = /* ]] || { echo 'absolute output directory required'; exit 2; }
mkdir -p "$OUT"
PYTHON="${PYTHON:-python3}"
export AGROPIPE_OFFLINE_TIMING_OUTPUT="$OUT/offline-timings.json"
export PYTHONDONTWRITEBYTECODE=1
export PYTHONPATH="$PWD/evals/offline_guard:$PWD"
"$PYTHON" -m pytest \
 tests/test_pricing_refresh.py tests/test_pipeline_timing.py \
 tests/test_multi_case_workflow.py tests/test_multi_case_signed_boundary.py \
 tests/test_preparation_corpus.py tests/test_preparation_losses.py tests/test_preparation_renderer.py \
 tests/test_v33_renderer.py tests/test_assessment_v3.py tests/test_assessment_v31.py \
 tests/test_production_policy.py tests/test_cost_accounting.py \
 tests/test_owner_workflow.py tests/test_test_owner_delivery.py \
 tests/test_reasoning_encryption.py tests/test_credential_compatibility.py \
 tests/test_privacy_redaction_stage.py tests/test_dashboard_privacy_clearance.py \
 tests/test_state_atomicity.py -q --junitxml="$OUT/acceptance.xml" > "$OUT/acceptance.log" 2>&1
"$PYTHON" -m evals.preparation_corpus --output "$OUT/corpus" > "$OUT/corpus.log" 2>&1
"$PYTHON" -m evals.preparation_inventory --output "$OUT/AGRONOMIC_KNOWLEDGE_INVENTORY.json"
"$PYTHON" -m evals.preparation_losses --output "$OUT/evidence-loss-trace.json"
"$PYTHON" - "$OUT" <<'PY'
from pathlib import Path
import json,sys,xml.etree.ElementTree as ET
p=Path(sys.argv[1]);root=ET.parse(p/'acceptance.xml').getroot();cases=root.findall('.//testcase')
counts={tag:sum(c.find(tag) is not None for c in cases) for tag in ['failure','error','skipped']}
corpus=json.loads((p/'corpus/report.json').read_text())
result={'status':'PASS' if not counts['failure'] and not counts['error'] and corpus['passed']==corpus['total'] else 'FAIL',
        'tests':len(cases),'passed':len(cases)-sum(counts.values()),**counts,'corpus':{'passed':corpus['passed'],'total':corpus['total']},
        'network_guard':'socket connect/connect_ex/create_connection denied in Python and inherited Python subprocesses',
        'skip_reason':'production-policy operator-ledger-snapshot test not supplied; no production ledger read/migration',
        'testcases':[{'name':c.get('name'),'class':c.get('classname'),'seconds':c.get('time'),
                      'status':next((t for t in counts if c.find(t) is not None),'passed')} for c in cases],
        'production_readiness_claimed':False,'paid_provider_calls':0,'real_MAX_calls':0}
(p/'TEST_RESULTS.json').write_text(json.dumps(result,indent=2)+'\n');print(json.dumps({k:v for k,v in result.items() if k!='testcases'}))
PY
