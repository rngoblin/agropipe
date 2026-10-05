# OPENAI MIGRATION AUDIT

Дата: 2026-10-06, Asia/Yekaterinburg. Объект: `/Users/Ouroboros/AUTOMATIZATION`.
Baseline: `6a340b9d58d1fce2171e45ae5648c51119e2ddee`. До аудита рабочее дерево Git было чистым.

## 1. RESULT

**READY_WITH_BLOCKERS**

**PROVIDER NEUTRALITY VERDICT: PARTIAL.**

Миграцию не нужно начинать с написания OpenAIProvider: он уже существует и использует Responses API, изображения и strict Structured Outputs. Основная архитектура пригодна для ограниченных исправлений. Полный rewrite не обоснован.

Открыто **10 обязательных пунктов: 2 P0 и 8 P1**. P0 — дефекты сохранения входных свидетельств; P1 — обязательные условия доказанного production switch, включая тестирование и качество. Это число пунктов аудита, а не число обнаруженных аварий на production. Из них часть — доказанные дефекты кода, часть — отсутствующие доказательства приёмки. Общий объём: **L**. Доступ к уже работающему OpenAI API и возможность переключить весь конвейер безопасно — разные уровни готовности.

Миграция, deployment, изменение production-конфигурации, отправка сообщений и платные LLM-вызовы в этом аудите не выполнялись. Создан этот отчёт; воспроизводящие скрипты и журналы находятся в [build/openai-migration-audit](/Users/Ouroboros/AUTOMATIZATION/build/openai-migration-audit).

## 2. EXECUTIVE SUMMARY

1. Реальный LLM-контур — два прохода: EXTRACTION с изображениями и REASONING без изображений. SCORE, CROPCALC, сборка и PDF выполняются кодом. SDK-объекты не выходят из адаптеров; A↔B несёт версионированные прикладные контракты.
2. OpenAIProvider уже вызывает `client.responses.create`, передаёт `text.format.json_schema`, `strict=true`, `store=false`, отключает SDK retries и обрезание входа. AnthropicProvider использует Messages API, adaptive thinking и текстовый JSON без provider-enforced schema. Нельзя переносить последнее ограничение на OpenAI.
3. Переключения одной переменной сейчас нет. B связывает `openai` с `owner-test-openai`, отдельным портом, ключами и хранилищем. A проверяет конкретные provider/model/effort/store и release. Это утечка настроек провайдера в управляющий контур A, хотя бизнес-расчёты остаются независимыми.
4. **Подтверждена тихая потеря голосового входа.** В автоматическом пути нет вызова transcription; EXTRACTION включает только готовый `voice.txt`. Дополнительный `voice_2.txt` игнорируется. Добавление необработанного аудио не меняет LLM case revision.
5. **Подтверждён пробел media validation.** Копия существующей строки `frames` и удаление `ruler.jpg` или `frame.jpg` из ответа проходят structural и semantic checks на корректном эталоне. Проверка наличия имени не равна проверке полного взаимно-однозначного соответствия manifest.
6. Временный каталог B содержит raw output и provenance перестановки гипотез, но удаляется до возврата. На A передаются нормализованный результат и сокращённая provenance. Полного долговечного аудита нормализации и эффективных настроек вызова нет.
7. Canonical usage семантически неодинаков: адаптер Anthropic сохраняет noncached input, а общий cost calculator вычитает cache как из OpenAI total input. Cache creation и OpenAI reasoning token details теряются. Такое A/B сравнение стоимости недостоверно.
8. Проверены **1433 теста**: 1419 прошли в sandbox; 14 локальных socket/mTLS-тестов первоначально упали с `Operation not permitted`, затем все 14 прошли вне sandbox. Ноль остающихся тестовых отказов по совокупности двух запусков. Это не live OpenAI E2E и не доказательство агрономического превосходства.

### Границы доказательств

Проиндексированы 537 tracked-файлов, обязательные поисковые термины найдены в 66 файлах. Прослежены активные LLM, ingress, boundary, workflow, validation, image, render/delivery, deployment и eval пути; вспомогательные и исторические файлы проверялись поиском и по ссылкам. Не заявляется построчное доказательство корректности каждого файла репозитория.

Локальный код, текущие fixtures и результаты выполненных проверок — первичные доказательства. Старые отчёты — история, не свидетельство состояния серверов сейчас. SSH, runtime-конфиги и секреты A/B, текущие лимиты аккаунта и доступность модели в конкретном API-проекте не проверялись. Поэтому ниже «текущий путь» означает исполняемый путь данного checkout и его defaults, а не утверждение о фактически запущенных процессах на удалённых узлах.

## 3. CURRENT ARCHITECTURE

| Этап / entry point | Вход → выход; зависимости | Side effects / persistence / logging | Ошибка, retry, timeout | Проверки |
|---|---|---|---|---|
| MAX webhook: [bot.py:1375](/Users/Ouroboros/AUTOMATIZATION/bot.py:1375), [webhook_ingress.py:175](/Users/Ouroboros/AUTOMATIZATION/webhook_ingress.py:175), `IngressStore.accept` | JSON event + secret → normalized event/event key; FastAPI, SQLite | Durable ingress до ACK; attachment/effect journals; защищённая SQLite | Bad auth/payload отвергаются; повтор события дедуплицируется; worker/recovery отделены от HTTP | `test_webhook_ingress`, `test_intake_state`, `test_fresh_intake` |
| Загрузка/приём: [bot.py:354](/Users/Ouroboros/AUTOMATIZATION/bot.py:354), [intake.py:623](/Users/Ouroboros/AUTOMATIZATION/intake.py:623) `save_photo`, `_collect_photos`, `_collect_voice` | Вложения → draft, immutable originals, рабочие JPEG/MP3, EXIF/geo отдельно | SHA-256, media provenance, атомарная сборка `assembly.json` и intake; MAX httpx timeout 30 s | Повторы байт отслеживаются; повреждённое медиа блокирует сборку; commits восстанавливаются по durable state | `test_working_frames_are_jpeg`, `test_paper_sheet_intake`, `test_pre_p1_c_hardening` |
| Автоматический запуск: [owner_workflow.py:123](/Users/Ouroboros/AUTOMATIZATION/owner_workflow.py:123) `eligible_cases`, `process_case`, `run_owner_workflow_loop` | Новый committed owner case после activation cutoff → scoped owner-test processing | `owner_workflow.json`, authorization, timeline; poll 5 s; `asyncio.to_thread` | Ошибка → BLOCKED/PRIVACY_REVIEW_REQUIRED, не бесконечный rerun; CLIENT/historical cases исключены | `test_owner_workflow`, `test_owner_test_e2e` |
| Транскрипция: [transcribe.py:33](/Users/Ouroboros/AUTOMATIZATION/transcribe.py:33) | MP3/OGG → отдельные TXT; local faster-whisper medium/CPU | Атомарные TXT; в manual RUNBOOK есть отдельный шаг | **В autonomous workflow этап отсутствует**; нет гарантии, что весь voice стал входом extraction | Нет теста настоящего voice→transcript→autonomous extraction; R02 |
| Manifest: [llm_execution/stages.py:151](/Users/Ouroboros/AUTOMATIZATION/llm_execution/stages.py:151), `build_request` | intake + optional voice.txt + ordered photos либо extraction/score/cropcalc/refbook → `agro.llm.request/v1.0` | SHA входов/промпта, case revision, idempotency key; hydration сверяет свежесть | Missing/stale/symlink → fail до вызова; generation default timeout 120 s | `test_llm_execution`, `test_stage_generation_config` |
| A privacy/job: [server_boundary/server_a.py:186](/Users/Ouroboros/AUTOMATIZATION/server_boundary/server_a.py:186), [server_boundary/privacy.py:1291](/Users/Ouroboros/AUTOMATIZATION/server_boundary/privacy.py:1291) | Hydrated input → sanitized immutable bundle + clearance + `agro.remote_llm.job/v1.1` | A хранит originals, local↔canonical map, clearance, checksum, signed job | Privacy review останавливает; limits и canonical names проверяются; PII не разрешается исправлять догадкой | `test_server_boundary`, `test_privacy_redaction_stage`, `test_boundary_astra_fixes` |
| A↔B transport: [server_boundary/network_client.py:103](/Users/Ouroboros/AUTOMATIZATION/server_boundary/network_client.py:103), [server_boundary/network_server.py:201](/Users/Ouroboros/AUTOMATIZATION/server_boundary/network_server.py:201), [server_boundary/security.py:117](/Users/Ouroboros/AUTOMATIZATION/server_boundary/security.py:117) | JSON envelope, HMAC-SHA256, nonce/TTL → signed result | WireGuard/private route в deploy; mTLS; durable replay/jobs; correlation/checksums | Повтор одинаковых bytes не равен повтору inference; owner transport attempts=1, connect 3 s, response 930 s в примере | `test_server_boundary_network`, `test_boundary_replay_hardening` |
| B worker: [server_boundary/server_b.py:171](/Users/Ouroboros/AUTOMATIZATION/server_boundary/server_b.py:171), [server_boundary/b_service.py:844](/Users/Ouroboros/AUTOMATIZATION/server_boundary/b_service.py:844) | Verified/minimized job → temporary materialized case → executor → result | SQLite job acceptance/claim/result/tombstones; временные медиа удаляются; metadata journal | Startup RUNNING→AMBIGUOUS; provider deadline 900 s и outer 915 s в owner examples; один worker/no queue | `test_server_b_staging`, `test_boundary_astra_fixes`, physical-readiness/network tests |
| LLM: [llm_execution/providers.py:83](/Users/Ouroboros/AUTOMATIZATION/llm_execution/providers.py:83), [llm_execution/openai_provider.py:399](/Users/Ouroboros/AUTOMATIZATION/llm_execution/openai_provider.py:399), [llm_execution/anthropic_provider.py:389](/Users/Ouroboros/AUTOMATIZATION/llm_execution/anthropic_provider.py:389) | Canonical request + bytes → normalized `ProviderResponse` | SDK только B; usage/IDs/status; bounded calls; no tool execution | SDK retries=0; executor default one attempt; timeout/5xx ambiguous; refusal/truncation terminal | `test_openai_provider`, `test_anthropic_provider`, config/registry tests |
| Parse/validate: [llm_execution/executor.py:193](/Users/Ouroboros/AUTOMATIZATION/llm_execution/executor.py:193), [artifact_contracts.py:1113](/Users/Ouroboros/AUTOMATIZATION/artifact_contracts.py:1113), [llm_execution/stages.py:357](/Users/Ouroboros/AUTOMATIZATION/llm_execution/stages.py:357) | text→JSON→strict field types→order normalization→semantic checks→accepted artifact | raw parsed, normalized output, normalization evidence; B temporary storage | Invalid JSON/schema/semantics terminal; fresh-input recheck перед atomic publish; нет LLM repair | `test_artifact_contracts`, `test_code_fence_stripping`, semantic/R2–R8 regression tests |
| A accept/domain: [server_boundary/server_a.py:757](/Users/Ouroboros/AUTOMATIZATION/server_boundary/server_a.py:757), [owner_test_e2e.py:1200](/Users/Ouroboros/AUTOMATIZATION/owner_test_e2e.py:1200) | Signed result → canonical→local image names → privacy/schema/semantic checks; geo/weather→CROPCALC→SCORE→REASONING | Immutable accepted output/binding; request correlation; timeline; deterministic JSON | Wrong job/checksum/manifest rejects; внешняя погода отдельно; `_run_command` не имеет общего subprocess timeout | boundary tests, `test_date_resolution`, `test_crop_domain`, `test_build_case_cas` |
| Report/delivery: [build_case.py:577](/Users/Ouroboros/AUTOMATIZATION/build_case.py:577), [template/render.py:772](/Users/Ouroboros/AUTOMATIZATION/template/render.py:772), [intake.py:2433](/Users/Ouroboros/AUTOMATIZATION/intake.py:2433), [case_state.py](/Users/Ouroboros/AUTOMATIZATION/case_state.py) | validated reasoning + A identity → case schema → HTML/PDF publication → exact approval→spool→MAX | Manifest/CAS; неизменяемые approved bytes, SENDING/SENT/STUCK; dashboard audit | Поллинг 45 s; безопасные delivery retry до 5, backoff 180 s; unknown send не повторять; render timeout сверху отсутствует | render/regression, `test_pre_p1_a_hardening`, `test_test_owner_delivery`, dashboard tests |

