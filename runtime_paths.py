"""Optional absolute paths for runtime resources outside an immutable checkout."""

import os
from pathlib import Path


def configured_path(name: str, default: Path) -> Path:
    raw = os.environ.get(name)
    if raw is None:
        return default
    path = Path(raw)
    if not path.is_absolute():
        raise ValueError(f"{name} must be an absolute path")
    return path.resolve(strict=False)


def bot_env_path(root: Path) -> Path:
    return configured_path("AGROPIPE_BOT_ENV_FILE", root / ".env")
