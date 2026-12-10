"""Client and Dashboard status for the same durable commercial operation."""

HOLD = "(SELECT CASE WHEN c.state='DELIVERING' THEN delivery_hold ELSE inference_hold END FROM controls)"
RETRY_LIMIT = 5
STALE_SECONDS = 300
RUNNING = frozenset(("RECEIVED", "NORMALIZING", "OBSERVING", "REASONING",
                     "VALIDATING", "RENDERING", "RETRY_WAIT", "DELIVERING",
                     "QUALITY_INPUT_RECEIVED"))


def status(state, updated, error, failures, now, *, held=False):
    if state not in RUNNING:
        return state
    if held or failures >= RETRY_LIMIT:
        return "SERVICE_PAUSED"
    if error:
        return "SERVICE_RETRY"
    if now - updated >= STALE_SECONDS:
        return "SERVICE_WAIT"
    return state


def view(row, now):
    row = dict(row)
    row["status"] = status(row["state"], row["updated"], row.get("error"),
                           row.get("failures") or 0, now, held=row.pop("held", False))
    return row
