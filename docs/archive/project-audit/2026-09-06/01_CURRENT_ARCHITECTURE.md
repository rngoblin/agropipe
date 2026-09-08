# Фактическая архитектура

## Статусы доказательств

- `CONFIRMED BY CODE` — факт непосредственно следует из реализации или tracked deployment/config файла.
- `CONFIRMED BY LOCAL ARTIFACTS` — факт подтверждён текущим локальным `cases/`, который не является production-replica.
- `DOCUMENTED` — заявлен в проектной документации.
- `NOT VERIFIED` — правдоподобен, но требует проверки работающей внешней среды.
- `UNKNOWN` — репозиторий не позволяет установить факт.

## Архитектурный стиль

`CONFIRMED BY CODE`: система — **single-node file-backed workflow с ручной LLM orchestration**, а не автономная multi-agent платформа. Единственный web runtime — MAX bot; dashboard запускается отдельным read-only web-процессом. Аналитическая часть — последовательность CLI-команд и ручных LLM-проходов.

```mermaid
flowchart LR
    Farmer["Пользователь MAX"] --> MAX["MAX Platform API"]
    MAX -->|"POST /webhook"| Bot["FastAPI bot.py\n127.0.0.1:8000"]
    Bot --> Intake["intake.py\nприём, media, state, delivery"]
    Intake --> Cases[("local cases/\nJSON, text, media, markers, PDF")]
    Intake --> MAX

    Operator["Человек-оператор"] --> CLI["RUNBOOK CLI steps"]
    CLI <--> Cases
    Operator --> LLM["Interactive LLM session\noutside repository runtime"]
    LLM -->|"writes extraction.json / reasoning.json"| Cases

    CLI --> OM["Open-Meteo APIs"]
    CLI --> FW["local faster-whisper"]
    CLI --> WP["Jinja2 + WeasyPrint"]
    WP --> Cases

    Dashboard["FastAPI dashboard\n127.0.0.1:8080, no app auth"] -->|"read"| Cases
    Backup["backup_cases.py\ncron / launchd / post-SENT"] -->|"snapshot"| Cases
    Backup --> LocalBackup[("local backup dir")]
    Backup -->|"ssh + rsync"| RemoteBackup[("remote backup dir")]

    Proxy["Reverse proxy / TLS\nUNKNOWN implementation"] --> Bot
```

## Runtime components

| Component | Entrypoint | Role | State | Deployment evidence |
|---|---|---|---|---|
| MAX bot | `uvicorn bot:app` | Webhook intake, callbacks, owner commands, delivery task, heartbeat watchdog | Reads/writes `cases/`, root markers and `webhook.log` | `deploy/agropipe-bot.service:10-16` binds `127.0.0.1:8000` |
| Intake/delivery service layer | `intake.py:195 MaxAPI`, `intake.py:697 assemble_case`, `intake.py:1314 run_delivery_loop` | MAX API, draft/case assembly, housekeeping, approval delivery, outcomes | Local files plus process-memory locks/backoff | Imported into bot; not a separate process |
| Dashboard | `uvicorn dashboard.app:app` | Read-only operations UI, case/photo/PDF access and health views | Reads `cases/`; writes thumbnail cache | `deploy/agropipe-dashboard.service:5-11` binds `127.0.0.1:8080` |
| Manual analysis pipeline | commands in `RUNBOOK.md` | Transcription, two LLM passes, deterministic enrichments, build, render, visual review | Directly mutates one case directory | No scheduler/worker/queue; operator-driven |
| Backup job | `backup_cases.py:338 run_once` | tar.gz + manifest, retention, local/rsync destinations | Root markers, local mirror/staging, destination archives | Documented cron; `deploy/mac/com.agropipe.backup.plist:9-23`; cron config itself absent |
| Crash notification | `notify_failure.py` | Sends owner message through MAX | Notification marker | `deploy/agropipe-bot-notify.service` via bot unit `OnFailure` |
| Webhook subscription utility | `subscribe.py` | Manual external MAX subscription update | MAX-side subscription | Not invoked at runtime |
| Website crawler | `agroscan.py` | Standalone crawl/report utility | Separate local output behavior | Untracked and not imported by core; integration with pipeline `UNKNOWN` |

## Main pipeline

