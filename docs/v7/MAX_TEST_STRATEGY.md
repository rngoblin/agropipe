# MAX pilot preparation — existing bot, 2026-11-20

Owner decision: use the existing bot, not a separate test bot. This supersedes the
previous separate-bot requirement. No routing change, subscription mutation,
message, upload or real MAX API request was performed in this iteration.
Financial and delivery HOLD remain. v6.6 code/services are untouched.

## Concrete route (proposed, not deployed)

Existing MAX webhook → authenticated ingress with a **single pinned routing
choice per bot + message ID** → owner/test-user allowlist → isolated v7
`MAXAdapter.receive` → access grant + durable case → existing Qwen Pipeline
(OBSERVING, REASONING, VALIDATING) → report renderer → operator APPROVE → durable
outbox → upload PDF → one POST /messages → accepted message ID.
All other users continue to v6.6. No mirror subscription, no competing long poll,
no fallback to v6.6 after a v7 timeout/UNKNOWN. Retries of an incoming event must
return to its original destination, even after an allowlist change. On rollback,
new traffic returns to v6.6; already pinned v7 cases remain in v7 for recovery.

The routing boundary is not yet implemented/deployed. It is a necessary approved
change to the existing bot's ingress path; it cannot truthfully be called a live
isolated test with absolutely no routing change. First exercise routing offline,
then request explicit permission for a one-user pilot. Keep v6.6 executable and
its database unchanged. Do not change MAX subscriptions just to test v7.

## Checked implementation and remaining connection work

- `MAXAdapter` already validates the webhook secret, dialog sender, grant, quota,
  1–4 images and deduplicates durable cases. `/activate TOKEN` is processed before
  case storage; activation secrets do not enter prompts. For the pilot use one
  message with four image attachments, first text line `winter_wheat`, then context.
  Multi-message album assembly is not implemented; do not claim it is supported.
- `dashboard.create_app(..., max_adapter=...)` exposes `/webhook`. Currently it
  downloads through the transport before ACK; live intake must durably queue the
  event before the documented 30-second ACK deadline, then fetch attachments.
  A 4-photo HTTP fetch must not occupy the webhook deadline. Do not wire live
  transport into this synchronous path unchanged.
- `max_http.MAXHTTPTransport` now prepares real HTTP request/response shapes,
  tested exclusively through `httpx.MockTransport`. Constructor performs no I/O.
  Caller supplies a dedicated client, verified TLS and explicit media-host
  allowlist. API credentials are sent only to the API origin; media URLs cannot
  redirect. Downloads are bounded to 2 MB and verified again by image decoder.
- `MAXAdapter` and `delivery.run_once/reconcile` deliberately still reject this
  transport (`live_max_hold`). Replace those guards only with one-case/user scoped
  authorization, not a global bypass. No environment flag currently enables it.
- The existing Pipeline is usable, but the new MAX case needs its **own** financial
  authority for two paid calls. Prior canary permissions are consumed. Recalculate
  reserve and aggregate exposure at authorization time; do not copy old permits.
- Approval binds an immutable PDF revision to the admitted recipient. The wire
  transport negotiates file upload, uploads bytes, sends one message and verifies
  recipient/mid/attachment token. `receipt()` binds the local PDF digest to the
  returned acceptance. It does NOT independently verify remote bytes or reading.
- Existing outbox persists intent before dispatch; timeout/crash becomes UNKNOWN,
  never redispatches. HTTP 200 alone without matching acknowledgment is insufficient.
  `attachment.not.ready` currently stops with no automatic retry. A lost response
  has no verified operation-ID lookup in MAX: retain UNKNOWN for operator review.
- Before wiring delivery, split/stage upload or extend its 60-second lease to cover
  all upload/send timeouts. Persist the uploaded token securely so approval/restart
  cannot recreate an upload/send accidentally. The current wire adapter's in-memory
  receipt alone is not a restart reconciliation store.

## Pilot acceptance sequence, after separate authorization

1. Record actual bot identity and existing subscription using read-only GET /me
   and GET /subscriptions with the existing bot token (protected environment only).
   Record pilot user ID, existing ingress address, verified TLS trust and rollback.
2. Prepare separate v7 DB/attachments, access grant quota=1 and backup; test one-user
   pinned routing offline, including duplicate delivery and v7 outage. Do not import
   or run legacy modules as test helpers.
3. After the owner permits routing and exactly scoped inference/delivery, route only
   that user's single message to v7. Check stored case/photo hashes before paid work.
4. Two-stage inference → validated PDF → explicit operator approval of that revision.
   Allow exactly one PDF delivery to that user. Other delivery remains held.
5. Compare returned mid/recipient with the test conversation; archive immutable usage,
   outputs and acknowledgment. Any uncertainty stops; no second send or paid retry.

Offline reproduction (repository root):

```sh
/Users/Ouroboros/AUTOMATIZATION/.venv/bin/python -m unittest discover -s tests/v7 -q
```

The existing lifecycle suite covers full mocked MAX → case → inference → PDF →
approval → outbox, access failures, duplicate intake, crash/restart and lost ACK.
`test_max_http.py` adds upload/send wire contract, secret/origin isolation, recipient
binding and zero retry after timeout/not-ready. These are NOT live compatibility proof.

## Official contract checked 2026-11-20

[Webhook](https://dev.max.ru/docs-api/methods/POST/subscriptions): trusted HTTPS 443,
secret header, ACK deadline; retain existing subscription until an approved cutover.
[Message](https://dev.max.ru/docs-api/objects/Message): sender/recipient/body.mid,
image payload.url has expiry. Do not log signed media URLs.
[File upload flow](https://dev.max.ru/docs-api/use-cases/sending-messages/media):
POST /uploads?type=file → multipart field data → token → file attachment.
[Send](https://dev.max.ru/docs-api/methods/POST/messages): API origin
`https://platform-api2.max.ru`, Authorization header, user_id recipient.
Verify the required trust chain; never disable certificate validation.
