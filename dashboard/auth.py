"""Local operator authentication for the loopback control plane."""
from __future__ import annotations

import hmac
import os
import re
import secrets
import threading
import time
from collections import defaultdict, deque
from dataclasses import dataclass
from pathlib import Path
from typing import Callable

from argon2 import PasswordHasher
from argon2.exceptions import InvalidHashError, VerificationError, VerifyMismatchError
from dotenv import dotenv_values


SESSION_COOKIE = "agropipe_session"
LOGIN_COOKIE = "agropipe_login_challenge"
USERNAME_RE = re.compile(r"^[A-Za-z0-9_.@-]{1,80}$")


def _positive_int(value: str | None, default: int, minimum: int) -> int:
    try:
        parsed = int(value or "")
    except ValueError:
        return default
    return parsed if parsed >= minimum else default


def _flag(value: str | None, default: bool = False) -> bool:
    if value is None:
        return default
    return value.strip().lower() in {"1", "true", "yes", "on"}


@dataclass(frozen=True)
class AuthSettings:
    username: str | None
    password_hash: str | None
    cookie_secure: bool = False
    session_ttl_seconds: int = 28_800
    session_idle_seconds: int = 1_800
    login_max_failures: int = 5
    login_window_seconds: int = 900
    login_lock_seconds: int = 900

    @property
    def configured(self) -> bool:
        return bool(
            self.username
            and USERNAME_RE.fullmatch(self.username)
            and self.password_hash
            and self.password_hash.startswith("$argon2id$")
        )


def load_auth_settings() -> AuthSettings:
    """Load the password hash from an operator-owned file outside the repo."""
    default_file = Path.home() / ".config" / "agropipe" / "dashboard.env"
    auth_file = Path(os.environ.get("DASHBOARD_AUTH_FILE", default_file))
    file_values = dotenv_values(auth_file) if auth_file.is_file() else {}

    def value(name: str) -> str | None:
        raw = os.environ.get(name, file_values.get(name))
        return str(raw) if raw is not None else None

    return AuthSettings(
        username=value("DASHBOARD_OPERATOR_USERNAME"),
        password_hash=value("DASHBOARD_PASSWORD_HASH"),
        cookie_secure=_flag(value("DASHBOARD_COOKIE_SECURE")),
        session_ttl_seconds=_positive_int(
            value("DASHBOARD_SESSION_TTL_SECONDS"), 28_800, 300
        ),
        session_idle_seconds=_positive_int(
            value("DASHBOARD_SESSION_IDLE_SECONDS"), 1_800, 60
        ),
        login_max_failures=_positive_int(
            value("DASHBOARD_LOGIN_MAX_FAILURES"), 5, 2
        ),
        login_window_seconds=_positive_int(
            value("DASHBOARD_LOGIN_WINDOW_SECONDS"), 900, 60
        ),
        login_lock_seconds=_positive_int(
            value("DASHBOARD_LOGIN_LOCK_SECONDS"), 900, 60
        ),
    )


@dataclass
class OperatorSession:
    token: str
    operator: str
    csrf_token: str
    created_at: float
    last_seen_at: float
    expires_at: float


