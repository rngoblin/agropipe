# ASTRA P1.2B LIVE ACCEPTANCE + FULL CHAIN AUDIT

Дата: 2026-09-09. Независимая проверка текущего кода, фактических A/B и новых герметичных воспроизведений. Предыдущие отчёты не использованы как доказательство.

## Executive verdict — BLOCKED

**P1.2C: NO. Новый live smoke НЕ ВЫПОЛНЕН. Golden: НЕ ВЫПОЛНЕН. Новых OpenAI calls: 0.**

Причина остановки **до** первого вызова: обязательное предусловие «на A нет прямого OpenAI network path» опровергнуто физически. С A установлен TLSv1.3 к `api.openai.com:443` (69.30 ms в первом измерении). Это только TCP/TLS handshake: HTTP requests = 0, ключи, запросы модели и client data не отправлялись.

Нельзя называть такой результат smoke FAIL или PASS: smoke **NOT RUN / PREFLIGHT BLOCKED**. Разрешение на один smoke не использовано в обход заданных предварительных условий. Предполагаемая одноразовая audit-обвязка не запускалась; штатный live runner также не запускался.

Кроме runtime blocker воспроизведены HIGH-дефекты privacy, обратного принятия имён изображений и проверки фактической модели. Application code, prompts, domain schemas, evaluator scoring, provider mode и серверные настройки не менялись. Fix/commit/push/deploy не выполнялись.

## Evidence and scope

Основные новые evidence: `build/audits/p1_2b_astra/`:

- `runtime_a_pre.json`, `runtime_a_post.json`: физический A, 09:51:33–09:58:34 UTC.
- `runtime_b_pre.json`, `runtime_b_post.json`: физический B, 09:51:40–09:58:42 UTC.
- `additional_A.json`: отказ mTLS без client certificate.
- `additional_B.json`: directional key configuration, сроки сертификатов, исторические call/attempt records.
- `release_check.json`: сравнение всех 413 файлов установленного B с архивом.
- `static_shape.json`: 11 offline request constructions, **не live requests**.
- `provider_repro.json`, `boundary_repro.json` и воспроизводимые `reproduce_provider.py`, `reproduce_boundary.py`.
- `git_secret_history.json`, `test_summary.json`.

Проверки production case ограничены вычислением контрольных сумм **на A**. Его содержание не использовалось для анализа/LLM, не экспортировалось на B. Герметичные тесты использовали synthetic fixtures и локальные fake/mock providers — это не замена предметного live анализа.

## Git / releases

| Объект | Фактическое значение |
| --- | --- |
| development HEAD / main / origin/main | `28b1c8ec1a69c614892c69611dc0a2527e2f9758` |
| fresh remote origin main (`ls-remote`) | тот же SHA |
| ahead / behind | `0 0` |
| A application HEAD | `88beb0e49aed726bf8c2efef198edceafdf11865` |
| B current / readiness / manifest | `28b1c8ec1a69c614892c69611dc0a2527e2f9758` |
| B installed archive files | 413 checked, 0 mismatches |
| archive SHA-256 | `90ebf517e9ceb8a8dec00a135e905cf35c3aec8998f225c2ee80a4dd69ed98d8` |
| base requirements SHA-256 | `1bd1ae072872375cde7ba9544d219b6fb99fb41f176d623b87b39ed360065d27` |

Development tree был чист до документирования. Архив не пересобирался.
На A заранее существовал tracked diff `geo_cache.json` (5 insertions, 2 deletions); это не чистый tracked tree. Файл сохранён, его pre/post fingerprint совпал.

A/B отличаются **функционально**, не только документацией. Diff: optional OpenAI adapter; B factory/config/readiness; local provenance; заполнение двух уже существовавших optional wire fields usage/provider request ID. В wire contracts, A client/store, privacy, security, transport, durable store, prompts/domain schemas различий нет. Wire compatibility подтверждается кодом, но это не доказательство нового physical OpenAI roundtrip.

## Server A