Семантическая валидация повторяется на A после проверки подлинности ответа и восстановления локальных имён. Это полезная defence-in-depth, а не лишний LLM-вызов.

## 4. CURRENT EXECUTION PATH

```text
MAX owner → bot durable webhook → attachment worker → intake assembly
 → owner_workflow (enabled=true в checked-in bot_config)
 → TEST_OWNER binding / privacy redaction / clearance / authorization
 → EXTRACTION request + canonical JPEG manifest
 → A signed job → HTTPS/mTLS → B durable claim
 → LLMExecutor → выбранный B provider:
      default-mock | owner-test-openai | owner-test-anthropic
 → JSON parse → structure → normalization → semantics → result privacy
 → signed durable result → A correlation + validation + image-name binding
 → geo / weather при применимости → CROPCALC → SCORE
 → REASONING A→B (extraction + score + cropcalc + optional refbook; без фото)
 → validators → A build_case → render_publication
 → APPROVAL_REQUIRED → dashboard exact approval
 → immutable delivery → MAX owner
```

**Важные развилки:**

- Обычный default B — Mock на 8443. OpenAI sample — 8444; Anthropic имеет свой isolated test profile. `LLM_PROVIDER` код не читает; реальное имя — `AGROPIPE_B_PROVIDER`.
- Новые owner cases автоматически анализируются только при доступных route config, trusted dashboard operator, release/keys/TLS и выполненной activation policy. Наличие `enabled: true` само по себе не доказывает работающий deployment.
- CLIENT/non-owner cases не входят в автоматический selector. Manual RUNBOOK продолжает существовать.
- До EXTRACTION нет автоматической расшифровки voice. См. R02.
- Финальная ручная проверка PDF — действующая продуктовая политика. Требование задания «без ручного вмешательства» буквально не выполняется до доставки. Не следует удалять approval как побочный эффект миграции: отдельно определить, означает ли smoke автоматизацию анализа до APPROVAL_REQUIRED или также разрешённую продуктом автоматическую доставку.
- Screening и переводы имеют prompts/checkers, но не зарегистрированы как стадии этого executor. Merger и отдельного LLM final-report/repair этапа в активном пути нет.

Исторические документы расходятся: [CLAUDE.md:21](/Users/Ouroboros/AUTOMATIZATION/CLAUDE.md:21) говорит, что B ещё не развёрнут, тогда как [docs/openai_adapter/P1_2B_OWNER_E2E_DECISION_REPORT.md:1](/Users/Ouroboros/AUTOMATIZATION/docs/openai_adapter/P1_2B_OWNER_E2E_DECISION_REPORT.md:1) описывает физическую попытку на конкретном старом release. Последняя остановилась на privacy preparation до LLM. [docs/openai_adapter/P1_2B_R8_DECISION_REPORT.md:1](/Users/Ouroboros/AUTOMATIZATION/docs/openai_adapter/P1_2B_R8_DECISION_REPORT.md:1) описывает replay старых OpenAI outputs, а не новый полный live run. Текущий production provider из этих документов определить нельзя.

## 5. ANTHROPIC DEPENDENCY MAP

Severity здесь описывает влияние зависимости, а не автоматически очередь удаления. `DEAD CODE` применяется только при доказанной недостижимости; действующий fallback так не помечен.

| Location | Dependency | Type | Severity | OpenAI impact | Required action |
|---|---|---|---|---|---|
| [llm_execution/anthropic_provider.py:276](/Users/Ouroboros/AUTOMATIZATION/llm_execution/anthropic_provider.py:276) | Lazy Anthropic SDK, `messages.create` | SDK/adapter | LOW | Изолировано от domain и OpenAI | Сохранить для rollback |
| Тот же адаптер, [llm_execution/anthropic_provider.py:398](/Users/Ouroboros/AUTOMATIZATION/llm_execution/anthropic_provider.py:398) | `max_tokens`, `thinking: adaptive`, `output_config.effort` | Request semantics | MEDIUM | Не копировать в Responses payload | Отдельная capability/config validation |
| [llm_execution/anthropic_provider.py:231](/Users/Ouroboros/AUTOMATIZATION/llm_execution/anthropic_provider.py:231), [llm_execution/anthropic_provider.py:582](/Users/Ouroboros/AUTOMATIZATION/llm_execution/anthropic_provider.py:582) | Text/thinking blocks, stop_reason/end_turn/max_tokens | Parser/status | MEDIUM | Responses имеет другую envelope/status структуру | Оставить внутри адаптера; общие поведенческие тесты |
| [llm_execution/anthropic_provider.py:180](/Users/Ouroboros/AUTOMATIZATION/llm_execution/anthropic_provider.py:180), [evals/evaluator.py:237](/Users/Ouroboros/AUTOMATIZATION/evals/evaluator.py:237) | noncached input, cache_read; cache_creation теряется | Usage/cost | HIGH | Общий cost неверен для A/B | R05 |
| [server_boundary/b_service.py:281](/Users/Ouroboros/AUTOMATIZATION/server_boundary/b_service.py:281), [server_boundary/b_service.py:530](/Users/Ouroboros/AUTOMATIZATION/server_boundary/b_service.py:530) | Config loader, provider registry, SDK pin, profile | Factory/deploy | HIGH | Provider switch связан с execution profile | R03/R06 |
| [requirements-server-b-anthropic.txt:3](/Users/Ouroboros/AUTOMATIZATION/requirements-server-b-anthropic.txt:3) | `anthropic==1.6.0` | Dependency profile | LOW | Base/A/OpenAI requirements от него независимы | Сохранить отдельный rollback env |
| [deploy/server-b/anthropic-test.env.example:45](/Users/Ouroboros/AUTOMATIZATION/deploy/server-b/anthropic-test.env.example:45) | model ID, stage token/effort limits | Config | MEDIUM | Значения нельзя механически считать эквивалентными OpenAI | Сверить профили, измерить отдельно |
| [deploy/server-b/agropipe-server-b-anthropic-test.service](/Users/Ouroboros/AUTOMATIZATION/deploy/server-b/agropipe-server-b-anthropic-test.service), [deploy/server-b/agropipe-server-b-anthropic-test.socket](/Users/Ouroboros/AUTOMATIZATION/deploy/server-b/agropipe-server-b-anthropic-test.socket) | Credential-bearing process, port, isolated DB/temp | Deployment | MEDIUM | Rollback требует полного профиля | R06/R08 |
| [deploy/server-b/install_anthropic_test_profile.sh](/Users/Ouroboros/AUTOMATIZATION/deploy/server-b/install_anthropic_test_profile.sh), [deploy/server-b/provision_anthropic_eval_key.sh](/Users/Ouroboros/AUTOMATIZATION/deploy/server-b/provision_anthropic_eval_key.sh) | SDK install / secret provisioning | Operations | LOW | Действующий fallback, не мусор | Не удалять до завершения rollback rehearsal |
| [deploy/server-a/provider-hosts.conf:7](/Users/Ouroboros/AUTOMATIZATION/deploy/server-a/provider-hosts.conf:7) | deny-egress `api.anthropic.com` | Security policy | LOW | Наличие имени — защита от прямого вызова с A | Сохранить вместе с OpenAI deny rule |
| [owner_test_e2e.py:84](/Users/Ouroboros/AUTOMATIZATION/owner_test_e2e.py:84), [deploy/server-a/owner-test.env.example](/Users/Ouroboros/AUTOMATIZATION/deploy/server-a/owner-test.env.example) | expected provider/model/effort/store; provider-oriented schemas/messages | A control-plane coupling | HIGH | A не полностью provider-blind; одна B переменная недостаточна | R06; не отменять exact binding |
| [tests/test_anthropic_provider.py](/Users/Ouroboros/AUTOMATIZATION/tests/test_anthropic_provider.py), [tests/test_anthropic_provider_config.py](/Users/Ouroboros/AUTOMATIZATION/tests/test_anthropic_provider_config.py), [tests/test_anthropic_server_b_profile.py](/Users/Ouroboros/AUTOMATIZATION/tests/test_anthropic_server_b_profile.py) | SDK fakes, stop_reason/thinking/refusal fixtures | Tests | LOW | Нужны для безопасного fallback | Общие assertions параметризовать, wire tests оставить отдельными |
| [tests/test_stage_generation_config.py:1](/Users/Ouroboros/AUTOMATIZATION/tests/test_stage_generation_config.py:1), [deploy/server-a/owner-test.env.example:35](/Users/Ouroboros/AUTOMATIZATION/deploy/server-a/owner-test.env.example:35) | Token/time budget из Anthropic замеров | Historical tuning | MEDIUM | Токен/сек и потолки не доказаны для OpenAI | R03/R09 |
| [llm_execution/normalization.py:23](/Users/Ouroboros/AUTOMATIZATION/llm_execution/normalization.py:23) | Markdown fence workaround после текстового JSON | Compatibility | LOW | OpenAI strict output обычно не нуждается, но fallback нуждается | Не удалять; добавить долговечный след R04 |
| [TASK_anthropic_adapter.md](/Users/Ouroboros/AUTOMATIZATION/TASK_anthropic_adapter.md), [TASK_first_owner_test_run.md](/Users/Ouroboros/AUTOMATIZATION/TASK_first_owner_test_run.md), [TAILS.md](/Users/Ouroboros/AUTOMATIZATION/TAILS.md), [AUDIT.md](/Users/Ouroboros/AUTOMATIZATION/AUDIT.md) | История решений и ограничения Claude | Documentation | MEDIUM | Историческое решение «без strict schema» можно ошибочно перенести | R10; history сохранить |
| [RUNBOOK.md](/Users/Ouroboros/AUTOMATIZATION/RUNBOOK.md), [docs/archive/project-audit/2026-09-06/04_LLM_AUDIT.md](/Users/Ouroboros/AUTOMATIZATION/docs/archive/project-audit/2026-09-06/04_LLM_AUDIT.md) | Manual model workflow | Operations/history | MEDIUM | Не равен current automatic runtime | Пометить границы manual/current |
| [.gitignore](/Users/Ouroboros/AUTOMATIZATION/.gitignore) | `.venv-anthropic/` | Tooling/privacy | LOW | Защищает от коммита окружения | Сохранить |
| [evals/contracts.py](/Users/Ouroboros/AUTOMATIZATION/evals/contracts.py), [evals/compare.py](/Users/Ouroboros/AUTOMATIZATION/evals/compare.py), [fixtures/eval/suite.json](/Users/Ouroboros/AUTOMATIZATION/fixtures/eval/suite.json) | Формально generic provider labels/pricing | Evaluation semantics | HIGH | Generic labels не гарантируют корректное сравнение | R05/R09 |

Обязательный поиск, число файлов (регистрозависимые подстроки; повторные строки внутри файла не суммируются):

| Термин | Файлов | Термин | Файлов |
|---|---:|---|---:|
| anthropic | 34 | claude | 11 |
| Claude | 12 | ANTHROPIC | 15 |
| messages.create | 1 | tool_use | 2 |
| tool_result | 1 | content_block | 0 |
| thinking | 5 | extended_thinking | 0 |
| max_tokens | 8 | stop_reason | 6 |
| stop_sequence | 1 | input_tokens | 20 |
| output_tokens | 29 | cache_creation | 1 |
| cache_read | 2 | | |

`tool_use/tool_result` встречаются в архивном документе и негативном тесте; активного tool loop нет. `input_tokens/output_tokens` сами по себе не являются зависимостью от Anthropic. Полная карта file:line без текстов/секретов: [build/openai-migration-audit/inventory.json](/Users/Ouroboros/AUTOMATIZATION/build/openai-migration-audit/inventory.json). Docker/compose manifests в tracked tree отсутствуют; deployment — shell + systemd, CI — GitHub Actions.

## 6. PROVIDER NEUTRALITY VERDICT

**PARTIAL**

