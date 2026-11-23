# MAX one-PDF pilot — ready offline, 2026-11-23

Production remains unchanged. The actual routing point is `bot.py:/webhook`, before
`IngressStore.accept`. Connecting a selector there requires a separately approved
production routing change. No second subscription or competing long poll is used.
For the FIRST test use the implemented **delivery-only alternative**: the existing
bot sends an existing approved PDF from a separate private v7 database to one
allowlisted user. It requires no webhook change and no Qwen request.

## Implemented ingress (not registered/deployed)

`max_pilot.initialize(store, user_id, bot_id)` pins exactly one user/bot pair.
`Receiver.accept` authenticates the secret, checks bot/dialog identity and access,
then commits the complete v7 event (including attachment URLs/metadata) before ACK.
Foreign events are pinned to v66 with metadata only; their body goes to the supplied
existing handler. Without that handler, the isolated endpoint returns 503, never a
false production ACK. Body replay preserves the existing handler's request bytes.
No live ingress connection was made. The existing v6.6 webhook still owns all traffic.

Duplicate mid + identical content returns the same identity; changed content is a
conflict. `Receiver.work_once` downloads outside the ACK path and feeds the existing
MAXAdapter, whose atomic admission creates the durable case. Lease/restart recovery
can repeat a read-only download but cannot create a second case. Access is checked
again at admission. Activation codes are handled separately, never queued raw.
Signed media URLs stay in the private v7 SQLite backup; do not export raw events to
ordinary logs. HTTP transport restricts HTTPS media origins, refuses redirects,
bounds bytes, and passes images through the existing decoder/normalizer.

After admission use existing `Pipeline`, `report.run_once`, approval and delivery.
Global financial authority is unchanged: live Qwen still requires a fresh scoped
permit. The delivery-only CLI imports no inference runner and never invokes it.

## One-use delivery

`max_pilot_cli prepare` backs up a v7 database exclusively, binds an existing PDF
and validated case to the pilot user, and leaves approval/permit absent. Source DB,
PDF, model results, billing history and v6.6 remain unchanged. Embedded source photos
and normalized attachments are included in the backup. Never use a v6 database.

Only after explicit owner approval, `authorize` approves that exact immutable report
and creates a one-hour, one-outbox permit bound to recipient, PDF hash and bot ID.
`send` verifies bot identity with GET /me before dispatch; token comes only from
`AGROSCAN_V7_MAX_BOT_TOKEN`. Optional `AGROSCAN_V7_MAX_CA_BUNDLE` specifies trusted CA.
TLS stays enabled; HTTP debug/info logs are disabled in the isolated CLI process.

Existing delivery transaction consumes the permit and writes the immutable attempt
before upload/network I/O. Global delivery HOLD remains ON for everything else.
Upload token/digest are committed privately before POST /messages; a persistence or
lease failure prevents send. A crash never resumes this send automatically. The
180-second delivery lease covers the normal three HTTP operations (10-second phase
timeouts); stalled/expired work becomes UNKNOWN and cannot reuse authorization.

A matching response is `API_ACCEPTED` / case `DELIVERY_ACCEPTED`, **not proof of
recipient delivery or reading**. Returned mid is retained in the immutable outcome.
Owner must confirm seeing the PDF in MAX separately. Lost ACK, HTTP failure or
process crash retains UNKNOWN; no retry, no second upload/send. Existing fake
transport's reconciliation is not presented as real provider reconciliation.

## Commands (repository root, owner terminal)

```sh
PY=/Users/Ouroboros/AUTOMATIZATION/.venv/bin/python
# Safe offline acceptance:
"$PY" -m unittest discover -s tests/v7 -q
# Safe monitoring of already prepared isolated pilot:
"$PY" -m agroscan_v7.max_pilot_cli status --db /Users/Ouroboros/.codex/agroscan-canaries/max-pilot-20261123/pilot.sqlite
```

Generic preparation: `python -m agroscan_v7.max_pilot_cli prepare --db NEW_PRIVATE_DB
--source-db SOURCE_V7_DB --case CASE_ID --pdf EXISTING_PDF --user-id TEST_USER_ID
--bot-id EXISTING_BOT_ID`. Both IDs are pinned; changing either requires a different
isolated DB, never editing a historical permit.

After separate permission only: `authorize --db PILOT_DB --report-id REPORT_ID`,
then `send --db PILOT_DB --permit-id RETURNED_PERMIT_ID`. All commands use
`python -m agroscan_v7.max_pilot_cli`. Do not rerun authorization or resubmit after
UNKNOWN. Status is read-only. The prepared operational directory contains the exact
one-shot script; it was NOT executed. Credentials must exist in its environment;
never put them in command arguments, source, git, reports or shell history.

## Evidence

Full mocked lifecycle exercises intake → case → inference mocks → PDF → approval →
outbox. Pilot tests cover persisted-before-ACK, absent/wrong auth, storage failure,
lost ACK, duplicate/conflicting events, foreign routing, worker restart after case
commit, saved-PDF delivery without Qwen, upload/send, expiry, HTTP failure, timeout,
crash, consumed authorization and global HOLD preservation.
The actual Report 2.1 PDF also completed upload/send/ACK via httpx.MockTransport in
an additional private backup. The separate live-prepared DB has zero permits and
zero outbox entries. No network MAX compatibility claim is made yet.

Official contracts: [webhook](https://dev.max.ru/docs-api/methods/POST/subscriptions),
[message](https://dev.max.ru/docs-api/objects/Message),
[file upload](https://dev.max.ru/docs-api/use-cases/sending-messages/media),
[send](https://dev.max.ru/docs-api/methods/POST/messages).
