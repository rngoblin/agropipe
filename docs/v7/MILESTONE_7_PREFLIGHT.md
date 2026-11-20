> 2026-11-20 superseding correction: local 70 RUB authorization and accepted
> external overspend risk are now represented by case-authority/v2. Provider key
> budget is OWNER_REPORTED; provider hard cap remains NOT_VERIFIED and is not a
> mandatory gate for this explicitly accepted scope. Atomic budgets, UNKNOWN and
> default HOLD remain enforced. See [current evidence, tests and exact invocation](MILESTONE_7_LIVE_RESULT.md).
> Historical verified-cap/missing-approval statements below do not apply to v2.

# AGROSCAN v7 — Milestone 7 preflight

Дата: 19 ноября 2026, Asia/Yekaterinburg. Source baseline: `259a91c`.
**Итог final remediation: NO-GO только по непроверенным настройкам аккаунта/финансовому bound и provider-side logging/privacy.**
Локальный бюджет и защита credentials проверены; backup именно live-canary создан
и восстановлен. Платных вызовов не было, authority не выдавалась. Формулировка
PREFLIGHT GO — AWAITING OWNER AUTHORIZATION пока не обоснована.
Authority, рабочая canary DB и immutable probe history не изменены. В исходниках
v7 исправлены пути diagnostic redaction и добавлены восемь regression tests.
Чтение source DB — mode=ro; backup — SQLite online backup, restore — изолированный
temporary directory. Операционные копии не включены в git; отчёт и код коммитятся
отдельно от этих артефактов. Production v6.6 не затрагивался.

## 1. Модель, тариф и стоимость

