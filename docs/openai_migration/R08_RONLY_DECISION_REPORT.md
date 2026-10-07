# R08-RONLY — decision report

2026-10-07. **OFFLINE PASS. Implementation candidate complete; STOP.**

Выполнена последовательность inspect/design → RED → minimal implementation → GREEN → offline acceptance. Новые production authorization/job/binding не создавались. Provider API requests, model-list/auth probes и inference не выполнялись. Исторические live totals остаются **OpenAI 1 / Anthropic 0 / Reasoning 0**. No-dispatch guard сохранён. R08 — PAUSED; R09 — NOT_STARTED.

## Изменения

Добавлены только:

- `server_boundary/reasoning_only.py` — узкий A-side driver и signed Reasoning-only authorization/binding.
- `tests/test_r08_reasoning_only.py` — 35 offline tests.
- [R08_RONLY_DESIGN.md](R08_RONLY_DESIGN.md) и этот отчёт.

HEAD остаётся `8a9049390ff1482eb6bde2c58e574f458bc3b118`; новые файлы не закоммичены, commit/push/deployment не выполнялись. Все 601 существующий source file совпадают с принятой release manifest. Provider adapters, models, prompts, output/wire schemas, generation settings, SDK pins, retries и старый owner workflow не менялись.

Driver — библиотечный API, без CLI, собственного HTTP transport, SDK client, scheduler или автоматического подключения к owner workflow. `owner_test_e2e.run` не используется. На A/B этот новый файл не установлен: для read-only verification на A его кандидат исполнялся только в памяти под запретом записи и сети.

## Авторизация и provenance

Driver фиксирует оригинальные Call 1R job ID и hashes submitted envelope, signed result, raw Extraction. Проверяет HMAC исторических envelope на их recorded issued_at, integrity, durable accepted result/status, request/result/media binding, authoritative output и штатный CHECK_EXTRACTION. В authorization включён digest всех файлов исторического job directory; изменение истории после выдачи разрешения отклоняется. Исторические job/result/signatures/bindings не записываются и не переподписываются.

Допускается только accepted route:

| Поле | Значение |
| --- | --- |
| route_id | `r08-cost-route-1` |
| full route digest | `sha256:4b2261eceab7f2844fc29c5c9df7d15fcb28500491873c75e5327ee9cd4a7330` |
| profile_id | `r08-cost-profile-1` |
| Reasoning profile digest | `sha256:08711712520a133a24be602ed60fe6fa76e825cba05f48145af4e1cfbaef37e0` |
| B release | `8a9049390ff1482eb6bde2c58e574f458bc3b118` |

Авторизация имеет собственную HMAC domain, literal stage=`reasoning`, один конкретный request/manifest и stage-specific route binding, canonical case path, operator, isolated historical A signer и отдельный срок действия. Она не является списком разрешений на оба stages. Срок — целое число секунд от 960 до 3600; перед dispatch должно оставаться не меньше stage timeout + 60s. Другие stage/route/profile/generation, изменённые inputs, подпись, expiry или signer отклоняются. Existing authorization immutable: renewal/reset отсутствуют; orphan state запрещает замену потерянной authorization.

`inspect` сверяет exact deterministic geo/date, cropcalc и score с текущими штатными функциями. Для этого Call 1R координаты/weather неприменимы; геокодирование/запрос weather не выполняются. Перед выдачей capability derived файлы уже должны существовать и пройти сравнение bytes. Driver их не создаёт в production самовольно.

**Provenance reference — signed A-side binding нового job**, `remote_jobs/<new_job_id>/r08_ronly_binding.json`. Он связывает точный job checksum, authorization hash, immutable Call 1R provenance, A Reasoning input manifest, B sanitized manifest и route/profile. Prepared pointer содержит тот же sealed binding. Dispatch требует обе копии и проверяет соответствие durable job/request/mapping/RouteStore. Это расширяет существующую A-side authorization boundary без изменения B wire protocol; новый B-side enforcement этих полей не заявляется.

## Immutable creation и crash/replay semantics

Per-case bounded lock упорядочивает authorize/prepare/dispatch. Создание использует существующие AJobStore и RouteStore с явно закреплённым accepted route, без зависимости от текущего default route. Authorization задаёт стабильные request/time/TTL, а повторное prepare возвращает тот же durable job. Crash после route binding, job persistence, provenance binding или prepared pointer не создаёт другую identity. Неизвестное/повреждённое durable состояние не заменяется автоматически generic recovery.

До доступа к transport публикуется exclusive fsynced `dispatch-intent.json`. После его появления driver никогда не отправляет job повторно. Он также отказывает при SENT/RUNNING/AMBIGUOUS или другом состоянии вне CREATED, даже если latch отсутствует. Ошибка/неопределённость durability intent не допускает отправку. Crash после intent, но до send, может навсегда израсходовать permission при **нуле** фактических вызовов: это сознательная fail-closed потеря доступности ради отсутствия повторной inference.

Нет automatic retry, force/reset, authorization renewal или reconciliation API. Reconciliation и восстановление/rollback consumed state требуют отдельного решения; нельзя восстанавливать старый snapshot так, чтобы исчезли intent или advanced job state. Эти гарантии относятся к driver при сохранении durable state; прямое использование generic ServerAClient вне driver не выдаётся за enforcement новой capability.

## RED → GREEN

RED: новый suite остановился на отсутствии модуля `reasoning_only`; evidence `red.log`.

