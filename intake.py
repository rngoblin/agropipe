"""Приёмка материалов от бота MAX и доставка готовых заключений.

Состояние копящегося пакета живёт на диске (`cases/_draft/<user_id>/`), не в
памяти процесса – служба перезапускается, недособранный пакет не должен
теряться. По нажатию кнопки «Отправить» черновик становится кейсом по
структуре RUNBOOK, и дальше его руками прогоняет Никита. Доставка PDF –
отдельный фоновый цикл, реагирует на метку `APPROVED`, которую тоже ставит
Никита руками.

Все обращения к MAX идут через `MaxAPI`, единый httpx.AsyncClient с
российскими корневыми сертификатами (`CA_BUNDLE`) – без них TLS до
platform-api2.max.ru не поднимается.
"""
import asyncio
import hashlib
import json
import math
import os
import re
import shutil
import time
import traceback
import uuid
from datetime import datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

import httpx
import yaml
from PIL import Image

import backup_cases
import exif_extract
import media_retention
import outcome
from audio_safety import canonicalize_audio
from artifact_contracts import validate_outcome
from httpx_body import raise_with_body
from resize_photos import normalize_working_frame, resize_one
from case_state import (
    CLIENT_DELIVERY_POLICY,
    TEST_OWNER_ONLY_POLICY,
    begin_case_mutation,
    current_case_binding,
    finish_case_mutation,
    is_case_id_tombstoned,
    load_operator_metadata,
    load_workflow_marker,
    marker_matches_current,
    prepare_delivery_attempt,
    record_delivery_outcome,
    write_sent,
    write_stuck,
)
from state_atomicity import (
    AtomicWriteConflict,
    CorruptStateError,
    atomic_append_text,
    atomic_publish_generated,
    atomic_unlink,
    atomic_update_json,
    atomic_write_bytes,
    atomic_write_json,
    atomic_write_text,
    canonical_json_bytes,
    case_tree_lock,
    fsync_directory,
    recovery_snapshot_lock,
    sha256_bytes,
    sha256_file,
)
from runtime_paths import configured_path

HERE = Path(__file__).parent
API = "https://platform-api2.max.ru"

CASES_DIR = configured_path("AGROPIPE_CASES_DIR", HERE / "cases")

# TASK_polish_queue.md, блок B: настройки, которые меняются без правки кода –
# пороги брошенного черновика (B4) и список полей, которые B3 переспрашивает
# перед сборкой кейса.
BOT_CONFIG_PATH = HERE / "bot_config.yaml"


def _load_bot_config() -> dict:
    if not BOT_CONFIG_PATH.is_file():
        raise SystemExit(f"нет конфигурации бота: {BOT_CONFIG_PATH}")
    return yaml.safe_load(BOT_CONFIG_PATH.read_text(encoding="utf-8"))


_BOT_CONFIG = _load_bot_config()
REQUIRED_FIELDS: list[dict] = _BOT_CONFIG.get("required_fields", [])

# TASK_loud_defaults.md, блок D: хардкод серверного /etc/ssl/certs/
# ca-certificates.crt на Linux не переживает выполнение на другом
# окружении (найдено на маке в TASK_mac_backup.md – там пришлось заводить
# отдельный max_ca_bundle.pem именно из-за этого). Путь того же смысла
# (доверенные корни, включая Минцифры, без которых TLS до platform-api2.max.ru
# не поднимается) – теперь настройка, значение по умолчанию то же, что было.
CA_BUNDLE = _BOT_CONFIG.get("ca_bundle", "/etc/ssl/certs/ca-certificates.crt")


def log_ca_bundle_status_once(log) -> None:
    """Отсутствие файла на старте – явная строка в лог, не тишина: без него
    любой вызов MaxAPI упадёт на первом же обращении к MAX с TLS-ошибкой,
    которую по тексту не сразу свяжешь с этой причиной (см. CERTIFICATE_
    VERIFY_FAILED, пойманное на маке при разборе TASK_mac_backup.md)."""
    global _ca_bundle_status_logged
    if _ca_bundle_status_logged:
        return
    _ca_bundle_status_logged = True
    if Path(CA_BUNDLE).is_file():
        log("ca_bundle_ok", {"path": CA_BUNDLE})
    else:
        log("ca_bundle_missing", {"path": CA_BUNDLE,
                                   "effect": "обращения к MAX API будут падать с TLS-ошибкой"})


_ca_bundle_status_logged = False


def drafts_dir() -> Path:
    """Не модульная константа – раньше DRAFTS_DIR = CASES_DIR / "_draft"
    вычислялся один раз при импорте и кешировался: подмена intake.CASES_DIR
    в тесте (temp-директория на время сценария) на него не действовала,
    черновики продолжали писаться в настоящий cases/_draft/. Это и привело
    к тому, что тестовые фото на секунду попали в реальный
    cases/2026-09-04_001 (TASK_polish_queue.md, находка вне очереди после
    блока B) – метка "недавний кейс" в реальной DRAFTS_DIR указала на
    реальный кейс с тем же именем. CASES_DIR – теперь единственное место,
    которое подменяет тест; всё остальное выводится из него заново при
    каждом вызове."""
    return CASES_DIR / "_draft"

# AUDIT4, дефект 8: единственный канал уведомления владельца раньше был
# webhook.log, который никто не обязан читать в автоматическом режиме.
# OWNER_USER_ID – тот же MAX, той же переменной .env, что и MAX_BOT_TOKEN;
# отдельного сервиса оповещений это задание не проектирует. Падение самой
# службы этим каналом принципиально не поймать – она же и должна была бы
# его подать: см. HOUSEKEEPING_INTERVAL ниже и известное ограничение
# в отчёте по итогам блока 7.
OWNER_USER_ID = os.environ.get("OWNER_USER_ID")

POLL_INTERVAL = 45      # секунд, обход cases/*/ на предмет APPROVED
RETRY_BACKOFF = 180     # секунд, не чаще повторной попытки после ошибки отправки
HOUSEKEEPING_INTERVAL = 1200    # секунд, реже основного цикла: диск и застрявшие кейсы

# TASK_outcome_and_health.md, блок B3: heartbeat фонового цикла доставки –
# отметка раз в час, вотчдог проверяет её свежесть независимой задачей (см.
# run_heartbeat_watchdog: если run_delivery_loop встанет молча, не упав, эта
# задача всё равно продолжит работать в том же процессе и заметит остывшую
# отметку). heartbeat_stale_hours – тот же ключ читает и dashboard/config.py,
# показывая свежесть в разделе здоровья – одно число, не два расходящихся.
HEARTBEAT_PATH = configured_path("AGROPIPE_HEARTBEAT_PATH", HERE / "heartbeat.txt")
HEARTBEAT_INTERVAL = 3600           # секунд – "раз в час" из задачи, буквально
HEARTBEAT_WATCHDOG_INTERVAL = 600   # секунд между проверками свежести
HEARTBEAT_STALE_HOURS = _BOT_CONFIG.get("heartbeat_stale_hours", 2)
# TASK_dashboard.md, п.3: панель показывает "висит слишком долго" тем же
# порогом, что и здесь – значит порог должен жить в конфигурации, а не
# только в этой константе, иначе рано или поздно разойдутся.
STALE_CASE_HOURS = _BOT_CONFIG.get("stale_case_hours", 48)  # кейс без APPROVED/SENT дольше этого — уведомление раз
DISK_FREE_MIN_BYTES = 1 * 1024 * 1024 * 1024   # 1 ГБ свободного места — порог
# TASK_polish_queue.md, блок B4: раньше DRAFT_STALE_HOURS был жёстко равен
# DRAFT_ABANDONED_HOURS ("одно и то же число") – но это разные вопросы:
# ABANDONED про то, когда сказать владельцу, STALE про то, когда порвать
# черновик и начать приём с чистого листа. Оба теперь в bot_config.yaml,
# не обязаны совпадать; окно между ними (сейчас 6–24ч) – нормальное рабочее
# состояние, не дефект: владелец уже знает о зависшем черновике, а человек
# всё ещё может дослать материал в тот же самый (см. _housekeeping_once –
# уведомление не повторяется, пока в черновик не пришло что-то новое после
# предыдущего уведомления).
DRAFT_ABANDONED_HOURS = _BOT_CONFIG.get("draft_abandoned_hours", 6)

# TASK_outcome_and_health.md, блок A5: срок до одного напоминания про
# результат, если outcome.json так и не появился. В конфигурации по той же
# причине, что и пороги выше – это не то, что должно требовать правки кода.
OUTCOME_REMINDER_DAYS = _BOT_CONFIG.get("outcome_reminder_days", 7)

# Разбор с обратной связью (07.09.2026): напоминание, попавшее в выходной
# или в ночь, будит агронома и получает выключенные уведомления навсегда –
# один разбуженный в субботу в 7 утра обходится дороже, чем неделя без
# напоминания. Явно Europe/Moscow (zoneinfo), не серверное локальное время –
# сервер не обязан быть настроен на московский пояс. Часовое окно – не
# конфигурация: это не порог вроде "сколько дней ждать", а правило приличия,
# трогать которое от кейса к кейсу не нужно.
OUTCOME_REMINDER_TZ = ZoneInfo("Europe/Moscow")
OUTCOME_REMINDER_HOUR_FROM = 9    # включительно
OUTCOME_REMINDER_HOUR_TO = 19     # исключительно


def _within_outcome_reminder_hours(now_ts: float | None = None) -> bool:
    moment = (datetime.now(OUTCOME_REMINDER_TZ) if now_ts is None
              else datetime.fromtimestamp(now_ts, OUTCOME_REMINDER_TZ))
    if moment.weekday() >= 5:  # 5 = суббота, 6 = воскресенье
        return False
    return OUTCOME_REMINDER_HOUR_FROM <= moment.hour < OUTCOME_REMINDER_HOUR_TO

# TASK_bot_ux.md
MIN_CASE_PHOTOS = 3             # меньше — кейс не собирается, человек видит счёт
MAX_DRAFT_PHOTOS = 20           # защита от случайной выгрузки галереи целиком
LAST_CASE_WINDOW_MINUTES = 30   # материал от того же user_id дополняет кейс, не заводит новый
DEFAULT_EVENT_TYPE = "обращение"
INTAKE_SESSION_SCHEMA = "agro.intake-session/v1.0"
# AUDIT.md, К3 (решение владельца): листок с датой и номером поля принимается
# отдельным шагом диалога, лежит только на стороне А (PAPER_SHEET_DIR, не
# photos/) и в исходящий пакет не входит. Слот пишется в assembly.json
# (media_slots) на приёме, а не выводится из имени файла.
PAPER_SHEET_SLOT = "paper"
PAPER_SHEET_DIR = "paper_sheet"
PAPER_SHEET_HASHES = "paper_sheet_hashes.json"
# порог, после которого недособранный черновик считается устаревшим и не
# дополняется новым материалом молча (п.9 – возврат через неделю не должен
# склеить старые кадры с новыми в одном пакете). Было 6 часов (=
# DRAFT_ABANDONED_HOURS) – рвало заявку у человека, снявшего в поле утром и
# вернувшегося к телефону вечером (реальный случай, зазор 9 минут).
DRAFT_STALE_HOURS = _BOT_CONFIG.get("draft_stale_hours", 24)

# AUDIT4, дефект 13: границы одного вложения, всего пакета и числа кейсов
# от пользователя в сутки – раньше не было ни одной, приём вёл себя
# неопределённо на гигабайтном файле или сотне фотографий
MAX_ATTACHMENT_BYTES = 20 * 1024 * 1024       # одно фото или голосовое
MAX_DRAFT_FILES = 40                          # фото + голосовые в одном черновике
MAX_DRAFT_TOTAL_BYTES = 150 * 1024 * 1024     # весь черновик до нажатия «Отправить»
def _bounded_config_int(name: str, default: int, *, minimum: int, maximum: int) -> int:
    raw = _BOT_CONFIG.get(name, default)
    if isinstance(raw, bool):
        raise SystemExit(f"{name} должен быть целым числом")
    try:
        value = int(raw)
    except (TypeError, ValueError) as exc:
        raise SystemExit(f"{name} должен быть целым числом") from exc
    if not minimum <= value <= maximum:
        raise SystemExit(f"{name} должен быть от {minimum} до {maximum}")
    return value


MAX_CASES_PER_USER_PER_DAY = _bounded_config_int(
    "max_cases_per_user_per_day", 5, minimum=1, maximum=20
)

IMAGE_EXT = {"image/jpeg": "jpg", "image/jpg": "jpg", "image/png": "png", "image/webp": "webp"}
AUDIO_EXT = {
    "audio/mpeg": "mp3", "audio/mp3": "mp3",
    "audio/ogg": "ogg", "audio/opus": "opus",
    "audio/mp4": "m4a", "audio/x-m4a": "m4a", "audio/aac": "aac",
    "audio/wav": "wav", "audio/x-wav": "wav",
}


class AttachmentTooLarge(Exception):
    pass


# ---------- MAX API ----------

class MaxAPI:
    def __init__(self, token: str):
        self.token = token
        self.client = httpx.AsyncClient(verify=CA_BUNDLE, timeout=30)

    async def aclose(self):
        await self.client.aclose()

    async def send_text(self, user_id, text, buttons=None, *, markdown=False):
        payload = {"text": text}
        if markdown:
            payload["format"] = "markdown"
        if buttons:
            payload["attachments"] = [{"type": "inline_keyboard", "payload": {"buttons": buttons}}]
        r = await self.client.post(f"{API}/messages", params={"user_id": user_id},
                                    headers={"Authorization": self.token}, json=payload)
        raise_with_body(r)
        return r.json()

    async def send_file(self, user_id, token, text=""):
        payload = {"text": text, "attachments": [{"type": "file", "payload": {"token": token}}]}
        r = await self.client.post(f"{API}/messages", params={"user_id": user_id},
                                    headers={"Authorization": self.token}, json=payload)
        raise_with_body(r)
        return r.json()

    async def answer_callback(self, callback_id, text):
        r = await self.client.post(f"{API}/answers", params={"callback_id": callback_id},
                                    headers={"Authorization": self.token},
                                    json={"message": {"text": text}})
        raise_with_body(r)
        return r.json()

    async def download(self, url, max_bytes: int = MAX_ATTACHMENT_BYTES):
        """Потоково, с обрывом по max_bytes – .get() буферизовал бы всё
        вложение целиком в память до единственной проверки размера постфактум
        (AUDIT4, дефект 13: файл в гигабайт вёл себя неопределённо). Тело
        ошибки у потокового ответа нужно сначала дочитать (aread) – r.text
        недоступен до этого, raise_with_body() без него упал бы сам."""
        async with self.client.stream("GET", url) as r:
            if r.is_error:
                await r.aread()
                raise_with_body(r)
            cl = r.headers.get("content-length")
            if cl and int(cl) > max_bytes:
                raise AttachmentTooLarge(f"{cl} байт по content-length, лимит {max_bytes}")
            chunks, total = [], 0
            async for chunk in r.aiter_bytes():
                total += len(chunk)
                if total > max_bytes:
                    raise AttachmentTooLarge(f">{max_bytes} байт (content-length не был указан)")
                chunks.append(chunk)
            return b"".join(chunks), r.headers.get("content-type", "")

    async def upload_file(self, path: Path) -> str:
        """POST /uploads?type=file – два шага: получить url для загрузки,
        залить туда байты, получить token для вложения type=file."""
        r = await self.client.post(f"{API}/uploads", params={"type": "file"},
                                    headers={"Authorization": self.token})
        raise_with_body(r)
        upload_url = r.json()["url"]
        r2 = await self.client.post(upload_url, files={"data": (path.name, path.read_bytes())})
        raise_with_body(r2)
        return r2.json()["token"]


