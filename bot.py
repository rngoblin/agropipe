"""Приёмщик MAX и автономный owner-only TEST workflow.

Webhook копит фото/голосовое/текст, durable собирает кейс, а отдельный
фоновый worker выполняет privacy, Server B stages и публикацию. Доставка
остаётся заблокированной до exact approval владельца в dashboard.

Webhook сначала аутентифицируется и транзакционно принимается в SQLite.
Полные заголовки и тела запросов в операционный лог не пишутся.
"""
import asyncio
import hashlib
import hmac
import json
import os
import re
import subprocess
import tempfile
import traceback
from contextlib import asynccontextmanager
from pathlib import Path

import httpx
from dotenv import load_dotenv
from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse
from i18n.loader import load_lang
from safe_errors import sanitize_log_record
from runtime_paths import bot_env_path

import webhook_ingress

HERE = Path(__file__).parent
BOT_ENV_PATH = bot_env_path(HERE)
load_dotenv(BOT_ENV_PATH)

# intake.py читает OWNER_USER_ID из окружения на уровне модуля – импорт
# обязан идти после load_dotenv(), иначе .env не подхватывается вовсе
# (было так до этого задания: OWNER_USER_ID из .env всегда читался как
# None, потому что import intake стоял раньше load_dotenv – подтверждено
# прогоном, не только чтением).
import intake
import owner_workflow
import owner_workflow_state
from case_state import startup_recovery_scan
from state_atomicity import (
    atomic_append_text,
    atomic_unlink,
    ingress_user_lock,
    recovery_snapshot_lock,
    sha256_file,
)

TOKEN = os.environ["MAX_BOT_TOKEN"]
LOG = Path(os.environ.get("AGROPIPE_WEBHOOK_LOG", HERE / "webhook.log"))
INGRESS_DB = Path(os.environ.get(
    "AGROPIPE_INGRESS_DB", HERE / ".state" / "webhook_ingress.sqlite3"))
MAX_WEBHOOK_BODY_BYTES = int(os.environ.get("MAX_WEBHOOK_BODY_BYTES", str(1024 * 1024)))
INGRESS_POLL_SECONDS = float(os.environ.get("AGROPIPE_INGRESS_POLL_SECONDS", "0.5"))
INGRESS_MAX_ATTEMPTS = int(os.environ.get("AGROPIPE_INGRESS_MAX_ATTEMPTS", "3"))
INGRESS_PAYLOAD_RETENTION_DAYS = int(
    os.environ.get("AGROPIPE_INGRESS_PAYLOAD_RETENTION_DAYS", "30"))

# TASK_outcome_and_health.md, блок B2: эндпоинт для внешнего мониторинга
# (UptimeRobot, RUNBOOK.md, раздел «Мониторинг живости») – 200 и версия,
# ничего о кейсах и клиентах, доступен снаружи в отличие от /webhook GET
# (то тоже отвечает 200, но существует ради самой платформы MAX, не ради
# внешнего мониторинга – смысл держать оба, менять поведение старого незачем).
BOT_VERSION = "1.3"


def _startup_release_sha() -> str:
    from release_identity import startup_release_sha
    return startup_release_sha(HERE)


STARTUP_RELEASE_SHA = _startup_release_sha()
STARTUP_SOURCE_SHA256 = {
    path.name: "sha256:" + sha256_file(path)
    for path in (
        Path(__file__),
        Path(intake.__file__),
        Path(owner_workflow.__file__),
        Path(owner_workflow_state.__file__),
        HERE / "media_retention.py",
    )
}

SUBMIT_PAYLOAD = "intake_submit"
NEW_CASE_PAYLOAD = "intake_new_case"
COMPLETE_BUTTON_TEXT = "Материалы загружены"
# TASK_polish_queue.md, блок B3: "Отправить как есть" после переспроса полей –
# ведёт себя как SUBMIT_PAYLOAD, но помечает fields_asked до сборки, чтобы
# вопрос не повторился.
SUBMIT_ASIS_PAYLOAD = "intake_submit_asis"
HOW_TO_SHOOT_PAYLOAD = "how_to_shoot"

# TASK_polish_queue.md, блок B: команда владельца "повторить <id кейса>" –
# тот же intake.retry_stuck_case(), что и кнопка "Повторить" на сообщении
# о сдаче попыток (bot.py.handle_message_callback, payload RETRY_PAYLOAD_PREFIX).
_RETRY_COMMAND_RE = re.compile(r"^повторить\s+(\S+)$", re.IGNORECASE)


def _ru_plural(n: int, one: str, few: str, many: str) -> str:
    n10, n100 = n % 10, n % 100
    if n10 == 1 and n100 != 11:
        return one
    if 2 <= n10 <= 4 and not (12 <= n100 <= 14):
        return few
    return many


# TASK_bot_ux.md, п.1: человек приходит в бота сразу после телефонного
# разговора – три вещи и ничего сверх: кто это, что сделать, кто ответит.
# Последнее связывает бота с тем, кто только что звонил. Слова "сопровождение"
# нет нарочно – продукт даёт разбор по фотографиям, не ведение сезона,
# ожидание нельзя завышать. Кнопки "Начать" нет – у бота нет режимов,
# приём идёт в любой момент, кнопка без функции только сбивает.
# AUDIT.md, В8: исполнитель – из i18n executor_name, как в документах, а не
# строкой здесь, иначе смена юрлица в i18n не дошла бы до приветствия.
GREETING = (
    "Здравствуйте. Это бот приёма материалов для разбора полевых проблем, "
    f"{load_lang('ru')['executor_name']}.\n\n"
    "Пришлите 3–8 фотографий участка и комментарий текстом или голосовым, "
    "затем нажмите «Материалы загружены».\n\n"
    "Разбор готовит Мичурин Н. И., ответ придёт сюда же."
)

# TASK_bot_ux.md, п.2: те же обязательные слоты события "обращение" (пять,
# БУМАЖКА не запрашивается – AUDIT.md, К3, листок принимается отдельным
# шагом), теми же словами, что в RUNBOOK.md/EXTRACTION_2.0.md – расхождение между
# инструкцией в боте и протоколом извлечения означает, что человек снимет
# не то, что нужно конвейеру. Короткие строки, читается с телефона одной
# рукой в поле.
HOW_TO_SHOOT = (
    "ПОЛЕ — общий план, рельеф и состояние массива\n"
    "РЯДОК — 3–4 метра рядка, густота и выравненность\n"
    "РАСТЕНИЕ — одно растение целиком\n"
    "ВПЛОТНУЮ — поражённый участок крупно\n"
    "ИЗНАНКА — нижняя сторона листа\n\n"
    "Комментарий — голосовым, это проще, чем печатать."
)

# TASK_bot_ux.md, п.3: раньше текст звучал как реакция на завершённую
# загрузку ("Материал получен"), но появляется уже после первого кадра.
# Формулировка должна быть верной и на первом вложении, и на шестом.
RECEIVED_TEXT = (
    "Принято. Присылайте остальное, когда закончите – "
    "нажмите «Материалы загружены»."
)


# 18.09.2026, решение владельца: шаг даты съёмки перед сборкой – отдельно от
# переспроса полей, «Отправить как есть» его не пропускает (intake.py,
# survey_date_step_pending). «Не знаю» – законный выход, в шаге не запираем.
SURVEY_DATE_PAYLOADS = {
    "today": "survey_date_today",
    "yesterday": "survey_date_yesterday",
    "other": "survey_date_other",
    "unknown": "survey_date_unknown",
}
_SURVEY_DATE_CHOICE_BY_PAYLOAD = {payload: choice for choice, payload in SURVEY_DATE_PAYLOADS.items()}
SURVEY_DATE_QUESTION = (
    "Когда сделаны фотографии? От даты зависит, можно ли по разбору "
    "назначать сроки обработки."
)
SURVEY_DATE_OTHER_PROMPT = "Напишите дату съёмки, например 03.09.2026."
SURVEY_DATE_RETRY = (
    "Не получилось разобрать дату, или она позже сегодняшней. "
    "Напишите дату, например 03.09.2026, или выберите вариант."
)


