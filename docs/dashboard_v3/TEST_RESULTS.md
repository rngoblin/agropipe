# Dashboard v3 – результаты проверки

## Scope

Проверяется repository-only реализация на ветке `dev/dashboard-case-control`. Реальные `cases/`, Server A, Server B, MAX и внешние API не используются. Все test cases создаются во временных каталогах.

## Targeted suites

Рабочий набор после реализации:

```text
tests/test_dashboard_case_control.py
tests/test_dashboard_control_plane.py
tests/test_dashboard_privacy_clearance.py
```

Покрыты:

* отсутствие arbitrary technical-status route;
* automatic derived `READY_TO_SEND`;
* missing approval;
* stale remote privacy clearance;
* hold и resume;
* archived send block;
* archive exclusion и restore;
* exact backend readiness recomputation;
* stale form и double submit;
* TEST deletion transaction;
* CLIENT policy block;
* mutation, sending и ambiguity deletion guards;
* crash after trash move;
* non-sensitive tombstone;
* append-only notes;
* audit lifecycle;
* authenticated read-only refresh;
* session expiry;
* прежние approval, privacy и delivery ambiguity contracts.

Финальный targeted результат:

```text
45 passed, 1 warning
```

Warning является существующим `StarletteDeprecationWarning` о совместимости `httpx` и `starlette.testclient`. Ошибок и skipped tests нет.

## Full regression

Команда:

```text
./scripts/test.sh all -q
```

Результат:

```text
463 passed, 1 warning in 40.96s
```

В первый запуск sandbox блокировал локальные loopback sockets. После выдачи turn-scoped network permission тот же suite прошёл полностью. Тесты использовали только временные local mTLS listeners на `127.0.0.1`; внешние API не вызывались.

## Static checks

Выполнено:

* Python compilation для изменённых modules;
* `git diff` whitespace validation;
* no tracked production case changes;
* baseline refs unchanged;
* full hermetic regression – PASS.

## Physical validation

Не выполнялась и не входит в этот этап. Server B остаётся `NOT_CONFIGURED`. OpenAI и Anthropic не подключались. MAX delivery не вызывался.
