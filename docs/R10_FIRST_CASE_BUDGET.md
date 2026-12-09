# R10 — first-case budget admission

Реализовано локально поверх `853e73b9fc04f2bb76afe243edb00e80f8d93829`.
**STOP перед production deployment.** Production services/configuration, owner workflow,
реальные cases и credentials в этой задаче не изменялись. Платных API-вызовов не было.

## Область изменения

| Файл | Назначение |
|---|---|
| `server_boundary/first_case_budget.py`, `server_boundary/r10_pricing_policy.json` | Ограниченная грамматика payload, расчёт денег, защищённая модель/цена, durable ledger, SDK dispatch gate, offline init/status |
| `server_boundary/server_a.py` | Один непрозрачный correlation_id для двух этапов разрешённого case |
| `owner_test_e2e.py` | Проверка case и совпадающего budget readiness B |
| `owner_workflow.py` | При включённом R10 eligible только явно разрешённый case |
| `server_boundary/server_b.py` | Подключение gate к подготовленному provider; окончательное принятие debit после durable результата B |
| `server_boundary/b_service.py` | Обязательный ledger для routed Anthropic 8444; budget readiness |
| `tests/test_r10_first_case_budget.py` | Offline unit, subprocess concurrency и реальная A/B serialization с fake SDK |
| `tests/native_sdk/r10_contract.py` | Установленный Anthropic SDK с HTTP MockTransport и запретом внешней сети |
| `tests/native_sdk/snapshots/openai-*.json` | Обновлённые снимки уже существующей схемы OpenAI; модель и HTTP payload вне схемы не менялись |

Provider adapter, модель, effort, token limits, timeout, route catalog/store, wire schemas,
R08 и service 8443 не меняются. Gate использует существующее подписанное поле
`correlation_id`; raw case ID не добавляется в job на B. Целевой case защищён на A даже при отсутствии R10 env. Routed Anthropic 8444
не запускается без persistent ledger; B отклоняет protected correlation без gate.
Остальные профили (включая 8443 и R08) сохраняют прежнее поведение.

## Поток допуска

1. На A `AGROPIPE_R10_CASE_ID` задаёт единственный eligible case.
   `2026-10-16_tuymazy_wheat_001` дополнительно защищён в коде: потеря env не снимает gate. Его correlation_id стабилен
   даже при новом job/revision того же case. A требует matching budget readiness B.
2. На B `AGROPIPE_R10_BUDGET_DB` указывает на заранее созданную отдельную SQLite-базу.
   Отсутствующий/повреждённый ledger не создаётся автоматически. Неизвестная версия,
   истёкший срок pricing policy, изменение расчётных констант — STOP.
3. Gate оборачивает `.messages.create(**payload)` у подготовленного provider.
   Проверяется именно payload, который передаётся SDK, без повторной реконструкции на A.
   Shared SDK holder отделяется у копии provider; descriptor/profile digest не меняется.
4. Разрешены только `claude-opus-5`, adaptive thinking, low/high по этапам,
   16000/48000 max_tokens, один user message, text и JPEG base64 (1–5 изображений
   на extraction, ни одного на reasoning). Новые billable параметры отклоняются.
5. SQLite `BEGIN IMMEDIATE` + уникальная stage/job запись фиксируют резерв **до**
   сетевого вызова. Используется `synchronous=FULL`; commit завершён до передачи SDK.
6. Полученные input/output/cache counters сохраняются как usage evidence. Неизвестные
   значения остаются NULL, не превращаются в ноль. Cache activity, неполный usage,
   неожиданный model/stop_reason, превышение admission — STOP.
7. После локальной validation/privacy проверки и durable результата B debit получает
   статус succeeded. Только тогда reasoning может получить свой резерв.
8. При restart используются те же строки ledger. Повторная доставка известного job
   обслуживается существующим B cache; новый job для уже зарезервированного stage
   не получает право на SDK dispatch. Автоматического release/reset/retry нет.

Резерв остаётся при timeout, crash, неизвестном результате и ошибке сохранения.
Поздний usage может дополнить evidence, но не снимает STOP. Падение между записью
результата jobs DB и завершением budget ledger блокирует продолжение: две базы
не объединены транзакцией, безопасность обеспечивается отказом, а не повтором.

## Input admission и денежная гарантия — разные проверки

Локальный консервативный admission:

`U = UTF8_bytes(JSON без image base64) + 4784 × images + 32768`

Все prompts и текстовые блоки учитываются. Требуется `U ≤ 200000` на каждый этап.
JSON framing включён; резерв 32768 покрывает неявное форматирование. Верхний предел
4784 visual tokens взят из [документации vision](https://platform.claude.com/docs/en/build-with-claude/vision).
UTF-8 byte bound и framing reserve — консервативная локальная политика, **не
официальный точный tokenizer**. Anthropic прямо описывает
[count_tokens как оценку](https://platform.claude.com/docs/en/build-with-claude/token-counting);
поэтому он не используется как доказательство hard cap. Служебный overhead не имеет
публичной строгой границы: перед запуском нельзя объявлять фактические input tokens
доказанно ≤200000 только по этой формуле. Если фактический usage выше U, дальнейший
workflow блокируется. Денежная защита ниже не зависит от точности этой оценки.

[Тариф Opus 5](https://platform.claude.com/docs/en/models/opus-5/overview): input $5/MTok,
output $25/MTok. [Long context pricing](https://platform.claude.com/docs/en/about-claude/pricing)
для этой модели не повышает ставку. Вызовы ограничены текущей standard global конфигурацией,
без cache writes, fast mode, tools, data residency surcharge и Batch.
Thinking входит в max_tokens и оплачиваемый output, повторно не прибавляется.

Все суммы хранятся целыми micro-USD: `C(I,O) = 5I + 25O`, без float/округления вниз.

| Этап | Admission input | Output cap | Обычный admission максимум | Дополнительный денежный резерв при полном input ceiling модели 1M |
|---|---:|---:|---:|---:|
| Extraction | 200000 | 16000 | $1.40 | $5.40 |
| Reasoning | 200000 | 48000 | $2.20 | $6.20 |

До extraction проверяется одновременно:

- Полный риск первого вызова `C(1000000,16000) ≤ case_budget`.
- Его локальный admission плюс полный риск второго:
  `C(U_extraction,16000) + C(1000000,48000) ≤ case_budget`.

После extraction требуется полный достоверный usage в пределах U/output cap и
успешно принятый результат. Затем перед reasoning проверяется:

`actual_extraction + C(1000000,48000) ≤ case_budget`.

Таким образом, даже при ошибке локальной оценки:

- Если extraction превысил admission/usage неизвестен, второго вызова нет;
  один вызов ограничен $5.40 по опубликованному model input ceiling/output cap.
- Если второй вызов разрешён, подтверждённый первый расход ≤$1.40;
  второй имеет полный риск $6.20. Вместе ≤**$7.60**, ниже разрешённых $10.
- Если оба этапа укладываются в admission, их token charges ≤**$3.60**.

Это per-case программный допуск, а не Anthropic organization/workspace Spend limit.
Гарантия относится к двум standard API token charges при соблюдении провайдером
подтверждённых max input=1M, output ceilings, тарифа и достоверности usage. Она не
ограничивает другие потребители workspace, налоги/курсовые сборы, ручные вызовы в
обход gate, изменение цены/контракта провайдером или восстановление старой копии ledger.
Перед deployment требуется повторно подтвердить бесплатным Models API и официальным
тарифом эти предпосылки и задать короткий срок `valid_until`.

## Тесты

Проверены: два успешных этапа; input >200000; непокрываемые два этапа; недостаточный
остаток; неизвестный/некорректный usage; timeout/ambiguous; restart; повтор case с другим
job ID; гонка двух ОС-процессов; отсутствие/повреждение DB; невозможность обнулить
существующую DB через init; расчётная ошибка; поздний ответ; B validation/commit gate;
реальная подписанная A/B доставка и cache replay; неизменность route/profile;
неполная A/B конфигурация; полные 1M input overruns и сохранение денежного предела.

Команды:

```sh
.venv/bin/python -m pytest -q tests/test_r10_first_case_budget.py tests/test_r06_routes.py tests/test_owner_workflow.py tests/test_owner_test_e2e.py tests/test_anthropic_provider.py tests/test_anthropic_server_b_profile.py tests/test_server_boundary.py tests/test_m2_execution_evidence.py --junitxml=build/test-results/r10-regression.xml
PYTHONPATH=tests/native_sdk:tests:. R07_NETWORK_EVIDENCE=build/test-results/r10-native-network.json build/r07/venv/bin/python -B -m pytest -q tests/native_sdk/r10_contract.py --junitxml=build/test-results/r10-native-sdk.xml
```

R10-focused выборка: **39 passed**. Полный native SDK suite: **59 passed**,
включая 3 R10 tests; HTTP MockTransport, публичные endpoints/DNS/socket
запрещены. Зависимости не обновлялись. Полный основной suite выполняется
отдельно перед release и фиксируется в deployment manifest.

## Минимальный deployment — план, НЕ выполнен

1. Review/commit R10 в новый immutable release; не обозначать изменённый код старым SHA.
   Владелец разрешил подготовку compatibility metadata; существующий
   route хранит точный V5 SHA. Новый release нельзя применить с прежним release binding
   без нарушения проверки. Подготовить и согласовать обновление только release-bound
   metadata/digests при неизменных provider/model/effort/endpoints/generation. Activation по-прежнему STOP. Dirty overlay
   под старым SHA и отключение compatibility checks не допускаются.
2. Оставить owner workflow paused. Проверить jobs/attempts, SQLite, A/B SHA, workspace,
   тариф/model input ceiling и backups. Создать новые backups конфигураций и DB,
   не перезаписывая старые. Подготовить rollback-манифест до изменений.
3. Разместить новый release для Anthropic 8444 отдельно от используемого production
   8443 checkout/ExecStart. Не переключать общий B current symlink так, чтобы следующий
   restart 8443 подхватил R10. R08 и его службы/конфигурации не трогать.
4. От имени service user в защищённом persistent data directory создать новый ledger
   через `python -m server_boundary.first_case_budget init --database ABSOLUTE_PATH
   --case-id 2026-10-16_tuymazy_wheat_001 --valid-until YYYY-MM-DD`.
   Команда офлайн; actual date выбрать после проверки цен. Ledger НЕ хранить в /run
   или temporary_root. Init существующего файла запрещён.
5. B: добавить только `AGROPIPE_R10_BUDGET_DB=ABSOLUTE_PATH` в env Anthropic 8444;
   A: `AGROPIPE_R10_CASE_ID=2026-10-16_tuymazy_wheat_001` в effective env owner workflow.
   Сохранить владельцев/права. Restart только необходимого 8444 service и bot A для
   загрузки нового кода/env; pause override остаётся. Не изменять credentials/модель/effort.
6. Проверить check-config, actual process env, matched budget readiness, SQLite integrity,
   бесплатный Models API, отсутствие jobs/attempts и неизменность 8443/R08. Никаких
   Messages calls для deployment smoke. Подтвердить отсутствие ранее принятых jobs
   этого case до выдачи нового allowance.
7. После успешного допуска — отдельная операционная фаза уже разрешённого real E2E:
   только настоящий MAX intake с пятью фотографиями, один case, dashboard review до
   доставки. После завершения вновь pause с сохранением уже выполняющейся доставки.

Rollback: до первого dispatch можно вернуть только конфигурации/код текущей попытки,
оставив owner paused. **После любого dispatch ledger, B jobs DB и A job state не
откатывать к старым копиям и не удалять.** При неясном результате — STOP и сверка,
никакой автоматической очистки резерва или повторного вызова. Code rollback не даёт
права запускать этот case через старый workflow без gate.

## R10 release review

При review закрыт обход через отсутствие opt-in env: protected case получает
стабильную budget correlation непосредственно в ServerAClient, требует budget
readiness, а B отказывает ему без ledger до durable регистрации job. Routed
Anthropic 8444 отказывает в startup при отсутствующем ledger setting.

Дополнены проверки всех состояний reasoning после restart и настоящий SDK
ReadTimeout с единственным MockTransport HTTP attempt. Финансовые резервы
не освобождаются при ошибке, timeout, crash или конфликте contenders.
Отдельные SQLite транзакции jobs/ledger могут дать безопасный STOP и требуют
ручной сверки; автоматическое продолжение/очистка резерва запрещены.

Граница гарантии: доверенная конфигурация и файловая система, сохранённый ledger,
подтверждённый тариф/контракт провайдера. Администратор может обойти любой
программный gate удалением состояния или запуском старого кода; recovery
процедура прямо запрещает такие действия. Этот review не выдаёт разрешения
на production activation или платный E2E. Итог полного regression и точный SHA
фиксируются в отдельном post-commit deployment manifest.
