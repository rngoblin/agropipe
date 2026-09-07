# Dashboard v2 deployment

## Preconditions

- Server A checkout: `/home/nikita/agropipe`;
- Python environment: `/home/nikita/agropipe/.venv`;
- independent systemd units for bot and dashboard;
- dashboard port `127.0.0.1:8080` is not published by nginx;
- operator can create files under `/home/nikita/.config/agropipe`.

## Install

From the Server A checkout:

```bash
git pull
.venv/bin/python -m pip install -r requirements-server-a.txt
.venv/bin/python -m dashboard.manage_auth
```

Install or update the unit with administrative access:

```bash
sudo install -m 0644 deploy/agropipe-dashboard.service /etc/systemd/system/agropipe-dashboard.service
sudo systemctl daemon-reload
sudo systemctl enable agropipe-dashboard
sudo systemctl restart agropipe-dashboard
```

The unit binds with explicit uvicorn arguments already committed in the unit file. Do not add credentials to `ExecStart`.

## Verify

On Server A:

```bash
systemctl is-active agropipe-dashboard
systemctl is-enabled agropipe-dashboard
ss -lntp | grep 127.0.0.1:8080
curl -I http://127.0.0.1:8080/
```

The unauthenticated root request must redirect to `/login`. A public request to `https://agropipeline.ru/dashboard` must not expose the console.

## Tunnel and URL

On the operator Mac:

```bash
ssh -N -o ExitOnForwardFailure=yes -L 127.0.0.1:18080:127.0.0.1:8080 agropipe
```

Open:

```text
http://127.0.0.1:18080/login
```

Keep the terminal with the tunnel open while using the console.

## Restart

```bash
sudo systemctl restart agropipe-dashboard
```

Restart invalidates active dashboard sessions. It does not restart the bot and does not repeat an operator action.

## Rollback

Record the previous commit before deployment. To roll back:

```bash
git switch --detach <previous-commit>
.venv/bin/python -m pip install -r requirements-server-a.txt
sudo systemctl restart agropipe-dashboard
```

Do not remove new workflow markers during rollback. They are audit evidence and older delivery code safely ignores `SEND_REQUESTED` while still validating `APPROVED`.

## Future exposure

An authenticated reverse proxy or VPN may later replace the SSH-only access path. That change requires TLS, `DASHBOARD_COOKIE_SECURE=1`, proxy-header validation and a new public exposure review. It is outside P0.7E.
