# Автономный owner-only workflow

Этот документ описывает штатный product path после final submit в MAX. Он не
разрешает CLIENT routing и не отменяет ручное подтверждение перед доставкой PDF.

## Штатный путь владельца

1. Владелец отправляет текст, фотографии и при необходимости voice в MAX, затем
   нажимает «Материалы загружены».
2. Webhook durable принимает событие и быстро отвечает. Отдельный worker на A
   находит новый committed owner ingress после activation cutoff.
3. Worker автоматически выполняет owner TEST binding, deterministic privacy
   redaction/re-scan, immutable authorization, physical A→B extraction,
   deterministic stages, physical reasoning, reconciliation и publication.
4. После `APPROVAL_REQUIRED` бот пишет: «Заключение по кейсу <id> готово к
   проверке.»
5. Владелец открывает кейс в dashboard, проверяет exact PDF и выбирает
   «Подтвердить и отправить». После одного confirmation dialog backend создаёт
   exact approval и `TEST_OWNER_ONLY` send request. Delivery loop отправляет
   immutable approved bytes в исходный MAX chat.

Между шагами 1 и 4 штатных действий в Codex, CLI, SSH и dashboard нет.

## Точки архитектуры

- `bot.py` запускает worker рядом с durable ingress и delivery loops. Heavy
  processing выполняется через `asyncio.to_thread`, вне webhook request.
- `owner_workflow.py` отвечает за activation cutoff, выбор только новых
  owner-bound cases, exception notifications и exact ready notification.
- `owner_workflow_state.py` атомарно хранит этап, последнее успешное состояние,
  provider jobs, accepted calls, retry/ambiguity, publication и notification.
- `owner_test_e2e.py` остаётся диагностическим break-glass инструментом. Happy
  path вызывает его функции как библиотеку и не запускает CLI.
- A по-прежнему не содержит OpenAI SDK/key и может обращаться только к B.
- Default B остаётся Mock на 8443. Systemd socket на private WireGuard address
  активирует credential-bearing scoped service на первом mTLS запросе уже после
  immutable owner authorization. Сам scoped process завершается после 120 секунд
  без активных запросов. Socket не содержит credential; firewall, mTLS и
  directional owner-test HMAC остаются обязательными.

## Trusted owner policy

Policy `owner-bound-test-auto/v1.0` применяется только когда одновременно
совпадают committed `assembly.user_id`, originating `max_user_id` и configured
owner. Пользовательский текст не участвует в классификации. Решение фиксируется
как `AUTO_CLASSIFIED_TEST_OWNER.json`, а authorization v1.1 содержит policy,
режим `trusted-owner-policy`, exact case revision, bundle SHA, clearance,
execution profile, timestamp и HMAC signature.

Существующий CLIENT classification не меняется. Foreign ingress не попадает в
очередь. Новая authorization не создаётся, если уже существует durable provider
job. Provider/model/profile выбираются только фиксированным owner-test config:
`gpt-5.6-sol`, medium, Responses, strict schema, `store=false`, attempts=1.

## Durable состояния и восстановление

Processing использует этапы:

`COMMITTED → TEST_BOUND → PRIVACY_PROCESSING → PRIVACY_CLEARED → AUTHORIZED → EXTRACTION_RUNNING → EXTRACTION_ACCEPTED → DETERMINISTIC_RUNNING → REASONING_RUNNING → REASONING_ACCEPTED → BUILDING → PUBLICATION_COMMITTED → APPROVAL_REQUIRED`.

После approval используются существующие exact markers:

`APPROVED + SEND_REQUESTED → SENDING → SENT`.

Remote `job_id` детерминирован из immutable request. Повторный wake-up загружает
тот же job/result; после неизвестного сетевого исхода выполняется reconciliation,
а второй provider request запрещён. Publication повторно загружается и
проверяется по manifest. Ready notification имеет `SENDING/SENT/AMBIGUOUS` и
exact revision/PDF binding. Оставшееся после restart `SENDING` становится
`AMBIGUOUS` без resend.

Activation record в `.state/owner_workflow_activation.json` создаётся один раз.
Его `cutoff_mtime_ns` исключает все исторические cases, существовавшие до
deployment этого policy.

## Ошибки

- `PRIVACY_REVIEW_REQUIRED`: processing останавливается, owner получает короткую
  инструкцию открыть privacy evidence в dashboard и не менять intake вручную.
- Structural/semantic/provider/render/B failure: `BLOCKED`; автоматический
  provider retry отсутствует.
- Provider ambiguity: A/B durable state сохраняется для reconciliation или
  операторской проверки; новый provider execution не создаётся.
- MAX ready-notification ambiguity: уведомление не повторяется вслепую; dashboard
  показывает состояние.
- Final delivery ambiguity: действует существующий immutable spool и `STUCK`
  workflow; resend запрещён.

## Операционная проверка

Без live provider call проверяются:

```bash
curl -fsS http://127.0.0.1:8000/health
curl -fsS http://127.0.0.1:8000/health/workflow
systemctl is-active agropipe-server-b.service
systemctl is-active agropipe-server-b-openai-test.socket
systemctl is-active agropipe-server-b-openai-test.service || true
```

Нормальное idle-состояние: bot workflow `ready/running`, default B
`active`+Mock, activation socket `active`, scoped credential-bearing service
`inactive`. Network readiness 8444 сама активирует scoped process, поэтому её
вызывают только для authorized case или контролируемой acceptance-проверки.
