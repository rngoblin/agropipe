#!/usr/bin/env python3
"""Проверка приёма материалов в bot.py/intake.py: кнопка «Отправить»
возвращается после отказа по недобору фото, досыл после отказа
подтверждается новым счётом, повтор одного и того же вложения по
хешу содержимого не считается новым фото.

    .venv/bin/python CHECK_bot_draft.py

Разбор реального инцидента (user_id 130068606, 04.09.2026): (1) отказ
по недобору фото отвечал только answer_callback — это снимает
«зависшую» кнопку (TASK_intake.md), но не присылает новую клавиатуру,
а текст обещал «нажмите «Отправить» снова»; (2) досыл после отказа шёл
в тишину, потому что подтверждение вешалось на флаг "greeted",
взводимый ещё при первом кадре; (3) MAX продублировал одну и ту же
отправку — 4 уникальных кадра дошли по три раза каждый, черновик считал
12 фото вместо 4. Сценарии 1-3 закрывают первое и второе, сценарий 4 —
третье (intake.save_photo/append_photo_to_case).

Поддельный MaxAPI перехватывает send_text/answer_callback вместо
сетевых вызовов; download() возвращает байты, зависящие от url, чтобы
разные «фото» были разными файлами, а повтор url — настоящим дублем.
"""
import asyncio
import os
import shutil
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
os.environ.setdefault("MAX_BOT_TOKEN", "check-fake-token")

import intake  # noqa: E402
import bot  # noqa: E402

USER_ID = 900000001


class FakeAPI:
    def __init__(self):
        self.sent = []       # (user_id, text, has_buttons)
        self.answered = []   # (callback_id, text)

    async def send_text(self, user_id, text, buttons=None):
        self.sent.append((user_id, text, buttons is not None))

    async def answer_callback(self, callback_id, text):
        self.answered.append((callback_id, text))

    async def download(self, url, max_bytes=None):
        return f"fake-bytes-{url}".encode(), "image/jpeg"


def _photo_msg(urls):
    return {
        "message": {
            "sender": {"user_id": USER_ID, "name": "Проверка"},
            "body": {"attachments": [{"type": "image", "payload": {"url": u}} for u in urls]},
        }
    }


def _text_msg(text):
    return {"message": {"sender": {"user_id": USER_ID, "name": "Проверка"},
                         "body": {"text": text}}}


def _cb_submit():
    return {"callback": {"callback_id": "cb", "payload": bot.SUBMIT_PAYLOAD,
                          "user": {"user_id": USER_ID}}}


def _reset_draft():
    shutil.rmtree(intake.draft_dir(USER_ID), ignore_errors=True)


async def check_button_returns_after_refusal() -> list[str]:
    """Отказ по недобору фото должен прислать новое сообщение с кнопкой
    «Отправить», не только answer_callback."""
    bad = []
    _reset_draft()
    api = FakeAPI()
    await bot.handle_message_created(_photo_msg(["a"]), api)
    sent_before = len(api.sent)
    await bot.handle_message_callback(_cb_submit(), api)
    if "нужно хотя бы" not in api.answered[-1][1]:
        bad.append("отказ по недобору фото не сработал")
    if len(api.sent) != sent_before + 1:
        bad.append("после отказа не пришло отдельное сообщение с кнопкой")
    elif not api.sent[-1][2]:
        bad.append("сообщение после отказа не несёт кнопку «Отправить»")
    _reset_draft()
    return bad


async def check_button_returns_at_zero_and_two_photos() -> list[str]:
    """Смежный случай: тот же код обслуживает 0 и 2 фото, не только 1 —
    должен вести себя так же."""
    bad = []
    for n_photos, label in ((0, "0 фото (только текст)"), (2, "2 фото")):
        _reset_draft()
        api = FakeAPI()
        if n_photos == 0:
            await bot.handle_message_created(_text_msg("комментарий без фото"), api)
        else:
            await bot.handle_message_created(_photo_msg([f"u{i}" for i in range(n_photos)]), api)
        await bot.handle_message_callback(_cb_submit(), api)
        if f"Принято {n_photos}" not in api.answered[-1][1]:
            bad.append(f"{label}: не тот счёт в отказе — {api.answered[-1][1]!r}")
        if not (api.sent and api.sent[-1][2]):
            bad.append(f"{label}: кнопка не вернулась после отказа")
    _reset_draft()
    return bad


async def check_resend_confirms_new_count() -> list[str]:
    """Фото, присланные после отказа, попадают в тот же черновик, и бот
    подтверждает новый счёт с кнопкой, а не молчит."""
    bad = []
    _reset_draft()
    api = FakeAPI()
    await bot.handle_message_created(_photo_msg(["a"]), api)
    await bot.handle_message_callback(_cb_submit(), api)  # отказ: 1 < MIN_CASE_PHOTOS
    sent_before = len(api.sent)
    await bot.handle_message_created(_photo_msg(["b", "c"]), api)
    meta = intake.load_meta(USER_ID)
    if meta.get("photos") != 3:
        bad.append(f"фото после отказа не попали в тот же черновик: photos={meta.get('photos')}")
    if len(api.sent) != sent_before + 1:
        bad.append("досыл после отказа не подтверждён отдельным сообщением")
    else:
        if "Принято 3" not in api.sent[-1][1]:
            bad.append(f"подтверждение не называет новый счёт: {api.sent[-1][1]!r}")
        if not api.sent[-1][2]:
            bad.append("подтверждение досыла не несёт кнопку «Отправить»")
    if meta.get("awaiting_recount"):
        bad.append("флаг awaiting_recount не сброшен после подтверждения")
    _reset_draft()
    return bad


async def check_duplicate_photo_not_counted_twice() -> list[str]:
    """Дедупликация по хешу содержимого: то же вложение (тот же url у
    MAX = те же байты), присланное трижды, — один файл на диске,
    счётчик считает уникальные, а не входящие. Форма реального
    инцидента: 4 уникальных кадра пришли по три раза каждый."""
    bad = []
    _reset_draft()
    api = FakeAPI()
    await bot.handle_message_created(_photo_msg(["a", "b", "b", "c", "b"]), api)
    meta = intake.load_meta(USER_ID)
    if meta.get("photos") != 3:
        bad.append(f"дубли посчитаны как новые фото: photos={meta.get('photos')} (ожидались 3 уникальных)")
    on_disk = list((intake.draft_dir(USER_ID) / "photos").glob("*"))
    if len(on_disk) != 3:
        bad.append(f"на диске {len(on_disk)} файлов вместо 3 уникальных")

    # непохожие по содержимому фото (разный url -> разные байты) не
    # должны склеиваться дублем друг с другом
    await bot.handle_message_created(_photo_msg(["d"]), api)
    meta = intake.load_meta(USER_ID)
    if meta.get("photos") != 4:
        bad.append(f"непохожее фото ошибочно принято за дубль: photos={meta.get('photos')}")

    _reset_draft()
    return bad


async def _run() -> list[str]:
    bad: list[str] = []
    bad += await check_button_returns_after_refusal()
    bad += await check_button_returns_at_zero_and_two_photos()
    bad += await check_resend_confirms_new_count()
    bad += await check_duplicate_photo_not_counted_twice()
    return bad


if __name__ == "__main__":
    all_bad = asyncio.run(_run())
    if all_bad:
        print("\n".join("FAIL  " + b for b in all_bad))
        sys.exit(1)
    print("OK")
