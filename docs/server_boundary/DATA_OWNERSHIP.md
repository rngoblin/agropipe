# Data ownership at the Server A and Server B boundary

## Governing rule

Server A is the client and data-controller plane. It owns client identity,
local case state, privacy decisions, deterministic calculations, accepted
artifacts, reports and delivery.

Server B is a temporary LLM execution plane. It receives one authenticated,
sanitized and immutable job under opaque identities. It cannot derive the
client, local case name or local filesystem location from those identities.

## A-only data

The following data must never appear in a remote job, result or B log:

* MAX user ID, username and webhook metadata;
* phone, email, messaging handle and other contact data;
* real client, farm, field and internal account identifiers;
* local case ID and any `cases/<real-client-case-id>` identity;
* local absolute filesystem paths;
* internal operator identity and human-review actor identity;
* credentials, API keys, authorization values and machine secrets;
* delivery tokens and client delivery history;
* original image metadata, EXIF and GPS;
* the A-side mapping between a local case revision and a remote job.

Server A persists that mapping under its local case in `remote_jobs/<job_id>`.
The immutable `mapping.json` contains the local case ID, exact P0.4 request ID,
case revision, input manifest hash, remote checksum, expiry and idempotency key.
`local_request.json` and the exact resumable `remote_job.json` remain beside it.
Server B never receives these A-only files as files or paths.

## Conditionally transferable data

### Intake

Purpose on B – extraction needs the agronomic facts stated by the client.

Transfer form – a newly constructed allowlisted document. Safe agronomic
fields reuse the whitelist from `outbound_config.yaml`. Farm and field identity
are omitted. Region is reduced to oblast, krai or republic. The explicit
`deterministic-redaction-v1` A-side stage replaces known and detected identity
spans with canonical placeholders, records immutable hash/span evidence and
runs the unchanged scanner again. Unresolved or secret-like findings enter
`PRIVACY_REVIEW_REQUIRED` and reject bundle creation.

Original required – no. B receives only the sanitized reconstruction.

Identity substitute – none. The job has an opaque `job_id`.

### Transcript

Purpose on B – extraction may need observations and harvest intent supplied by
voice.

Transfer form – UTF-8 text after the same deterministic redaction, A-only
evidence record and fail-closed re-scan as intake free text.

Original required – no. Audio and original transcript provenance remain on A.

### Photographs

Purpose on B – extraction needs visual evidence.

Transfer form – an A-side re-encoded JPEG copy after explicit media privacy
approval. The exact original attachment is stored separately as an immutable
content-addressed A-only blob; the working image and outbound JPEG are distinct
derivatives. The outbound copy is opened again to prove that EXIF is empty. Its manifest
contains only position, a controlled semantic slot, MIME, byte count, hash,
sanitized flag and sanitizer version.

Original required – no. Original filename, path and metadata do not cross.

A-side provenance – `media_provenance.json` binds original hash → working hash
→ exact sanitized outbound hash. This invariant applies to newly assembled
intake cases. Historical `2026-09-13_001` is not backfilled because its original
attachment bytes no longer exist as distinct blobs.

Identity substitute – controlled slot names such as `field` and `split`, or
`other`, plus ordinal position.

### Extraction, SCORE and cropcalc

Purpose on B – reasoning consumes these exact domain inputs.

Transfer form – validated JSON. Farm and field values are nulled, detailed
region is removed or reduced, and frame filenames are normalized. A direct
recursive privacy scan rejects forbidden metadata and values.

Original required – only the domain structure is required. A keeps its original
authoritative snapshots for final validation.

### Reference data

Purpose on B – reasoning requires the applicable versioned crop refbook.

Transfer form – content and hash in the ordered sanitized artifact manifest.
B compares it with the locally installed repository copy when rebuilding the
P0.4 request.

Original required – the exact approved revision is required, but it contains no
client identity.

### Crop, phase, observations, coarse region and dates

Purpose on B – they are domain evidence for extraction or reasoning.

