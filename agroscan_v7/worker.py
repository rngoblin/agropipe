"""One bounded unit of work; handlers are injected, never discovered from env."""

from .store import Conflict


def run_once(store, handlers, *, lease_seconds=60):
    job = store.claim(lease_seconds=lease_seconds)
    if job is None:
        return False
    try:
        handler = handlers[job["stage"]]
        result = handler(store, job["case_id"])
        store.complete(job["lease"], result)
    except Exception:
        # No provider exception text or payload enters diagnostics. A stale worker
        # cannot change the outcome of a lease already recovered by another worker.
        try:
            store.fail(job["lease"])
        except Conflict:
            pass
        raise RuntimeError("stage_failed") from None
    return True
