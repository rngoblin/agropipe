#!/usr/bin/env python3
"""Проверка приёма материалов в bot.py/intake.py: кнопка «Отправить»
возвращается после отказа по недобору фото, досыл после отказа
подтверждается новым счётом, повтор одного и того же вложения по
хешу содержимого не считается новым фото, кнопки владельца (одобрить,
повторить), переспрос обязательных полей перед сборкой.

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

TASK_polish_queue.md, находка вне очереди после блока B: первая версия
этого файла подменяла intake.CASES_DIR только вокруг сборки кейса, а
черновик (drafts_dir()) писался в реальный cases/_draft/ – и однажды
пометка "недавний кейс" (record_last_case), пережившая между сценариями
в реальной drafts_dir(), заставила сборку тестового кейса дозаявиться в
настоящий cases/2026-09-04_001, уже отправленный клиенту. Починено
структурно, не аккуратностью: sandbox() ниже подменяет intake.CASES_DIR
на temp-папку для ЦЕЛОГО сценария (черновик и сборка вместе – "мимо
подмены" стало некуда деться, drafts_dir() в intake.py выводится из
CASES_DIR заново на каждый вызов, не кеширует старое значение), и ставит
жёсткий предохранитель: пока sandbox активен, любая запись (open на
запись, mkdir, unlink, shutil.rmtree/move/copy) в реальный cases/ падает
SandboxEscapeError вместо тихого выполнения. check_sandbox_guard_blocks_escape
проверяет сам предохранитель намеренной порчей.

Поддельный MaxAPI перехватывает send_text/answer_callback вместо
сетевых вызовов; download() возвращает настоящий JPEG (не произвольные
байты – assemble_case реально открывает файл через PIL), байты зависят
от url, чтобы разные «фото» были разными файлами, а повтор url —
настоящим дублем.
"""
import asyncio
import builtins
import contextlib
import io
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

# Захвачено один раз, до какой-либо подмены – это и есть "реальный cases/",
# запись в который предохранитель ниже блокирует, пока активен sandbox().
REAL_CASES_DIR = intake.CASES_DIR.resolve()


class SandboxEscapeError(RuntimeError):
    pass


def _is_forbidden(path) -> bool:
    try:
        resolved = Path(os.fspath(path)).resolve()
    except (OSError, ValueError, TypeError):
        return False
    return resolved == REAL_CASES_DIR or REAL_CASES_DIR in resolved.parents


def _is_write_mode(mode) -> bool:
    mode = mode or "r"
    return any(c in mode for c in "wax+")


_real_builtins_open = builtins.open
_real_io_open = io.open
_real_path_open = Path.open
_real_path_mkdir = Path.mkdir
_real_path_unlink = Path.unlink
_real_path_rmdir = Path.rmdir
_real_shutil_rmtree = shutil.rmtree
_real_shutil_move = shutil.move
_real_shutil_copy = shutil.copy
_real_shutil_copy2 = shutil.copy2


def _guard(path, op: str):
    if _is_forbidden(path):
        raise SandboxEscapeError(
            f"тестовый режим: {op} в реальный {REAL_CASES_DIR} – {path}")


def _guarded_builtins_open(file, mode="r", *a, **kw):
    if _is_write_mode(mode):
        _guard(file, "open")
    return _real_builtins_open(file, mode, *a, **kw)


def _guarded_io_open(file, mode="r", *a, **kw):
    if _is_write_mode(mode):
        _guard(file, "open")
    return _real_io_open(file, mode, *a, **kw)


def _guarded_path_open(self, mode="r", *a, **kw):
    if _is_write_mode(mode):
        _guard(self, "open")
    return _real_path_open(self, mode, *a, **kw)


def _guarded_path_mkdir(self, *a, **kw):
    _guard(self, "mkdir")
    return _real_path_mkdir(self, *a, **kw)


def _guarded_path_unlink(self, *a, **kw):
    _guard(self, "unlink")
    return _real_path_unlink(self, *a, **kw)


def _guarded_path_rmdir(self, *a, **kw):
    _guard(self, "rmdir")
    return _real_path_rmdir(self, *a, **kw)


def _guarded_shutil_rmtree(path, *a, **kw):
    _guard(path, "rmtree")
    return _real_shutil_rmtree(path, *a, **kw)