| Аспект | Вердикт | Обоснование |
|---|---|---|
| Interface / SDK isolation | PASS | `LLMProvider.execute(LLMRequest, ProviderInputs) → ProviderResponse`; SDK imports lazy, response object нормализуется внутри адаптера |
| Domain validators/calculations | PASS | Pydantic и CHECK не читают Messages/Responses content blocks; SCORE/CROPCALC deterministic |
| A↔B job payload | PASS с оговоркой | Нет model/provider-specific tool syntax, исходной identity и SDK exceptions; есть stage/prompt/hash/media/limits |
| A управляющий слой | PARTIAL | `RouteConfig` и readiness содержат provider/model/effort/store; авторизация/ошибки исторически названы OpenAI |
| Generation semantics | PARTIAL | В canonical generation есть `json_object` и temperature, фактически OpenAI использует strict schema и B temperature; reasoning effort отсутствует в canonical snapshot |
| Usage / pricing | FAIL | Одно имя input_tokens обозначает разные величины; cost calculator предполагает одну семантику; R05 |
| Errors/retry | PARTIAL | Disposition отделён от status; нет единого failure-layer enum и retry hints; SDK class-name/HTTP эвристики |
| Media | PARTIAL | bytes/manifest нейтральны; имена и whitelist повторяются в адаптерах, manifest coverage не полон |
| Auditability | PARTIAL | prompt/input/usage сохраняются, но effective config и normalization trail теряются на B boundary |
| Tools / hidden reasoning | PASS в текущем scope | Tools отсутствуют; Claude thinking игнорируется, OpenAI reasoning items не парсятся как ответ |

Признаков, что domain построен как переименованный Anthropic Messages API, нет. Проблемы нейтральности сконцентрированы в конфигурации, учёте, provenance и полноте входов.

## 7. OPENAI READINESS

### Актуальная официальная документация

Проверена 2026-10-06; ссылки относятся к API, а не интерфейсу ChatGPT/Codex. Модель `gpt-5.6-sol` взята из текущего deployment example, не выбрана заново. Утверждение о превосходстве её агрономического качества не делается.