_NOTIFY_RATE_LIMIT = 2      # сообщений в секунду в один диалог (лимит MAX)
_notify_send_times: list[float] = []
_owner_status_logged = False


def log_owner_status_once(log) -> None:
    """Вызывается один раз при старте службы (TASK_owner_notifications.md):
    OWNER_USER_ID отсутствует или пуст – уведомления молча выключены, но
    факт этого попадает в лог один раз, а не теряется совсем."""
    global _owner_status_logged
    if _owner_status_logged:
        return
    _owner_status_logged = True
    if OWNER_USER_ID:
        log("notify_owner_enabled", {"owner_user_id": OWNER_USER_ID})
    else:
        log("notify_owner_disabled", {"reason": "OWNER_USER_ID не задан или пуст в .env"})


def is_owner(user_id) -> bool:
    """TASK_polish_queue.md, блок B: чужие нажатия кнопок-команд владельца
    (одобрить, повторить) должны получать нейтральный ответ, не выполнять
    действие. OWNER_USER_ID пуст – значит владелец не настроен, всем отказ."""
    return bool(OWNER_USER_ID) and user_id is not None and int(user_id) == int(OWNER_USER_ID)


async def notify_owner(api: MaxAPI, text: str, log=None, buttons=None):
    """Единственный канал наблюдаемости для автоматического режима, кроме
    webhook.log (AUDIT4, дефект 8). Уведомление второстепенно по
    определению – вся функция за одним try/except, вызывающий код никогда
    не должен сам беспокоиться о том, что уведомление может не дойти или
    упасть: сборка кейса, одобрение и доставка идут своим чередом в любом
    случае (TASK_owner_notifications.md, "Отказ уведомления не ломает
    основной путь"). Лимит MAX – два сообщения в секунду в один диалог;
    при нескольких событиях подряд (например, обход housekeeping нашёл
    сразу три брошенных черновика) вызовы просто ждут своей очереди –
    вызовы последовательны (один цикл asyncio, не параллельные задачи),
    поэтому общего ограничения на process уровне достаточно.

    buttons – TASK_polish_queue.md, блок B1/B2: кнопка живёт вместе с этим
    сообщением (одобрить, повторить после STUCK), не заменяет файл-метку –
    она её и ставит."""
    log = log or (lambda kind, payload: None)
    if not OWNER_USER_ID:
        return
    import autonomous
    if autonomous.enabled():
        import dashboard.config as config
        root=Path(os.environ.get('AGROPIPE_STATE_DIR',config.STATE_DIR))/'owner-notifications'
        try:
            await autonomous.notice(api,root,'operational',int(OWNER_USER_ID),
                text='AGROSCAN: требуется внимание к обработке или доставке. Материалы сохранены; автоматический повтор неопределённой отправки запрещён.')
        except Exception:log('notify_error',{'category':'durable_notification_unavailable'})
        return
    try:
        now = time.monotonic()
        _notify_send_times[:] = [t for t in _notify_send_times if now - t < 1.0]
        if len(_notify_send_times) >= _NOTIFY_RATE_LIMIT:
            await asyncio.sleep(1.0 - (now - _notify_send_times[0]))
        _notify_send_times.append(time.monotonic())
        await api.send_text(int(OWNER_USER_ID), text, buttons=buttons)
    except Exception:
        log("notify_error", {"text": text, "trace": traceback.format_exc()})


# ---------- черновик (приём без состояния в памяти) ----------

_user_locks: dict[int, asyncio.Lock] = {}
_id_lock = asyncio.Lock()


def get_user_lock(user_id) -> asyncio.Lock:
    return _user_locks.setdefault(user_id, asyncio.Lock())


def draft_dir(user_id) -> Path:
    return drafts_dir() / str(user_id)


def _intake_session_path(user_id) -> Path:
    return drafts_dir() / "_sessions" / f"{user_id}.json"


def _load_intake_session(user_id) -> dict | None:
    path = _intake_session_path(user_id)
    if not path.is_file():
        return None
    value = json.loads(path.read_text(encoding="utf-8"))
    if (
        not isinstance(value, dict)
        or value.get("schema") != INTAKE_SESSION_SCHEMA
        or str(value.get("user_id")) != str(user_id)
        or value.get("status") not in {"active", "finalized"}
    ):
        raise CorruptStateError(path, "invalid intake session")
    return value


def _new_intake_session(user_id, *, boundary: str, action_id: str | None = None) -> dict:
    now = datetime.now().isoformat()
    payload = {
        "schema": INTAKE_SESSION_SCHEMA,
        "session_id": "intake_" + uuid.uuid4().hex,
        "user_id": str(user_id),
        "status": "active",
        "boundary": boundary,
        "started_at": now,
        "new_case_action_id": action_id,
        "case_id": None,
        "finalized_at": None,
    }
    atomic_write_json(_intake_session_path(user_id), payload)
    return payload


def ensure_intake_session(user_id) -> dict:
    """Return the durable active intake session, creating an implicit one.

    The explicit boundary is stored outside the draft itself so a process
    restart cannot silently fall back to the recent-case timer.
    """
    current = _load_intake_session(user_id)
    if current is not None and current["status"] == "active":
        return current
    return _new_intake_session(user_id, boundary="implicit")


def explicit_intake_session_active(user_id) -> bool:
    current = _load_intake_session(user_id)
    return bool(
        current is not None
        and current["status"] == "active"
        and current.get("boundary") == "explicit"
    )


def _draft_has_material(user_id) -> bool:
    draft = draft_dir(user_id)
    if not draft.is_dir():
        return False
    for path in draft.rglob("*"):
        if path.is_file() and path.name != "meta.json":
            return True
    try:
        meta = load_meta(user_id)
    except (OSError, json.JSONDecodeError, TypeError):
        return True
    return any(int(meta.get(key, 0) or 0) > 0 for key in ("photos", "voice", "texts"))


def start_new_intake(user_id, *, action_id: str) -> dict:
    """Create an explicit new-case boundary without losing old material.

    Replaying the same callback is idempotent. A non-empty unfinished draft
    is separated into a private archive and can never leak into the new one.
    """
    current = _load_intake_session(user_id)
    if current is not None and current.get("new_case_action_id") == action_id:
        return {"session": current, "archived_draft": None, "idempotent": True}

    archived_to = None
    draft = draft_dir(user_id)
    if _draft_has_material(user_id):
        archive_root = drafts_dir() / "_separated"
        archive_root.mkdir(parents=True, exist_ok=True, mode=0o700)
        archived_to = archive_root / (
            f"{user_id}_{datetime.now().strftime('%Y%m%d_%H%M%S')}_{uuid.uuid4().hex[:8]}"
        )
        os.rename(draft, archived_to)
        fsync_directory(draft.parent)
        fsync_directory(archive_root)
    elif draft.is_dir():
        shutil.rmtree(draft)
        fsync_directory(draft.parent)

    atomic_unlink(_last_case_marker_path(user_id))
    session = _new_intake_session(user_id, boundary="explicit", action_id=action_id)
    return {
        "session": session,
        "archived_draft": str(archived_to) if archived_to is not None else None,
        "idempotent": False,
    }


def finalize_intake_session(user_id, case_id: str) -> dict:
    current = _load_intake_session(user_id) or _new_intake_session(
        user_id, boundary="implicit"
    )
    if current["status"] == "finalized" and current.get("case_id") == case_id:
        return current
    payload = {
        **current,
        "status": "finalized",
        "case_id": case_id,
        "finalized_at": datetime.now().isoformat(),
    }
    atomic_write_json(_intake_session_path(user_id), payload)
    return payload


def load_meta(user_id) -> dict:
    p = draft_dir(user_id) / "meta.json"
    if p.is_file():
        meta = json.loads(p.read_text(encoding="utf-8"))
        meta.setdefault("bytes", 0)  # черновики, начатые до подсчёта размера
        meta.setdefault("_revision", 0)
        return meta
    return {"user_id": user_id, "name": None, "photos": 0, "voice": 0, "texts": 0,
            "bytes": 0, "greeted": False, "_revision": 0}


def save_meta(user_id, meta: dict):
    d = draft_dir(user_id)
    d.mkdir(parents=True, exist_ok=True)
    caller_revision = meta.get("_revision", 0)

    def update(current):
        if current is not None:
            if not isinstance(current, dict):
                raise TypeError("meta.json должен содержать JSON object")
            disk_revision = current.get("_revision", 0)
            if disk_revision != caller_revision:
                raise AtomicWriteConflict(
                    f"черновик изменён параллельно: ожидалась версия {caller_revision}, "
                    f"на диске {disk_revision}"
                )
        elif caller_revision != 0:
            raise AtomicWriteConflict("черновик исчез после чтения")
        return {**meta, "_revision": caller_revision + 1}

    saved = atomic_update_json(d / "meta.json", update, default=None)
    meta.clear()
    meta.update(saved)


def append_text(user_id, text: str):
    d = draft_dir(user_id)
    d.mkdir(parents=True, exist_ok=True)
    atomic_append_text(d / "text.txt", text.strip() + "\n")


def _photo_is_duplicate(
    hashes_path: Path,
    content: bytes,
    *,
    artifact_count: int | None = None,
    allow_duplicate: bool = False,
) -> bool:
    """Сверка по хешу исходных байт вложения, не по итоговым файлам на
    диске: в собранном кейсе фото пересжимается сразу после записи
    (resize_one), так что сравнение с уже лежащими файлами не поймало бы
    настоящий повтор – байты на диске уже не те, что пришли. Отпечатки
    ведём рядом, в hashes_path. MAX присылает один и тот же файл
    повторно на неудачном ретрае клиента – наблюдалось живьём (user_id
    130068606: 4 уникальных кадра пришли по три раза каждый)."""
    digest = hashlib.sha256(content).hexdigest()
    duplicate = False

    def add(current):
        nonlocal duplicate
        if not isinstance(current, list) or not all(isinstance(item, str) for item in current):
            raise TypeError("photo_hashes.json должен содержать JSON array строк")
        rows = list(current)
        if artifact_count is not None and len(rows) > artifact_count:
            # A previous process can die after reserving the content hash but
            # before publishing its file. Reclaim that incomplete reservation.
            rows = rows[:artifact_count]
        duplicate = digest in rows
        if not duplicate or allow_duplicate:
            rows.append(digest)
        return rows

    atomic_update_json(hashes_path, add, default=[])
    return duplicate


def forget_media_hash_for_artifact(
    artifact_path: Path,
    kind: str,
    content_sha256: str,
) -> None:
    """Release a hash reservation only for a proven corrupt partial artifact."""
    artifact_path = Path(artifact_path)
    root = artifact_path.parent.parent if kind == "image" else artifact_path.parent
    if kind == "image" and artifact_path.parent.name == PAPER_SHEET_DIR:
        hashes_path = root / PAPER_SHEET_HASHES
    else:
        hashes_path = root / ("photo_hashes.json" if kind == "image" else "voice_hashes.json")

    def remove(current):
        if not isinstance(current, list) or not all(isinstance(item, str) for item in current):
            raise TypeError("media hashes должен содержать JSON array строк")
        rows = list(current)
        position = None
        if kind == "image":
            match = re.fullmatch(r"(\d+)\.[^.]+", artifact_path.name)
            position = int(match.group(1)) if match else None
        elif artifact_path.name == "voice.mp3":
            position = 1
        else:
            match = re.fullmatch(r"voice_(\d+)\.mp3", artifact_path.name)
            position = int(match.group(1)) if match else None
        if position is not None and 1 <= position <= len(rows):
            if rows[position - 1] == content_sha256:
                rows.pop(position - 1)
                return rows
        try:
            rows.remove(content_sha256)
        except ValueError:
            pass
        return rows

    atomic_update_json(hashes_path, remove, default=[])


def save_photo(
    user_id,
    content: bytes,
    ext: str,
    *,
    allow_batch_duplicate: bool = False,
) -> Path | None:
    """None – то же самое по содержимому фото уже в черновике, счётчик
    его не считает и на диск оно не попадает второй раз."""
    draft = draft_dir(user_id)
    media_retention.preserve_original(draft, content, "photo")
    d = draft / "photos"
    d.mkdir(parents=True, exist_ok=True)
    existing = list(d.glob("*"))
    if (
        _photo_is_duplicate(
            draft_dir(user_id) / "photo_hashes.json",
            content,
            artifact_count=len(existing),
            allow_duplicate=allow_batch_duplicate,
        )
        and not allow_batch_duplicate
    ):
        return None
    n = len(existing) + 1
    p = d / f"{n:03d}.{ext}"
    atomic_write_bytes(p, content, expected_sha256=None)
    return p


# 19.09.2026, решение владельца (TASK_geo_and_date_channels.md): EXIF в пути
# MAX не появится никогда, координаты – только вложением location. MAX кладёт
# их числами на верхний уровень вложения (опыт 1). Точка хранится только на A:
# в черновике, затем cases/<id>/geo_attachment.json, который читает geo.py.
# В intake.md – только «геометка: есть/нет», и эта строка на B не уходит
# (outbound_config.yaml, forbidden_intake_keys).
GEO_ATTACHMENT_FILENAME = "geo_attachment.json"


def parse_location_attachment(attachment: dict) -> tuple[float, float] | None:
    """(lat, lon) из вложения location или None: не числа (bool и строки –
    нет), не конечные или вне пределов – вложение отвергается как раньше."""
    lat, lon = attachment.get("latitude"), attachment.get("longitude")
    if not all(isinstance(v, (int, float)) and not isinstance(v, bool) for v in (lat, lon)):
        return None
    lat, lon = float(lat), float(lon)
    if not (math.isfinite(lat) and math.isfinite(lon) and -90 <= lat <= 90 and -180 <= lon <= 180):
        return None
    return lat, lon


def save_draft_geo_attachment(user_id, lat: float, lon: float) -> Path:
    """Последняя геометка черновика заменяет прежнюю."""
    path = draft_dir(user_id) / GEO_ATTACHMENT_FILENAME
    path.parent.mkdir(parents=True, exist_ok=True)
    atomic_write_json(path, {"lat": lat, "lon": lon})
    return path


def write_case_geo_attachment(case_dir: Path, lat: float, lon: float) -> Path:
    """Окно дослания: геометка, пришедшая после сборки, – прямо в кейс."""
    path = Path(case_dir) / GEO_ATTACHMENT_FILENAME
    atomic_write_json(path, {"lat": lat, "lon": lon})
    intake_md = Path(case_dir) / "intake.md"
    if intake_md.is_file():
        text = intake_md.read_text(encoding="utf-8")
        updated = re.sub(r"^геометка:\s*нет$", "геометка:      есть", text, count=1, flags=re.MULTILINE)
        if updated != text:
            atomic_write_text(intake_md, updated)
    return path


def _collect_geo_attachment(draft: Path, staging_dir: Path) -> bool:
    source = draft / GEO_ATTACHMENT_FILENAME
    if not source.is_file():
        return False
    point = json.loads(source.read_text(encoding="utf-8"))
    atomic_write_json(staging_dir / GEO_ATTACHMENT_FILENAME,
                      {"lat": point["lat"], "lon": point["lon"]}, expected_sha256=None)
    return True


