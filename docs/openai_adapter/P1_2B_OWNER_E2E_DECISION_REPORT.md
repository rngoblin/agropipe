# P1.2B — первая физическая owner-only OpenAI E2E попытка

Дата: 2026-09-13

Application release A/B: `f56d90489d63c856ae9800c206594f7154405522`

Test case: `2026-09-13_001`

## 1. RESULT

**BLOCKED**.

Первый реальный blocking boundary — Server A privacy preparation. Команда
`owner_test_e2e.py prepare` отказала до materialize outbound bundle:

```text
PrivacyError: free text requires privacy review: слово-маркер организационной формы (ООО/АО/КФХ/ИП/хозяйство/агрофирма)
```

Данные case не редактировались, privacy clearance не подменялся, повтор не
выполнялся. OpenAI вызовов не было. Критерий получения PDF в MAX не достигнут.

## 2. EXACT RELEASES

- Source/deployed application SHA на A и B:
  `f56d90489d63c856ae9800c206594f7154405522`.
- Release archive SHA-256:
  `3f1b6030d8b4ed32049a30c33e6d17c8ec95ffe2c7df0431a49ee7ed6d3ebce3`.
- Release manifest SHA-256:
  `d5250135327cd063e029f92594839e4f3bca73fe4bcfe16ef24b63eca2bad4c0`.
- Предшествующий R8 candidate:
  `523d659655105df610275ec68643c10108db0f79`.
- Перед deployment полный regression нового release: 682 passed, 0 failed;
  одна известная Starlette deprecation warning.

## 3. FULL-CHAIN ARCHITECTURE USED

Был развёрнут production-shaped путь MAX → A durable ingress → real case →
trusted owner-only controller → privacy bundle → private A→B transport → scoped
OpenAI profile → validators → signed return → deterministic processing →
publication → dashboard approval → TEST_OWNER_ONLY delivery.

Физически эта попытка дошла до `real case → privacy preparation`. Остальные
переходы остались невызванными после fail-closed отказа.

## 4. TEST CASE

- Новый case: `2026-09-13_001`; исторический `2026-09-08_001` не использован.
- `assembly.json`: `agro.case-assembly/v1.0`, status `committed`.
- Assembly owner совпадает с настроенным MAX owner; originating chat также
  совпадает.
- Classification: `test`, зафиксирована в dashboard в
  `2026-09-13T14:45:05.242759+00:00` authenticated operator.
- Материал: текст, 6 фотографий, voice 0.

## 5. MAX INGRESS

Физический owner ingress подтверждён production SQLite:

- event с шестью вложениями received и durable accepted:
  `2026-09-13T14:43:41.324+00:00`;
- 6 attachment items, суммарно 2,873,784 входных bytes;
- event processed: `2026-09-13T14:43:41.896+00:00`, attempt 1, errors none;
- final submit callback received:
  `2026-09-13T14:43:50.935+00:00`, durable accepted
  `2026-09-13T14:43:50.936+00:00`, processed
  `2026-09-13T14:43:53.544+00:00`;
- case prepared `2026-09-13T14:43:52.651541`, atomically committed
  `2026-09-13T14:43:52.657747`.

Все ingress rows имеют state/result `processed`, attempt 1, без ingress error.

## 6. SERVER A DETERMINISTIC STAGES

Geo/weather, CROPCALC, SCORE и report build не запускались. По принятому порядку
extraction privacy clearance предшествует provider extraction и последующим
deterministic stages. После privacy failure цепочка остановлена.

## 7. PRIVACY CLEARANCE

На intake уже выполнена базовая обработка изображений:

- safe filenames `001.webp` … `006.webp`;
- все шесть файлов WEBP, 840×1120;
- у всех текущих файлов 0 EXIF entries и отсутствует EXIF payload;
- `photo_hashes.json` содержит отпечатки исходных attachment bytes.

При построении extraction bundle `_assert_free_text_safe` вызвал
`find_review_reasons` и отклонил free text по организационному marker. Без
раскрытия остального текста отдельно подтверждено присутствие маркеров `ООО`,
`ИП` и `хозяйство`; scanner не признан ошибочным. Текущий код выполняет эту
проверку до `OutboundBundleStore.materialize`, поэтому обезличенный reviewable
bundle, ImageSlot mapping и dashboard privacy clearance не возникли. Ручная
правка intake или ручная подкладка bundle запрещены и не выполнялись.

## 8. A→B TRANSPORT

До case attempt scoped readiness физически прошёл по WireGuard+mTLS:
`owner-test-openai`, release exact, model `gpt-5.6-sol`, effort `medium`,
`store=false`. Для case не создан HMAC envelope, job или nonce; transport
dispatches 0.

## 9. OPENAI EXECUTION

