# AGROSCAN v7 — передача партнёру, 2 декабря 2026

Уточнение Stage 1. Цель продукта и текущие работы описаны в [backlog](V7_PARTNER_BACKLOG.md). Ручное согласование временно действует до валидации Quality Gate. Данные о серверах, разрешениях и фактических прогонах ниже относятся к исходной передаче.

Статус: **разработка доступна для продолжения; production NO-GO, financial/approval/delivery HOLD сохранить**.
Начать с этого файла, затем [приоритетных задач](V7_PARTNER_BACKLOG.md) и [проверки staging](V7_STAGING_RUNBOOK.md).
Старые milestone/readiness-документы — история, не действующее разрешение на расходы или запуск.

## Проверенный исходный код

- GitHub: https://github.com/rngoblin/agropipe (private).
- Основная ветка разработки: `feature/agroscan-v7`; исходный коммит `4ec2393517af9576e2b583fe250001d16b9c4789`.
- Отдельная совместимая линия ingress/rollback: `codex/open-beta-hotfix`, `12b81869e832fc7e04408f7f6f72b7cae39ab59c`. Не сливать автоматически: v7 и production ingress имеют разные роли.
- Основа v7 содержит `codex/closed-beta-20261117` (`1464c6c`) и предыдущую premium-разработку. Новая документация добавлена поверх v7 без изменения runtime.
- Текущий v7 worktree был чистым. Основной checkout `/Users/Ouroboros/AUTOMATIZATION` содержит отдельные незакоммиченные v6/экспериментальные изменения; они не являются релизом v7, не перезаписывались и не включались в публикацию вслепую. Партнёру для v7 они не нужны; отдельная ревизия/перенос — задача P2.

## Что проверено сейчас, что известно только из предыдущей передачи

| Объект | Доказательство на 02.12 |
|---|---|
| v7 `4ec2393` | Локальный полный SHA проверен; повторно 226 unittest PASS, 13.905 s |
| GitHub | Приватный репозиторий доступен, origin уже настроен; итог публикации см. `V7_PUBLICATION.md` |
| SSH Server A | `ssh -o BatchMode=yes -o ConnectTimeout=10 agropipe` и IPv4 повтор: `Can't assign requested address`, до авторизации |
| Серверный релиз | `b95d3e1` — только последнее подтверждение из предыдущей передачи, сейчас не перепроверен |
| Deployment `4ec2393`, рабочий мост, rollback на текущем сервере | НЕ подтверждены, доступ отсутствует |
| Production v6.6 / Server B / webhook | В этой задаче не менялись |
| Новые платные вызовы / клиентские сообщения | 0 / 0 в этой задаче; это не утверждение о всей истории проекта |

## Финансы и разрешения

Авторизация истекла **30.11.2026 08:08:20 Asia/Yekaterinburg**. Не продлевать автоматически, не менять время, не создавать новый ledger для обхода expiry.
По предыдущей передаче: общий лимит владельца 3000 ₽, сохранённая историческая нагрузка 172,9474 ₽, арифметический остаток 2827,0526 ₽. Снимок баланса аккаунта 985,63558 ₽ устарел и не гарантирует доступность денег. Лимит ключа 3000 ₽ не является дополнительным разрешением владельца. Текущий разрешённый новый расход — **0 ₽**, поскольку срок истёк.
Не обнулять расходы, UNKNOWN, резервы и историю. Новый срок/сумма, платный запуск, клиентская доставка и production cutover требуют явного разрешения владельца. Успешные тесты, push, наличие API key и доступ партнёра таких разрешений не создают.

## Карта существующей реализации

| Контур | Файлы | Что продолжать |
|---|---|---|
| MAX intake и мост завершённых кейсов | `max_adapter.py`, `max_pilot.py`, `completed_handoff.py`, `legacy_handoff_guard.py`, `ingress_bridge.py` | Durable приём, передача фото/identity, единственный владелец inference; проверить на staging |
| Jobs, recovery, финансовый учёт | `store.py`, `worker.py`, `public_worker.py`, `budget.py` | Сохранять reservation-before-dispatch, fencing, UNKNOWN без автоматического повтора |
| Qwen/ProxyAPI | `provider.py`, `pipeline.py`, `contracts.py`, `prompts/` | Проверенный в коде профиль `proxyapi`, модель `qwen/qwen4-max`, endpoint `api.proxyapi.ru/v1/chat/completions` |
| PDF и доставка | `report.py`, `report_composer.py`, `lifecycle.py`, `delivery.py`, `max_http.py` | Report 2.1, approval, durable outbox, сохранение MAX receipt |
| Доступ | `access.py`, `dashboard.py`, `dashboard.html` | Уже есть выдача/активация/отзыв/список; завершить удобный UI и управление сроком |
| Операции | `operations.py`, `maintenance.py`, `operator.py`, `service.py` | Уже есть основа console/health/backup; довести supervision, alerts, восстановление |

Все файлы таблицы находятся в `agroscan_v7/`. Регрессии: `tests/v7/`.
`service.public_authority_ready()` в `4ec2393` отключает исполнители при истёкшей authority, сохраняя возможность health/inspection. Health `ready` не означает разрешение на production.

## Доступы: три разных сущности

1. **Клиентский access token**: приглашение для `invite_only`, привязано к MAX identity; одноразовый показ, хранится SHA-256 verifier, есть quota/expiry/revoke. Не API key.
2. **Операторские/admin credentials**: вход партнёра в dashboard, отдельные роли и аудит; не выдавать клиентам.
3. **API secrets**: ProxyAPI, MAX bot, bridge и серверные секреты; только приватное хранилище/защищённые серверные файлы, не GitHub, не сообщения клиентам и не dashboard payload.

`AGROSCAN_ACCESS_MODE=open_beta` допускает пользователей без приглашений и персональных квот. `invite_only` — отдельный режим. Stage 1 трактует отзыв grant как блокировку MAX identity в обоих режимах, включая исторически отозванные записи. Клиентские приглашения не дают доступа к HTTP dashboard или PDF. Операторский доступ остаётся внутренним и охватывает все кейсы данной инсталляции.

## OpenAI и rollback

v7 `QwenConfig` допускает только Alibaba/Qwen либо ProxyAPI с Qwen-моделью; произвольный OpenAI endpoint/model отвергается. В production v7 должен быть закреплён **только ProxyAPI/Qwen**, без автоматического fallback и импорта legacy inference. Совместимый Chat Completions формат не означает маршрут к OpenAI.
Старый OpenAI-код остаётся частью v6.6 для rollback; его наличие в Git не разрешает вызовы. При передаче кейса guard должен исключить параллельный legacy inference. На текущем сервере это ещё необходимо доказать. Server B не удалять и не переконфигурировать. Rollback сохраняет ownership, новые события и неопределённые исходы; восстановление старой DB поверх новых событий запрещено.

## Первый рабочий день партнёра

Клонировать private repository, выбрать `feature/agroscan-v7`, прочитать backlog, воспроизвести 226 offline tests. Получить собственный доступ GitHub/SSH безопасным каналом. Восстановить SSH и собрать только безопасную информацию по runbook. Затем изолированный staging с mock transport, обеими HOLD и выключенным bridge. Не начинать с production-кейса или старых canary launcher.
