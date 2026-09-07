from __future__ import annotations

import errno
import json
import os
import signal
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest

import state_atomicity as atomic


def _json(path: Path) -> dict:
    return json.loads(path.read_text(encoding="utf-8"))


def test_atomic_initial_create_and_overwrite(tmp_path):
    path = tmp_path / "meta.json"
    atomic.atomic_write_json(path, {"revision": 1})
    assert _json(path) == {"revision": 1}
    old_hash = atomic.sha256_file(path)
    atomic.atomic_write_json(path, {"revision": 2}, expected_sha256=old_hash)
    assert _json(path) == {"revision": 2}
    assert atomic.file_mode(path) == 0o600


def test_generated_publication_enforces_requested_mode(tmp_path):
    path = tmp_path / "ciphertext.bin"

    def permissive_writer(temporary):
        temporary.write_bytes(b"ciphertext")
        temporary.chmod(0o666)

    atomic.atomic_publish_generated(path, permissive_writer, mode=0o600)
    assert path.read_bytes() == b"ciphertext"
    assert atomic.file_mode(path) == 0o600


@pytest.mark.parametrize("checkpoint", [
    "before_temp_open",
    "during_temp_write",
    "after_temp_write",
    "after_file_fsync",
    "after_validation",
    "before_replace",
])
def test_failure_before_replace_preserves_old_valid_file(tmp_path, checkpoint):
    path = tmp_path / "meta.json"
    atomic.atomic_write_json(path, {"revision": 1})

    def fail(name, target):
        if name == checkpoint:
            error = OSError(errno.ENOSPC, "fault injection")
            raise error

    with pytest.raises(OSError):
        atomic.atomic_write_json(path, {"revision": 2}, fault_hook=fail)
    assert _json(path) == {"revision": 1}
    assert not [item for item in tmp_path.iterdir() if atomic.is_atomic_temporary(item)]


def test_serialization_and_validation_failure_publish_nothing(tmp_path):
    path = tmp_path / "meta.json"
    with pytest.raises(TypeError):
        atomic.atomic_write_json(path, {"bad": object()})
    assert not path.exists()

    def reject(payload, source):
        raise ValueError("rejected")

    with pytest.raises(atomic.AtomicValidationError):
        atomic.atomic_write_json(path, {"revision": 1}, payload_validator=reject)
    assert not path.exists()


def test_directory_fsync_failure_leaves_complete_new_file(tmp_path, monkeypatch):
    path = tmp_path / "meta.json"
    atomic.atomic_write_json(path, {"revision": 1})

    def fail(directory):
        raise OSError(errno.EIO, "directory fault")

    monkeypatch.setattr(atomic, "fsync_directory", fail)
    with pytest.raises(atomic.AtomicDurabilityUncertain) as caught:
        atomic.atomic_write_json(path, {"revision": 2})
    assert caught.value.final_is_valid is True
    assert _json(path) == {"revision": 2}


def test_permission_failure_preserves_old_valid_file(tmp_path):
    path = tmp_path / "meta.json"
    atomic.atomic_write_json(path, {"revision": 1})

    def fail(name, target):
        if name == "before_temp_open":
            raise PermissionError(errno.EACCES, "denied")

    with pytest.raises(PermissionError):
        atomic.atomic_write_json(path, {"revision": 2}, fault_hook=fail)
    assert _json(path) == {"revision": 1}


def test_atomic_append_never_exposes_partial_text(tmp_path):
    path = tmp_path / "intake.md"
    atomic.atomic_write_text(path, "old\n")

    def fail(name, target):
        if name == "during_temp_write":
            raise OSError(errno.ENOSPC, "full")

    with pytest.raises(OSError):
        atomic.atomic_append_text(path, "new\n", fault_hook=fail)
    assert path.read_text(encoding="utf-8") == "old\n"
    atomic.atomic_append_text(path, "new\n")
    assert path.read_text(encoding="utf-8") == "old\nnew\n"


