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

Pending deployment verification. This section must be updated with service PIDs, bind, tunnel, authentication, smoke-case, scanner, restart and production fingerprint evidence before P0.7E is closed.
