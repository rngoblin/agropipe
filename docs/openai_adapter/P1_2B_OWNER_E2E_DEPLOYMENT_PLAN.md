# P1.2B owner-only OpenAI E2E: deployment plan

План составлен 2026-09-13 до изменения production hosts.

## Release composition

Один новый exact Git commit устанавливается на A и B. R8 runtime changes до `523d659655105df610275ec68643c10108db0f79` входят в candidate; R8 decision/evidence commit остаётся documentation-only. Evaluation runner и saved evaluation outputs в physical path не вызываются.

* A использует `requirements-server-a.txt`; OpenAI SDK/key/provider hostname отсутствуют.
* B Mock unit использует `requirements-server-b.txt`; default provider остаётся `mock`.
* B owner-test unit использует отдельный `.venv-openai` из `requirements-server-b-openai.txt` в том же immutable source release.

## Ordered deployment

1. Реализовать A workflow, scoped B profile checks, unit/env templates, installer и tests.
2. Запустить targeted tests, полный fast gate и regression gate. Собрать clean exact commit.
3. Push commit; на A сделать fast-forward checkout exact commit. Не менять bot token, owner ID, original case state или A egress policy.
4. Собрать provenance-bound B archive/manifest из exact commit и verify locally.
5. Установить archive на B без запуска OpenAI profile. Создать base `.venv` и separate `.venv-openai`; verify both dependency locks.
6. Перевести default Mock unit на exact release, обновив только expected release SHA; выполнить `check-config`, restart и подтвердить readiness `provider=mock`, port 8443, production HMAC/db unchanged.
7. Сгенерировать отдельную directional HMAC pair для owner-test. A half установить `0600` в owner-owned config; B half установить `0640 root:agropipe-b`. Ключи не печатать и не помещать в Git/log.
8. Установить version-controlled owner-test env и systemd unit. Unit загружает OpenAI key только из existing B-only restricted file, использует port 8444, concurrency 1, pending 0, separate DB/temp and exact model/profile.
9. Сгенерировать version-controlled firewall policy с разрешением 8443 и 8444 только от `10.77.0.1/32`; `nft -c`, затем apply with an active recovery SSH path. Public listeners remain absent.
10. Выполнить owner-test `check-config`, start unit and verify from A: WireGuard route, mTLS, readiness exact release, `provider=openai`, model `gpt-5.6-sol`, effort `medium`, profile `owner-test-openai`.
11. Повторно доказать A boundary: OpenAI SDK/key absent and direct OpenAI TCP blocked. Prove default B readiness still Mock.
12. Остановиться и дать владельцу инструкцию создать новый case через настоящий MAX ingress.
13. Для возникшего case: owner/admin classifies TEST; A command prepares exact sanitized extraction bundle; owner/admin performs real dashboard privacy review.
14. Trusted A command writes explicit immutable authorization for exact case/revision/bundle/clearance, then runs extraction → geo/weather/CROPCALC/SCORE → reasoning → build/render. Any machine failure stops; no artifact repair or second inference.
15. Остановиться at committed publication. Owner manually reviews dashboard, approves exact revision/PDF and requests TEST_OWNER_ONLY send.
16. Observe ordinary bot delivery until durable `SENT`; ask owner to confirm receipt in original MAX chat.
17. Stop and disable owner-test OpenAI unit after the exact workflow is complete or blocked. Keep default Mock service active. Record final fingerprints and evidence.

## Rollback

* Stop/disable `agropipe-server-b-openai-test.service` first.
* Restore the previous nft policy if port 8444 must be removed.
* Repoint B `current` and `AGROPIPE_B_EXPECTED_RELEASE_SHA` to `e2c1255724ba78af832d8f4c456df5bacba60096`, restart Mock and verify readiness.
* On A, checkout the previous exact commit only if application rollback is required; case evidence already written remains append-only and is not manually removed.
* Never reuse an authorization or create another remote logical job after an ambiguous provider outcome.
