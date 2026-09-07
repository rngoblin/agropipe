# Dashboard v2 architecture

## Role

Dashboard v2 is the authenticated Operator Control Plane on Server A. It does not replace `cases/`, execute LLM prompts, expose a provider UI or maintain a second workflow truth.

The command path is:

```text
HTML form → authenticated route → CaseCommandService → case_state atomic contract → cases/
                                      ↓
                              append-only audit
```

The read path is:

```text
cases/ + ingress SQLite + systemd read status → dashboard projections → HTML
```

## Process boundary

`agropipe-bot.service` and `agropipe-dashboard.service` are independent systemd units. Each has its own restart policy. Dashboard binds only to `127.0.0.1:8080`; bot binds only to `127.0.0.1:8000`. A failure of one process does not terminate the other.

Dashboard has no endpoint for shell commands, Python execution, file editing, `systemctl`, sudo or auto-repair.

## Authoritative state

Stages are derived from existing artifacts and markers. The precedence is `SENT`, `STUCK`, `SENDING`, `SEND_REQUESTED`, `APPROVED`, committed `publication.json`, reasoning, extraction and intake.

`publication.json` remains the report commit boundary. Approval is bound to its exact revision, case hash, PDF filename and PDF hash. `SEND_REQUESTED` adds an operator gate for dashboard approvals without changing the historical MAX-owner approval path.

`operator_metadata.json` is the minimal explicit test/client classification contract. Absence means `unclassified`; names are never interpreted heuristically.

## Future Server B boundary

The UI shows generic extraction and reasoning stages but contains no OpenAI or provider semantics. Until Server B exists, LLM execution is displayed as unavailable and no Run AI action is exposed.

## Failure behavior

- Missing stages render as unavailable, not as exceptions.
- One corrupt case is labelled `CORRUPT` and does not stop other cases.
- A stale form is rejected with HTTP 409.
- Dashboard restart invalidates in-memory sessions and repeats no action.
- `STUCK` never produces a generic retry control.
- The ingress reader opens SQLite in read-only/query-only mode and never loads payload bytes.
