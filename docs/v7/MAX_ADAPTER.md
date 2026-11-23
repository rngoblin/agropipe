# MAX adapter contract — offline implementation

Reviewed 2026-11-19. `MAXAdapter` accepts only the explicit `MockMAX` implementation. It authenticates `X-Max-Bot-Api-Secret` with constant-time bytes comparison before parsing a bounded JSON body. A synthetic `message_created` fixture models sender numeric user_id, is_bot=false, dialog recipient and body mid/text/image attachments. Only private client dialogs are admitted. Scope+message ID and immutable content digest prevent duplicate cases or conflicting replays. Grant validation, quota admission, case/job creation and ingress identity commit in one SQLite transaction.

Activation codes are consumed separately and never stored in event/case bodies. Access tokens contain 256 random bits; only SHA-256 verifiers persist. Identity binding, expiry, revocation and accepted-case quotas are enforced transactionally. Hash-only storage is appropriate for random high-entropy tokens; no password hashing claim. Original images are decoded/validated before admission and sanitized again in durable normalization. Mock attachment URLs resolve only through an in-memory fixture map; arbitrary URL fetching/SSRF is not implemented. Invalid/unauthorized input has fixed Russian feedback; these responses are returned locally, not sent as bot messages.

Delivery requires current approved immutable PDF, matching recipient admission and valid access. One outbox row per report and immutable delivery intent precede external invocation. The fake remote deliberately creates a new message on every send: prevention of duplicates comes from the application state machine, not hidden mock idempotency. A successful ack is cross-checked against independent fake-remote receipt identity, recipient and PDF digest. Timeout/crash is UNKNOWN; no automatic repeat. Recovery fences stale senders. Authenticated reconciliation requires positive receipt proof and retains original UNKNOWN history. Revocation/expiry stops dispatch after approval; such rows stay pending and are skipped without blocking eligible clients; a reconciled already-delivered message is recorded as fact.

The fake external service uses its own private SQLite DB, outside the application backup. That distinction models provider state surviving application restart. No genuine MAX transport, webhook registration, file-upload negotiation or network receipt lookup is present. A replacement must preserve these invariants and explicitly change the live-HOLD guard after separate authorization and tests; it is not enabled by configuration alone.

Official references: [webhook secret and delivery](https://dev.max.ru/docs-api/methods/POST/subscriptions), [message objects](https://dev.max.ru/docs-api/objects/Message/), [send API](https://dev.max.ru/docs-api/methods/POST/messages), [media flow](https://dev.max.ru/docs-api/use-cases/sending-messages/media). Current documentation calls for `platform-api2.max.ru` and updated trusted certificates; public HTTPS is required for webhook delivery. Validate trust configuration separately; never disable certificate verification. Do not register v7 as production consumer during offline work. API request acknowledgments are not proof that a human read the report.

## 2026-11-20 preparation update

`max_http.MAXHTTPTransport` implements the documented wire shapes and bounded
media access, covered by mocked HTTP tests. It is not yet connected through the
MockMAX-only live guards. Its acceptance receipt is local binding to a returned
MAX acknowledgment, not the independent fake-remote proof used by MockMAX.
For current owner choice (same bot), routing, ACK deadline and restart-persistence
gaps, use [the updated pilot route](MAX_TEST_STRATEGY.md). No live readiness claim.

## 2026-11-23 scoped pilot implementation

Supersedes the earlier MockMAX-only status: MAXHTTPTransport can now receive pilot
attachments only with a pinned pilot user/bot; real delivery additionally requires
an unconsumed database permit for one approved outbox/PDF/recipient. No global live
flag was added. `max_pilot.Receiver` provides persisted-before-ACK intake separately
from attachment download. Production routing is not connected. The first live test
uses the delivery-only alternative, so no webhook/legacy changes are necessary.
API_ACCEPTED is recorded separately from recipient confirmation; no inference occurs
in `max_pilot_cli`. See MAX_TEST_STRATEGY.md for exact operator steps and recovery.

## First authorized pilot: diagnostic correction

The PDF upload checkpoint exists, but the first send outcome is UNKNOWN; a read-only
chat query found no matching recent file and the owner reported no PDF received.
No resend or reconciliation was performed. The original HTTP rejection category
was lost because Conflict inherits ValueError and was caught as a transport failure.
That masking defect is corrected. Scoped deliveries now append immutable, sanitized
MAX_TRANSPORT_EVENT records before proceeding: phase, HTTP status, response hash,
allowlisted provider error code, elapsed time and ACK validation. No raw body, token,
header or signed URL is stored in those diagnostics. Storage failure stops progression.
The historical provider failure cannot be retrospectively classified; file-not-ready
is a hypothesis, not a proven root cause. Old authorization stays consumed.