- bot/dashboard/nginx active; PIDs 39837 / 39841 для bot/dashboard.
- bot health: status=ok, version=1.2; webhook GET: ok=true; dashboard login HTTP 200.
- ingress SQLite quick_check=ok: 7/7 events processed; pending/processing=0; 3 complete attachment sets; 6 committed items; conflicts/failure history=0.
- scanner: ok=true, cases=1, drafts=0, issue_counts={}.
- active mutation=0, SENDING=0, STUCK=0.
- В рабочем venv OpenAI SDK отсутствует.
- В .env, двух service-config directories и доступных process environments bot/dashboard OpenAI/Anthropic credentials не обнаружены. Проверено 833 файла конфигурации/acceptance evidence; 0 кандидатов, 0 отказов чтения в этом scope.
- Privileged host-wide absence НЕ доказана: `sudo -n` недоступен. Отсутствие /etc/agropipe не использовано как доказательство отсутствия credentials.
- **Network provider-blindness FAIL**: прямой OpenAI TLS egress есть. В обоих units IPAddressDeny пуст, RestrictAddressFamilies не ограничивает сеть.
- Это не доказательство сделанного OpenAI inference с A: таких вызовов в аудите нет. Отсутствие SDK/ключа не равно сетевой изоляции.

## Server B

- Ubuntu 24.04.4 LTS x86_64; NTP synchronized.
- service active, PID 34565, NRestarts=0; current release проверен по файлам, а не только symlink.
- readiness с A: ready, provider=mock; SQLite WAL, synchronous=FULL, quick_check=ok.
- B DB: 33 jobs = 20 succeeded, 7 cancelled, 5 expired, 1 ambiguous; 21 attempts = 20 succeeded, 1 ambiguous. Это pre-existing P1.1 state, **не новые попытки аудита**.
- OpenAI SDK current venv: **3.8.0**, pip check PASS. System Python SDK не имеет.
- Найдены ещё 3 сохранённых release venv с той же 3.8.0; это rollback installations, не доказательство параллельно работающих providers. Текущий service ExecStart указывает только current venv.
- Ключ в /etc/agropipe/server-b/openai-eval.env: root:agropipe-b, 0640, одна непустая запись. Значение/fingerprint ключа не выводились. Mock service environment ключа не содержит; ключ в argv не найден.
- Диск: около 61 GiB свободно; runtime temp около 592 MiB свободно; jobs temp до/после: 0 файлов.
- ProtectSystem=strict, PrivateTmp=yes, writable dirs только state/temp, AF_INET/AF_UNIX.
- provider оставался **MOCK** весь аудит, переключения/возврата не требовалось.

## Jurisdiction — FAIL / NOT VERIFIED

Армения для B и РФ для A **не подтверждены независимым placement-документом провайдера** в доступных доказательствах. Ubuntu, timezone Asia/Yerevan, IP/hostname не доказывают физическое размещение. Нужна привязанная к VM запись provider control panel/договор/attestation, без secrets.

Архитектурная граница также не проходит acceptance: A достигает OpenAI напрямую, а BND-01 демонстрирует возможный export идентифицирующего имени файла. Поэтому Privacy/jurisdiction NOT READY независимо от геолокации.

Ответы на вопросы о A:

| Возможность | Проверенный ответ |
| --- | --- |
| импортировать SDK из рабочего venv сейчас | нет |
| OpenAI key в доступном application/process scope | не найден; весь root scope недоступен |
| создать штатный OpenAI client сейчас | установленного SDK и app key нет; абсолютная невозможность не доказана |
| достичь endpoint | **да, TLS**, без HTTP/inference |
| пропустить raw identity на B | **да, synthetic filename bypass BND-01** |

## Connectivity smoke / golden / model quality

Новый smoke: NOT RUN. Call ID, structural, semantic, provider latency, actual usage/cost: **N/A**.
Golden: NO, extraction 0/5, reasoning 0/5. Новых hard-pass/semantic/hallucination/omission результатов нет.
Sol extraction: **NOT READY — acceptance не завершён**.
Sol reasoning: **NOT READY — acceptance и human review не выполнены**.
Это не вывод, что модель дала плохие новые ответы: новых ответов нет.

