# Deterministic privacy redaction and original-media retention

## Data classes

Server A classifies free text into two operational classes before any outbound
bundle exists.

**Identity-bearing, A-only:** organization or farm identity, person name,
contact data, address or precise location, exact field name, MAX/client/local
identifier, local path, URL and credential-like material. Raw bytes and matched
text remain in the authoritative case on A. Evidence contains hashes and span
coordinates, never the matched string.

**Agronomic, conditionally transferable:** crop, cultivar, phase, symptoms,
treatment history, dates, rates, measurements, observations, weather and field
conditions. This material may cross A→B only inside the sanitized reconstruction
after the canonical leak scanner passes.

The boundary and rules are identical for TEST and CLIENT cases.

## Text state machine

The non-LLM flow is:

```text
raw UTF-8 intake/transcript on A
  → privacy detection
  → deterministic span proposal (deterministic-redaction-v1)
  → canonical placeholders
  → sanitized candidate
  → unchanged canonical privacy scanner
  → AUTO_CLEAR or PRIVACY_REVIEW_REQUIRED
  → OutboundBundleStore.materialize only after AUTO_CLEAR
  → read-back privacy scan after materialization
```

Known project placeholders (`[CLIENT]`, `[FARM]`, `[FIELD]`, `[CONTACT]`) remain
compatible. Newly detected identities use `[ORGANIZATION]`, `[PERSON]`,
`[FIELD]`, `[ADDRESS]`, `[CONTACT]`, `[LOCATION]`, `[LINK]`, `[LOCAL_PATH]` and
`[A_ONLY_ID]`. The redactor replaces only selected spans. All other free-text
characters are copied after NFKC normalization, so crop, dates, symptoms,
treatments and measurements remain reviewable.

Organization deny rules for `ООО`, `АО`, `ЗАО`, `ПАО`, `КФХ`, `ИП`,
`хозяйство` and `агрофирма` were not removed or whitelisted. The sanitized
candidate must pass those same rules. Secret-like data is replaced in the
candidate but remains a hard `PRIVACY_REVIEW_REQUIRED` condition.

`AUTO_CLEAR` means every finding was deterministically removed and the re-scan
passed. `PRIVACY_REVIEW_REQUIRED` means the pipeline cannot establish safe
automatic eligibility. It creates no bundle and no provider job. The dashboard
is read-only for this artifact; a future manual correction, if implemented,
must be a separate audited revision with before/after hashes.

## A-only evidence and failure timeline

Each text input creates
`privacy_redactions/redaction_<sha256>.json` with:

* raw byte hash and sanitized text/hash;
* source revision, stage, role, rule version and timestamp;
* stable finding codes before and after scanning;
* disposition and hold reason codes;
* normalized Unicode span offsets, category, placeholder, rule ID and hash of
  the matched text;
* evidence hash over the complete record.

The evidence ID is content bound and files are exclusive/immutable. No matched
identity value is stored in span metadata. Holds also append an idempotent
`privacy_redaction_hold` record to `privacy_timeline.jsonl`. It states the
case/revision/stage, rule and categories, `fail_closed=true`,
`outbound_bundle_created=false` and `provider_dispatched=false`, without raw
sensitive text.

The authenticated A-side Privacy dashboard lists redaction records and shows
only the sanitized candidate, categories, offsets, hashes, scan results and
status. It provides no free-text editor or clearance bypass.

## Media storage model for new intake cases

MAX attachments assembled after this release have three separate layers:

1. `original_media/photos|voice/<sha256>.blob` is the exact attachment payload,
   created once with mode `0400` and verified by its content address. No resize,
   EXIF extraction, decoding or audio conversion writes to this path.
2. `photos/*` and `voice*.mp3` are working derivatives. Images are always
   decoded, orientation-normalized, resized when required and re-encoded without
   metadata. Audio is canonicalized separately.
3. Outbound images are independently decoded and re-encoded as sanitized JPEG
   by `pillow-jpeg-reencode-v2`, then scanned and hashed again.

`media_provenance.json` binds original blob hash and size to the controlled
working path/hash and, after durable bundle materialization, to bundle hash,
canonical filename, sanitizer version and sanitized outbound hash. The wire
model contains only the sanitized bytes, canonical slot/position and safe
hashes. Original blobs, source filenames, EXIF and GPS stay on A.

The invariant applies to cases assembled through the intake pipeline after this
release. Historical case `2026-09-13_001` is immutable evidence of the first
failed physical attempt. It is not migrated and no existing working file is
misrepresented as a missing original attachment. Counterfactual validation uses
`scripts/replay_privacy_case.py` on a copy and creates no remote job or provider
call.