| Требование | Официальная семантика / состояние проекта | Решение |
|---|---|---|
| API path | Responses — текст/изображения; текущий вызов уже соответствует этому пути. [Responses API](https://developers.openai.com/api/reference/python/resources/responses/methods/create) | Сохранить foreground stateless `/v1/responses` |
| Structured Outputs | `text.format` с JSON Schema; поля required, nullable через null, objects закрыты; refusal/incomplete обрабатываются отдельно. [Structured Outputs](https://developers.openai.com/api/docs/guides/structured-outputs?api-mode=responses) | Адаптер уже конвертирует Pydantic; сохранить downstream validation; R07 проверяет реальный SDK |
| Images | Допустимы data URL, URL и file ID; `detail` при пропуске = auto, возможности зависят от модели. [Images and vision](https://developers.openai.com/api/docs/guides/images-vision) | Оставить минимизированные JPEG data URLs; зафиксировать detail/preprocessing в профиле для benchmark |
| Reasoning / budget | `max_output_tokens` включает reasoning и прочие выходные токены; incomplete может прийти до видимого JSON. Usage содержит reasoning details. [Reasoning](https://developers.openai.com/api/docs/guides/reasoning) | Измерить бюджеты отдельно по стадиям; не брать Claude throughput как доказательство; R03/R05 |
| Model capabilities | Страница текущего примерного `gpt-5.6-sol` подтверждает Structured Outputs. [Model reference](https://developers.openai.com/api/docs/models/gpt-5.6-sol) | Проверить доступность/лимиты конкретного проекта в scoped smoke; model ID держать в B config |
| Errors | Connection, timeout, authentication, permission, request, rate-limit ошибки имеют разные причины. [Error codes](https://developers.openai.com/api/docs/guides/error-codes) | Тестировать настоящий pinned SDK; не объявлять каждый connection error доказанно неотправленным |
| Retry | Retry-After, ограниченный backoff/jitter, лимит попыток и общего времени; quota не повторять; не перемножать SDK/application retries. [Rate limits](https://developers.openai.com/api/docs/guides/rate-limits) | Сохранить conservative ambiguity policy; R11 перед включением автоматических повторов |
| Observability | Серверный `x-request-id` и клиентский `X-Client-Request-Id` различаются; последний полезен, когда ответ потерян. [API overview](https://developers.openai.com/api/reference/overview) | Не подменять request ID response ID; сохранять оба отдельно, R04 |
| Retention | `store=false` не является доказательством Zero Data Retention/отсутствия abuse-monitoring retention. [Data controls](https://developers.openai.com/api/docs/guides/your-data) | Исправить неточное описание sample config; подтвердить фактическую account policy перед production |

### Что уже реализовано

- Строгое разделение инструкций и пользовательских content blocks; labels возле каждого изображения; no SDK object leakage.
- `store=false`, `stream=false`, `truncation=disabled`; SDK `max_retries=0`; bounded local deadline и capacity.
- Отказы, неполный output, malformed response, 401/403/404/429/5xx различаются; usage по возможности сохраняется даже на ошибке.
- Модель ответа проверяется на точное равенство requested model; ошибка provenance отвергается до приёма JSON. Это полезный guard. Если выбранный alias возвращает иной canonical ID, понадобится явно утверждённое соответствие либо pinned ID; факт такого расхождения сейчас не установлен.
- Схема строится из `ExtractionV2`/`ReasoningV2`: локально измерено 121/87 properties, 22/18 objects; у всех объектов `additionalProperties=false`, все свойства required. Размер сериализации при стандартном `json.dumps`: 18 111/9 380 bytes. Это локальная проверка формы, не новая компиляция схемы на API.

### Что ещё не доказано

Текущий checkout не прогнан через реальный OpenAI→report→MAX. В базовом `.venv` нет OpenAI/Anthropic SDK, CI ставит только base/dev dependencies; тестовые fake clients не подтверждают сериализацию настоящим pinned SDK. Старые R7/R8 evidence относятся к другим версиям prompt/schema/code. Текущие доступы API, цены, account retention, rate limits и качество требуется подтвердить отдельно, без изменения business validators ради ответа модели.

## 8. REQUIRED CHANGES

Ниже P0/P1 — REQUIRED FOR MIGRATION в пределах согласованной полноты конвейера. Исправления пока **не выполнены**.

### R01 — Полный и уникальный manifest изображений

- **Severity / priority / size:** BLOCKER / P0 / M.
- **Files:** [extraction/CHECK_EXTRACTION.py:149](/Users/Ouroboros/AUTOMATIZATION/extraction/CHECK_EXTRACTION.py:149), [artifact_contracts.py:247](/Users/Ouroboros/AUTOMATIZATION/artifact_contracts.py:247), [server_boundary/server_a.py:548](/Users/Ouroboros/AUTOMATIZATION/server_boundary/server_a.py:548), [tests/test_astra_semantic_hardening.py](/Users/Ouroboros/AUTOMATIZATION/tests/test_astra_semantic_hardening.py), boundary media tests.
- **Current behaviour:** каждый returned filename проверяется на существование; refs проверяются частично. Никакая проверка не требует единственную строку на каждый переданный кадр.
- **Problem/evidence:** fixture baseline проходит; duplicate frame проходит; удаление `ruler.jpg` либо `frame.jpg` тоже проходит при неизменном input manifest. [build/openai-migration-audit/probes.json](/Users/Ouroboros/AUTOMATIZATION/build/openai-migration-audit/probes.json). Диагностически полезный материал может исчезнуть без ошибки.
- **Required change:** validator проверяет равенство множеств input/returned filenames и отсутствие повторов; все transmitted frames описаны, в том числе `usable=false`. Для законно исключаемых медиа зафиксировать исключение до отправки в manifest. Не добавлять модельные наблюдения постобработкой. Проверять обе стороны observation↔frame links; сортировку делать только с provenance.
- **Risk:** legacy outputs могли опускать кадры; tightening применять к новым provider outputs с явной validation-policy version, исторические accepted artifacts не переписывать.
- **Test proving completion:** baseline PASS; missing/duplicate/wrong filename FAIL; два кадра одного slot остаются различимыми; permutation сохраняет image hashes/refs; unknown slot и numeric ingress roundtrip PASS; провайдеры параметризованы.

### R02 — Не терять голосовой материал

- **Severity / priority / size:** BLOCKER / P0 / M.
- **Files:** [intake.py:1315](/Users/Ouroboros/AUTOMATIZATION/intake.py:1315), [transcribe.py:33](/Users/Ouroboros/AUTOMATIZATION/transcribe.py:33), [owner_test_e2e.py:1135](/Users/Ouroboros/AUTOMATIZATION/owner_test_e2e.py:1135), [llm_execution/stages.py:151](/Users/Ouroboros/AUTOMATIZATION/llm_execution/stages.py:151), [owner_workflow_state.py](/Users/Ouroboros/AUTOMATIZATION/owner_workflow_state.py), voice/intake tests.
- **Current behaviour:** intake хранит несколько MP3; transcription существует только как отдельный manual script; extraction берёт один optional `voice.txt`.
- **Problem/evidence:** добавление двух voice files не меняет request revision и не добавляет artifact; при двух TXT включён только первый. Probe проверяет manifest, не качество декодирования аудио. Активный controller вообще не вызывает `transcribe`.
- **Required change:** до privacy bundle запускать существующую локальную транскрипцию всех voice items; хранить audio→text hashes, порядок и transcription status/model/version; собирать единый deterministic transcript либо полный ordered transcript manifest. Если аудио есть, а транскрипция не завершена, extraction не стартует. Новая версия аудио инвалидирует зависимый запрос.
- **Risk:** длительный CPU этап; повторы при restart; PII в transcript; нельзя отправлять raw audio на B автоматически. Минимальный временный mitigation — fail-closed явная ошибка, но это не завершённая поддержка voice.
- **Test proving completion:** реальный синтетический валидный MP3 + подменённый transcriber проходит bot→assembly→два transcript segments→privacy→extraction; пустая/failed transcription блокирует; повтор/restart не транскрибирует принятые hash заново; изменение второго аудио инвалидирует manifest.

### R03 — Эффективный профиль генерации должен быть воспроизводим

- **Severity / priority / size:** HIGH / P1 / M.
- **Files:** [llm_execution/contracts.py:110](/Users/Ouroboros/AUTOMATIZATION/llm_execution/contracts.py:110), [llm_execution/stages.py:227](/Users/Ouroboros/AUTOMATIZATION/llm_execution/stages.py:227), [llm_execution/openai_provider.py:439](/Users/Ouroboros/AUTOMATIZATION/llm_execution/openai_provider.py:439), [server_boundary/b_service.py:215](/Users/Ouroboros/AUTOMATIZATION/server_boundary/b_service.py:215), [owner_test_e2e.py:499](/Users/Ouroboros/AUTOMATIZATION/owner_test_e2e.py:499), [tests/test_stage_generation_config.py](/Users/Ouroboros/AUTOMATIZATION/tests/test_stage_generation_config.py).
- **Current behaviour:** request хранит temperature/max/timeout, но effective temperature берётся из B config, effort вообще B-only. Readiness отдаёт effort REASONING, не полный per-stage config. Sample A reasoning cap=48k, B OpenAI cap=16k, реально применяется minimum.
- **Problem/evidence:** замена canonical temperature 0→1.3 не меняет OpenAI payload; same prompt/input может исполниться с изменённым extraction effort без нового profile digest. `response_format=json_object` не отражает используемый schema mode. Не утверждается, что текущий owner path передаёт ненулевую temperature: он задаёт None.
- **Required change:** B формирует versioned execution profile + digest (provider/model identity, SDK, stage effort, effective caps/timeouts, schema hash, image detail, retry policy). Зафиксировать digest при admission и вернуть в result; A сверяет opaque authorized profile. Для canonical temperature либо обеспечить реальное ограничение, либо явно reject unsupported override; не оставлять no-op contract field. Defaults/allowed capabilities — в одном B profile.
- **Risk:** wire change требует версии; исторические jobs должны reconciliate по старому контракту; смена provider не должна заново выполнять uncertain job.
- **Test proving completion:** изменение effort/model/schema/policy даёт новый fingerprint и запрет незаметного drift; asymmetric A/B caps видны как requested/effective; unsupported temperature/config отклоняются до вызова; unchanged profile reuse возвращает прежний result.

### R04 — Долговечная telemetry и след нормализации

- **Severity / priority / size:** HIGH / P1 / M.
- **Files:** [llm_execution/executor.py:209](/Users/Ouroboros/AUTOMATIZATION/llm_execution/executor.py:209), [llm_execution/normalization.py](/Users/Ouroboros/AUTOMATIZATION/llm_execution/normalization.py), [server_boundary/server_b.py:250](/Users/Ouroboros/AUTOMATIZATION/server_boundary/server_b.py:250), [server_boundary/server_b.py:616](/Users/Ouroboros/AUTOMATIZATION/server_boundary/server_b.py:616), [server_boundary/contracts.py:236](/Users/Ouroboros/AUTOMATIZATION/server_boundary/contracts.py:236), [llm_execution/openai_provider.py:260](/Users/Ouroboros/AUTOMATIZATION/llm_execution/openai_provider.py:260).
- **Current behaviour:** local executor сохраняет raw/normalized/provenance в temporary B case; `with TemporaryDirectory` заканчивается до подписания result; wire не содержит normalization evidence/effective config. Response ID иногда записывается вместо request ID.
- **Problem:** после завершения case нельзя доказать отсутствие semantic changes только по durable record; field-level validator details на B могут исчезнуть, остаётся category; нельзя восстановить точные reasoning settings.
- **Required change:** content-free immutable attempt summary с raw/normalized hashes, transform type/version/changed, validator versions/error paths, profile/schema hash, timings, usage completeness и отдельными HTTP request ID/response ID. Если необходим raw JSON, хранить его только по согласованной privacy/retention policy; не сохранять весь SDK body/PII автоматически. Для fence stripping тоже оставлять явную трансформацию.
- **Risk:** telemetry сама может утечь; allowlist и bounded lengths; versioned protocol. Не превращать B во второй архив личных данных.
- **Test proving completion:** после удаления temp и restart A/B вся требуемая provenance доступна; forced ordering/fence transformation видна; содержательные поля одинаковы по hash/multiset; отказ не раскрывает rejected text, API key или reasoning contents.

### R05 — Нормализовать usage и стоимость

- **Severity / priority / size:** HIGH / P1 / M.
- **Files:** [llm_execution/contracts.py:155](/Users/Ouroboros/AUTOMATIZATION/llm_execution/contracts.py:155), [llm_execution/anthropic_provider.py:180](/Users/Ouroboros/AUTOMATIZATION/llm_execution/anthropic_provider.py:180), [llm_execution/openai_provider.py:225](/Users/Ouroboros/AUTOMATIZATION/llm_execution/openai_provider.py:225), [evals/evaluator.py:237](/Users/Ouroboros/AUTOMATIZATION/evals/evaluator.py:237), [evals/contracts.py:187](/Users/Ouroboros/AUTOMATIZATION/evals/contracts.py:187).
- **Current behaviour:** Anthropic input не включает cache-read, OpenAI input включает cached subset. Cost calculator всегда вычитает cached из input. Cache-write отсутствует, reasoning token details отсутствуют.
- **Problem/evidence:** synthetic usage input=10/read=100/output=20 даёт 0.00003 условных USD вместо 0.00004 ещё до учёта cache-write=40. Использованы намеренно условные тарифы 1/1/0.1 за миллион, не реальные цены API.
- **Required change:** canonical buckets с документированной семантикой (total/noncached/cache-read/cache-write, output/reasoning details) и explicit unavailable/null; provider-specific mapping; versioned pricing snapshot/provider/model/currency; исключить double count; учитывать оплаченные failures и все attempts. Неполная usage → неизвестная стоимость, не ноль.
- **Risk:** пересчёт истории допустим только отдельным derived view с provenance, старые records не править; details output часто subset, не добавлять повторно.
- **Test proving completion:** OpenAI cached input и reasoning subset; Anthropic cache read/write; missing usage; quota/refusal/incomplete; расчёт по тарифным фикстурам и отсутствие ложного A/B cost delta.

### R06 — Согласованный switch/rollback без provider logic в A

- **Severity / priority / size:** HIGH / P1 / M.
- **Files:** [server_boundary/b_service.py:160](/Users/Ouroboros/AUTOMATIZATION/server_boundary/b_service.py:160), [server_boundary/b_service.py:367](/Users/Ouroboros/AUTOMATIZATION/server_boundary/b_service.py:367), [owner_test_e2e.py:196](/Users/Ouroboros/AUTOMATIZATION/owner_test_e2e.py:196), [deploy/server-a/owner-test.env.example](/Users/Ouroboros/AUTOMATIZATION/deploy/server-a/owner-test.env.example), [deploy/server-b/openai-test.env.example](/Users/Ouroboros/AUTOMATIZATION/deploy/server-b/openai-test.env.example), install/rollback scripts в [deploy/server-b](/Users/Ouroboros/AUTOMATIZATION/deploy/server-b).
- **Current behaviour:** provider↔owner profile жёстко связаны; A знает model/effort/store; работа ограничена owner-only. Простая смена `AGROPIPE_B_PROVIDER` при default profile отвергается (локальный probe).
- **Problem:** требуемый operational switch не реализован; hand-edited A/B env могут разойтись. Это управляемое ограничение, не повод снять privacy/owner guards.
- **Required change:** declarative B profiles и отдельная единая switch operation, выбирающая уже проверенный профиль; A получает opaque route/profile ID + digest и нейтральные capabilities. `LLM_PROVIDER=openai` может быть operator alias, но только вместе с валидным профилем, credentials и deployment. Не требовать «одной строки», которая обходит integrity checks. Сохранить scoped режим до решения о CLIENT rollout.
- **Risk:** wrong recipient/profile, смешение durable jobs, unapproved auto-delivery. Сохранять текущий owner approval и privacy, не расширять audience в provider migration.
- **Test proving completion:** OpenAI→Anthropic→OpenAI на новых тестовых jobs без domain diff; старые job IDs/ambiguous results сохраняются, active jobs drained; A не импортирует SDK и не содержит provider-specific knobs; rollback корректен после restart.

### R07 — Проверить pinned SDK и актуальную schema форму

- **Severity / priority / size:** HIGH / P1 / M.
- **Files:** [.github/workflows](/Users/Ouroboros/AUTOMATIZATION/.github/workflows), [requirements-server-b-openai.txt](/Users/Ouroboros/AUTOMATIZATION/requirements-server-b-openai.txt), [requirements-server-b-anthropic.txt](/Users/Ouroboros/AUTOMATIZATION/requirements-server-b-anthropic.txt), [tests/test_openai_provider.py](/Users/Ouroboros/AUTOMATIZATION/tests/test_openai_provider.py), [tests/test_anthropic_provider.py](/Users/Ouroboros/AUTOMATIZATION/tests/test_anthropic_provider.py), [llm_execution/openai_provider.py:130](/Users/Ouroboros/AUTOMATIZATION/llm_execution/openai_provider.py:130).
- **Current behaviour:** большая adapter suite работает через SimpleNamespace/fake clients; default CI не устанавливает optional SDKs. Equality model IDs и schema shape проверяются локально.
- **Problem:** fake не проверяет настоящий wire serialization, typed errors, request headers, SDK compatibility и provider compilation текущей схемы. Отсутствие ошибки в mock не является API proof.
- **Required change:** отдельные isolated CI jobs с pinned OpenAI/Anthropic SDK, реальным SDK + локальным fake HTTP transport; allowlist schema lint и semantic fixtures из текущего HEAD. Затем один ограниченный real schema/media smoke в M8. Не устанавливать SDK на Server A.
- **Risk:** optional dependency изоляция; не превращать CI в платный live runner.
- **Test proving completion:** настоящий SDK посылает ожидаемый Responses JSON и получает representative completed/refusal/incomplete/429/5xx; max_retries=0 наблюдаем по HTTP count; request IDs/types корректны; invalid config отвергается до dispatch; compile текущих schemas подтверждён scoped live evidence.

### R08 — Новый полный smoke, recovery и rollback

- **Severity / priority / size:** HIGH / P1 / L.
- **Files:** [owner_test_e2e.py](/Users/Ouroboros/AUTOMATIZATION/owner_test_e2e.py), [tests/test_owner_test_e2e.py](/Users/Ouroboros/AUTOMATIZATION/tests/test_owner_test_e2e.py), [deploy/server-b/rollback_release.sh](/Users/Ouroboros/AUTOMATIZATION/deploy/server-b/rollback_release.sh), [docs/openai_adapter](/Users/Ouroboros/AUTOMATIZATION/docs/openai_adapter), [docs/live_smoke](/Users/Ouroboros/AUTOMATIZATION/docs/live_smoke).
- **Current behaviour:** есть mocked full pipeline и исторические live/replay отчёты; baseline HEAD не имеет нового проверенного end-to-end OpenAI результата в этом аудите.
- **Problem:** нельзя подписать критерий INPUT→BOT→A→B→OpenAI→validators→PDF→BOT либо recovery/rollback на основании старого replay.
- **Required change:** после R01–R07 freeze exact release/profile/schema/prompt hash; согласованный bounded live test с новым обезличенным owner case; проследить publication и exact delivered bytes. Failure/restart инъекции выполнять в staging, платный ambiguity не воспроизводить бесконтрольно. Approval boundary фиксировать как штатный продуктовый шаг либо отдельно согласованную automation policy.
- **Risk:** расходы/двойной inference при неверном retry/реальная отправка. После timeout только reconcile; не fallback автоматически на второй provider.
- **Test proving completion:** новая evidence matrix по всей цепочке, zero ручных JSON fixes, оба validators PASS, правильные image/voice refs, durable telemetry, подтверждённая доставка; duplicate/restart/cancel/corruption tests; сохранённый Anthropic профиль реально проверен как rollback.

### R09 — Сопоставимый A/B benchmark и приёмка качества

- **Severity / priority / size:** HIGH / P1 / L.
- **Files:** [evals/compare.py:65](/Users/Ouroboros/AUTOMATIZATION/evals/compare.py:65), [evals/acceptance.py:24](/Users/Ouroboros/AUTOMATIZATION/evals/acceptance.py:24), [evals/live_openai.py](/Users/Ouroboros/AUTOMATIZATION/evals/live_openai.py), [fixtures/eval/suite.json](/Users/Ouroboros/AUTOMATIZATION/fixtures/eval/suite.json), [docs/evals/HUMAN_RUBRIC.md](/Users/Ouroboros/AUTOMATIZATION/docs/evals/HUMAN_RUBRIC.md).
- **Current behaviour:** пять extraction + пять reasoning cases; acceptance жёстко ожидает 10 результатов; compare раскладывает aggregates по стадии без проверки идентичности корпуса/inputs/prompts. Live runner специализирован под OpenAI; human_score_mean остаётся None.
- **Problem:** можно сравнить разные входы и назвать это A/B; stage-level reasoning из готового extraction не измеряет ошибки полного конвейера; нет доказанного paired качества OpenAI против Claude на текущей целевой задаче.
- **Required change:** versioned обезличенный corpus manifest с hash, case IDs, rubric; comparable-run guard (input/schema/prompt/validator/profile versions); отдельные teacher-input stage tests и full-cascade cases; bounded live runner для обоих providers с той же safety policy; acceptance по manifest, не магическому 10. Human scores только от квалифицированного review, с доказательствами.
- **Risk:** benchmark overfitting, сравнение качества только на surviving successful cases, подмена human review автоматическим PASS.
- **Test proving completion:** compare отвергает разные corpus/hash/case sets; метрики учитывают failures в знаменателе; paired результаты по §15, reviewers blinded; качество не хуже baseline по каждому обязательному измерению, field-safety blockers=0.

### R10 — Согласовать prompts и эксплуатационную документацию

- **Severity / priority / size:** MEDIUM / P1 / S.
- **Files:** [extraction/EXTRACTION_2.0.md:145](/Users/Ouroboros/AUTOMATIZATION/extraction/EXTRACTION_2.0.md:145), [extraction/EXTRACTION_2.0.md:173](/Users/Ouroboros/AUTOMATIZATION/extraction/EXTRACTION_2.0.md:173), [reasoning/REASONING_2.0.md:11](/Users/Ouroboros/AUTOMATIZATION/reasoning/REASONING_2.0.md:11), [CLAUDE.md:21](/Users/Ouroboros/AUTOMATIZATION/CLAUDE.md:21), [docs/AUTONOMOUS_OWNER_WORKFLOW.md](/Users/Ouroboros/AUTOMATIZATION/docs/AUTONOMOUS_OWNER_WORKFLOW.md), [deploy/server-a/owner-test.env.example:26](/Users/Ouroboros/AUTOMATIZATION/deploy/server-a/owner-test.env.example:26).
- **Current behaviour:** prompt объявляет `media_meta` удалённым из схемы, хотя nullable поле остаётся и strict API требует его присутствия; правила требуют `memory:true` для чисел, хотя это поле есть далеко не у всех числовых объектов; упоминают SCORE correction по EXIF, в текущем пути geo отдельно; reasoning обещает отсутствие cropcalc, хотя runtime требует файл; документация смешивает manual/default-Mock/owner OpenAI/Anthropic; `store=false` описано слишком широко.
- **Problem:** strict schema запрещает добавлять произвольный memory, B не видит EXIF; оператор может выбрать неверный путь или считать retention гарантированным. XML wrappers сами по себе не Claude lock-in.
- **Required change:** точечное устранение противоречий со ссылкой на authoritative contract и actual path; оставить agronomic rules, отдельную uncertainty/provenance семантику; prompt hash/version фиксировать при каждой принятой правке. Указать, какие screening/translation стадии manual. Не переписывать промпты ради косметической краткости.
- **Risk:** изменение формулировки влияет на качество; не ослаблять semantic rules и не добавлять обязательный новый model pass.
- **Test proving completion:** prompt/schema consistency fixtures, nullable/unknown/source rules; existing semantic regressions PASS; frozen corpus повторён для изменённых prompts; operating docs не противоречат defaults/approval/retention.

### NICE TO HAVE / последующие изменения

| ID | Priority / size / severity | Files; текущее поведение → изменение | Риск / доказательство завершения |
|---|---|---|---|
| R11 | P2 / M / MEDIUM | [llm_execution/executor.py:75](/Users/Ouroboros/AUTOMATIZATION/llm_execution/executor.py:75), provider adapters: optional multi-attempt policy повторяет safe-retryable сразу, без Retry-After/jitter; B default attempts=1. Ввести bounded scheduler/hints и единый failure layer; capacity-before-dispatch классифицировать отдельно | Не менять ambiguous в retryable; fake-clock tests 429, quota, deadline, exhausted retry; activated retries становятся обязательным gate до их production включения |
| R12 | P2 / M / MEDIUM | [owner_test_e2e.py:1017](/Users/Ouroboros/AUTOMATIZATION/owner_test_e2e.py:1017), [llm_execution/openai_provider.py:328](/Users/Ouroboros/AUTOMATIZATION/llm_execution/openai_provider.py:328), [server_boundary/server_b.py:114](/Users/Ouroboros/AUTOMATIZATION/server_boundary/server_b.py:114): subprocess без timeout, in-memory duration/log lists растут за срок процесса. Ввести budgets/progress для deterministic stages и bounded metrics storage | Kill/recovery не должны оставлять публикацию принятой частично; stalled subprocess test, sustained-job memory test, restart without second LLM call |
| R13 | P3 / S / LOW | [llm_execution/anthropic_provider.py:10](/Users/Ouroboros/AUTOMATIZATION/llm_execution/anthropic_provider.py:10), schema/media whitelists: осознанное дублирование adapter helpers и исторические имена authorization. Сначала shared contract tests, потом только доказанно полезная унификация | Не связывать release двух SDK; сравнить old/new canonical payloads; old authorization читабельны, public formats меняются лишь с версией |

## 9. PROMPT MIGRATION MAP

Найдено пять файлов с `# PROMPT`. Два из них входят в `PROMPT_REGISTRY`. Дополнительно проверены adapter wrappers, RUNBOOK и отсутствие runtime repair/retry/merger prompts.

| Prompt | Current purpose / классификация | Claude-specific assumptions | OpenAI risk | Recommended change |
|---|---|---|---|---|
| [extraction/EXTRACTION_2.0.md](/Users/Ouroboros/AUTOMATIZATION/extraction/EXTRACTION_2.0.md) | Первый проход, morphology/evidence; **provider-neutral, местами contradictory** | Исторические исправления по прогонам; прямой зависимости от Claude API нет | Пишет, что `media_meta` удалён из схемы, но `ExtractionV2` его содержит, а strict conversion делает required; общие `memory:true` инструкции шире схемы; slots не равны unique image ID | R10: устранить точные противоречия; R01: полный manifest держит система; agronomic restrictions сохранить |
| [reasoning/REASONING_2.0.md](/Users/Ouroboros/AUTOMATIZATION/reasoning/REASONING_2.0.md) | Гипотезы, pro/contra/refs, условные рекомендации; **provider-neutral**, redundant schema/order instructions | Ссылка на CLAUDE.md — ссылка на правила проекта, не API lock-in | Говорит, что cropcalc может быть не подан, хотя stages требует файл; дублирует ordering; гипотезы не должны превращаться в уверенный диагноз | Описать фактический canonical input; сортировку оставить системе, суммы/смысл модели и validator; менять только с eval |
| [screening/SCREENING_1.0.md](/Users/Ouroboros/AUTOMATIZATION/screening/SCREENING_1.0.md) | Самостоятельный manual screening; **provider-neutral**, частично duplicated EXTRACTION | Claude-specific API нет | Отсутствует execution stage/typed schema в provider registry; не считать мигрированным автоматически | Сохранить manual scope; будущую автоматизацию оформить отдельным stage, не встраивать в текущие два прохода без задачи |
| [i18n/TRANSLATE_2.0.md](/Users/Ouroboros/AUTOMATIZATION/i18n/TRANSLATE_2.0.md) | Опциональный manual translation; **provider-neutral** | Нет доказанной привязки к модели | Нет provider stage; style/translation ограничения не задаются JSON Schema целиком | Сохранить validator и glossary; если перевод входит в rollout, отдельно доказать provider route и неизменность чисел/refs |
| [screening/TRANSLATE_SCREENING.md](/Users/Ouroboros/AUTOMATIZATION/screening/TRANSLATE_SCREENING.md) | Перевод screening; **provider-neutral**, общие правила дублируются | Нет | Те же ограничения покрытия | Сохранить отдельную явную optional ветку |
| [llm_execution/openai_provider.py:357](/Users/Ouroboros/AUTOMATIZATION/llm_execution/openai_provider.py:357), [llm_execution/anthropic_provider.py](/Users/Ouroboros/AUTOMATIZATION/llm_execution/anthropic_provider.py) | `<artifact ...>` / `<image ...>` input wrappers; **provider-neutral intent**, provider-specific wire | XML-подобная разметка не доказывает Claude tuning | Неэкранированный пользовательский текст может содержать delimiters/instructions; schema не защищает от смысловой prompt injection | Пометить материалы как untrusted evidence; добавить adversarial text/image instructions в corpus; не удалять wrappers только из-за XML |
| [RUNBOOK.md](/Users/Ouroboros/AUTOMATIZATION/RUNBOOK.md) и [CLAUDE.md](/Users/Ouroboros/AUTOMATIZATION/CLAUDE.md) | Manual operator instructions; **частично obsolete statements**, не runtime prompt registry | Историческая среда работы | Их полный текст не отправляется через adapter; ошибочно считать все правила автоматически переданными модели | Обновить карту manual/automated, не включать файлы целиком в system prompt |
| Repair/retry/merger/final-report LLM prompts | **Не обнаружены в активном execution path** | Нет | Нельзя проектировать migration вокруг несуществующего прохода | PDF делает template renderer; invalid output останавливает executor, не вызывает LLM repair |

Prompt версии registry сейчас `2.0`; изменения содержания дополнительно ловит SHA-256. Hash спасает от незамеченной модификации bytes, но не заменяет человеку понятную version/changelog. В отчёте не предложено автоматически укорачивать prompts: частные правила защищают агрономический смысл.

## 10. STRUCTURED OUTPUT AUDIT

```text
ProviderResponse.output_text
 → strip_code_fence (ограниченная синтаксическая обёртка)
 → json.loads (dict required)
 → validate_provider_extraction / validate_reasoning
 → normalize_stage_output (только порядок hypothesis rows)
 → CHECK_EXTRACTION / CHECK_REASONING
 → immutable validated output → fresh-input check → publish
 → B result privacy → signed result
 → A checksum/correlation/privacy + повторная schema/semantic validation
 → canonical image-name → local-name binding → accepted output
```

### Гарантии и пределы

**Hidden reasoning / объяснимость.** Зависимости domain layer от внутреннего chain-of-thought не найдены: Anthropic adapter извлекает только текстовые blocks и игнорирует thinking; OpenAI adapter извлекает output text. Объяснимость представлена явными полями гипотез, вероятностей, `pro`, `contra`, `refs` и `gaps`. Эти поля должны проверяться и оцениваться независимо от provider effort. Reasoning tokens нужны для лимитов и учёта стоимости, а не для восстановления внутреннего рассуждения модели; сейчас детальная статистика теряется, см. R05.

- **OpenAI:** schema constrains generated output; refusal, incomplete и transport failures находятся вне успешного schema path. **Anthropic:** schema гарантируется только локальной проверкой, prompt discipline до неё слабее. **Mock:** fixtures могут целенаправленно нарушать формат.
- `StrictModel(extra=forbid)` и StrictInt/Str/Bool исключают многие coercions. `_validate` проверяет payload, но возвращает исходный dict, не Pydantic dump; optional defaults не вписываются в artifact молча. Это правильно для provenance.
- `StoredExtractionV2/StoredFrame` шире нового provider-facing контракта: нужны для A-side historical compatibility и локальных имён. Нельзя заменить ими validator свежего output на B.
- `_schema_node` удаляет defaults, закрывает objects, делает все properties required, сохраняет null alternatives. Поэтому optional field omission в локальной historical schema и explicit null в strict API — разные wire формы; `harvest_target=null` уже защищён тестами R8.
- Нормализация гипотез делает stable descending order, `не определено` в конце независимо от веса. `_assert_order_only` доказывает неизменность остальных полей и multiset строк. Вероятности не пересчитываются, неподдержанные claims не удаляются.
- Снятие Markdown fence не является содержательной коррекцией. Сейчас отдельной записи этой трансформации нет, а B удаляет raw record. R04 закрывает «нет silent fixes» без лишнего платного repair call.
- Вероятности/refs/enums/date consistency должны оставаться validators. Валидатор не способен сам проверить, действительно ли гриб/насекомое видно на пикселях; это benchmark/human review, не повод добавлять уверенность постобработкой.
- Дополнительный риск: provider JSON разбирается стандартным `json.loads`, который допускает повтор ключа с last-wins семантикой; wire envelope использует более строгий parser с duplicate-key rejection. Это кандидат на P2 parser hardening и adversarial tests, без автоматической правки существующих outputs.

| Требование | MODEL RESPONSIBILITY | SYSTEM RESPONSIBILITY |
|---|---|---|
| Гипотезы и аргументы | Смысл, pro/contra, отличие альтернатив | Schema, refs, запреты и deterministic consistency |
| Ordering | Выбор содержательных версий | Stable ordering, undetermined-last, неизменность row content + provenance |
| Canonical names | Сослаться на предоставленный label | Назначение/порядок labels, bijection с bytes/hash, reject unknown/missing/duplicate; обратное отображение на A |
| Confidence/probability | Обоснованная оценка и unknown | Числовой тип/диапазон, сумма 100, residual unknown; не нормировать сумму арифметически за модель |
| Evidence linkage | Правильное заземление утверждения | Существование refs, обе стороны связей, per-image identity; R01 закрывает полноту |
| Null | Не выдумывать отсутствующие данные | Required/nullable shape, null-safe checker, source/value consistency; не производить факт из null |
| SCORE/CROPCALC/география | Не пересчитывать и не выдумывать | Вычисления, A-only private geo, перенос authoritative values |
| PDF/доставка | Только нужный пользовательский текст в полях | Rendering, page rules, approval, byte-bound publication/delivery |

Схемы результата не нуждаются в полной замене. Если понадобится новая связь observations→image IDs вместо slot-only, это отдельная versioned domain change с доказательством необходимости; минимальное закрытие R01 возможно сначала в validator без breaking schema change.

## 11. MULTIMODAL AUDIT

### Полный путь изображения

1. MAX attachment bytes → `save_photo`; original SHA-index и immutable blob на A. Повтор одинаковых байт обычно не создаёт новое фото.
2. При assembly EXIF извлекается до изменения bytes; `normalize_working_frame` делает `.jpg`, сохраняет aspect ratio до длинной стороны 1120 px, применяет EXIF transpose и очищает metadata. Original отдельно, derivative provenance отдельно. Paper-sheet документы принимаются по отдельному каналу и не являются рабочими фото анализа.
3. `_ordered_media` сортирует по known slot, затем filename; position contiguous, sha/size/revision фиксируются. Numeric intake names допустимы на A.
4. Privacy boundary декодирует изображение, проверяет source/dimensions/pixels/memory budget, снова перекодирует RGB JPEG quality=90, проверяет отсутствие EXIF/XMP/ICC/comment/Photoshop metadata. Это повторная компрессия, которую стоит учитывать в quality benchmark, но не произвольно убирать защитную границу.
5. Signed bundle несёт base64 JPEG + manifest. B повторно проверяет bytes/dimensions/hash/limits, материализует canonical names; SDK получает image data URL и соседний text label с filename/position.
6. OpenAI ответ проходит frame filename schema и semantic refs; A сверяет immutable media mapping и восстанавливает local filenames. Локальные пути/имена хозяйства не используются как provider filename.
7. REASONING получает только sanitized extraction + score/cropcalc/refbook. `_sanitize_extraction_json` повторно именует frame records по slot/index. Для трассировки между стадиями нужно проверять соответствие этому преобразованию; нельзя считать, что строка `media_001.jpg` во всех стадиях означает один и тот же первоначальный frame без mapping evidence.

### MIME, форматы, лимиты и негативные случаи

| Проверка | Реальное состояние |
|---|---|
| JPEG/PNG/WebP input | Intake normalization покрывает; B/adapter intentionally JPEG-only. HEIC/animated media не обещаны, unsupported/corrupt decode отвергается |
| EXIF/orientation | Transpose до stripping; EXIF/точные coordinates остаются на A; API EXIF не получает |
| A→B limits | 12 images, 512 KiB/image, 12 MiB signed request, 4 MiB response, 256 KiB/text artifact; 4096×4096, 16M pixels, 64 MiB decoded budget |
| Compression | 1120 px рабочая копия, затем privacy JPEG90; качество мелких признаков надо измерить; API `detail` сейчас не задан, значит auto |
| Exact duplicates | Intake byte hashes защищают от повторной доставки; разные encodings одного кадра автоматически не считаются одинаковыми; semantic/perceptual dedupe не реализован и не должен удалять похожие важные кадры без доказательств |
| Corrupted/decompression bomb | Boundary rejects с resource limits; тяжёлое декодирование на более раннем intake этапе имеет свои ограничения, общую memory нагрузку следует проверять нагрузочным тестом |
| Filename/identity | Canonical B labels + A local mapping уже есть; filepath injection/symlinks/stale manifests защищены |
| Полнота модели | **Пробел R01:** нет bijection frames↔manifest; angles_count/photos_present — утверждения модели, а не независимый счётчик полных refs |
| Association reliability | `observations.frames` хранит slots; если несколько фото одного slot, точность связи задают `frames.contains`. Не называть это уникальным image ID |

### Историческая canonical-name ошибка

Исправление WebP уже реализовано, не открывается заново: [resize_photos.py:59](/Users/Ouroboros/AUTOMATIZATION/resize_photos.py:59) описывает старый отказ, [tests/test_working_frames_are_jpeg.py:56](/Users/Ouroboros/AUTOMATIZATION/tests/test_working_frames_are_jpeg.py:56) проверяет PNG/WebP→JPEG; numeric A names↔canonical B names тестирует [tests/test_boundary_astra_fixes.py:266](/Users/Ouroboros/AUTOMATIZATION/tests/test_boundary_astra_fixes.py:266). Требуемые в задаче условные `IMG_001` здесь фактически представлены `media_001.jpg`/slot filenames и immutable mapping. Переименовывать весь проект в IMG_001 ради внешнего шаблона не нужно.

Изолированные probes сначала использовали маленькие placeholder-файлы из обычных fixtures; decoder корректно их отверг. Окончательные probes используют настоящие JPEG из eval fixtures через существующий privacy sanitizer. Эти первоначальные отказы не объявлены дефектами pipeline.

## 12. ERROR / RETRY AUDIT

| Ситуация | Текущее состояние | Что требуется |
|---|---|---|
| Proven no-send connect | SAFE_RETRYABLE только при явном `request_not_sent` без generation evidence | Проверить mapping настоящего SDK; не выводить no-send только из имени connection exception |
| Generic network/timeout | AMBIGUOUS; bounded caller wait не отменяет inference; поздний результат не публикуется | Сохранить; request correlation и диагностика R04; не вызывать fallback автоматически |
| 429 обычный, без generation | SAFE_RETRYABLE; quota/spend limit terminal | Если будут включены retries, Retry-After+jitter+budget R11; B production-shaped default сейчас 1 |
| 429 с usage/partial output | AMBIGUOUS | Уже покрыто негативными тестами, не упрощать |
| 5xx/outage | AMBIGUOUS | При неизвестном исполнении только reconcile/operator state; generic «retry all 5xx» неприемлем |
| Auth/model unavailable | TERMINAL | Health/config smoke before dispatch; readiness сейчас не проверяет валидность API key онлайн |
| Invalid JSON | TERMINAL invalid_json | Нет semantic repair; duplicate-key hardening как P2 |
| Schema violation | TERMINAL structural_validation | Сохранить field-path diagnostics без значений/PII |
| Semantic violation | TERMINAL semantic_validation | Не понижать правила; различать bug checker и плохой model output |
| Incomplete/token limit | TERMINAL output_incomplete; partial answer не принимается | Effective caps и reasoning usage нужны для выбора бюджета, R03/R05 |
| Refusal/policy block | TERMINAL normalized failure; raw refusal prose не логируется | Не пропускать как пустой successful object; не пытаться обойти safety |
| Context overflow / bad image / unsupported params | Обычно terminal provider_request_rejected; локально input safety reject | Более точные stable error codes и local size/schema preflight; context estimate не равен гарантии |
| Provider capacity | Local pre-dispatch terminal `provider_capacity_exhausted` | Допустимо fail-closed; bounded scheduling можно улучшить R11 |
| Stale input / output conflict | CANCELLED/terminal | Не overwrite принятого artifact; новое подтверждение revision |
| exhausted retries | Последний result, terminal workflow BLOCKED | Явная retry count/disposition и timestamps в telemetry |
| B restart during inference | RUNNING→AMBIGUOUS | Нет автоматического второго платного inference; reconcile exact job |
| Delivery timeout | SENDING/STUCK/ambiguous, без слепой повторной отправки | Preserve immutable spool/exact approval; smoke должен это доказать |

### Нормальная классификация ошибок

Сейчас есть `ExecutionStatus`, `ExecutionDisposition`, `ValidationResult`, строковые категории и boundary exceptions; шести требуемых классов как одного canonical enum нет. Предлагаем отображение:

- `TRANSPORT_FAILURE`: A↔B network/TLS/HMAC/serialization; сохранять отдельно auth/security subtype.
- `PROVIDER_FAILURE`: upstream 429/quota/5xx/auth/availability.
- `MODEL_FAILURE`: refusal/incomplete/malformed generated content.
- `SCHEMA_FAILURE`: JSON parse и typed contract violation с отдельными subcodes.
- `SEMANTIC_FAILURE`: несовместимые значения/refs/unsupported claims; checker crash — `BUSINESS_LOGIC_FAILURE`, а не вина модели.
- `BUSINESS_LOGIC_FAILURE`: invariant/calculation/render/publication/internal checker exceptions.

`failure_layer` не должен определять retry в одиночку: retry зависит от proven dispatch state, `execution_disposition`, бюджета и idempotency. HTTP request delivery retry и LLM inference retry — разные операции.

### Idempotency и recovery

Сильные стороны: durable webhook acceptance до ACK; business-effect journals; A request/mapping checksum; B register/claim перед inference; nonce replay protection и tombstones; signed durable result; repeated delivery возвращает существующий результат; publication/CAS; exact approval/spool; ambiguous notifications не отправляются повторно. Тесты проверяют process death и restart, а не только вызовы функций.

Пределы: LLM idempotency key сам по себе не передаётся как гарантия idempotency OpenAI API; exactly-once remote inference не заявляется. Локальный `LLMExecutor` кэширует по request_id и не является самостоятельным durable distributed orchestrator; crash-safe outer boundary — ServerBService + SQLite. Вмешательство в state для форсирования rerun разрушает эти гарантии. Неполный generation profile R03 создаёт риск непроверенного config drift между readiness и исполнением.

## 13. OBSERVABILITY AUDIT

| Данные production case | Сейчас | Пробел |
|---|---|---|
| provider/model | Signed result, timeline | Разделить requested/returned модели; effective config не связан полным digest |
| reasoning effort | B config, readiness reasoning-stage | Нет неизменяемого per-call effort, extraction effort не отражён readiness |
| prompt version/hash | В request/result | Хорошо; добавить validator/schema digest и effective profile |
| изображения | A manifest + derivative hashes + immutable name map | Полнота output references R01; долговечная связка с normalization |
| latency | LLMAttempt временно, B job log, A timeline durations | Нет раздельного durable provider/validation/wait timing на все attempts |
| request ID | Сохраняется если есть | Fallback response ID в том же поле вводит в заблуждение; timeout без ID не коррелируется через client request ID |
| input/output tokens | В normalized result | Cache semantics и reasoning/cache-write details неполны |
| cost | Eval estimate | Нет production cost/case ledger; null usage нельзя считать нулём |
| retries | attempt_number, state, eval | Нет полного долговечного attempt ledger на boundary; default one attempt |
| validator failure | category и validation errors | B temp diagnostics удаляются; нужны safe field paths/rule IDs, не rejected values |
| fallback reason | Автоматического fallback нет | Для controlled switch хранить route change reason/profile, не придумывать fallback event |
| normalization | Подробная локальная запись в B temp | Удаляется, R04 |

### Предлагаемая canonical telemetry schema

Это проект контракта, не добавленный production JSON Schema:

```json
{
  "schema": "agro.llm.telemetry/v1.0",
  "job_id": "opaque-job-id",
  "request_id": "opaque-request-id",
  "attempt_id": "opaque-attempt-id",
  "stage": "extraction",
  "execution_profile_id": "configured-profile",
  "execution_profile_sha256": "sha256:...",
  "provider": "openai",
  "requested_model": "configured-model",
  "returned_model": "reported-model",
  "sdk_version": "pinned-version",
  "prompt": {"id": "extraction.v2", "version": "2.0", "sha256": "sha256:..."},
  "output_schema_sha256": "sha256:...",
  "validator_version": "release-or-digest",
  "input_manifest_sha256": "sha256:...",
  "media": [{"position": 1, "canonical_id": "media_001.jpg", "sha256": "sha256:..."}],
  "generation": {
    "requested_max_output_tokens": 16000,
    "effective_max_output_tokens": 16000,
    "reasoning_mode": "provider-configured",
    "reasoning_effort": "medium",
    "temperature": null,
    "image_detail": "auto",
    "timeout_seconds": 310
  },
  "dispatch": {"state": "response_received", "client_request_id": "opaque-trace-id"},
  "provider_http_request_id": null,
  "provider_response_id": null,
  "usage": {
    "input_total_tokens": null,
    "input_uncached_tokens": null,
    "input_cache_read_tokens": null,
    "input_cache_write_tokens": null,
    "output_total_tokens": null,
    "output_reasoning_tokens": null,
    "completeness": "unknown"
  },
  "cost": {"amount": null, "currency": null, "pricing_snapshot_id": null},
  "timing_ms": {"queue": null, "provider": null, "validation": null, "total": null},
  "retry": {"attempt": 1, "retries": 0, "reason": null, "retry_after_ms": null},
  "outcome": {"status": "success", "disposition": "success", "failure_layer": null, "code": null},
  "validation": {"schema": "passed", "semantic": "passed", "rule_ids": []},
  "normalization": {
    "changed": false,
    "transformations": [],
    "input_sha256": "sha256:...",
    "output_sha256": "sha256:..."
  },
  "fallback_reason": null,
  "completed_at": "ISO-8601-UTC"
}
```

Token detail buckets документируются как subsets или additive categories; их нельзя автоматически суммировать все вместе. null означает unavailable, не ноль. Полные тексты, оригинальные filenames, private geo, API keys, authorization headers, hidden reasoning, сырой SDK response в telemetry запрещены. Существующий `provider_durations_ms` предназначен для eval; в долгоживущем service его рост нужно ограничить.

## 14. SECURITY FINDINGS

**Подтверждённых SECRET_EXPOSURE_FOUND в проверенном объёме нет.**

Проверено: tracked tree, 1697 reachable Git blobs из 362 commits, provider-key/private-key/credential-assignment patterns; дополнительные GitHub/AWS/Google patterns в текущем tree; точные значения секретных переменных локального `.env` сравнивались с reachable history, не печатались. Совпадения базового сканера — synthetic test sentinels, их упоминания в старом аудите и REPLACE placeholders. Локальный `.env` имеет mode 0600 и ignored; webhook.log — 0600, проверенные secret patterns/точный локальный token в нём не найдены. [build/openai-migration-audit/security-summary.json](/Users/Ouroboros/AUTOMATIZATION/build/openai-migration-audit/security-summary.json).

Это ограниченный scan, не сертификат отсутствия всех секретов: неизвестные token formats, unreachable objects, удалённые Git refs/CI artifacts, дампы серверов и их env в этот вывод не входят. В случае нового подтверждённого совпадения использовать `SECRET_EXPOSURE_FOUND`, location без значения, recommended action: rotate. В текущем отчёте фиктивные тестовые ключи не выдаются за реальные инциденты.

| Область | Найденная защита / остаточный риск |
|---|---|
| SDK credentials | B-only key files, отдельные systemd EnvironmentFile; provisioning без ключа в argv, restricted ownership/mode; base/A dependencies без SDK. Runtime remote permissions не проверялись |
| A egress | Explicit provider-host deny policy; проверить фактическую установку при rollout, не удалять Anthropic deny при смене default |
| Transport | mTLS CERT_REQUIRED/TLS≥1.2; directional HMAC-SHA256 с constant-time compare; nonce, expiry, checksums, strict JSON duplicate rejection, replay store. Не заменять HMAC одним TLS |
| Schema/version | Job v1.1/result v1.0/envelope v1.0 — явные разные версии, не ошибка сами по себе; release protocol map сверяется при старте |
| Privacy | A minimization, B recheck, result privacy, redaction evidence; human/owner-scoped clearance. Фото могут содержать видимые личные данные: EXIF stripping не равно visual anonymization |
| Prompt injection | Входной текст/надписи на фото могут пытаться изменить инструкции; strict schema не подтверждает смысл. Нужны adversarial cases в R09, запреты/validator сохраняются |
| B retention | Temp artifacts удаляются after execution и startup cleanup; durable signed result хранится по retention, terminal 30 days/tombstone 90 по sample. Это не то же самое, что отсутствие хранения данных вообще |
| A originals | Immutable original media, derivative provenance и case lifecycle/backup. Не предлагать удалять originals как «dead code». Политика retention/backup остаётся отдельной; её нельзя ослаблять при смене API |
| Telemetry | Adapter metadata allowlist и sanitize_log_record сильнее raw dumps; executor generic exception strings могут быть чувствительны у нового плохого адаптера — отрицательные тесты нужны |
| OpenAI retention | `store=false` установлен; комментарий в A sample ошибочно обобщает его до «провайдер не хранит ответ». Account retention проверяется отдельно по [Data controls](https://developers.openai.com/api/docs/guides/your-data), R10 |

## 15. TEST GAPS

### Фактически выполнено

Среда: macOS, Python 3.12.14, pytest 8.4.2, Pydantic 2.13.5, Pillow 12.3.0. Optional OpenAI/Anthropic SDKs в базовом `.venv` отсутствуют, что ожидаемо для изолированной схемы зависимостей.

- Первый полный `scripts/test.sh all -q`: **1433 collected, 1419 passed, 14 failed**, 0 skipped; 212.12 s. Все 14 отказов — запрет bind локальных sockets в sandbox (`PermissionError: Operation not permitted`).
- Повтор только прошлых отказов (`--lf -q`) с разрешёнными локальными sockets: **14 passed**, 84 deselected в выбранных pytest modules, 0 failed; 7.85 s. Deselected — не новые untested cases: они уже прошли в первом запуске.
- Совокупный результат: все 1433 cases покрыты успешным выполнением при неизменном коде. **Не было одного единственного запуска с 1433 passed**, не скрывается исходный environmental fail.
- Одна Starlette deprecation warning; содержится в полных журналах.
- Оба safety reports: `git_tree_unchanged=true`, `real_cases_unchanged=true`, `production_state_unchanged=true`.
- Paid API calls=0. Нативные PDF/render и local process/mTLS integration входят в suite; сообщения MAX подменены тестовыми клиентами.
- Аудиторские probes отдельно от pytest подтвердили R01/R02/R03/R05. Их успешный exit означает успешное воспроизведение текущего поведения, а не исправление дефекта.

Журналы: [build/openai-migration-audit/pytest.log](/Users/Ouroboros/AUTOMATIZATION/build/openai-migration-audit/pytest.log), [build/openai-migration-audit/pytest-network-retry.log](/Users/Ouroboros/AUTOMATIZATION/build/openai-migration-audit/pytest-network-retry.log), [build/openai-migration-audit/junit-initial.xml](/Users/Ouroboros/AUTOMATIZATION/build/openai-migration-audit/junit-initial.xml), [build/openai-migration-audit/junit-network-retry.xml](/Users/Ouroboros/AUTOMATIZATION/build/openai-migration-audit/junit-network-retry.xml), [build/openai-migration-audit/safety-initial.json](/Users/Ouroboros/AUTOMATIZATION/build/openai-migration-audit/safety-initial.json), [build/openai-migration-audit/safety-network-retry.json](/Users/Ouroboros/AUTOMATIZATION/build/openai-migration-audit/safety-network-retry.json), [build/openai-migration-audit/probe.py](/Users/Ouroboros/AUTOMATIZATION/build/openai-migration-audit/probe.py), [build/openai-migration-audit/probes.json](/Users/Ouroboros/AUTOMATIZATION/build/openai-migration-audit/probes.json).

### Классификация существующих тестов

Категории пересекаются; pytest markers фактически `fast/integration/render/privacy`, а не все названия таблицы.

| Категория | Примеры / покрытие | Пробел |
|---|---|---|
| Unit | artifact fields, generation config, registry, normalizer, pricing/eval predicates, crop/refbook/domain | semantic token buckets, complete media set, ignored generation parameters |
| Integration | executor→storage, A→B Mock, SQLite/CAS/backup/delivery, dashboard | весь voice→transcript→LLM; native SDK serialization |
| Contract | request/result/envelope versions, tampering, schema, exact model provenance, A↔B mapping | profile digest, per-call settings, schema dialect evolution |
| Regression | recorded R2/R4/R5/R7/R8, nullable harvest_target, privacy, working JPEG, hypothesis order, name boundaries | свежий текущий corpus на обоих providers |
| Semantic | CHECK_EXTRACTION/CHECK_REASONING, unsupported claims, observed/absent/not_checked, deterministic transfers | полный per-image coverage, ground truth пикселей, adversarial instructions |
| E2E | MAX-shaped intake→Mock stages→publication→mocked sent; реальные локальные mTLS процессы и restart | текущий HEAD через настоящий OpenAI и реальную доставку |
| Live API | guarded `evals.live_openai` + historical evidence; файл `test_openai_live_eval.py` тестирует harness через fakes | название test-файла не означает live; bounded paired Anthropic/OpenAI runner и текущая physical acceptance |

Кандидаты на parameterization: provider contract success/refusal/truncation/usage, no SDK object leakage, no-secret metadata, timeout ambiguity, canonical media, preservation of validators. Wire payload, SDK exception shapes, provider-specific cached usage оставлять отдельными fixtures; нельзя параметризацией стереть реальные различия API.

### Canonical benchmark corpus

Использовать имеющийся eval framework; не создавать вторую независимую платформу. Предлагаемый пилот — **30–50 обезличенных реальных кейсов** с правом использования; точный объём/допуски утверждаются до оплаченного запуска. Это ориентир состава, не обещание статистической мощности. Существующие 10 synthetic/fixture stage cases оставить быстрым regression gate.

Стратифицировать: культуры/стадии, вредители/болезни/абиотический стресс/спелость, слабые и множественные изображения, несколько кадров одного slot, unknown slot, неподходящий/повреждённый материал, неполные counts, отсутствие scale/lab, competing diagnoses, stale/conflicting/unknown dates, региональная неопределённость, отсутствие refbook, nulls, несколько voice messages, image-text prompt injection, refusal и resource errors. Пары не обязаны иметь одинаковый latency/token budget — требуется документированный сопоставимый operational budget и фактические effective settings.

```text
Frozen sanitized case + manifest hash
  ├─ Anthropic profile ─ output / failures ─ canonical validators ─ metrics
  └─ OpenAI profile ─── output / failures ─ canonical validators ─ metrics
                           ↓
                 paired blinded agronomic review
```

Разделить два опыта:

1. **Stage-isolated:** одинаковые photos/intake для extraction; одинаковый validated reference extraction/score/cropcalc для reasoning. Измеряет вклад каждого этапа.
2. **Full cascade:** каждый provider использует собственный extraction, затем общий deterministic код и собственный reasoning. Ошибка первого прохода не маскируется эталонным extraction.

| Метрика | Как считать / источник |
|---|---|
| Schema compliance | Доля валидных первых completions среди всех planned cases; отдельно refusal/transport/incomplete |
| Semantic pass rate | Без ручных fixes и без ослабления CHECK; raw и normalized pass отдельно |
| Diagnostic relevance / alternatives | Blinded экспертная оценка по подтверждённым входам; эталон не является обязательной формулировкой |
| Evidence grounding / hallucination rate | Проверенные claims с refs; unsupported decisive claim — отдельный blocker, не прячется в среднем |
| Confidence calibration | Для случаев с подтверждённым ground truth — Brier/calibration bins; где истины нет, отдельно экспертная дисциплина uncertainty |
| Missing-data awareness | Recall критичных unknown/necessary follow-up, отсутствие fabricated values |
| Image interpretation quality | Ground truth per image/observation, omission и неверная привязка; учитывать непригодные кадры |
| Quality / safety | Существующая human rubric по 7 измерениям, все ≥4 и reviewer/evidence; safety blocker=0 |
| Latency | p50/p95 по стадиям и полному case, отдельно timeout/failure; не только surviving completions |
| Cost/case | Сумма всех оплаченных attempts, cache semantics исправлены, pricing snapshot/usage completeness; неизвестные значения явно null |
| Agronomist edits | Количество исправлений по классам факт/формулировка/дополнение/удаление; не смешивать стиль с диагностической ошибкой |

Acceptance: для deterministic gate schema+semantics 100% на обязательном корпусе; P0 дефекты=0, unsupported material claims и identity leaks=0; экспертные критерии соблюдены; OpenAI не хуже Anthropic по заранее выбранным обязательным метрикам. Для утверждения «качество выросло» нужны paired результаты и неопределённость оценки; небольшой pilot не доказывает превосходство на всех культурах. Timeout — NO_OUTPUT, не агрономическая оценка 0 и не исключённая строка. Live API success не снимает human pending.

## 16. DEAD CODE / DELETION CANDIDATES

**Подтверждённого неиспользуемого Anthropic runtime-кода нет. Автоматическое удаление не обосновано.**

| Candidate | Evidence / достижимость | Решение |
|---|---|---|
| Anthropic adapter/requirements/deployment/tests | Зарегистрирован в B `PROVIDERS`, есть loader/build/profile/unit tests | **Не dead code**; контролируемый rollback; удалять только M12 |
| Markdown fence compatibility | Executor вызывает для всех outputs; нужен для текстового Anthropic response, есть negative tests | **Не dead code**; сохранить и протоколировать |
| `StoredExtractionV2`, `StoredFrame`, legacy score adaptation | Используются A loaders/fixtures и historical accepted artifacts | **Не dead code**; не удалять compatibility без retention/migration proof |
| `media_meta` | Provider schema содержит optional nullable поле; prompt ошибочно говорит «удалено» | Не удалять вслепую; R10 согласует описание; future deprecation только с версией |
| `owner_test_openai_authorization` имена | Controller действительно читает и проверяет существующие signed records для обоих providers | Историческое имя, не мёртвый путь; rename только с compatibility |
| Screening/translation prompts | Нет executor registration, но используются manual RUNBOOK/validators/render flows | **Не dead code**; явно manual/optional |
| [template/zakluchenie_v1.html.j2](/Users/Ouroboros/AUTOMATIZATION/template/zakluchenie_v1.html.j2) | [template/render.py:99](/Users/Ouroboros/AUTOMATIZATION/template/render.py:99) выбирает при template version v1 | Не удалять по слову v1; fallback достигается явно |
| [experiments/visual-v2](/Users/Ouroboros/AUTOMATIZATION/experiments/visual-v2) | Fixtures используются regression/render/check scripts | Не удалить как «эксперимент»: есть тестовая достижимость |
| [template/case_sample.json](/Users/Ouroboros/AUTOMATIZATION/template/case_sample.json) | `test_legacy_case_sample_incompatibility_is_explicit` специально фиксирует несовместимость | Negative fixture, не production template; пометить назначение |
| [docs/archive](/Users/Ouroboros/AUTOMATIZATION/docs/archive), старые TASK/AUDIT | Не импортируются `PROMPT_REGISTRY`; historical evidence/reference | Candidate для навигации/архивации дубликатов, не удаления доказательств |
| provider-model IDs в исторических evidence/fixtures | Labels описывают реально зафиксированный опыт | Не обновлять поиском/заменой; новый run получает новое значение |

Доказательство будущего удаления: отсутствие runtime import/call/deployment/operator ссылки + обновлённый regression inventory + утверждённая history/rollback retention. Один repository search с нулём попаданий не доказывает отсутствие внешнего cron/manual caller.

## 17. TARGET ARCHITECTURE

```text
A: ingress → original media / transcript → deterministic minimized manifest
                    ↓
     canonical stage job + immutable profile ID/digest + idempotency
                    ↓ HMAC + mTLS
B: admission / durable claim / limits
                    ↓
         LLMProvider canonical request/input
            ↙                     ↘
   OpenAI Responses          Anthropic Messages
            ↘                     ↙
     canonical response + usage + execution disposition
                    ↓
        structure → order-only normalization → semantics → privacy
                    ↓
    signed result + content-free durable telemetry + config provenance
                    ↓
A: verification / local image binding → domain calculations → report
                    ↓
       exact approval policy → immutable delivery
```

Сохранить нынешнее разделение двух LLM-этапов, SCORE/CROPCALC, durable state, privacy, schema gates и publication. Модель получает только минимизированные inputs; никакой provider SDK syntax в domain. Capability differences остаются в адаптере/profile; одинаковая структура canonical response не означает искусственно одинаковую семантику billing.

Минимальное оправданное расширение wire — execution-profile binding и telemetry/provenance. Требуется версия, потому что текущие Pydantic wire models запрещают extra fields. Публичные domain schemas extraction/reasoning можно сохранить для первых исправлений. Большая унификация SDK helpers, новая БД, переписывание bot/UI и tools/agent framework для этой миграции не нужны.

## 18. MIGRATION PLAN

План после аудита; ни один этап ниже не запущен автоматически.

| Этап / dependencies | Objective / files affected | Implementation | Tests / acceptance criteria | Rollback |
|---|---|---|---|---|
| **M0 baseline/freeze**; нет | Зафиксировать HEAD, prompt/schema/profile, существующие evidence; audit/fixtures/deploy manifests | Сохранить этот отчёт, тестовые результаты, immutable old runs, список P0/P1; определить acceptance boundary с approval; проверка фактических A/B configs read-only в следующей работе | Совпадающие release/hash manifests; не подменять исторический опыт текущим; выбран scope owner-only/CLIENT | Документальный шаг, рабочий provider не меняется |
| **M1 input integrity**; M0 | R01/R02: media completeness и полный voice intake; CHECK_EXTRACTION/stages/owner workflow/transcribe | Manifest bijection, transcript completeness/hash/status; deterministic segments; fail до API при missing transcription | Падающие regression cases для missing/duplicate images/second voice → PASS после исправления; old valid fixtures PASS; без semantic fabrication | Revert code отдельно, новые неполные cases оставить blocked, не скрывать audio |
| **M2 canonical execution contracts**; M0, перед M3 | R03/R05: contracts/provider mapping/eval pricing | Profile digest и effective values, usage buckets, версии wire/telemetry; compatibility со старыми jobs | Drift, incompatible profile, token/cost synthetic tests; old signed results читаются; domains unchanged | Предыдущая wire version и pinned release; не продолжать новый job старым несовместимым worker |
| **M3 OpenAI adapter verification**; M1/M2 | R07; существующий openai_provider, optional CI profiles | Доработать текущий адаптер только по доказанным gaps; SDK+fake HTTP tests; exact response/request ID mapping | Completed/refusal/incomplete/429/5xx, retry count, images, store=false; current strict schema lint PASS | Adapter/profile version revert; Anthropic остаётся установлен отдельно |
| **M4 prompt/schema alignment**; M1/M2 | R10; два prompts/registry/docs | Точечные изменения media_meta/memory/cropcalc/geo; сохранить null/uncertainty правила; version/hash | Existing semantic regressions и adversarial cases; schema required/null agreement; не снижать validation | Предыдущие prompt bytes и registry hash, новые jobs отдельной версии |
| **M5 error/recovery audit gate**; M2/M3 | Executor/deadlines/durable jobs/network | Подтвердить failure layers/dispatch state; сохранить attempts=1, если scheduler не готов; R11 только при необходимости retry | Timeout, late result, provider outage, process death, reconciliation, duplicate/cancel, exhausted policy; ни одного blind rerun | Default one-attempt policy; reconcile existing ambiguous jobs |
| **M6 durable telemetry**; M2/M3 | R04/R05; B result/contracts/A store/evals | Per-attempt summary до temp cleanup, normalized hash proof, request IDs, costs/nulls | Temp deleted + restart → telemetry полна; PII/secret negative tests; provenance связывает exact input/output | Dual-read version strategy; не стирать новые records |
| **M7 fixed corpus / paired comparison**; M1/M3/M4/M6 | R09; eval framework/corpus/rubric | Corpus hash + profile manifest; stage isolated и cascade; blinded review; comparison guards | Невозможно сравнить mismatched cases молча; failures counted; per-dimension quality criteria и thresholds определены до live | Старый corpus сохраняется; новый результат не заменяет old run |
| **M8 shadow + production-like OpenAI smoke**; M5/M6/M7 | R08; owner route/deploy/evidence | Новый release/profile на isolated B; сначала ограниченный compile/media smoke, затем owner chain; shadow не публикует второй report | INPUT→MAX→A→B→OpenAI→оба validators→PDF→доставка с существующей exact approval policy; budget фиксирован, ручных JSON fixes=0; human quality gate | Остановить новые dispatches; сохранить evidence; reconcile pending, Anthropic по отдельному verified route |
| **M9 switch default route**; M8 accepted | R06; B profile registry/deploy, A neutral route binding | Atomic selection утверждённого profile; drain jobs; rollout сначала owner cohort; CLIENT отдельно по продуктовой политике | Readiness/profile/SDK/cert/keys/egress verified; successful canary; no unapproved audience/delivery expansion | Atomic route rollback только новых jobs; старые используют original profile/reconcile |
| **M10 rollback rehearsal**; до расширения M9 | R06/R08; rollback scripts/routes/state fixtures | OpenAI→Anthropic→OpenAI с независимыми completed/new/ambiguous jobs; restore/restart проверить до широкого switch | По одному inference на logical attempt; старый signed result остаётся доступен; no duplicate case/report/send; Anthropic реально usable | Последний принятый profile; не удалять оба environments |
| **M11 acceptance/soak**; M9/M10 | Production metrics/операционные docs | Наблюдать approved canary cohort, error/quality/cost distributions, retention; критерии остановки до rollout | P0/P1 closed, метрики не хуже установленного baseline, quality review завершён, drift/alerts работают | Утверждённый rollback profile, queue drain |
| **M12 Anthropic deprecation**; только после M11 и отдельного решения | adapter/deploy/dependency/docs | Удалить из default deployments, затем при необходимости удалить runtime code; historical evidence и parsers старых записей оставить | Search/import/deploy/rollback consumers учтены; regression PASS; согласована замена rollback | Сохранённый last-known-good release/backup; до закрытия окна rollback не удалять key/profile |

**Рекомендуемый следующий конкретный этап — M0: зафиксировать baseline этого аудита и карту обязательных R01–R10, затем отдельной задачей закрыть R01 проверками полного и уникального media manifest.** Это самая узкая обратимая кодовая правка с уже воспроизведённым отказом в гарантиях. R02 выполняется следующим независимым исправлением до live migration runs с voice.

### Exit criteria

Закрытие миграции требует одновременно: полный current-release путь с OpenAI; schema/semantic PASS без ручной правки JSON; правильная image/voice ассоциация; видимый след каждой допустимой нормализации; полная telemetry; failure/retry/restart proof; работоспособный rollback; подтверждённое неухудшение агрономического качества. Штатная exact approval не должна быть снята без отдельного изменения продуктовой политики. Если требуется буквально ноль ручных действий до MAX delivery, это дополнительное согласованное изменение, которого текущий код не реализует.

### Финальная сводка

```text
RESULT:
READY_WITH_BLOCKERS

PROVIDER_NEUTRALITY:
PARTIAL

OPENAI_MIGRATION_BLOCKERS:
10

P0:
2

P1:
8

ESTIMATED_SCOPE:
L

TOP_5_ACTIONS:
1. R01: полное и уникальное соответствие frames входному media manifest.
2. R02: полная, обязательная и проверяемая транскрипция voice перед extraction.
3. R03/R04/R05: effective profile, долговечная provenance и корректный usage/cost.
4. R06/R07/R10: согласованный route, реальный SDK и устранение prompt/schema противоречий.
5. R08/R09: новый E2E smoke, recovery/rollback и paired агрономический benchmark.

REPORT:
OPENAI_MIGRATION_AUDIT.md

NEXT_RECOMMENDED_STEP:
M0 — зафиксировать baseline аудита и scope; первая последующая кодовая задача — R01.
```

### Приложение: воспроизводимость

Артефакты в `build/` ignored и не входят в production release; для долговременной приёмки скопировать их в утверждённое audit-хранилище вместе с отчётом. В них нет real case contents или API keys.

Команды фактического baseline:

```sh
cd /Users/Ouroboros/AUTOMATIZATION
# RUNNER_TEMP находится внутри workspace и имеет mode 0700.
env RUNNER_TEMP=/Users/Ouroboros/AUTOMATIZATION/build/openai-migration-audit/runtime \
  PYTHONDONTWRITEBYTECODE=1 MAX_BOT_TOKEN=regression-fake-token \
  OWNER_USER_ID=900000099 OPENAI_API_KEY= ANTHROPIC_API_KEY= \
  ./scripts/test.sh all -q
# После environmental socket failures: тот же запуск с all --lf -q
# вне sandbox, только после разрешения на loopback sockets.
.venv/bin/python build/openai-migration-audit/probe.py
.venv/bin/python build/openai-migration-audit/inventory_scan.py
```

Не запускать эти probes на чужих реальных cases: они сами создают temporary fixture-only inputs. Перед будущим regression run рабочий отчёт должен быть уже сохранён; safety guard запрещает одновременное изменение tracked/untracked source во время тестов.

Контрольные SHA-256 скриптов, результатов и журналов: [build/openai-migration-audit/evidence-manifest.json](/Users/Ouroboros/AUTOMATIZATION/build/openai-migration-audit/evidence-manifest.json).