Transfer form – sanitized intake or validated structured artifacts. Coarse
region and agronomic dates are allowed. Coordinates, settlement and identity
are not.

Identity substitute – hashes may identify exact content revisions. They never
replace a person or client identity.

## B-generated data

B may generate and return:

* normalized provider status;
* validated extraction or reasoning JSON;
* output hash;
* provider-neutral provider and model names;
* provider request ID when a future adapter supplies one;
* token usage when available;
* attempt number, validation state and latency timestamps;
* normalized failure category;
* request and result integrity hashes.

B does not return temporary paths, raw prompt content, raw provider response,
image content, local B attempt references or secret values.

## A-authoritative data and state

Only Server A may decide and persist:

* client and user identity;
* complete intake and original media;
* case revision and authoritative case state;
* geo, weather, cropcalc and SCORE artifacts;
* cancellation, expiry and human-review decisions;
* correlation mapping and accepted remote result;
* active `extraction.json` and `reasoning.json` publication;
* human corrections and approval;
* final `case.json`, report, PDFs and client delivery.

B validation is necessary but not sufficient for publication. A authenticates
the result, checks its hashes and correlation, proves that the local P0.4
request is still fresh, reruns P0.3 structural and existing semantic validation,
then publishes with exclusive creation.

## Safe subset of P0.4 `LLMRequest`

Safe on wire:

* stage;
* prompt ID, version and hash;
* expected output schema;
* provider-neutral generation requirements;
* attempt number;
* ordered artifact roles, MIME, sizes, hashes and sanitized content;
* ordered media position, controlled slot, MIME, size, hash and sanitized copy;
* creation and expiry timestamps.

A-local and prohibited on wire:

* P0.4 `case_id`;
* original P0.4 `request_id`;
* `case_revision` and input manifest when they contain local path metadata;
* prompt repository path;
* artifact scope and relative filesystem path;
* original media relative path and filename.

Server B reconstructs a new P0.4 `LLMRequest` using a request ID derived only
from opaque `job_id` and safe temporary filenames. This reuses the P0.4
executor without making its local filesystem contract a public protocol.

## Wire contracts

### Signed envelope `agro.remote_llm.signed_envelope/v1.0`

Fields – `schema`, `protocol_version`, `direction`, `payload_type`, `key_id`,
`nonce`, `issued_at`, `expires_at`, `payload_sha256`, `payload`, `signature`.

### Job `agro.remote_llm.job/v1.1`

Fields – `schema`, `protocol_version`, `job_id`, `correlation_id`, `stage`,
`prompt_id`, `prompt_version`, `prompt_hash`, `expected_output_schema`,
`outbound_bundle`, `privacy_clearance`, `input_artifacts`, `ordered_media`,
`generation`, `attempt_number`,
`created_at`, `expires_at`, `idempotency_key`, `payload_sha256`,
`request_checksum`.

Each artifact has `position`, `role`, `media_type`, `content_base64`,
`size_bytes`, `sha256`, `sanitized`, `sanitizer_version`.

Each image has `position`, controlled `slot`, `media_type`, `content_base64`,
`size_bytes`, `sha256`, decoded dimensions/pixel/memory values, `sanitized`,
`sanitizer_version`.

The bundle manifest binds stage, opaque source revision, policy and sanitizer
versions, ordered artifact/media hashes, materialization time and exact bundle
hash. The public clearance proof binds that exact hash and hash lists without
carrying the A-side actor identity.

### Result `agro.remote_llm.result/v1.0`

Fields – `schema`, `protocol_version`, `job_id`, `correlation_id`,
`request_checksum`, `status`, `attempt_status`, `output_schema_id`,
`validated_structured_output`, `output_sha256`, `validation`,
`error_category`, provider-neutral `provenance`, `started_at`, `finished_at`,
`result_checksum`.

The protocol status set is `created`, `sent`, `accepted_by_b`, `running`,
`succeeded`, `failed`, `expired`, `rejected`, `cancelled` and
`unknown_ambiguous`. It is not reduced to a boolean.