def _guarded_shutil_move(src, dst, *a, **kw):
    _guard(dst, "move")
    return _real_shutil_move(src, dst, *a, **kw)


def _guarded_shutil_copy(src, dst, *a, **kw):
    _guard(dst, "copy")
    return _real_shutil_copy(src, dst, *a, **kw)


def _guarded_shutil_copy2(src, dst, *a, **kw):
    _guard(dst, "copy2")
    return _real_shutil_copy2(src, dst, *a, **kw)


@contextlib.contextmanager
def sandbox():
    """intake.CASES_DIR – единственная точка, которую тест подменяет
    (drafts_dir() в intake.py выводится из неё заново на каждый вызов, не
    кеширует старое значение – структурная часть починки). Плюс жёсткий
    предохранитель: пока активен, любая запись в REAL_CASES_DIR падает
    SandboxEscapeError, а не выполняется тихо."""
    tmp = Path(tempfile.mkdtemp())
    orig_cases_dir = intake.CASES_DIR
    intake.CASES_DIR = tmp
    builtins.open = _guarded_builtins_open
    io.open = _guarded_io_open
    Path.open = _guarded_path_open
    Path.mkdir = _guarded_path_mkdir
    Path.unlink = _guarded_path_unlink
    Path.rmdir = _guarded_path_rmdir
    shutil.rmtree = _guarded_shutil_rmtree
    shutil.move = _guarded_shutil_move
    shutil.copy = _guarded_shutil_copy
    shutil.copy2 = _guarded_shutil_copy2
    try:
        yield tmp
    finally:
        intake.CASES_DIR = orig_cases_dir
        builtins.open = _real_builtins_open
        io.open = _real_io_open
        Path.open = _real_path_open
        Path.mkdir = _real_path_mkdir
        Path.unlink = _real_path_unlink
        Path.rmdir = _real_path_rmdir
        shutil.rmtree = _real_shutil_rmtree
        shutil.move = _real_shutil_move
        shutil.copy = _real_shutil_copy
        shutil.copy2 = _real_shutil_copy2
        _real_shutil_rmtree(tmp, ignore_errors=True)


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


def _text_msg(text, user_id=USER_ID):
    return {"message": {"sender": {"user_id": user_id, "name": "Проверка"},
                         "body": {"text": text}}}


def _cb(payload, user_id=USER_ID, callback_id="cb"):
    return {"callback": {"callback_id": callback_id, "payload": payload,
                          "user": {"user_id": user_id}}}


def _cb_submit():
    return _cb(bot.SUBMIT_PAYLOAD)


async def _assembled_case(cases_dir: Path) -> Path | None:
    # "_draft" – черновики, теперь тоже внутри песочницы (drafts_dir()
    # выводится из intake.CASES_DIR), не собранный кейс.
    dirs = [d for d in cases_dir.iterdir() if d.is_dir() and d.name != "_draft"]
    return dirs[0] if len(dirs) == 1 else None


async def check_button_returns_after_refusal() -> list[str]:
    """Отказ по недобору фото должен прислать новое сообщение с кнопкой
    «Отправить», не только answer_callback."""
    bad = []
    with sandbox():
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
    return bad


async def check_button_returns_at_zero_and_two_photos() -> list[str]:
    """Смежный случай: тот же код обслуживает 0 и 2 фото, не только 1 —
    должен вести себя так же."""
    bad = []
    for n_photos, label in ((0, "0 фото (только текст)"), (2, "2 фото")):
        with sandbox():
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
    return bad


async def check_resend_confirms_new_count() -> list[str]:
    """Фото, присланные после отказа, попадают в тот же черновик, и бот
    подтверждает новый счёт с кнопкой, а не молчит."""
    bad = []
    with sandbox():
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
    return bad


async def check_duplicate_photo_not_counted_twice() -> list[str]:
    """Дедупликация по хешу содержимого: то же вложение (тот же url у
    MAX = те же байты), присланное трижды, — один файл на диске,
    счётчик считает уникальные, а не входящие. Форма реального
    инцидента: 4 уникальных кадра пришли по три раза каждый."""
    bad = []
    with sandbox():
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
    return bad