```mermaid
flowchart TD
    A["MAX update"] --> B["bot.webhook"]
    B --> C["handle_message_created / callback"]
    C --> D["draft: cases/_draft/user_id"]
    D --> E["intake.assemble_case"]
    E --> F["case: photos + intake.md + voice"]
    F --> G["transcribe.py → voice.txt"]
    G --> H["Human applies EXTRACTION_2.0.md"]
    H --> I["extraction.json"]
    I --> J["CHECK_EXTRACTION.py"]
    J --> K["geo.py + weather.py + CROPCALC.py"]
    I --> L["reasoning/SCORE.py"]
    K --> M["Human applies REASONING_2.0.md"]
    L --> M
    M --> N["reasoning.json"]
    N --> O["CHECK_REASONING.py"]
    O --> P["build_case.py → Pydantic Case → case.json"]
    P --> Q["template/render.py → HTML + two PDFs"]
    Q --> R{"Human visual review"}
    R -->|"APPROVED"| S["delivery loop"]
    S -->|"success"| T["SENT + outcome prompt + backup"]
    S -->|"ambiguous"| U["SENDING/STUCK + manual resolution"]
```

В graph нет программного вызова LLM: узлы extraction/reasoning выполняются человеком в интерактивной сессии. Модель, request payload и response envelope не записываются кодом.

## State machine

Состояние не объявлено единым enum или таблицей переходов. Оно выводится из наличия файлов; dashboard содержит наиболее явную реализацию precedence (`dashboard/data.py:82-108`).

```mermaid
stateDiagram-v2
    [*] --> Draft: first accepted material
    Draft --> Accepted: assemble_case / intake.md
    Accepted --> Analysis: ANALYSIS_STARTED
    Analysis --> Built: conclusion PDF exists
    Built --> Approved: APPROVED
    Approved --> Sending: SENDING
    Sending --> Sent: SENT
    Sending --> Stuck: timeout or interrupted restart
    Approved --> Stuck: retry exhaustion
    Accepted --> NeedsReview: missing photos/date mismatch
    Built --> NeedsReview: missing photos/date mismatch
    Sent --> Outcome: outcome.json optional
```

Наблюдения:

- `SENT` имеет приоритет над `STUCK` в dashboard (`dashboard/data.py:86-94`).
- `NEEDS_REVIEW` — параллельный блокирующий флаг, а не отдельная stage в dashboard; delivery его проверяет (`intake.py:1396-1404`).
- `PRIVACY_REVIEW_REQUIRED` относится только к outbound package builder, не к обычной MAX-доставке.
- `ANALYSIS_STARTED` снимается после записи полного PDF, до создания/проверки list PDF (`template/render.py:406-408,637-652`). Это допускает частично завершённый render-state.

## Data and storage

| Store | Contents | Writers | Sharing | Durability |
|---|---|---|---|---|
| `cases/_draft/<user_id>/` | raw attachments, hashes, text, `meta.json` | webhook process | Local only | Survives process restart, not machine loss |
| `cases/<case_id>/` | intake, photos, audio/transcript, all JSON, HTML/PDF, markers, outcome | bot + operator CLI | Local only | Backup is sole off-tree durability |
| `geo_cache.json` | geocoder query cache | `geo.py` | Repo-local | Non-atomic, no lock |
| Root marker files | heartbeat, backup success/stale/all-down, notification dedupe | bot/backup | Local only | Simple marker persistence |
| `dashboard/.cache/thumbs/` | derived thumbnails | dashboard | Local only | Rebuildable, no eviction |
| backup destinations | compressed `cases/`, manifest, exclusions | backup process | local or SSH/rsync | Remote restore not automatically verified |

Нет SQL/NoSQL database, Redis, message broker, Celery/RQ, object storage, workflow engine или distributed lock. `requirements.txt` подтверждает отсутствие соответствующих clients.

## External services and network edges

