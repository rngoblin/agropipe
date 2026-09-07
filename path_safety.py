"""Descriptor-based containment for sensitive case artifacts."""
from __future__ import annotations

import os
import stat
from contextlib import contextmanager
from pathlib import Path
from urllib.parse import unquote


class PathContainmentError(ValueError):
    pass


def _relative_parts(relative_path: str | Path) -> tuple[str, ...]:
    raw = os.fspath(relative_path)
    decoded = unquote(raw)
    if unquote(decoded) != decoded:
        decoded = unquote(decoded)
    if not decoded or "\\" in decoded:
        raise PathContainmentError("artifact path is not a canonical relative path")
    candidate = Path(decoded)
    if candidate.is_absolute() or any(part in {"", ".", ".."} for part in candidate.parts):
        raise PathContainmentError("artifact path escapes its case root")
    return candidate.parts


def safe_case_path(
    case_root: Path | str,
    relative_path: str | Path,
    *,
    reject_symlinks: bool = True,
) -> Path:
    """Resolve a relative artifact and fail closed outside the case root."""
    root = Path(case_root).resolve(strict=True)
    parts = _relative_parts(relative_path)
    candidate = root.joinpath(*parts)
    if reject_symlinks:
        current = root
        for part in parts:
            current = current / part
            try:
                if current.is_symlink():
                    raise PathContainmentError("symlink artifacts are not allowed")
            except OSError as exc:
                raise PathContainmentError("artifact path cannot be inspected") from exc
    try:
        resolved = candidate.resolve(strict=True)
        resolved.relative_to(root)
    except (OSError, ValueError) as exc:
        raise PathContainmentError("artifact is missing or escapes its case root") from exc
    if not resolved.is_file():
        raise PathContainmentError("artifact is not a regular file")
    return resolved


@contextmanager
def open_case_file(case_root: Path | str, relative_path: str | Path):
    """Open without following any path-component symlink, closing every fd."""
    root = Path(case_root).resolve(strict=True)
    parts = _relative_parts(relative_path)
    directory_flags = os.O_RDONLY | getattr(os, "O_DIRECTORY", 0)
    nofollow = getattr(os, "O_NOFOLLOW", 0)
    opened_directories: list[int] = []
    descriptor: int | None = None
    try:
        current = os.open(root, directory_flags)
        opened_directories.append(current)
        for part in parts[:-1]:
            current = os.open(part, directory_flags | nofollow, dir_fd=current)
            opened_directories.append(current)
        descriptor = os.open(parts[-1], os.O_RDONLY | nofollow, dir_fd=current)
        info = os.fstat(descriptor)
        if not stat.S_ISREG(info.st_mode):
            raise PathContainmentError("artifact is not a regular file")
        stream = os.fdopen(descriptor, "rb")
        descriptor = None
        try:
            yield stream, info
        finally:
            stream.close()
    except (OSError, ValueError) as exc:
        if isinstance(exc, PathContainmentError):
            raise
        raise PathContainmentError("artifact cannot be opened inside its case root") from exc
    finally:
        if descriptor is not None:
            os.close(descriptor)
        for item in reversed(opened_directories):
            os.close(item)
