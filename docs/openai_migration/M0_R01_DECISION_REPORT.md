# M0 + R01 DECISION REPORT

Дата: 2026-10-06. Scope: M0 baseline freeze и R01 media manifest integrity.

## RESULT

DONE. M0: PASS. R01: PASS. P0_CLOSED: R01. R02: NOT STARTED.

## BASELINE

Starting commit: `6a340b9d58d1fce2171e45ae5648c51119e2ddee`.

До работы tracked files и index были чистыми; единственный untracked файл `OPENAI_MIGRATION_AUDIT.md` был результатом предыдущего аудита этой же задачи. Его bytes сохранены без изменений и включены в M0 как исходный документ.

[Замороженный baseline](M0_BASELINE.md) содержит SHA-256 пяти prompts, schema/contract source files, сериализованных Pydantic/strict schemas, provider registry и трёх публичных env.example, версии контрактов и backlog R01–R10. Все 14 зафиксированных файлов сохранили исходные hashes после R01. Схемы результатов и wire versions не менялись.

Test baseline того же commit: 1433 теста прошли с учётом отдельного повторного запуска 14 сетевых тестов после запрета loopback sockets sandbox. Это локальная проверка checkout, не утверждение о текущих серверах.

Final working tree: изменения этой задачи сохранены одним локальным commit по workflow `CLAUDE.md`; после commit `git status --short` пуст. Push не выполнялся. Финальный commit определяется через `git log -1 --format=%H -- docs/openai_migration/M0_R01_DECISION_REPORT.md`; собственный SHA не включён в содержимое commit.

## ROOT CAUSE

`CHECK_EXTRACTION.check` проверял существование каждого возвращённого файла и отдельные observation↔slot связи. При `photos_present=true` требовался хотя бы один frame. Обратного сравнения с полным списком входных имён и проверки кратности имён не было. Поэтому непривязанный к observation `ruler.jpg`/`frame.jpg` исчезал без ошибки, а один frame мог быть возвращён дважды.

Статическая Pydantic schema описывает отдельный frame, но не знает конкретный manifest запроса. Проверка slot не равна проверке identity: два разных изображения одного slot допустимы.

## IMPLEMENTATION

| Файл / функция | Было | Стало |
|---|---|---|
| `extraction/CHECK_EXTRACTION.py`, `check` | Проверка существования файлов без полного bijection | Optional keyword `expected_media_filenames`; Counter обоих списков, reject duplicate input/output names, missing и unknown filenames. При переданном manifest политика действует независимо от `usable` и `photos_present`. Ошибки возвращаются без изменения payload. |
| `llm_execution/stages.py`, `validate_semantics` | Временная materialization входов и обычный file checker | По умолчанию передаёт точный tuple имён из `ProviderInputs.ordered_media`, а не выводит полный ожидаемый список из произвольной папки. Один путь для OpenAI, Anthropic и Mock, включая executor на B и первичную приёмку на A. |
| `server_boundary/server_a.py`, `_recover_accepted_output` и вложенная `verify_existing` | Повторная semantic validation уже принятого результата | Явно сохраняют прежнюю completeness policy только для durable accepted results после проверки request binding, signatures/checksums и hashes. Первичная `accept_result` остаётся strict по умолчанию. |
| `tests/test_r01_media_manifest.py` | Нет проверок полного manifest | 33 hermetic сценария: T1–T8, общий provider contract, A-side signed adversarial result, legacy recovery и дополнительный input frame. |
| `tests/test_llm_execution.py`, `_extraction_case` | Копировал все 10 фото общей папки к Mock corn fixture с 6 frames | Копирует ровно файлы corn fixture. Assertions и назначение существующих тестов не менялись. Отдельный новый негативный тест доказывает отклонение лишнего переданного кадра. |

`artifact_contracts.py` не изменялся: input-dependent invariant проверяется semantic layer. Provider adapters, prompts и reasoning не менялись. Frame ordering не нормализуется: исходный порядок принимается при сохранённых identities; существующая нормализация EXTRACTION возвращает detached copy и `provenance=None`, поскольку преобразования нет. Все observation refs, hashes входных bytes и поля frames сохраняются.

Никаких auto-repair: validator не добавляет frame, не удаляет duplicate, не придумывает usable/observations и не вызывает LLM повторно. Invalid output возвращает `INVALID_OUTPUT / semantic_validation`, не публикует `extraction.json`; тесты задают retry budget 3 и подтверждают ровно один provider вызов.

## TEST EVIDENCE

Сначала добавлены тесты, затем изменён production code. Первый запуск на старом validator: **14 failed, 17 passed**. Девять падений относятся к missing/duplicate в трёх providers, три к первичной A-side приёмке подписанного результата, два к различию старой/новой policy при legacy recovery. Неизвестные имена уже отклонялись старым кодом.

