# P1-preC – privacy, media and boundary hardening

## Result

P1-preC closes C-04 and M-05/M-06/M-10/M-11 by policy and architecture. The
system does not claim that regular expressions make PII technically impossible.
The enforced chain is:

```text
raw A-side material
  → deterministic identity detection and span redaction
  → immutable A-only redaction evidence
  → recursive automated deny checks
  → canonical media sanitization
  → immutable content-addressed outbound bundle
  → exact bundle hash
  → durable privacy clearance for that hash
  → signed transport
  → independent B-side integrity, policy, privacy and media validation
  → Mock-only execution
```

Server A remains provider-blind. Server B remains Mock-only. No external API or
provider was added.

## Threat model

The boundary assumes that raw case directories contain client identity, contact
data, precise location, original filenames and media metadata. It also assumes
that a malformed or oversized media file can consume excessive decode resources,
that a local symlink can point outside a case, and that an exception can contain a
signed URL or remote response body.

The signed A-to-B channel authenticates the sender, but B does not treat this as a
privacy verdict. B independently validates the exact bundle, clearance binding,
policy and sanitizer versions, every textual value and every decoded image.

The local operator and the local host remain trusted for an intentional human
review. A compromised Server A can sign unsafe content, but B still applies its
deny policy and media checks. No regex or heuristic is described as a complete
natural-language identity detector.

## Automated privacy gate

`server_boundary/privacy.py` is the canonical recursive gate for text, nested
dict/list values, Pydantic dumps and structured JSON free text. It applies NFKC
normalization and collapses unusual spaces before matching.

The deny policy covers:

* standard and common obfuscated email forms, including spaced `@`, `(at)`,
  `[at]`, `dot` and `точка`;
* phone candidates with international prefix, spaces, dashes and parentheses;
* explicit coordinate keys and range-aware decimal, signed or scientific
  latitude/longitude pairs;
* arbitrary HTTP(S), `www` and `file` URLs, so query identity and tokens cannot
  cross the boundary;
* POSIX and Windows absolute paths;
* messaging identity, credentials, source filenames and EXIF-like fields;
* organization markers and conservative obvious-person patterns.

Bare numeric pairs need coordinate-like precision or explicit signed/scientific
form. This keeps benign agronomy such as `pH 5.5, влажность 37.6` valid. Curated
tests also cover NPK, doses, percentages, dates, Latin crop names, temperature
and GDD.

## Deterministic identity redaction

`RedactionContext` exists only on A and is never a wire model. It is built from
known client, farm, field, representative, contact, MAX username, email, phone
and local identifier fields. Replacements are deterministic:

* client → `[CLIENT]`;
* farm → `[FARM]` or the compatible existing farm placeholder;
* field → `[FIELD]` or the compatible existing field placeholder;
* representative/contact → `[CONTACT]`.

Matching is NFKC-normalized and tolerates the basic Cyrillic/Latin homoglyphs
that occur in known values. Unknown inflected forms are not claimed to be solved
by morphology. `deterministic-redaction-v1` additionally proposes canonical
spans for organization forms/markers, obvious person names, field names,
contacts, addresses, precise locations, URLs, paths and local identifiers.
Organization scanner rules are unchanged; their markers must be absent from the
sanitized candidate.

Every intake/transcript pass creates immutable A-only evidence under
`privacy_redactions/`, including raw/sanitized hashes, sanitized text, rule
version, finding codes, hash-only span metadata, timestamp, source revision and
before/after scan results. A clean re-scan produces `AUTO_CLEAR`. An ambiguous
or secret-like case produces `PRIVACY_REVIEW_REQUIRED`, appends a safe durable
case event to `privacy_timeline.jsonl`, and creates neither bundle nor provider
job. The authenticated dashboard shows this sanitized evidence read-only.

## Outbound bundle

`OutboundBundleV1` contains:

* `agro.outbound-bundle/v1.0` schema and stage;
* opaque source revision hash;
* sanitized text and JSON artifacts in authoritative order;
* ordered canonical media with hashes and decoded dimensions;
* sanitizer versions and `agro.privacy/v1.0` policy version;
* materialization time and exact bundle SHA-256.

The hash covers the normalized manifest, every artifact byte, media byte and
ordering. Content-equivalent repeated request construction resolves to the first
immutable materialization, so a retry does not create a new logical job merely
because wall-clock time changed.

Bundles live under `remote_bundles/<bundle-hash>/bundle.json`. A semantic index
only points to immutable content and is verified before reuse. Transport sends
the bytes from the persisted remote job snapshot created from that bundle. It
does not rebuild the payload from mutable case files before send.

The wire object contains no local case ID, MAX identity, client/farm/field ID,
absolute path, original filename, webhook metadata or credential.

## Privacy clearance