def save_paper_sheet(
    user_id,
    content: bytes,
    ext: str,
    *,
    allow_batch_duplicate: bool = False,
) -> Path | None:
    """Кадр, принятый шагом «листок» (К3). Не photos/ и не media_retention:
    это не материал разбора, он не уходит провайдеру и не входит в счёт
    кадров. None – тот же листок уже в черновике."""
    draft = draft_dir(user_id)
    d = draft / PAPER_SHEET_DIR
    d.mkdir(parents=True, exist_ok=True)
    existing = list(d.glob("*"))
    if (
        _photo_is_duplicate(
            draft / PAPER_SHEET_HASHES,
            content,
            artifact_count=len(existing),
            allow_duplicate=allow_batch_duplicate,
        )
        and not allow_batch_duplicate
    ):
        return None
    p = d / f"{len(existing) + 1:03d}.{ext}"
    atomic_write_bytes(p, content, expected_sha256=None)
    return p


def save_voice_raw(
    user_id,
    content: bytes,
    ext: str,
    *,
    allow_batch_duplicate: bool = False,
) -> Path | None:
    d = draft_dir(user_id)
    media_retention.preserve_original(d, content, "voice")
    d.mkdir(parents=True, exist_ok=True)
    existing = sorted(path for path in d.glob("voice*.*") if path.name != "voice_hashes.json")
    if (
        _photo_is_duplicate(
            d / "voice_hashes.json",
            content,
            artifact_count=len(existing),
            allow_duplicate=allow_batch_duplicate,
        )
        and not allow_batch_duplicate
    ):
        return None
    stem = "voice" if not existing else f"voice_{len(existing) + 1}"
    p = d / f"{stem}.{ext}"
    atomic_write_bytes(p, content, expected_sha256=None)
    return p


def draft_last_activity(user_id) -> float | None:
    """mtime самого свежего файла черновика – momент последнего файла,
    не meta.json конкретно (используется и здесь, и в _housekeeping_once)."""
    d = draft_dir(user_id)
    files = [p for p in d.rglob("*") if p.is_file()] if d.is_dir() else []
    return max((p.stat().st_mtime for p in files), default=None)


def reset_draft_if_stale(user_id, log=None) -> bool:
    """TASK_bot_ux.md, п.9: человек вернулся через неделю, старый недосланный
    черновик всё ещё лежит на диске. Склеивать новые кадры со старыми в один
    пакет нельзя – разные визиты в поле, разные даты. Если черновику больше
    DRAFT_STALE_HOURS (порог из bot_config.yaml, не совпадает с
    DRAFT_ABANDONED_HOURS – это ответ на другой вопрос, см. блок B4
    TASK_polish_queue.md) – архивируем как есть (не теряем данные, CLAUDE.md)
    и даём вызывающему коду начать приём с чистого листа. Возвращает True,
    если архивация произошла."""
    log = log or (lambda kind, payload: None)
    last = draft_last_activity(user_id)
    if last is None:
        return False
    age_hours = (time.time() - last) / 3600
    if age_hours < DRAFT_STALE_HOURS:
        return False
    d = draft_dir(user_id)
    stale_root = drafts_dir() / "_stale"
    stale_root.mkdir(parents=True, exist_ok=True)
    dest = stale_root / f"{user_id}_{datetime.now().strftime('%Y%m%d_%H%M%S')}_{uuid.uuid4().hex[:8]}"
    os.rename(d, dest)
    fsync_directory(d.parent)
    fsync_directory(stale_root)
    log("draft_reset_stale", {"user_id": user_id, "age_hours": round(age_hours, 1), "archived_to": str(dest)})
    return True


# ---------- сборка кейса по нажатию кнопки ----------

def next_case_id() -> str:
    """<дата>_<порядковый номер обращения за день>, например 2026-08-31_001."""
    today = datetime.now().strftime("%Y-%m-%d")
    pattern = re.compile(rf"^{re.escape(today)}_(\d+)$")
    nums = [int(m.group(1)) for name in
            (p.name for p in CASES_DIR.glob(f"{today}_*") if p.is_dir())
            if (m := pattern.match(name))]
    next_number = (max(nums) + 1) if nums else 1
    while is_case_id_tombstoned(CASES_DIR, f"{today}_{next_number:03d}"):
        next_number += 1
    return f"{today}_{next_number:03d}"


def cases_today_for_user(user_id) -> int:
    """AUDIT4, дефект 13: без этого нажатие «Отправить» ничем не было
    ограничено — ни для честной путаницы (несколько раз подряд), ни для
    умышленного злоупотребления."""
    today = datetime.now().strftime("%Y-%m-%d")
    return sum(1 for p in CASES_DIR.glob(f"{today}_*")
               if p.is_dir() and read_max_user_id(p / "intake.md") == user_id)


def daily_case_budget(user_id, *, now: datetime | None = None) -> dict:
    """Observable bounded budget; resets at the Server A local midnight."""
    moment = now or datetime.now().astimezone()
    accepted = cases_today_for_user(user_id)
    next_midnight = (moment + timedelta(days=1)).replace(
        hour=0, minute=0, second=0, microsecond=0
    )
    return {
        "accepted": accepted,
        "limit": MAX_CASES_PER_USER_PER_DAY,
        "remaining": max(0, MAX_CASES_PER_USER_PER_DAY - accepted),
        "reset_at": next_midnight.isoformat(),
        "timezone": str(moment.tzinfo),
    }


# ---------- окно дослания (TASK_bot_ux.md, п.6) ----------

def _last_case_marker_path(user_id) -> Path:
    return drafts_dir() / "_last_case" / f"{user_id}.json"


def record_last_case(user_id, case_id: str) -> None:
    p = _last_case_marker_path(user_id)
    p.parent.mkdir(parents=True, exist_ok=True)
    atomic_write_json(
        p,
        {"case_id": case_id, "assembled_at": datetime.now().isoformat()},
    )


def recent_case_dir(user_id) -> Path | None:
    """Кейс того же пользователя, собранный меньше LAST_CASE_WINDOW_MINUTES
    назад – новый материал дополняет его, а не заводит кейс-близнец
    (наблюдалось живьём: два кейса от одного человека с разницей в минуту,
    потому что дослать было некуда)."""
    p = _last_case_marker_path(user_id)
    if not p.is_file():
        return None
    try:
        data = json.loads(p.read_text(encoding="utf-8"))
        assembled_at = datetime.fromisoformat(data["assembled_at"])
    except (json.JSONDecodeError, OSError, KeyError, ValueError) as exc:
        raise CorruptStateError(p, str(exc)) from exc
    if (datetime.now() - assembled_at).total_seconds() > LAST_CASE_WINDOW_MINUTES * 60:
        return None
    case_dir = CASES_DIR / data["case_id"]
    if (case_dir / "V7_HANDOFF.json").exists():
        return None  # New material must not mutate the transferred snapshot.
    return case_dir if case_dir.is_dir() else None


def case_photo_count(case_dir: Path) -> int:
    d = case_dir / "photos"
    return len(list(d.glob("*"))) if d.is_dir() else 0


def case_total_bytes(case_dir: Path) -> int:
    return sum(p.stat().st_size for p in case_dir.rglob("*") if p.is_file())


def append_photo_to_case(
    case_dir: Path,
    content: bytes,
    ext: str,
    *,
    allow_batch_duplicate: bool = False,
) -> Path | None:
    """None – дубль (см. _photo_is_duplicate). photo_hashes.json кейса
    заводится уже при сборке (_collect_photos), так что повтор одного из
    исходных кадров в окне дослания тоже ловится, не только повтор внутри
    самого дослания."""
    d = case_dir / "photos"
    d.mkdir(parents=True, exist_ok=True)
    existing = list(d.glob("*"))
    original = media_retention.preserve_original(case_dir, content, "photo")
    duplicate = _photo_is_duplicate(
        case_dir / "photo_hashes.json",
        content,
        artifact_count=len(existing),
        allow_duplicate=allow_batch_duplicate,
    )
    if duplicate and not allow_batch_duplicate:
        for existing_path in existing:
            if existing_path.is_file() and sha256_file(existing_path) == sha256_bytes(content):
                extracted = exif_extract.read_one(existing_path)
                exif_extract.update_case_file(case_dir, {existing_path.name: extracted})
                normalize_working_frame(existing_path)
                break
        return None
    n = len(existing) + 1
    p = d / f"{n:03d}.{ext}"
    atomic_write_bytes(p, content, expected_sha256=None)
    extracted = exif_extract.read_one(p)
    if extracted["date"] is None and extracted["lat"] is None:
        print(f"! кадр {p.name}: EXIF пуст или нечитаем")
    # Имя рабочего кадра в учёте и в photo_exif.json – итоговое, после
    # приведения к JPEG: кадр приходит и в webp, и в png (IMAGE_EXT).
    p = normalize_working_frame(p)
    exif_extract.update_case_file(case_dir, {p.name: extracted})
    media_retention.record_working_derivative(
        case_dir,
        kind="photo",
        position=n,
        original=original,
        working_path=p,
    )
    return p


def append_voice_to_case(
    case_dir: Path,
    content: bytes,
    ext: str,
    *,
    allow_batch_duplicate: bool = False,
) -> Path | None:
    """Голосовые в собранном кейсе уже .mp3 (assemble_case конвертирует при
    сборке) – добавляемое может прийти в любом поддерживаемом формате,
    конвертируем сразу, как _ensure_mp3 делает при первичной сборке."""
    existing = sorted(case_dir.glob("voice*.mp3"))
    original = media_retention.preserve_original(case_dir, content, "voice")
    duplicate = _photo_is_duplicate(
        case_dir / "voice_hashes.json",
        content,
        artifact_count=len(existing),
        allow_duplicate=allow_batch_duplicate,
    )
    if duplicate and not allow_batch_duplicate:
        for raw in sorted(case_dir.glob("_raw_voice*.*")):
            if sha256_file(raw) == sha256_bytes(content):
                suffix = raw.stem.removeprefix("_raw_")
                _canonicalize_case_raw_audio(
                    raw, case_dir / f"{suffix}.mp3", case_dir
                )
                break
        return None
    stem = "voice" if not existing else f"voice_{len(existing) + 1}"
    raw = case_dir / f"_raw_{stem}.{ext}"
    atomic_write_bytes(raw, content, expected_sha256=None)
    dst = case_dir / f"{stem}.mp3"
    _canonicalize_case_raw_audio(raw, dst, case_dir)
    media_retention.record_working_derivative(
        case_dir,
        kind="voice",
        position=len(existing) + 1,
        original=original,
        working_path=dst,
    )
    return dst


def _canonicalize_case_raw_audio(raw: Path, dst: Path, case_dir: Path) -> None:
    try:
        _ensure_mp3(raw, dst)
    except Exception:
        quarantine = case_dir / "_quarantine" / "audio"
        quarantine.mkdir(parents=True, exist_ok=True, mode=0o700)
        target = quarantine / f"failed_audio_{uuid.uuid4().hex}{raw.suffix.lower()}"
        os.rename(raw, target)
        fsync_directory(quarantine)
        raise
    else:
        atomic_unlink(raw)


def append_text_to_case(case_dir: Path, text: str) -> None:
    atomic_append_text(
        case_dir / "intake.md",
        f"\n– дополнено {datetime.now().strftime('%d.%m.%Y %H:%M')} –\n{text.strip()}\n",
    )


def bump_intake_counts(case_dir: Path, added_photos: int, added_voice: int, added_text: bool) -> None:
    """Точечно поднимает счётчики "кадров:"/"голосовое:"/"комментарий:" в уже
    существующем intake.md, не перегенерируя файл целиком – к моменту
    дослания человек мог уже начать вписывать туда хозяйство/поле/культуру
    руками (RUNBOOK, шаг 2), полная перезапись стёрла бы это."""
    p = case_dir / "intake.md"
    if not p.is_file():
        return
    text = p.read_text(encoding="utf-8")

    if added_photos:
        m = re.search(r"^(кадров\s*:\s*)(\d+)$", text, re.MULTILINE)
        if m:
            text = (
                text[:m.start()]
                + m.group(1)
                + str(case_photo_count(case_dir))
                + text[m.end():]
            )

    if added_voice:
        m = re.search(r"^(голосовое\s*:\s*)(.*)$", text, re.MULTILINE)
        if m:
            voice_exists = any(case_dir.glob("voice*.mp3"))
            value = "есть" if voice_exists else "нет"
            text = text[:m.start()] + m.group(1) + value + text[m.end():]

    if added_text:
        m = re.search(r"^(комментарий\s*:\s*)(.*)$", text, re.MULTILINE)
        if m and m.group(2).strip() == "нет":
            text = text[:m.start()] + m.group(1) + "текстом ниже (дополнено)" + text[m.end():]

    atomic_write_text(p, text)


# TASK_polish_queue.md, блок B3: кейс 2026-09-04_001 приехал с комментарием
# из одной точки – культура, регион, хозяйство, дата съёмки не были сказаны
# ни разу, разбор ушёл в вырожденный режим. Бот знает, каких слотов не
# хватает (он же и печатает "не заявлено" в intake.md) – переспрашивает
# один раз перед сборкой, не после. Список полей – REQUIRED_FIELDS,
# из bot_config.yaml, не отсюда.
def build_fields_prompt() -> str:
    lines = ["Пришлите одним сообщением, что из этого известно – можно не всё, "
             "каждое поле с новой строки:", ""]
    lines += [f"{f['key']}: {f['example']}" for f in REQUIRED_FIELDS]
    lines += ["", "Если ничего из этого нет — нажмите «Отправить как есть»."]
    return "\n".join(lines)


def parse_fields_reply(text: str) -> tuple[dict, str]:
    """Parse only recognised metadata boundaries separated by newline or `;`."""
    known: dict[str, str | None] = {
        f["key"].strip().lower(): f["key"] for f in REQUIRED_FIELDS
    }
    survey_key = _FIELD_KEY_BY_INTAKE_LINE.get("съёмка", "дата съёмки")
    known.update(
        {
            "съёмка": survey_key,
            "съемка": survey_key,
            "дата съемки": survey_key,
            "гибрид": "гибрид/сорт",
            "сорт": "гибрид/сорт",
            "гибрид/сорт": "гибрид/сорт",
            "поле": "поле",
            "фаза": "фаза",
            "площадь": "площадь",
            "дата сева": "дата сева",
            "предшественник": "предшественник",
            "обработки": "обработки сезона",
            "обработки сезона": "обработки сезона",
            "норма высева": "норма высева",
            "цель уборки": "цель уборки",
            "подсчеты": "подсчёты",
            "подсчёты": "подсчёты",
            "описание": None,
            "комментарий": None,
        }
    )
    key_pattern = "|".join(
        re.escape(key) for key in sorted(known, key=len, reverse=True)
    )
    boundary = re.compile(
        rf"(?iu)(?P<prefix>^|;)\s*(?P<key>{key_pattern})\s*:\s*"
    )
    parsed: dict[str, str] = {}
    leftover_lines: list[str] = []
    for line in text.splitlines():
        matches = list(boundary.finditer(line))
        if not matches:
            if line.strip():
                leftover_lines.append(line)
            continue
        prefix = line[: matches[0].start()].strip(" ;")
        if prefix:
            leftover_lines.append(prefix)
        for index, match in enumerate(matches):
            end = matches[index + 1].start() if index + 1 < len(matches) else len(line)
            value = line[match.end():end].strip(" ;")
            raw_key = match.group("key").strip()
            canonical_key = known[raw_key.lower()]
            if canonical_key is None:
                description = f"{raw_key}: {value}".strip()
                if description:
                    leftover_lines.append(description)
            elif value:
                if canonical_key == survey_key:
                    claimed = parse_survey_date_claim(value)
                    if claimed is not None and not survey_date_is_acceptable(claimed):
                        # будущая дата не становится полем: шаг даты останется
                        # открытым, а сам текст не теряется
                        leftover_lines.append(f"{raw_key}: {value}")
                        continue
                    value = claimed or value
                parsed[canonical_key] = value
            elif raw_key:
                leftover_lines.append(f"{raw_key}:")
    survey_date = parse_survey_date_claim(text)
    if survey_date and survey_key not in parsed and survey_date_is_acceptable(survey_date):
        parsed[survey_key] = survey_date
    return parsed, "\n".join(leftover_lines)