async def check_approve_button() -> list[str]:
    """B1: кнопка approve:<id> ставит тот же файл-маркер APPROVED, что и
    touch сейчас – только для владельца, чужое нажатие отвечает нейтрально
    и ничего не меняет, повтор после SENT отвечает «уже отправлено»."""
    bad = []
    with sandbox() as cases_dir:
        case_dir = cases_dir / "probe_case"
        case_dir.mkdir()
        api = FakeAPI()
        payload = f"{intake.APPROVE_PAYLOAD_PREFIX}probe_case"

        await bot.handle_message_callback(_cb(payload, user_id=USER_ID, callback_id="cb1"), api)
        if (case_dir / "APPROVED").is_file():
            bad.append("B1: чужое нажатие approve поставило APPROVED")
        if "не для вас" not in api.answered[-1][1]:
            bad.append(f"B1: чужое нажатие approve не получило нейтральный ответ: {api.answered[-1][1]!r}")

        cb_owner = _cb(payload, user_id=OWNER_ID, callback_id="cb2")
        await bot.handle_message_callback(cb_owner, api)
        if not (case_dir / "APPROVED").is_file():
            bad.append("B1: нажатие владельца не поставило APPROVED")

        (case_dir / "SENT").write_text("{}", encoding="utf-8")
        await bot.handle_message_callback(cb_owner, api)
        if "уже отправлено" not in api.answered[-1][1]:
            bad.append(f"B1: повтор после SENT не ответил «уже отправлено»: {api.answered[-1][1]!r}")
    return bad


async def check_retry_button_and_command() -> list[str]:
    """B2: кнопка retry:<id> и текстовая команда «повторить <id>» снимают
    STUCK и сбрасывают delivery_attempts.json без ssh – только для
    владельца, чужое нажатие ничего не меняет."""
    bad = []
    with sandbox() as cases_dir:
        case_dir = cases_dir / "stuck_case"
        case_dir2 = cases_dir / "stuck_case_2"
        case_dir.mkdir()
        case_dir2.mkdir()
        for d in (case_dir, case_dir2):
            (d / "STUCK").write_text("stuck\n", encoding="utf-8")
        (case_dir / "delivery_attempts.json").write_text('{"count": 5}', encoding="utf-8")

        api = FakeAPI()
        payload = f"{intake.RETRY_PAYLOAD_PREFIX}stuck_case"

        await bot.handle_message_callback(_cb(payload, user_id=USER_ID, callback_id="cb1"), api)
        if not (case_dir / "STUCK").is_file():
            bad.append("B2: чужое нажатие retry сняло STUCK")

        await bot.handle_message_callback(_cb(payload, user_id=OWNER_ID, callback_id="cb2"), api)
        if (case_dir / "STUCK").is_file():
            bad.append("B2: кнопка retry не сняла STUCK")
        if (case_dir / "delivery_attempts.json").is_file():
            bad.append("B2: кнопка retry не сбросила delivery_attempts.json")

        await bot.handle_message_created(_text_msg("повторить stuck_case_2", user_id=OWNER_ID), api)
        if (case_dir2 / "STUCK").is_file():
            bad.append("B2: текстовая команда «повторить» не сняла STUCK")

        # владелец мог бы прислать это же слово как обычный комментарий к
        # черновику – команда не должна перехватывать чужой user_id
        (case_dir2 / "STUCK").write_text("stuck\n", encoding="utf-8")
        handled = await bot._handle_owner_command("повторить stuck_case_2", USER_ID, api)
        if handled or not (case_dir2 / "STUCK").is_file():
            bad.append("B2: команда «повторить» сработала не от владельца")
    return bad


