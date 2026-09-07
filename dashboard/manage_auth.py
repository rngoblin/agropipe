"""Interactive credential setup for the operator dashboard."""
from __future__ import annotations

import getpass
import os
from pathlib import Path

from argon2 import PasswordHasher

from dashboard.auth import USERNAME_RE
from state_atomicity import atomic_write_text


def main() -> int:
    default_path = Path.home() / ".config" / "agropipe" / "dashboard.env"
    path = Path(os.environ.get("DASHBOARD_AUTH_FILE", default_path))
    username = input("Operator username: ").strip()
    if not USERNAME_RE.fullmatch(username):
        print("Username must use 1 to 80 letters, digits or . _ @ - characters.")
        return 2
    password = getpass.getpass("New dashboard password: ")
    confirmation = getpass.getpass("Repeat dashboard password: ")
    if password != confirmation:
        print("Passwords do not match.")
        return 2
    if len(password) < 14 or password.casefold() == username.casefold():
        print("Use at least 14 characters and do not reuse the username.")
        return 2

    password_hash = PasswordHasher().hash(password)
    payload = "\n".join([
        f"DASHBOARD_OPERATOR_USERNAME={username}",
        f"DASHBOARD_PASSWORD_HASH={password_hash}",
        "DASHBOARD_COOKIE_SECURE=0",
        "DASHBOARD_SESSION_TTL_SECONDS=28800",
        "DASHBOARD_SESSION_IDLE_SECONDS=1800",
        "DASHBOARD_LOGIN_MAX_FAILURES=5",
        "DASHBOARD_LOGIN_WINDOW_SECONDS=900",
        "DASHBOARD_LOGIN_LOCK_SECONDS=900",
        "",
    ])
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    path.parent.chmod(0o700)
    atomic_write_text(path, payload, mode=0o600)
    path.chmod(0o600)
    print(f"Authentication configuration written to {path} with mode 0600.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