# Год из двух цифр («18.09.26») принимается: так пишут в ответ на «Другая
# дата» (AUDIT_fable_2026-09-21.md, §7.2). Четырёхзначный год стоит первым в
# альтернативе, иначе «18.09.2026» совпал бы как «18.09.20».
_SURVEY_DATE_VALUE_RE = r"(?P<date>\d{2}\.\d{2}\.\d{4}|\d{4}-\d{2}-\d{2}|\d{2}\.\d{2}\.\d{2})"
_SURVEY_DATE_PATTERNS = (
    re.compile(rf"(?iu)\bдата\s+съ[её]мки\s*:?\s*{_SURVEY_DATE_VALUE_RE}"),
    re.compile(rf"(?iu)\bснято\s*:?\s*{_SURVEY_DATE_VALUE_RE}"),
    re.compile(rf"(?iu)\bфото\s+от\s*:?\s*{_SURVEY_DATE_VALUE_RE}"),
)
_SURVEY_DATE_ONLY_RE = re.compile(rf"^\s*{_SURVEY_DATE_VALUE_RE}\s*$")


def parse_survey_date_claim(text: str) -> str | None:
    """Extract and normalize an explicitly claimed survey date.

    Generic dates embedded in prose are intentionally ignored unless they
    carry a survey/photo label, so a sowing or treatment date is not promoted.
    """
    match = None
    for pattern in _SURVEY_DATE_PATTERNS:
        match = pattern.search(text)
        if match is not None:
            break
    match = match or _SURVEY_DATE_ONLY_RE.match(text)
    if match is None:
        return None
    raw = match.group("date")
    layout = "%Y-%m-%d" if "-" in raw else ("%d.%m.%y" if len(raw) == 8 else "%d.%m.%Y")
    try:
        parsed = datetime.strptime(raw, layout)
    except ValueError:
        return None
    return parsed.strftime("%d.%m.%Y")


def survey_date_is_acceptable(claimed: str) -> bool:
    """Дата съёмки не позже сегодняшнего дня по времени сервера. Одна проверка
    на все пути, которыми дата попадает в поля черновика: кнопка «Другая
    дата», переспрос полей, «фото от …» в свободном тексте. Будущая дата в
    любом из них давала отрицательный лаг и «актуально» (AUDIT_fable_2026-09-21.md,
    §3.2, §7.1; TAILS.md Ф16, Ф24)."""
    try:
        return datetime.strptime(claimed, "%d.%m.%Y").date() <= datetime.now().date()
    except ValueError:
        return False


# 18.09.2026, решение владельца (TAILS.md, находки 1 и 12): у кадров из MAX
# нет EXIF, а общий переспрос полей пропускается кнопкой «Отправить как
# есть». Дата съёмки спрашивается отдельным шагом перед сборкой, «как есть»
# его не пропускает. Ответ живёт только на A: дата – в строке «съёмка»
# intake.md, «не знаю» – в assembly.json (survey_date_answer). Ключа нет –
# шага не было («не спросили»). На B ответ «не знаю» не едет: шапку
# intake.md граница режет по белому списку, assembly.json не отправляется.
SURVEY_DATE_ANSWERS = ("given", "unknown")


def _survey_key() -> str:
    return _FIELD_KEY_BY_INTAKE_LINE.get("съёмка", "дата съёмки")


def _stated_survey_date(meta: dict):
    value = (meta.get("fields") or {}).get(_survey_key())
    try:
        return datetime.strptime(value, "%d.%m.%Y").date() if value else None
    except ValueError:
        return None


def survey_date_step_pending(meta: dict) -> bool:
    """Сборка ждёт шага даты: ответа нет и разборчивой даты в полях нет."""
    return meta.get("survey_date_answer") not in SURVEY_DATE_ANSWERS and _stated_survey_date(meta) is None


def apply_survey_date_choice(meta: dict, choice: str) -> None:
    """Кнопка шага: today / yesterday / unknown. «Другая дата» ставит
    ожидание текста и ответа не записывает."""
    meta["awaiting_survey_date"] = choice == "other"
    if choice in ("today", "yesterday"):
        day = datetime.now().date() - timedelta(days=0 if choice == "today" else 1)
        meta.setdefault("fields", {})[_survey_key()] = day.strftime("%d.%m.%Y")
        meta["survey_date_answer"] = "given"
    elif choice == "unknown":
        meta["survey_date_answer"] = "unknown"


def apply_survey_date_reply(meta: dict, text: str) -> str | None:
    """Ответ текстом после «Другая дата». Неразборчиво или позже обращения
    (сегодня) – None, ничего не записано, бот переспрашивает."""
    claimed = parse_survey_date_claim(text)
    if claimed is None or not survey_date_is_acceptable(claimed):
        return None
    meta.setdefault("fields", {})[_survey_key()] = claimed
    meta["survey_date_answer"] = "given"
    meta["awaiting_survey_date"] = False
    return claimed


def survey_date_answer_for_assembly(meta: dict) -> str | None:
    if meta.get("survey_date_answer") in SURVEY_DATE_ANSWERS:
        return meta["survey_date_answer"]
    return "given" if _stated_survey_date(meta) is not None else None


def apply_intake_text_fields(meta: dict, text: str) -> dict:
    parsed, _ = parse_fields_reply(text)
    if parsed:
        meta.setdefault("fields", {}).update(parsed)
    return meta


def _ensure_mp3(src: Path, dst: Path):
    def generate(temporary: Path) -> None:
        canonicalize_audio(src, temporary)

    atomic_publish_generated(dst, generate, expected_sha256=None)


def _collect_photos(src_dir: Path, dst_dir: Path) -> tuple[int, bool]:
    """Черновик уже дедуплицирован на приёме (save_photo), так что здесь
    копируем как есть – но заводим case/photo_hashes.json из исходных
    (недо-пересжатых) байт, иначе append_photo_to_case не поймает дубль
    одного из этих же кадров, присланный повторно уже после сборки.

    TASK_exif_extract.md, п.1: EXIF читается из dst сразу после копии,
    пока это ещё нетронутые исходные байты – resize_one() ниже вычищает
    метаданные безусловно, после него читать уже нечего."""
    dst_dir.mkdir(parents=True, exist_ok=True)
    exif_present = False
    n = 0
    hashes = []
    new_entries: dict = {}
    for src in sorted(src_dir.glob("*")) if src_dir.is_dir() else []:
        content = src.read_bytes()
        media_retention.require_preserved_original(src_dir.parent, content, "photo")
        hashes.append(hashlib.sha256(content).hexdigest())
        dst = dst_dir / src.name
        original = media_retention.preserve_original(dst_dir.parent, content, "photo")
        atomic_write_bytes(dst, content, expected_sha256=None)
        with Image.open(dst) as im:
            if im.info.get("exif"):
                exif_present = True
        extracted = exif_extract.read_one(dst)
        if extracted["date"] is None and extracted["lat"] is None:
            print(f"! кадр {dst.name}: EXIF пуст или нечитаем")
        dst = normalize_working_frame(dst)
        new_entries[dst.name] = extracted
        n += 1
        media_retention.record_working_derivative(
            dst_dir.parent,
            kind="photo",
            position=n,
            original=original,
            working_path=dst,
        )
    atomic_write_json(dst_dir.parent / "photo_hashes.json", hashes, expected_sha256=None)
    if new_entries:
        exif_extract.update_case_file(dst_dir.parent, new_entries)
    return n, exif_present


def _collect_paper_sheets(draft: Path, case_dir: Path) -> list[dict]:
    """Листки из черновика в кейс (PAPER_SHEET_DIR) байт в байт, без
    пересжатия и без media_provenance – это не рабочие кадры разбора.
    Возвращает строки манифеста media_slots для assembly.json."""
    src_dir = draft / PAPER_SHEET_DIR
    rows = []
    for src in sorted(src_dir.glob("*")) if src_dir.is_dir() else []:
        if not src.is_file() or src.is_symlink():
            continue
        dst = case_dir / PAPER_SHEET_DIR / src.name
        dst.parent.mkdir(parents=True, exist_ok=True)
        content = src.read_bytes()
        atomic_write_bytes(dst, content, expected_sha256=None)
        rows.append({
            "slot": PAPER_SHEET_SLOT,
            "path": dst.relative_to(case_dir).as_posix(),
            "sha256": "sha256:" + hashlib.sha256(content).hexdigest(),
            "size_bytes": len(content),
            "outbound": False,
        })
    return rows


def _assert_media_slots_ready(case_dir: Path, rows: list[dict]) -> None:
    """Каждая строка media_slots указывает на файл кейса с тем же хешем, и ни
    один такой файл не лежит в photos/ – иначе он ушёл бы в исходящий пакет."""
    try:
        for row in rows:
            path = (case_dir / row["path"]).resolve()
            path.relative_to(case_dir.resolve())
            if path.parent.name == "photos" or not path.is_file():
                raise media_retention.MediaInvariantError(f"media slot row is not a side-A file: {row['path']}")
            if "sha256:" + sha256_file(path) != row["sha256"]:
                raise media_retention.MediaInvariantError(f"media slot file changed: {row['path']}")
    except (KeyError, ValueError, OSError, media_retention.MediaInvariantError) as exc:
        _case_commit_blocked(case_dir, exc)
        raise CaseCommitBlocked("CASE_COMMIT_BLOCKED: media slots are inconsistent") from exc


def _collect_voice(draft: Path, case_dir: Path) -> int:
    def receive_order(path: Path) -> int:
        match = re.fullmatch(r"voice(?:_(\d+))?\.[^.]+", path.name)
        if match is None:
            raise CaseCommitBlocked("voice filename has no intake position")
        return int(match.group(1) or 1)

    voice_files = sorted(
        (path for path in draft.glob("voice*.*") if path.name != "voice_hashes.json"),
        key=receive_order,
    )
    if voice_files:
        expected = json.loads((draft / "voice_hashes.json").read_text())
        if (
            [receive_order(path) for path in voice_files] != list(range(1, len(voice_files) + 1))
            or [hashlib.sha256(path.read_bytes()).hexdigest() for path in voice_files] != expected
        ):
            raise CaseCommitBlocked("voice files do not match intake receive order")
    hashes = []
    for i, src in enumerate(voice_files, start=1):
        content = src.read_bytes()
        media_retention.require_preserved_original(draft, content, "voice")
        hashes.append(hashlib.sha256(content).hexdigest())
        original = media_retention.preserve_original(case_dir, content, "voice")
        name = "voice.mp3" if i == 1 else f"voice_{i}.mp3"
        _ensure_mp3(src, case_dir / name)
        media_retention.record_working_derivative(
            case_dir,
            kind="voice",
            position=i,
            original=original,
            working_path=case_dir / name,
        )
    atomic_write_json(case_dir / "voice_hashes.json", hashes, expected_sha256=None)
    return len(voice_files)


def _comment_label(has_text: bool, voice_n: int) -> str:
    parts = []
    if has_text:
        parts.append("текстом ниже")
    if voice_n == 1:
        parts.append("голосовое voice.mp3")
    elif voice_n > 1:
        parts.append(f"голосовые ({voice_n} файла)")
    return " и ".join(parts) if parts else "нет"


# TASK_polish_queue.md, блок B3: REQUIRED_FIELDS ключуется по intake_line –
# значение, отвеченное человеком в чате (meta["fields"]), подставляется в
# соответствующую строку intake.md вместо заглушки "не заявлен(о/а)".
_FIELD_KEY_BY_INTAKE_LINE = {
    f.get("intake_line", f["key"]): f["key"] for f in REQUIRED_FIELDS
}
_OPTIONAL_AGRONOMIC_FIELDS = (
    "поле",
    "гибрид/сорт",
    "фаза",
    "площадь",
    "дата сева",
    "предшественник",
    "обработки сезона",
    "норма высева",
    "цель уборки",
    "подсчёты",
)
for _field_name in _OPTIONAL_AGRONOMIC_FIELDS:
    _FIELD_KEY_BY_INTAKE_LINE.setdefault(_field_name, _field_name)


def _field_value(fields: dict, intake_line: str) -> str | None:
    key = _FIELD_KEY_BY_INTAKE_LINE.get(intake_line)
    return fields.get(key) if key else None


def _render_intake_md(meta: dict, exif_present: bool, photos_n: int, voice_n: int, comment_text: str,
                      *, geotag: bool = False) -> str:
    fields = meta.get("fields", {})
    culture = _field_value(fields, "культура")
    region = _field_value(fields, "регион")
    farm = _field_value(fields, "хозяйство")
    survey_date = _field_value(fields, "съёмка")
    hybrid = _field_value(fields, "гибрид/сорт")
    field = _field_value(fields, "поле")
    phase = _field_value(fields, "фаза")
    area = _field_value(fields, "площадь")
    sowing_date = _field_value(fields, "дата сева")
    predecessor = _field_value(fields, "предшественник")
    treatments = _field_value(fields, "обработки сезона")
    seeding_rate = _field_value(fields, "норма высева")
    harvest_target = _field_value(fields, "цель уборки")
    counts = _field_value(fields, "подсчёты")
    # R10-V5: вносимые удобрения, обработка семян и цель обследования.
    fertilizers = _field_value(fields, "удобрения")
    seed_treatment = _field_value(fields, "обработка семян")
    survey_purpose = _field_value(fields, "цель обследования")
    lines = [
        f"съёмка:        {survey_date}" if survey_date else "съёмка:        не заявлена",
        f"обращение:     {datetime.now().strftime('%d.%m.%Y')}",
        f"тип:           {meta.get('event_type') or DEFAULT_EVENT_TYPE}",
        f"хозяйство:     {farm}" if farm else "хозяйство:     не заявлено",
        f"поле:          {field}" if field else "поле:          не заявлено",
        f"культура:      со слов {culture}" if culture else "культура:      со слов не заявлена",
        f"гибрид/сорт:   {hybrid}" if hybrid else "гибрид/сорт:   не заявлен",
        f"фаза:          {phase}" if phase else "фаза:          не заявлена",
        f"регион:        {region}" if region else "регион:        не заявлен",
        f"площадь:       {area}" if area else "площадь:       не заявлена",
        f"дата сева:     {sowing_date}" if sowing_date else "дата сева:     не заявлена",
        f"предшественник: {predecessor}" if predecessor else "предшественник: не заявлен",
        f"удобрения:     {fertilizers}" if fertilizers else "удобрения:     не заявлены",
        f"обработка семян: {seed_treatment}" if seed_treatment else "обработка семян: не заявлена",
        f"цель обследования: {survey_purpose}" if survey_purpose else "цель обследования: не заявлена",
        f"обработки сезона: {treatments}" if treatments else "обработки сезона: не заявлены",
        f"норма высева:  {seeding_rate}" if seeding_rate else "норма высева:  не заявлена",
        f"цель уборки:   {harvest_target}" if harvest_target else "цель уборки:   не заявлена",
        f"подсчёты:      {counts}" if counts else "подсчёты:      не проводились",
        f"exif:          {'есть' if exif_present else 'вычищен'}",
        f"геометка:      {'есть' if geotag else 'нет'}",
        f"комментарий:   {_comment_label(bool(comment_text), voice_n)}",
        "представитель: не заявлено",
        f"max_user_id:   {meta['user_id']}",
        f"отправитель:   {meta.get('name') or 'не указано'}",
        f"кадров:        {photos_n}",
        f"голосовое:     {'есть' if voice_n else 'нет'}",
    ]
    body = "\n".join(lines) + "\n"
    if comment_text:
        body += "\n" + comment_text.strip() + "\n"
    return body


