# Dashboard v2 workflow actions

## Common guard

Every command is POST-only, requires an authenticated operator and CSRF token, and carries the state token observed when the page was rendered. A changed token returns HTTP 409 with a refresh instruction.

The audit `started` record must commit before the domain mutation. If audit integrity is unavailable, the mutation is rejected.

## Classify case

Writes validated `operator_metadata.json` through the atomic state layer. Allowed values are `test` and `client`. An absent marker is displayed as `unclassified`. No delete or archive action exists.

## Approve exact publication

The server repeats all checks at POST time:

- `publication.json` exists and validates;
- submitted revision equals the current revision;
- submitted PDF SHA-256 equals the current publication artifact;
- `.CASE_MUTATION.json` is absent;
- `NEEDS_REVIEW` and `PRIVACY_REVIEW_REQUIRED` are absent;
- no HIGH or CRITICAL integrity finding is active;
- delivery is not already `SENDING`, `SENT` or `STUCK`.

Successful dashboard approval writes an `APPROVED` marker with `delivery_mode=operator_hold`. A duplicate approval cannot create another marker or silently approve a newer revision.

## Send exact artifact

Send is available only after approval and only for a case explicitly classified `client`. TEST/SMOKE and unclassified cases are blocked in the backend.

The command revalidates revision, PDF hash, approval binding, recipient and workflow state, then atomically creates one `SEND_REQUESTED` marker. The existing bot delivery loop performs upload and send. It writes `SENDING` before the external send and `SENT` after confirmation.

Repeated POST, refresh or button spam cannot create a second request. Once `SENT` exists the delivery loop skips the case. If `SENDING` survives interruption or an external result is ambiguous, `STUCK` blocks automatic retry.

## Integrity scan

The System page exposes a POST action named Run read-only integrity scan. It invokes `case_state.scan_cases`, records the action and shows findings. It never repairs or deletes anything.

## Intentionally absent

- LLM extraction or reasoning execution;
- report rendering when a validated report input is not already present;
- generic ingress retry;
- generic delivery retry from STUCK;
- case deletion;
- shell, sudo or service restart.