`PrivacyClearanceRecordV1` is durable A-only evidence with clearance ID, exact
bundle hash, policy version, actor, timestamp, result, review type, exact text and
media hash lists, and optional note. Its `public_proof` excludes actor identity
and is the only clearance material included in the signed job.

Server B verifies the public proof hash and exact equality of bundle, policy,
text hashes and media hashes. Any changed byte, artifact order, media order,
sanitizer version or policy version produces a different bundle hash and makes
the old clearance stale.

`ServerAClient.prepare_privacy_preview()` and
`ServerAClient.approve_privacy_clearance()` are the minimal backend operator
primitives used by the authenticated Operator Dashboard. Preview reports stage,
sanitized content, media positions/dimensions, warnings and bundle hash. Approval
requires an A-side actor from the current authenticated dashboard session.

Reasoning bundles without media can receive `automated-only` clearance after all
deny checks pass. A case classified as CLIENT with images rejects the legacy
boolean compatibility input and requires a pre-existing named human clearance
for the exact bundle. The compatibility boolean can no longer create clearance.

### Operator clearance flow

The existing dashboard exposes `Privacy` without a separate application or auth
mechanism. Every list, detail and sanitized media preview route requires the
existing authenticated session. The clearance mutation is POST-only, requires the
existing CSRF token and records started plus completed or failed audit events.

The list shows the Server A case reference, stage, creation time, short bundle
hash, privacy policy version, media count, automated gate and clearance state.
Supported states are `NEEDS_REVIEW`, `CLEARED`, `STALE`, `BLOCKED` and `INVALID`.
No rejection state was added because downstream logic has no such state machine.

The detail page reads the persisted immutable bundle rather than rebuilding a
preview from raw case files. It shows the actual sanitized text/JSON artifacts and
the actual sanitized JPEG media with ordinal, slot, MIME, dimensions and hash. It
does not link to original media. Automated findings use stable reason codes and
human-readable labels; raw exceptions are not rendered.

`Approve privacy clearance` binds all of the following server-side before calling
the existing `OutboundBundleStore.approve()` implementation:

* authenticated operator identity;
* exact displayed bundle SHA-256;
* current `agro.privacy/v1.0` policy;
* current source revision and state token;
* exact text and media hashes;
* current sanitizer versions;
* successful automated privacy and integrity checks.

The durable A-only record stores the authenticated operator as actor. Transport
still carries only the public proof, never the actor. A repeated POST for the same
human-reviewed bundle returns the existing record and cannot create a conflicting
clearance.

`HUMAN_REVIEWED` and `AUTOMATED CLEARANCE` are displayed as distinct types.
Media can only have `HUMAN_REVIEWED`. A reasoning bundle without media may retain
the existing automated-only semantics after all deny checks pass.

If current stage inputs change, the old bundle becomes `STALE`. An approval POST
with an old state token returns conflict with `Bundle changed. Review the new
version before clearance.` The old record remains historical. A newly prepared
hash starts as `NEEDS_REVIEW` and requires its own approval.

Media job creation accepts only a pre-existing exact clearance ID. Therefore
CLIENT media cannot reach remote job construction before authenticated human
clearance. After clearance it may reach boundary preparation while Server B
remains Mock-only.

## Media sanitization

For cases assembled after the deterministic-redaction release, intake first
persists exact attachment bytes as immutable content-addressed A-only blobs in
`original_media/`. It then creates separate working photos/audio. The
`media_provenance.json` chain binds original hash to working hash and to the
sanitized outbound hash after bundle materialization. Historical case
`2026-09-13_001` is not migrated or backfilled.

Images are decoded on A and canonicalized to JPEG RGB by
`pillow-jpeg-reencode-v2`. The converted image info is cleared before writing.
B verifies JPEG format, content hash, byte size, dimensions, pixel/decode budget
and absence of non-empty EXIF, XMP, ICC, comment and Photoshop/IPTC metadata.

The current case corpus uses sanitized images around 840/843 × 1120 pixels. The
limits retain operational margin while rejecting hostile dimensions:

| Limit | Value |
|---|---:|
| Source image | 20 MiB |
| Width | 4096 px |
| Height | 4096 px |
| Total pixels | 16,000,000 |
| Estimated decoded RGBA memory | 64 MiB |
| Canonical wire JPEG | 512 KiB |
| Images per job | 12 |

Pillow decompression-bomb warnings/errors are converted to fail-closed privacy
errors. Malformed, truncated, oversized, metadata-bearing and hash-mismatched
media are covered by tests.

Audio never crosses A-to-B. Only text transcripts are eligible artifacts. Local
audio processing now enforces:

| Limit | Value |
|---|---:|
| Source audio | 20 MiB |
| Duration | 600 s |
| Channels | 2 |
| Sample rate | 48 kHz |
| ffprobe timeout | 10 s |
| ffmpeg timeout | 45 s |
| Captured diagnostic bytes | 16 KiB per stream |

All accepted audio is canonicalized to mono 16 kHz 64 kbit/s MP3 with metadata
removed. Timeout kills the process group. Atomic generation deletes partial
output. A failed `_raw_*` case append is moved to an opaque in-case quarantine,
preserving evidence without leaving raw media in an active filename.

## Path containment

`path_safety.safe_case_path()` rejects absolute paths, traversal, repeated URL
encoding, backslashes and symlinks, then proves resolved containment. Sensitive
dashboard routes use `open_case_file()`, which opens every component relative to
an already-open case directory with `O_NOFOLLOW`. This closes the check/open
symlink swap window rather than relying only on a string prefix or `resolve()`.

Photo, thumbnail input, audio and publication routes use bytes opened through
this boundary. Published PDF bytes are checked against the publication hash.
Case-directory symlinks, nested symlinks, another-case/outside targets and deleted
artifacts fail closed.

Server B ignores input filenames entirely. It maps validated artifact roles and
media slots to fixed local names inside a fresh `TemporaryDirectory`.

## Logging and errors

`safe_errors.py` provides the production-safe model:

* arbitrary exception strings are replaced by normalized categories;
* URLs retain only scheme, hostname, port and path, with credentials, query and
  fragment removed;
* bearer material, credentials, email, phone and local paths are redacted;
* response body, traceback and raw diagnostic fields are never stored;
* recursive redaction is applied to bot logs, dashboard audit details and Server
  B metadata logs;
* remote HTTP error bodies contribute only a bounded normalized error category.

Server B result persistence carries normalized error category, status, response
size/correlation metadata and hashes, never raw provider body or exception text.

## Recovery and idempotency

`remote_bundles/`, A-only clearance records and `remote_jobs/` are inside the case
directory, so P1-preB case snapshots include them. A submitted job also contains
its exact immutable remote job snapshot. Scanner diagnostics are read-only and
never repair missing evidence.

Logical job identity includes exact bundle hash, stage, prompt hash, expected
schema, generation requirements and attempt. A sanitizer output or policy change
therefore creates a different logical job. Before initial send, A rechecks current
case revision, persisted bundle, clearance and job equality. Reconciliation of an
already ambiguous delivery retains the existing P1-preB semantics.

Diagnostics report bundle missing/hash mismatch, missing or stale clearance,
policy mismatch, media/privacy failure and job mapping inconsistency.

## Tests

Targeted suites cover:

* privacy text adversarial and benign corpora;
* bundle materialization, clearance binding, mutation and CLIENT policy;
* EXIF, XMP, ICC, IPTC/comment, corrupt image, pixel limit and hash mismatch;
* audio bytes/duration/channels/rate, hard timeout and failed-temp quarantine;
* traversal, absolute/encoded paths, direct/nested symlink and TOCTOU swap;
* URL/query/body/contact/path redaction in durable audit and B metadata logs;
* coherent signed privacy-unsafe media rejected independently by B;
* bundle recovery evidence, scanner and logical idempotency;
* authenticated privacy list/detail/media access and POST-only clearance;
* CSRF, stale token, altered hash and automated hard-block rejection;
* double-submit idempotency, audit lifecycle and A-only actor binding;
* visibly distinct TEST automated clearance and CLIENT media enforcement.

The final regression result is recorded in the closure response and must be green
before P1-preC is complete.

## Closure matrix

| Finding | Status | Evidence |
|---|---|---|
| C-04 | CLOSED BY POLICY/ARCHITECTURE | Known-identity redaction, recursive deny gate, immutable exact bundle clearance, independent B gate, human CLIENT-media rule |
| M-05 | CLOSED | Durable actor/review/time record binds exact bundle, text hashes, media hashes and policy; actor is A-only |
| M-06 | CLOSED | Header/pre-decode dimensions, pixels and memory budget; bounded audio preflight and subprocesses |
| M-10 | CLOSED | Resolved containment plus component-wise `O_NOFOLLOW` open in dashboard; fixed B filenames |
| M-11 | CLOSED | Canonical recursive log redaction and normalized boundary/result error categories |

## Limitations

* Regex and conservative name patterns are defense in depth, not a mathematical
  PII guarantee.
* No general Russian NER, cloud DLP, face recognition or biometric identity is
  introduced.
* Unknown inflection or an identity visible in pixels still requires human review.
* Full physical host, filesystem and process-limit behavior remains unproven until
  P1.1 deployment on Server B.

## Deferred

P1-preD provisioning, physical Server B deployment, public dashboard exposure,
external providers, database migration, generic NLP/NER and automatic client-case
deletion remain outside this package.