После исправления: **31 passed** в первом targeted R01 запуске. После обнаружения несогласованной fixture добавлены ещё два сценария; итоговый R01 набор содержит **33 passing tests**.

Mutation proof после исправления: test-only pytest plugin в ignored `build/m0-r01/r01_disabled.py` отключил передачу ожидаемого manifest только в процессе тестов. Девять missing/duplicate provider tests снова упали, 22 deselected. Production files при mutation run не переписывались. Обычные последующие запуски не загружают этот plugin.

| ID | Тест / сценарий | Ожидание для output | Фактический результат | Проверка |
|---|---|---|---|---|
| T1 | `test_t1_t7_provider_manifest_contract[baseline-*]` | PASS | Полный manifest принят, сохранён без изменений, 3 providers | PASS |
| T2 | `...[missing_ruler-*]`, `...[missing_frame-*]` | FAIL | Semantic rejection, artifact не опубликован, 6 сценариев | PASS |
| T3 | `...[duplicate-*]` | FAIL | Duplicate rejected, без deduplication, 3 providers | PASS |
| T4 | `...[unknown-*]` | FAIL | Неизвестный `media_099.jpg` отклонён, 3 providers | PASS |
| T5 | `...[unusable-*]` | PASS | Переданный frame сохранён с `usable=false`, 3 providers | PASS |
| T6 | `...[same_slot-*]` | PASS | Два разных имени с одним slot сохраняют отдельные identities, 3 providers | PASS |
| T7 | `...[permutation-*]` | PASS | Переставленный список сохраняется точно; refs/поля неизменны, input bytes hashes неизменны; transformations нет | PASS |
| T8 | `test_t8_local_canonical_local_roundtrip_and_recovery` | PASS | Numeric и slot-based local names проходят A→canonical B→local A, durable mapping/output hashes проверены, replay без вызова provider | PASS |

Дополнительно:

- `test_a_rejects_new_signed_incomplete_or_duplicate_result`: три coherently signed ответа отклонены A независимо от проверок B; accepted result не записан.
- `test_preexisting_accepted_artifact_recovers_without_new_policy`: два synthetic historical accepted artifacts (missing/duplicate) восстанавливаются после restart; повторная приёмка не меняет bytes и durable accepted result. Тот же payload как новый output отвергается strict validation.
- `test_additional_transmitted_image_cannot_be_hidden_by_evidence_flag`: дополнительное переданное фото нельзя скрыть ни `photos_present=true`, ни `photos_present=false`.

OpenAI/Anthropic tests используют реальные adapter classes с fake SDK clients и синтетическими ответами; SDK/network/API account не вызываются. HMAC keys в boundary tests синтетические.

## REGRESSION

Первый related suite: **8 failed, 346 passed**. Все восемь падений вызваны одним helper: 10 input frames против 6 returned frames. Это обнаруженная несогласованность тестового success fixture, а не environmental failure. Assertions не ослаблялись; входы helper согласованы с его corn fixture. Initial failure log сохранён.

После исправления helper: **356 passed**. В набор входят R01, extraction, artifact contracts, semantic hardening, executor, OpenAI/Anthropic adapters, boundary/media/privacy/replay/network и nullable/observation regressions.

Полный suite: **1466 passed, 0 failed, 0 errors, 0 skipped, 1 warning, 206.67 s**. Warning существовал до R01: `StarletteDeprecationWarning` о test client/httpx. Dependency upgrades не выполнялись.

Команда полного запуска:

```sh
env RUNNER_TEMP=/Users/Ouroboros/AUTOMATIZATION/build/m0-r01/runtime \
  PYTHONDONTWRITEBYTECODE=1 MAX_BOT_TOKEN=regression-fake-token \
  OWNER_USER_ID=900000099 OPENAI_API_KEY= ANTHROPIC_API_KEY= \
  ./scripts/test.sh all -q
```

Safety во всех шести запусках (red, green, mutation, initial related, final related, full): `git_tree_unchanged=true`, `real_cases_unchanged=true`, `production_state_unchanged=true`. Документы результата сохранены после завершения тестов, не во время снимка.

Исходные журналы и JUnit XML: `build/m0-r01/`. Они ignored; ключевые результаты и hashes сохранены ниже, чтобы отчёт не зависел только от временного test output.