class SessionStore:
    """Opaque in-memory sessions. A dashboard restart invalidates them safely."""

    def __init__(
        self,
        settings: AuthSettings,
        now: Callable[[], float] = time.time,
    ):
        self.settings = settings
        self._now = now
        self._sessions: dict[str, OperatorSession] = {}
        self._login_challenges: dict[str, tuple[str, float]] = {}
        self._lock = threading.RLock()

    def _purge(self, now: float) -> None:
        expired = [
            token
            for token, session in self._sessions.items()
            if now >= session.expires_at
            or now - session.last_seen_at >= self.settings.session_idle_seconds
        ]
        for token in expired:
            self._sessions.pop(token, None)
        stale_challenges = [
            token
            for token, (_, expires_at) in self._login_challenges.items()
            if now >= expires_at
        ]
        for token in stale_challenges:
            self._login_challenges.pop(token, None)

    def new_login_challenge(self) -> tuple[str, str]:
        now = self._now()
        challenge_id = secrets.token_urlsafe(32)
        csrf_token = secrets.token_urlsafe(32)
        with self._lock:
            self._purge(now)
            self._login_challenges[challenge_id] = (csrf_token, now + 600)
        return challenge_id, csrf_token

    def existing_login_challenge(self, challenge_id: str | None) -> str | None:
        if not challenge_id:
            return None
        now = self._now()
        with self._lock:
            self._purge(now)
            stored = self._login_challenges.get(challenge_id)
            return stored[0] if stored else None

    def consume_login_challenge(self, challenge_id: str | None, csrf_token: str) -> bool:
        if not challenge_id:
            return False
        now = self._now()
        with self._lock:
            self._purge(now)
            stored = self._login_challenges.pop(challenge_id, None)
        return bool(stored and hmac.compare_digest(stored[0], csrf_token))

    def create(self, operator: str) -> OperatorSession:
        now = self._now()
        session = OperatorSession(
            token=secrets.token_urlsafe(48),
            operator=operator,
            csrf_token=secrets.token_urlsafe(32),
            created_at=now,
            last_seen_at=now,
            expires_at=now + self.settings.session_ttl_seconds,
        )
        with self._lock:
            self._purge(now)
            self._sessions[session.token] = session
        return session

    def get(self, token: str | None, *, touch: bool = True) -> OperatorSession | None:
        if not token:
            return None
        now = self._now()
        with self._lock:
            self._purge(now)
            session = self._sessions.get(token)
            if session is None:
                return None
            if touch:
                session.last_seen_at = now
            return session

    def revoke(self, token: str | None) -> None:
        if not token:
            return
        with self._lock:
            self._sessions.pop(token, None)

    @staticmethod
    def csrf_valid(session: OperatorSession, supplied: str) -> bool:
        return bool(supplied) and hmac.compare_digest(session.csrf_token, supplied)


class LoginLimiter:
    def __init__(
        self,
        settings: AuthSettings,
        now: Callable[[], float] = time.time,
    ):
        self.settings = settings
        self._now = now
        self._failures: dict[str, deque[float]] = defaultdict(deque)
        self._locked_until: dict[str, float] = {}
        self._lock = threading.Lock()

    @staticmethod
    def _key(source: str, username: str) -> str:
        return f"{source}\0{username.casefold()}"

    def allowed(self, source: str, username: str) -> tuple[bool, int]:
        key = self._key(source, username)
        now = self._now()
        with self._lock:
            locked_until = self._locked_until.get(key, 0)
            if now < locked_until:
                return False, max(1, int(locked_until - now))
            self._locked_until.pop(key, None)
            failures = self._failures[key]
            cutoff = now - self.settings.login_window_seconds
            while failures and failures[0] <= cutoff:
                failures.popleft()
            return True, 0

    def failure(self, source: str, username: str) -> int:
        key = self._key(source, username)
        now = self._now()
        with self._lock:
            failures = self._failures[key]
            cutoff = now - self.settings.login_window_seconds
            while failures and failures[0] <= cutoff:
                failures.popleft()
            failures.append(now)
            if len(failures) >= self.settings.login_max_failures:
                self._locked_until[key] = now + self.settings.login_lock_seconds
                failures.clear()
                return self.settings.login_lock_seconds
        return 0

    def success(self, source: str, username: str) -> None:
        key = self._key(source, username)
        with self._lock:
            self._failures.pop(key, None)
            self._locked_until.pop(key, None)


class AuthManager:
    def __init__(
        self,
        settings: AuthSettings,
        now: Callable[[], float] = time.time,
    ):
        self.settings = settings
        self.sessions = SessionStore(settings, now=now)
        self.limiter = LoginLimiter(settings, now=now)
        self.password_hasher = PasswordHasher()

    def authenticate(self, source: str, username: str, password: str) -> tuple[bool, int]:
        allowed, retry_after = self.limiter.allowed(source, username)
        if not allowed:
            return False, retry_after
        valid_hash = self.settings.password_hash if self.settings.configured else None
        password_ok = False
        if valid_hash:
            try:
                password_ok = self.password_hasher.verify(valid_hash, password)
            except (InvalidHashError, VerificationError, VerifyMismatchError):
                password_ok = False
        username_ok = bool(
            self.settings.username
            and hmac.compare_digest(username, self.settings.username)
        )
        if password_ok and username_ok:
            self.limiter.success(source, username)
            return True, 0
        return False, self.limiter.failure(source, username)
