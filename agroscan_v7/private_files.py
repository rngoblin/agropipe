"""Read a bounded private regular file without following symlinks."""

import os
from pathlib import Path
import stat


def private_read(path, limit):
    p = Path(path)
    if (not p.is_absolute() or any(parent.is_symlink() for parent in p.parents)
            or p.parent.stat().st_mode & 0o077):
        raise ValueError("private_file_required")
    fd = os.open(p, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, "rb") as file:
        info = os.fstat(file.fileno())
        if not stat.S_ISREG(info.st_mode) or info.st_mode & 0o077:
            raise ValueError("private_file_required")
        data = file.read(limit + 1)
        if len(data) > limit:
            raise ValueError("private_file_too_large")
    return data