async def check_required_fields_prompt_and_asis() -> list[str]:
    """B3: сборка приостанавливается одним переспросом полей, если фото
    достаточно, а ни одно обязательное поле не пришло; ответ разбирается в
    intake.md, неразобранный остаток – свободным комментарием; «Отправить
    как есть» пропускает переспрос и не спрашивает дважды."""
    bad = []

    # --- сценарий: ответил (все поля) ---
    with sandbox() as cases_dir:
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
        await bot.handle_message_callback(_cb_submit(), api)  # fields_asked уже стоит – сразу сборка
        if any("Пришлите одним сообщением" in t for _, t, _ in api.sent[sent_before:]):
            bad.append("B3: переспрос повторился второй раз, хотя fields_asked уже стоял")
        assembled = await _assembled_case(cases_dir)
        if assembled is None:
            bad.append(f"B3: ожидался ровно один собранный кейс, найдено {len(list(cases_dir.iterdir()))}")
        else:
            intake_md = (assembled / "intake.md").read_text(encoding="utf-8")
            if "культура:      со слов подсолнечник" not in intake_md:
                bad.append("B3: ответ «культура» не попал строкой в intake.md")
            if "съёмка:        03.09.2026" not in intake_md:
                bad.append("B3: ответ «дата съёмки» не попал в строку «съёмка» intake.md")
            if "свободный текст про поле" not in intake_md:
                bad.append("B3: неразобранный остаток ответа потерян, не попал свободным комментарием")

    # --- сценарий: «Отправить как есть» ---
    with sandbox() as cases_dir:
        api = FakeAPI()
        await bot.handle_message_created(_photo_msg([f"v{i}" for i in range(3)]), api)
        await bot.handle_message_callback(_cb_submit(), api)  # включает переспрос
        await bot.handle_message_callback(_cb(bot.SUBMIT_ASIS_PAYLOAD), api)
        assembled = await _assembled_case(cases_dir)
        if assembled is None:
            bad.append(f"B3 («как есть»): ожидался ровно один собранный кейс, найдено {len(list(cases_dir.iterdir()))}")
        else:
            intake_md = (assembled / "intake.md").read_text(encoding="utf-8")
            if "культура:      со слов не заявлена" not in intake_md:
                bad.append("B3 («как есть»): поля не должны были заполниться, но заполнились")
    return bad


async def check_partial_fields_reply() -> list[str]:
    """B3, сценарий «ответил частично»: одно поле из четырёх – заполняется
    только оно, остальные строки intake.md остаются заглушками, вопрос не
    повторяется, ответ не требует полноты (пользователя нельзя запирать
    в переспросе)."""
    bad = []
    with sandbox() as cases_dir:
        api = FakeAPI()
        await bot.handle_message_created(_photo_msg([f"p{i}" for i in range(3)]), api)
        await bot.handle_message_callback(_cb_submit(), api)
        await bot.handle_message_created(_text_msg("хозяйство: ООО Заря"), api)
        meta = intake.load_meta(USER_ID)
        if meta.get("awaiting_fields"):
            bad.append("B3 (частично): awaiting_fields не сброшен после частичного ответа")
        if meta.get("fields") != {"хозяйство": "ООО Заря"}:
            bad.append(f"B3 (частично): ожидалось ровно одно поле, получено {meta.get('fields')!r}")

        await bot.handle_message_callback(_cb_submit(), api)  # не должен спросить снова
        assembled = await _assembled_case(cases_dir)
        if assembled is None:
            bad.append(f"B3 (частично): ожидался ровно один собранный кейс, найдено {len(list(cases_dir.iterdir()))}")
        else:
            intake_md = (assembled / "intake.md").read_text(encoding="utf-8")
            if "хозяйство:     ООО Заря" not in intake_md:
                bad.append("B3 (частично): единственное отвеченное поле не попало в intake.md")
            if "культура:      со слов не заявлена" not in intake_md:
                bad.append("B3 (частично): неотвеченное поле «культура» не осталось заглушкой")
            if "регион:        не заявлен" not in intake_md:
                bad.append("B3 (частично): неотвеченное поле «регион» не осталось заглушкой")
    return bad