ASSEMBLY_SCHEMA = "agro.case-assembly/v1.0"
CASE_COMMIT_BLOCKED_SCHEMA = "agro.case-commit-blocked/v1.0"


class CaseCommitBlocked(RuntimeError):
    """Case staging exists, but its media state cannot become authoritative."""


def _case_commit_blocked(case_dir: Path, exc: Exception) -> None:
    atomic_write_json(
        case_dir / "CASE_COMMIT_BLOCKED",
        {
            "schema": CASE_COMMIT_BLOCKED_SCHEMA,
            "status": "CASE_COMMIT_BLOCKED",
            "detected_at": datetime.now().isoformat(),
            "failure_type": type(exc).__name__,
            "media_fail_closed": True,
        },
    )


def _assert_media_ready_for_commit(
    case_dir: Path,
    photos: int,
    voice: int,
) -> dict:
    try:
        if os.environ.get('AGROPIPE_V63_INTAKE') == '1' and not 4 <= photos <= 6:
            raise ValueError('V6.3 requires 4–6 photographs; draft preserved')
        report = media_retention.validate_media_invariants(
            case_dir,
            expected_photos=photos,
            expected_voice=voice,
        )
    except Exception as exc:
        _case_commit_blocked(case_dir, exc)
        raise CaseCommitBlocked(
            "CASE_COMMIT_BLOCKED: media invariants are incomplete"
        ) from exc
    atomic_unlink(case_dir / "CASE_COMMIT_BLOCKED")
    return report


