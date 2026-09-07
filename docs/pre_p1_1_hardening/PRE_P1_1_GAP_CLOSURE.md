# Pre-P1.1 gap closure

## Scope

Этот этап закрывает findings H1, H2, M1–M6 и L2–L5 до подключения
реального provider и физического разделения Server A и Server B. Проверка
выполнена только на уровне репозитория и hermetic/loopback тестов. Production
и второй сервер не изменялись и не проверялись.

## Changes

### Ingress recovery

Операторский requeue разрешён только из `failed_terminal`. Переход выполняется
durable CAS с ожидаемым state token, сохраняет исходные event identity и
payload hash, добавляет retry metadata и историю причины отказа. Pending,
running, processed, конфликтующие и устаревшие операции отклоняются.

### Dashboard mutation and audit

Каждая mutation имеет стабильный action ID и lifecycle `started` → `completed`
или `failed_before_mutation`. Ошибка записи audit до mutation блокирует
изменение. Если состояние изменилось, но completion-запись не удалась,
возвращается отдельный результат `STATE_CHANGED_AUDIT_COMPLETION_FAILED`;
он не маскируется под обычную ошибку и не предлагает слепой повтор.

Audit JSONL сохранил append-only hash chain. Startup полностью проверяет
историю и sidecar checkpoint. После успешной проверки append использует
верифицированный tail за O(1) относительно длины истории. Повреждённый
checkpoint, историческая подмена, перестановка, удаление, мусор и обрыв
записи закрывают mutation fail closed. Crash после durable log append и до
checkpoint безопасно восстанавливается на restart. Есть диагностический
порог размера; rotation оставлена отдельной ops-задачей.

### A↔B boundary and executor

Nonce хранится в durable SQLite ledger по `(direction, nonce)`. Первый envelope
получает `pending`, после устойчивого результата – `accepted`. Exact retry
разрешён и возвращает уже сохранённый результат. Тот же nonce с другими
envelope bytes отклоняется как `REPLAY_REJECTED`. Защита переживает restart,
смена key ID не сбрасывает nonce namespace, а cleanup учитывает expiry и clock
skew. WAL инициализируется один раз под межпроцессной блокировкой.

Provider outcome теперь имеет независимый disposition:

* `success` – результат принят;
* `safe_retryable` – подтверждено, что исполнение не началось;
* `ambiguous` – provider мог начать или завершить исполнение;
* `terminal` – автоматический повтор запрещён.

Timeout и exception после provider call становятся `ambiguous` и никогда не
повторяются автоматически, включая restart. Только явно безопасный rate limit
может перейти к новой попытке. Provider получает стабильный idempotency key.

Logical `create_job` на Server A вычисляется из opaque A-only case operation
identity, case revision, stage, prompt, sanitized artifacts/media, schema,
generation и attempt. Duplicate и concurrent create возвращают один durable
job; изменение revision, prompt или sanitized payload создаёт новый job.
Client identity в logical material и wire payload отсутствует.

### Privacy

Один recursive validator проверяет строки, dict/list, Pydantic dump и все
JSON artifacts. Он блокирует client/MAX identity, контакты, farm/field,
operator/webhook metadata, secrets, абсолютные пути, исходные имена файлов,
GPS/coordinates и EXIF metadata, включая camel-case ключи. Один и тот же gate
работает до serialization на A и после verify на B; проверка перед provider
сохранена. Нормальные агрономические тексты и canonical media metadata проходят.

Legacy `outbound.build_package()` сохранён, но manifest теперь выдаёт только
`media_NNN.jpg`; исходные filenames не сериализуются. Production A↔B path
остаётся в `server_boundary`.

### State publication and Server B configuration

`build_case.py` фиксирует SHA-256 текущего target до чтения/сборки и публикует
через существующий atomic CAS layer. Concurrent target mutation вызывает
`AtomicWriteConflict`; новый writer state остаётся целым, partial files не
возникают, оператору предлагается повторить build с новой revision.

Server B `check-config` валидирует известный env path, owner/readability и
secret mode, строгий private-key mode, безопасную запись public certificate/CA,
private state directories, database file и неожиданные symlink. Public cert и
CA с mode `0644` разрешены; group/world writable отклоняются. Env, private key
и database требуют отсутствия group/world access, state directories – `0700`.

## Findings closure matrix

