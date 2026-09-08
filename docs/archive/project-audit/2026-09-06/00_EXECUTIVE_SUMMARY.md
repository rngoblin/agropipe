# Технический аудит проекта AUTOMATIZATION

Дата среза: 2026-09-06
Метод: `inspect → trace → verify → document`
Источник истины: реализация и фактические артефакты репозитория; документация использована только после сверки с кодом.

## Что это за система

Это небольшая, практически полезная, но пока операторская система подготовки агрономических заключений. Она состоит из двух слабо связанных половин:

1. постоянно работающий FastAPI-бот принимает через MAX текст, фото и голос, сохраняет их в `cases/`, а затем доставляет одобренный PDF;
2. человек в интерактивной LLM/CLI-сессии вручную выполняет два prompt-прохода — extraction и reasoning — между которыми Python-скрипты проверяют JSON, получают геоданные и погоду, считают показатели, объединяют результат и рендерят PDF.

Ключевой архитектурный факт: **в production-коде нет LLM API, SDK, агента, router-а, tool calling или программного structured output**. LLM находится за пределами runtime и управляется инструкциями `CLAUDE.md`/`RUNBOOK.md`. Поэтому миграция на OpenAI — не замена SDK, а создание отсутствующего execution layer.

Состояние всей заявки хранится в локальном дереве `cases/<id>/` и в marker-файлах. Базы данных, Redis, очереди и общего object storage нет. Это упрощает одиночную установку, но делает конкурентный запуск и перенос следующего этапа на Server B небезопасными без явного копирования и согласования всего состояния.

## Итоговая оценка

Архитектура понятна после трассировки, а защитные проверки вокруг PDF и доставки местами продуманы. Однако система не имеет надёжной границы ingress, durable job queue, формальных схем для промежуточных LLM-артефактов, согласованной транзакционной модели состояния и реального multi-server transport. Основной риск — не «плохие промпты», а отсутствие программной оболочки вокруг них.

Текущая архитектура пригодна для малой нагрузки при одном операторе и одном bot-процессе. Для безоператорной работы, смены LLM-провайдера как управляемой функции и запуска обработки на втором сервере зрелость недостаточна.

## Главные риски и blockers

| Severity | Риск | Доказательство | Почему это важно |
|---|---|---|---|
| CRITICAL | Webhook не проверяет происхождение запроса | `bot.py:606-624` читает любой JSON и не проверяет signature/shared secret; публичный URL задан в `subscribe.py:21-37` | При доступности endpoint посторонний запрос может создавать состояние и инициировать действия бота. Фактическая защита reverse proxy — `UNKNOWN`, его конфигурации в репозитории нет. |
| CRITICAL | Ошибка обработки подтверждается как успех | `bot.py:614-624` ловит любое исключение и всё равно возвращает `{"ok": true}` | Провайдер не получает сигнал для повторной доставки; событие может быть безвозвратно потеряно. Durable inbox отсутствует. |
| CRITICAL | Второй сервер не реализован как execution path | `outbound.py:375-409` только строит объект и список путей; sender, receiver, auth, return path и correlation protocol отсутствуют | «Запустить тот же pipeline на Server B» сейчас нельзя как штатную операцию. |
| CRITICAL | Privacy gate исходящего пакета не проверяет EXIF в runtime и не блокирует лица | `outbound.py:311-319,366-409` ставит неблокирующую заметку и перечисляет фото без чтения EXIF | При межсерверной передаче утверждение о минимизации данных не обеспечено непосредственно границей отправки. |
| HIGH | Всё pipeline-state локально и записывается неатомарно | `intake.py:40,317-365,697-720`; `weather.py:139-151`; `geo.py:196-231` | Crash или параллельный worker может оставить частичное/потерянное состояние; shared DB/storage/lock отсутствуют. |
| HIGH | LLM execution не автоматизирован и не наблюдаем | `RUNBOOK.md`; prompts `extraction/EXTRACTION_2.0.md`, `reasoning/REASONING_2.0.md`; отсутствие LLM SDK в `requirements.txt` | Нет model/version log, timeout, retry, fallback, cost/token accounting, reproducible request envelope или eval gate. |
| HIGH | Промежуточные LLM-контракты — текст + ad-hoc validators | `extraction/CHECK_EXTRACTION.py`; `reasoning/CHECK_REASONING.py`; формальная Pydantic-схема появляется только в `template/case_schema.py` | Некорректная вложенная форма может дать `KeyError`, пройти частично или обнаружиться слишком поздно. |
| HIGH | Несогласованная дата в vegetation-расчёте | `CROPCALC.py:390-433` берёт `survey_date` из extraction, хотя weather и итоговый report используют разрешённую EXIF-first дату из `geo.json` | Окно уборки может быть рассчитано относительно другой даты, чем GDD и применимость. |
| HIGH | Backup не имеет snapshot isolation/lock и не проверяет remote destination | `backup_cases.py:194-210,264-277,338-378` | Архив и manifest читают меняющееся дерево отдельно; параллельный cron/post-SENT делит `_staging`; remote rsync проверяется лишь по локальному mirror. |
| HIGH | Нет автоматического regression gate | Есть самостоятельные `CHECK_*.py`, но нет pytest/unittest discovery и CI | Критичные сценарии concurrency/crash/network/schema/provider остаются без обязательной проверки перед изменением. |

## Что уже сделано хорошо

