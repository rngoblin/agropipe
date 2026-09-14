# AUTOMATIZATION — canonical project handoff

Это canonical current-state entry point для следующей сессии. Перед любым deployment, live provider call, approval или delivery повторно проверить runtime.

Снимок: 2026-09-14, после завершения второго физического owner-only E2E.

## 1. RESULT

**WORKING_OWNER_ONLY_E2E_MVP**

Production-shaped owner-only TEST pipeline прошёл физически целиком:

`MAX → Server A → privacy/redaction → WireGuard/mTLS/HMAC → Server B → OpenAI → Server B → Server A → deterministic stages → HTML/PDF → manual approval → TEST_OWNER_ONLY → MAX owner`.

Серверный lifecycle завершился в `SENT`; владелец отдельно подтвердил фактическое получение PDF в исходном MAX-чате. Это доказывает рабочий owner-only MVP. CLIENT delivery и публичный production rollout этим результатом не разрешены.

## 2. RELEASES

| Назначение | Exact SHA |
|---|---|
| Выполнение live intake, OpenAI workflow и публикации | `847709cd36628f523b69dee0dd5894028a2400da` |
| Текущий runtime Server A и Server B | `e5731de2e74035fe7f6f482d00bac8a064e3f581` |

Второй SHA исправляет dashboard lifecycle: валидный `owner-test-automated` privacy clearance теперь считается cleared только для TEST case, привязанного к configured owner. Для CLIENT и чужого recipient gate остаётся закрытым.

Текущий release archive B:

- archive SHA-256: `8645bf05c448bfa1666c05b61a45b2b176efab9c2f30058d8682b3b5f78b9021`;
- manifest-file SHA-256: `b9fec0f78f0a4829429f380b9210a8814fe0024250bd9f4546e9082fcffc31d4`;
- 541 archive member;
- локальный regression: `720 passed`, 0 failed, одно dependency deprecation warning;
- safety guard: Git tree, реальные cases и production state не изменялись тестами.

## 3. TEST CASE

- Case ID: `2026-09-14_002`.
- Источник: новый реальный MAX ingress.
- Classification: `TEST`.
- Owner binding: PASS; originating MAX chat совпал с configured owner.
- Материалы: текст и 4 фотографии, voice отсутствует.
- Assembly: `committed`.
- Первичная case revision для OpenAI authorization: `sha256:324f6c71c3f0dc1ea1a1c2a7791a557a3c49a4f530ada2a36b413d05bad0342a`.

Исторические cases не использовались.

## 4. MAX INGRESS

- Ingress принят реальным MAX webhook path.
- Durable commit выполнен до дальнейшей обработки.
- Итоговая ingress DB: 19 processed, 0 accepted pending, 0 processing, 0 retryable failure, 0 terminal failure.
- Duplicates/conflicts/operator requeues: 0/0/0.
- Case scanner после доставки: 4 cases, 0 drafts, 0 findings.

## 5. PRIVACY / REDACTION

- Raw identity и authoritative intake остались на Server A.
- Deterministic redaction обнаружила `coordinates`, `identity_metadata`, `organization`.
- Во всех durable redaction evidence итог `AUTO_CLEAR`; `findings_after=[]`.
- Rules version: `deterministic-redaction-v1`.
- Sanitary re-scan: PASS.
- Extraction outbound bundle: `sha256:23f301f7c5f32a9da68af1e545319c123fccf89b98678dd6e8f0700f0744652c`.
- Scoped clearance: `owner-test-automated`, exact owner-bound TEST scope.
- Reasoning bundle получил отдельный automated clearance после deterministic materialization.
- `PRIVACY_REVIEW_REQUIRED` отсутствует.

Ручного редактирования intake и ручного repair не было.

## 6. ORIGINAL MEDIA PROVENANCE

- 4 входных фотографии.
- 4 immutable original blobs, сохранённых до первого lossy transform.
- 4 original references и 4 уникальных original hashes.
- 4 working derivatives.
- 4 provenance items с цепочкой `original → working → outbound`.
- Assembly media invariants: PASS.
- Outbound — re-encoded JPEG; EXIF entries 0, GPS/coordinates отсутствуют.
- Provenance binding hash в assembly: `sha256:c78ccf893e5948508563426b86f9b22505d840a9ae780f2531056bb5cefb2013`.

## 7. A→B TRANSPORT

- Использован настоящий physical transport, direct-B runner не применялся.
- WireGuard: PASS.
- mTLS: PASS.
- Directional HMAC и signed envelopes: PASS.
- На B созданы durable jobs; незавершённых B jobs после теста нет.
- A-side provider blindness и egress policy pre-flight: PASS.