def _survey_date_buttons() -> list[list[dict]]:
    return [
        [
            {"type": "callback", "text": "Сегодня", "payload": SURVEY_DATE_PAYLOADS["today"]},
            {"type": "callback", "text": "Вчера", "payload": SURVEY_DATE_PAYLOADS["yesterday"]},
        ],
        [
            {"type": "callback", "text": "Другая дата", "payload": SURVEY_DATE_PAYLOADS["other"]},
            {"type": "callback", "text": "Не знаю", "payload": SURVEY_DATE_PAYLOADS["unknown"]},
        ],
    ]


def _intake_buttons() -> list[list[dict]]:
    return [
        [{"type": "callback", "text": COMPLETE_BUTTON_TEXT, "payload": SUBMIT_PAYLOAD}],
        [{"type": "callback", "text": PAPER_SHEET_BUTTON_TEXT, "payload": PAPER_SHEET_PAYLOAD}],
    ]


# AUDIT.md, К3 (решение владельца): листок с датой и номером поля – не кадр
# разбора. Принимается отдельным шагом: кнопка ставит в черновике
# awaiting_slot = paper, изображения следующего сообщения с вложениями
# сохраняются как листок (intake.save_paper_sheet), остаются на стороне А и
# в исходящий пакет не входят.
PAPER_SHEET_PAYLOAD = "intake_paper_sheet"
PAPER_SHEET_BUTTON_TEXT = "Прислать листок"
PAPER_SHEET_PROMPT_TEXT = (
    "Пришлите фото листка с датой и номером поля следующим сообщением. "
    "Листок останется у нас и в разбор не пойдёт."
)
PAPER_SHEET_RECEIVED_TEXT = "Листок принят, в разбор он не пойдёт."

UNSUPPORTED_ATTACHMENT_TEXT = "Принимаются фотографии, текст и голосовые — этот файл не подходит."
# 19.09.2026: геометка MAX – координаты для привязки и погоды, остаются у нас
# (TASK_geo_and_date_channels.md). Точнее всего – отправленная с поля.
GEO_ATTACHMENT_RECEIVED_TEXT = "Геометка принята. Точнее всего, если она отправлена с поля."


def _redact_log_payload(value, key=""):
    return sanitize_log_record(value, key=key or None)


def _log(kind, payload):
    safe_payload = _redact_log_payload(payload)
    atomic_append_text(
        LOG,
        f"– {kind}\n{json.dumps(safe_payload, ensure_ascii=False, indent=2)}\n",
    )


def _log_best_effort(kind, payload):
    try:
        _log(kind, payload)
    except OSError:
        pass


def _recover_ingress_on_start(store: webhook_ingress.IngressStore) -> dict[str, int]:
    total = {"requeued": 0, "ambiguous": 0}
    for _ in range(100):
        batch = store.recover_interrupted(batch_size=1000)
        for key in total:
            total[key] += batch[key]
        if batch["requeued"] < 1000 and batch["ambiguous"] < 1000:
            return total
    raise RuntimeError("ingress recovery exceeded startup safety bound")


@asynccontextmanager
async def lifespan(app: FastAPI):
    secret = webhook_ingress.validate_secret(os.environ.get("MAX_WEBHOOK_SECRET"))
    route_profile = os.environ.get("AGROSCAN_V7_MAX_ROUTE_PROFILE")
    if os.environ.get("AGROSCAN_V7_REQUIRE_MAX_ROUTE") == "1" and not route_profile:
        raise RuntimeError("qwen_only_route_profile_required")
    store = webhook_ingress.IngressStore(Path(os.environ.get("AGROPIPE_INGRESS_DB", INGRESS_DB)))
    store.initialize()
    app.state.webhook_secret = secret
    app.state.ingress_store = store
    app.state.ingress_wakeup = asyncio.Event()
    app.state.v7_max_forwarder = None
    app.state.exclusive_test_route = None
    guarded_route = os.environ.get("AGROSCAN_V7_TEST_ROUTE_PROFILE")
    if guarded_route:
        from agroscan_v7.pilot_hook import Pilot

        if route_profile:
            raise RuntimeError("max_ingress_ownership_conflict")
        app.state.exclusive_test_route = Pilot(guarded_route, secret)
    if route_profile:
        from agroscan_v7.ingress_bridge import MAXForwarder

        app.state.v7_max_forwarder = MAXForwarder.from_file(route_profile, secret)
        if app.state.v7_max_forwarder.bridge.exclusive_v7:
            # Keep the one authenticated webhook and ownership lookup only.
            # No legacy recovery, intake worker, owner inference or delivery.
            yield
            return

    recovery = _recover_ingress_on_start(store)
    state_recovery = startup_recovery_scan(intake.CASES_DIR)
    api = intake.MaxAPI(TOKEN)
    app.state.api = api
    task = asyncio.create_task(intake.run_delivery_loop(api, log=_log))
    # B3 (TASK_outcome_and_health.md): задача отдельная от run_delivery_loop
    # нарочно – если тот молча встанет (не упадёт процесс целиком, просто
    # перестанет продвигаться), эта продолжает работать в том же event loop
    # и заметит, что heartbeat.txt перестал обновляться.
    watchdog_task = asyncio.create_task(intake.run_heartbeat_watchdog(api, log=_log))
    ingress_task = asyncio.create_task(_run_ingress_worker(app))
    owner_workflow_task = asyncio.create_task(
        owner_workflow.run_owner_workflow_loop(
            api,
            release=STARTUP_RELEASE_SHA,
            log=_log,
        )
    )
    app.state.owner_workflow_task = owner_workflow_task
    _log_best_effort("ingress_recovery", recovery)
    _log_best_effort("case_state_recovery", state_recovery)
    try:
        yield
    finally:
        for background_task in (
            ingress_task, task, watchdog_task, owner_workflow_task
        ):
            background_task.cancel()
        await asyncio.gather(
            ingress_task,
            task,
            watchdog_task,
            owner_workflow_task,
            return_exceptions=True,
        )
        await api.aclose()


app = FastAPI(lifespan=lifespan)


@app.get("/webhook")
def health():
    return {"ok": True}


@app.get("/health")
def health_check():
    return {"status": "ok", "version": BOT_VERSION}


@app.get("/health/workflow")
def owner_workflow_health_check(request: Request):
    workflow_task = getattr(request.app.state, "owner_workflow_task", None)
    if workflow_task is None or workflow_task.done():
        return JSONResponse(
            {"status": "not_ready", "owner_workflow": "stopped"},
            status_code=503,
        )
    return {"status": "ready", "owner_workflow": "running"}


@app.get("/health/release")
def release_health_check():
    """Process-loaded release identity; it cannot change under a stale PID."""
    return {
        "status": "ok",
        "release": STARTUP_RELEASE_SHA,
        "sources": STARTUP_SOURCE_SHA256,
    }


async def handle_bot_started(body, api: intake.MaxAPI):
    user_id = body.get("user_id")
    if not user_id:
        return
    await api.send_text(
        user_id, GREETING,
        buttons=[
            [{"type": "callback", "text": "Новое обращение", "payload": NEW_CASE_PAYLOAD}],
            [{"type": "callback", "text": "Как снимать", "payload": HOW_TO_SHOOT_PAYLOAD}],
        ],
    )


