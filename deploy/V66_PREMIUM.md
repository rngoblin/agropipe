# V6.6 premium operations

V6.6 extends the existing V6.4 access store and V6.5 automatic workflow. It does not authorize a production rollout or financial HOLD removal.

Before enabling `AGROPIPE_V66_PREMIUM=1`, stop ingress writers and take a verified SQLite backup, then explicitly migrate the existing ingress database:

```sh
python client_access.py /absolute/path/webhook_ingress.sqlite3 --migrate --premium
```

Access schema V2 adds `mode` (`quota` or `premium_unlimited`) to invitations and entitlements. Existing quota rows and all history remain intact. Premium retains an inert value in the legacy non-null quota column; `mode` controls admission. Expiry and revocation are checked for admitted premium cases before subsequent dispatch and each delivery attempt. An external request already sent cannot be recalled; its receipt/cost must still settle.

The existing authenticated `/access` page issues individual, MAX-ID-bound, expiring invitations and revokes grants. The code is shown once. No per-invitation SSH or separate user database is needed.

Automatic processing still requires the existing owner workflow, client access, V6.3 runtime, V6.5 autonomous flag, approved quality allowlist and financial authorization. Keep `AGROPIPE_DEPLOYMENT_FINANCIAL_HOLD=1` and production-v1 accounting during rollout. Never transfer synthetic test approvals into production.

Install `requirements-pixel-privacy.txt` on A, plus Tesseract 5 and `eng`/`rus` data. Optional paths are `AGROPIPE_PIXEL_TESSERACT` and `AGROPIPE_PIXEL_TESSDATA` (Linux default `/usr/share/tesseract-ocr/5/tessdata`). Missing or malformed engines close the automatic path. The local Haar/OCR screen checks outbound image bytes and embedded PDF images; findings require review. It is heuristic screening, not proof that arbitrary photographs contain no personal information. Qualification must include representative deployment materials.

The existing worker probes B readiness without inference, preserves deduplicated incident alerts across restarts, checks ingress SLA and emits one daily summary. Normal premium success stages do not produce owner alerts. Existing A systemd `OnFailure` handles process failure; total host/network loss requires external observation.

Targeted disposable tests (with fake credentials and external networking blocked):

```sh
python -m pytest tests/test_premium_v66.py tests/test_pixel_privacy.py tests/test_client_access.py tests/test_autonomous_faults.py tests/test_production_policy.py tests/test_multi_case_budget.py tests/test_webhook_ingress.py
```

Rollback stops premium/client processing and preserves new database/evidence/receipt/ledger state. Older code rejects access schema V2 and may not understand automatic privacy proofs. Do not downgrade SQL or restore pre-dispatch snapshots after external side effects. A/B releases, route descriptors and expected-release hashes must be switched coherently with HOLD retained.