async def check_sandbox_guard_blocks_escape() -> list[str]:
    """Предохранитель сам по себе – с ВКЛЮЧЁННОЙ, настоящей, ни разу не
    тронутой _guard(), и с целью, которая физически не может задеть
    реальные данные, даже если _guard() вообще ничего не остановит.

    TASK_polish_queue.md, находка вне очереди: первая версия этой проверки
    временно отключала саму _guard() (превращала её в no-op) и целилась
    в реальный cases/nut_saratov, чтобы увидеть тест красным. С отключённой
    на секунду защитой это по-настоящему и необратимо удалило демо-кейс с
    диска – "проверка предохранителя" сама стала дырой в нём. Здесь иначе:
    _guard() не трогается вообще, а _real_* – низкоуровневые операции, во
    что делегирует вызов ПОСЛЕ проверки _guard() – на время теста подменены
    на "отравленную" функцию, которая вместо настоящей ФС бросает
    _PoisonPill. Если _guard() когда-нибудь пропустит запрещённый путь –
    тест поймает это через _PoisonPill, а не через реальную запись:
    настоящий cases/ недостижим в принципе на всём протяжении проверки,
    а не "обычно заблокирован кодом, у которого могла быть ошибка"."""
    bad = []

    class _PoisonPill(Exception):
        pass

    def _poison(*a, **kw):
        raise _PoisonPill("вызов дошёл до делегирования в настоящую ФС – _guard() не остановил его раньше")

    global _real_builtins_open, _real_io_open, _real_path_open, _real_path_mkdir
    global _real_path_unlink, _real_path_rmdir, _real_shutil_rmtree
    global _real_shutil_move, _real_shutil_copy, _real_shutil_copy2

    saved = (_real_builtins_open, _real_io_open, _real_path_open, _real_path_mkdir,
             _real_path_unlink, _real_path_rmdir, _real_shutil_rmtree,
             _real_shutil_move, _real_shutil_copy, _real_shutil_copy2)
    (_real_builtins_open, _real_io_open, _real_path_open, _real_path_mkdir,
     _real_path_unlink, _real_path_rmdir, _real_shutil_rmtree,
     _real_shutil_move, _real_shutil_copy, _real_shutil_copy2) = (_poison,) * 10

    # Одноразовое имя, никогда не имя настоящего кейса – вторая, не
    # единственная линия защиты (первая и решающая – отравленные _real_*
    # выше). Файл/папка никогда фактически не создаются: делегирование
    # либо не происходит (_guard() остановил раньше), либо ловится
    # _PoisonPill – реальной операции над этим путём не бывает ни при
    # каком исходе.
    probe = REAL_CASES_DIR / "_sandbox_guard_probe.tmp"
    try:
        with sandbox():
            for op_name, action in (
                ("write_text", lambda: probe.write_text("x", encoding="utf-8")),
                ("mkdir", lambda: probe.mkdir()),
                ("rmtree", lambda: shutil.rmtree(probe)),
            ):
                try:
                    action()
                    bad.append(f"предохранитель: {op_name} в реальный cases/ не заблокирован")
                except SandboxEscapeError:
                    pass  # ожидаемо: _guard() остановил до делегирования
                except _PoisonPill:
                    bad.append(f"предохранитель: {op_name} дошёл до делегирования в настоящую ФС "
                               f"(перехвачено заглушкой, реальных данных не коснулось)")
            # Восстановить ДО выхода из sandbox() – иначе собственная уборка
            # sandbox() (rmtree своей временной папки на __exit__) тоже
            # наткнётся на отраву: это её законная работа с её же tmp, не
            # с REAL_CASES_DIR, глушить незачем.
            (_real_builtins_open, _real_io_open, _real_path_open, _real_path_mkdir,
             _real_path_unlink, _real_path_rmdir, _real_shutil_rmtree,
             _real_shutil_move, _real_shutil_copy, _real_shutil_copy2) = saved
    finally:
        (_real_builtins_open, _real_io_open, _real_path_open, _real_path_mkdir,
         _real_path_unlink, _real_path_rmdir, _real_shutil_rmtree,
         _real_shutil_move, _real_shutil_copy, _real_shutil_copy2) = saved

    # предохранитель не должен пережить sandbox() – вне него та же запись
    # обязана снова работать штатно. Это не проверка блокировки (мы здесь
    # ждём успеха, не исключения), поэтому без отравленных заглушек: сама
    # операция безобидна – одноразовое имя, немедленная уборка.
    real_probe = REAL_CASES_DIR / "_sandbox_guard_probe_outside.tmp"
    try:
        real_probe.write_text("ok", encoding="utf-8")
        real_probe.unlink()
    except SandboxEscapeError:
        bad.append("предохранитель остался активным после выхода из sandbox()")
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
    bad += await check_sandbox_guard_blocks_escape()
    return bad


if __name__ == "__main__":
    all_bad = asyncio.run(_run())
    if all_bad:
        print("\n".join("FAIL  " + b for b in all_bad))
        sys.exit(1)
    print("OK")