class _DraftSink:
    """Куда складывать входящее: обычный случай – черновик пользователя.
    n_photos/n_files/n_bytes читают meta "на лету", save_* пишут файл и сразу
    поднимают счётчики в том же meta – после цикла meta.save_meta() одним
    вызовом, как было."""

    def __init__(self, user_id, meta, *, paper_sheet=False):
        self.user_id = user_id
        self.meta = meta
        self.paper_sheet = paper_sheet
        self.added_photos = self.added_voice = self.added_paper_sheets = 0
        self.added_location = False

    @property
    def n_photos(self):
        return self.meta.get("photos", 0)

    @property
    def n_files(self):
        return self.meta.get("photos", 0) + self.meta.get("voice", 0) + self.meta.get("paper_sheets", 0)

    @property
    def n_bytes(self):
        return self.meta.get("bytes", 0)

    def save_photo(self, content, ext, *, allow_batch_duplicate=False):
        if self.paper_sheet:
            # шаг «листок»: изображение – не кадр разбора, в photos/ не пишется
            saved = intake.save_paper_sheet(
                self.user_id, content, ext, allow_batch_duplicate=allow_batch_duplicate
            )
            if saved is None:
                return None
            self.meta["paper_sheets"] = self.meta.get("paper_sheets", 0) + 1
            self.meta["bytes"] = self.meta.get("bytes", 0) + len(content)
            self.added_paper_sheets += 1
            return saved
        saved = intake.save_photo(
            self.user_id, content, ext, allow_batch_duplicate=allow_batch_duplicate
        )
        if saved is None:
            return None  # то же фото уже в черновике – не считаем новым
        self.meta["photos"] = self.meta.get("photos", 0) + 1
        self.meta["bytes"] = self.meta.get("bytes", 0) + len(content)
        self.added_photos += 1
        return saved

    def save_voice(self, content, ext, *, allow_batch_duplicate=False):
        saved = intake.save_voice_raw(
            self.user_id, content, ext, allow_batch_duplicate=allow_batch_duplicate
        )
        if saved is None:
            return None
        self.meta["voice"] = self.meta.get("voice", 0) + 1
        self.meta["bytes"] = self.meta.get("bytes", 0) + len(content)
        self.added_voice += 1
        return saved

    def save_location(self, lat, lon):
        intake.save_draft_geo_attachment(self.user_id, lat, lon)
        self.added_location = True

    def reconcile_counts(self):
        root = intake.draft_dir(self.user_id)
        photos = root / "photos"
        photo_files = list(photos.iterdir()) if photos.is_dir() else []
        paper = root / intake.PAPER_SHEET_DIR
        paper_files = list(paper.iterdir()) if paper.is_dir() else []
        voice_files = [
            path
            for path in root.glob("voice*.*")
            if path.name != "voice_hashes.json"
        ]
        self.meta["photos"] = len([path for path in photo_files if path.is_file()])
        self.meta["voice"] = len([path for path in voice_files if path.is_file()])
        self.meta["paper_sheets"] = len([path for path in paper_files if path.is_file()])
        self.meta["bytes"] = sum(
            path.stat().st_size
            for path in [*photo_files, *voice_files, *paper_files]
            if path.is_file()
        )


class _CaseSink:
    """TASK_bot_ux.md, п.6 – окно дослания: тот же приёмный цикл, но пишет
    прямо в уже собранный кейс, а не в черновик. Счётчики читаются с диска
    один раз при создании (не из meta – после сборки черновика уже нет)."""

    def __init__(self, case_dir):
        self.case_dir = case_dir
        self._n_photos = intake.case_photo_count(case_dir)
        self._n_voice = len(list(case_dir.glob("voice*.mp3")))
        self._n_bytes = intake.case_total_bytes(case_dir)
        self.added_photos = self.added_voice = 0
        self.added_location = False

    @property
    def n_photos(self):
        return self._n_photos

    @property
    def n_files(self):
        return self._n_photos + self._n_voice

    @property
    def n_bytes(self):
        return self._n_bytes

    def save_photo(self, content, ext, *, allow_batch_duplicate=False):
        saved = intake.append_photo_to_case(
            self.case_dir, content, ext, allow_batch_duplicate=allow_batch_duplicate
        )
        if saved is None:
            return None  # то же фото уже в кейсе – не считаем новым
        self._n_photos += 1
        self._n_bytes += len(content)
        self.added_photos += 1
        return saved

    def save_location(self, lat, lon):
        intake.write_case_geo_attachment(self.case_dir, lat, lon)
        self.added_location = True

    def save_voice(self, content, ext, *, allow_batch_duplicate=False):
        saved = intake.append_voice_to_case(
            self.case_dir, content, ext, allow_batch_duplicate=allow_batch_duplicate
        )
        if saved is None:
            return None
        self._n_voice += 1
        self._n_bytes += len(content)
        self.added_voice += 1
        return saved


class AttachmentDownloadRetryable(RuntimeError):
    """A transient download failed before any staged attachment was saved."""


class AttachmentCommitRetryable(RuntimeError):
    """A durable manifest makes a partially committed attachment set resumable."""


