# M7.3 billing reconciliation worksheet

2026-11-20; baseline ce28f48; ProxyAPI / qwen/qwen4-max / RUB.
No inference or authenticated account request was made. No original outcome,
authorization, settlement or reserve changed. This worksheet prepares evidence
for append-only reconciliation; it does not establish provider authentication.

## Actual dispatch inventory

| Dispatch | Local attempt / job | Provider identities | Usage input/output | Charge evidence | Retained RUB |
|---|---|---|---:|---|---:|
| Synthetic visual probe | ccedb11ad02a8ec0f3840a8535b7e9a3; legacy probe ledger | transport6c9c0a02-ff86-41b8-bee8-3690d96ddc55; chatcmpl-43594893-8671-9df5-906e-f6e41c8d3a5a | 282/56 | calculated0.135; owner reported dashboard0.14 (rounded display), UNRECONCILED | 10 |
| First four-photo OBSERVING | attempt257dd84c2463497997807769bb545f12; job8bc7c24380b54407a0ca4d11199bc8cd | dashboard5067973d-d528-4cc2-9f8e-6a711b411fb9; no ID captured locally | owner dashboard6722/1024 | external dashboard screenshot2.9382; no authenticated export; local UNKNOWN/worker_interrupted | 30.9306 |
| M7.1 OBSERVING | attempt48116c170614497a9dd67c16aee3a7e6; jobad17077ca2644624b12e24100706be41 | transport086fd5ce-d9d6-4eb5-a371-dc74ad529391; chatcmpl-18e92d85-a7ad-9fa3-9de0-0c0cd6dcf625 | provider response6722/1024 (reasoning242 included) | calculated2.9382; no independent billing evidence; REPORTED/output_limit, finish_reason=length | 30.9306 |

These are three distinct actual dispatches, not duplicated rows. Only two are
agronomic OBSERVING attempts. Neither produced a valid observation checkpoint.
The first agronomic charge is externally displayed and owner-supplied; calling
it independently authenticated would overstate the available screenshot evidence.
The M7.1 charge is usage-derived only. No second dashboard confirmation was received.

## Authorizations and aggregate accounting

- Legacy probe reservation10 RUB is consumed, with REPORTED/UNRECONCILED outcome.
- Original case51599d8b05ab495085aa426aa0f39451: immutable authority
  m6-two-stage-canary, case70/global80, opening10, one consumed receipt,
  UNKNOWN stops further paid stages. Its retained total40.9306 includes that10.
- M7.1 casec6bd7434f19940bc92fe12fb97adbd28: immutable authority
  m71-one-observing-retry, observing_only=true, case30.9306/global71.8612,
  opening40.9306, one consumed receipt. Budget/unique job prevent reuse; no REASONING.
- M7.3 case41d0047f13554d3f8b54047ca19ad28e: disabled proposal only, no installed
  authority, no dispatch or reservation. Opening71.8612 is proposed carry-forward.

Unique exposure is10 +30.9306 +30.9306 = **71.8612 RUB**. Do not sum overlapping
ledger summaries10 +40.9306 +71.8612, and do not add billed amounts on top of their
reserves. Proposed new33.6954 yields105.5566 aggregate. Original linked-case exposure
without the unrelated synthetic10 would become95.5566, exceeding original case70.
Unknown/discrepancy and immutable history remain reserved. No release based on
plausible arithmetic, no conversion to USD, no new external key budget.

## Evidence access and exact missing evidence

[ProxyAPI balance documentation](https://proxyapi.ru/docs/balance) documents the
read-only GET https://api.proxyapi.ru/proxyapi/balance. The key must already have
balance permission. For a budgeted key it returns remaining balance plus limit/used;
otherwise balance is account balance. This is not request-level billing history.
No key is available to the agent process, so it was not called. No permission was
changed and no key copied or printed. No documented transaction-history REST
endpoint was verified in the reviewed public pages; none was guessed.

[Logging/export documentation](https://proxyapi.ru/docs/logs) describes existing
account logs searchable by request ID and export containing billing data. Export
is an account operation, not an inference call. It needs account access; logging
must have already been active. Enabling it now is neither authorized nor a way to
recover old records. No account session or saved export is available here.

Owner evidence needed (no API key):
1. Exact transaction/export rows for all three transport IDs above, including
   timestamp, model, currency, exact unrounded amount, status and billed usage.
   First OBSERVING screenshot is retained as lower-assurance evidence; include
   request linkage if available. A rounded0.14 display cannot prove exact0.135.
2. Current active key's budget limit, used amount and remaining balance, timestamp,
   allowed model and balance-permission status. An authenticated GET result can
   verify values; a screenshot must remain labeled owner-supplied.
3. If independent evidence cannot be retrieved, retain all reserves and explicitly
   approve any future exposure separately. Do not fabricate authenticated status.

## Prepared append-only reconciliation entries

| Proposed event | Evidence level | Proposed billed_micro | Action now |
|---|---|---:|---|
| Probe dashboard comparison | OWNER_REPORTED_ROUNDED | exact amount unavailable | Worksheet only; do not turn rounded0.14 into exact transaction |
| First OBSERVING dashboard attestation | OWNER_SUPPLIED_SCREENSHOT | 2938200 | Worksheet only; request ID is externally supplied, no local response match |
| M7.1 usage calculation | PROVIDER_USAGE_CALCULATED | 2938200 | Worksheet only; not billing reconciliation |

No new reconciliation_events rows were inserted: original ledgers still contain
zero. Existing record_reconciliation appends reviewed evidence with
externally_verified=false and release_micro=0; it never mutates outcomes. It must
not be fed calculated usage disguised as a provider charge or a fabricated source
hash. Once source files exist, preserve SHA-256 and attestation, match provider,
currency/job/request identity, and append via that existing reviewed mechanism.
A successful comparison still does not authorize exposure release in this workflow.

Copies of both current agronomic ledgers are in the private M7.3 preflight folder
as prior-1.sqlite and prior-2.sqlite. Historical immutable records remain in their
original locations. Prepared-case backup/restore evidence is in M7_3_PREFLIGHT.md.
