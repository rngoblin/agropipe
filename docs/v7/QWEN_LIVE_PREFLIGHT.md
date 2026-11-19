# Qwen single-probe preflight — NO-GO

2026-11-19; M5 preparation from `744f0d3`. Owner confirmed the API is not yet available and asked to complete work without a key. **No authorization to spend exists.** The proposed operation is exactly one synthetic visual calibration request, not a full case, client traffic or deployment.

| Evidence level | Status |
|---|---|
| 1. Offline simulation / payload checks | PASS — regression tests, exact export and expected-image inspection |
| 2. Real provider connectivity | NOT TESTED — no selected workspace or key |
| 3. Successful billable multimodal inference | NOT TESTED — no paid call authorized or made |
| 4. Authenticated external billing reconciliation | NOT VERIFIED — no billing access/record |

## Exact reviewable proposal

- Model `qwen4-max`; proposed region `ap-southeast-1`, deployment scope International.
- Intended endpoint: `https://<WorkspaceId>.ap-southeast-1.maas.aliyuncs.com/compatible-mode/v1/chat/completions`. Actual workspace is missing. Export currently contains the deliberately unusable `offline` placeholder in preflight configuration, not a verified endpoint.
- One generated 384×256 JPEG: red circle left, blue square right, white background. Visually inspected. No client data, field coordinates, agronomic history or personal information. Short agronomic intake-calibration instruction prohibits diagnosis/treatment and does not reveal the answer.
- Prompt `visual-probe-v2.txt`; wire response format json_object; strict local schema `agro.v7.visual-probe/v1` checks structure separately from expected visual facts. Thinking false, streaming false, no tools/search.
- Request body **8,187 bytes**, cap **65,536 bytes**. Diagnostic estimate **2,284 total input tokens**, financial input bound **20,000**. Output requested **512**, financial allowance **522**.
- At the reviewed Singapore rates, calculated maximum **32,349 micro-USD = $0.032349**. Proposed dedicated first-probe budget and request cap: that same amount. Code refuses a request cap above $0.10 and a declared experimental budget above $10. The $10 aggregate figure is planning only; no funds are authorized or reserved.
- A single-use ledger has at most one immutable attempt. New ledger/budget identities require new explicit owner approval and review of prior exposure. The application does not enforce an account-wide aggregate across independently minted authorization files; no such multi-probe program is authorized. Reported overages remain retained exposure. Provider-side hard ceiling is **NOT VERIFIED**.
- Reservation **NOT_RESERVED**; authorized dispatches **0**. A future exact authorization creates durable UNKNOWN intent before HTTP. No automatic retries or redirects. Lost response/crash cannot be retried using the same ledger. Even known usage stays billing **UNRECONCILED**, with exposure retained.
- Credentials absent in the inspected process; validity unverified. Privacy clearance and workspace policy absent. Public retention documentation reviewed; no ZDR/account-policy claim.

Versioned artifacts: [payload](preflight/request.json), [image](preflight/synthetic.jpg), [expected facts](preflight/expected.json), [strict local schema](preflight/schema.json), [machine preflight](preflight/preflight.json). These contain no API key or executable approval. Request SHA-256: `eeffaf6fd28e058aa757a50f62774182e9ff08eac29bbfd412e7df340f061c12`. Configuration hash must be regenerated when the real workspace is set; any changed request requires new review.

## Safe commands — no key or network required

```sh
python -m agroscan_v7.probe
python -m agroscan_v7.probe --export /absolute/private/new-probe-review
python -m unittest discover -s tests/v7 -v
```

Export requires a new directory and writes private files. It does not create a financial reservation or authorize anything. Do not paste keys into chat, Git, command arguments or logs. When available, provide only a path/reference to dedicated v7 secure configuration. Do not load v6 secrets or environment overlays.

## Future execution gate — not authorized now

First supply a verified workspace endpoint and region-bound key via `AGROSCAN_V7_QWEN_ENDPOINT` / `AGROSCAN_V7_QWEN_API_KEY`, obtain account/privacy clearance and regenerate/export the request. An independently reviewed owner authorization must cover the exact endpoint/config/request/prompt/expected facts, private ledger path, dedicated budget ID, rates, cap, expiry and unresolved-billing risk. A generic “continue” or the milestone assignment is not spending permission.

Authorization file: mode 0600, absolute nonsymlink path, <=16 KB, exactly these fields:

```text
schema = agro.v7.live-probe-authorization/v2
model, config_sha256, request_sha256
prompt_version, prompt_sha256, expected_sha256
ledger_path, budget_id, experimental_budget_micro
cap_micro, input_rate, output_rate, pricing_version
authorized_by, approval_reference, privacy_review_reference
region, deployment_scope, expires
```

Use hashes from the newly generated preflight; `expires` is an integer UTC epoch less than 24h ahead. At current rates input_rate=1500000, output_rate=4500000 (micro-USD per million), cap_micro=experimental_budget_micro=32349. Owner review must explicitly accept uncertain bounds/no verified provider hard cap, or supply stronger enforcement before GO. No populated authorization is committed. v1 approvals are refused; do not migrate approval silently.

**Proposed command, only after explicit approval of that exact file:**

```sh
python -m agroscan_v7.probe --execute \
  --authorization /absolute/private/probe-authorization.json \
  --approval-sha256 EXACT_OWNER_REVIEWED_FILE_SHA256
```

Hash pinning detects changed bytes; it is not an owner digital signature. The authorized local operator and private OS account are trusted. Do not call internal Python wire helpers directly. Normal pipeline financial HOLD remains regardless of probe approval.

## Outcome and delayed reconciliation

Inspect HTTP status, matching model and request identity, latency, schema_valid, interpretation_matches, usage/reasoning and state separately. A successful transport or valid JSON alone is insufficient. Ledger retains authorization, exact synthetic request and immutable attempt/outcome. Arbitrary error/model text is not logged; only validated structured fields, safe IDs, allowlisted error codes and hashes are retained. Mock executions explicitly label evidence_source=offline_simulation.

If no trustworthy usage/response exists: keep UNKNOWN, no repeat. If usage exceeds reserved bounds: DISCREPANCY with max(reserved, calculated) exposure. Even a fully successful result is UNRECONCILED until independently authenticated billing evidence becomes available. Stopping or rolling back software does not undo a provider request. Never delete/rename ledger to retry.

Future read-only comparison (no provider requests):

```sh
python -m agroscan_v7.probe_billing --ledger /absolute/private/probe.sqlite \
  --evidence /absolute/private/provider-billing-evidence.json
```

See BILLING_REVIEW.md for evidence schema. A local statement can be compared, but this tool does not authenticate its origin, change ledger state or release funds. External verification must be documented separately by an authorized reviewer. No automatic full-case follow-up, additional diagnostic request, MAX send, service restart or deployment follows any result.

## Operational readiness

Local Python 3.12.14 and all six pinned dependencies available; OpenSSL 3.6.3; ~274 GB local free space at inspection. Earlier M4 synthetic benchmark is only a development estimate (~125 MB max RSS), not a Server A guarantee. Private local backup/recovery and full mock pipeline remain tested. No Timeweb SSH access, production resource check, service action or endpoint TLS test was attempted. Without an actual workspace, a handshake to a guessed host would not establish relevant connectivity. Future TLS-only verification should use certificate hostname validation and no HTTP/auth data; it would still not prove account/model access. Use the isolated restart/restore procedure in OPERATOR_RUNBOOK.md; v6.6 remains independent.
