"""Crash-safe filesystem publication primitives for Agropipe state."""
from __future__ import annotations

import fcntl
import hashlib
import json
import os
import stat
import tempfile
import time
import uuid
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Callable, Iterator, Mapping


class AtomicStateError(RuntimeError):
    """Base class for controlled state publication failures."""


class AtomicWriteConflict(AtomicStateError):
    """The target changed after the caller read its expected revision."""


class AtomicValidationError(AtomicStateError):
    """A candidate failed validation before publication."""


class AtomicDurabilityUncertain(AtomicStateError):
    """Replace completed but directory durability could not be confirmed."""

    def __init__(self, path: Path, cause: BaseException):
        super().__init__(f"directory fsync failed after publishing {path}: {cause}")
        self.path = path
        self.cause = cause
        self.final_is_valid = True


class CorruptStateError(AtomicStateError):
    """An authoritative file exists but cannot be decoded or validated."""

    def __init__(self, path: Path, reason: str):
        super().__init__(f"corrupt authoritative state {path}: {reason}")
        self.path = path
        self.reason = reason


FaultHook = Callable[[str, Path], None]
PathValidator = Callable[[Path], None]
PayloadValidator = Callable[[Mapping[str, Any], str], Mapping[str, Any] | dict[str, Any]]


class _AnyRevision:
    pass


ANY_REVISION = _AnyRevision()
TEMP_SUFFIX = ".tmp"
TEMP_TOKEN_LENGTH = 32
WRITE_CHUNK_BYTES = 64 * 1024


def sha256_bytes(content: bytes) -> str:
    return hashlib.sha256(content).hexdigest()


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def canonical_json_bytes(payload: Any) -> bytes:
    return (
        json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
        + "\n"
    ).encode("utf-8")


def pretty_json_bytes(payload: Any) -> bytes:
    return (json.dumps(payload, ensure_ascii=False, indent=2) + "\n").encode("utf-8")


def _checkpoint(hook: FaultHook | None, name: str, path: Path) -> None:
    if hook is not None:
        hook(name, path)


def _cases_root(path: Path) -> Path | None:
    resolved = path.resolve(strict=False)
    for parent in (resolved, *resolved.parents):
        if parent.name == "cases":
            return parent
    return None


def _lock_path(path: Path, cases_root: Path | None = None) -> Path:
    root = cases_root or _cases_root(path)
    if root is not None:
        state_dir = root.parent / ".state"
        state_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
        try:
            state_dir.chmod(0o700)
        except OSError:
            pass
        return state_dir / "cases_state.lock"
    lock_root = Path(tempfile.gettempdir()) / "agropipe-state-locks"
    lock_root.mkdir(parents=True, exist_ok=True, mode=0o700)
    try:
        lock_root.chmod(0o700)
    except OSError:
        pass
    token = hashlib.sha256(str(path.resolve(strict=False)).encode("utf-8")).hexdigest()
    return lock_root / f"{token}.lock"


@contextmanager
def state_lock(path: Path, *, cases_root: Path | None = None) -> Iterator[None]:
    """Cross-process exclusive lock shared by canonical writers and backup."""
    lock_path = _lock_path(path, cases_root)
    descriptor = os.open(lock_path, os.O_RDWR | os.O_CREAT, 0o600)
    try:
        try:
            os.fchmod(descriptor, 0o600)
        except OSError:
            pass
        fcntl.flock(descriptor, fcntl.LOCK_EX)
        yield
    finally:
        fcntl.flock(descriptor, fcntl.LOCK_UN)
        os.close(descriptor)


@contextmanager
def case_tree_lock(cases_root: Path) -> Iterator[None]:
    """Hold the same lock across a multi-artifact transition or snapshot."""
    with state_lock(cases_root / ".tree", cases_root=cases_root):
        yield