OpenAI Responses API не вызван. Model calls 0, attempts 0, retries 0,
extraction completions 0, reasoning completions 0. B-only credential не
покидал Server B.

## 10. VALIDATION / PROVENANCE

Provider output отсутствует, поэтому structured validation, semantic validation,
normalization и provider provenance для case не запускались. Никакие provider
artifacts вручную не создавались.

## 11. B→A RECONCILIATION

Signed B result отсутствует. В scoped B SQLite после остановки:
`jobs=0`, `attempts=0`, `envelope_nonces=0`, `job_tombstones=0`. A reconciliation
не требовался; ambiguity отсутствует.

## 12. PUBLICATION / PDF

`extraction.json`, `reasoning.json`, `case.json`, `publication.json` и PDF не
созданы. Authoritative publication отсутствует.

## 13. MANUAL APPROVAL

Approval не выполнялся и marker `APPROVED` отсутствует. Dashboard approval не
мог стать доступным без committed publication.

## 14. MAX DELIVERY

`SEND_REQUESTED`, `SENDING` и `SENT` отсутствуют. TEST_OWNER_ONLY delivery не
инициировался; MAX API для отправки PDF не вызывался. Владелец PDF не получил.

## 15. COMPLETE TIMELINE

| UTC | Событие | Duration/result |
|---|---|---|
| 14:39:57.095 | owner открыл bot | durable accepted через 1 ms; processed 117 ms |
| 14:40:00.287 | `Новое обращение` | durable accepted через 1 ms; processed 200 ms |
| 14:43:41.324 | MAX material event, 6 attachments | durable accepted в ту же ms; processed 572 ms |
| 14:43:45.973 | первый submit callback | processed 201 ms |
| 14:43:50.935 | final submit callback | durable accepted 1 ms; processed 2.609 s |
| 14:43:52.651541 | case staging complete | — |
| 14:43:52.657747 | case committed | staging→commit 6.206 ms |
| 14:45:05.242759 | classification TEST | 72.585 s после commit |
| 14:45:05–14:48:02 | privacy prepare | BLOCKED до materialize; точное время exception не persisted |
| 14:47:33 | scoped B profile stopped | success |

Total time до PDF и delivery отсутствует: эти milestones не достигнуты.

## 16. COST / TOKENS

OpenAI input tokens 0, cached input tokens 0, output tokens 0. Стоимость `$0`.

## 17. ERRORS / WARNINGS

- Blocking error: `PrivacyError` на free-text organizational marker.
- Observability gap: `prepare` записывает timeline только после успешного
  materialize, поэтому сам fail-closed exception не попал в case timeline.
- Фоновый notifier пишет ожидаемый для pre-publication case
  `notify_awaiting_approval_skipped` из-за отсутствия `case.json`; это не причина
  privacy failure.
- Provider ambiguity, timeout и retry отсутствуют.

## 18. PRODUCTION STATE AFTER TEST

- A: application SHA `f56d904…`; bot и dashboard active; OpenAI SDK и OpenAI
  environment variables отсутствуют; direct `api.openai.com:443` заблокирован
  для текущих A/AAAA answers.
- B default: active на private `10.77.0.2:8443`, profile `default-mock`, provider
  `mock`, release `f56d904…`, DB ready.
- Scoped B OpenAI unit: `inactive`, `disabled`, `Restart=no`; listener 8444
  отсутствует. Credential остаётся только в restricted B-only environment.
- Default B venv не содержит OpenAI SDK; isolated `.venv-openai` содержит
  OpenAI SDK 3.8.0.
- AUTO SEND остаётся disabled. CLIENT provider routing и P1.2C не включались.

## 19. OPEN RISKS

1. В реальном intake обнаружены organization-like markers; scanner корректно
   удержал данные, но текущий pipeline не создаёт обезличенный reviewable bundle
   или отдельный auditable redaction step для такого случая.
2. Privacy prepare failure не имеет собственного durable event.
3. `photo_hashes.json` фиксирует исходные attachment hashes, но case хранит
   рабочие изображения после in-place resize; отдельные original byte blobs в
   case отсутствуют. Это требует отдельной сверки с требованием immutable
   original media до следующего acceptance.
4. Qualified agronomic review R8 остаётся отдельным pending gate.

## 20. NEXT ACTION

Не продолжать этот E2E ручной правкой данных. Следующая инженерная работа:
воспроизвести privacy hold на synthetic identity-like text, спроектировать
contract-safe deterministic redaction/review step, который не выпускает
organization identity за пределы A, и добавить durable фиксацию pre-bundle
отказа. После полного regression нужен новый exact release и новая физическая
owner-only попытка с новым MAX case. Production/default B должен остаться Mock.