Historical blockers сохранены и независимо сверены по B artifacts:

| Historical run | Calls | Результат |
| --- | ---: | --- |
| sol-live-20260908-210654 | 0 | pre-provider stop; attempt records отсутствуют |
| sol-live-20260908-212357 | 1 | HTTP429 credit_balance_exhausted; terminal; usage absent; provider 6.398 s |
| sol-live-20260909-091709 | 1 | response completed; structural PASS, semantic FAIL из-за image_1 вместо paper.jpg; provider 41.387 s |

Последний historical attempt: `att_87fe80445c784affa34b696f535cbc45`.
Provider request ID: `req_6604dd07a3fe4833ab36f23bda93300e`.
Usage: input=10247, output=1972, cached=0. Оценка по snapshot: **$0.080428**, не подтверждённый billing total. Normalized model не доказывает raw returned model из-за PRV-01.

Human review worksheet: нового worksheet нет; replay human scores не заполнены. Автоматический quality=100 нельзя выдавать за human agronomic review.

## Pricing / latency / usage

Официальный snapshot проверен отдельно: [GPT-5.6 Sol](https://developers.openai.com/api/docs/models/gpt-5.6-sol): стандартный контекст input $4/M, cached input $0.40/M, output $20/M. Snapshot проекта совпадает. Стоимость считается evaluator, не adapter.

Для **нового live запуска** extraction/reasoning provider, executor, validation min/mean/p50/p95/max и cost min/mean/max: N/A (n=0). Projected full case: N/A, порог $2 не оценивался.

Независимый A↔B authenticated readiness roundtrip: 274.60 / 270.52 / 271.99 ms; mean=272.37 ms. Включает TCP/TLS/HTTP readiness и DB-check, **не** model inference, не чистый WireGuard RTT и не полноценную transport latency большого bundle. Три health samples не заменяют stage latency distribution.

В current evaluator поле validation_ms = attempt_ms − provider_ms включает snapshot/hash/I/O/publication, а не только validators (EA-05).

## Request invariants / structured outputs

Offline проверены все 10 golden requests и smoke, **0 network calls**:

- exact requested model gpt-5.6-sol; medium; Responses payload;
- explicit store=false; stream=false; truncation=disabled; max_output_tokens=16000; timeout=120s;
- strict json_schema; extraction_v2/reasoning_v2;
- 21 extraction / 18 reasoning object schemas: additionalProperties=false, все properties required;
- canonical prompt ID/version/hash и schema/artifact/image hashes сохранены в static_shape.json;
- numeric constraints, enums/const и nested version markers сохраняются conversion; defaults удаляются, ge/le переводятся в minimum/maximum;
- local eval ID и запрещённый production case ID в payload отсутствуют.

Canonical filename label ставится непосредственно перед каждым изображением, media hashes совпадают с hydrated inputs. Arbitrary media paths/names fail closed.
**На фактическом новом HTTP request store=false/model/usage не проверены, потому что нового request нет.** Historical sanitized metadata не является wire capture.

SDK client construction и with_options задают max_retries=0. Штатный executor retry ownership остаётся отдельным: live CLI по умолчанию допускает 2 safe retries / до 13 calls, что не подходит к текущему разрешению без retries (EA-01).

## Fixture / image privacy

Exact smoke: synthetic technical card, визуально проверена; не изображает клиентское поле. Intake прямо указывает отсутствие farm/field/region/GPS/lab/sowing date.

Smoke JPEG SHA-256: `168853762b124e55342f5450a290b0381d94b7e4a935578de107b84338effa4e`.
Все 17 committed JPEG decode 1200×800; EXIF empty, GPS/XMP/ICC/comments отсутствуют, только JFIF metadata.
Offline fixture scanner findings=0; безопасные canonical names; MAX/contact/local path/production identity не обнаружены.

**Exact fixture gate PASS; общий A→B privacy gate FAIL из-за BND-01.** Direct-B eval не создаёт A clearance; это ограничение охвата, а не разрешение считать полный boundary проверенным.

## A→B→OpenAI chain

| Boundary | Подтверждено | Отказ / ограничение |
| --- | --- | --- |
| A request snapshot | prompt/version/hash, input manifest, freshness | stale case rejected |
| privacy/bundle/clearance | нормализация text/images, bundle hash и clearance bound | BND-01 source-filename bypass |
| A durable mapping | stable job/correlation, semantic-bundle dedup | unchanged request повторно даёт тот же job |
| signed A→B envelope | direction/type/key ID/hash/HMAC/lifetime, duplicate JSON-key guards | stale/wrong direction/key rejected в hermetic tests |
| WireGuard / mTLS | ready over wg; cert-required rejection без client cert | public bind отсутствует, nft default drop |
| B durable acceptance | register/claim before inference; WAL/FULL; durable result | exact concurrent/replayed job не вызывает duplicate в тестах |
| B hydrate/execute | prompt/schema/artifact hashes/privacy rechecked | source-name mapping failure BND-02 при возврате |
| OpenAI adapter | bounded payload, explicit store=false, disabled SDK retry | PRV-01 wrong-model normalization; PRV-02 usage-bearing retry |
| validators | JSON parse → structure → semantics → freshness → publish | mandatory checker не обойдён, но есть пробелы coverage |
| durable/signed B result | result checksum and immutable stored response | BND-03 ambiguity state; BND-04 expired cached envelope |
| A result acceptance | job/correlation/request checksum/schema/freshness, repeat validators | BND-02 filename rejection; BND-05 unchecked provenance |

Физический HMAC execution в этой сессии не инициировался, чтобы не создавать задания. Runtime B keyring: один A verify key, отдельный B signing secret; оба >=256 bits, secrets различаются, файл0640. Cryptographic positive/negative behavior проверен герметично. mTLS health сам по себе **не проверяет HMAC**.

WireGuard wg0 активен, private addresses A=10.77.0.1/B=10.77.0.2. B listens8443 только private address. nft INPUT/FORWARD DROP;8443 разрешён только A private IP, WireGuard только A public IP, SSH только admin IP. UFW inactive не означает отсутствия firewall: nft rules проверены.

Reboot/backpressure/lost-response не повторялись физически. Durable/security/transport код относительно A functional baseline не менялся; B factory/readiness и provenance integration изменены. До P1.2C нужен новый controlled physical chain regression после fixes; старый P1.1 и green replay не заменяют его.

## Error / retry taxonomy — FAIL overall

| Outcome | Текущая adapter disposition | Оценка |
| --- | --- | --- |
| billing/quota HTTP429 | terminal | historical trace подтверждает |
| обычный HTTP429 rate limit | safe_retryable | разрешённость retry зависит от operator budget; CLI сейчас несовместим с запретом |
| authentication401, permission/model403/404 | terminal | code/tests |
| proven request_not_sent | safe_retryable | требует достоверного pre-dispatch сигнала |
| timeout / reset / connection uncertainty /5xx | ambiguous | executor автоматически не повторяет |
| refusal / content block | terminal | code/tests |
| truncation/incomplete | terminal | code/tests |
| schema-invalid / semantic-invalid | terminal, not accepted | порядок проверен |
| failed response rate_limit_exceeded WITH output usage | safe_retryable | **PRV-02: неверное допущение before-inference** |

Нет доказательства live duplicate в этом аудите. Два fake provider вызова для usage-bearing rate-limit воспроизведены; это реальный пробел политики, а не реальный второй платный запрос.
Transport retries повторяют тот же signed job и не равны новому inference; дедупликация в проверенных путях работает. BND-03 отдельно нарушает end-to-end представление ambiguity.

## Call accounting

- До текущего аудита: **2 dispatch attempts**, по двум ledger + двум attempt records + двум distinct provider request IDs.
- Текущий аудит: **0** OpenAI requests, **0 retries**, golden=0.
- Cumulative documented P1.2B: **2**. Provider billing console не сверялась, поэтому это accounting проверенных application records, не всего аккаунта.
- Текущая API cost: $0 от этого аудита; historical known usage estimate $0.080428, quota attempt usage отсутствует.
- API via A: 0; A TLS diagnostic HTTP requests: 0.
- Ни одного нового evaluator run directory на B не создано.

## Logs / secrets — PASS within inspected scope

- Current tracked tree: только два synthetic negative-test credential-like literals.
- Все 1103 reachable Git blobs проверены на OpenAI-like key pattern: 2 версии этих тестовых literals, 0 неразобранных кандидатов. Это pattern scan, не универсальное доказательство отсутствия всех форм секретов.
- B eval evidence: 120 файлов, 0 actual-key/pattern hits до и после.
- B journald с 2026-09-08: проверено около134 KB; key, image base64, artifact/prompt marker, raw response marker, signed-URL/token markers не обнаружены.
- B process arguments: actual key отсутствует; mock-service environment provider key не содержит.
- Ключ не копировался на A/development; значение и полный key fingerprint не опубликованы.
- Нормализованный provider_response.json может содержать output_text: это application-owned sanitized eval evidence, не raw SDK object и не metadata-only operational log. Synthetic fixtures намеренно сохранены в dedicated eval root.
- Early-failure automatic scan gap EA-06 компенсирован **независимой** проверкой уже имеющихся artifacts, но дефект кода не исправлен.
- Host-wide root-only A secret absence, недоступные логи/внешние collector logs не доказаны.

## Production isolation — PASS

Сравнение pre/post:

- весь cases/:53 файла, 4,890,186 bytes — fingerprint одинаковый;
- 2026-09-08_001:42 файла, 4,887,676 bytes — fingerprint одинаковый;
- все таблицы ingress — counts/state/content digests одинаковые;
- все B jobs/attempts/tombstones/nonces — одинаковые;
- geo_cache.json pre-existing change сохранён;
- B production temporary jobs:0 файлов;
- no new remote job, delivery attempt, OpenAI output в real case; no send/approve/render/deploy/restart.
- Local regression safety checks: git tree, real cases и protected production state unchanged.

## Regression / replay

1. Первый full pytest: **550 passed, 1 failed**,44.90s. Причина: тест ищет подстроку912 во всём JSON, она случайно встретилась в job UUID. Это подтверждённый дефект теста, не найденная утечка телефона.
2. Повтор **без изменения кода**, с отключением pytest cache provider: **551 passed**,45.35s. Один dependency deprecation warning.
3. Flaky defect детерминированно воспроизведён с допустимым job ID, содержащим912. Оба исхода сохранены; повторный PASS не стирает первый failure.
4. Replay `astra-prelive-replay` и `astra-post-audit-replay`:10/10 hard/schema/semantic PASS; quality100; scoring framework не менялся. «Prelive» — название baseline; после него live не было.
5. BND-01…05 и PRV-01/02 независимо повторены root с exit0; no API, no client case.
6. Первые targeted проверки reviewers имели sandbox-only teardown error записи safety.json; не считались зелёными командами. Последующий root full run завершился полностью.

## Findings

Всего: **CRITICAL0 / HIGH5 / MEDIUM10 / LOW1**. Severity относится к подтверждённому сценарию; отсутствие новых live ответов не скрыто.

### A-01 — HIGH — прямой provider network path с A

Evidence: runtime_a_pre/post.json; TLS api.openai.com:443 success; units не запрещают IP egress.
Scenario/impact: компрометация/ошибка A при появлении credentials сможет отправить данные напрямую; заявленная jurisdiction boundary не enforced.
Remediation: отдельная контролируемая A egress policy с проверкой всех необходимых MAX/weather/update routes; повторная отрицательная проверка endpoint. Не менять firewall вслепую из аудита.
Blocks P1.2C: **YES**; blocks current preflight.

### BND-01 — HIGH — исходное имя файла проходит recursive privacy

Evidence: `server_boundary/privacy.py:362`; scanner проверяет только первый regex match.
Repro: cropcalc.yield.note = `field.jpg copied from client_rassvet_field42.jpg`. Schema-valid reasoning request, automated-only clearance, marker остался в outbound bundle, B privacy PASS и synthetic execution succeeded.
Impact: возможная передача идентифицирующего source filename на B и далее в artifact text OpenAI. **Production leak не утверждается.**
Remediation: проверять все совпадения во всех nested strings; добавить full A→bundle→B adversarial regression. JSON-key text scanning также требует отдельного schema-reachable теста.
Blocks P1.2C: **YES**.

### BND-02 — HIGH — numeric ingress filenames не принимаются обратно

Evidence: `intake.py:600`, `server_boundary/privacy.py:597`, `server_boundary/server_b.py:489`, `server_boundary/server_a.py:530`, `extraction/CHECK_EXTRACTION.py:133`.
Repro: A001.jpg…006.jpg → Bmedia_001.jpg…media_006.jpg; B validators PASS; A ProtocolError semantic validation; authoritative extraction отсутствует, provider calls1.
Impact: нормальный MAX ingress не завершает A→B→A даже при корректном provider response. Direct-B golden этого не выявляет.
Remediation: immutable canonical↔local mapping на A, корректная reconciliation без экспорта source names.
Blocks P1.2C: **YES**.

### PRV-01 — HIGH — фактическая модель подменяется requested model

Evidence: `llm_execution/openai_provider.py:26`, `:530`; `evals/live_openai.py:208`.
_SAFE_PROVIDER_ID не допускает точку; missing/invalid raw model заменяется requested model. Даже другой dot-containing model проходит как Sol. Root fake-client reproduction прошёл structure+semantics и публикацию.
Impact: exact-model acceptance и model provenance недостоверны. Это не доказательство смены модели в прошлой live попытке.
Remediation: отдельная validation raw model ID, fail closed при missing/mismatch; не fallback на requested; raw-safe model evidence до normalization.
Blocks P1.2C: **YES**.

### EA-01 — HIGH (current acceptance scope) — штатный live runner может превысить разрешение

Evidence: `evals/live_openai.py:57`, `:433`, `:473`.
Default safe retries2, максимум13; smoke retry policy допускает2 attempts. Это конфликтует с данным разрешением на ровно один smoke без retries.
Impact: даже классифицированный safe429 мог бы вызвать неразрешённый повтор. Здесь runner не запускался.
Remediation: explicit no-retry/max11 configuration, hard pre-dispatch budget, полный smoke gate перед golden. Scoring/prompts не менять.
Blocks current unmodified live runner / subsequent acceptance: **YES**.

### BND-03 — MEDIUM — ambiguity превращается в FAILED на границе

Evidence: `server_boundary/server_b.py:294`, `:520`, `server_boundary/server_a.py:509`, `server_boundary/durable_store.py:26`.
Repro: ambiguous provider timeout → wire failed, attempt_status ambiguous, B state failed, A state failed;1 call.
Impact: state-based monitoring/retention теряет unresolved ambiguity; FAILED purgeable, ambiguous исключён из обычного purge. Exact job dedup остаётся; duplicate не доказан.
Remediation: сохранять UNKNOWN_AMBIGUOUS/disposition в wire и обеих durable machines.
Blocks P1.2C: **YES для acceptance ambiguity semantics**.

### BND-04 — MEDIUM — cached result envelope истекает раньше job TTL

Evidence: `server_boundary/server_b.py:403`, `:442`, `server_boundary/security.py:125`.
Repro: +301s после завершения при job TTL600s; B возвращает те же bytes; A rejects expired envelope.
Impact: late lost-response reconciliation не восстанавливается без дополнительной процедуры.
Remediation: свежее signed envelope вокруг immutable durable result, неизменные inner checksum/job binding, без повторного inference.
Blocks P1.2C independently: **NO**; recovery limitation должна быть закрыта до operational acceptance.

### BND-05 — MEDIUM — signed provenance не сверяется с request

Evidence: `server_boundary/server_a.py:483`.
Repro: B-authenticated response с wrong prompt_id/hash и attempt_number999 принят/опубликован.
Impact: доверенный B может записать противоречивый audit provenance. Не unauthenticated forgery; wrong-job checksum bypass не найден.
Remediation: bind prompt ID/version/hash и attempt metadata к durable A request, включая recovery.
Blocks P1.2C independently: **NO**.

### PRV-02 — MEDIUM — failed rate-limit с generated tokens разрешает retry

Evidence: `llm_execution/openai_provider.py:558`.
Repro: failed rate_limit_exceeded с output_tokens500 → safe_retryable; executor max_attempts2 делает2 fake calls.
Impact: классификация before-inference не учитывает evidence выполненной работы; возможен повтор затрат/неоднозначного outcome.
Remediation: fail closed/ambiguous при признаках выполненной генерации; безопасный retry только при доказанном отказе до inference.
Blocks P1.2C: **YES до разрешения retry ambiguity**.

### PRV-03 — MEDIUM — отсутствие image evidence может пройти checker

Evidence: `extraction/CHECK_EXTRACTION.py:119`, `:170`.
Repro reviewer:6 images, empty frames/observations/counts с photos_present=true, angles_count6, counts_provided=true проходят structure/semantics.
Impact: checker валидирует существующие ссылки, но не полноту media coverage и истинность всех presence flags.
Remediation: явные completeness/flag-consistency tests; не придумывать отсутствующие наблюдения.
Blocks P1.2C independently: **NO**, но exact smoke frame semantics и независимая review обязательны.

### EA-02 — MEDIUM — hallucinations=0 не доказывает grounding

Evidence: `evals/evaluator.py:223`, `reasoning/CHECK_REASONING.py:100`.
Hermetic fabricated lab-quality/no-frost или field-no-fungi assertion прошли hard PASS/quality100/hallucinations0; numeric lab moisture claim правильно блокируется.
Impact: enumeration/scoring не охватывает все unsupported qualitative statements.
Remediation: targeted unsupported-fact checks и обязательный human agronomic worksheet; auto score не единственный acceptance.
Blocks P1.2C: **YES если независимый factual review не выполнен**; новой live hallucination не наблюдалось.

### EA-03 — MEDIUM — ограниченная валидность vision benchmark

Evidence: `fixtures/eval/suite.json:68`, `:162`; `fixtures/eval/generate_synthetic_photos.py:169`, `:192`.
5+5 entries имеют только3 unique input bundles на stage; картинки содержат текст expected observations. Grain density card рисует2 plants/0.25m², но сообщает6.8 plants/m².
Impact: OCR/card-contract evaluation не доказывает field-photo agronomic recognition; fixture визуально противоречива.
Remediation: отдельное разрешённое расширение benchmark с согласованными synthetic annotations, затем privacy-cleared real-image review. В этом аудите fixtures/scoring не менять.
Blocks P1.2C independently: **NO**; сильные quality claims не обоснованы.

### EA-04 — MEDIUM — golden не является physical full-chain E2E

Evidence: `evals/live_openai.py:414`; `fixtures/eval/suite.json:162`.
Runner вызывает local B executor; reasoning использует записанные extraction/SCORE/CropCalc, не новый extraction.
Impact: suite не доказывает clearance, network durable jobs, B→A acceptance и последовательную связность двух model stages.
Remediation: отдельный controlled physical boundary rehearsal после исправлений; не переименовывать direct-B suite в full-chain PASS.
Blocks readiness claim based solely on golden: **YES**.

### EA-05 — LOW — misleading validation latency label

Evidence: `evals/evaluator.py:349`, `llm_execution/executor.py:103`.
Impact: validation_ms включает storage/snapshot/hash/publication; transport не измеряется.
Remediation: назвать local overhead либо добавить отдельные timers; не смешивать с OpenAI/WireGuard.
Blocks P1.2C: **NO**.

### EA-06 — MEDIUM — leak-scan assertion пишется до scan, early failure его обходит

Evidence: `evals/live_openai.py:463`, `:553`, `:557`.
Impact: metadata key_leak_scan=pass не является доказательством; smoke failure exits before scan. Реальная утечка не установлена.
Remediation: независимый/finally scan по каждому исходу, записывать результат только после успешного scan.
Blocks P1.2C: **YES если artifacts остаются непроверенными**; текущие проверены отдельно.

### EA-07 — MEDIUM — flaky privacy regression false positive

Evidence: `tests/test_pre_p1_c_hardening.py:490`.
Repro: допустимый job UUID содержит912; глобальное substring assertion считает это phone leak. Sensitive email/token/path/full phone удалены корректно.
Impact: недетерминированный красный regression gate при исправном sanitizer.
Remediation: проверять sensitive fields/полный телефон/детекторы, добавить deterministic opaque-ID912 fixture; sanitizer не менять ради удаления цифр из IDs.
Blocks P1.2C independently: **NO**; первый failure должен оставаться в evidence.

## Remaining unknowns

- Exact physical jurisdiction A/B и договорные processing guarantees.
- Host-wide privileged A credentials/log scope.
- Новый raw returned model, live store=false wire construction, image-reference behavior после fix.
- Реальные Sol extraction/reasoning quality, cost и latency distribution; human agronomic review.
- End-to-end result acceptance по нормальным MAX numeric photos после canonical mapping fix.
- Reboot/backpressure/lost-response с OpenAI outcomes на physical B после fixes.
- JSON-key privacy reachability через strict domain schemas.
- Account-wide billing/call completeness вне сохранённых P1.2B application records.
- Задержка response reconciliation за пределами envelope lifetime.
- Автоматизированная credential/certificate rotation не проверялась; текущие TLS certificates истекают 2026-12-07.

## P1.2C readiness

| Направление | Решение |
| --- | --- |
| Technical chain | **NOT READY** |
| Privacy / jurisdiction | **NOT READY** |
| Sol extraction | **NOT READY: acceptance pending**, не новая оценка качества модели |
| Sol reasoning | **NOT READY: acceptance + human review pending** |
| Shadow real-case P1.2C | **NO** |

Следующая отдельная задача: сначала устранить подтверждённые blockers с регрессией и exact release deployment. Любой сетевой/firewall rollout должен иметь собственный controlled plan и проверку сохранения MAX/weather/dashboard. Затем отдельно разрешить один no-retry smoke; golden только после полного smoke PASS. **Этот отчёт не запускает исправления, deployment, новый smoke или P1.2C.**

`P1_2B_SOL_EVALUATION.md` не изменён: нового успешного golden run нет. Этот audit report и ignored build evidence не закоммичены/не pushed.

## Remediation addendum — 2026-09-09

Этот раздел является ссылкой на последующий blocker-fix package и не
переписывает исторический verdict, severity или evidence аудита выше. На момент
создания addendum новый smoke/golden не запускался и новых OpenAI calls не было.

Реализация и точная матрица A-01, BND-01…05, PRV-01…03 и EA-01…07 находятся в
`docs/openai_adapter/P1_2B_PRE_ACCEPTANCE_FIXES.md`. Controlled Server A egress,
rollback и legitimate-route inventory находятся в `deploy/server-a/README.md`;
operator placement evidence — в
`docs/openai_adapter/P1_2B_PLACEMENT_EVIDENCE_CHECKLIST.md`; обновлённый no-retry
direct-B порядок — в `docs/openai_adapter/P1_2B_SOL_LIVE_RUNBOOK.md`.

Исторический статус этого документа остаётся `BLOCKED`. Closure определяется
только результатом полного regression gate и physical deployment exact нового
commit на A/B с provider `mock`, активным запретом OpenAI egress на A и
неизменными production fingerprints. Сам addendum не разрешает provider call,
smoke, golden, production case или P1.2C.