async def _ingest_attachments(
    api,
    sink,
    attachments,
    *,
    fail_on_network=False,
    ingress_store: webhook_ingress.IngressStore | None = None,
    ingress_event_key: str | None = None,
):
    """Общий приёмный цикл для черновика и для дослания в кейс – различие
    только в sink. Возвращает (got_content, failed_network, failed_too_big,
    failed_limit, failed_unsupported)."""
    got_content = False
    failed_network = failed_too_big = failed_limit = failed_unsupported = 0
    staged = []
    staged_files = staged_photos = staged_bytes = 0

    existing_attachment_set = None
    if ingress_store is not None and ingress_event_key is not None:
        ingress_store.prepare_attachment_set(ingress_event_key, list(attachments))
        existing_attachment_set = ingress_store.attachment_set(ingress_event_key)

    terminal_positions = set()
    for item in (existing_attachment_set or {}).get("items", []):
        state = item.get("state")
        if state == "committed":
            reference = item.get("artifact_reference")
            artifact_hash = item.get("artifact_sha256")
            target = None
            if isinstance(reference, str):
                candidate = (intake.CASES_DIR / reference).resolve(strict=False)
                cases_root = intake.CASES_DIR.resolve(strict=False)
                if candidate != cases_root and cases_root in candidate.parents:
                    target = candidate
            if (
                target is None
                or not target.is_file()
                or not isinstance(artifact_hash, str)
                or sha256_file(target) != artifact_hash
            ):
                if target is not None and target.is_file():
                    atomic_unlink(target)
                if isinstance(item.get("content_sha256"), str) and target is not None:
                    intake.forget_media_hash_for_artifact(
                        target, str(item.get("kind")), item["content_sha256"]
                    )
                ingress_store.reset_attachment(ingress_event_key, int(item["position"]))
                continue
        if state in {
            "committed",
            "duplicate",
            "accepted_location",
            "rejected_unsupported",
            "rejected_limit",
            "rejected_too_large",
        }:
            terminal_positions.add(int(item["position"]))
    prior_content_hashes = {
        item["content_sha256"]
        for item in (existing_attachment_set or {}).get("items", [])
        if item.get("content_sha256")
        and item.get("state") == "committed"
        and int(item["position"]) in terminal_positions
    }

    for position, att in enumerate(attachments, start=1):
        if position in terminal_positions:
            got_content = True
            continue
        kind = att.get("type")
        url = (att.get("payload") or {}).get("url")

        # 19.09.2026: геометка – не медиа. Не скачивается, в счёт кадров и в
        # учёт медиа не входит; точка пишется сразу (повтор события после сбоя
        # найдёт позицию конечной). Неверные числа – отказ, как раньше.
        if kind == "location":
            point = intake.parse_location_attachment(att)
            if point is not None:
                sink.save_location(*point)
                got_content = True
                if ingress_store is not None and ingress_event_key is not None:
                    ingress_store.record_attachment(
                        ingress_event_key, position, state="accepted_location"
                    )
                continue

        # TASK_bot_ux.md, п.8: стикер, видеокружок, документ и т.п. – тип
        # вложения не image/audio (AttachmentTypes: image, video, audio,
        # file, sticker, contact, share, location). Раньше тихо
        # пропускались, ни один счётчик отказа не срабатывал.
        if kind not in ("image", "audio") or not url:
            failed_unsupported += 1
            if ingress_store is not None and ingress_event_key is not None:
                ingress_store.record_attachment(
                    ingress_event_key, position, state="rejected_unsupported"
                )
            continue

        if (sink.n_files + staged_files >= intake.MAX_DRAFT_FILES
                or sink.n_bytes + staged_bytes >= intake.MAX_DRAFT_TOTAL_BYTES):
            failed_limit += 1
            if ingress_store is not None and ingress_event_key is not None:
                ingress_store.record_attachment(
                    ingress_event_key, position, state="rejected_limit"
                )
            continue
        if kind == "image" and sink.n_photos + staged_photos >= intake.MAX_DRAFT_PHOTOS:
            failed_limit += 1
            if ingress_store is not None and ingress_event_key is not None:
                ingress_store.record_attachment(
                    ingress_event_key, position, state="rejected_limit"
                )
            continue

        try:
            content, ctype = await api.download(url)
        except intake.AttachmentTooLarge:
            _log_best_effort("download_too_large", {"type": kind})
            failed_too_big += 1
            if ingress_store is not None and ingress_event_key is not None:
                ingress_store.record_attachment(
                    ingress_event_key, position, state="rejected_too_large"
                )
            continue
        except httpx.HTTPError:
            _log_best_effort("download_error", {"type": kind, "category": "http_error"})
            if fail_on_network:
                for _, _, staged_file, _, _ in staged:
                    staged_file.close()
                raise AttachmentDownloadRetryable("attachment_download")
            failed_network += 1
            continue

        if sink.n_bytes + staged_bytes + len(content) > intake.MAX_DRAFT_TOTAL_BYTES:
            failed_limit += 1
            if ingress_store is not None and ingress_event_key is not None:
                ingress_store.record_attachment(
                    ingress_event_key, position, state="rejected_limit"
                )
            continue

        ctype = ctype.split(";")[0].strip()
        # TASK_bot_ux.md, п.8: неподдерживаемый формат изображения/аудио –
        # раньше молча подставлялось "jpg"/"ogg" по умолчанию (.get(ctype,
        # "jpg")), файл принимался под чужим расширением вместо явного
        # отказа – PIL/ffmpeg могли споткнуться об это уже при сборке кейса,
        # без всякой связи с исходной причиной.
        content_sha256 = hashlib.sha256(content).hexdigest()
        allow_batch_duplicate = kind == "audio" and content_sha256 in prior_content_hashes
        prior_content_hashes.add(content_sha256)
        if kind == "image":
            ext = intake.IMAGE_EXT.get(ctype)
            if ext is None:
                failed_unsupported += 1
                if ingress_store is not None and ingress_event_key is not None:
                    ingress_store.record_attachment(
                        ingress_event_key, position, state="rejected_unsupported"
                    )
                continue
            if fail_on_network:
                staged_file = tempfile.SpooledTemporaryFile(max_size=2 * 1024 * 1024)
                staged_file.write(content)
                staged_file.seek(0)
                staged.append((position, kind, staged_file, len(content), ext))
                staged_files += 1
                staged_photos += 1
                staged_bytes += len(content)
            else:
                sink.save_photo(
                    content, ext, allow_batch_duplicate=allow_batch_duplicate
                )
        else:
            ext = intake.AUDIO_EXT.get(ctype)
            if ext is None:
                failed_unsupported += 1
                if ingress_store is not None and ingress_event_key is not None:
                    ingress_store.record_attachment(
                        ingress_event_key, position, state="rejected_unsupported"
                    )
                continue
            if fail_on_network:
                staged_file = tempfile.SpooledTemporaryFile(max_size=2 * 1024 * 1024)
                staged_file.write(content)
                staged_file.seek(0)
                staged.append((position, kind, staged_file, len(content), ext))
                staged_files += 1
                staged_bytes += len(content)
            else:
                sink.save_voice(
                    content, ext, allow_batch_duplicate=allow_batch_duplicate
                )
        got_content = True
        if ingress_store is not None and ingress_event_key is not None:
            ingress_store.record_attachment(
                ingress_event_key,
                position,
                state="downloaded",
                content_sha256=content_sha256,
                size_bytes=len(content),
                extension=ext,
            )

    try:
        commit_hashes = {
            item["content_sha256"]
            for item in (existing_attachment_set or {}).get("items", [])
            if item.get("content_sha256")
            and item.get("state") == "committed"
            and int(item["position"]) in terminal_positions
        }
        for position, kind, staged_file, _, ext in staged:
            content = staged_file.read()
            content_sha256 = hashlib.sha256(content).hexdigest()
            allow_batch_duplicate = kind == "audio" and content_sha256 in commit_hashes
            commit_hashes.add(content_sha256)
            try:
                saved = (
                    sink.save_photo(
                        content, ext, allow_batch_duplicate=allow_batch_duplicate
                    )
                    if kind == "image"
                    else sink.save_voice(
                        content, ext, allow_batch_duplicate=allow_batch_duplicate
                    )
                )
            except Exception as exc:
                raise AttachmentCommitRetryable("attachment_commit") from exc
            if ingress_store is not None and ingress_event_key is not None:
                artifact_reference = None
                artifact_sha256 = None
                if saved is not None:
                    artifact_reference = saved.resolve().relative_to(
                        intake.CASES_DIR.resolve()
                    ).as_posix()
                    artifact_sha256 = sha256_file(saved)
                ingress_store.record_attachment(
                    ingress_event_key,
                    position,
                    state="committed" if saved is not None else "duplicate",
                    artifact_reference=artifact_reference,
                    artifact_sha256=artifact_sha256,
                )
    finally:
        for _, _, staged_file, _, _ in staged:
            staged_file.close()

    if ingress_store is not None and ingress_event_key is not None:
        ingress_store.complete_attachment_set(ingress_event_key)

    return got_content, failed_network, failed_too_big, failed_limit, failed_unsupported


async def _send_failure_messages(api, user_id, failed_network, failed_too_big, failed_limit, failed_unsupported):
    # AUDIT4, дефект 9: раньше при неудачном скачивании бот молчал, человек
    # решал, что материал дошёл. Ссылка на вложение у MAX живёт около суток –
    # сказать нужно сразу, повторной попытки позже уже не будет.
    if failed_network:
        word = _ru_plural(failed_network, "вложение", "вложения", "вложений")
        await api.send_text(
            user_id,
            f"Не получилось скачать {failed_network} {word} – пришлите ещё раз "
            f"прямо сейчас, ссылка живёт около суток.",
        )
    if failed_too_big:
        word = _ru_plural(failed_too_big, "вложение", "вложения", "вложений")
        verb = "не принято" if failed_too_big == 1 else "не приняты"
        mb = intake.MAX_ATTACHMENT_BYTES // (1024 * 1024)
        await api.send_text(
            user_id,
            f"{failed_too_big} {word} {verb}: больше {mb} МБ. Пришлите файл меньшего размера.",
        )
    if failed_limit:
        word = _ru_plural(failed_limit, "вложение", "вложения", "вложений")
        verb = "не принято" if failed_limit == 1 else "не приняты"
        mb = intake.MAX_DRAFT_TOTAL_BYTES // (1024 * 1024)
        await api.send_text(
            user_id,
            f"Пакет уже большой (лимит {intake.MAX_DRAFT_FILES} файлов, "
            f"{intake.MAX_DRAFT_PHOTOS} фото или {mb} МБ) – {failed_limit} {word} {verb}. "
            "Нажмите «Материалы загружены» с тем, что уже пришло, "
            "остальное – отдельным обращением.",
        )
    if failed_unsupported:
        await api.send_text(user_id, UNSUPPORTED_ATTACHMENT_TEXT)


