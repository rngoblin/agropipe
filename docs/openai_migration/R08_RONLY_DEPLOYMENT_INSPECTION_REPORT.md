# R08-RONLY production preparation — inspection and STOP

2026-10-07. **Unknown drift не обнаружен. Deployment не начат: обнаружена release/authorization ambiguity, требующая отдельного решения.** Основание STOP — прямое условие пользователя: «При любом release/profile/authorization ambiguity — STOP».

## Восстановленное состояние

| Контур | Подтверждённое состояние |
| --- | --- |
| Repository | branch `main`; HEAD, origin/main и удалённый main/HEAD = `8a9049390ff1482eb6bde2c58e574f458bc3b118` |
| CI этого SHA | regression gate success, [run 37572254014](https://github.com/rngoblin/agropipe/actions/runs/37572254014) |
| RONLY candidate | module, tests, design и decision report всё ещё untracked; все четыре SHA-256 совпали с принятым offline evidence |
| Existing source | Все 601 файла совпали с принятой manifest локально, на isolated A и isolated B |
| Isolated A/B release | `8a9049390ff1482eb6bde2c58e574f458bc3b118`; RONLY в этих releases не установлен |
| A routes/active/bindings/audit | `5/1/3/6`; active `r08-cost-route-1`; logical table hashes неизменны |
| B jobs/attempts/telemetry | `3/3/4`; nonces/tombstones `0/0`; logical table hashes неизменны |
| Shared/customer B current | `/opt/agropipe/server-b/releases/7c1ef632eeb71e9687d02531d01b08d5fa0ffd2f` |
| Guarded R08 service/socket | inactive / active; unit, socket, runtime.env, catalog и guard hashes неизменны |
| Historical Call 1R | Все собранные case/evidence file hashes совпали с финальным RONLY snapshot |

CI success относится к текущему committed SHA, не к untracked RONLY candidate. Новый exact source/release SHA пока не создавался.

## Blocker 1: code pins не допускают новый exact release

В `server_boundary/reasoning_only.py` константы `RELEASE`, `ROUTE_SHA256` и проверки route/profile IDs привязаны к старому deployment. In-memory проверка показала: accepted старый route проходит; route с другим release/id отклоняется `_route()` до каких-либо записей/dispatch.

Простого commit принятого candidate недостаточно: новый release будет иметь иной SHA, а driver продолжит требовать старый. Подстановка собственного будущего commit SHA в файл, входящий в этот же commit, создаёт циклическую зависимость. Переписывание файла после release packaging нарушило бы exact source identity. Отключение проверки route/release неприемлемо.

Минимальный путь — вынести deployment-specific pins в отдельный immutable, аутентифицированный deployment acceptance manifest, создаваемый **после** получения финального source SHA. Он должен связывать exact release, hash driver/source manifest, новый полный route body/digest, profile ID/digest, isolated scope и signer. Driver проверяет этот manifest и runtime/source identity; отсутствие, подмена, старый release, другой route/stage/profile должны давать fail-closed. Это изменение механизма доверия ещё не реализовано и не считается автоматически принятым.

## Profile identity: release сам по себе не меняет ExecutionProfile

Pure offline calculation без SDK client/network подтвердил:

- OpenAI adapter digest: `sha256:25207fca1c37dcc4f036f92191d22bb0e6222fcc01cb77bf301b373836970d73`, неизменён.
- При прежнем `profile_id=r08-cost-profile-1` весь Reasoning ExecutionProfile и digest сохраняются: `sha256:08711712520a133a24be602ed60fe6fa76e825cba05f48145af4e1cfbaef37e0`.
- `release` входит в R06 route identity, но отсутствует в ExecutionProfile. Новый release требует нового route body/digest и нового route ID из-за immutable RouteStore; сам по себе он не требует нового profile ID.
- Если отдельно выбрать новый profile ID, он изменит profile digest. Такой digest надо вычислить после выбора ID, а не брать из прежних offline candidates.

Для минимального alignment предлагается сохранить accepted profile ID/digest при полностью равных adapter/settings и создать новый route ID/body для нового SHA. Старый `r08-cost-route-1`, как и `r08-route-1`, остаётся immutable. Это предложенный план, не установленный route.

## Blocker 2: заранее выпущенная capability может стать невосстановимой

Текущая authorization действует 960–3600 секунд; dispatch требует минимум 960 секунд остатка. Максимальное окно отправки после выдачи — **2640 секунд (44 минуты)**. Authorization, job TTL и binding связаны; renewal/reset отсутствуют, замена authorization запрещена.

Следующий этап запланирован отдельно: fresh cost gate и отдельное разрешение на один dispatch. Его время не известно. Выпуск production authorization/job сейчас может оставить immutable expired state до следующего этапа. Изменять TTL, переиздавать authorization, удалять state или создавать новую identity для обхода этого ограничения нельзя без отдельного дизайна и проверки invariants. Guard предотвращает inference, но не решает этот lifecycle conflict.

Минимальное предложение: в этом deployment этапе подготовить release, derived inputs, validated inspect и immutable preparation evidence; **отложить production authorization/job/binding до fresh cost gate и отдельного разрешения**, сохранив текущую одноразовую capability. Если production job должен существовать уже сейчас, нужен отдельный двухфазный design: immutable preparation и позже fresh одноразовый dispatch permit с согласованными TTL/replay rules. Это более широкое изменение; автоматически оно не выполнено.

## Минимальный план после отдельного решения

1. Принять решение о deployment manifest и моменте выдачи authorization. RED на release substitution, manifest tamper, scope drift и выбранный lifecycle; minimal implementation; GREEN и regression. Provider/model/prompts/schemas/settings/SDK/retries не трогать.
2. Включить RONLY source/tests/design/decision docs через обычный source review/commit/CI процесс. Получить и проверить **финальный** exact SHA и CI именно этого SHA. Сформировать deployment manifest после фиксации SHA.
3. Создать новый immutable isolated A/B release, совместимые environments/config/catalog и новые R06 route projections. Новые route bodies содержат новый SHA; прошлые bodies/bindings не переписывать. Сохранить no-dispatch guard на 8445 и customer/legacy state. Подтвердить profile diff по полям, а не предположением.
4. Штатными функциями подготовить на реальном Call 1R только детерминированные derived artifacts и сверить с accepted hashes. Выполнить настоящий RONLY inspect с новым manifest/route. Никаких weather/geo догадок.
5. Проверить idempotency/crash/anti-Extraction/anti-redispatch на scratch-копии production preparation state, не вызывая dispatch на живом case и не расходуя его latch. Production authorization/job — только согласно отдельно принятому решению из пункта 1.
6. Cold/warm mTLS readiness исключительно через проверенный zero-dispatch path при guard ON; compatibility/rollback proof и финальные hashes/counters. Decision report → STOP. Live Reasoning и R09 запрещены.

## Действия этой inspection

Только read-only repository/GitHub/A/B inspection и pure local diagnostic profile/route checks. Записаны новые локальные inspection evidence и этот отчёт. Product source, git index/commits/remote branches, A/B runtime/config/state и historical artifacts не изменялись. Readiness/service activation не выполнялись. Production authorization/job/binding не создавались.

Provider requests = **0**; model-list/auth probes = **0**; SDK client создан = **false**. Исторические live totals сохраняются **OpenAI 1 / Anthropic 0 / Reasoning 0** по принятому baseline и неизменному durable state. Provider account API для reconciliation не вызывался.

Evidence: `build/r08-ronly-deployment-inspection/current-{A,B}.json`, `source-{A,B}.json`, `deployment-blockers-proof.json`, `inspection-summary.json`, `evidence-sha256.json`.

**STOP до решения по deployment trust manifest и authorization lifecycle.** Offline RONLY PASS сохраняет свою ограниченную область; production deployment PASS не заявляется.
