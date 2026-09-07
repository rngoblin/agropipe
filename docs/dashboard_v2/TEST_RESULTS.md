# Dashboard v2 test results

## Local hermetic regression

Date: 2026-09-07.

Command: `./scripts/test.sh all`

- passed: 238;
- failed: 0;
- warnings: 1 Starlette TestClient deprecation warning;
- duration: 34.34 seconds;
- protected Git workspace: unchanged by tests;
- real `cases/`: unchanged by tests;
- protected production state paths: unchanged by tests;
- external MAX/OpenAI calls: 0.

The count includes 12 dashboard v2 scenarios after the browser-race test was added. Covered behavior includes unauthenticated access, wrong password, lockout, session expiry, logout, CSRF, favicon/login challenge stability, POST-only mutation, stale approval, duplicate approval, stale/duplicate send, exact artifact authorization, path traversal, corrupt-case isolation, missing/present stages, photo/audio, ingress redaction, scanner, system health, audit generation and one exactly-once delivery through a fake MAX boundary.

## Browser verification

The local application was run against read-only local cases with audit, ingress and thumbnail state redirected to temporary paths.

Verified in the in-app browser:

- login layout and successful authentication;
- Overview navigation and actionable cards;
- case list filters and status display;
- case detail, exact workflow stage, photo thumbnails and missing voice state;
- System scanner POST and result;
- Audit started/success pair;
- logout and return to login.

The browser check found and then verified a fix for favicon-triggered login CSRF rotation.

## Live Server A

Production acceptance completed on 2026-09-07 against commit
`d0fc573fcdcf916b848715f3c8969036282a39b1`.

### Provenance and access

- bot unit: `/etc/systemd/system/agropipe-bot.service`, PID `129059`,
  working directory `/home/nikita/agropipe`;
- dashboard unit: `/etc/systemd/system/agropipe-dashboard.service`, initial
  PID `130825`, working directory `/home/nikita/agropipe`;
- both units were active and enabled;
- bot health returned HTTP 200 and version `1.2`;
- bot listened on `127.0.0.1:8000` and dashboard on `127.0.0.1:8080`;
- the operator authenticated through the documented SSH tunnel without
  exposing the password to the test process;
- `/`, `/cases`, `/cases/2026-09-07_001`, `/inbox`, `/system` and `/audit`
  opened successfully in the authenticated production session;
- the public `https://agropipeline.ru/dashboard` route returned 404 before
  and after the test.

### Controlled operator actions

- synthetic case `2026-09-07_001` was explicitly classified as `test` through
  the UI;
- the only case artifact created was `operator_metadata.json`, mode `0600`,
  owner `nikita:nikita`;
- TEST delivery remained unavailable because no committed publication exists
  and the backend blocks TEST, SMOKE and unclassified delivery;
- the read-only scanner was started through the UI and completed with zero
  findings and no repair;
- the audit page showed `started` and `success` records for classification and
  scanning;
- independent verification of the complete audit hash chain returned valid.

### Restart and independence

The authenticated session was active before restart. Only the dashboard main
process received SIGTERM. Systemd replaced PID `130825` with PID `132200` and
the login endpoint recovered in `5920 ms`. Bot PID remained `129059`, bot
health stayed HTTP 200 and both services remained active. Reusing the old
browser session redirected to `/login`, proving safe in-memory session
invalidation.

Noninteractive sudo was unavailable. The existing dashboard unit is active,
enabled, independent and loopback-only, but installation of the versioned
hardened unit remains an operational gap. The privilege boundary was not
bypassed.

### State safety

Before actions there were zero `SENDING`, zero `STUCK`, zero active case
mutations and seven processed ingress events. These values were unchanged
after the test; SQLite `quick_check` remained `ok`.

Production `cases/` fingerprints using sorted path plus file SHA-256:

- full tree before classification:
  `b192bba741e3d6f9ee3e5980e70f825b81f5f93bd268433c92e1a83540aa2b4b`;
- full tree after expected classification:
  `b968a581dbf387939f70e2228cade9652084bcb60df452b9d62bd00798b1486e`;
- tree excluding `operator_metadata.json`, before and after:
  `b192bba741e3d6f9ee3e5980e70f825b81f5f93bd268433c92e1a83540aa2b4b`;
- protected draft before and after:
  `bd9d62ec4fba25a631452f338611fb69d65892676f218ff583bcefecff600a9d`;
- synthetic case excluding operator metadata, before and after:
  `e08c8645a50a9b50d25803e4aad2595813355435a80c6da3aa0d7817894acff3`.

No OpenAI SDK, Server B, provider call, real client send or public dashboard
exposure was used. P0.7E-CLOSE passed with the hardened-unit installation
recorded as a non-blocking operational gap.
