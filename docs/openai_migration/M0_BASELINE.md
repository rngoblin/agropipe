# M0 BASELINE FREEZE

Дата: 2026-10-06. Репозиторий: `/Users/Ouroboros/AUTOMATIZATION`.

## Результат и границы

M0: PASS. Starting commit: `6a340b9d58d1fce2171e45ae5648c51119e2ddee`.

Перед записью этого документа `git status --short` содержал только `?? OPENAI_MIGRATION_AUDIT.md`: это ожидаемый отчёт предыдущего аудита в этой же задаче. Tracked files и index чистые. Никаких изменений пользователя не перезаписано.

Исходный документ: [OPENAI_MIGRATION_AUDIT.md](../../OPENAI_MIGRATION_AUDIT.md). Scope зафиксирован: только M0 и R01, затем STOP. R02–R10 не реализуются. Prompts, schemas, provider adapters/profiles, deployment и production не меняются. Реальные cases не используются в тестах. Freeze означает зафиксированный снимок, а не переключение runtime, tag или изменение конфигурации.

## Тестовый baseline

Аудит текущего commit в этой же задаче: 1433 теста, 1419 PASS при первом запуске, 14 отказов открытия loopback socket из-за sandbox; повтор этих 14 вне sandbox: 14 PASS, 84 deselected в выбранных модулях уже прошли первый запуск. В обоих запусках safety checks PASS. Это проверка данного checkout, не historical deployment evidence; актуальный runtime серверов не утверждается.

Доказательства: `build/openai-migration-audit/junit-initial.xml`, `junit-network-retry.xml`, `safety-initial.json`, `safety-network-retry.json`, `evidence-manifest.json`. Они локальные, ignored. После R01 выполняется новый полный suite; red/green и итог зафиксированы в M0_R01_DECISION_REPORT.md.

## Prompt, contract и profile hashes

SHA-256 файлов на момент freeze (только public tracked assets и audit; секреты не копируются):

| Файл | SHA-256 |
|---|---|
| `OPENAI_MIGRATION_AUDIT.md` | `60b4f25feb89f7cb9c8a72378a587ad3dbe941607c3daa34dac061c66a8db3c1` |
| `artifact_contracts.py` | `2d01a55fa34f4c5409326e6f2059035dc29ef23705ca3d5e4e81696caf246a1a` |
| `deploy/server-b/anthropic-test.env.example` | `5afe301b4d6171e546e7edfd89b983bfc0a583459df2a7a5fea43c698ff56685` |
| `deploy/server-b/openai-test.env.example` | `122c48e94aa331e241ddd4b9489f97a848252abe98eee0949d213aea3de498dd` |
| `deploy/server-b/server-b.env.example` | `06da414e2cf1f18e6149cd9029dfef8605191561bd3036835d214cadd6c7e093` |
| `extraction/EXTRACTION_2.0.md` | `3bed515a9f42b73c3b2b76f73ebc77e31303cb9e19564fc6a51d46baad4eb888` |
| `i18n/TRANSLATE_2.0.md` | `0fb49ddeaa3b0e4327bac75f60111c789aba4c64c99065ff3300db0947920a1f` |
| `llm_execution/contracts.py` | `6d3431c7ba4808f8451ce2ce4e1bf8ae49b65ae247da86ee9937622e6240ebbe` |
| `llm_execution/prompts.py` | `d35b712513ed08326d48851ba410521a8d02b6e97c2260a4056c18c9ba306c46` |
| `reasoning/REASONING_2.0.md` | `610bf4bb51fff3a37ceac1fa42394efd34d7e5f25bf3ff50b916781663bb9e8d` |
| `screening/SCREENING_1.0.md` | `dba2fd1f21d7ede64108223a4c84b77f8883ac6f0babce9ab02c3b82010c3c81` |
| `screening/TRANSLATE_SCREENING.md` | `128393393d99802eab55ae7153897b11571401925f441aaab72c81b2163003e1` |
| `server_boundary/b_service.py` | `9e43401ec0e5a42cb39125621aabe70a5f452299cde6ec203601dc5b7e1eb2f6` |
| `server_boundary/contracts.py` | `5fdd98ee45baf86a4925f3184c565061a92724f3618c64f87a73518cc31d6bdd` |