| Finding | Before | After | Evidence |
|---|---|---|---|
| H1 | OPEN | CLOSED | Durable requeue CAS и ingress restart/concurrency tests |
| H2 | OPEN | CLOSED | Audit lifecycle, completion-failure и stale-retry tests |
| M1 | OPEN | CLOSED | SQLite nonce ledger, replay/restart/conflict tests |
| M2 | OPEN | CLOSED | Execution disposition и ambiguity/retry/restart tests |
| M3 | OPEN | CLOSED | Recursive A/B privacy matrix и benign fixtures |
| M4 | OPEN | CLOSED | Verified checkpoint/tail, O(1) append и tamper/crash tests |
| M5 | OPEN | CLOSED | Семь независимых audit-chain tamper scenarios |
| M6 | OPEN | CLOSED | `build_case` CAS и concurrent mutation tests |
| L2 | OPEN | CLOSED | Env/private-key permission и symlink tests |
| L3 | OPEN | CLOSED | Public TLS/state/database mode и symlink tests |
| L4 | OPEN | CLOSED | Logical duplicate/revision/prompt/concurrency tests |
| L5 | OPEN | CLOSED | Canonical legacy media manifest test |

## Tests

Исходный baseline до изменений:

```text
./scripts/test.sh all -q
260 passed
```

Targeted boundary/executor/privacy:

```text
.venv/bin/python -m pytest -q tests/test_llm_execution.py tests/test_server_boundary.py tests/test_server_boundary_network.py tests/test_boundary_replay_hardening.py tests/test_boundary_privacy_hardening.py
121 passed in 7.40s
```

Targeted CAS/config:

```text
.venv/bin/python -m pytest -q tests/test_build_case_cas.py tests/test_server_b_staging.py
28 passed in 0.50s
```

Full regression:

```text
./scripts/test.sh all -q
327 passed, 1 warning in 41.25s
```

Предупреждение – предсуществующая Starlette deprecation для TestClient/httpx;
ошибок нет.

Отдельный adversarial-набор:

```text
.venv/bin/python -m pytest -q tests/test_webhook_ingress.py::test_operator_requeue_preserves_identity_and_survives_restart tests/test_webhook_ingress.py::test_operator_requeue_rejects_stale_illegal_and_conflicting_events tests/test_webhook_ingress.py::test_concurrent_operator_requeue_has_one_cas_winner tests/test_dashboard_control_plane.py::test_audit_start_failure_blocks_mutation tests/test_dashboard_control_plane.py::test_state_change_with_audit_completion_failure_is_not_generic_failure tests/test_dashboard_control_plane.py::test_corrupt_audit_chain_blocks_dashboard_mutation_but_diagnostics_render tests/test_dashboard_audit_hardening.py tests/test_boundary_replay_hardening.py tests/test_server_boundary.py::test_duplicate_job_returns_same_result_without_second_execution tests/test_server_boundary.py::test_reused_idempotency_key_with_different_request_is_rejected tests/test_server_boundary.py::test_same_nonce_with_modified_job_is_replay_rejected tests/test_server_boundary.py::test_concurrent_logical_create_has_one_job_and_recovers_after_restart tests/test_llm_execution.py::test_retry_creates_a_new_attempt_and_preserves_the_old_one tests/test_llm_execution.py::test_ambiguous_provider_outcome_never_auto_retries_even_after_restart tests/test_boundary_privacy_hardening.py tests/test_build_case_cas.py
50 passed, 1 warning in 0.98s
```

Обязательный repository search:

```text
grep -RniE 'OPENAI_API_KEY|api\.openai\.com|AsyncOpenAI|OpenAI\(|responses\.create|chat\.completions' --exclude-dir=.git .
```

Классификация совпадений:

* docs – `PROJECT_CONTEXT.md` и `docs/server_a_audit/05_SECURITY_AND_NETWORK.md`;
* tests/guards – boundary и staging guard tests;
* third-party local environment – OpenAI compatibility examples внутри
  предсуществующего `.venv/.../huggingface_hub`;
* application runtime – совпадений нет.

`openai` и `anthropic` как Python packages в `.venv` не установлены. Отдельный
`requirements-server-b.txt` содержит только Pillow, Pydantic и PyYAML;
`huggingface_hub` из общей локальной development environment туда не входит.

## Deferred to P1.1 or operations

* физическое provisioning и two-host verification;
* реальный OpenAI adapter и live provider calls;
* TLS/HMAC generation, rotation и production secret provisioning;
* private route, firewall и Server B health endpoint;
* безопасная audit rotation/archival policy;
* ранее исключённые L7, L8 и L9;
* production deployment и production-state verification.

## Jurisdiction invariant

Server A remains provider-blind. Server B remains Mock-only. No OpenAI
dependency or live external API call was introduced. Это repository/hermetic
verification, не production verification.
