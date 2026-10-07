"""Read-only prepared-record audit. Never an execution or supersession authority."""
from datetime import datetime, timezone
from .reasoning_only import Authorization, _read, _open, ReasoningOnlyError
from .store import AJobStore


def inspect_prepared(driver, *, now):
    """Classify verified A state; independent B absence/fencing proof is still required.

    A historical validity check authenticates an expired record for audit only.
    It never replaces the current-time checks of authorize/prepare/dispatch.
    The caller supplies the driver bound to the record's original deployment.
    """
    if not isinstance(now, datetime) or now.tzinfo is None or now.utcoffset() is None:
        raise ReasoningOnlyError('aware lifecycle inspection time required')
    driver._route()
    record = _read(driver.root / 'authorization.json')
    material = Authorization.model_validate(_open(record, driver.secret))
    auth = driver._validate(record, now=material.authorized_at)
    pointer = _read(driver.root / 'prepared.json')
    job_id = _open(pointer, driver.secret)['job_id']
    store = AJobStore(driver.case)
    job = store.load_remote_job(job_id)
    driver._job(job, auth)
    expected = driver._binding(record, auth, job)
    if pointer != expected or _read(store.job_dir(job_id) / 'r08_ronly_binding.json') != expected:
        raise ReasoningOnlyError('immutable lifecycle binding mismatch')
    intent = (driver.root / 'dispatch-intent.json').exists()
    status = store.status(job_id).value
    classification = ('CONSUMED_OR_UNSAFE' if intent or status != 'created' else
                      'EXPIRED_UNDISPATCHED_CANDIDATE' if now >= auth.expires_at else
                      'PREPARED_UNDISPATCHED')
    return dict(classification=classification, job_id=job_id, job_state=status,
                authorization_sha256=record['sha256'], binding_sha256=pointer['sha256'],
                release=auth.route.release, expires_at=auth.expires_at.isoformat(),
                inspected_at=now.astimezone(timezone.utc).isoformat(), dispatch_intent=intent,
                dispatch_allowed=False, supersession_allowed=False,
                external_non_dispatch_proof='REQUIRED')