Подготовленный профиль: ProxyAPI, `qwen/qwen4-max`,
`https://api.proxyapi.ru/v1/chat/completions`. Модель, endpoint и ставки совпадают
с текущей [официальной карточкой](https://proxyapi.ru/models/qwen/qwen4-max):
300 RUB/1M input, 900 RUB/1M output, НДС включён. Скидку за кэш не учитываем.
Config hash, template hash и первый request hash совпали с M6 manifest.

| Плановая величина | OBSERVING | REASONING | Вместе |
|---|---:|---:|---:|
| Input admission bound | 100000 | 100000 | 200000 |
| Запрошенный max_completion_tokens | 1024 | 1024 | 2048 |
| Output allowance для резерва | 1034 | 1034 | 2068 |
| Input cost при bound, RUB | 30.0000 | 30.0000 | 60.0000 |
| Output cost при allowance, RUB | 0.9306 | 0.9306 | 1.8612 |
| Условная верхняя оценка, RUB | **30.9306** | **30.9306** | **61.8612** |
| Предложенный локальный лимит, RUB | 35 | 35 | **70** |

Формула в целых micro-RUB: ceil((I×300000000 + O×900000000)/1000000).
Запас бюджета кейса: 8.1388 RUB. Reasoning оплачивается как выход, а не прибавляется
повторно к completion_tokens. `minimal` не означает отсутствие reasoning.
[Документация reasoning](https://proxyapi.ru/docs/reasoning).

**Точную ожидаемую сумму заранее определить нельзя.** Реальные input/image tokens,
длина ответов и второй prompt ещё неизвестны. Для первого запроса локальная
эвристика даёт 8941 input token; при полном запрошенном выходе 1024 это 3.6039 RUB.
Это иллюстрация, не прогноз, provider tokenizer и не верхний предел.

61.8612 RUB — точный расчёт при перечисленных допущениях, не доказанный внешний
worst case. Локальные image/token bounds и запас +10 не подтверждены как гарантия
провайдера для этой модели. Документация подтверждает роль max_completion_tokens,
но предварительная проверка баланса не является резервированием средств.
[Расчёт стоимости ProxyAPI](https://proxyapi.ru/docs/cost-of-request).

У ProxyAPI документирован одноразовый бюджет ключа и ограничение списка моделей.
Настройка конкретного ключа не проверена, поэтому существующее
maximum_exposure_verified=false остаётся false. Нужны сведения о выделенном ключе,
его оставшемся одноразовом бюджете и разрешённой модели, без раскрытия секрета.
[Ограничения ключей](https://proxyapi.ru/docs/api-keys).

## 2. Scope, резервы и UNKNOWN

Case: `51599d8b05ab495085aa426aa0f39451`, четыре фото, crop UNKNOWN.
Source DB: `/Users/Ouroboros/.codex/agroscan-canaries/m6-winter-20261119/canary.sqlite`.
Статус RECEIVED. Integrity ok, foreign-key violations отсутствуют.
Authority/calls/dispatch_receipts/settlements/outbox/reports: все 0.

Proposal: case 70 RUB, request 35 RUB, day/experiment 80 RUB,
opening exposure 10 RUB. Старый probe остаётся REPORTED/UNRECONCILED с удержанием
10 RUB; это не новая UNKNOWN-ошибка. Сообщение владельца о 14 копейках не освобождало
резерв. Новый worst-case model exposure + старый резерв = 71.8612 RUB ≤ 80 RUB.
Полный локальный case allowance + старый резерв = 70 + 10 = 80 RUB.

Внутри ledger UNKNOWN/DISCREPANCY блокирует новые резервы; вычисления атомарны,
валюты проверяются до суммирования. Известная старая экспозиция включена и в дневной,
и в экспериментальный предел. **Это не доказательство контроля всего аккаунта:**
opening exposure вводится в scope, другие независимые базы и обращения вне v7
не обнаруживаются автоматически. Поэтому новый dedicated key и проверка его
лимита важны; нельзя утверждать, что произвольный внешний UNKNOWN учтён.

## 3. Число вызовов, HOLD и restart

Разрешённых вызовов сейчас **0**. Проект разрешения предусматривает **не более двух**:
один OBSERVING с четырьмя JPEG и один REASONING с валидированными наблюдениями
без картинок. При сбое первого второй не выполняется — две успешные отправки
не гарантируются и не должны достигаться повторами.

Уникальные reservation/dispatch rows, fenced leases и HTTPTransport(retries=0)
проверены в коде и тестах. Redirects выключены. По истечении lease старый worker
не может завершить этап. Успешный OBSERVING сохраняется при restart/ошибке REASONING;
нет автоматической повторной оплаты. Частичный/неопределённый результат удерживает
экспозицию. Probe authorization не подходит для case authority.

**Фактические состояния:** financial gate закрыт (authority отсутствует,
proposal expires=0 и maximum_exposure_verified=false); delivery_hold=1;
отдельный controls.inference_hold=0. Последнее означает, что локальные этапы не
приостановлены; это не разрешение на billable inference. Не смешивать эти HOLD.
MAX transport не вызывается из canary command. v6.6 production не открывался,
не перезапускался и не менялся; состояние удалённых production-сервисов не аудировалось.

## 4. Фото и privacy

Владелец прямо разрешил передачу предоставленных фото через ProxyAPI. Хеши всех
четырёх выбранных WEBP совпали с manifest. Нормализатор удаляет EXIF/метаданные,
но надписи, бренд, дата и пейзаж остаются видимыми пикселями. Секретов/контактных
данных в payload не добавлено; ключ передаётся только в Authorization header.
По представленным изображениям не обнаружены лица или номера документов.
Точная культура, геолокация, история обработок и экспертный диагноз неизвестны.

ProxyAPI — посредник: политика конечного API отдельно определяет обработку данных.
Публичная privacy policy не подтверждает регион, retention и обучение у фактического
downstream для этого аккаунта. Их не следует приписывать маршруту без доказательств.
[Privacy policy](https://proxyapi.ru/privacy).

Отдельная документация описывает opt-in логирование полного содержимого запросов
на уровне всего аккаунта, периоды хранения и возможную плату. Фактическое состояние
логирования не проверено. Это уточнение к общей политике «не храним запросы»;
нулевое хранение утверждать нельзя. При опубликованном максимальном тарифе 15 RUB
за 1000 логов два лога арифметически добавят 0.03 RUB, но включение, тарификация
аккаунта и фактическое списание не проверены. [Логирование](https://proxyapi.ru/docs/logs).

Data permission PASS. Privacy configuration review INCOMPLETE. Не включать логи
автоматически. Нет экспертной разметки — это ограничение качества, а не повод
объявлять будущий успешный ответ точным агрономическим заключением.

## 5. Резервные копии и offline-регрессии

В папке подготовленного кейса проверены три БД:
- canary.sqlite: реальный подготовленный case ID 51599d8…; integrity ok.
- offline-verification.sqlite: mock case d95019196a2d4700a14de40f88d95718.
- offline-restored.sqlite: тот же mock case d9501919…; integrity ok.

**Старый offline-restored.sqlite — mock backup; он не использован вместо live-кейса.**
Новая consistent backup:
`/Users/Ouroboros/.codex/agroscan-canaries/m7-preflight/backup-20261119-211056/canary.sqlite`.

В той же защищённой папке находятся:
- `attachments/photo-1.webp` … `photo-4.webp`: исходные байты из cases.payload;
- `preflight.json`, `authority.proposal.json` (неисполняемое предложение, не grant);
- `verification.json`: SHA256 DB/вложений, logical source hash, результаты restore.

Вложения уже встроены в SQLite payload, поэтому чтение прежних Downloads для
восстановления не требуется. Экспорт четырёх WEBP дополнительно проверен против
source hashes manifest. Неиспользованный пятый ракурс для восстановления не нужен.
Backup directory 0700, DB/attachments 0600. Для копирования использован SQLite
backup API из read-only source connection, а не простое копирование main DB при WAL.

Временный restore успешно прошёл integrity_check и foreign_key_check. Полностью
совпали cases, jobs, attempts, outcomes, budget_authority, provider_calls,
dispatch_receipts, settlements и outbox. Источник — один нужный case 51599d8…,
state RECEIVED, авторизаций и provider calls нет. Единственное намеренное отличие
restore — обе паузы включены и добавлено audit-событие RESTORE_HOLD. Временная
restore-копия удалена после проверки; backup и verification.json сохранены.
Source logical snapshot до/после совпал: источник не изменён.

Повторно выполнено: **142 tests PASS (7.585 s)**; Ruff F checks PASS.
Включены 134 прежних теста бюджетов/атомарности/recovery и восемь новых security
тестов. Starlette/httpx deprecation warning остаётся. Тесты не использовали paid API.

```sh
cd /Users/Ouroboros/.codex/worktrees/agroscan-v7/AUTOMATIZATION
/Users/Ouroboros/AUTOMATIZATION/.venv/bin/python -m unittest discover -s tests/v7 -q
uv tool run --from ruff ruff check agroscan_v7 tests/v7 --select F
```

## 6. Будущее разрешение и команда — сейчас НЕ выполнять

Точное scope: case 51599d8…, ProxyAPI qwen/qwen4-max, максимум две dispatch-попытки,
70 RUB новых локально разрешённых расходов, 35 RUB/request, без доставки MAX.
Существующие 10 RUB остаются учтены в 80 RUB experiment/day ceiling.
Новый текст согласия и срок должны быть зафиксированы в отдельном private authority.
Старое согласие на probe и разрешение на фото не дают права на два платных вызова.

Config SHA256: c4d881cc81ac470815de9a0ce2466ac6064b3c9e7af066414c6815657828db11.
First request SHA256: 24e5e8939fde4c7ae0cda524fe78e743784a9b52a01ad1eaaa91a614b6da60fe.
Payload SHA256: 5fe4873335a742af81dfc39787ce150d836c7c1a3886ec5911a74f832c20d433.
Первый request: 2,235,705 bytes. Второй связан с checkpoint и шаблонами; его байты
невозможно определить до реального ответа первого этапа.

```sh
cd /Users/Ouroboros/.codex/worktrees/agroscan-v7/AUTOMATIZATION
export AGROSCAN_V7_QWEN_PROVIDER=proxyapi
unset AGROSCAN_V7_QWEN_ENDPOINT
/Users/Ouroboros/AUTOMATIZATION/.venv/bin/python -m agroscan_v7.canary --database /Users/Ouroboros/.codex/agroscan-canaries/m6-winter-20261119/canary.sqlite execute --authorization /Users/Ouroboros/.codex/agroscan-canaries/m6-winter-20261119/authorization.json --approval-sha256 SHA256_ОТДЕЛЬНО_ОДОБРЕННОГО_ДОКУМЕНТА
```

authorization.json сейчас отсутствует; действительный SHA256 заранее не выдумывается.
Ключ в процессе агента отсутствует; прошлое наличие в терминале владельца не
подтверждает его текущее состояние. Не присылать ключ в чат. После согласия проверить
его наличие локально без вывода значения. Не обходить maximum_exposure_verified.

## 7. Recovery и оценка после будущего согласия

1. До сети сохранить проверенную копию конкретной DB, не меняя ledger/разрешение.
2. Исполнить один scoped canary command. Не добавлять произвольные диагностические
   вызовы или retry, если ответ неполный/невалидный.
3. При сбое сохранить DB/WAL и журналы. До reservation локальный этап восстанавливается;
   после reservation неопределённый исход остаётся UNKNOWN и требует ручного review.
4. При перезапуске продолжать текущую DB и только действующую исходную authority;
   OBSERVING checkpoint не запускать заново. Не восстанавливать старую копию поверх
   ledger с возможным отправленным запросом. Held restore — изолированная копия для
   анализа, а не способ повторно потратить бюджет.
5. Проверить обе схемы, photo/evidence refs, uncertainty, latency, safe request IDs,
   input/output/reasoning usage и расчёт в RUB. Сохранить оба stage outputs и PDF.
6. Сверить транзакционные записи ProxyAPI отдельно; не считать округлённый баланс
   точной выпиской. Ни API success, ни валидная схема не доказывают агроточность.
7. PDF остаётся внутренним, AWAITING_APPROVAL; MAX не отправлять.

## 8. Credential/logging audit и исправления

- `AGROSCAN_V7_QWEN_API_KEY` читается только конфигом, скрыт из dataclass repr,
  отсутствует в config digest/preflight JSON и передаётся в Authorization header.
  Настоящее значение при проверке не выводилось; тесты используют sentinel-key.
- HTTPX/httpcore подробные логи могли отражать произвольные response headers или
  reason phrase. Теперь эти транспортные логи подавлены только в контексте v7
  обмена. Фильтр не отключает логи других потоков/вызовов вне этого контекста.
- Обычные timeout/network errors превращаются в фиксированные категории без
  исходного текста исключений; непредвиденные ошибки в CLI probe/canary теперь
  дают фиксированный безопасный отказ без traceback с деталями запроса.
- Успешный ответ с echo действующего API key (включая JSON Unicode escapes)
  отклоняется как credential_echo. Usage сохраняется, content удаляется до
  checkpoint/PDF/diagnostic output. Raw response сохраняется только как hash.
- Dashboard Conflict response больше не отражает произвольный exception text.
  Operator access_log выключен, worker errors не печатают тела исключений.
- В provider_metadata сохраняется allowlist полей без content. Допустимы безопасные
  request IDs, latency, usage, category и hashes; все headers/body не дампятся.
- Diagnostics не являются экспортом case evidence: приватные payload/checkpoint/PDF
  содержат разрешённые пользовательские данные намеренно и защищены доступом.
  Не обещаем защиту от произвольного стороннего tracing, memory dump или изменения
  исходников владельцем процесса; такие средства не включены в проверенный runtime.

Новые тесты: DEBUG transport headers/body и HTTP reason phrase; literal/escaped
key echo; timeout/protocol exception text; unexpected probe/canary CLI exception;
HTTP error headers/body; dashboard exception reflection. Все sentinel-секреты и
payloads отсутствуют в захваченных логах/диагностике. На время тестов нет real calls.

## 9. Что остаётся до owner authorization

Локальные remediation завершены: 70 RUB case allowance + 10 RUB opening exposure
укладываются в 80 RUB experiment/day allowance; reservation перед I/O атомарна,
проверяет обе стадии, а одноразовый dispatch и UNKNOWN не дают автоматического
redispatch. При этом будущая REASONING reservation создаётся отдельной транзакцией
после OBSERVING — нет выдуманной общей SQLite/HTTP транзакции на два запроса.

Реальной действующей финансовой authority **нет**, это правильное состояние до
отдельного согласия владельца. Активен подготовленный профиль ProxyAPI/RUB; он
не является разрешением тратить. Финансовый gate закрыт, delivery_hold=1,
локальная inference-пауза=0. Установка authority или изменение HOLD не выполнялись.

Оставшийся внешний блокер: неизвестны настройки конкретного ключа ProxyAPI,
подтверждение финансового потолка и фактическое provider-side logging/retention.
Владелец спросил, где их найти; подтверждение значений не получено. Путь в кабинете:
«Ключи API» → выбранный ключ → редактирование (бюджет и модели), отдельно «Логи».
Не менять эти настройки автоматически и не просить прислать секрет ключа.

`maximum_exposure_verified` остаётся false; безопасно устранить его одной правкой
флага нельзя. Публичное описание функции key budget не доказывает её настройку
для этого аккаунта. Локальная redaction не проверяет хранение данных у ProxyAPI.

После подтверждения этих настроек повторить короткую проверку hashes/state/backup
и только тогда запросить отдельное согласие на **не более двух dispatch-попыток,
case 51599d8…, qwen/qwen4-max через ProxyAPI и 70 RUB локального лимита**, без MAX.
Ранее разрешённые фото, пополнение баланса и synthetic probe этого согласия не заменяют.