Hashes схем: canonical JSON, UTF-8, ensure_ascii=False, sort_keys=True, separators=(",", ":").

| Schema | SHA-256 |
|---|---|
| `extraction:pydantic` | `22434996f43086498d040cbe44ceacb9b016adbe21067c9af1ded42d1bf0ae2c` |
| `extraction:openai_strict` | `9275c866b3bc5172a3687dfdb1468025084185677404beaa6e8f04ee8d2ca45b` |
| `reasoning:pydantic` | `a00a4e3670f7f3b4b31a33a59eef70cea9223ba77dd2301ee8cc960fd172d18d` |
| `reasoning:openai_strict` | `c3cab8c53b992d96a9c07a536bdcc407b5617f45839f3c76cb12aeaa0a916f24` |

## Версии контрактов

- `artifact_contracts.py`: `agro.cropcalc/v1.0`, `agro.extraction/v2.0`, `agro.geo/v1.0`, `agro.outbound/v1.0`, `agro.outcome/v1.0`, `agro.reasoning/v2.0`, `agro.score/v1.0`, `agro.vegetation/v1.0`, `agro.weather/v1.0`.
- `llm_execution/contracts.py`: `agro.llm.attempt/v1.0`, `agro.llm.human_correction/v1.0`, `agro.llm.normalization/v1.0`, `agro.llm.request/v1.0`, `agro.llm.result/v1.0`.
- `server_boundary/contracts.py`: `agro.outbound-bundle/v1.0`, `agro.privacy-clearance-proof/v1.0`, `agro.privacy-clearance/v1.0`, `agro.privacy/v1.0`, `agro.remote_llm.a_event/v1.0`, `agro.remote_llm.a_mapping/v1.0`, `agro.remote_llm.a_output_binding/v1.0`, `agro.remote_llm.job/v1.1`, `agro.remote_llm.result/v1.0`, `agro.remote_llm.signed_envelope/v1.0`, `agro.result-privacy-failure/v1.0`.

Active prompts: extraction.v2 и reasoning.v2, оба version 2.0. Хеши содержания отдельно от версии.

## Provider profiles

Снимок локального кода и env.example, не фактическая конфигурация серверов:

| Provider | Profile | Model в example | Output cap EXTRACTION / REASONING | Effort |
|---|---|---|---|---|
| mock | default-mock | sanitized-fixture-v1 | mock | нет |
| openai | owner-test-openai | gpt-5.6-sol | 16000 / 16000 | medium / medium |
| anthropic | owner-test-anthropic | claude-opus-5 | 16000 / 48000 | low / high |

По умолчанию registry выбирает mock; provider/profile обязаны совпадать. Модели здесь зафиксированы как имеющиеся значения, не как новые рекомендации. Provider API keys не считываются и не копируются.

## Замороженный backlog аудита

| ID | Приоритет | Задача | Scope текущей работы |
|---|---|---|---|
| R01 | P0 | Полный и уникальный manifest изображений | реализовать |
| R02 | P0 | Не терять голосовой материал | не начинать |
| R03 | P1 | Эффективный профиль генерации должен быть воспроизводим | не начинать |
| R04 | P1 | Долговечная telemetry и след нормализации | не начинать |
| R05 | P1 | Нормализовать usage и стоимость | не начинать |
| R06 | P1 | Согласованный switch/rollback без provider logic в A | не начинать |
| R07 | P1 | Проверить pinned SDK и актуальную schema форму | не начинать |
| R08 | P1 | Новый полный smoke, recovery и rollback | не начинать |
| R09 | P1 | Сопоставимый A/B benchmark и приёмка качества | не начинать |
| R10 | P1 | Согласовать prompts и эксплуатационную документацию | не начинать |

Rollback R01: revert отдельного commit задачи; входные bytes, сохранённые accepted artifacts и публичные schema versions не мигрируют. Приёмка: T1–T8, common provider contract, legacy recovery и полный regression.