async def _handle_owner_command(text, user_id, api: intake.MaxAPI) -> bool:
    """TASK_polish_queue.md, блок B2: текстовая команда "повторить <id>" –
    тот же путь, что и кнопка "Повторить" на сообщении о сдаче попыток.
    True – команда распознана и обработана, дальше сообщение не идёт в
    приём материала."""
    if not text or not intake.is_owner(user_id):
        return False
    m = _RETRY_COMMAND_RE.match(text.strip())
    if not m:
        return False
    await api.send_text(user_id, intake.retry_stuck_case(m.group(1), log=_log))
    return True


async def handle_message_created(
    body,
    api: intake.MaxAPI,
    *,
    retry_attachment_downloads=False,
    ingress_store: webhook_ingress.IngressStore | None = None,
    ingress_event_key: str | None = None,
):
    msg = body.get("message") or {}
    sender = msg.get("sender") or {}
    user_id = sender.get("user_id")
    if not user_id:
        return
    b = msg.get("body") or {}
    attachments = b.get("attachments") or []
    text = b.get("text")

    if await _handle_owner_command(text, user_id, api):
        return

    # TASK_outcome_and_health.md, блок A2, шаг 2: свободный текст "что
    # именно оказалось" – если у этого user_id сейчас открыт этот шаг
    # опроса, текст идёт туда, а не в черновик обычным комментарием.
    # Вложения в этом же сообщении (редкий случай) в этот ход не
    # обрабатываются, как и у похожего переспроса обязательных полей ниже.
    if text and await intake.handle_outcome_text_reply(user_id, text, api, log=_log):
        return

    if not attachments and not text and b.get("link"):
        # TASK_bot_ux.md, п.8: пересланное или ответное сообщение без своих
        # вложений и текста – MAX кладёт это в body.link, не в attachments
        # (tamtam-bot-api-schema: MessageBody.link, тот же протокол, что
        # у MAX). Раньше уходило в тишину: ни один счётчик отказов не видел
        # такое сообщение вовсе.
        await api.send_text(user_id, UNSUPPORTED_ATTACHMENT_TEXT)
        return

    async with intake.get_user_lock(user_id):
        # TASK_bot_ux.md, п.6: материал от обычного пользователя в течение
        # получаса после сборки кейса дополняет его, а не заводит кейс-
        # близнец (наблюдалось живьём: два кейса с разницей в минуту).
        #
        # Owner-only workflow начинает обработку сразу после commit. После
        # этой границы media set уже является входом privacy/provider stages,
        # поэтому следующее сообщение владельца всегда открывает новый
        # implicit intake. Иначе terminal BLOCKED/готовый кейс продолжал
        # поглощать новый реальный материал через окно дослания.
        # Шаг «листок» (К3) идёт только в черновик: окно дослания писало бы
        # изображение в photos/ собранного кейса, то есть в исходящий пакет.
        awaiting_paper_sheet = (
            intake.load_meta(user_id).get("awaiting_slot") == intake.PAPER_SHEET_SLOT
        )
        recent_case = (
            None
            if (
                awaiting_paper_sheet
                or intake.explicit_intake_session_active(user_id)
                or __import__("client_access").enabled()
                or intake.is_owner(user_id)
            )
            else intake.recent_case_dir(user_id)
        )
        if recent_case is not None:
            intake.begin_case_mutation(recent_case, "append_material")
            sink = _CaseSink(recent_case)
            got_content, fn, ftb, fl, fu = await _ingest_attachments(
                api,
                sink,
                attachments,
                fail_on_network=retry_attachment_downloads,
                ingress_store=ingress_store,
                ingress_event_key=ingress_event_key,
            )

            added_text = False
            if text:
                intake.append_text_to_case(recent_case, text)
                added_text = True
                got_content = True

            if sink.added_photos or sink.added_voice or added_text or sink.added_location:
                intake.bump_intake_counts(recent_case, sink.added_photos, sink.added_voice, added_text)

            intake.refresh_committed_media_invariants(recent_case)
            intake.finish_case_mutation(recent_case)

            if sink.added_photos or sink.added_voice or added_text:
                parts = []
                if sink.added_photos:
                    parts.append(f"+{sink.added_photos} фото")
                if sink.added_voice:
                    parts.append("+голосовое")
                if added_text:
                    parts.append("+текст")
                if sink.added_location:
                    parts.append("+геометка")
                _log("case_augmented", {"case_id": recent_case.name, "user_id": user_id,
                                         "photos": sink.added_photos, "voice": sink.added_voice,
                                         "text": added_text})
                await intake.notify_owner(
                    api, f"Кейс {recent_case.name} дополнен: {', '.join(parts)}.", _log)

            await _send_failure_messages(api, user_id, fn, ftb, fl, fu)
            if got_content:
                await api.send_text(user_id, "Дополнение принято, спасибо.")
            return

        # TASK_bot_ux.md, п.9: возврат через неделю не должен склеить старые
        # недосланные кадры с новыми в одном пакете – если черновик уже
        # признан брошенным (тот же порог, что и уведомление владельцу),
        # архивируем его и начинаем приём заново.
        intake.reset_draft_if_stale(user_id, log=_log)
        intake.ensure_intake_session(user_id)

        meta = intake.load_meta(user_id)

        # Шаг даты, кнопка «Другая дата»: следующий текст – дата съёмки.
        # Неразборчиво или позже сегодняшней – переспрос с кнопками шага, а
        # сам текст остаётся комментарием, не выбрасывается. Вложения этого
        # же сообщения принимаются ниже обычным порядком: у события в MAX нет
        # «следующего хода», ссылки на файлы живут сутки
        # (AUDIT_fable_2026-09-21.md, §7.2; TAILS.md Ф25).
        if meta.get("awaiting_survey_date") and text:
            claimed = intake.apply_survey_date_reply(meta, text)
            if claimed is None:
                intake.append_text(user_id, text)
                meta["texts"] = meta.get("texts", 0) + 1
            intake.save_meta(user_id, meta)
            if claimed is None:
                await api.send_text(user_id, SURVEY_DATE_RETRY, buttons=_survey_date_buttons())
            else:
                await api.send_text(
                    user_id,
                    f"Записал дату съёмки: {claimed}. Можно нажимать «Материалы загружены».",
                    buttons=_intake_buttons(),
                )
            if not attachments:
                return
            text = None  # текст разобран, дальше – только вложения

        # TASK_polish_queue.md, блок B3: ответ на переспрос обязательных
        # полей (см. handle_message_callback, SUBMIT_PAYLOAD) – разбирается
        # отдельно от обычного приёма, чтобы не задваивать текст и полем,
        # и комментарием. Вложения этого же сообщения – ниже, обычным
        # порядком, в этот же ход.
        elif meta.get("awaiting_fields") and text:
            parsed, leftover = intake.parse_fields_reply(text)
            meta.setdefault("fields", {}).update(parsed)
            meta["awaiting_fields"] = False
            intake.save_meta(user_id, meta)
            if leftover:
                intake.append_text(user_id, leftover)
            if parsed:
                confirm = "Записал: " + "; ".join(f"{k} — {v}" for k, v in parsed.items()) + "."
            else:
                confirm = "Принял как комментарий."
            await api.send_text(
                user_id, confirm + " Можно нажимать «Материалы загружены».",
                buttons=_intake_buttons(),
            )
            if not attachments:
                return
            text = None

        if not meta.get("name"):
            meta["name"] = sender.get("name") or " ".join(
                p for p in (sender.get("first_name"), sender.get("last_name")) if p) or None

        paper_sheet_step = meta.get("awaiting_slot") == intake.PAPER_SHEET_SLOT and bool(attachments)
        sink = _DraftSink(user_id, meta, paper_sheet=paper_sheet_step)
        got_content, failed_network, failed_too_big, failed_limit, failed_unsupported = \
            await _ingest_attachments(
                api,
                sink,
                attachments,
                fail_on_network=retry_attachment_downloads,
                ingress_store=ingress_store,
                ingress_event_key=ingress_event_key,
            )
        sink.reconcile_counts()
        if paper_sheet_step:
            # шаг закрывается первым сообщением с вложениями, текст без
            # вложений его не закрывает
            meta["awaiting_slot"] = None

        if text:
            intake.apply_intake_text_fields(meta, text)
            intake.append_text(user_id, text)
            meta["texts"] = meta.get("texts", 0) + 1
            got_content = True

        failed_total = failed_network + failed_too_big + failed_limit + failed_unsupported
        if not got_content and not failed_total and not paper_sheet_step:
            return

        intake.save_meta(user_id, meta)

        await _send_failure_messages(api, user_id, failed_network, failed_too_big, failed_limit, failed_unsupported)

        if not got_content:
            return

        if sink.added_location:
            await api.send_text(user_id, GEO_ATTACHMENT_RECEIVED_TEXT)

        if paper_sheet_step and sink.added_paper_sheets:
            await api.send_text(user_id, PAPER_SHEET_RECEIVED_TEXT, buttons=_intake_buttons())
        elif meta.get("awaiting_recount"):
            # Досыл после отказа по недобору фото – раньше здесь было тихо,
            # потому что "greeted" уже стоял с первого кадра и в этот блок
            # код вообще не заходил (баг из практики, см. handle_message_callback).
            # Пользователь должен увидеть новый счёт и снова получить кнопку.
            photos_n = meta.get("photos", 0)
            word = _ru_plural(photos_n, "фотография", "фотографии", "фотографий")
            if photos_n >= intake.MIN_CASE_PHOTOS:
                recount_text = (
                    f"Принято {photos_n} {word} – можно нажимать "
                    "«Материалы загружены»."
                )
            else:
                recount_text = (f"Принято {photos_n} {word}, нужно хотя бы "
                                 f"{intake.MIN_CASE_PHOTOS}. Пришлите ещё.")
            await api.send_text(
                user_id, recount_text,
                buttons=_intake_buttons(),
            )
            meta["awaiting_recount"] = False
            intake.save_meta(user_id, meta)
        elif not meta.get("greeted"):
            await api.send_text(
                user_id, RECEIVED_TEXT,
                buttons=_intake_buttons(),
            )
            meta["greeted"] = True
            intake.save_meta(user_id, meta)


