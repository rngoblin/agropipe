# Dashboard v2 authentication

## Model

The MVP has one `operator/admin` identity. Authorization is centralized in the web boundary so a future read-only role can be added without changing domain commands.

Passwords are verified with Argon2id from `argon2-cffi`. Plaintext passwords are never stored. The hash and username live outside the repository in:

```text
/home/nikita/.config/agropipe/dashboard.env
```

The file and parent directory use modes `0600` and `0700`.

## Setup

Run interactively on Server A:

```bash
cd /home/nikita/agropipe
.venv/bin/python -m dashboard.manage_auth
```

The command prompts for username and password, checks a minimum length of 14 characters and writes only the Argon2id hash. Password input is hidden and is not accepted in a URL or command argument.

## Sessions

Sessions use an opaque cryptographically random token stored only in dashboard process memory. The cookie contains no username, password or signed application state.

- absolute lifetime: 8 hours;
- idle lifetime: 30 minutes;
- `HttpOnly`;
- `SameSite=Strict`;
- no `Domain` attribute;
- `Path=/`;
- logout revokes the server-side session;
- restart invalidates every session safely.

The SSH baseline uses local HTTP inside an encrypted SSH tunnel, so `DASHBOARD_COOKIE_SECURE=0`. When HTTPS termination is introduced later, it must be changed to `1`; the automated suite verifies the `Secure` flag in that mode. Public exposure is not allowed merely by changing this value.

## CSRF and brute-force controls

Login has a one-time server-side challenge bound to an `HttpOnly`, `SameSite=Strict` cookie. Authenticated state-changing forms use a random per-session CSRF token checked with constant-time comparison.

Five failed logins in 15 minutes lock that source and username for 15 minutes. The response does not reveal whether username or password was wrong. Login success/failure is written to the safe audit trail without credentials.

## Headers

Every response carries no-store cache policy, clickjacking denial, MIME sniffing denial, no-referrer policy, a restrictive permissions policy and a same-origin Content Security Policy.

## Environment names

- `DASHBOARD_AUTH_FILE`
- `DASHBOARD_OPERATOR_USERNAME`
- `DASHBOARD_PASSWORD_HASH`
- `DASHBOARD_COOKIE_SECURE`
- `DASHBOARD_SESSION_TTL_SECONDS`
- `DASHBOARD_SESSION_IDLE_SECONDS`
- `DASHBOARD_LOGIN_MAX_FAILURES`
- `DASHBOARD_LOGIN_WINDOW_SECONDS`
- `DASHBOARD_LOGIN_LOCK_SECONDS`

Secret values must not be copied into Git, the systemd command line, screenshots or reports.
