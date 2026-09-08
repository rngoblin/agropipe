# AUTOMATIZATION – current project context

Актуально на 2026-09-08. Этот файл – короткая точка входа в текущее состояние.
История решений и завершённых проверок находится в `docs/`; старые задания и
аудиты хранятся отдельно как historical material и не являются инструкцией к
эксплуатации.

## Назначение

Проект превращает материалы полевого обращения в два связанных документа:
полное агрономическое заключение и одностраничный лист решения. Наблюдения,
диагностические версии и вычисления разделены контрактами; итоговая публикация,
одобрение и доставка связаны с точной revision и SHA-256 PDF.

## Текущая архитектура

```text
MAX → Server A ingress/state → privacy clearance → transport boundary
                                                   ↓
                                          Server B worker
                                                   ↓
Server A validation → deterministic stages → build → publication → approval → MAX
```

Физический Server B пока отсутствует. Контракт, authenticated transport,
idempotency, result binding, recovery, Mock-провайдер и deployment preflight
реализованы в репозитории, но physical P1.1 rehearsal не выполнялся.

### Server A

Server A – единственный владелец идентичности клиента, исходного case ID,
точных координат, runtime state, публикации, approval и доставки. На нём работают:

- durable authenticated MAX ingress;
- case/draft storage и state machine;
- privacy clearance и pseudonymous outbound bundle;
- deterministic geo, timing, SCORE, weather и CROPCALC stages;
- schema/semantic validation, build и render;
- immutable publication, approval и delivery binding;
- operator dashboard, audit, scanner и backup controls.

Server A provider-blind: в его runtime нет provider SDK, API key или прямого
LLM-вызова. Provider credentials не должны попадать на Server A.

### Server B

Server B предназначен только для двух model stages по минимизированному пакету:
EXTRACTION и REASONING. Он не получает client identity, исходный case ID,
координаты или delivery credentials, не рендерит PDF и не отправляет сообщения.
Текущий репозиторный режим – Mock-only; физический узел не развёрнут.

### Model/provider status

- OpenAI – не подключён.
- Anthropic – не подключён.
- External provider calls из production-кода Server A – запрещены архитектурой.
- До отдельного решения анализ выполняется существующим manual workflow.

## Pipeline и состояния

Основной поток:

1. durable intake и attachment manifest;
2. scanner/privacy gates;
3. EXTRACTION contract и validation;
4. canonical survey date, geo/timing, weather, SCORE, CROPCALC;
5. REASONING contract и validation;
6. authoritative `case.json`;
7. atomic HTML/PDF publication manifest;
8. approval exact revision/SHA;
9. exactly-once-aware delivery state machine и audit.

Authoritative runtime data остаются в `cases/` и `.state/`; оба пути исключены
из Git. Generated archives, reports, logs and caches также остаются untracked.

## Operator dashboard

Dashboard v3 – authenticated control plane над derived authoritative state.
Он показывает cases, privacy, system health и audit и выполняет Hold/Resume,
Archive/Restore, approval, guarded send и разрешённое TEST deletion через
validated service layer. CLIENT deletion и blind resend блокируются.

Основные документы:

- `docs/dashboard_v3/OPERATOR_WORKFLOW.md`;
- `docs/dashboard_v3/CASE_CONTROL_MODEL.md`;
- `docs/dashboard_v3/DELETION_ARCHIVE_POLICY.md`.

## Privacy и межсерверная граница

P1-preC закрывает recursive privacy scan, image/media boundary, clearance,
bundle sealing и stale-evidence handling. Data ownership, transport и recovery:

- `docs/server_boundary/DATA_OWNERSHIP.md`;
- `docs/server_boundary/TRANSPORT.md`;
- `docs/server_boundary/RECOVERY.md`;
- `docs/pre_p1_1_hardening/P1_PRE_C_PRIVACY_MEDIA_BOUNDARY.md`.

Privacy clearance относится к точному bundle/input snapshot. Изменение данных
инвалидирует прежнее evidence; обход marker-файлом не допускается.

## Evaluation framework

`evals/` – provider-neutral offline harness. Он использует только sanitized
fixtures, recorded responses и deterministic validators, не делает network
calls и не доказывает качество будущего real provider. Запуск:

```text
.venv/bin/python -m evals run fixtures/eval
```

Framework, golden cases и human rubric описаны в `docs/evals/`.

## Canonical report template

Production renderer использует единственный текущий v2 source:

```text
template/zakluchenie.html.j2
```

Он принят из последнего polished reference layout и адаптирован к полному
production case contract, русскому и английскому выводу и optional deterministic
sections. Provenance и SHA закреплены в `template/canonical_template.json`.
`template/zakluchenie_v1.html.j2` остаётся только явным rollback-механизмом через
`TEMPLATE_VERSION=v1`, а не конкурирующей текущей версией.

PDF visual specimens с реальными фотографиями не хранятся в Git. Authoritative
template – воспроизводимый HTML/Jinja source; PDF создаётся штатным renderer.

## Release state

- `main` – единственная canonical integration branch.
- `p1.1-rc1` → `9dacf2ba752958b004b37107c115ae3764b5d603` – неизменяемый historical audited baseline до этой интеграции.
- `pre-p1.1-integrated` – tag интегрированного состояния после полного regression PASS.
- P1-preA/B/C/D – repository-ready.
- Physical P1.1 – не начат.
- Production Server A не обновляется автоматически из этой интеграции.

## Проверка

Полный hermetic gate:

```text
./scripts/test.sh all -q
```

Перед release дополнительно выполняются dashboard, privacy, eval, render,
Server B preflight и state/DR suites. Runtime cases, credentials и external LLM
providers в эти тесты не вовлекаются.

## Следующий шаг

После интеграции и push нужен отдельный controlled deployment Server A с backup,
preflight, rollback plan и проверкой deployed SHA. Только после отдельного решения
можно планировать physical P1.1 rehearsal на реальном Server B. Подключение real
provider и коммерческий rollout являются отдельными этапами.