def test_compare_and_swap_blocks_conflicting_revision(tmp_path):
    path = tmp_path / "case.json"
    atomic.atomic_write_json(path, {"revision": 1})
    expected = atomic.sha256_file(path)

    def write(revision):
        return atomic.atomic_write_json(
            path, {"revision": revision}, expected_sha256=expected
        )

    with ThreadPoolExecutor(max_workers=2) as pool:
        futures = [pool.submit(write, revision) for revision in (2, 3)]
    outcomes = []
    for future in futures:
        try:
            outcomes.append(future.result())
        except atomic.AtomicWriteConflict:
            outcomes.append("conflict")
    assert outcomes.count("conflict") == 1
    assert _json(path)["revision"] in (2, 3)


def test_same_revision_concurrent_write_is_idempotent(tmp_path):
    path = tmp_path / "case.json"
    atomic.atomic_write_json(path, {"revision": 1})
    expected = atomic.sha256_file(path)

    def write():
        return atomic.atomic_write_json(
            path, {"revision": 2}, expected_sha256=expected
        )

    with ThreadPoolExecutor(max_workers=2) as pool:
        hashes = list(pool.map(lambda _: write(), range(2)))
    assert hashes[0] == hashes[1]
    assert _json(path) == {"revision": 2}


@pytest.mark.parametrize(
    ("checkpoint", "expected_revision"),
    [
        ("before_temp_open", 1),
        ("during_temp_write", 1),
        ("after_file_fsync", 1),
        ("before_replace", 1),
        ("after_replace", 2),
        ("after_directory_fsync", 2),
    ],
)
def test_real_sigkill_around_replace_never_truncates_final(
    tmp_path, checkpoint, expected_revision
):
    path = tmp_path / "meta.json"
    atomic.atomic_write_json(path, {"revision": 1, "padding": "x" * 200000})
    code = (
        "import os, signal\n"
        "from pathlib import Path\n"
        "from state_atomicity import atomic_write_json\n"
        f"p = Path({str(path)!r})\n"
        f"point = {checkpoint!r}\n"
        "def hook(name,target):\n"
        "  if name == point: os.kill(os.getpid(), signal.SIGKILL)\n"
        "atomic_write_json(p, {'revision': 2, 'padding': 'y' * 200000}, fault_hook=hook)\n"
    )
    completed = subprocess.run(
        [sys.executable, "-c", code],
        cwd=Path(__file__).resolve().parents[1],
        capture_output=True,
    )
    assert completed.returncode == -signal.SIGKILL
    assert _json(path)["revision"] == expected_revision
    if expected_revision == 1 and checkpoint != "before_temp_open":
        assert any(atomic.is_atomic_temporary(item) for item in tmp_path.iterdir())


@pytest.mark.parametrize("checkpoint", [
    "during_temp_write",
    "after_file_fsync",
    "before_replace",
])
def test_real_sigkill_during_initial_create_never_creates_partial_final(
    tmp_path, checkpoint
):
    path = tmp_path / "initial.json"
    code = (
        "import os, signal\n"
        "from pathlib import Path\n"
        "from state_atomicity import atomic_write_json\n"
        f"p = Path({str(path)!r})\n"
        f"point = {checkpoint!r}\n"
        "def hook(name,target):\n"
        "  if name == point: os.kill(os.getpid(), signal.SIGKILL)\n"
        "atomic_write_json(p, {'revision': 1, 'padding': 'x' * 200000}, fault_hook=hook)\n"
    )
    completed = subprocess.run(
        [sys.executable, "-c", code],
        cwd=Path(__file__).resolve().parents[1],
        capture_output=True,
    )
    assert completed.returncode == -signal.SIGKILL
    assert not path.exists()


def test_real_replace_permission_failure_preserves_previous_file(tmp_path, monkeypatch):
    path = tmp_path / "meta.json"
    atomic.atomic_write_json(path, {"revision": 1})

    def deny(source, destination):
        raise PermissionError(errno.EACCES, "replace denied")

    monkeypatch.setattr(atomic.os, "replace", deny)
    with pytest.raises(PermissionError):
        atomic.atomic_write_json(path, {"revision": 2})
    assert _json(path) == {"revision": 1}


def test_atomic_update_json_serializes_lost_update(tmp_path):
    path = tmp_path / "counter.json"

    def increment(_):
        atomic.atomic_update_json(
            path,
            lambda value: {"count": value["count"] + 1},
            default={"count": 0},
        )

    with ThreadPoolExecutor(max_workers=8) as pool:
        list(pool.map(increment, range(40)))
    assert _json(path) == {"count": 40}