@contextmanager
def case_operation_lock(case_dir: Path) -> Iterator[None]:
    """Serialize a complete build, render or workflow transition for one case."""
    case_dir = Path(case_dir).resolve(strict=False)
    token = hashlib.sha256(str(case_dir).encode("utf-8")).hexdigest()
    lock_root = case_dir.parent.parent / ".state" / "case-locks"
    lock_root.mkdir(parents=True, exist_ok=True, mode=0o700)
    try:
        lock_root.chmod(0o700)
    except OSError:
        pass
    lock_path = lock_root / f"{token}.lock"
    descriptor = os.open(lock_path, os.O_RDWR | os.O_CREAT, 0o600)
    try:
        try:
            os.fchmod(descriptor, 0o600)
        except OSError:
            pass
        fcntl.flock(descriptor, fcntl.LOCK_EX)
        yield
    finally:
        fcntl.flock(descriptor, fcntl.LOCK_UN)
        os.close(descriptor)


@contextmanager
def bounded_file_lock(
    path: Path,
    *,
    shared: bool = False,
    timeout_seconds: float = 10.0,
) -> Iterator[None]:
    """Kernel-released interprocess lock with a bounded acquisition wait."""
    if timeout_seconds < 0:
        raise ValueError("lock timeout cannot be negative")
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    descriptor = os.open(path, os.O_RDWR | os.O_CREAT, 0o600)
    operation = fcntl.LOCK_SH if shared else fcntl.LOCK_EX
    deadline = time.monotonic() + timeout_seconds
    try:
        try:
            os.fchmod(descriptor, 0o600)
        except OSError:
            pass
        while True:
            try:
                fcntl.flock(descriptor, operation | fcntl.LOCK_NB)
                break
            except BlockingIOError:
                if time.monotonic() >= deadline:
                    raise AtomicWriteConflict(f"timed out waiting for state lock: {path}")
                time.sleep(min(0.025, max(0.0, deadline - time.monotonic())))
        yield
    finally:
        try:
            fcntl.flock(descriptor, fcntl.LOCK_UN)
        finally:
            os.close(descriptor)


@contextmanager
def recovery_snapshot_lock(
    repo_root: Path,
    *,
    exclusive: bool,
    timeout_seconds: float = 30.0,
) -> Iterator[None]:
    """Shared for business transitions, exclusive for a recovery snapshot."""
    path = Path(repo_root).resolve(strict=False) / ".state" / "recovery_snapshot.lock"
    with bounded_file_lock(
        path,
        shared=not exclusive,
        timeout_seconds=timeout_seconds,
    ):
        yield


@contextmanager
def ingress_user_lock(
    cases_root: Path,
    user_id: str | int,
    *,
    timeout_seconds: float = 10.0,
) -> Iterator[None]:
    """Serialize one user's draft/case mutation across worker processes."""
    token = hashlib.sha256(str(user_id).encode("utf-8")).hexdigest()
    path = (
        Path(cases_root).resolve(strict=False).parent
        / ".state"
        / "ingress-user-locks"
        / f"{token}.lock"
    )
    with bounded_file_lock(path, timeout_seconds=timeout_seconds):
        yield


def fsync_directory(directory: Path) -> None:
    flags = os.O_RDONLY
    if hasattr(os, "O_DIRECTORY"):
        flags |= os.O_DIRECTORY
    descriptor = os.open(directory, flags)
    try:
        os.fsync(descriptor)
    finally:
        os.close(descriptor)


def temporary_path_for(path: Path) -> Path:
    return path.with_name(f".{path.name}.{uuid.uuid4().hex}{TEMP_SUFFIX}")


def is_atomic_temporary(path: Path) -> bool:
    name = path.name
    if not name.startswith(".") or not name.endswith(TEMP_SUFFIX):
        return False
    token = name[: -len(TEMP_SUFFIX)].rsplit(".", 1)[-1]
    return len(token) == TEMP_TOKEN_LENGTH and all(char in "0123456789abcdef" for char in token)


def _current_hash(path: Path) -> str | None:
    return sha256_file(path) if path.is_file() else None


def _check_expected(
    path: Path,
    content: bytes,
    expected_sha256: str | None | _AnyRevision,
) -> bool:
    current = _current_hash(path)
    candidate = sha256_bytes(content)
    if current == candidate:
        return True
    if isinstance(expected_sha256, _AnyRevision):
        return False
    if current != expected_sha256:
        expected = "absent" if expected_sha256 is None else expected_sha256
        actual = "absent" if current is None else current
        raise AtomicWriteConflict(
            f"refusing conflicting write to {path}: expected {expected}, found {actual}"
        )
    return False