async def _handle_owner_case_action(payload: str, cb: dict, api: intake.MaxAPI, callback_id: str) -> None:
    """approve:<id> / retry:<id> (TASK_polish_queue.md, блок B1/B2) – только
    владелец, чужие нажатия получают нейтральный ответ, действие не
    выполняется (ни APPROVED, ни сброс STUCK)."""
    user_id = (cb.get("user") or {}).get("user_id")
    if not intake.is_owner(user_id):
        await api.answer_callback(callback_id, "Эта кнопка не для вас.")
        return
    if payload.startswith(intake.APPROVE_PAYLOAD_PREFIX):
        case_id = payload[len(intake.APPROVE_PAYLOAD_PREFIX):]
        result = intake.approve_case(case_id, log=_log)
    else:
        case_id = payload[len(intake.RETRY_PAYLOAD_PREFIX):]
        result = intake.retry_stuck_case(case_id, log=_log)
    await api.answer_callback(callback_id, result)


async def handle_message_callback(body, api: intake.MaxAPI):
    cb = body.get("callback") or {}
    payload = cb.get("payload")
    callback_id = cb.get("callback_id")
    if not callback_id:
        return

    if payload == HOW_TO_SHOOT_PAYLOAD:
        await api.answer_callback(callback_id, HOW_TO_SHOOT)
        return

    if payload == NEW_CASE_PAYLOAD:
        user_id = (cb.get("user") or {}).get("user_id")
        if not user_id:
            return
        async with intake.get_user_lock(user_id):
            result = intake.start_new_intake(user_id, action_id=callback_id)
        if result["archived_draft"]:
            _log("intake_draft_separated", {"user_id": user_id})
        await api.answer_callback(callback_id, "Новое обращение начато.")
        await api.send_text(
            user_id,
            "Пришлите описание и 3–8 фотографий. Когда закончите, нажмите «Материалы загружены».",
            buttons=[[{"type": "callback", "text": "Как снимать", "payload": HOW_TO_SHOOT_PAYLOAD}]],
        )
        return

    if payload == PAPER_SHEET_PAYLOAD:
        user_id = (cb.get("user") or {}).get("user_id")
        if not user_id:
            return
        async with intake.get_user_lock(user_id):
            intake.reset_draft_if_stale(user_id, log=_log)
            intake.ensure_intake_session(user_id)
            meta = intake.load_meta(user_id)
            meta["awaiting_slot"] = intake.PAPER_SHEET_SLOT
            intake.save_meta(user_id, meta)
        await api.answer_callback(callback_id, PAPER_SHEET_PROMPT_TEXT)
        return

    if payload and (payload.startswith(intake.APPROVE_PAYLOAD_PREFIX)
                    or payload.startswith(intake.RETRY_PAYLOAD_PREFIX)):
        await _handle_owner_case_action(payload, cb, api, callback_id)
        return

    # TASK_outcome_and_health.md, блок A: опрос про результат – кнопка
    # "Сообщить результат" на сообщении о доставке и все шаги трёхшагового
    # опроса. Доступна отправителю кейса, не владельцу (проверка внутри).
    if payload and payload.startswith("outcome_"):
        user_id = (cb.get("user") or {}).get("user_id")
        if await intake.handle_outcome_callback(payload, user_id, api, callback_id, log=_log):
            return

    if payload in _SURVEY_DATE_CHOICE_BY_PAYLOAD:
        user_id = (cb.get("user") or {}).get("user_id")
        if not user_id:
            return
        choice = _SURVEY_DATE_CHOICE_BY_PAYLOAD[payload]
        async with intake.get_user_lock(user_id):
            meta = intake.load_meta(user_id)
            intake.apply_survey_date_choice(meta, choice)
            intake.save_meta(user_id, meta)
        if choice == "other":
            await api.answer_callback(callback_id, SURVEY_DATE_OTHER_PROMPT)
            await api.send_text(user_id, SURVEY_DATE_OTHER_PROMPT)
            return
        # ответ записан – сборка продолжается тем же путём, что кнопка
        # «Отправить как есть»: шаг даты показывается только после ворот
        # переспроса полей, повторять переспрос нельзя; остальные ворота
        # (число кадров, дневной лимит, сама дата) проверяются заново
        await handle_message_callback(
            {"callback": {"callback_id": callback_id, "payload": SUBMIT_ASIS_PAYLOAD,
                          "user": {"user_id": user_id}}},
            api,
        )
        return

    if payload not in (SUBMIT_PAYLOAD, SUBMIT_ASIS_PAYLOAD):
        return
    user_id = (cb.get("user") or {}).get("user_id")
    if not user_id:
        return

    case_id = None
    incomplete_warning = ""
    async with intake.get_user_lock(user_id):
        meta = intake.load_meta(user_id)
        if not (meta.get("photos") or meta.get("voice") or meta.get("texts")):
            await api.answer_callback(callback_id, "Материалов не нашлось, пришлите фото или голосовое ещё раз.")
            return

        # TASK_bot_ux.md, п.5: раньше кейс собирался и при нуле кадров –
        # проверено живьём, человек прислал одну точку и получил
        # "принято в работу". Порог – три кадра, меньше – счёт, а не отказ.
        photos_n = meta.get("photos", 0)
        if photos_n < intake.MIN_CASE_PHOTOS:
            word = _ru_plural(photos_n, "фотография", "фотографии", "фотографий")
            # Баг из практики: answer_callback только снимает "зависшую"
            # кнопку (TASK_intake.md, п.104-105), новую клавиатуру не шлёт –
            # а исходная с "Отправить" была прикреплена к самому первому
            # сообщению черновика и на экране пользователя уже не видна.
            # Без свежей кнопки текст "нажмите «Отправить» снова" лжёт.
            meta["awaiting_recount"] = True
            intake.save_meta(user_id, meta)
            await api.answer_callback(
                callback_id,
                f"Принято {photos_n} {word}, нужно хотя бы {intake.MIN_CASE_PHOTOS}. "
                f"Пришлите ещё и нажмите «Материалы загружены» снова.",
            )
            await api.send_text(
                user_id,
                "Присылайте фотографии, когда будут готовы – "
                "нажмите «Материалы загружены».",
                buttons=_intake_buttons(),
            )
            return
        if photos_n < 5:
            # полный набор события "обращение" – пять слотов (К3: БУМАЖКА
            # не запрашивается)
            incomplete_warning = (" Кадров меньше полного набора (3–4 из 5) – "
                                   "достоверность разбора будет ниже.")

        # AUDIT4, дефект 13: ничем не было ограничено число кейсов от одного
        # пользователя в сутки – ни для повторных нажатий по ошибке, ни для
        # умышленного злоупотребления.
        daily_budget = intake.daily_case_budget(user_id)
        _log("daily_case_budget_checked", daily_budget)
        if daily_budget["remaining"] == 0:
            await api.answer_callback(
                callback_id,
                f"Сегодня уже принято {daily_budget['limit']} обращений с вашего "
                f"аккаунта – дневной лимит. Лимит обновится в 00:00 по времени сервера. "
                f"Напишите нам напрямую, если это не повтор.",
            )
            return

        # TASK_polish_queue.md, блок B3: кейс 2026-09-04_001 приехал без
        # культуры, региона, хозяйства и даты съёмки – разбор ушёл в
        # вырожденный режим, хотя фото было достаточно. Один переспрос за
        # черновик (fields_asked), пропускается кнопкой "Отправить как есть"
        # (SUBMIT_ASIS_PAYLOAD) – в переспрос не запирать.
        if payload == SUBMIT_PAYLOAD and not meta.get("fields_asked") and not meta.get("fields"):
            meta["fields_asked"] = True
            meta["awaiting_fields"] = True
            intake.save_meta(user_id, meta)
            await api.answer_callback(callback_id, "Есть пара вопросов, смотрите чат.")
            await api.send_text(
                user_id, intake.build_fields_prompt(),
                buttons=[[{"type": "callback", "text": "Отправить как есть", "payload": SUBMIT_ASIS_PAYLOAD}]],
            )
            return

        # Шаг даты съёмки – после переспроса полей, до сборки, для обеих
        # кнопок: «Отправить как есть» его не пропускает. Дата, уже названная
        # в полях или тексте, шаг закрывает.
        if intake.survey_date_step_pending(meta):
            await api.answer_callback(callback_id, "Остался один вопрос, смотрите чат.")
            await api.send_text(user_id, SURVEY_DATE_QUESTION, buttons=_survey_date_buttons())
            return

        try:
            case_id, summary = await intake.assemble_case(user_id, meta, api=api, log=_log)
        except Exception:
            # TASK_bot_ux.md, п.7: внутренний сбой при сборке – извинение и
            # просьба повторить человеку, владелец узнаёт отдельно, не только
            # из webhook.log. Черновик не теряется: assemble_case чистит
            # только частично собранный case_dir, черновик остаётся на месте
            # (см. intake.assemble_case) – "попробуйте ещё раз" не пустые слова.
            _log("assembly_error", {"user_id": user_id, "trace": traceback.format_exc()})
            await api.answer_callback(
                callback_id,
                "Извините, не получилось собрать материал – "
                "нажмите «Материалы загружены» ещё раз.",
            )
            await intake.notify_owner(
                api, f"Сбой при сборке кейса, user_id {user_id} — подробности в webhook.log "
                     f"(assembly_error).", _log)
            return

    await api.answer_callback(callback_id, summary + incomplete_warning)
    await asyncio.sleep(0.6)
    await api.send_text(user_id, "Принято в работу.")