| Edge | Code | Timeout | Retry/fallback | Status |
|---|---|---:|---|---|
| MAX messages/uploads/download | `intake.MaxAPI`, `https://platform-api2.max.ru` | shared `httpx.AsyncClient(... timeout=30)` | Delivery 5 attempts + 180 s backoff; attachment readiness 2/4/8/16/32 s; other intake calls no generic retry | CONFIRMED BY CODE |
| MAX webhook ingress | `POST /webhook` | proxy-dependent | No durable retry contract in app; handler always 200 after exceptions | CONFIRMED BY CODE |
| Open-Meteo geocoding | `geo.py:196-231` | 10 s | no network retry; negative-result cache | CONFIRMED BY CODE |
| Open-Meteo archive/forecast | `weather.py:61-120` | 20 s per request | forecast fills missing archive days; no retry/backoff | CONFIRMED BY CODE |
| Historical climate norm | `CROPCALC.temperature_limit` | via weather calls | repeated yearly calls; no dedicated cache/retry | CONFIRMED BY CODE |
| Hugging Face model acquisition | indirect first `WhisperModel("medium")` | library-dependent | none in project | Possible on uncached first run; network behavior depends on local model cache |
| Backup server | `ssh`, `rsync --delete` | 30/300 s | next scheduled/post-SENT run | CONFIRMED BY CODE |
| Reverse proxy/DNS/TLS | outside repository | UNKNOWN | UNKNOWN | NOT VERIFIED |

`weather.py:26-31` records a commercial-use licensing concern for the free Open-Meteo endpoint. Legal/commercial compliance is outside code verification and remains `UNKNOWN` until contract/terms are checked.

## LLM providers and agents

| Concern | Actual state |
|---|---|
| Runtime LLM providers | None |
| OpenAI integration | None in Python/config/dependencies |
| Anthropic integration | None in Python/config/dependencies |
| Provider coupling | Operator-process guidance in `CLAUDE.md:84-85` names Sonnet/Opus and Claude-specific session commands |
| Agents | No instantiated agents/services in code; «agent» means external interactive assistant |
| Tool/function calling | None |
| Native structured output | None; operator is instructed to write exact JSON |
| Model selection/routing | Not implemented; actual production model is `UNKNOWN` |
| LLM retries/timeouts/fallback | Not implemented |

## Deployment relationships

```mermaid
flowchart TB
    Internet["Internet / MAX"] --> RP["Reverse proxy + TLS\nNOT IN REPOSITORY"]
    subgraph Linux["Documented Linux Server A"]
        RP --> B["systemd: agropipe-bot\n127.0.0.1:8000"]
        D["systemd: dashboard\n127.0.0.1:8080"] --> FS[("local repository/cases")]
        B --> FS
        Cron["cron, DOCUMENTED not versioned"] --> BK["backup_cases.py"]
        BK --> FS
    end
    SSH["Operator via SSH tunnel"] --> D
    subgraph Mac["Documented workstation"]
        Human["Operator + interactive LLM"] --> LocalClone[("separate local cases tree")]
        Launchd["launchd hourly backup"] --> LocalClone
    end
    LocalClone -. "manual/unspecified synchronization" .- FS
    LocalClone -->|"rsync backup only"| Remote[("Server A backup path")]
    ServerB["Planned Server B\nUNKNOWN existence"]
    LocalClone -. "outbound sender absent" .-> ServerB
```

`deploy/agropipe-bot.service` и `deploy/agropipe-dashboard.service` жёстко предполагают user `nikita` и `/home/nikita/agropipe`; launchd plist предполагает `/Users/Ouroboros/AUTOMATIZATION`. Это deployment definitions для разных машин, не переносимый параметризованный пакет.

## Trust boundaries

1. **Internet → webhook:** приложение не аутентифицирует источник. Защита proxy `UNKNOWN`.
2. **MAX attachment URL → local disk:** размер ограничен, content-type выбирает расширение; содержимое изображения затем декодируется Pillow.
3. **Human/LLM → JSON:** доверие ограничено ad-hoc validators; строгая Pydantic boundary появляется только на `case.json`.
4. **Local case → Server B package:** PII redaction частично блокирующая, image privacy не runtime-enforced.
5. **Dashboard → case PII:** app auth отсутствует; безопасность зависит от loopback bind + SSH tunnel.
6. **Local state → backups:** копия не зашифрована кодом; filesystem permissions и storage encryption `UNKNOWN`.

## Текущая топология: доказанное и неизвестное

- `CONFIRMED BY CODE`: предусмотрен Linux Server A, отдельный dashboard, macOS backup schedule и SSH/rsync destination support.
- `DOCUMENTED`: ручной анализ выполняется на workstation, а Server B планируется для data-minimized processing.
- `NOT VERIFIED`: какие сервисы сейчас запущены, совпадает ли рабочая серверная версия с этой копией, существует ли актуальный SSH tunnel.
- `UNKNOWN`: Server B provider/location/network, reverse proxy, DNS/TLS configuration, firewall, remote filesystem permissions, production monitoring.
