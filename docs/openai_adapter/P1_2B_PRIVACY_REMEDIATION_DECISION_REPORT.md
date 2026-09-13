# P1.2B privacy remediation decision report

## 1. RESULT

`READY_FOR_SECOND_PHYSICAL_E2E`.

Exact code release candidate:
`4f06ea137300f07bec60d47e3a07de6afdace462`.

Live OpenAI calls: **0**. Counterfactual replay created no remote job and did
not dispatch a provider request. A new physical E2E was not started.

## 2. ROOT CAUSE

The first physical case contained real organization-like free text. The
canonical scanner correctly rejected `ООО`, `ИП`, `хозяйство` and related
markers, but A had only exact replacement for identities already copied into
known intake fields. Unknown organization text raised `PrivacyError` before an
outbound bundle, review artifact or durable case event could exist. Intake also
kept only original attachment hashes while resizing the only photo files in
place, so the claimed immutable-original invariant was false.

## 3. PRIVACY DATA CLASSES

Identity-bearing data stays on A: organizations/farms, people, contacts,
addresses and detailed locations, exact field names, MAX/client/local IDs,
paths, links, credentials and other A-only identifiers.

Agronomic data is conditionally transferable: crop, cultivar, phase, symptoms,
treatments, dates, rates, measurements, observations, weather and field
conditions. It may cross A→B only as sanitized content after the unchanged
privacy scanner passes. TEST and CLIENT use the same policy.

## 4. REDACTION CONTRACT

The deterministic non-LLM flow is raw UTF-8 → detection → span proposal →
canonical placeholder → sanitized candidate → canonical re-scan → eligibility.
Rules are versioned as `deterministic-redaction-v1`; wire text uses
`outbound-deterministic-redaction-v3`.

Existing known-value placeholders remain compatible. Unknown identities use
`[ORGANIZATION]`, `[PERSON]`, `[FIELD]`, `[ADDRESS]`, `[CONTACT]`, `[LOCATION]`,
`[LINK]`, `[LOCAL_PATH]` and `[A_ONLY_ID]`. Replacement metadata stores offsets,
category, rule ID and matched-text hash, never the matched text. Non-redacted
characters are copied after NFKC normalization. Organization deny rules were
not removed or whitelisted.

## 5. AUTO_CLEAR / REVIEW_REQUIRED

`AUTO_CLEAR` requires deterministic removal of all findings and a post-redaction
scanner `PASS`. `PRIVACY_REVIEW_REQUIRED` covers invalid/ambiguous material and
secret-like values; it fails closed before bundle construction.

The authenticated dashboard shows sanitized text, category/offset metadata,
hashes and status. It has no free-text edit or bypass. A future manual correction
would require a separate audited revision with before/after hashes.

## 6. DURABLE PRIVACY EVIDENCE

`privacy_redactions/redaction_<sha256>.json` binds raw hash, sanitized text/hash,
source revision, stage/role, rule version, findings before/after, span metadata,
disposition, reasons, timestamp and evidence hash. Records are created
exclusively and verified before dashboard display.

A hold appends an idempotent `privacy_redaction_hold` to
`privacy_timeline.jsonl` with case/revision/stage, rules, categories/reasons,
`fail_closed=true`, `outbound_bundle_created=false` and
`provider_dispatched=false`. Tests prove the raw secret sentinel is absent from
both evidence candidate and timeline.

## 7. ORIGINAL MEDIA RETENTION

New MAX intake cases store exact payloads once as mode-`0400`, content-addressed
`original_media/photos|voice/<sha256>.blob`. Working photos and canonical MP3s
are separate derivatives. Images are decoded, orientation-normalized, resized
when needed and always re-encoded without metadata.

`media_provenance.json` binds original hash/size → working controlled path/hash
→ exact bundle hash/canonical filename/sanitizer version/sanitized outbound
hash. Original blobs are re-read in tests after derivative generation and remain
byte-identical. Historical `2026-09-13_001` is not migrated or backfilled.

## 8. OUTBOUND BOUNDARY

Unresolved evidence blocks `build_outbound_bundle`; no `remote_bundles` or
`remote_jobs` path appears. `OutboundBundleStore.materialize` now runs the
canonical text/media scanner on the exact candidate before any directory is
created and repeats it on bytes read back from durable storage. Direct attempts
to materialize a validly hashed but unsafe artifact fail.

