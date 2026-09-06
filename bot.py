"""Приёмщик MAX: копит фото/голосовое/текст в черновик, по кнопке собирает
кейс по структуре RUNBOOK, а фоновый цикл разносит готовые заключения после
того, как Никита пометит их `APPROVED`. Разбор (EXTRACTION, REASONING)
здесь не идёт – его по-прежнему прогоняют руками по RUNBOOK.

Всё входящее пишется в webhook.log целиком: формат Update на слово не
берём, смотрим по факту.
"""
import asyncio
import json
import os
import re
import traceback
from contextlib import asynccontextmanager
from pathlib import Path

import httpx
from dotenv import load_dotenv
from fastapi import FastAPI, Request

HERE = Path(__file__).parent
load_dotenv(HERE / ".env")

# intake.py читает OWNER_USER_ID из окружения на уровне модуля – импорт
# обязан идти после load_dotenv(), иначе .env не подхватывается вовсе
# (было так до этого задания: OWNER_USER_ID из .env всегда читался как
# None, потому что import intake стоял раньше load_dotenv – подтверждено
# прогоном, не только чтением).
import intake

TOKEN = os.environ["MAX_BOT_TOKEN"]
LOG = Path(os.environ.get("AGROPIPE_WEBHOOK_LOG", HERE / "webhook.log"))

# TASK_outcome_and_health.md, блок B2: эндпоинт для внешнего мониторинга
# (UptimeRobot, RUNBOOK.md, раздел «Мониторинг живости») – 200 и версия,
# ничего о кейсах и клиентах, доступен снаружи в отличие от /webhook GET
# (то тоже отвечает 200, но существует ради самой платформы MAX, не ради
# внешнего мониторинга – смысл держать оба, менять поведение старого незачем).
BOT_VERSION = "1.0"

SUBMIT_PAYLOAD = "intake_submit"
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
GREETING = (
    "Здравствуйте. Это бот приёма материалов для разбора полевых проблем, "
    "ООО «ЕвроАгроКемикалс».\n\n"
    "Пришлите 3–6 фотографий участка и комментарий текстом или голосовым, "
    "затем нажмите «Отправить».\n\n"
    "Разбор готовит Мичурин Н. И., ответ придёт сюда же."
)