def _validate_candidate(path: Path, validator: PathValidator | None) -> None:
    if validator is None:
        return
    try:
        validator(path)
    except Exception as exc:
        raise AtomicValidationError(f"candidate validation failed for {path}: {exc}") from exc


def _publish_locked(
    path: Path,
    content: bytes,
    *,
    validator: PathValidator | None,
    expected_sha256: str | None | _AnyRevision,
    mode: int,
    fault_hook: FaultHook | None,
) -> str:
    if _check_expected(path, content, expected_sha256):
        return sha256_bytes(content)
    temporary = temporary_path_for(path)
    descriptor: int | None = None
    replaced = False
    try:
        _checkpoint(fault_hook, "before_temp_open", path)
        descriptor = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL, mode)
        _checkpoint(fault_hook, "after_temp_open", path)
        with os.fdopen(descriptor, "wb") as stream:
            descriptor = None
            for offset in range(0, len(content), WRITE_CHUNK_BYTES):
                stream.write(content[offset: offset + WRITE_CHUNK_BYTES])
                _checkpoint(fault_hook, "during_temp_write", path)
            stream.flush()
            _checkpoint(fault_hook, "after_temp_write", path)
            os.fsync(stream.fileno())
            _checkpoint(fault_hook, "after_file_fsync", path)
        _validate_candidate(temporary, validator)
        _checkpoint(fault_hook, "after_validation", path)
        _checkpoint(fault_hook, "before_replace", path)
        os.replace(temporary, path)
        replaced = True
        _checkpoint(fault_hook, "after_replace", path)
        try:
            fsync_directory(path.parent)
            _checkpoint(fault_hook, "after_directory_fsync", path)
        except Exception as exc:
            raise AtomicDurabilityUncertain(path, exc) from exc
        return sha256_bytes(content)
    finally:
        if descriptor is not None:
            os.close(descriptor)
        if not replaced:
            try:
                temporary.unlink()
            except OSError:
                pass


def atomic_write_bytes(
    path: Path,
    content: bytes,
    *,
    validator: PathValidator | None = None,
    expected_sha256: str | None | _AnyRevision = ANY_REVISION,
    mode: int = 0o600,
    fault_hook: FaultHook | None = None,
) -> str:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    with state_lock(path):
        return _publish_locked(
            path,
            content,
            validator=validator,
            expected_sha256=expected_sha256,
            mode=mode,
            fault_hook=fault_hook,
        )


def atomic_write_text(
    path: Path,
    text: str,
    *,
    expected_sha256: str | None | _AnyRevision = ANY_REVISION,
    mode: int = 0o600,
    fault_hook: FaultHook | None = None,
) -> str:
    def validate_text(candidate: Path) -> None:
        candidate.read_text(encoding="utf-8")

    return atomic_write_bytes(
        path,
        text.encode("utf-8"),
        validator=validate_text,
        expected_sha256=expected_sha256,
        mode=mode,
        fault_hook=fault_hook,
    )


def atomic_write_json(
    path: Path,
    payload: Mapping[str, Any] | list[Any],
    *,
    payload_validator: PayloadValidator | None = None,
    expected_sha256: str | None | _AnyRevision = ANY_REVISION,
    pretty: bool = True,
    mode: int = 0o600,
    fault_hook: FaultHook | None = None,
) -> str:
    source = str(path)
    validated: Mapping[str, Any] | list[Any] = payload
    if payload_validator is not None:
        try:
            if not isinstance(payload, Mapping):
                raise TypeError("validated JSON payload must be an object")
            validated = payload_validator(payload, source)
        except Exception as exc:
            raise AtomicValidationError(f"payload validation failed for {path}: {exc}") from exc
    content = pretty_json_bytes(validated) if pretty else canonical_json_bytes(validated)

    def validate_json(candidate: Path) -> None:
        decoded = json.loads(candidate.read_text(encoding="utf-8"))
        if payload_validator is not None:
            if not isinstance(decoded, Mapping):
                raise TypeError("validated JSON candidate must be an object")
            payload_validator(decoded, str(candidate))

    return atomic_write_bytes(
        path,
        content,
        validator=validate_json,
        expected_sha256=expected_sha256,
        mode=mode,
        fault_hook=fault_hook,
    )