Only sanitized bytes, controlled slot/position and safe hashes cross A→B.
Original filename, original blob, EXIF/GPS, local paths and evidence remain A-only.

## 9. HISTORICAL CASE OFFLINE REPLAY

Candidate `4f06ea137300f07bec60d47e3a07de6afdace462` was extracted on A under `/tmp`.
`scripts/replay_privacy_case.py` copied `2026-09-13_001` to a separate temporary
tree and ran preview preparation only.

Result: `AUTO_CLEAR`; before findings were `coordinates`, `address`,
`identity_metadata`, `organization`; two spans became `[ADDRESS]` and
`[ORGANIZATION]`; after findings were empty and re-scan was `PASS`. The safe
counterfactual bundle hash was
`sha256:cc94c9f41691199e01b9a0be244969456252859c79e25568f987bf0f167f697e`.

The sanitized text retained sunflower, predecessor, tillage, NPKS rate, sowing
date `19.05.2026`, seeding rate and pesticide treatment dates/rates. Source tree
SHA-256 before and after was identically
`sha256:dd7e7fc90acfafca69b49eb10190e7d44fcfd276bf8a9c21ac075b43e67cec4b`.
Remote jobs/provider calls were `0/0`. Evidence:
`docs/openai_adapter/evidence/P1_2B_PRIVACY_REMEDIATION_REPLAY.json`.

## 10. TESTS

Synthetic coverage includes `ООО Ромашка`, quoted multiword organizations,
standalone `ИП`, `ИП Иванов`, `Хозяйство`, `хозяйство Заря`, mixed identity plus
crop/date/symptoms/treatment, multiple organizations/people, false-positive-like
agronomic wording, precise coordinates versus decimal measurements, short
numeric sowing dates, detailed district names, unresolved credentials and
invalid UTF-8.

Assertions cover deterministic identical output, agronomic preservation, raw
identity absence, post-redaction scan, fail-closed no-bundle behavior, durable
safe hold events, authenticated read-only dashboard, pre/post materialization
scan, immutable originals, separate working derivatives, EXIF removal and the
complete provenance chain.

## 11. REGRESSION

Command: `./scripts/test.sh all -q`.

Result: **702 passed, 0 failed in 48.55 s**. One known Starlette `TestClient`
deprecation warning. Safety guard: Git tree, real cases and production state
unchanged. External provider calls: **0**.

## 12. RELEASE STATE

Release candidate SHA:
`4f06ea137300f07bec60d47e3a07de6afdace462`.

Archive:
`agropipe-server-b-4f06ea137300f07bec60d47e3a07de6afdace462.tar.gz`.
Archive SHA-256:
`bf63cd6cc6bb9b97ceee198876cb354eab261465c43b5463af6359d3fe7b6bf3`.

Manifest:
`agropipe-server-b-4f06ea137300f07bec60d47e3a07de6afdace462.manifest.json`.
Manifest file SHA-256:
`fcacdc2ca64f53a7bf49285033178db42505bbe233aa6d30206126978b8b5002`.
`release_tool.py verify`: `ok=true`, `members=537`, commit exact.

At candidate creation: `origin/main...candidate = 0 behind / 1 ahead`; tracked
tree clean (the subsequently added replay/report evidence is documentation, not
candidate code). The archive was prepared and verified for A/B; it was not
installed, activated or used for a physical provider E2E.

## 13. OPEN RISKS

Regex/deterministic detection cannot prove absence of every possible natural
language identity. Residual scanner findings and secret-like values fail closed;
new linguistic forms require a rule-version update and regression fixture.
Media still requires exact human visual clearance because pixels can contain
identity. Missing historical original attachment blobs are unrecoverable by
design. The broader qualified agronomic review and production provider switch
remain outside this remediation.

## 14. NEXT ACTION

`REQUEST OWNER TO CREATE A NEW TEST CASE IN MAX FOR SECOND PHYSICAL OWNER-ONLY E2E`.

Do not reuse or modify `2026-09-13_001`. Do not make a live OpenAI call until
the owner separately authorizes the second physical attempt.
