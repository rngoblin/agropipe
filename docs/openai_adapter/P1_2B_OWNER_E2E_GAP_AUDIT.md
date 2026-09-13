# P1.2B owner-only OpenAI E2E: full-chain gap audit

Дата аудита: 2026-09-13. Аудит выполнен до любых изменений production hosts.

## Фактический baseline

* Server A checkout: `e2c1255724ba78af832d8f4c456df5bacba60096`; bot и dashboard active.
* Server B current release: `e2c1255724ba78af832d8f4c456df5bacba60096`.
* Server B readiness: `provider=mock`, listener только `10.77.0.2:8443`.
* WireGuard: A `10.77.0.1/32`, B `10.77.0.2/32`; B видит свежий handshake.
* B firewall допускает TCP/8443 только от A private `/32`.
* A содержит только provider-neutral client и не содержит OpenAI SDK/key. Provider-egress deny timer active; последний refresh завершён успешно.
* OpenAI key на B хранится отдельно в `/etc/agropipe/server-b/openai-eval.env`, mode `0640 root:agropipe-b`, и не входит в environment production mock unit.

## Карта переходов

| Переход | Существующий код | Физически сейчас | Режим | Нужен change | Durable evidence | Failure / ambiguity semantics |
|---|---|---|---|---|---|---|
| MAX event → authenticated ingress | `bot.py`, `webhook_ingress.py` | Да, production bot active | provider-neutral | Нет | ingress SQLite, webhook log | signature/auth reject; duplicate idempotent; durable commit precedes ACK |
| ingress → draft → case | `bot.py`, `intake.py::assemble_case` | Да | provider-neutral | Нет | `cases/_draft`, `assembly.json`, assembly indexes, `intake.md`, originals | atomic staging/rename; recoverable incomplete assembly; no synthetic ingress allowed |
| case → classification/owner binding | `dashboard.services.CaseCommandService.classify`, `intake.read_max_user_id` | Да, manual dashboard | provider-neutral | Нет | `operator_metadata.json`, dashboard audit, `max_user_id` in A-only intake | unclassified fails closed at approval; TEST owner mismatch rejected |
| case → extraction request | `llm_execution.stages.build_request` | Library exists; production case is processed manually today | provider-neutral | Да: production command must compose the existing parts | request snapshot after job creation | stale input/prompt revision rejected |
| request → sanitized bundle | `ServerAClient.prepare_privacy_preview`, `server_boundary.privacy`, `bundle.py` | Code exists; only tests/acceptance compose it | provider-neutral | Да: invoke for the real case | content-addressed `remote_bundles/*/bundle.json` | unsafe media/text or identity leakage blocks materialization |
| bundle → privacy clearance | dashboard privacy routes and `OutboundBundleStore.approve` | UI exists; no real case bundle until prior transition is invoked | provider-neutral | Workflow composition only | exact `privacy_clearance.json` bound to bundle hash | media requires human-reviewed clearance; changed bundle makes clearance stale |
| cleared bundle → durable A job | `ServerAClient.create_job`, `AJobStore` | Code exists; no production caller | provider-neutral | Да: trusted owner-test command | mapping, local request, exact remote job, append-only A events | exact revision, manifest, clearance and idempotency binding; conflict fails closed |
| A → B | `HTTPSRemoteTransport`, WireGuard, mTLS, directional HMAC | Transport physically live; used by acceptance runner, not by bot/dashboard | provider-neutral, current endpoint Mock | Composition/config only | signed envelope, A job journal, B SQLite | bounded network delivery; unknown outcome becomes ambiguous; reconcile uses same job |
| B job → provider | `b_service.py` | Да, but globally selected `AGROPIPE_B_PROVIDER=mock` | global Mock/OpenAI switch | Да: isolated owner-test execution profile | B readiness, service journal, separate SQLite | invalid profile/config/key/SDK blocks startup; no fallback |
| B → OpenAI extraction/reasoning | `OpenAIProvider`, `LLMExecutor` | R8 live eval proven, but not from physical A path | provider adapter on B only | Scoped physical profile needed | B attempt/result/provenance, usage | SDK retries 0; executor attempts 1; ambiguous provider outcome is never inferred again |
| B validation/normalization | strict schema, R8 ObservationRef/ImageSlot/nullable validators, reasoning normalization | Да in R8 eval and unit suite | provider-neutral | Нет | attempt/result/normalization provenance | structural, semantic, privacy or unsupported-claim failure is terminal |
| signed result → A reconciliation | `ServerBService._sign_result`, `ServerAClient.accept_result/reconcile_remote` | Code and physical Mock acceptance proven; no production case caller | provider-neutral | Workflow composition only | signed B result, accepted result, authoritative binding, A events | exact checksum/prompt/schema/revision mismatch rejected; ambiguity reconciled without new logical job |
| accepted artifacts → deterministic stages | `geo.py`, `weather.py`, `CROPCALC.py`, `reasoning/SCORE.py` | Individually production-used by manual runbook | deterministic | Да: ordered composition | `geo.json`, optional `weather.json`, `cropcalc.json`, `score.json` | missing contract input yields explicit protocol state; real machine error stops workflow |
| reasoning → report/publication | `build_case.py`, `template/render.py` | Да when operator runs manually | deterministic | Workflow composition only | `case.json`, build manifest, HTML/PDF, `publication.json` | CAS/mutation marker; validation or render overflow blocks publication |
| publication → approval | dashboard exact publication approval | Да, manual | provider-neutral | Нет | `APPROVED` plus history/audit | revision/PDF hash/classification/operator mismatch rejected |
| approval → TEST delivery → MAX owner | dashboard `request_test_owner_send`, `intake._deliver_once` | Да, owner-only policy tested and bot loop active | provider-neutral | Нет | `SEND_REQUESTED`, `SENDING`, immutable spool, attempt history, `SENT` | recipient/revision/PDF binding rechecked; ambiguous send never blindly retried |

## Первый реальный blocking boundary

Сегодня real MAX case не может пройти E2E, потому что ни bot, ни dashboard, ни иной production composition root не вызывает `ServerAClient` и не связывает extraction, deterministic stages, reasoning и publication. Единственный физический A→B caller — synthetic P1.1 acceptance runner, который запрещён как замена E2E. Второй блокер возникает сразу после добавления composition: единственный B service выбирает provider глобально и сейчас обязан оставаться `mock`.

## Минимальное решение

Добавить один production-shaped case workflow command на A. Он принимает только уже существующий case из настоящего ingress, проверяет TEST classification, exact originating owner, authenticated admin identity и отдельную immutable authorization exact extraction revision/bundle. Команда использует существующие stage builders, privacy store, `ServerAClient`, transport, deterministic scripts, validators, build и renderer.

На B запустить тот же `ServerBService` и тот же exact application release во втором systemd execution profile на private port. Профиль имеет отдельные HMAC identities, SQLite/temp directories и OpenAI-only virtualenv; только он загружает B-only key. Production service на 8443 продолжает работать с Mock и без OpenAI SDK/key в своём virtualenv.

Authorization связывает exact A case/revision/bundle/clearance с remote job checksum в A evidence. Полный job подписывается выделенным owner-test A→B HMAC key, который принимает только scoped OpenAI profile. Chat payload не содержит и не выбирает provider.
