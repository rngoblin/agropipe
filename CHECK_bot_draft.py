#!/usr/bin/env python3
"""Проверка приёма материалов в bot.py/intake.py: кнопка «Отправить»
возвращается после отказа по недобору фото, досыл после отказа
подтверждается новым счётом, повтор одного и того же вложения по
хешу содержимого не считается новым фото, кнопки владельца (одобрить,
повторить), переспрос обязательных полей перед сборкой.

Плюс обратная связь по результату (TASK_outcome_and_health.md, блок A):
кнопка "Сообщить результат" после реальной доставки (через настоящий
intake._deliver_once()), доступность только отправителю кейса, все четыре
вердикта шага 1 дают валидный по схеме outcome.json, шаги 2/3 пропускаются
без поломки, повторное нажатие предлагает заменить (не плодит второй файл),
ведущая версия снимается на момент ответа и не пересчитывается после
перевыпуска case.json, напоминание через OUTCOME_REMINDER_DAYS уходит один
раз, outcome.json попадает в манифест бэкапа, схема ловит порчу (лишний
ключ, отсутствие обязательного поля); напоминание уважает рабочее окно
(пн-пт, 9-19 МСК) – не будит в выходной или ночью, не теряется, ждёт
следующего обхода.

Плюс мониторинг живости (TASK_outcome_and_health.md, блок B): /health не
раскрывает ничего сверх status/version, вотчдог heartbeat уведомляет один
раз при зависании фонового цикла и снимает состояние при восстановлении,
notify_failure.py (аварийное уведомление systemd OnFailure=) шлёт при
первом сбое и подавляет дубли в окне дедупликации.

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
import json
import os
import shutil
import sys
import tempfile
import time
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
import outcome  # noqa: E402
import backup_cases  # noqa: E402
import case_state  # noqa: E402
from template.case_schema import Outcome  # noqa: E402
from state_atomicity import atomic_write_bytes, atomic_write_json, atomic_write_text  # noqa: E402

USER_ID = 900000001
OWNER_ID = int(os.environ["OWNER_USER_ID"])

# Захвачено один раз, до какой-либо подмены – это и есть "реальный cases/",
# запись в который предохранитель ниже блокирует, пока активен sandbox().
REAL_CASES_DIR = intake.CASES_DIR.resolve()


def _prepare_publishable_case(case_dir: Path, user_id: int | None = None) -> None:
    payload = json.loads(
        (HERE / "experiments/visual-v2/fixtures/buguruslan_corn.json").read_text(
            encoding="utf-8"
        )
    )
    payload["meta"]["case_id"] = case_dir.name
    payload["photos"] = []
    atomic_write_json(case_dir / "case.json", payload)
    conclusion = case_dir / f"{case_dir.name}_zakluchenie.pdf"
    decision = case_dir / f"{case_dir.name}_list.pdf"
    report = case_dir / f"{case_dir.name}_otchet.pdf"
    atomic_write_bytes(conclusion, b"%PDF-1.4 fake conclusion")
    atomic_write_bytes(decision, b"%PDF-1.4 fake list")
    atomic_write_bytes(report, b"%PDF-1.4 fake report")
    case_state.write_publication_manifest(
        case_dir,
        case_dir / "case.json",
        [("report_pdf", report), ("zakluchenie_pdf", conclusion), ("list_pdf", decision)],
    )
    atomic_write_json(case_dir / "operator_metadata.json", {
        "schema": case_state.OPERATOR_METADATA_SCHEMA,
        "classification": "client",
        "classified_at": case_state.utc_now(),
        "classified_by": "acceptance-test",
    })
    if user_id is not None:
        atomic_write_text(case_dir / "intake.md",
            f"съёмка: 01.09.2026\nобращение: 01.09.2026\nmax_user_id: {user_id}\n",
        )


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
        self.sent = []          # (user_id, text, has_buttons)
        self.raw_buttons = []   # buttons целиком, тот же индекс, что и sent
        self.answered = []      # (callback_id, text)
        self.files_sent = []    # (user_id, token) – через send_file, не send_text

    async def send_text(self, user_id, text, buttons=None):
        self.sent.append((user_id, text, buttons is not None))
        self.raw_buttons.append(buttons)

    async def answer_callback(self, callback_id, text):
        self.answered.append((callback_id, text))

    async def upload_file(self, path):
        return f"faketoken:{path.name}"

    async def send_file(self, user_id, token, text=""):
        self.files_sent.append((user_id, token))
        return {"message": {"body": {"mid": 1}}}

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


def _payload(buttons, row=0, col=0):
    return buttons[row][col]["payload"]


def _last_buttons(api: "FakeAPI"):
    return api.raw_buttons[-1]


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
    """B1: legacy approve callback не может менять approval state."""
    bad = []
    with sandbox() as cases_dir:
        case_dir = cases_dir / "probe_case"
        case_dir.mkdir()
        _prepare_publishable_case(case_dir)
        api = FakeAPI()
        payload = f"{intake.APPROVE_PAYLOAD_PREFIX}probe_case"

        await bot.handle_message_callback(_cb(payload, user_id=USER_ID, callback_id="cb1"), api)
        if (case_dir / "APPROVED").is_file():
            bad.append("B1: чужое нажатие approve поставило APPROVED")
        if "не для вас" not in api.answered[-1][1]:
            bad.append(f"B1: чужое нажатие approve не получило нейтральный ответ: {api.answered[-1][1]!r}")

        cb_owner = _cb(payload, user_id=OWNER_ID, callback_id="cb2")
        await bot.handle_message_callback(cb_owner, api)
        if (case_dir / "APPROVED").is_file():
            bad.append("B1: legacy owner callback обошёл canonical approval policy")
        if "отключено" not in api.answered[-1][1]:
            bad.append(f"B1: owner callback не направил в dashboard: {api.answered[-1][1]!r}")
    return bad


async def check_retry_button_and_command() -> list[str]:
    """B2: legacy retry callback и команда не могут снять STUCK."""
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
        if not (case_dir / "STUCK").is_file():
            bad.append("B2: legacy owner callback снял STUCK")
        if not (case_dir / "delivery_attempts.json").is_file():
            bad.append("B2: legacy owner callback удалил evidence attempts")
        if "запрещён" not in api.answered[-1][1]:
            bad.append("B2: legacy owner callback не объяснил запрет blind retry")

        await bot.handle_message_created(_text_msg("повторить stuck_case_2", user_id=OWNER_ID), api)
        if not (case_dir2 / "STUCK").is_file():
            bad.append("B2: текстовая команда «повторить» сняла STUCK")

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
        # 18.09.2026: «как есть» пропускает переспрос полей, но не шаг даты
        if await _assembled_case(cases_dir) is not None:
            bad.append("B3 («как есть»): кейс собран без ответа на шаг даты съёмки")
        await bot.handle_message_callback(_cb(bot.SURVEY_DATE_PAYLOADS["unknown"]), api)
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
        if any("Пришлите одним сообщением" in t for _, t, _ in api.sent[-1:]):
            bad.append("B3 (частично): переспрос полей повторился")
        # 18.09.2026: дата не названа – перед сборкой шаг даты
        await bot.handle_message_callback(_cb(bot.SURVEY_DATE_PAYLOADS["unknown"]), api)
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


def _log(kind, payload):
    pass


async def _deliver_case(cases_dir: Path, case_id: str, user_id: int, api: "FakeAPI") -> Path:
    """Одобренный кейс с "PDF", доставленный настоящим intake._deliver_once()
    – та же функция, что и в бою, ставит SENT и (A1) шлёт кнопку "Сообщить
    результат" следом. backup_cases.run_once подменяется на no-op: настоящий
    вызов попытался бы писать снапшот в ~/backups (или туда, куда указывает
    backup_config.yaml на этой машине) – путь вне cases/, sandbox() его не
    перехватывает, это не выдумка, а реальная запись за пределами песочницы."""
    case_dir = cases_dir / case_id
    case_dir.mkdir()
    _prepare_publishable_case(case_dir, user_id)
    approval = case_state.write_approval(
        case_dir,
        approved_by="acceptance-test",
        operation_action_id="action_acceptance_approve",
    )
    case_state.write_send_request(
        case_dir,
        approval,
        requested_by="acceptance-test",
        expected_revision=approval["case_revision"],
        operation_action_id="action_acceptance_send",
    )

    orig_run_once = backup_cases.run_once
    backup_cases.run_once = lambda: None
    try:
        await intake._deliver_once(api, _log)
    finally:
        backup_cases.run_once = orig_run_once
    return case_dir


async def check_outcome_button_sent_after_delivery() -> list[str]:
    """A1: кнопка "Сообщить результат" уходит отдельным сообщением сразу
    вслед за доставленным документом, тому же отправителю."""
    bad = []
    with sandbox() as cases_dir:
        api = FakeAPI()
        case_dir = await _deliver_case(cases_dir, "probe_delivered", USER_ID, api)
        if not (case_dir / "SENT").is_file():
            bad.append("A1: тестовая доставка не поставила SENT — дальше проверять нечего")
            return bad
        if len(api.files_sent) != 1:
            bad.append(f"A1: ожидался ровно один файл через send_file, отправлено {len(api.files_sent)}")
            return bad
        if len(api.sent) < 1:
            bad.append("A1: кнопка результата не пришла отдельным сообщением после доставки файла")
            return bad
        last_user, _, has_buttons = api.sent[-1]
        if last_user != USER_ID or not has_buttons:
            bad.append("A1: кнопка результата не пришла тому же отправителю")
        else:
            payload = _payload(_last_buttons(api))
            if payload != f"{intake.OUTCOME_START_PREFIX}probe_delivered":
                bad.append(f"A1: неверный payload у кнопки результата: {payload!r}")
    return bad


async def check_outcome_only_sender_can_respond() -> list[str]:
    """A1: кнопка доступна отправителю кейса, не первому встречному, кто
    узнал case_id."""
    bad = []
    with sandbox() as cases_dir:
        api = FakeAPI()
        uid, stranger = USER_ID + 300, USER_ID + 301
        case_id = "probe_stranger"
        await _deliver_case(cases_dir, case_id, uid, api)

        await bot.handle_message_callback(
            _cb(f"{intake.OUTCOME_START_PREFIX}{case_id}", user_id=stranger, callback_id="cb_s"), api)
        if "не найден" not in api.answered[-1][1]:
            bad.append(f"A1: чужое нажатие «Сообщить результат» не отклонено: {api.answered[-1][1]!r}")
        if intake.load_outcome_pending(stranger) is not None:
            bad.append("A1: чужое нажатие всё равно завело состояние опроса")

        await bot.handle_message_callback(
            _cb(f"{intake.OUTCOME_START_PREFIX}{case_id}", user_id=uid, callback_id="cb_ok"), api)
        if intake.load_outcome_pending(uid) is None:
            bad.append("A1: настоящий отправитель не смог начать опрос")
    return bad


async def check_outcome_four_verdicts_produce_valid_json() -> list[str]:
    """A2/A3: все четыре ветки шага 1 доходят до корректного, проходящего
    схему outcome.json; свободный текст шага 2 (только для "другое"/
    "частично") попадает в actual_diagnosis, состояние опроса очищается."""
    bad = []
    with sandbox() as cases_dir:
        api = FakeAPI()
        for i, code in enumerate(outcome.VERDICT_ORDER):
            uid = USER_ID + 100 + i
            case_id = f"probe_verdict_{code}"
            case_dir = await _deliver_case(cases_dir, case_id, uid, api)

            await bot.handle_message_callback(_cb(f"{intake.OUTCOME_START_PREFIX}{case_id}", user_id=uid), api)
            await bot.handle_message_callback(
                _cb(f"{intake.OUTCOME_VERDICT_PREFIX}{case_id}:{code}", user_id=uid), api)
            if code in outcome.DETAIL_VERDICTS:
                await bot.handle_message_created(_text_msg("оказалась пузырчатая головня", user_id=uid), api)
            await bot.handle_message_callback(
                _cb(f"{intake.OUTCOME_METHOD_PREFIX}{case_id}:field", user_id=uid), api)

            p = case_dir / "outcome.json"
            if not p.is_file():
                bad.append(f"A2/A3 ({code}): outcome.json не создан")
                continue
            data = json.loads(p.read_text(encoding="utf-8"))
            try:
                Outcome.model_validate(data)
            except Exception as e:
                bad.append(f"A2/A3 ({code}): outcome.json не проходит схему: {e}")
                continue
            if data.get("schema") != "agro.outcome/v1.0":
                bad.append(f"A2/A3 ({code}): outcome.json не содержит current schema ID")
            if data["verdict"] != code:
                bad.append(f"A2/A3 ({code}): записан вердикт {data['verdict']!r}")
            if code in outcome.DETAIL_VERDICTS and not data.get("actual_diagnosis"):
                bad.append(f"A2/A3 ({code}): свободный текст шага 2 не попал в actual_diagnosis")
            if code not in outcome.DETAIL_VERDICTS and data.get("actual_diagnosis") is not None:
                bad.append(f"A2/A3 ({code}): actual_diagnosis заполнен без вопроса шага 2")
            if data.get("responder_user_id") != uid:
                bad.append(f"A2/A3 ({code}): responder_user_id не совпадает с ответившим")
            if intake.load_outcome_pending(uid) is not None:
                bad.append(f"A2/A3 ({code}): состояние опроса не очищено после ответа")
    return bad


async def check_outcome_steps_can_be_skipped() -> list[str]:
    """A2: шаги 2 и 3 пропускаются кнопкой «Пропустить» без поломки —
    outcome.json всё равно пишется, лишние поля остаются null."""
    bad = []
    with sandbox() as cases_dir:
        api = FakeAPI()
        uid = USER_ID + 200
        case_id = "probe_skip"
        case_dir = await _deliver_case(cases_dir, case_id, uid, api)
        await bot.handle_message_callback(_cb(f"{intake.OUTCOME_START_PREFIX}{case_id}", user_id=uid), api)
        await bot.handle_message_callback(
            _cb(f"{intake.OUTCOME_VERDICT_PREFIX}{case_id}:different", user_id=uid), api)
        await bot.handle_message_callback(
            _cb(f"{intake.OUTCOME_SKIP_DETAIL_PREFIX}{case_id}", user_id=uid), api)
        await bot.handle_message_callback(
            _cb(f"{intake.OUTCOME_SKIP_METHOD_PREFIX}{case_id}", user_id=uid), api)
        p = case_dir / "outcome.json"
        if not p.is_file():
            bad.append("A2: пропуск шагов 2/3 не дошёл до записи outcome.json")
            return bad
        data = json.loads(p.read_text(encoding="utf-8"))
        Outcome.model_validate(data)
        if data.get("actual_diagnosis") is not None or data.get("verification_method") is not None:
            bad.append(f"A2: пропущенные шаги не должны оставлять значения — получено {data}")
        if data["verdict"] != "different":
            bad.append("A2: вердикт потерян при пропуске уточняющих шагов")
    return bad


async def check_outcome_repeat_offers_replace_not_second_file() -> list[str]:
    """A1: повторное нажатие после уже поданного ответа предлагает
    исправить (показывает записанное, спрашивает "заменить?"), не создаёт
    второй файл и не переписывает ответ без явного подтверждения."""
    bad = []
    with sandbox() as cases_dir:
        api = FakeAPI()
        uid = USER_ID + 400
        case_id = "probe_replace"
        case_dir = await _deliver_case(cases_dir, case_id, uid, api)
        await bot.handle_message_callback(_cb(f"{intake.OUTCOME_START_PREFIX}{case_id}", user_id=uid), api)
        await bot.handle_message_callback(
            _cb(f"{intake.OUTCOME_VERDICT_PREFIX}{case_id}:confirmed", user_id=uid), api)
        await bot.handle_message_callback(
            _cb(f"{intake.OUTCOME_SKIP_METHOD_PREFIX}{case_id}", user_id=uid), api)
        first = json.loads((case_dir / "outcome.json").read_text(encoding="utf-8"))

        sent_before = len(api.sent)
        await bot.handle_message_callback(
            _cb(f"{intake.OUTCOME_START_PREFIX}{case_id}", user_id=uid, callback_id="cb2"), api)
        if len(api.sent) != sent_before + 1:
            bad.append("A1: повторное нажатие не прислало предложение заменить")
        elif "Заменить" not in json.dumps(_last_buttons(api), ensure_ascii=False):
            bad.append("A1: повторное нажатие не предложило кнопку «Заменить»")
        if json.loads((case_dir / "outcome.json").read_text(encoding="utf-8")) != first:
            bad.append("A1: сам показ предложения заменить уже изменил записанный ответ")

        await bot.handle_message_callback(
            _cb(f"{intake.OUTCOME_KEEP_PREFIX}{case_id}", user_id=uid, callback_id="cb3"), api)
        if json.loads((case_dir / "outcome.json").read_text(encoding="utf-8")) != first:
            bad.append("A1: «Оставить как есть» изменил записанный ответ")

        await bot.handle_message_callback(
            _cb(f"{intake.OUTCOME_REPLACE_PREFIX}{case_id}", user_id=uid, callback_id="cb4"), api)
        await bot.handle_message_callback(
            _cb(f"{intake.OUTCOME_VERDICT_PREFIX}{case_id}:different", user_id=uid, callback_id="cb5"), api)
        await bot.handle_message_created(_text_msg("на деле пыльная головня", user_id=uid), api)
        await bot.handle_message_callback(
            _cb(f"{intake.OUTCOME_SKIP_METHOD_PREFIX}{case_id}", user_id=uid, callback_id="cb6"), api)
        files = list(case_dir.glob("outcome*.json"))
        if len(files) != 1:
            bad.append(f"A1: замена ответа должна оставить один файл outcome.json, найдено {len(files)}")
        replaced = json.loads((case_dir / "outcome.json").read_text(encoding="utf-8"))
        if replaced["verdict"] != "different":
            bad.append("A1: замена не применила новый вердикт")
    return bad


async def check_outcome_leading_version_snapshot_at_answer_time() -> list[str]:
    """A3: ведущая версия и её процент снимаются из case.json в момент
    ответа и не пересчитываются позже — перевыпуск case.json ПОСЛЕ ответа
    не должен задним числом менять уже записанный outcome.json."""
    bad = []
    with sandbox() as cases_dir:
        api = FakeAPI()
        uid = USER_ID + 500
        case_id = "probe_leading"
        case_dir = await _deliver_case(cases_dir, case_id, uid, api)
        case_payload = json.loads((case_dir / "case.json").read_text(encoding="utf-8"))
        case_payload["objects"][0]["versions"][0]["name"] = "Версия A"
        case_payload["objects"][0]["versions"][0]["p"] = 60
        case_payload["objects"][0]["versions"][1]["name"] = "Версия B"
        case_payload["objects"][0]["versions"][1]["p"] = 30
        atomic_write_json(case_dir / "case.json", case_payload)

        await bot.handle_message_callback(_cb(f"{intake.OUTCOME_START_PREFIX}{case_id}", user_id=uid), api)
        await bot.handle_message_callback(
            _cb(f"{intake.OUTCOME_VERDICT_PREFIX}{case_id}:confirmed", user_id=uid), api)
        await bot.handle_message_callback(
            _cb(f"{intake.OUTCOME_SKIP_METHOD_PREFIX}{case_id}", user_id=uid), api)
        data = json.loads((case_dir / "outcome.json").read_text(encoding="utf-8"))
        if data.get("leading_version") != "Версия A" or data.get("leading_version_probability") != 60:
            bad.append(f"A3: ведущая версия на момент ответа снята неверно: "
                       f"{data.get('leading_version')!r}, {data.get('leading_version_probability')!r}")

        case_payload["objects"][0]["versions"][0]["name"] = "Версия C"
        case_payload["objects"][0]["versions"][0]["p"] = 90
        atomic_write_json(case_dir / "case.json", case_payload)
        data_after = json.loads((case_dir / "outcome.json").read_text(encoding="utf-8"))
        if data_after.get("leading_version") != "Версия A":
            bad.append("A3: outcome.json задним числом унаследовал версию из перевыпущенного case.json")
    return bad


def _msk_ts(year, month, day, hour) -> float:
    from datetime import datetime as _dt
    from zoneinfo import ZoneInfo
    return _dt(year, month, day, hour, tzinfo=ZoneInfo("Europe/Moscow")).timestamp()


@contextlib.contextmanager
def _frozen_housekeeping_clock(now_ts: float):
    """_housekeeping_once() читает и время.time() (порог по дням/часам), и
    shutil.disk_usage() (порог по диску, не про эту проверку вовсе) – оба
    подменяются вместе на время сравнения с фиксированным "сейчас":
    настоящее свободное место на машине, где гоняется проверка, не должно
    решать, пишет ли housekeeping .disk_low_notified вне песочницы (путь
    вне cases/, sandbox() его не перехватывает)."""
    orig_time = time.time
    orig_disk_usage = shutil.disk_usage
    intake.time.time = lambda: now_ts
    shutil.disk_usage = lambda path: type("Usage", (), {"free": 10**12, "total": 10**12})()
    try:
        yield
    finally:
        intake.time.time = orig_time
        shutil.disk_usage = orig_disk_usage


async def check_outcome_reminder_sent_once_and_respects_outcome() -> list[str]:
    """A5: напоминание уходит отправителю ровно один раз, через
    OUTCOME_REMINDER_DAYS после SENT, и не уходит вовсе, если outcome.json
    уже есть или порог ещё не прошёл. "Сейчас" зафиксировано на будний
    день в рабочие часы (см. отдельно check_outcome_reminder_respects_
    business_hours) – иначе этот тест сам стал бы то красным, то зелёным
    в зависимости от того, когда его реально запустили."""
    bad = []
    with sandbox() as cases_dir:
        api = FakeAPI()
        now_ts = _msk_ts(2026, 9, 7, 12)  # понедельник, 12:00 МСК
        old_time = now_ts - (intake.OUTCOME_REMINDER_DAYS + 1) * 86400

        due = cases_dir / "probe_reminder_due"
        due.mkdir()
        (due / "intake.md").write_text(f"max_user_id: {USER_ID + 600}\n", encoding="utf-8")
        (due / "SENT").write_text("{}", encoding="utf-8")
        os.utime(due / "SENT", (old_time, old_time))

        answered = cases_dir / "probe_reminder_answered"
        answered.mkdir()
        (answered / "intake.md").write_text(f"max_user_id: {USER_ID + 601}\n", encoding="utf-8")
        (answered / "SENT").write_text("{}", encoding="utf-8")
        os.utime(answered / "SENT", (old_time, old_time))
        (answered / "outcome.json").write_text(json.dumps({
            "schema": "agro.outcome/v1.0",
            "verdict": "confirmed",
            "actual_diagnosis": None,
            "verification_method": None,
            "comment": None,
            "responder_user_id": USER_ID,
            "responded_at": "2026-01-01T00:00:00",
            "leading_version": None,
            "leading_version_probability": None,
        }), encoding="utf-8")

        fresh = cases_dir / "probe_reminder_fresh"
        fresh.mkdir()
        (fresh / "intake.md").write_text(f"max_user_id: {USER_ID + 602}\n", encoding="utf-8")
        (fresh / "SENT").write_text("{}", encoding="utf-8")
        os.utime(fresh / "SENT", (now_ts, now_ts))

        with _frozen_housekeeping_clock(now_ts):
            await intake._housekeeping_once(api, _log)
            reminded_due = [u for u, _, _ in api.sent if u == USER_ID + 600]
            if not reminded_due:
                bad.append("A5: напоминание не ушло по кейсу старше порога без ответа")
            if any(u == USER_ID + 601 for u, _, _ in api.sent):
                bad.append("A5: напоминание ушло по кейсу, где ответ уже есть")
            if any(u == USER_ID + 602 for u, _, _ in api.sent):
                bad.append("A5: напоминание ушло раньше срока")
            if not (due / ".outcome_reminder_sent").is_file():
                bad.append("A5: маркер напоминания не записан")

            sent_before = len(api.sent)
            await intake._housekeeping_once(api, _log)
            if len(api.sent) != sent_before:
                bad.append("A5: напоминание отправлено повторно при повторном обходе")
    return bad


async def check_outcome_reminder_respects_business_hours() -> list[str]:
    """Разбор с обратной связью (07.09.2026, TASK_outcome_and_health.md):
    напоминание не должно будить агронома в выходной или ночью – ждёт
    ближайшего рабочего окна (пн-пт, 9-19 МСК), не теряется и не ставит
    маркер преждевременно."""
    bad = []
    with sandbox() as cases_dir:
        api = FakeAPI()
        saturday_early = _msk_ts(2026, 9, 5, 7)     # суббота, 07:00 МСК
        weekday_night = _msk_ts(2026, 9, 7, 23)     # понедельник, 23:00 МСК
        weekday_noon = _msk_ts(2026, 9, 8, 12)      # вторник, 12:00 МСК
        old_time = saturday_early - (intake.OUTCOME_REMINDER_DAYS + 1) * 86400

        c = cases_dir / "probe_reminder_hours"
        c.mkdir()
        (c / "intake.md").write_text(f"max_user_id: {USER_ID + 700}\n", encoding="utf-8")
        (c / "SENT").write_text("{}", encoding="utf-8")
        os.utime(c / "SENT", (old_time, old_time))

        with _frozen_housekeeping_clock(saturday_early):
            await intake._housekeeping_once(api, _log)
        if any(u == USER_ID + 700 for u, _, _ in api.sent):
            bad.append("A5: напоминание ушло в выходной день (суббота 07:00 МСК)")
        if (c / ".outcome_reminder_sent").is_file():
            bad.append("A5: маркер поставлен в выходной, хотя напоминание не отправлено — "
                        "напоминание потерялось бы навсегда")

        with _frozen_housekeeping_clock(weekday_night):
            await intake._housekeeping_once(api, _log)
        if any(u == USER_ID + 700 for u, _, _ in api.sent):
            bad.append("A5: напоминание ушло ночью в будний день (23:00 МСК)")

        with _frozen_housekeeping_clock(weekday_noon):
            await intake._housekeeping_once(api, _log)
        if not any(u == USER_ID + 700 for u, _, _ in api.sent):
            bad.append("A5: напоминание так и не ушло в рабочее время буднего дня")
        if not (c / ".outcome_reminder_sent").is_file():
            bad.append("A5: маркер не поставлен после отправки в рабочее время")
    return bad


async def check_outcome_json_included_in_backup_manifest() -> list[str]:
    """A3: outcome.json попадает в бэкап – backup_cases.manifest_text()
    (тот же обход, что и make_snapshot()) должен его перечислить."""
    bad = []
    with sandbox() as cases_dir:
        case_dir = cases_dir / "probe_backup"
        case_dir.mkdir()
        (case_dir / "outcome.json").write_text('{"verdict": "confirmed"}', encoding="utf-8")
        manifest = backup_cases.manifest_text(cases_dir)
        if "probe_backup/outcome.json" not in manifest:
            bad.append("A3: outcome.json не попал в манифест бэкапа")
    return bad


async def check_outcome_schema_rejects_corruption() -> list[str]:
    """A3 (намеренная порча, по образцу template/CHECK_executor.py):
    корректный outcome.json проходит схему, лишний ключ и отсутствие
    обязательного поля – нет. Доказывает, что схема не тихая пустышка."""
    bad = []
    valid = {
        "verdict": "confirmed", "actual_diagnosis": None, "verification_method": None,
        "comment": None, "responder_user_id": 1, "responded_at": "2026-01-01T00:00:00",
        "leading_version": None, "leading_version_probability": None,
    }
    try:
        Outcome.model_validate(valid)
    except Exception as e:
        bad.append(f"A3: корректный outcome.json не проходит схему: {e}")

    try:
        Outcome.model_validate(dict(valid, farm_name="ООО Заря"))
        bad.append("A3: схема пропустила лишний ключ в outcome.json")
    except Exception:
        pass

    missing = dict(valid)
    del missing["responder_user_id"]
    try:
        Outcome.model_validate(missing)
        bad.append("A3: схема пропустила outcome.json без responder_user_id")
    except Exception:
        pass
    return bad


async def check_health_endpoint_no_case_data() -> list[str]:
    """B2 (TASK_outcome_and_health.md): /health отвечает 200, версией,
    ровно этими двумя ключами – ничего о кейсах и клиентах, эндпоинт
    доступен снаружи."""
    from fastapi.testclient import TestClient

    bad = []
    client = TestClient(bot.app)
    r = client.get("/health")
    if r.status_code != 200:
        bad.append(f"B2: /health вернул {r.status_code}, ожидался 200")
        return bad
    data = r.json()
    if data.get("status") != "ok" or "version" not in data:
        bad.append(f"B2: /health вернул неожиданное тело: {data}")
    if set(data.keys()) - {"status", "version"}:
        bad.append(f"B2: /health отдаёт лишние ключи сверх status/version: {data}")
    return bad


async def check_heartbeat_watchdog_notifies_once_and_recovers() -> list[str]:
    """B3: вотчдог уведомляет один раз, когда отметка устарела (в том
    числе если её вообще ещё не было), не повторяет, пока не устарела
    снова, и снимает состояние, как только отметка обновилась."""
    bad = []
    with sandbox() as cases_dir:
        api = FakeAPI()
        orig_path = intake.HEARTBEAT_PATH
        orig_marker = intake._HEARTBEAT_STALE_MARKER
        hb_path = cases_dir / "heartbeat.txt"
        marker_path = cases_dir / ".heartbeat_stale_notified"
        intake.HEARTBEAT_PATH = hb_path
        intake._HEARTBEAT_STALE_MARKER = marker_path
        try:
            await intake._heartbeat_watchdog_once(api, _log)
            if not api.sent:
                bad.append("B3: отсутствие heartbeat.txt не считается зависанием")
            if not marker_path.is_file():
                bad.append("B3: маркер не поставлен при отсутствии отметки")

            sent_before = len(api.sent)
            await intake._heartbeat_watchdog_once(api, _log)
            if len(api.sent) != sent_before:
                bad.append("B3: уведомление о зависании отправлено повторно (маркер не сдержал)")

            hb_path.write_text("x", encoding="utf-8")
            await intake._heartbeat_watchdog_once(api, _log)
            if marker_path.is_file():
                bad.append("B3: маркер не снят после восстановления отметки")
            if len(api.sent) != sent_before:
                bad.append("B3: восстановление отметки почему-то прислало уведомление")

            old_time = time.time() - (intake.HEARTBEAT_STALE_HOURS + 1) * 3600
            os.utime(hb_path, (old_time, old_time))
            await intake._heartbeat_watchdog_once(api, _log)
            if len(api.sent) != sent_before + 1:
                bad.append("B3: повторное зависание после восстановления не дало нового уведомления")
        finally:
            intake.HEARTBEAT_PATH = orig_path
            intake._HEARTBEAT_STALE_MARKER = orig_marker
    return bad


async def check_notify_failure_script() -> list[str]:
    """B1: notify_failure.notify() шлёт при аварии, подавляет дубли в окне
    дедупликации (длящийся рестарт-луп не должен засыпать владельца), и
    аккуратно отказывается без OWNER_USER_ID (не бросает исключение)."""
    bad = []
    import notify_failure

    class _FakeMaxAPI:
        instances = []

        def __init__(self, token):
            self.token = token
            self.sent = []
            _FakeMaxAPI.instances.append(self)

        async def send_text(self, user_id, text, buttons=None):
            self.sent.append((user_id, text))

        async def aclose(self):
            pass

    with tempfile.TemporaryDirectory() as tmp:
        marker = Path(tmp) / ".failure_notify_last"
        orig_marker = notify_failure.MARKER_PATH
        orig_api_cls = intake.MaxAPI
        notify_failure.MARKER_PATH = marker
        intake.MaxAPI = _FakeMaxAPI
        try:
            rc = await notify_failure.notify("agropipe-bot.service")
            if rc != 0 or not _FakeMaxAPI.instances or not _FakeMaxAPI.instances[-1].sent:
                bad.append("B1: notify() не отправил уведомление при первом вызове")
            if not marker.is_file():
                bad.append("B1: notify() не поставил маркер дедупликации")

            sent_before = len(_FakeMaxAPI.instances)
            rc2 = await notify_failure.notify("agropipe-bot.service")
            if rc2 != 0:
                bad.append(f"B1: notify() вернул код {rc2} при подавленном повторе")
            if len(_FakeMaxAPI.instances) != sent_before:
                bad.append("B1: notify() полез в API внутри окна дедупликации — должен был выйти раньше")

            marker.unlink()
            orig_owner = intake.OWNER_USER_ID
            intake.OWNER_USER_ID = None
            try:
                rc3 = await notify_failure.notify("agropipe-bot.service")
                if rc3 == 0:
                    bad.append("B1: notify() без OWNER_USER_ID не должен отчитываться об успехе")
            finally:
                intake.OWNER_USER_ID = orig_owner
        finally:
            notify_failure.MARKER_PATH = orig_marker
            intake.MaxAPI = orig_api_cls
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

    # Предохранитель не должен пережить sandbox(). Проверяем восстановленные
    # операции на отдельной временной папке, а не записью с последующим
    # удалением в настоящем cases/: даже краткая пробная запись меняет metadata
    # production-каталога и нарушает hermetic regression gate.
    with tempfile.TemporaryDirectory() as tmp:
        disposable_probe = Path(tmp) / "sandbox_guard_probe_outside.tmp"
        try:
            disposable_probe.write_text("ok", encoding="utf-8")
            disposable_probe.unlink()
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
    bad += await check_outcome_button_sent_after_delivery()
    bad += await check_outcome_only_sender_can_respond()
    bad += await check_outcome_four_verdicts_produce_valid_json()
    bad += await check_outcome_steps_can_be_skipped()
    bad += await check_outcome_repeat_offers_replace_not_second_file()
    bad += await check_outcome_leading_version_snapshot_at_answer_time()
    bad += await check_outcome_reminder_sent_once_and_respects_outcome()
    bad += await check_outcome_reminder_respects_business_hours()
    bad += await check_outcome_json_included_in_backup_manifest()
    bad += await check_outcome_schema_rejects_corruption()
    bad += await check_health_endpoint_no_case_data()
    bad += await check_heartbeat_watchdog_notifies_once_and_recovers()
    bad += await check_notify_failure_script()
    bad += await check_sandbox_guard_blocks_escape()
    return bad


if __name__ == "__main__":
    all_bad = asyncio.run(_run())
    if all_bad:
        print("\n".join("FAIL  " + b for b in all_bad))
        sys.exit(1)
    print("OK")