def refresh_committed_media_invariants(case_dir: Path) -> dict:
    """Commit an append mutation only after the complete media set validates."""
    assembly_path = Path(case_dir) / "assembly.json"
    try:
        assembly = json.loads(assembly_path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise CaseCommitBlocked("CASE_COMMIT_BLOCKED: assembly is unreadable") from exc
    if (
        not isinstance(assembly, dict)
        or assembly.get("schema") != ASSEMBLY_SCHEMA
        or assembly.get("status") != "committed"
        or assembly.get("case_id") != Path(case_dir).name
    ):
        raise CaseCommitBlocked("CASE_COMMIT_BLOCKED: assembly is not committed")
    photos = case_photo_count(Path(case_dir))
    voice = len(list(Path(case_dir).glob("voice*.mp3")))
    report = _assert_media_ready_for_commit(Path(case_dir), photos, voice)
    updated = {
        **assembly,
        "photos": photos,
        "voice": voice,
        "media_invariants": report,
        "media_updated_at": datetime.now().isoformat(),
    }
    atomic_write_json(
        assembly_path,
        updated,
        expected_sha256=sha256_file(assembly_path),
    )
    # AUDIT.md, К3, задача Б: граница сверяет assembly.json с копией в
    # .state/case-assembly/ – законное досылание обновляет обе. Путь – от
    # каталога кейса (как у server_boundary/intake_manifest.py), не от
    # глобального CASES_DIR: иначе вызов вне подменённого CASES_DIR писал бы
    # копию в чужой .state.
    index_path = (
        Path(case_dir).resolve().parent.parent / ".state" / "case-assembly"
        / f"{assembly['assembly_id']}.json"
    )
    atomic_write_json(
        index_path,
        updated,
        expected_sha256=sha256_file(index_path) if index_path.is_file() else None,
    )
    return report


def _assembly_identity(user_id, meta: dict, draft: Path) -> str:
    session = ensure_intake_session(user_id)
    files = []
    if draft.is_dir():
        for path in sorted(candidate for candidate in draft.rglob("*") if candidate.is_file()):
            if path.name == "meta.json" or path.name.startswith("."):
                continue
            files.append({
                "path": path.relative_to(draft).as_posix(),
                "sha256": sha256_file(path),
            })
    material = {
        "identity_schema": "agro.case-assembly-identity/v2.0",
        "intake_session_id": session["session_id"],
        "user_id": str(user_id),
        "name": meta.get("name"),
        "fields": meta.get("fields") or {},
        "files": files,
    }
    return "assembly_" + sha256_bytes(canonical_json_bytes(material))


def _assembly_index_path(assembly_id: str) -> Path:
    return CASES_DIR.parent / ".state" / "case-assembly" / f"{assembly_id}.json"


def _assembly_user_path(user_id) -> Path:
    return CASES_DIR.parent / ".state" / "case-assembly" / "users" / f"{user_id}.json"


def _find_assembled_case(assembly_id: str) -> tuple[Path, dict] | None:
    index = _assembly_index_path(assembly_id)
    if index.is_file():
        payload = json.loads(index.read_text(encoding="utf-8"))
        case_dir = CASES_DIR / payload["case_id"]
        if case_dir.is_dir():
            return case_dir, payload
        raise CorruptStateError(index, "assembly index references a missing case")
    if CASES_DIR.is_dir():
        for case_dir in sorted(CASES_DIR.iterdir()):
            if not case_dir.is_dir() or case_dir.name.startswith(("_", ".")):
                continue
            marker = case_dir / "assembly.json"
            if not marker.is_file():
                continue
            payload = json.loads(marker.read_text(encoding="utf-8"))
            if payload.get("assembly_id") == assembly_id:
                return case_dir, payload
    return None


def _finish_assembly_recovery(user_id, case_dir: Path, payload: dict) -> tuple[str, str]:
    case_id = case_dir.name
    summary = payload.get("summary") or "Материал уже собран ранее."
    media_invariants = _assert_media_ready_for_commit(
        case_dir,
        int(payload.get("photos", 0)),
        int(payload.get("voice", 0)),
    )
    _assert_media_slots_ready(case_dir, payload.get("media_slots", []))
    committed = {
        **payload,
        "schema": ASSEMBLY_SCHEMA,
        "assembly_id": payload["assembly_id"],
        "case_id": case_id,
        "status": "committed",
        "committed_at": payload.get("committed_at") or datetime.now().isoformat(),
        "media_invariants": media_invariants,
    }
    if payload.get('status') != 'committed':
        atomic_write_json(case_dir / "assembly.json", committed)
    import client_access
    if client_access.requires_client_admission(user_id):
        client_access.reserve_case(case_dir)
    atomic_write_json(_assembly_index_path(payload["assembly_id"]), committed, expected_sha256=None)
    atomic_write_json(_assembly_user_path(user_id), committed)
    draft = draft_dir(user_id)
    if draft.is_dir():
        shutil.rmtree(draft)
        fsync_directory(draft.parent)
    record_last_case(user_id, case_id)
    finalize_intake_session(user_id, case_id)
    return case_id, summary


async def assemble_case(
    user_id,
    meta: dict,
    api: MaxAPI = None,
    log=None,
    *,
    fault_hook=None,
) -> tuple[str, str]:
    from pipeline_timing import now as timing_now, record as timing_record
    timing_started = timing_now()
    log = log or (lambda kind, payload: None)
    d = draft_dir(user_id)

    CASES_DIR.mkdir(parents=True, exist_ok=True)
    if not d.is_dir():
        user_mapping = _assembly_user_path(user_id)
        if user_mapping.is_file():
            payload = json.loads(user_mapping.read_text(encoding="utf-8"))
            case_dir = CASES_DIR / payload["case_id"]
            if case_dir.is_dir():
                return _finish_assembly_recovery(user_id, case_dir, payload)
        raise FileNotFoundError(f"draft is missing for user {user_id}")

    import client_access
    if client_access.requires_client_admission(user_id) and not client_access.store().can_start(user_id):
        # Existing committed assembly can be recovered even when all quota is held.
        existing = _find_assembled_case(_assembly_identity(user_id, meta, d))
        if existing is not None:
            return _finish_assembly_recovery(user_id, *existing)
        raise client_access.AccessDenied('access_unavailable_or_quota_exhausted')
    assembly_id = _assembly_identity(user_id, meta, d)
    existing = _find_assembled_case(assembly_id)
    if existing is not None:
        return _finish_assembly_recovery(user_id, *existing)
    if fault_hook is not None:
        fault_hook("before_staging", d)

    staging_dir = CASES_DIR / f".{assembly_id}.casebuild"
    if staging_dir.exists():
        marker = staging_dir / "assembly.json"
        try:
            staged_payload = json.loads(marker.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            raise CorruptStateError(staging_dir, "incomplete assembly staging") from exc
        if (
            staged_payload.get("assembly_id") != assembly_id
            or not (staging_dir / "intake.md").is_file()
        ):
            raise CorruptStateError(staging_dir, "assembly staging identity mismatch")
        photos_n = int(staged_payload["photos"])
        voice_n = int(staged_payload["voice"])
        comment_present = bool(staged_payload["comment"])
        summary = staged_payload["summary"]
        media_slots = staged_payload.get("media_slots", [])
        media_invariants = _assert_media_ready_for_commit(
            staging_dir, photos_n, voice_n
        )
        _assert_media_slots_ready(staging_dir, media_slots)
    else:
        staging_dir.mkdir(mode=0o700)

        try:
            photos_n, exif_present = await asyncio.to_thread(
                _collect_photos, d / "photos", staging_dir / "photos"
            )
            voice_n = await asyncio.to_thread(_collect_voice, d, staging_dir)
            media_slots = await asyncio.to_thread(_collect_paper_sheets, d, staging_dir)
            geotag = await asyncio.to_thread(_collect_geo_attachment, d, staging_dir)
            text_path = d / "text.txt"
            comment_text = text_path.read_text(encoding="utf-8").strip() if text_path.is_file() else ""

            atomic_write_text(
                staging_dir / "intake.md",
                _render_intake_md(meta, exif_present, photos_n, voice_n, comment_text, geotag=geotag),
                expected_sha256=None,
            )
            comment_present = bool(comment_text)
            summary = (
                f"Кадров: {photos_n}. Голосовое: {'есть' if voice_n else 'нет'}. "
                f"Комментарий: {'есть' if comment_present else 'нет'}."
            )
            media_invariants = _assert_media_ready_for_commit(
                staging_dir, photos_n, voice_n
            )
            _assert_media_slots_ready(staging_dir, media_slots)
            atomic_write_json(
                staging_dir / "assembly.json",
                {
                    "schema": ASSEMBLY_SCHEMA,
                    "assembly_id": assembly_id,
                    "case_id": None,
                    "user_id": str(user_id),
                    "status": "staged",
                    "prepared_at": datetime.now().isoformat(),
                    "photos": photos_n,
                    "voice": voice_n,
                    "comment": comment_present,
                    "summary": summary,
                    "media_invariants": media_invariants,
                    "media_slots": media_slots,
                    **(
                        {"survey_date_answer": survey_answer}
                        if (survey_answer := survey_date_answer_for_assembly(meta))
                        else {}
                    ),
                },
                expected_sha256=None,
            )
        except Exception as exc:
            if not isinstance(exc, CaseCommitBlocked):
                _case_commit_blocked(staging_dir, exc)
            raise CaseCommitBlocked(
                "CASE_COMMIT_BLOCKED: case staging did not complete"
            ) from exc

    if fault_hook is not None:
        fault_hook("after_staging", staging_dir)

    media_invariants = _assert_media_ready_for_commit(
        staging_dir, photos_n, voice_n
    )

    async with _id_lock:
        with case_tree_lock(CASES_DIR):
            existing = _find_assembled_case(assembly_id)
            if existing is not None:
                case_dir, assembly_payload = existing
                case_id = case_dir.name
            else:
                case_id = next_case_id()
                case_dir = CASES_DIR / case_id
                if case_dir.exists():
                    raise AtomicWriteConflict(f"case id already exists: {case_dir}")
                os.rename(staging_dir, case_dir)
                fsync_directory(CASES_DIR)
                assembly_payload = json.loads(
                    (case_dir / "assembly.json").read_text(encoding="utf-8")
                )

    if fault_hook is not None:
        fault_hook("after_final_rename", case_dir)

    media_invariants = _assert_media_ready_for_commit(
        case_dir, photos_n, voice_n
    )
    _assert_media_slots_ready(case_dir, assembly_payload.get("media_slots", []))

    committed = {
        **assembly_payload,
        "case_id": case_id,
        "status": "committed",
        "committed_at": datetime.now().isoformat(),
        "media_invariants": media_invariants,
    }
    atomic_write_json(case_dir / "assembly.json", committed)
    atomic_write_json(_assembly_index_path(assembly_id), committed, expected_sha256=None)
    atomic_write_json(_assembly_user_path(user_id), committed)
    if client_access.requires_client_admission(user_id):
        client_access.reserve_case(case_dir)

    if fault_hook is not None:
        fault_hook("after_mapping", _assembly_index_path(assembly_id))

    shutil.rmtree(d, ignore_errors=True)
    fsync_directory(d.parent)
    if fault_hook is not None:
        fault_hook("after_draft_cleanup", d)
    record_last_case(user_id, case_id)
    finalize_intake_session(user_id, case_id)
    if fault_hook is not None:
        fault_hook("after_last_case", _last_case_marker_path(user_id))
    timing_record(case_dir, "assembly", "SUCCEEDED", started_at=timing_started, ended_at=timing_now())
    # Session start is a local wall time recorded by this same host.
    try:
        session = _load_intake_session(user_id) or {}
        intake_start = session.get("started_at")
        if intake_start:
            intake_start = datetime.fromisoformat(intake_start).astimezone().isoformat()
    except (OSError, ValueError, CorruptStateError):
        intake_start = None
    timing_record(case_dir, "max_intake", "SUCCEEDED", started_at=intake_start, ended_at=timing_started)
    log("case_assembled", {"case_id": case_id, "user_id": user_id,
                            "photos": photos_n, "voice": voice_n, "comment": comment_present})

    # Для собственного owner TEST обычный callback в bot.py уже подтверждает
    # приём. Отдельная служебная нотификация нужна только о чужом ingress.
    if api is not None and str(user_id) != str(OWNER_USER_ID) and not __import__('autonomous').enabled():
        atomic_write_text(case_dir / "NOTIFIED_ASSEMBLED", datetime.now().isoformat())
        await notify_owner(
            api,
            f"Кейс собран: {case_id}\n"
            f"Кадров: {photos_n}. Голосовое: {'есть' if voice_n else 'нет'}. "
            f"Комментарий: {'есть' if comment_present else 'нет'}.",
            log)

    return case_id, summary


# ---------- доставка готового заключения ----------

def read_max_user_id(intake_md_path: Path):
    if not intake_md_path.is_file():
        return None
    for line in intake_md_path.read_text(encoding="utf-8").splitlines():
        if ":" not in line:
            continue
        key, _, value = line.partition(":")
        if key.strip() == "max_user_id":
            value = value.strip()
            return int(value) if value.isdigit() else None
    return None


_last_attempt: dict[str, float] = {}

# AUDIT4, дефект 7: раньше повтор шёл раз в RETRY_BACKOFF бесконечно – кейс
# с постоянной (не временной) ошибкой отправки застревал навсегда незаметно
# для владельца. Счётчик персистентный (файл в папке кейса), не в памяти –
# иначе перезапуск службы обнулял бы его и снова давал кейсу полный запас
# попыток, обходя предел.
MAX_DELIVERY_ATTEMPTS = 5


def _attempts_path(case_dir: Path) -> Path:
    return case_dir / "delivery_attempts.json"


def _read_attempts(case_dir: Path) -> int:
    p = _attempts_path(case_dir)
    if not p.is_file():
        return 0
    try:
        payload = json.loads(p.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, OSError) as exc:
        raise CorruptStateError(p, str(exc)) from exc
    if not isinstance(payload, dict) or not isinstance(payload.get("count"), int):
        raise CorruptStateError(p, "count должен быть integer")
    return payload["count"]


def _bump_attempts(case_dir: Path, stage: str, error: BaseException | str) -> int:
    """Persist only a safe category, never a response URL, token or body."""
    if isinstance(error, BaseException):
        safe_error = type(error).__name__
        if isinstance(error, httpx.HTTPStatusError) and error.response is not None:
            safe_error += f":HTTP_{error.response.status_code}"
    else:
        safe_error = error.splitlines()[0] if error else ""

    def bump(current):
        if not isinstance(current, dict) or not isinstance(current.get("count", 0), int):
            raise TypeError("delivery_attempts.json.count должен быть integer")
        return {
            "count": current.get("count", 0) + 1,
            "retry_at": time.time()+min(300,5*2**current.get('count',0)),
            "stage": stage,
            "last_at": datetime.now().isoformat(),
            "last_error": safe_error,
        }

    return atomic_update_json(_attempts_path(case_dir), bump, default={})["count"]


APPROVE_PAYLOAD_PREFIX = "approve:"


def approve_case(case_id: str, log=None) -> str:
    """Deprecated legacy mutation entry point, deliberately fail closed."""
    log = log or (lambda kind, payload: None)
    log("legacy_approval_blocked", {"case_id": case_id})
    return (
        f"Кейс {case_id}: одобрение из бота отключено. "
        "Классифицируйте и одобрите точную публикацию в dashboard."
    )


RETRY_PAYLOAD_PREFIX = "retry:"


def retry_stuck_case(case_id: str, log=None) -> str:
    """Deprecated blind retry entry point, deliberately fail closed."""
    log = log or (lambda kind, payload: None)
    log("legacy_delivery_retry_blocked", {"case_id": case_id})
    return (
        f"Кейс {case_id}: слепой повтор запрещён. "
        "Сверьте доставку и выполните reconciliation в dashboard."
    )


# ---------- обратная связь по результату (TASK_outcome_and_health.md, блок A) ----------
#
# Схема данных и чистые справочники (VERDICT_LABELS, METHOD_LABELS,
# leading_version_snapshot) – в outcome.py, у него нет своей зависимости от
# intake.py специально, чтобы dashboard/ мог читать outcome.json, не
# затягивая асинхронный клиент MAX через импорт (тот же принцип, что и у
# dashboard/config.py про intake.py целиком). Всё, что говорит с MAX
# (кнопки, состояние трёхшагового опроса, payload) – здесь, рядом с
# остальной логикой bot.py.
#
# Состояние опроса – на диске, не в памяти процесса: перезапуск службы
# между шагами (отвечает не сразу, редкий, но реальный случай) не должен
# обрывать уже начатый ответ. cases/_outcome_pending/<user_id>.json – та же
# идея, что и cases/_draft/_last_case, cases/_draft/_stale: имя с "_"
# исключает эту служебную папку и из списка кейсов, и из списка черновиков
# панели (dashboard/data.py.list_case_dirs/list_drafts).

OUTCOME_START_PREFIX = "outcome_start:"
OUTCOME_REPLACE_PREFIX = "outcome_replace:"
OUTCOME_KEEP_PREFIX = "outcome_keep:"
OUTCOME_VERDICT_PREFIX = "outcome_v:"
OUTCOME_SKIP_DETAIL_PREFIX = "outcome_skip_detail:"
OUTCOME_METHOD_PREFIX = "outcome_m:"
OUTCOME_SKIP_METHOD_PREFIX = "outcome_skip_method:"


def _outcome_pending_dir() -> Path:
    # Выводится из CASES_DIR заново на каждый вызов, не кешируется – та же
    # причина, что и у drafts_dir(): тестовый sandbox() подменяет
    # intake.CASES_DIR целиком, кеш пережил бы подмену и указывал бы на
    # настоящий cases/.
    return CASES_DIR / "_outcome_pending"


def _outcome_pending_path(user_id) -> Path:
    return _outcome_pending_dir() / f"{user_id}.json"


def load_outcome_pending(user_id) -> dict | None:
    p = _outcome_pending_path(user_id)
    if not p.is_file():
        return None
    try:
        return json.loads(p.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, OSError):
        return None


def save_outcome_pending(user_id, state: dict) -> None:
    d = _outcome_pending_dir()
    d.mkdir(parents=True, exist_ok=True)
    atomic_write_json(_outcome_pending_path(user_id), state)


def clear_outcome_pending(user_id) -> None:
    atomic_unlink(_outcome_pending_path(user_id))


def is_case_sender(case_dir: Path, user_id) -> bool:
    """A1: кнопка доступна отправителю кейса, не только владельцу – результат
    знает тот, кто был в поле. Тот же max_user_id, что читает доставка."""
    sender = read_max_user_id(case_dir / "intake.md")
    return sender is not None and user_id is not None and int(user_id) == int(sender)


def outcome_start_button(case_id: str) -> list[list[dict]]:
    return [[{"type": "callback", "text": outcome.BUTTON_TEXT,
              "payload": f"{OUTCOME_START_PREFIX}{case_id}"}]]


def _outcome_verdict_buttons(case_id: str) -> list[list[dict]]:
    return [[{"type": "callback", "text": outcome.VERDICT_LABELS[code],
              "payload": f"{OUTCOME_VERDICT_PREFIX}{case_id}:{code}"}]
            for code in outcome.VERDICT_ORDER]


def _outcome_method_buttons(case_id: str) -> list[list[dict]]:
    rows = [[{"type": "callback", "text": outcome.METHOD_LABELS[code],
              "payload": f"{OUTCOME_METHOD_PREFIX}{case_id}:{code}"}]
            for code in outcome.METHOD_ORDER]
    rows.append([{"type": "callback", "text": "Пропустить",
                  "payload": f"{OUTCOME_SKIP_METHOD_PREFIX}{case_id}"}])
    return rows


def _outcome_skip_detail_button(case_id: str) -> list[list[dict]]:
    return [[{"type": "callback", "text": "Пропустить",
              "payload": f"{OUTCOME_SKIP_DETAIL_PREFIX}{case_id}"}]]


def _outcome_replace_buttons(case_id: str) -> list[list[dict]]:
    return [[{"type": "callback", "text": "Заменить", "payload": f"{OUTCOME_REPLACE_PREFIX}{case_id}"}],
            [{"type": "callback", "text": "Оставить как есть", "payload": f"{OUTCOME_KEEP_PREFIX}{case_id}"}]]


def finalize_outcome(case_dir: Path, state: dict, responder_user_id) -> dict:
    """Пишет outcome.json – ведущая версия и её процент снимаются из
    case.json СЕЙЧАС, в момент ответа (A3: "скопировать в момент ответа,
    а не вычислять потом")."""
    leading_version, leading_version_probability = outcome.leading_version_snapshot(case_dir)
    data = {
        "schema": outcome.OUTCOME_SCHEMA,
        "verdict": state["verdict"],
        "actual_diagnosis": state.get("actual_diagnosis"),
        "verification_method": state.get("verification_method"),
        "comment": state.get("comment"),
        "responder_user_id": int(responder_user_id),
        "responded_at": datetime.now().isoformat(),
        "leading_version": leading_version,
        "leading_version_probability": leading_version_probability,
    }
    data = validate_outcome(data, str(outcome.outcome_path(case_dir)))
    atomic_write_json(
        outcome.outcome_path(case_dir), data, payload_validator=validate_outcome
    )
    return data


async def handle_outcome_callback(payload: str, user_id, api: MaxAPI, callback_id: str, log=None) -> bool:
    """True – payload распознан как часть опроса о результате и обработан,
    bot.py дальше не идёт. Каждый шаг: короткий ответ на нажатие
    (answer_callback, снимает "зависшую" кнопку) плюс полный вопрос со
    свежей клавиатурой отдельным сообщением – тот же приём, что и у
    переспроса обязательных полей (bot.py.handle_message_callback,
    SUBMIT_PAYLOAD)."""
    log = log or (lambda kind, fields: None)

    if payload.startswith(OUTCOME_START_PREFIX):
        case_id = payload[len(OUTCOME_START_PREFIX):]
        case_dir = CASES_DIR / case_id
        if not case_dir.is_dir() or not is_case_sender(case_dir, user_id):
            await api.answer_callback(callback_id, "Кейс не найден.")
            return True
        existing = outcome.load_outcome(case_dir)
        if existing is not None:
            await api.answer_callback(callback_id, "Уже есть ответ — смотрите чат.")
            await api.send_text(
                user_id, f"Уже записано: {outcome.describe(existing)}.\n\nЗаменить?",
                buttons=_outcome_replace_buttons(case_id))
            return True
        save_outcome_pending(user_id, {"case_id": case_id, "step": "verdict"})
        await api.answer_callback(callback_id, "Хорошо, вопрос — в чате.")
        await api.send_text(user_id, "Что подтвердилось?", buttons=_outcome_verdict_buttons(case_id))
        return True

    if payload.startswith(OUTCOME_KEEP_PREFIX):
        await api.answer_callback(callback_id, "Хорошо, оставил как есть.")
        return True

    if payload.startswith(OUTCOME_REPLACE_PREFIX):
        case_id = payload[len(OUTCOME_REPLACE_PREFIX):]
        case_dir = CASES_DIR / case_id
        if not case_dir.is_dir() or not is_case_sender(case_dir, user_id):
            await api.answer_callback(callback_id, "Кейс не найден.")
            return True
        save_outcome_pending(user_id, {"case_id": case_id, "step": "verdict"})
        await api.answer_callback(callback_id, "Хорошо, вопрос — в чате.")
        await api.send_text(user_id, "Что подтвердилось?", buttons=_outcome_verdict_buttons(case_id))
        return True

    if payload.startswith(OUTCOME_VERDICT_PREFIX):
        case_id, _, code = payload[len(OUTCOME_VERDICT_PREFIX):].rpartition(":")
        pending = load_outcome_pending(user_id)
        if not pending or pending.get("case_id") != case_id or pending.get("step") != "verdict" \
                or code not in outcome.VERDICT_LABELS:
            await api.answer_callback(callback_id, "Опрос уже не активен.")
            return True
        pending["verdict"] = code
        await api.answer_callback(callback_id, "Записал.")
        if code in outcome.DETAIL_VERDICTS:
            pending["step"] = "detail"
            save_outcome_pending(user_id, pending)
            await api.send_text(
                user_id, "Что именно оказалось? Можно свободным текстом, или пропустить.",
                buttons=_outcome_skip_detail_button(case_id))
        else:
            pending["step"] = "method"
            save_outcome_pending(user_id, pending)
            await api.send_text(user_id, "Как проверяли?", buttons=_outcome_method_buttons(case_id))
        return True

    if payload.startswith(OUTCOME_SKIP_DETAIL_PREFIX):
        case_id = payload[len(OUTCOME_SKIP_DETAIL_PREFIX):]
        pending = load_outcome_pending(user_id)
        if not pending or pending.get("case_id") != case_id or pending.get("step") != "detail":
            await api.answer_callback(callback_id, "Опрос уже не активен.")
            return True
        pending["step"] = "method"
        save_outcome_pending(user_id, pending)
        await api.answer_callback(callback_id, "Пропущено.")
        await api.send_text(user_id, "Как проверяли?", buttons=_outcome_method_buttons(case_id))
        return True

    if payload.startswith(OUTCOME_METHOD_PREFIX):
        case_id, _, code = payload[len(OUTCOME_METHOD_PREFIX):].rpartition(":")
        pending = load_outcome_pending(user_id)
        if not pending or pending.get("case_id") != case_id or pending.get("step") != "method" \
                or code not in outcome.METHOD_LABELS:
            await api.answer_callback(callback_id, "Опрос уже не активен.")
            return True
        pending["verification_method"] = code
        finalize_outcome(CASES_DIR / case_id, pending, user_id)
        clear_outcome_pending(user_id)
        log("outcome_recorded", {"case_id": case_id, "user_id": user_id, "verdict": pending["verdict"]})
        await api.answer_callback(callback_id, "Спасибо, записано.")
        return True

    if payload.startswith(OUTCOME_SKIP_METHOD_PREFIX):
        case_id = payload[len(OUTCOME_SKIP_METHOD_PREFIX):]
        pending = load_outcome_pending(user_id)
        if not pending or pending.get("case_id") != case_id or pending.get("step") != "method":
            await api.answer_callback(callback_id, "Опрос уже не активен.")
            return True
        finalize_outcome(CASES_DIR / case_id, pending, user_id)
        clear_outcome_pending(user_id)
        log("outcome_recorded", {"case_id": case_id, "user_id": user_id, "verdict": pending["verdict"]})
        await api.answer_callback(callback_id, "Спасибо, записано.")
        return True

    return False


async def handle_outcome_text_reply(user_id, text: str, api: MaxAPI, log=None) -> bool:
    """Свободный текст шага 2 ("что именно оказалось"). True – это был ответ
    на опрос, bot.py дальше не идёт (не в приём материала обычным
    комментарием). Один и тот же текст закрывает оба поля A3
    (фактический диагноз/свободный комментарий) – опрос задаёт про это
    ровно один свободный вопрос, делить нечего."""
    log = log or (lambda kind, fields: None)
    pending = load_outcome_pending(user_id)
    if not pending or pending.get("step") != "detail":
        return False
    value = text.strip() or None
    pending["actual_diagnosis"] = value
    pending["comment"] = value
    pending["step"] = "method"
    save_outcome_pending(user_id, pending)
    await api.send_text(user_id, "Записал. Как проверяли?",
                         buttons=_outcome_method_buttons(pending["case_id"]))
    return True


async def _give_up_if_exhausted(case_dir: Path, attempts: int, api: MaxAPI, log) -> None:
    if attempts < MAX_DELIVERY_ATTEMPTS:
        return
    payload = json.loads(_attempts_path(case_dir).read_text(encoding="utf-8"))
    last_error = payload.get("last_error", "") if isinstance(payload, dict) else ""
    reason_line = f"\nПричина последней ошибки: {last_error}" if last_error else ""
    write_stuck(
        case_dir,
        f"отправка не удалась {attempts} раз подряд, дальше не повторяется "
        f"автоматически – нужен разбор вручную (причины по попыткам в "
        f"webhook.log и delivery_attempts.json){reason_line}",
        category="delivery_attempts_exhausted",
    )
    log("delivery_gave_up", {"case_id": case_dir.name, "attempts": attempts})
    await notify_owner(
        api, f"Кейс {case_dir.name}: отправка не удалась {attempts} раз подряд, "
             f"дальше не повторяется.{reason_line}",
        log)


# Кейс 2026-09-04_001, живой прогон: POST /messages сразу после upload_file
# отвечает 400 {"code": "attachment.not.ready"} на файле 4.5 МБ – MAX
# обрабатывает вложение асинхронно, документация этого не описывает.
# Нарастающая пауза, суммарно около минуты – на файле такого размера
# обработка платформой заметно дольше, чем на мелком вложении.
ATTACHMENT_NOT_READY_CODE = "attachment.not.ready"
ATTACHMENT_READY_RETRY_DELAYS = [2, 4, 8, 16, 32]


def _is_attachment_not_ready(exc: httpx.HTTPStatusError) -> bool:
    if exc.response is None or exc.response.status_code != 400:
        return False
    try:
        return exc.response.json().get("code") == ATTACHMENT_NOT_READY_CODE
    except ValueError:
        return False


async def _send_file_when_ready(api: MaxAPI, user_id, token: str, text: str, log, before_send=None):
    """Повторяет send_file, пока MAX не закончит асинхронную обработку
    вложения. Токен не перезапрашивается – он уже валиден, ждём готовности
    самого файла на стороне платформы. Эти внутренние повторы не считаются
    в delivery_attempts.json: тот счётчик про попытки доставки целиком,
    а не про ожидание готовности вложения. Любой другой код 400 (или
    исчерпание пауз) уходит в обычный обработчик ошибок доставки, как раньше.

    TASK_polish_queue.md, блок A4: сколько ожиданий и секунд реально
    понадобилось – в лог на каждой попытке и итогом при успехе, это и есть
    данные для подбора самих пауз (сейчас 2/4/8/16/32 с подобраны по одному
    наблюдению, не по статистике)."""
    waited = 0.0
    for attempt, delay in enumerate([0] + ATTACHMENT_READY_RETRY_DELAYS):
        if delay:
            await asyncio.sleep(delay)
            waited += delay
        try:
            if before_send: before_send()
            resp = await api.send_file(user_id, token, text=text)
            if attempt:
                log("attachment_ready_after_wait",
                    {"user_id": user_id, "waits": attempt, "waited_seconds": waited})
            return resp
        except httpx.HTTPStatusError as e:
            if _is_attachment_not_ready(e) and attempt < len(ATTACHMENT_READY_RETRY_DELAYS):
                log("attachment_not_ready",
                    {"user_id": user_id, "attempt": attempt + 1, "waited_seconds": waited})
                continue
            raise


async def _housekeeping_once(api: MaxAPI, log):
    """Раз в HOUSEKEEPING_INTERVAL, реже основного цикла доставки (AUDIT4,
    дефект 8). Два из перечисленных в задании событий, которые действительно
    видны изнутри этого процесса: свободное место на диске и кейс, застрявший
    до приёма (материал есть, а RUNBOOK так и не довели до APPROVED). Внешние
    сервисы (Open-Meteo) и CHECK_*.py вызываются вручную в RUNBOOK, не этим
    процессом – отсюда их недоступность не видна, честно не покрыто."""
    try:
        usage = shutil.disk_usage(CASES_DIR if CASES_DIR.is_dir() else HERE)
        # от CASES_DIR.parent, а не от HERE: в проде это тот же корень
        # репозитория (CASES_DIR = HERE / "cases"), а в песочнице маркер
        # уходит вслед за подменённым CASES_DIR – раньше CHECK_bot_draft.py
        # трогал настоящий <repo>/.disk_low_notified (как drafts_dir() выше)
        marker = CASES_DIR.parent / ".disk_low_notified"
        if usage.free < DISK_FREE_MIN_BYTES:
            if not marker.is_file():
                atomic_write_text(marker, datetime.now().isoformat(), expected_sha256=None)
                gb_free, gb_min = usage.free / 1024**3, DISK_FREE_MIN_BYTES / 1024**3
                await notify_owner(
                    api, f"Свободного места на диске {gb_free:.1f} ГБ – ниже порога "
                         f"{gb_min:.0f} ГБ.", log)
        else:
            atomic_unlink(marker)
    except OSError:
        log("housekeeping_disk_error", {"trace": traceback.format_exc()})

    if not CASES_DIR.is_dir():
        return
    now = time.time()
    for case_dir in CASES_DIR.iterdir():
        if not case_dir.is_dir() or case_dir.name == "_draft":
            continue
        intake_md = case_dir / "intake.md"
        if not intake_md.is_file():
            continue
        if (case_dir / "APPROVED").is_file() or (case_dir / "SENT").is_file() \
                or (case_dir / "STUCK").is_file():
            continue
        age_hours = (now - intake_md.stat().st_mtime) / 3600
        if age_hours < STALE_CASE_HOURS:
            continue
        marker = case_dir / ".stale_notified"
        if marker.is_file():
            continue
        atomic_write_text(marker, datetime.now().isoformat(), expected_sha256=None)
        log("stale_case", {"case_id": case_dir.name, "age_hours": round(age_hours, 1)})
        await notify_owner(
            api, f"Кейс {case_dir.name}: материал принят более {STALE_CASE_HOURS} ч. "
                 f"назад, а APPROVED так и нет – проверить, не забыт ли.", log)

    # A5 (TASK_outcome_and_health.md): напоминание про результат – ровно
    # один раз, через OUTCOME_REMINDER_DAYS после доставки (SENT), если
    # outcome.json так и не появился. Уходит отправителю кейса, не
    # владельцу – в отличие от остальных событий housekeeping выше, это не
    # про то, что владельцу нужно вмешаться, а про то, что нужно человеку,
    # который был в поле. До проверки черновиков (drafts_root) намеренно –
    # та ветка ниже завершает функцию досрочно (return), если cases/_draft/
    # ещё ни разу не создавался, и это не должно гасить напоминание.
    for case_dir in CASES_DIR.iterdir():
        if not case_dir.is_dir() or case_dir.name.startswith("_"):
            continue
        sent_marker = case_dir / "SENT"
        if not sent_marker.is_file() or outcome.load_outcome(case_dir) is not None:
            continue
        marker = case_dir / ".outcome_reminder_sent"
        if marker.is_file():
            continue
        age_hours = (now - sent_marker.stat().st_mtime) / 3600
        if age_hours < OUTCOME_REMINDER_DAYS * 24:
            continue
        sender_id = read_max_user_id(case_dir / "intake.md")
        if not sender_id:
            continue
        if not _within_outcome_reminder_hours(now):
            # Срок настал, но сейчас ночь или выходной – ждём, маркер не
            # ставится: следующий обход housekeeping (через POLL_INTERVAL*
            # число тактов до HOUSEKEEPING_INTERVAL, не раз в сутки) снова
            # проверит и отправит, как только окно откроется.
            continue
        atomic_write_text(marker, datetime.now().isoformat(), expected_sha256=None)
        log("outcome_reminder_sent", {"case_id": case_dir.name, "age_hours": round(age_hours, 1)})
        try:
            await api.send_text(
                sender_id,
                "Если уже известно, чем закончилось — пара кнопок, это помогает "
                "точности следующих разборов.",
                buttons=outcome_start_button(case_dir.name))
        except Exception:
            log("outcome_reminder_error", {"case_id": case_dir.name, "trace": traceback.format_exc()})

    # TASK_owner_notifications.md, событие 3: черновик, который начали и не
    # довели до кнопки «Отправить». "Момент последнего файла" – самый свежий
    # mtime среди всех файлов черновика (не только meta.json – он пишется на
    # каждое успешно принятое вложение или текст, но дата фото/голосового на
    # диске надёжнее в общем случае).
    drafts_root = drafts_dir()
    if not drafts_root.is_dir():
        return
    for draft_dir in drafts_root.iterdir():
        # TASK_bot_ux.md, п.6 и п.9 завели свои служебные подпапки прямо в
        # drafts_dir() (_last_case/ – метки окна дослания, _stale/ – архив
        # брошенных черновиков) – ни та, ни другая не черновик пользователя,
        # без этой проверки цикл принял бы "_last_case" за user_id и попытался
        # бы уведомить о "брошенном черновике" несуществующего пользователя.
        if not draft_dir.is_dir() or draft_dir.name.startswith("_"):
            continue
        marker = draft_dir / ".notified_abandoned"
        files = [p for p in draft_dir.rglob("*") if p.is_file() and p.name != marker.name]
        if not files:
            continue
        # TASK_polish_queue.md, блок B4: раньше маркер блокировал повторное
        # уведомление навсегда, даже если после него в черновик пришёл новый
        # файл – человек вернулся, а бросил его уже второй раз, по другой
        # причине. Маркер честен только пока он новее последнего файла;
        # если файл пришёл после уведомления, отсчёт идёт заново от него.
        latest_file_mtime = max(p.stat().st_mtime for p in files)
        if marker.is_file() and marker.stat().st_mtime >= latest_file_mtime:
            continue
        age_hours = (now - latest_file_mtime) / 3600
        if age_hours < DRAFT_ABANDONED_HOURS:
            continue
        atomic_write_text(marker, datetime.now().isoformat())
        meta = load_meta(draft_dir.name)
        log("abandoned_draft", {"user_id": draft_dir.name, "age_hours": round(age_hours, 1)})
        await notify_owner(
            api, f"Черновик от {meta.get('name') or 'не указано'} (user_id {draft_dir.name}) "
                 f"не отправлен более {DRAFT_ABANDONED_HOURS} ч.: "
                 f"{meta.get('photos', 0)} фото, голосовое "
                 f"{'есть' if meta.get('voice') else 'нет'}, текст "
                 f"{'есть' if meta.get('texts') else 'нет'}.", log)


async def _check_awaiting_approval(api: MaxAPI, log):
    """TASK_owner_notifications.md, событие 2. На основном такте (не
    housekeeping) – собранный PDF без одобрения актуален сразу, ждать
    HOUSEKEEPING_INTERVAL незачем. Отдельно от _deliver_once() и его
    условий (STUCK, SENDING, retry-backoff) – та логика про доставку УЖЕ
    одобренного, эта – про сам факт ожидания одобрения, разные вещи, и
    задание прямо просит не трогать логику доставки."""
    if not CASES_DIR.is_dir():
        return
    for case_dir in CASES_DIR.iterdir():
        if not case_dir.is_dir() or case_dir.name.startswith(("_", ".")):
            continue
        if (case_dir / "APPROVED").is_file():
            continue
        if (case_dir / "owner_workflow.json").is_file():
            continue
        marker = case_dir / "NOTIFIED_AWAITING_APPROVAL"
        if marker.is_file():
            continue
        try:
            binding = current_case_binding(case_dir)
            pdf = case_dir / binding["artifact"]
        except Exception as exc:
            log("notify_awaiting_approval_skipped", {
                "case_id": case_dir.name,
                "reason": str(exc),
            })
            continue
        atomic_write_text(marker, datetime.now().isoformat(), expected_sha256=None)
        log("notify_awaiting_approval", {"case_id": case_dir.name})
        await notify_owner(
            api,
            f"Кейс {case_dir.name}: документ собран, ждёт классификации и "
            "одобрения точной публикации в dashboard.",
            log,
        )


def write_heartbeat() -> None:
    atomic_write_text(HEARTBEAT_PATH, datetime.now().isoformat())


async def run_delivery_loop(api: MaxAPI, log=None):
    log = log or (lambda kind, payload: None)
    log_owner_status_once(log)
    log_ca_bundle_status_once(log)
    last_housekeeping = 0.0
    last_heartbeat = 0.0
    while True:
        try:
            await _deliver_once(api, log)
        except Exception:
            log("delivery_loop_error", {"trace": traceback.format_exc()})
        try:
            await _check_awaiting_approval(api, log)
        except Exception:
            log("awaiting_approval_loop_error", {"trace": traceback.format_exc()})
        if time.monotonic() - last_housekeeping >= HOUSEKEEPING_INTERVAL:
            try:
                await _housekeeping_once(api, log)
            except Exception:
                log("housekeeping_error", {"trace": traceback.format_exc()})
            last_housekeeping = time.monotonic()
        if time.monotonic() - last_heartbeat >= HEARTBEAT_INTERVAL:
            try:
                write_heartbeat()
            except OSError:
                log("heartbeat_write_error", {"trace": traceback.format_exc()})
            last_heartbeat = time.monotonic()
        await asyncio.sleep(POLL_INTERVAL)


def _heartbeat_age_hours() -> float | None:
    if not HEARTBEAT_PATH.is_file():
        return None
    return (time.time() - HEARTBEAT_PATH.stat().st_mtime) / 3600


_HEARTBEAT_STALE_MARKER = configured_path(
    "AGROPIPE_HEARTBEAT_STALE_MARKER", HERE / ".heartbeat_stale_notified")


async def _heartbeat_watchdog_once(api: MaxAPI, log) -> None:
    """Один проход вотчдога – вынесен из run_heartbeat_watchdog() тем же
    приёмом, что и _housekeeping_once()/_deliver_once(): вызывающий цикл
    бесконечен и непроверяем напрямую, один проход – да."""
    age = _heartbeat_age_hours()
    stale = age is None or age >= HEARTBEAT_STALE_HOURS
    if stale:
        if not _HEARTBEAT_STALE_MARKER.is_file():
            atomic_write_text(
                _HEARTBEAT_STALE_MARKER,
                datetime.now().isoformat(),
                expected_sha256=None,
            )
            log("heartbeat_stale", {"age_hours": round(age, 1) if age is not None else None})
            await notify_owner(
                api, f"Фоновый цикл доставки не подавал признаков жизни больше "
                     f"{HEARTBEAT_STALE_HOURS} ч. – проверить службу (systemctl status "
                     f"agropipe-bot).", log)
    else:
        atomic_unlink(_HEARTBEAT_STALE_MARKER)


async def run_heartbeat_watchdog(api: MaxAPI, log=None):
    """B3 (TASK_outcome_and_health.md): задача, отдельная от
    run_delivery_loop, – если тот встанет молча (не упав, просто перестав
    продвигаться), эта продолжает жить в том же event loop и заметит, что
    heartbeat.txt перестал обновляться. Уведомление – один раз, до
    восстановления (маркер снимается, как только отметка снова свежая)."""
    log = log or (lambda kind, payload: None)
    while True:
        await asyncio.sleep(HEARTBEAT_WATCHDOG_INTERVAL)
        try:
            await _heartbeat_watchdog_once(api, log)
        except Exception:
            log("heartbeat_watchdog_error", {"trace": traceback.format_exc()})


def _definitely_not_sent(exc: BaseException) -> bool:
    """Only connection establishment failures prove no MAX message was accepted."""
    return isinstance(exc, (httpx.ConnectError, httpx.ConnectTimeout, httpx.PoolTimeout))


def _safe_delivery_metadata(exc: BaseException) -> dict:
    metadata = {"error_type": type(exc).__name__}
    if isinstance(exc, httpx.HTTPStatusError) and exc.response is not None:
        metadata["status_code"] = exc.response.status_code
    return metadata


async def _deliver_once(api: MaxAPI, log):
    if not CASES_DIR.is_dir():
        return
    for case_dir in sorted(p for p in CASES_DIR.iterdir() if p.is_dir()):
        if case_dir.name.startswith(("_", ".")):
            continue
        if (case_dir / "SENT").is_file():
            try:
                import client_access
                client_access.settle_case(case_dir)
            except Exception as exc:
                log('access_settlement_pending', {'case_id':case_dir.name, 'category':type(exc).__name__})
            continue
        if not (case_dir / "APPROVED").is_file():
            continue
        if (case_dir / "STUCK").is_file():
            continue
        if (case_dir / "NEEDS_REVIEW").is_file():
            # Находка вне очереди (TASK_polish_queue.md): build_case.py/render.py
            # ставят эту метку, когда case.json ссылается на кадр, которого нет
            # на диске (nut_saratov: 4 кадра в extraction.json, ни одного файла
            # в photos/, PDF собрался молча с пустыми местами). Кейс с дырой в
            # материале не уходит клиенту молча, ждёт разбора руками – снять
            # метку может только человек, убедившись, что дыра не критична.
            log("delivery_needs_review", {"case_id": case_dir.name})
            continue

        try:
            approval = load_workflow_marker(case_dir / "APPROVED", "approved")
            import client_access
            import autonomous
            from v6.runtime_gate import read as read_quality
            if client_access.is_client_case(case_dir) and approval.get('approval_method') == 'automatic-v63' and not autonomous.permitted(case_dir,read_quality(case_dir) or {}):
                raise AtomicWriteConflict('automatic approval is not valid for client delivery')
            metadata = load_operator_metadata(case_dir / "operator_metadata.json")
            if approval.get("delivery_mode") != "operator_hold":
                raise AtomicWriteConflict(
                    "automatic approval is not valid for delivery"
                )
            origin_user_id = read_max_user_id(case_dir / "intake.md")
            classification = metadata.get("classification")
            policy = approval.get("delivery_policy")
            if classification == "client":
                if approval.get("classification") not in {None, "client"} or policy not in {
                    None,
                    CLIENT_DELIVERY_POLICY,
                }:
                    raise AtomicWriteConflict("CLIENT delivery policy mismatch")
            elif classification == "test":
                expected_destination = (
                    f"max_user_id:{origin_user_id}" if origin_user_id else None
                )
                if (
                    policy != TEST_OWNER_ONLY_POLICY
                    or approval.get("classification") != "test"
                    or approval.get("destination_reference") != expected_destination
                    or not is_owner(origin_user_id)
                ):
                    raise AtomicWriteConflict("TEST_OWNER_ONLY binding mismatch")
            else:
                raise AtomicWriteConflict("unclassified case cannot enter delivery")
            if not marker_matches_current(case_dir, approval):
                write_stuck(
                    case_dir,
                    "одобрение относится к другой версии кейса или PDF – требуется "
                    "проверить текущую публикацию и одобрить её заново",
                    binding=approval,
                    category="approval_binding_mismatch",
                )
                log("delivery_approval_mismatch", {"case_id": case_dir.name})
                continue
        except Exception as exc:
            try:
                binding = current_case_binding(case_dir)
                category = (
                    "policy_rejected"
                    if "policy" in str(exc).lower()
                    or "TEST_OWNER_ONLY" in str(exc)
                    or "unclassified" in str(exc)
                    or "automatic approval" in str(exc)
                    else "approval_corrupt"
                )
                write_stuck(
                    case_dir,
                    "метка APPROVED повреждена или не привязана к версии; "
                    f"категория {type(exc).__name__}",
                    binding=binding,
                    category=category,
                )
            except Exception:
                pass
            log("delivery_approval_corrupt", {"case_id": case_dir.name, "error": str(exc)})
            continue

        request_path = case_dir / "SEND_REQUESTED"
        if not request_path.is_file():
            continue
        try:
            send_request = load_workflow_marker(request_path, "send_requested")
            request_binding_keys = [
                "case_revision", "case_sha256", "artifact", "artifact_sha256"
            ]
            if approval.get("delivery_policy") is not None:
                request_binding_keys.extend(
                    [
                        "approval_id",
                        "classification",
                        "delivery_policy",
                        "destination_reference",
                    ]
                )
            if not marker_matches_current(case_dir, send_request) or any(
                send_request.get(key) != approval.get(key)
                for key in request_binding_keys
            ):
                raise AtomicWriteConflict(
                    "send request differs from the approved publication"
                )
        except Exception as exc:
            write_stuck(
                case_dir,
                "запрос отправки повреждён или относится к другой версии; "
                f"категория {type(exc).__name__}",
                binding=approval,
                category="send_request_invalid",
            )
            log(
                "delivery_send_request_invalid",
                {"case_id": case_dir.name, "error": str(exc)},
            )
            continue

        # AUDIT4, дефект 6: SENDING – метка "отправка начата, чем закончилась –
        # неизвестно", ставится перед send_file и снимается сразу после успеха.
        # Если она уже стоит на входе сюда – прошлая попытка прервалась между
        # отправкой и записью SENT (перезапуск службы) либо получила таймаут
        # при ожидании ответа MAX. В обоих случаях неизвестно, ушёл документ
        # клиенту или нет – автоматика не имеет права рискнуть дублем, только
        # ручная сверка с получателем снимает эту метку.
        if (case_dir / "SENDING").is_file():
            if not (case_dir / "STUCK").is_file():
                try:
                    sending = load_workflow_marker(case_dir / "SENDING", "sending")
                except Exception:
                    sending = approval
                try:
                    record_delivery_outcome(
                        case_dir,
                        sending,
                        "DELIVERY_AMBIGUOUS",
                        reason="process restarted with an unresolved active attempt",
                    )
                except Exception:
                    pass
                write_stuck(
                    case_dir,
                    "отправка была начата и прервана в неизвестной точке – неизвестно, "
                    "ушёл ли документ. Спросить получателя и решить вручную",
                    binding=sending,
                    category="delivery_ambiguous",
                )
                log("delivery_interrupted", {"case_id": case_dir.name})
                await notify_owner(
                    api, f"Кейс {case_dir.name}: отправка прервана в неизвестной точке, "
                         f"неясно, дошёл ли документ. Нужна ручная сверка с получателем. "
                         f"cases/{case_dir.name}/STUCK", log)
            continue

        from dashboard.lifecycle import derive_case_lifecycle

        lifecycle = derive_case_lifecycle(case_dir)
        execution_blockers = [
            predicate.code
            for predicate in lifecycle.readiness
            if not predicate.satisfied and predicate.code != "delivery_idle"
        ]
        if execution_blockers:
            log("delivery_readiness_blocked", {
                "case_id": case_dir.name,
                "blockers": execution_blockers,
            })
            continue

        import autonomous
        if autonomous.enabled() and _attempts_path(case_dir).is_file():
            count=_read_attempts(case_dir)
            if count>=MAX_DELIVERY_ATTEMPTS:
                await _give_up_if_exhausted(case_dir,count,api,log)
                continue
            attempt_state=json.loads(_attempts_path(case_dir).read_bytes())
            if attempt_state.get('retry_at',0)>time.time():continue
        last = _last_attempt.get(case_dir.name)
        if last is not None and (time.monotonic() - last) < RETRY_BACKOFF:
            continue

        pdf_path = case_dir / approval["artifact"]
        if not pdf_path.is_file():
            log("delivery_no_pdf", {"case_id": case_dir.name})
            _last_attempt[case_dir.name] = time.monotonic()
            continue

        user_id = origin_user_id
        if not user_id:
            log("delivery_no_user_id", {"case_id": case_dir.name})
            _last_attempt[case_dir.name] = time.monotonic()
            continue

        try:
            with recovery_snapshot_lock(CASES_DIR.parent, exclusive=False):
                sending, delivery_artifact = prepare_delivery_attempt(
                    case_dir,
                    approval,
                    recipient_reference=f"max_user_id:{user_id}",
                    operation_action_id=send_request.get("operation_action_id"),
                )
        except Exception as exc:
            log("delivery_pre_send_rejected", {
                "case_id": case_dir.name,
                "error_type": type(exc).__name__,
            })
            _last_attempt[case_dir.name] = time.monotonic()
            continue

        try:
            token = await api.upload_file(delivery_artifact)
        except Exception as e:
            with recovery_snapshot_lock(CASES_DIR.parent, exclusive=False):
                try:
                    record_delivery_outcome(
                        case_dir,
                        sending,
                        "PRE_SEND_FAILURE",
                        reason=type(e).__name__,
                        provider_metadata=_safe_delivery_metadata(e),
                    )
                finally:
                    atomic_unlink(case_dir / "SENDING")
            n = _bump_attempts(case_dir, "upload", e)
            log("delivery_error", {
                "case_id": case_dir.name,
                "stage": "upload",
                "error_type": type(e).__name__,
                "status_code": _safe_delivery_metadata(e).get("status_code"),
                "attempt": n,
            })
            await _give_up_if_exhausted(case_dir, n, api, log)
            _last_attempt[case_dir.name] = time.monotonic()
            continue

        try:
            def require_current_access():
                if client_access.is_client_case(case_dir) and not client_access.admitted(case_dir):
                    raise AtomicWriteConflict('client access revoked before MAX delivery')
            resp = await _send_file_when_ready(
                api, user_id, token, text="Готовое агрономическое заключение по вашему обращению.", log=log, before_send=require_current_access)
            mid = resp.get("message", {}).get("body", {}).get("mid")
            if autonomous.enabled() and (type(mid) not in (str,int) or not str(mid)):
                raise RuntimeError('MAX delivery acknowledgement lacks message identity')
            try:
                with recovery_snapshot_lock(CASES_DIR.parent, exclusive=False):
                    write_sent(case_dir, sending, mid)
            except Exception as state_exc:
                try:
                    record_delivery_outcome(
                        case_dir,
                        sending,
                        "SENT_COMMIT_FAILED",
                        reason=type(state_exc).__name__,
                    )
                    write_stuck(
                        case_dir,
                        f"MAX подтвердил отправку, но SENT не удалось надёжно зафиксировать: "
                        f"категория {type(state_exc).__name__}. Повтор запрещён до ручной сверки",
                        binding=sending,
                        category="sent_commit_failed",
                    )
                except Exception as stuck_exc:
                    log("delivery_stuck_commit_error", {
                        "case_id": case_dir.name,
                        "error": str(stuck_exc),
                    })
                log("delivery_sent_commit_error", {
                    "case_id": case_dir.name,
                    "mid": mid,
                    "error": str(state_exc),
                })
                await notify_owner(
                    api,
                    f"Кейс {case_dir.name}: MAX подтвердил отправку, но локальный SENT "
                    f"не зафиксирован. Автоповтор остановлен, нужна ручная сверка.",
                    log,
                )
                _last_attempt[case_dir.name] = time.monotonic()
                continue
            try:
                with recovery_snapshot_lock(CASES_DIR.parent, exclusive=False):
                    atomic_unlink(case_dir / "SENDING")
                    atomic_unlink(_attempts_path(case_dir))
            except Exception:
                log("delivery_cleanup_error", {
                    "case_id": case_dir.name,
                    "trace": traceback.format_exc(),
                })
            log("delivery_sent", {"case_id": case_dir.name, "mid": mid})
            _last_attempt.pop(case_dir.name, None)
            # A1 (TASK_outcome_and_health.md): кнопка "Сообщить результат" –
            # отдельным сообщением сразу следом, не в одном вложении с
            # файлом. MAX API не документирует, держит ли одно сообщение
            # одновременно attachment=file и attachment=inline_keyboard –
            # рисковать молчаливой потерей одной из двух частей на кейсе,
            # который и так уже ушёл клиенту, не стоит; два сообщения подряд
            # (ack + результат) – тот же приём уже есть в bot.py
            # (handle_message_callback: answer_callback, потом send_text).
            # Отказ отправки кнопки не должен выглядеть как отказ доставки:
            # SENT уже записан, документ уже ушёл.
            if metadata.get("classification") == "client":
                try:
                    await api.send_text(
                        user_id,
                        "Если станет известен результат (вскрытие, обработка, дальнейшее "
                        "развитие) — сообщите, пожалуйста, это повышает точность разбора.",
                        buttons=outcome_start_button(case_dir.name))
                except Exception:
                    log("outcome_button_send_error",
                        {"case_id": case_dir.name, "trace": traceback.format_exc()})
            # Бэкап вне очереди (TASK_polish_queue.md, 04.09.2026): заявка,
            # дошедшая до клиента, должна пережить что угодно – снапшот
            # сразу же, не дожидаясь часового crontab. to_thread – tar и
            # sha256 всего cases/ синхронны и не должны блокировать цикл
            # доставки остальных кейсов. Ошибка бэкапа не должна выглядеть
            # как ошибка доставки – документ уже ушёл клиенту к этому месту.
            try:
                from pipeline_timing import now as timing_now, record as timing_record
                backup_started = timing_now()
                timing_record(case_dir, "post_delivery_backup", "RUNNING", started_at=backup_started)
                backup_result = await asyncio.to_thread(backup_cases.run_once)
                backup_ok = isinstance(backup_result, tuple) and backup_result[0] == 0
                timing_record(case_dir, "post_delivery_backup", "SUCCEEDED" if backup_ok else "FAILED",
                              started_at=backup_started, ended_at=timing_now(),
                              category=None if backup_ok else "backup_failed")
            except Exception:
                timing_record(case_dir, "post_delivery_backup", "FAILED", started_at=backup_started, ended_at=timing_now(), category="backup_failed")
                log("backup_after_sent_error", {"case_id": case_dir.name, "trace": traceback.format_exc()})
        except Exception as e:
            if _definitely_not_sent(e):
                with recovery_snapshot_lock(CASES_DIR.parent, exclusive=False):
                    record_delivery_outcome(
                        case_dir,
                        sending,
                        "PRE_SEND_FAILURE",
                        reason=type(e).__name__,
                        provider_metadata=_safe_delivery_metadata(e),
                    )
                    atomic_unlink(case_dir / "SENDING")
                n = _bump_attempts(case_dir, "send_connect", type(e).__name__)
                log("delivery_pre_send_failure", {
                    "case_id": case_dir.name,
                    "error_type": type(e).__name__,
                    "attempt": n,
                })
                await _give_up_if_exhausted(case_dir, n, api, log)
            else:
                category = (
                    "delivery_timeout_ambiguous"
                    if isinstance(e, httpx.TimeoutException)
                    else "delivery_ambiguous"
                )
                with recovery_snapshot_lock(CASES_DIR.parent, exclusive=False):
                    record_delivery_outcome(
                        case_dir,
                        sending,
                        "DELIVERY_AMBIGUOUS",
                        reason=type(e).__name__,
                        provider_metadata=_safe_delivery_metadata(e),
                    )
                    write_stuck(
                        case_dir,
                        "внешняя отправка начата, но подтверждение MAX не получено. "
                        "Автоповтор запрещён до ручной сверки",
                        binding=sending,
                        category=category,
                    )
                log("delivery_ambiguous", {
                    "case_id": case_dir.name,
                    "error_type": type(e).__name__,
                })
                await notify_owner(
                    api,
                    f"Кейс {case_dir.name}: результат отправки неоднозначен. "
                    "Сверьте доставку и выполните reconciliation в dashboard.",
                    log,
                )
            _last_attempt[case_dir.name] = time.monotonic()