def atomic_append_text(
    path: Path,
    text: str,
    *,
    mode: int = 0o600,
    fault_hook: FaultHook | None = None,
) -> str:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    with state_lock(path):
        existed = path.is_file()
        before = path.read_bytes() if existed else b""
        before.decode("utf-8")

        def validate_text(candidate: Path) -> None:
            candidate.read_text(encoding="utf-8")

        return _publish_locked(
            path,
            before + text.encode("utf-8"),
            validator=validate_text,
            expected_sha256=sha256_bytes(before) if existed else None,
            mode=mode,
            fault_hook=fault_hook,
        )


def atomic_update_json(
    path: Path,
    update: Callable[[Any], Any],
    *,
    default: Any,
    payload_validator: PayloadValidator | None = None,
    pretty: bool = True,
    skip_unchanged: bool = False,
    mode: int = 0o600,
    fault_hook: FaultHook | None = None,
) -> Any:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    with state_lock(path):
        if path.is_file():
            try:
                raw = path.read_bytes()
                current = json.loads(raw.decode("utf-8"))
            except Exception as exc:
                raise CorruptStateError(path, str(exc)) from exc
            expected: str | None = sha256_bytes(raw)
        else:
            current = default
            expected = None
        updated = update(current)
        validated = updated
        if payload_validator is not None:
            if not isinstance(updated, Mapping):
                raise AtomicValidationError(f"validated JSON payload must be an object: {path}")
            validated = payload_validator(updated, str(path))
        # Compare against original bytes: callbacks may mutate nested objects.
        if skip_unchanged and expected is not None and validated == json.loads(raw):
            return validated
        content = pretty_json_bytes(validated) if pretty else canonical_json_bytes(validated)

        def validate_json(candidate: Path) -> None:
            decoded = json.loads(candidate.read_text(encoding="utf-8"))
            if payload_validator is not None:
                payload_validator(decoded, str(candidate))

        _publish_locked(
            path,
            content,
            validator=validate_json,
            expected_sha256=expected,
            mode=mode,
            fault_hook=fault_hook,
        )
        return validated


def atomic_unlink(path: Path) -> bool:
    path = Path(path)
    with state_lock(path):
        try:
            path.unlink()
        except FileNotFoundError:
            return False
        fsync_directory(path.parent)
        return True


def atomic_publish_generated(
    path: Path,
    writer: Callable[[Path], None],
    *,
    validator: PathValidator | None = None,
    expected_sha256: str | None | _AnyRevision = ANY_REVISION,
    mode: int = 0o600,
    fault_hook: FaultHook | None = None,
) -> str:
    """Generate into a same-directory temp and atomically publish it."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    with state_lock(path):
        temporary = temporary_path_for(path)
        replaced = False
        try:
            _checkpoint(fault_hook, "before_temp_open", path)
            writer(temporary)
            _checkpoint(fault_hook, "after_temp_write", path)
            descriptor = os.open(temporary, os.O_RDONLY)
            try:
                os.fchmod(descriptor, mode)
                os.fsync(descriptor)
            finally:
                os.close(descriptor)
            _checkpoint(fault_hook, "after_file_fsync", path)
            _validate_candidate(temporary, validator)
            _checkpoint(fault_hook, "after_validation", path)
            content_hash = sha256_file(temporary)
            current_hash = _current_hash(path)
            if current_hash == content_hash:
                temporary.unlink()
                return content_hash
            if not isinstance(expected_sha256, _AnyRevision) and current_hash != expected_sha256:
                expected = "absent" if expected_sha256 is None else expected_sha256
                actual = "absent" if current_hash is None else current_hash
                raise AtomicWriteConflict(
                    f"refusing conflicting generated write to {path}: expected {expected}, found {actual}"
                )
            _checkpoint(fault_hook, "before_replace", path)
            os.replace(temporary, path)
            replaced = True
            _checkpoint(fault_hook, "after_replace", path)
            try:
                fsync_directory(path.parent)
                _checkpoint(fault_hook, "after_directory_fsync", path)
            except Exception as exc:
                raise AtomicDurabilityUncertain(path, exc) from exc
            return content_hash
        finally:
            if not replaced:
                try:
                    temporary.unlink()
                except OSError:
                    pass


def file_mode(path: Path) -> int:
    return stat.S_IMODE(path.stat().st_mode)