Первый implementation run отклонил неверную test fixture: default temperature `0.0` менял full route digest относительно принятого `null`. Исправлена fixture; production generation не менялась. Далее 23 базовых tests прошли.

Read-only audit на A выявил, что generic `validate_semantics` создаёт temporary case. Audit запретил запись **до её выполнения**. Verifier заменён на прямой штатный CHECK_EXTRACTION с exact expected media filenames; никаких проверок не отключено. После этого финальный verifier проверил реальные Call 1R signatures/output без записей и без экспорта ключей.

Финальная проверка: **35 RONLY tests GREEN** (`green-final-ronly.log`). **179 существующих regression tests GREEN** по routes, boundary/replay/correlation и owner workflow; последний совместный прогон до двух дополнительных RONLY negative tests — 212 passed (`green-final.log`), затем финальные 35 RONLY tests отдельно перепроверены после последних RONLY-only изменений.

| Требование | Evidence |
| --- | --- |
| Exact capability и immutable provenance chain | prepare/restart, signed binding assertions |
| Idempotent creation и concurrency | repeated prepare, concurrent prepare, route/job/binding/pointer crash tests |
| Driver не вызывает Extraction | constant Reasoning AST check; injected Extraction request rejected **до create_job**; Extraction job rejected до binding; signed pointer на Extraction отклонён **до transport** |
| Fail closed при drift/расширении полномочий | signed wrong stage/route/profile/generation, input/history/signature tamper, expiry, different signer, missing binding, orphan authorization |
| Никакой второй отправки | crash после intent, transport process death, timeout, returned AMBIGUOUS, success return, restart, concurrent dispatch |
| Durable uncertainty | intent write failure, intent published then durability error; advanced state без latch |

Существующие boundary regression tests проверяют подписанный roundtrip/result acceptance и B replay independently. RONLY outcome simulations используют fake transport/результаты; они не являются live end-to-end проверкой B dispatch или ответа модели.

## Offline acceptance

`build/r08-ronly/offline_acceptance.py` выполнил полный authorize → prepare → prepare/restart → fake send/timeout → три restart refusals на disposable synthetic case и test keys. New job stage=Reasoning, exact route/profile; synthetic A state=`unknown_ambiguous`, fake transport submissions=1, repeated submissions=0. Historical synthetic fixture осталась byte-identical. Эти synthetic authorization/job/signatures не имеют production authority. Mock Extraction при построении независимых test fixtures не является повтором Call 1R; driver Extraction не выполняет.

Настоящие данные проверены отдельно, без production authorization:

- `real-provenance-final.json`: final candidate verifier на A подтвердил реальный job `job_c2dae713d585cb8e80068fb33b443cc3`, подписи и accepted output; keys остались в памяти A.
- На локальной копии фактического Call 1R Extraction финальный deterministic component прошёл; A/B manifests совпали с принятым R08-REUSE.
- A manifest: `sha256:4c9bfbd9b1098c0901dab951116bc1bf8deb9a34fdaa443ca53b8705b7407de5`.
- B manifest: `sha256:8f0685cb6571ffe50858fa887e286aa2662b89ea85ef309383e9968ac80dd027`.
- `prepare_execution` на материализованных real inputs совпал со **всем** accepted native profile object и точным digest `087117…37e0`; provider.calls=0, SDK client=None, network attempts=0.

Это составное offline доказательство: реальная historical authenticity + реальные deterministic inputs/profile + полный state-machine flow с synthetic authority. Реальная authorization/job не выпускалась даже ради acceptance.

На live case всё ещё отсутствуют derived files, authorization и Reasoning output. Полный `inspect` на нём ожидаемо отказывает на отсутствующем `geo.json`; подготовка/установка этих файлов и упаковка нового A driver — будущие отдельно разрешаемые действия. Offline PASS не означает готовность немедленно выполнить live Reasoning.

## Production invariants и STOP

Before/after A/B snapshots равны по всем проверенным полям: файлы Call 1R, A config/manifest, route definitions/default/bindings/audit, B jobs/attempts/telemetry/nonces/tombstones, unit/socket/catalog/runtime.env/guard, shared current и service state.

- A routes/active/bindings/audit: **5/1/3/6**, без изменений.
- B jobs/attempts/telemetry: **3/3/4**, без изменений; nonces/tombstones **0/0**.
- Shared/customer current: **`7c1ef632eeb71e9687d02531d01b08d5fa0ffd2f`**.
- R08 service inactive / socket active; readiness/start/stop/restart не выполнялись.
- Guard SHA-256: `25c3f996b632f0153b941755b27dde9065f41078b205a986296467dfb11f6fa2`, неизменён.
- `r08-route-1`, historical bindings, Call 1R telemetry и legacy profiles/8444 не менялись.

Live totals 1/0/0 следуют из принятого baseline, zero live requests и неизменных durable records; provider account API не использовался для reconciliation.

**STOP после offline PASS.** Не выдавать production authorization; не создавать production job/binding; не снимать guard; не выполнять live Reasoning; не начинать R09. Следующий этап требует отдельного разрешения и должен учитывать source packaging, derived inputs и conservative consumed-state recovery boundary.

Evidence: `build/r08-ronly/` — design/RED/GREEN logs, final verifier source/output, `offline-acceptance.json`, synthetic scratch artifacts, `state-comparison.json`, `acceptance-summary.json`, `evidence-sha256.json`.
