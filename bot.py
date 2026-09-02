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
LOG = HERE / "webhook.log"

SUBMIT_PAYLOAD = "intake_submit"


def _ru_plural(n: int, one: str, few: str, many: str) -> str:
    n10, n100 = n % 10, n % 100
    if n10 == 1 and n100 != 11:
        return one
    if 2 <= n10 <= 4 and not (12 <= n100 <= 14):
        return few
    return many

GREETING = (
    "Здравствуйте. Пришлите фото по посеву и, если удобно, голосовой "
    "комментарий – приму материал в работу.\n\n"
    "Что снять: листок бумаги с датой и номером поля, общий вид поля, рядок, "
    "растение целиком, поражённый участок вблизи, обратную сторону листа.\n"
    "Комментарий проще наговорить голосовым, чем печатать."
)


def _log(kind, payload):
    with LOG.open("a", encoding="utf-8") as f:
        f.write(f"--- {kind}\n{json.dumps(payload, ensure_ascii=False, indent=2)}\n")


@asynccontextmanager
async def lifespan(app: FastAPI):
    api = intake.MaxAPI(TOKEN)
    app.state.api = api
    task = asyncio.create_task(intake.run_delivery_loop(api, log=_log))
    yield
    task.cancel()
    await api.aclose()


app = FastAPI(lifespan=lifespan)


@app.get("/webhook")
def health():
    return {"ok": True}


async def handle_bot_started(body, api: intake.MaxAPI):
    user_id = body.get("user_id")
    if not user_id:
        return
    await api.send_text(user_id, GREETING)


async def handle_message_created(body, api: intake.MaxAPI):
    msg = body.get("message") or {}
    sender = msg.get("sender") or {}
    user_id = sender.get("user_id")
    if not user_id:
        return
    b = msg.get("body") or {}
    attachments = b.get("attachments") or []
    text = b.get("text")

    async with intake.get_user_lock(user_id):
        meta = intake.load_meta(user_id)
        if not meta.get("name"):
            meta["name"] = sender.get("name") or " ".join(
                p for p in (sender.get("first_name"), sender.get("last_name")) if p) or None

        got_content = False
        failed_network = failed_too_big = failed_limit = 0
        for att in attachments:
            kind = att.get("type")
            url = (att.get("payload") or {}).get("url")
            if not url or kind not in ("image", "audio"):
                continue

            n_files = meta.get("photos", 0) + meta.get("voice", 0)
            if n_files >= intake.MAX_DRAFT_FILES or meta.get("bytes", 0) >= intake.MAX_DRAFT_TOTAL_BYTES:
                failed_limit += 1
                continue

            try:
                content, ctype = await api.download(url)
            except intake.AttachmentTooLarge:
                _log("download_too_large", {"user_id": user_id, "type": kind})
                failed_too_big += 1
                continue
            except httpx.HTTPError:
                _log("download_error", {"user_id": user_id, "type": kind, "trace": traceback.format_exc()})
                failed_network += 1
                continue

            if meta.get("bytes", 0) + len(content) > intake.MAX_DRAFT_TOTAL_BYTES:
                failed_limit += 1
                continue

            ctype = ctype.split(";")[0].strip()
            if kind == "image":
                intake.save_photo(user_id, content, intake.IMAGE_EXT.get(ctype, "jpg"))
                meta["photos"] = meta.get("photos", 0) + 1
            else:
                intake.save_voice_raw(user_id, content, intake.AUDIO_EXT.get(ctype, "ogg"))
                meta["voice"] = meta.get("voice", 0) + 1
            meta["bytes"] = meta.get("bytes", 0) + len(content)
            got_content = True

        if text:
            intake.append_text(user_id, text)
            meta["texts"] = meta.get("texts", 0) + 1
            got_content = True

        failed_total = failed_network + failed_too_big + failed_limit
        if not got_content and not failed_total:
            return

        intake.save_meta(user_id, meta)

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
                f"Пакет уже большой (лимит {intake.MAX_DRAFT_FILES} файлов или {mb} МБ) – "
                f"{failed_limit} {word} {verb}. Нажмите «Отправить» с тем, что уже пришло, "
                f"остальное – отдельным обращением.",
            )

        if not got_content:
            return

        if not meta.get("greeted"):
            await api.send_text(
                user_id,
                "Материал получен. Можно прислать ещё, а когда всё пришлёте – нажмите «Отправить».",
                buttons=[[{"type": "callback", "text": "Отправить", "payload": SUBMIT_PAYLOAD}]],
            )
            meta["greeted"] = True
            intake.save_meta(user_id, meta)


async def handle_message_callback(body, api: intake.MaxAPI):
    cb = body.get("callback") or {}
    if cb.get("payload") != SUBMIT_PAYLOAD:
        return
    callback_id = cb.get("callback_id")
    user_id = (cb.get("user") or {}).get("user_id")
    if not user_id or not callback_id:
        return

    case_id = None
    async with intake.get_user_lock(user_id):
        meta = intake.load_meta(user_id)
        if not (meta.get("photos") or meta.get("voice") or meta.get("texts")):
            await api.answer_callback(callback_id, "Материалов не нашлось, пришлите фото или голосовое ещё раз.")
            return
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
        try:
            case_id, summary = await intake.assemble_case(user_id, meta, api=api, log=_log)
        except Exception:
            _log("assembly_error", {"user_id": user_id, "trace": traceback.format_exc()})
            await api.answer_callback(callback_id, "Не получилось собрать материал, напишите нам отдельно.")
            return

    await api.answer_callback(callback_id, summary)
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