async def _dispatch_durable_event(
    body,
    api: intake.MaxAPI,
    *,
    store: webhook_ingress.IngressStore | None = None,
    event_key: str | None = None,
    public_menu_bot: str | None = None,
):
    if public_menu_bot is not None:
        from agroscan_v7 import navigation
        from agroscan_v7.max_http import valid_message_id

        if reply := navigation.public_reply(body, public_menu_bot):
            receipt = await api.send_text(reply.recipient, reply.text, **navigation.options(reply.kind, phone_onboarding=True))
            message = receipt["message"]
            if (str(message["recipient"]["user_id"]) != reply.recipient
                    or not valid_message_id(message["body"]["mid"])):
                raise ValueError("invalid_menu_ack")
            return reply.kind
    import client_access
    uid = _durable_event_user_id(body)
    import autonomous
    if autonomous.enabled():
        import dashboard.config as config
        root=Path(os.environ.get('AGROPIPE_STATE_DIR',config.STATE_DIR))
        if autonomous.notification_echo(body,intake.CASES_DIR,root):return
    if '_agroscan_access' in body:
        result = 'activation_denied'
        if client_access.enabled():
            result = client_access.store().activate(event_key=event_key, uid=uid,
                                                     code_hash=body['_agroscan_access'])
        if result == 'activated' and autonomous.enabled() and intake.OWNER_USER_ID:
            await autonomous.notice(api,root/'owner-notifications','activation_'+event_key.removeprefix('max:'),
                int(intake.OWNER_USER_ID),text='AGROSCAN: новый участник активировал приглашение. Доступен в разделе доступа.')
        await api.send_text(uid, 'Доступ активирован. Отправьте материалы обращения.' if result == 'activated'
                            else 'Активация не выполнена. Проверьте приглашение у владельца.')
        return
    if client_access.enabled() and not intake.is_owner(uid):
        resume = (body['update_type'] == 'message_callback'
                  and body['callback'].get('payload') in {SUBMIT_PAYLOAD, SUBMIT_ASIS_PAYLOAD}
                  and client_access.can_resume_intake(uid))
        if not resume and not client_access.store().can_start(uid):
            if autonomous.enabled() and intake.OWNER_USER_ID:
                await autonomous.notice(api,root/'owner-notifications','quota',int(intake.OWNER_USER_ID))
            if body['update_type'] == 'message_callback':
                await api.answer_callback(body['callback']['callback_id'], 'Доступ недоступен или квота исчерпана.')
            await api.send_text(uid, f'Для доступа получите приглашение у владельца и отправьте /activate КОД. Ваш MAX ID: {uid}')
            return
    update_type = body["update_type"]
    if update_type == "bot_started":
        await handle_bot_started(body, api)
    elif update_type == "message_created":
        await handle_message_created(
            body,
            api,
            retry_attachment_downloads=True,
            ingress_store=store,
            ingress_event_key=event_key,
        )
    elif update_type == "message_callback":
        await handle_message_callback(body, api)


def _durable_event_user_id(payload: dict) -> str | int:
    update_type = payload.get("update_type")
    if update_type == "message_created":
        return ((payload.get("message") or {}).get("sender") or {}).get("user_id", "unknown")
    if update_type == "message_callback":
        return ((payload.get("callback") or {}).get("user") or {}).get("user_id", "unknown")
    return (payload.get("user") or payload).get("user_id", "unknown")