## 8. OPENAI EXECUTION

В рамках одной exact owner-bound authorization выполнен один workflow с двумя обязательными provider stages:

| Stage | Job | Attempt | Duration | Tokens in/out/total |
|---|---|---:|---:|---:|
| Extraction | `job_e1ccba4f42b7983dfe2526cee3e31cd1` | 1 | 44.281 s | 14,222 / 2,848 / 17,070 |
| Reasoning | `job_f2ea46f0bf7f23961c044ee31427b91a` | 1 | 58.734 s | 12,022 / 4,383 / 16,405 |

Параметры: `gpt-5.6-sol`, effort `medium`, Responses API, strict schema, `store=false`, retries 0. CLIENT routing не включался. После workflow scoped OpenAI service остановлен и disabled; listener 8444 отсутствует.

## 9. VALIDATION

- Extraction structural validation: PASS.
- Extraction semantic validation: PASS.
- Reasoning structural validation: PASS.
- Reasoning semantic validation: PASS.
- ObservationRef/ImageSlot contracts: PASS.
- Nullable semantics и reasoning normalization: PASS.
- Provenance и deterministic preservation: PASS.
- Unsupported-claim checks: PASS.
- Provider attempts: ровно 1 на stage; ambiguity и retry отсутствуют.

Authoritative A file hashes:

- `extraction.json`: `2dc7539d83b2a915b04abbca9e9c7e4c1d5bbf1384a9561c0497ffe0821a01a2`;
- `reasoning.json`: `daa3646ba17e91258b91503336441adf3cdd69173619947af204fb7793891f16`.

## 10. B→A RETURN

- B сохранил signed result до успешного ответа.
- A выполнил exact reconciliation обоих jobs.
- Request/result checksum, prompt, schema, revision, input manifest, attempt и media mapping provenance совпали.
- Extraction и reasoning были приняты без ручной правки.
- Никакого повторного OpenAI execution при dashboard remediation не выполнялось.

## 11. DETERMINISTIC STAGES

- GEO: completed за 0.428 s; hash `ab0e6d2260ef5d91690e49203afb541fd237936d20e0a4ae93255dca4525dbd5`.
- Weather: `not_applicable`, поскольку точные coordinates/dates отсутствовали; это допустимое nullable состояние.
- CROPCALC: completed за 0.382 s; hash `c1a13e947a935c267612325c385e79b0f652633f288feb9a3c9a904062731ce8`.
- SCORE: completed за 0.257 s; hash `5c546d41d2ef921ed3ca5031b952049ee96e217f7c976f2cb80865f795aae653`.
- Authoritative case build: completed за 0.367 s.
- `case.json` SHA-256: `b49928b59fdbd6a0711f5ec4047627dcc4c1b1f1426bcb9f712a2afb88dc8724`.

## 12. PUBLICATION / PDF

- Publication revision: `a9f0b8208174addf38564e972e95d780ce411abaab3b7b0e69d0c9b3697be24f`.
- `publication.json` SHA-256: `793b5e71533d4628a66029bcc6d349e694af84abea48d60651b38901093a443c`.
- Заключение PDF SHA-256: `6a5fbfe4f3bf58d3974dca8d6e5b33ff045720b566993d14decbe7d2b3bd797c`.
- Размер PDF: 328,639 bytes; 5 pages; PDF 1.7.
- HTML SHA-256: `fd46378a878a40ff18e67d9df9965f5e2f7510eb3e6bc6554c1eec177e4e6fd5`.
- List PDF SHA-256: `206e4e566d57a982df7660a98f642013f8b2cead3bf16484bb62e4af263b0a76`.
- List HTML SHA-256: `a11ba4c7082344c094482af7b56e32f947acb1758599f37a4c6d4640442acb00`.

## 13. APPROVAL

- После публикации lifecycle был `APPROVAL_REQUIRED`, privacy `CLEARED`.
- Владелец просмотрел кейс через authenticated dashboard.
- Одно dashboard-действие создало exact approval и TEST_OWNER_ONLY send request.
- Approval timestamp: `2026-09-14T09:38:46.463382Z`.
- Approval привязан к exact revision, case SHA, PDF SHA и originating owner destination.
- Автоматического approval не было.

## 14. MAX DELIVERY