| Evidence | SHA-256 |
|---|---|
| `baseline.json` | `b49912f2cac8b85dafcb5fe4599d3118b20d8356f4f18dd85348c25a21503e1b` |
| `red.log` | `49bddff12e4ffa84b7e67412f3b275416c1e5f921ed04ce2fca606f32f852913` |
| `red.xml` | `828a062ae63cb8ea5a1e92bffe957781cddcd7bfd61ddd0a7dcb943e3d1a8b8d` |
| `red-safety.json` | `a1657a6e3f9c4d8e01b4ffc09b98b7b4065598d99ab1290a6f1e70736bf6f59b` |
| `green.log` | `e11415867f78dc0ad9e67b8b03da8350ccc75255f9c335855406c583f08e48d3` |
| `green.xml` | `6f27a751c2f2520cb6edd09de201b4634a8fdae1a3b53ad7c63af7c029ac5756` |
| `green-safety.json` | `f417639f9d09d819b759ea8b4a95ac9b17006f6007c898f2f12fd666bb9b567d` |
| `r01_disabled.py` | `6f825339f5db7c6717dbb1513fd82521c790f3d827d2698d99c2980f16fb018c` |
| `mutation.log` | `6233af87593d42f17b4b03aa9b7fd0399fa7b3889f2682f16963a61612d387cd` |
| `mutation.xml` | `63c870f47b1d3754cfa425ea4732fe8eef3594319dca6d912e21d98cc4476d07` |
| `mutation-safety.json` | `f417639f9d09d819b759ea8b4a95ac9b17006f6007c898f2f12fd666bb9b567d` |
| `targeted-initial.log` | `6096d17e861feb522f8308b49db5c554fb39ece086e662fb290c1d68ed4b78ab` |
| `targeted-initial.xml` | `721ac986b2cbd53560fd3091b0ec46a85e9caaec6a318d9417e4f19c13884b56` |
| `targeted-initial-safety.json` | `f417639f9d09d819b759ea8b4a95ac9b17006f6007c898f2f12fd666bb9b567d` |
| `targeted.log` | `2838fec91e267f16e54ffc2ae285725fe31d03f1d8d8f664c7f398e60c5e99f5` |
| `targeted.xml` | `500036227e889e990149f680d686e252feb1cb5c90b5754f9444cf170c9cff9d` |
| `targeted-safety.json` | `09fce4657060366441ad786939104c7d1fe08c81be594342d8fbf2db9458b4eb` |
| `full.log` | `c0263f552e79484a49b3ca6fe8430cbc3b68745723af24dd19c77b172cbbc44e` |
| `full.xml` | `7976a4cddecffbba972fc69a91e42a9ca3c7eb769540df4afdb1fe980b577b19` |
| `full-safety.json` | `09fce4657060366441ad786939104c7d1fe08c81be594342d8fbf2db9458b4eb` |

## COMPATIBILITY

Tightening применяется по умолчанию к новым provider outputs через canonical execution path и к first-time A acceptance. Политика исключается только внутри recovery уже записанного accepted result. Caller не получает provider-specific переключателя и не может выбрать legacy policy через wire request.

Обычный `check(path)` и `load_extraction(path)` сохраняют историческую file-reader семантику. Дополнительная публичная schema version не нужна: форма payload неизменна, контекст приёмки уже различает новое исполнение и durable acceptance. Нельзя использовать исторический file reader вместо canonical new-output validation.

Historical artifacts не мигрировали и не переписывались. Synthetic recovery test отдельно подтверждает сохранность content bytes и accepted-result record; при первом recovery создаётся отсутствующая authoritative projection по существующему механизму. Checksums, fresh-input checks, unknown-file checks и observation refs не отключаются.

## SAFETY

```text
paid_api_calls = 0
production_changes = 0
real_cases_modified = 0
messages_sent = 0
```

SSH, Server A/B production, systemd, firewall, WireGuard, mTLS, deployment и provider switch не использовались. Реальные API keys не передавались; в test commands provider key env пустые, MAX token синтетический. Полный suite работает с временными fixture-only cases; loopback network tests локальные. Test safety snapshots сравнивают cases, protected production paths и git workspace до/после.

## DIFF SUMMARY

- `OPENAI_MIGRATION_AUDIT.md`: исходный ранее untracked audit включён без изменения bytes для M0 freeze.
- `docs/openai_migration/M0_BASELINE.md`: commit, hashes, versions, profiles, test baseline и зафиксированный scope.
- `docs/openai_migration/M0_R01_DECISION_REPORT.md`: решения, доказательства и stop condition.
- Три production modules и два test modules: точные изменения в IMPLEMENTATION.

Полный patch и stat доступны локально в `build/m0-r01/final.patch` и `final-stat.txt`; ignored evidence не является production data. `git diff --check` проходит. Зависимости не менялись.

## REMAINING RISKS

- Bijection доказывает наличие frame records, но не качество анализа пикселей и evidence grounding. Оценка качества остаётся задачей R09; R01 не выдаёт её за решённую.
- Исторический file-reader/recovery намеренно допускает прежний неполный manifest. Новые внешние callers должны использовать canonical validation, а не legacy reader.
- `observations.frames` по-прежнему содержит slots; schema redesign per-image evidence refs не входит в R01. Существующие проверки observation↔frame references сохранены.
- R02 остаётся открытым P0; остальные R03–R10 также не выполнены. Готовность production OpenAI switch этим отчётом не утверждается.

## NEXT STEP

R02 – autonomous voice transcription integrity.

R02 НЕ НАЧАТ. После M0/R01 работа остановлена.