async def process_one_ingress_event(
    store: webhook_ingress.IngressStore,
    api: intake.MaxAPI,
    *,
    public_menu_bot: str | None = None,
) -> bool:
    claimed = store.claim_next()
    if claimed is None:
        return False

    event_ref = claimed.event_key[-12:]
    repo_root = intake.CASES_DIR.resolve(strict=False).parent
    user_id = _durable_event_user_id(claimed.payload)
    with recovery_snapshot_lock(repo_root, exclusive=False):
        with ingress_user_lock(intake.CASES_DIR, user_id):
            try:
                store.mark_mutation_started(claimed.event_key)
            except webhook_ingress.IngressStorageError:
                _log_best_effort(
                    "ingress_processing_error",
                    {"event_ref": event_ref, "category": "mutation_checkpoint_unavailable"},
                )
                raise

            try:
                result_kind = await _dispatch_durable_event(
                    claimed.payload,
                    api,
                    store=store,
                    event_key=claimed.event_key,
                    public_menu_bot=public_menu_bot,
                )
            except AttachmentDownloadRetryable as exc:
                category = str(exc)
                retry_delays = (60, 150, 375)
                delay = retry_delays[min(claimed.attempt - 1, len(retry_delays) - 1)]
                state = store.mark_failed_retryable(
                    claimed.event_key,
                    category,
                    delay_seconds=delay,
                    max_attempts=INGRESS_MAX_ATTEMPTS,
                )
                _log_best_effort(
                    "ingress_processing_result",
                    {"event_ref": event_ref, "state": state, "category": category},
                )
            except AttachmentCommitRetryable as exc:
                state = store.mark_failed_retryable(
                    claimed.event_key,
                    str(exc),
                    delay_seconds=0,
                    max_attempts=INGRESS_MAX_ATTEMPTS,
                )
                _log_best_effort(
                    "ingress_processing_result",
                    {"event_ref": event_ref, "state": state, "category": str(exc)},
                )
            except Exception as exc:
                store.mark_failed_terminal(claimed.event_key, "ambiguous_processing_error")
                _log_best_effort(
                    "ingress_processing_result",
                    {
                        "event_ref": event_ref,
                        "state": "failed_terminal",
                        "category": "ambiguous_processing_error",
                        "exception_type": type(exc).__name__,
                    },
                )
            else:
                state = store.event_state(claimed.event_key)
                if state is None:
                    raise webhook_ingress.IngressStorageError("event_disappeared")
                webhook_ingress.commit_business_effect(
                    intake.CASES_DIR,
                    event_key=claimed.event_key,
                    payload_hash=state["payload_hash"],
                    effect_kind=result_kind or claimed.event_type,
                )
                store.mark_processed(
                    claimed.event_key,
                    effect_kind=result_kind or claimed.event_type,
                )
                _log_best_effort(
                    "ingress_processing_result",
                    {"event_ref": event_ref, "state": "processed", "category": "processed"},
                )
    return True


async def _run_ingress_worker(app: FastAPI):
    store: webhook_ingress.IngressStore = app.state.ingress_store
    api: intake.MaxAPI = app.state.api
    wakeup: asyncio.Event = app.state.ingress_wakeup
    try:
        redacted = store.redact_processed_payloads(INGRESS_PAYLOAD_RETENTION_DAYS)
        if redacted:
            _log_best_effort("ingress_payload_retention", {"redacted": redacted})
    except webhook_ingress.IngressStorageError as exc:
        _log_best_effort("ingress_storage_error", {"category": exc.category})

    while True:
        try:
            guarded_route = getattr(app.state, "exclusive_test_route", None)
            worked = await process_one_ingress_event(
                store, api, public_menu_bot=guarded_route.public_menu_bot if guarded_route else None,
            )
        except webhook_ingress.IngressStorageError as exc:
            _log_best_effort("ingress_storage_error", {"category": exc.category})
            await asyncio.sleep(INGRESS_POLL_SECONDS)
            continue
        if worked:
            continue
        wakeup.clear()
        try:
            await asyncio.wait_for(wakeup.wait(), timeout=INGRESS_POLL_SECONDS)
        except TimeoutError:
            pass


def _json_error(status_code: int, code: str, *, retry_after: int | None = None):
    headers = {"Retry-After": str(retry_after)} if retry_after is not None else None
    return JSONResponse(status_code=status_code, content={"ok": False, "error": code}, headers=headers)


@app.post("/webhook")
async def webhook(request: Request):
    expected_secret = request.app.state.webhook_secret
    supplied_secret = request.headers.get("X-Max-Bot-Api-Secret", "")
    if not hmac.compare_digest(supplied_secret, expected_secret):
        return _json_error(401, "unauthorized")

    content_type = request.headers.get("content-type", "").split(";", 1)[0].strip().lower()
    if content_type != "application/json":
        return _json_error(415, "content_type_required")

    content_length = request.headers.get("content-length")
    if content_length:
        try:
            if int(content_length) > MAX_WEBHOOK_BODY_BYTES:
                return _json_error(413, "payload_too_large")
        except ValueError:
            return _json_error(400, "invalid_content_length")

    try:
        raw_body = await request.body()
    except Exception:
        return _json_error(400, "body_read_failed")
    if len(raw_body) > MAX_WEBHOOK_BODY_BYTES:
        return _json_error(413, "payload_too_large")
    try:
        body = json.loads(raw_body)
    except (UnicodeDecodeError, json.JSONDecodeError):
        return _json_error(400, "invalid_json")

    import client_access
    try:
        event = webhook_ingress.normalize_event(body)
        body = client_access.sanitize_activation(body)
        event = webhook_ingress.normalize_event(body)
    except (webhook_ingress.PayloadValidationError, client_access.AccessDenied):
        return _json_error(422, "invalid_update")

    store: webhook_ingress.IngressStore = request.app.state.ingress_store
    pilot = getattr(request.app.state, "exclusive_test_route", None)
    forwarder = getattr(request.app.state, "v7_max_forwarder", None)
    # Record authenticated user activity before routing or any financial/access gate.
    # Telemetry failures must not transfer ownership or interrupt the customer's message.
    try:
        edge = pilot.target if pilot is not None else forwarder
        if edge is not None:
            from agroscan_v7 import activity

            activity.record(edge.bridge.store, event, body, edge.bridge.bot_id)
    except Exception:
        _log_best_effort("max_activity_storage_error", {"category": "activity_unavailable"})
    if pilot is not None:
        from agroscan_v7 import navigation

        try:
            public_menu = navigation.public_reply(body, pilot.public_menu_bot)
            if ((not public_menu or pilot.owns_event(event, body) or pilot.linked_menu(event, body))
                    and pilot.match(event, body)):
                owned = store.event_state(event.event_key)
                forwarded = await pilot.forward(raw_body, request.headers, event, owned)
                return {"ok": True, "status": "v7_" + forwarded}
        except Exception:
            return _json_error(503, "v7_ingress_retry_required", retry_after=60)
    if forwarder is not None:
        try:
            legacy = store.event_state(event.event_key)
            forwarded = await forwarder.forward(
                raw_body, request.headers, legacy_owned=legacy is not None,
                legacy_completed=bool(legacy and legacy["state"] == "processed"
                                      and legacy["payload_hash"] == event.payload_hash),
                legacy_subject=event.serialization_key, legacy_event_type=event.event_type,
                legacy_message_id=event.source_event_id,
            )
            if forwarded is not None:
                return {"ok": True, "status": "v7_" + forwarded}
        except Exception:
            # An ambiguous V7 acceptance must never enter the legacy queue.
            return _json_error(503, "v7_ingress_retry_required", retry_after=60)
    try:
        result = store.accept(event)
    except Exception:
        return _json_error(503, "temporary_storage_failure", retry_after=60)

    if result.outcome == "conflict":
        return _json_error(409, "event_identity_conflict")

    wakeup = getattr(request.app.state, "ingress_wakeup", None)
    if wakeup is not None:
        wakeup.set()
    return {"ok": True, "status": result.outcome}