# TASK_bot_ux.md, п.2: те же шесть обязательных слотов события "обращение",
# теми же словами, что в RUNBOOK.md/EXTRACTION_2.0.md – расхождение между
# инструкцией в боте и протоколом извлечения означает, что человек снимет
# не то, что нужно конвейеру. Короткие строки, читается с телефона одной
# рукой в поле.
HOW_TO_SHOOT = (
    "БУМАЖКА — листок с датой и номером поля в кадре\n"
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
RECEIVED_TEXT = "Принято. Присылайте остальное, когда закончите — нажмите «Отправить»."

UNSUPPORTED_ATTACHMENT_TEXT = "Принимаются фотографии, текст и голосовые — этот файл не подходит."


def _log(kind, payload):
    with LOG.open("a", encoding="utf-8") as f:
        f.write(f"--- {kind}\n{json.dumps(payload, ensure_ascii=False, indent=2)}\n")


@asynccontextmanager
async def lifespan(app: FastAPI):
    api = intake.MaxAPI(TOKEN)
    app.state.api = api
    task = asyncio.create_task(intake.run_delivery_loop(api, log=_log))
    # B3 (TASK_outcome_and_health.md): задача отдельная от run_delivery_loop
    # нарочно – если тот молча встанет (не упадёт процесс целиком, просто
    # перестанет продвигаться), эта продолжает работать в том же event loop
    # и заметит, что heartbeat.txt перестал обновляться.
    watchdog_task = asyncio.create_task(intake.run_heartbeat_watchdog(api, log=_log))
    yield
    task.cancel()
    watchdog_task.cancel()
    await api.aclose()


app = FastAPI(lifespan=lifespan)


@app.get("/webhook")
def health():
    return {"ok": True}


@app.get("/health")
def health_check():
    return {"status": "ok", "version": BOT_VERSION}


async def handle_bot_started(body, api: intake.MaxAPI):
    user_id = body.get("user_id")
    if not user_id:
        return
    await api.send_text(
        user_id, GREETING,
        buttons=[[{"type": "callback", "text": "Как снимать", "payload": HOW_TO_SHOOT_PAYLOAD}]],
    )


class _DraftSink:
    """Куда складывать входящее: обычный случай – черновик пользователя.
    n_photos/n_files/n_bytes читают meta "на лету", save_* пишут файл и сразу
    поднимают счётчики в том же meta – после цикла meta.save_meta() одним
    вызовом, как было."""

    def __init__(self, user_id, meta):
        self.user_id = user_id
        self.meta = meta
        self.added_photos = self.added_voice = 0

    @property
    def n_photos(self):
        return self.meta.get("photos", 0)

    @property
    def n_files(self):
        return self.meta.get("photos", 0) + self.meta.get("voice", 0)

    @property
    def n_bytes(self):
        return self.meta.get("bytes", 0)

    def save_photo(self, content, ext):
        if intake.save_photo(self.user_id, content, ext) is None:
            return  # то же фото уже в черновике – не считаем новым
        self.meta["photos"] = self.meta.get("photos", 0) + 1
        self.meta["bytes"] = self.meta.get("bytes", 0) + len(content)
        self.added_photos += 1

    def save_voice(self, content, ext):
        intake.save_voice_raw(self.user_id, content, ext)
        self.meta["voice"] = self.meta.get("voice", 0) + 1
        self.meta["bytes"] = self.meta.get("bytes", 0) + len(content)
        self.added_voice += 1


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

    @property
    def n_photos(self):
        return self._n_photos

    @property
    def n_files(self):
        return self._n_photos + self._n_voice

    @property
    def n_bytes(self):
        return self._n_bytes

    def save_photo(self, content, ext):
        if intake.append_photo_to_case(self.case_dir, content, ext) is None:
            return  # то же фото уже в кейсе – не считаем новым
        self._n_photos += 1
        self._n_bytes += len(content)
        self.added_photos += 1

    def save_voice(self, content, ext):
        intake.append_voice_to_case(self.case_dir, content, ext)
        self._n_voice += 1
        self._n_bytes += len(content)
        self.added_voice += 1


async def _ingest_attachments(api, sink, attachments):
    """Общий приёмный цикл для черновика и для дослания в кейс – различие
    только в sink. Возвращает (got_content, failed_network, failed_too_big,
    failed_limit, failed_unsupported)."""
    got_content = False
    failed_network = failed_too_big = failed_limit = failed_unsupported = 0

    for att in attachments:
        kind = att.get("type")
        url = (att.get("payload") or {}).get("url")

        # TASK_bot_ux.md, п.8: стикер, видеокружок, документ и т.п. – тип
        # вложения не image/audio (AttachmentTypes: image, video, audio,
        # file, sticker, contact, share, location). Раньше тихо
        # пропускались, ни один счётчик отказа не срабатывал.
        if kind not in ("image", "audio") or not url:
            failed_unsupported += 1
            continue

        if sink.n_files >= intake.MAX_DRAFT_FILES or sink.n_bytes >= intake.MAX_DRAFT_TOTAL_BYTES:
            failed_limit += 1
            continue
        if kind == "image" and sink.n_photos >= intake.MAX_DRAFT_PHOTOS:
            failed_limit += 1
            continue

        try:
            content, ctype = await api.download(url)
        except intake.AttachmentTooLarge:
            _log("download_too_large", {"type": kind})
            failed_too_big += 1
            continue
        except httpx.HTTPError:
            _log("download_error", {"type": kind, "trace": traceback.format_exc()})
            failed_network += 1
            continue

        if sink.n_bytes + len(content) > intake.MAX_DRAFT_TOTAL_BYTES:
            failed_limit += 1
            continue

        ctype = ctype.split(";")[0].strip()
        # TASK_bot_ux.md, п.8: неподдерживаемый формат изображения/аудио –
        # раньше молча подставлялось "jpg"/"ogg" по умолчанию (.get(ctype,
        # "jpg")), файл принимался под чужим расширением вместо явного
        # отказа – PIL/ffmpeg могли споткнуться об это уже при сборке кейса,
        # без всякой связи с исходной причиной.
        if kind == "image":
            ext = intake.IMAGE_EXT.get(ctype)
            if ext is None:
                failed_unsupported += 1
                continue
            sink.save_photo(content, ext)
        else:
            ext = intake.AUDIO_EXT.get(ctype)
            if ext is None:
                failed_unsupported += 1
                continue
            sink.save_voice(content, ext)
        got_content = True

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
            f"Нажмите «Отправить» с тем, что уже пришло, остальное – отдельным обращением.",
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


async def handle_message_created(body, api: intake.MaxAPI):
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
        # TASK_bot_ux.md, п.6: материал от того же пользователя в течение
        # получаса после сборки кейса дополняет его, а не заводит кейс-
        # близнец (наблюдалось живьём: два кейса с разницей в минуту).
        recent_case = intake.recent_case_dir(user_id)
        if recent_case is not None:
            sink = _CaseSink(recent_case)
            got_content, fn, ftb, fl, fu = await _ingest_attachments(api, sink, attachments)

            added_text = False
            if text:
                intake.append_text_to_case(recent_case, text)
                added_text = True
                got_content = True

            if sink.added_photos or sink.added_voice or added_text:
                intake.bump_intake_counts(recent_case, sink.added_photos, sink.added_voice, added_text)
                parts = []
                if sink.added_photos:
                    parts.append(f"+{sink.added_photos} фото")
                if sink.added_voice:
                    parts.append("+голосовое")
                if added_text:
                    parts.append("+текст")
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

        meta = intake.load_meta(user_id)

        # TASK_polish_queue.md, блок B3: ответ на переспрос обязательных
        # полей (см. handle_message_callback, SUBMIT_PAYLOAD) – разбирается
        # отдельно от обычного приёма, чтобы не задваивать текст и полем,
        # и комментарием. Вложения в этом же сообщении (редкий случай) в
        # этот ход не обрабатываются – следующим сообщением обычным порядком.
        if meta.get("awaiting_fields") and text:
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
                user_id, confirm + " Можно нажимать «Отправить».",
                buttons=[[{"type": "callback", "text": "Отправить", "payload": SUBMIT_PAYLOAD}]],
            )
            return

        if not meta.get("name"):
            meta["name"] = sender.get("name") or " ".join(
                p for p in (sender.get("first_name"), sender.get("last_name")) if p) or None

        sink = _DraftSink(user_id, meta)
        got_content, failed_network, failed_too_big, failed_limit, failed_unsupported = \
            await _ingest_attachments(api, sink, attachments)

        if text:
            intake.append_text(user_id, text)
            meta["texts"] = meta.get("texts", 0) + 1
            got_content = True

        failed_total = failed_network + failed_too_big + failed_limit + failed_unsupported
        if not got_content and not failed_total:
            return

        intake.save_meta(user_id, meta)

        await _send_failure_messages(api, user_id, failed_network, failed_too_big, failed_limit, failed_unsupported)

        if not got_content:
            return

        if meta.get("awaiting_recount"):
            # Досыл после отказа по недобору фото – раньше здесь было тихо,
            # потому что "greeted" уже стоял с первого кадра и в этот блок
            # код вообще не заходил (баг из практики, см. handle_message_callback).
            # Пользователь должен увидеть новый счёт и снова получить кнопку.
            photos_n = meta.get("photos", 0)
            word = _ru_plural(photos_n, "фотография", "фотографии", "фотографий")
            if photos_n >= intake.MIN_CASE_PHOTOS:
                recount_text = f"Принято {photos_n} {word} — можно нажимать «Отправить»."
            else:
                recount_text = (f"Принято {photos_n} {word}, нужно хотя бы "
                                 f"{intake.MIN_CASE_PHOTOS}. Пришлите ещё.")
            await api.send_text(
                user_id, recount_text,
                buttons=[[{"type": "callback", "text": "Отправить", "payload": SUBMIT_PAYLOAD}]],
            )
            meta["awaiting_recount"] = False
            intake.save_meta(user_id, meta)
        elif not meta.get("greeted"):
            await api.send_text(
                user_id, RECEIVED_TEXT,
                buttons=[[{"type": "callback", "text": "Отправить", "payload": SUBMIT_PAYLOAD}]],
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
                f"Пришлите ещё и нажмите «Отправить» снова.",
            )
            await api.send_text(
                user_id, "Присылайте фотографии, когда будут готовы — нажмите «Отправить».",
                buttons=[[{"type": "callback", "text": "Отправить", "payload": SUBMIT_PAYLOAD}]],
            )
            return
        if photos_n < 6:
            incomplete_warning = (" Кадров меньше полного набора (3–5 из 6) — "
                                   "достоверность разбора будет ниже.")

        # AUDIT4, дефект 13: ничем не было ограничено число кейсов от одного
        # пользователя в сутки – ни для повторных нажатий по ошибке, ни для
        # умышленного злоупотребления.
        if intake.cases_today_for_user(user_id) >= intake.MAX_CASES_PER_USER_PER_DAY:
            await api.answer_callback(
                callback_id,
                f"Сегодня уже принято {intake.MAX_CASES_PER_USER_PER_DAY} обращений с вашего "
                f"аккаунта – дневной лимит. Напишите нам напрямую, если это не повтор.",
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
                callback_id, "Извините, не получилось собрать материал — нажмите «Отправить» ещё раз.")
            await intake.notify_owner(
                api, f"Сбой при сборке кейса, user_id {user_id} — подробности в webhook.log "
                     f"(assembly_error).", _log)
            return

    await api.answer_callback(callback_id, summary + incomplete_warning)
    await asyncio.sleep(0.6)
    await api.send_text(user_id, "Принято в работу.")


@app.post("/webhook")
async def webhook(request: Request):
    body = await request.json()
    _log("headers", dict(request.headers))
    _log("update", body)

    api: intake.MaxAPI = request.app.state.api
    update_type = body.get("update_type")
    try:
        if update_type == "bot_started":
            await handle_bot_started(body, api)
        elif update_type == "message_created":
            await handle_message_created(body, api)
        elif update_type == "message_callback":
            await handle_message_callback(body, api)
    except Exception:
        _log("webhook_error", {"update_type": update_type, "trace": traceback.format_exc()})

    return {"ok": True}