- Вложения ограничены по размеру и скачиваются потоково (`intake.py:226-245`).
- Фото дедуплицируются по SHA-256, а собранные фото ресайзятся и очищаются в intake-контуре (`intake.py:352-365,697-713`).
- Неоднозначность timeout при доставке моделируется через `SENDING`/`STUCK`, чтобы не отправить клиенту дубликат (`intake.py:1406-1426,1454-1512`).
- Финальный `case.json` проходит Pydantic `extra="forbid"` на сборке и рендере (`build_case.py:432-442`, `template/render.py:166-175`).
- Jinja использует `StrictUndefined`, а decision list обязан помещаться на одну страницу (`template/render.py:304-307,637-652`).
- Расчёт уверенности вынесен из LLM в детерминированный `reasoning/SCORE.py`; погода и crop calculations также выполняются кодом.
- Dashboard отделён в самостоятельный loopback-only процесс и не пишет в `cases/` (`dashboard/app.py:1-11`).
- Есть локальный speech-to-text через `faster-whisper`, то есть он не создаёт LLM-provider coupling (`transcribe.py:18-39`).

## Топ-10 приоритетных доработок

1. Ввести защищённый durable ingress: проверка origin/signature или proxy-secret, event ID, inbox и корректный HTTP status при ошибке.
2. Зафиксировать каноническую state machine и атомарное хранилище job/case metadata; не использовать набор файлов как неявную транзакцию.
3. Создать provider-neutral `LLMExecutor` с OpenAI/Anthropic adapters, зафиксированными model/prompt версиями, timeout/retry и audit log.
4. Превратить extraction/reasoning/outbound/score/geo/weather/cropcalc контракты в versioned Pydantic/JSON Schema и валидировать на каждой границе.
5. Спроектировать и реализовать реальный Server A ↔ Server B protocol: auth, encryption, upload, idempotency key, status, result return, quarantine и replay.
6. Сделать privacy enforcement runtime-блокирующим на outbound-границе: EXIF verification, face-review approval, retention и audit trail.
7. Устранить неатомарные записи и межпроцессные гонки; определить single-writer либо distributed locking/transaction semantics.
8. Исправить согласование resolved survey date во всех расчётах и добавить regression fixture для EXIF mismatch.
9. Сделать backup согласованным snapshot-ом с process lock, уникальным staging и проверкой фактического remote restore.
10. Собрать CI regression suite для ingress→state→LLM contracts→calculations→render→approval→delivery/recovery.

## Границы подтверждения

- **CONFIRMED BY CODE:** два runtime-процесса, MAX API, local filesystem state, manual LLM stages, Open-Meteo, faster-whisper, WeasyPrint, marker-based delivery, systemd/launchd definitions.
- **CONFIRMED BY LOCAL ARTIFACTS:** 10 top-level `case.json`, 10 extraction/reasoning/score наборов, 10 current conclusion PDF и 10 current list PDF; 2 `NEEDS_REVIEW`. В локальной копии нет `APPROVED`, `SENT`, `SENDING`, `STUCK` и `outcome.json`.
- **NOT VERIFIED:** реально запущенные сервисы, внешний reverse proxy/TLS, production cases на Linux, восстановление удалённого backup, фактический LLM/model каждого прохода.
- **UNKNOWN:** конфигурация сети вне репозитория, существование/готовность Server B, требования MAX к webhook signature, коммерческий договор/лицензия Open-Meteo.

Локальное отсутствие `SENT` не доказывает, что production никогда не доставлял PDF: `cases/` исключён из git и разные машины имеют разные локальные деревья.

## Матрица зрелости

| Area | Score /10 | Risk | Comment |
|---|---:|---|---|
| Architecture clarity | 6 | MEDIUM | Поток можно восстановить, но runtime и ручной LLM-процесс смешаны только документацией. |
| Code modularity | 5 | HIGH | Есть разумные модули, но `intake.py` — 1512 строк и совмещает state, media, delivery, housekeeping и alerts. |
| LLM isolation | 5 | HIGH | В domain-коде нет provider SDK, но отсутствует сама формальная execution boundary. |
| Schema discipline | 5 | HIGH | Финальный `case.json` строгий; большинство промежуточных артефактов проверяются ad-hoc. |
| State management | 3 | HIGH | Локальные JSON/text/markers, неатомарные writes, только process-local locks. |
| Multi-server readiness | 2 | CRITICAL | Shared state и transport protocol отсутствуют; outbound — только package builder. |
| Error handling | 5 | HIGH | Delivery ambiguity обработана хорошо; ingress подтверждает ошибки, часть исключений только логируется. |
| Observability | 3 | HIGH | Текстовый raw webhook log, marker health и MAX alerts; нет metrics/tracing/correlation/central logs. |
| Test coverage | 5 | HIGH | Много содержательных regression scripts, но нет автоматического runner/CI и критичных concurrency/crash tests. |
| Deployment maturity | 3 | HIGH | Есть systemd/setup/launchd, но нет container/immutable build/CI, пути привязаны к машинам. |

**Overall technical maturity: 4/10**

**OpenAI migration readiness: 4/10** — промпты переносимы, но OpenAI integration и provider-neutral runtime нужно создать.

**Provider portability: 7/10** — JSON/prompt contracts в основном provider-agnostic; coupling с Anthropic находится главным образом в операторском процессе.

**Multi-server readiness: 2/10** — package builder есть, эксплуатационного контура нет.
