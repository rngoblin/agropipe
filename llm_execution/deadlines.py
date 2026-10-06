"""Bounded local waiting; an elapsed deadline never authorizes another inference."""
from __future__ import annotations

import math
import threading
from concurrent.futures import Future, TimeoutError as FutureTimeout
from dataclasses import dataclass
from typing import Callable, Any


@dataclass(frozen=True)
class DeadlineBudget:
    attempt_seconds: float
    sdk_margin_seconds: float = 10.0
    commit_margin_seconds: float = 15.0
    transport_margin_seconds: float = 15.0
    job_ttl_seconds: float = 600.0

    def __post_init__(self):
        values = (self.attempt_seconds, self.sdk_margin_seconds,
                  self.commit_margin_seconds, self.transport_margin_seconds,
                  self.job_ttl_seconds)
        if any(not math.isfinite(v) or v <= 0 for v in values):
            raise ValueError("deadline budgets must be finite and positive")
        if self.sdk_margin_seconds >= self.attempt_seconds:
            raise ValueError("SDK margin must fit inside attempt budget")
        if self.http_seconds >= self.job_ttl_seconds:
            raise ValueError("job TTL must leave reconciliation time")

    @property
    def sdk_seconds(self):
        return self.attempt_seconds - self.sdk_margin_seconds

    @property
    def worker_seconds(self):
        return self.attempt_seconds + self.commit_margin_seconds

    @property
    def http_seconds(self):
        return self.worker_seconds + self.transport_margin_seconds


class AttemptDeadlineExceeded(TimeoutError):
    pass


class AttemptCapacityExceeded(RuntimeError):
    pass


class BoundedCalls:
    """Keep capacity occupied until the actual call ends, including late calls.

    Daemon threads cannot cancel remote work. Optional late evidence is observed;
    the caller has already persisted AMBIGUOUS. No automatic retry occurs here.
    A permanently stuck call consumes a slot until process restart, rather than
    creating an unbounded queue of detached calls.
    """
    def __init__(self, capacity: int = 2):
        self._capacity = threading.BoundedSemaphore(capacity)

    def run(self, call: Callable[[], Any], timeout: float, *, on_late=None):
        if not math.isfinite(timeout) or timeout <= 0:
            raise ValueError("attempt deadline must be finite and positive")
        if not self._capacity.acquire(blocking=False):
            raise AttemptCapacityExceeded("provider call capacity exhausted")
        future = Future()

        def worker():
            try:
                future.set_result(call())
            except BaseException as exc:
                future.set_exception(exc)
            finally:
                self._capacity.release()

        thread = threading.Thread(target=worker, name="provider_attempt", daemon=True)
        try:
            thread.start()
        except BaseException:
            self._capacity.release()
            raise
        try:
            return future.result(timeout=timeout)
        except FutureTimeout as exc:
            if future.done() and isinstance(future.exception(), TimeoutError):
                # Preserve the SDK exception's known usage/HTTP request ID.
                # Its disposition is still ambiguous in the provider adapter.
                raise future.exception()
            if on_late is not None:
                def observe(completed):
                    error = completed.exception()
                    on_late(None if error else completed.result(), error)
                future.add_done_callback(observe)
            # A provider's own TimeoutError also conservatively becomes ambiguous.
            raise AttemptDeadlineExceeded("provider attempt deadline elapsed") from exc