- `SEND_REQUESTED`: `2026-09-14T09:38:46.473965Z`.
- Immutable delivery attempt начал `SENDING`: `2026-09-14T09:38:50.496194Z`.
- MAX подтвердил delivery: `2026-09-14T09:38:52.816081Z`.
- Итоговый lifecycle: `SENT`; `STUCK` отсутствует.
- Hash immutable delivery spool совпал с published PDF: `6a5fbfe4f3bf58d3974dca8d6e5b33ff045720b566993d14decbe7d2b3bd797c`.
- Владелец подтвердил фактическое появление PDF в исходном MAX-чате.

## 15. TIMELINE

Все времена ниже UTC.

| Время | Событие |
|---|---|
| 07:10:17 | real MAX case committed |
| 07:11:20 | TEST classification recorded |
| 07:12:27 | privacy auto-clearance committed |
| 07:12:28 | scoped OpenAI authorization и workflow start |
| 07:13:13 | extraction accepted |
| 07:13:13–07:13:14 | GEO/CROPCALC/SCORE completed |
| 07:14:13 | reasoning accepted |
| 07:14:16 | case build и publication committed |
| 09:38:46 | owner approval и send request |
| 09:38:50 | immutable delivery attempt started |
| 09:38:52 | MAX delivery confirmed |
| после SENT | owner confirmed physical receipt in MAX |

## 16. COST / TOKENS

- Input tokens: 26,244.
- Output tokens: 7,231.
- Total tokens: 33,475.
- Cached input tokens: 0.
- Provider calls: 2, по одному на extraction и reasoning.
- Денежная стоимость не вычислена: authoritative billing amount отсутствует в Responses evidence, а непроверенную цену модели применять нельзя.

## 17. ERRORS / WARNINGS

- Machine failure во время live workflow: 0.
- Retry/ambiguity/manual repair: 0/0/0.
- После live publication найден integration blocker dashboard lifecycle: scoped owner-test clearance ошибочно не считался privacy-cleared.
- Root cause исправлен в `e5731de2e74035fe7f6f482d00bac8a064e3f581`; добавлен regression, CLIENT/foreign-owner fail-closed сохранён.
- После текущего restart A и текущего deploy B warning-or-higher journal entries отсутствуют.
- Ранее при установке `4f06ea…` B временно не читал release manifest из-за его file mode; текущий manifest читаем, service healthy. Release installer остаётся кандидатом на hardening явным mode `0644`.

## 18. PRODUCTION STATE AFTER TEST

Server A:

- runtime release `e5731de2e74035fe7f6f482d00bac8a064e3f581`;
- bot и dashboard active;
- `/health/release` PASS, process-loaded release совпадает;
- ingress pending 0, scanner findings 0;
- local verified backup `cases_2026-09-14_093852.tar.gz`, 173 files;
- root filesystem: около 77.2 GB free.

Server B:

- immutable current release `e5731de2e74035fe7f6f482d00bac8a064e3f581`;
- default service active+enabled на `10.77.0.2:8443`;
- production/default provider остаётся `mock`;
- scoped OpenAI service inactive+disabled, порт 8444 не слушает;
- mTLS readiness PASS, DB `quick_check=ok`, in-flight jobs 0;
- root filesystem: около 64.3 GB free.

`AUTO SEND` остаётся disabled. Следующий live OpenAI case требует новой отдельной authorization.

## 19. OPEN RISKS

1. **Off-host backup требует восстановления.** Последняя попытка 2026-09-14 завершилась `remote_create_failed`; последний verified off-host backup датирован 2026-09-08 и не содержит текущий кейс.
2. **CLIENT rollout не принят.** Физически доказан owner-bound TEST MVP; внешний CLIENT delivery требует отдельного решения и проверки.
3. **Voice не проверен этим физическим case.** Voice path покрыт кодом/тестами, но текущий E2E включал только текст и фотографии.
4. **Weather не был физически вызван.** В этом case coordinates/date были недоступны; система корректно использовала `weather_not_applicable`.
5. **Deploy hardening.** Installer B должен явно нормализовать mode release manifest, чтобы исключить повторение исторической ошибки permission.
6. **A checkout содержит runtime-local state.** Модифицированный `geo_cache.json` и untracked public certificates нужно сохранять при будущих deploy; `git add .` на A запрещён.
7. **Исторические B rows.** В durable DB остаются 2 старых `ambiguous`, 10 `cancelled`, 8 `expired`; текущий case к ним не относится, in-flight jobs отсутствуют.

## 20. NEXT ACTION

Ближайший приоритет — восстановить и проверить encrypted off-host backup, чтобы новый case и delivery evidence были защищены вне Server A. Затем стоит harden B installer явным mode manifest и провести отдельный physical TEST с voice и применимым weather path. CLIENT routing и автоматическую отправку не включать без отдельного acceptance решения.
