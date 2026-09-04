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
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
os.environ.setdefault("MAX_BOT_TOKEN", "check-fake-token")
# TASK_polish_queue.md, блок B1/B2: OWNER_USER_ID читается intake.py один раз
# при импорте – должен быть задан до import intake, иначе is_owner() всегда
# вернёт False и сценарии approve/retry не смогут отличить владельца.
os.environ.setdefault("OWNER_USER_ID", "900000099")

import intake  # noqa: E402
import bot  # noqa: E402

USER_ID = 900000001
OWNER_ID = int(os.environ["OWNER_USER_ID"])


class FakeAPI:
    def __init__(self):
        self.sent = []       # (user_id, text, has_buttons)
        self.answered = []   # (callback_id, text)

    async def send_text(self, user_id, text, buttons=None):
        self.sent.append((user_id, text, buttons is not None))

    async def answer_callback(self, callback_id, text):
        self.answered.append((callback_id, text))

    async def download(self, url, max_bytes=None):
        # Настоящий JPEG, не произвольные байты – assemble_case реально
        # открывает файл через PIL (_collect_photos, проверка EXIF), и до
        # блока B ни один сценарий этого файла не доходил до сборки
        # (только до отказа по недобору фото). Цвет зависит от url – тот
        # же url даёт те же байты (нужно дедупликации по хешу), разные url
        # дают разные байты (нужно счётчику уникальных фото).
        from io import BytesIO
        from PIL import Image
        color = (hash(url) % 256, (hash(url) // 256) % 256, (hash(url) // 65536) % 256)
        img = Image.new("RGB", (8, 8), color=color)
        buf = BytesIO()
        img.save(buf, format="JPEG")
        return buf.getvalue(), "image/jpeg"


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
    # TASK_polish_queue.md, блок B3: найдено вживую этим же тестом – метка
    # "недавний кейс" (record_last_case) живёт в реальной DRAFTS_DIR, её не
    # затрагивает подмена intake.CASES_DIR на временную папку. Без очистки
    # здесь сборка кейса в одном из B3-сценариев ошибочно распозналась как
    # дозаявка к реальному cases/2026-09-04_001 (recent_case_dir нашёл
    # свежую метку от предыдущего сценария в этом же тестовом прогоне) и
    # дописала в него тестовые фото – реальный кейс пришлось чинить руками.
    intake._last_case_marker_path(USER_ID).unlink(missing_ok=True)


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


def _fake_case_dir(name: str) -> Path:
    """Кейс во временной папке, не в реальном cases/ – approve_case()/
    retry_stuck_case() читают intake.CASES_DIR каждый вызов заново
    (модульная переменная, не захвачена по значению), подмена на время
    теста безопасна и не пачкает реальные данные."""
    tmp = Path(tempfile.mkdtemp())
    case_dir = tmp / name
    case_dir.mkdir(parents=True)
    return case_dir


async def check_approve_button() -> list[str]:
    """B1: кнопка approve:<id> ставит тот же файл-маркер APPROVED, что и
    touch сейчас – только для владельца, чужое нажатие отвечает нейтрально
    и ничего не меняет, повтор после SENT отвечает «уже отправлено»."""
    bad = []
    case_dir = _fake_case_dir("probe_case")
    orig_cases_dir = intake.CASES_DIR
    intake.CASES_DIR = case_dir.parent
    try:
        api = FakeAPI()
        payload = f"{intake.APPROVE_PAYLOAD_PREFIX}probe_case"

        cb = {"callback": {"callback_id": "cb1", "payload": payload, "user": {"user_id": USER_ID}}}
        await bot.handle_message_callback(cb, api)
        if (case_dir / "APPROVED").is_file():
            bad.append("B1: чужое нажатие approve поставило APPROVED")
        if "не для вас" not in api.answered[-1][1]:
            bad.append(f"B1: чужое нажатие approve не получило нейтральный ответ: {api.answered[-1][1]!r}")

        cb = {"callback": {"callback_id": "cb2", "payload": payload, "user": {"user_id": OWNER_ID}}}
        await bot.handle_message_callback(cb, api)
        if not (case_dir / "APPROVED").is_file():
            bad.append("B1: нажатие владельца не поставило APPROVED")

        (case_dir / "SENT").write_text("{}", encoding="utf-8")
        await bot.handle_message_callback(cb, api)
        if "уже отправлено" not in api.answered[-1][1]:
            bad.append(f"B1: повтор после SENT не ответил «уже отправлено»: {api.answered[-1][1]!r}")
    finally:
        intake.CASES_DIR = orig_cases_dir
        shutil.rmtree(case_dir.parent, ignore_errors=True)
    return bad


async def check_retry_button_and_command() -> list[str]:
    """B2: кнопка retry:<id> и текстовая команда «повторить <id>» снимают
    STUCK и сбрасывают delivery_attempts.json без ssh – только для
    владельца, чужое нажатие ничего не меняет."""
    bad = []
    case_dir = _fake_case_dir("stuck_case")
    case_dir2 = case_dir.parent / "stuck_case_2"
    case_dir2.mkdir()
    for d in (case_dir, case_dir2):
        (d / "STUCK").write_text("stuck\n", encoding="utf-8")
    (case_dir / "delivery_attempts.json").write_text('{"count": 5}', encoding="utf-8")
    orig_cases_dir = intake.CASES_DIR
    intake.CASES_DIR = case_dir.parent
    try:
        api = FakeAPI()
        payload = f"{intake.RETRY_PAYLOAD_PREFIX}stuck_case"

        cb = {"callback": {"callback_id": "cb1", "payload": payload, "user": {"user_id": USER_ID}}}
        await bot.handle_message_callback(cb, api)
        if not (case_dir / "STUCK").is_file():
            bad.append("B2: чужое нажатие retry сняло STUCK")

        cb = {"callback": {"callback_id": "cb2", "payload": payload, "user": {"user_id": OWNER_ID}}}
        await bot.handle_message_callback(cb, api)
        if (case_dir / "STUCK").is_file():
            bad.append("B2: кнопка retry не сняла STUCK")
        if (case_dir / "delivery_attempts.json").is_file():
            bad.append("B2: кнопка retry не сбросила delivery_attempts.json")

        msg = _text_msg("повторить stuck_case_2")
        msg["message"]["sender"]["user_id"] = OWNER_ID
        await bot.handle_message_created(msg, api)
        if (case_dir2 / "STUCK").is_file():
            bad.append("B2: текстовая команда «повторить» не сняла STUCK")

        # владелец мог бы прислать это же слово как обычный комментарий к
        # черновику – команда не должна перехватывать чужой user_id
        msg2 = _text_msg("повторить stuck_case_2")  # sender = USER_ID (не владелец)
        (case_dir2 / "STUCK").write_text("stuck\n", encoding="utf-8")
        handled = await bot._handle_owner_command(msg2["message"]["body"]["text"], USER_ID, api)
        if handled or not (case_dir2 / "STUCK").is_file():
            bad.append("B2: команда «повторить» сработала не от владельца")
    finally:
        intake.CASES_DIR = orig_cases_dir
        shutil.rmtree(case_dir.parent, ignore_errors=True)
    return bad


async def check_partial_fields_reply() -> list[str]:
    """B3, сценарий «ответил частично»: одно поле из четырёх – заполняется
    только оно, остальные строки intake.md остаются заглушками, вопрос не
    повторяется, ответ не требует полноты (пользователя нельзя запирать
    в переспросе)."""
    bad = []
    _reset_draft()
    api = FakeAPI()
    await bot.handle_message_created(_photo_msg([f"p{i}" for i in range(3)]), api)
    await bot.handle_message_callback(_cb_submit(), api)
    await bot.handle_message_created(_text_msg("хозяйство: ООО Заря"), api)
    meta = intake.load_meta(USER_ID)
    if meta.get("awaiting_fields"):
        bad.append("B3 (частично): awaiting_fields не сброшен после частичного ответа")
    if meta.get("fields") != {"хозяйство": "ООО Заря"}:
        bad.append(f"B3 (частично): ожидалось ровно одно поле, получено {meta.get('fields')!r}")

    tmp_cases = Path(tempfile.mkdtemp())
    orig_cases_dir = intake.CASES_DIR
    intake.CASES_DIR = tmp_cases
    try:
        await bot.handle_message_callback(_cb_submit(), api)  # не должен спросить снова
        assembled = [d for d in tmp_cases.iterdir() if d.is_dir()]
        if len(assembled) != 1:
            bad.append(f"B3 (частично): ожидался ровно один собранный кейс, найдено {len(assembled)}")
        else:
            intake_md = (assembled[0] / "intake.md").read_text(encoding="utf-8")
            if "хозяйство:     ООО Заря" not in intake_md:
                bad.append("B3 (частично): единственное отвеченное поле не попало в intake.md")
            if "культура:      со слов не заявлена" not in intake_md:
                bad.append("B3 (частично): неотвеченное поле «культура» не осталось заглушкой")
            if "регион:        не заявлен" not in intake_md:
                bad.append("B3 (частично): неотвеченное поле «регион» не осталось заглушкой")
    finally:
        intake.CASES_DIR = orig_cases_dir
        shutil.rmtree(tmp_cases, ignore_errors=True)
    _reset_draft()
    return bad


async def check_required_fields_prompt_and_asis() -> list[str]:
    """B3: сборка приостанавливается одним переспросом полей, если фото
    достаточно, а ни одно обязательное поле не пришло; ответ разбирается в
    intake.md, неразобранный остаток – свободным комментарием; «Отправить
    как есть» пропускает переспрос и не спрашивает дважды."""
    bad = []

    # --- сценарий: ответил (все поля) ---
    _reset_draft()
    api = FakeAPI()
    await bot.handle_message_created(_photo_msg([f"u{i}" for i in range(3)]), api)
    await bot.handle_message_callback(_cb_submit(), api)
    meta = intake.load_meta(USER_ID)
    if not meta.get("awaiting_fields"):
        bad.append("B3: переспрос полей не включился при фото ≥ MIN_CASE_PHOTOS и пустых полях")
    if not (api.sent and "культура" in api.sent[-1][1] and api.sent[-1][2]):
        bad.append("B3: сообщение с переспросом не похоже на build_fields_prompt() с кнопкой")

    await bot.handle_message_created(
        _text_msg("культура: подсолнечник\nдата съёмки: 03.09.2026\nсвободный текст про поле"), api)
    meta = intake.load_meta(USER_ID)
    if meta.get("awaiting_fields"):
        bad.append("B3: awaiting_fields не сброшен после ответа")
    if meta.get("fields", {}).get("культура") != "подсолнечник":
        bad.append(f"B3: поле «культура» не разобралось: {meta.get('fields')!r}")
    if meta.get("fields", {}).get("дата съёмки") != "03.09.2026":
        bad.append(f"B3: поле «дата съёмки» не разобралось: {meta.get('fields')!r}")

    sent_before = len(api.sent)
    tmp_cases = Path(tempfile.mkdtemp())
    orig_cases_dir = intake.CASES_DIR
    intake.CASES_DIR = tmp_cases
    try:
        await bot.handle_message_callback(_cb_submit(), api)  # fields_asked уже стоит – сразу сборка
        if any("Пришлите одним сообщением" in t for _, t, _ in api.sent[sent_before:]):
            bad.append("B3: переспрос повторился второй раз, хотя fields_asked уже стоял")
        assembled = [d for d in tmp_cases.iterdir() if d.is_dir()]
        if len(assembled) != 1:
            bad.append(f"B3: ожидался ровно один собранный кейс, найдено {len(assembled)}")
        else:
            intake_md = (assembled[0] / "intake.md").read_text(encoding="utf-8")
            if "культура:      со слов подсолнечник" not in intake_md:
                bad.append("B3: ответ «культура» не попал строкой в intake.md")
            if "съёмка:        03.09.2026" not in intake_md:
                bad.append("B3: ответ «дата съёмки» не попал в строку «съёмка» intake.md")
            if "свободный текст про поле" not in intake_md:
                bad.append("B3: неразобранный остаток ответа потерян, не попал свободным комментарием")
    finally:
        intake.CASES_DIR = orig_cases_dir
        shutil.rmtree(tmp_cases, ignore_errors=True)
    _reset_draft()

    # --- сценарий: «Отправить как есть» ---
    _reset_draft()
    api = FakeAPI()
    await bot.handle_message_created(_photo_msg([f"v{i}" for i in range(3)]), api)
    await bot.handle_message_callback(_cb_submit(), api)  # включает переспрос
    tmp_cases = Path(tempfile.mkdtemp())
    orig_cases_dir = intake.CASES_DIR
    intake.CASES_DIR = tmp_cases
    try:
        cb_asis = {"callback": {"callback_id": "cb", "payload": bot.SUBMIT_ASIS_PAYLOAD,
                                 "user": {"user_id": USER_ID}}}
        await bot.handle_message_callback(cb_asis, api)
        assembled = [d for d in tmp_cases.iterdir() if d.is_dir()]
        if len(assembled) != 1:
            bad.append(f"B3 («как есть»): ожидался ровно один собранный кейс, найдено {len(assembled)}")
        else:
            intake_md = (assembled[0] / "intake.md").read_text(encoding="utf-8")
            if "культура:      со слов не заявлена" not in intake_md:
                bad.append("B3 («как есть»): поля не должны были заполниться, но заполнились")
    finally:
        intake.CASES_DIR = orig_cases_dir
        shutil.rmtree(tmp_cases, ignore_errors=True)
    _reset_draft()
    return bad


async def _run() -> list[str]:
    bad: list[str] = []
    bad += await check_button_returns_after_refusal()
    bad += await check_button_returns_at_zero_and_two_photos()
    bad += await check_resend_confirms_new_count()
    bad += await check_duplicate_photo_not_counted_twice()
    bad += await check_approve_button()
    bad += await check_retry_button_and_command()
    bad += await check_required_fields_prompt_and_asis()
    bad += await check_partial_fields_reply()
    return bad


if __name__ == "__main__":
    all_bad = asyncio.run(_run())
    if all_bad:
        print("\n".join("FAIL  " + b for b in all_bad))
        sys.exit(1)
    print("OK")
