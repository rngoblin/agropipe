#!/usr/bin/env python3
"""Снапшот cases/ на одно или несколько назначений вне рабочей копии.

    .venv/bin/python backup_cases.py [--dest DIR] [--config FILE]

cases/ нарочно вне git (CLAUDE.md – персональные данные и фото чужих полей
не должны попадать в историю коммитов), а значит у неё вообще нет бэкапа
кроме этого. Найдено больно (TASK_polish_queue.md, находка вне очереди,
04.09.2026): адверсарная проверка предохранителя тестовой изоляции на
секунду отключила защиту и удалила cases/nut_saratov насовсем – уцелел
только потому, что этот конкретный демо-кейс случайно дублировался как
фикстура рендера в другом месте репозитория. У боевого кейса клиента
такого дубля не будет.

Запускать по расписанию (cron на сервере, launchd на маке – раз в час) и
сразу после каждого SENT – intake.py._deliver_once вызывает run_once() в
фоновом потоке, заявка, дошедшая до клиента, должна пережить что угодно.

Назначения (TASK_mac_backup.md): список берётся из backup_config.yaml
рядом со скриптом, не из кода. Файла нет – ровно одно назначение,
DEFAULT_DEST, как было до этой задачи (сервер сегодня и дальше работает
без правок). Файл есть – столько назначений, сколько в нём перечислено;
на маке их два, локальная папка и сервер по rsync/ssh. Снапшот (архив +
манифест) снимается один раз за прогон и расходится по назначениям –
не по разу на каждое: иначе два независимых tar разошлись бы по
содержимому, если cases/ поменялась между ними.

Для rsync-назначения ротация идёт не на самом сервере (это означало бы
удалённый запуск Python или ssh-разбор списка файлов), а на локальном
зеркале того же назначения (~/.agropipe_backup_mirror/<name>/): туда
складывается снапшот, там же применяется та же rotate(), что и для
локальной папки, а затем `rsync --delete` приводит удалённую папку ровно
к виду зеркала. Ротация от этого не становится общей между назначениями –
у каждого своя папка (обычная локальная или зеркало), они не знают друг
о друге.

Хранение: все снапшоты младше 24 часов – всегда; старше суток и младше
двух недель – один снапшот на календарный день (самый ранний в пределах
дня); старше двух недель – удаляется. Ротация запускается при каждом
вызове, отдельного задания под неё не нужно.

Рядом с каждым архивом – .manifest.sha256 (sha256 каждого файла на момент
снятия снапшота): verify_backup.py сверяет распакованный архив именно с
этим манифестом, не с текущим cases/ (который к моменту проверки мог уже
измениться) – так проверка восстановления не зависит от того, когда её
запустили относительно самого бэкапа. Рядом же – .excluded.txt: список
шаблонов исключения, действовавших на момент снапшота, чтобы при
восстановлении не было сюрприза от того, чего в архиве нет.

Уведомление владельцу при полном отказе (оба назначения недоступны за один
прогон) или при деградации (назначение не проходит дольше суток) – тем же
MAX API, что и доставка документа, но без intake.MaxAPI: там CA_BUNDLE
прибит к серверному /etc/ssl/certs/ca-certificates.crt. TLS до
platform-api2.max.ru поднимается только с корневым сертификатом Минцифры
("Russian Trusted Root CA") в доверенных – на сервере он в системном
хранилище, на маке его нет нигде (ни в System Keychain, ни в certifi).
Заводить его в System Keychain ради одного скрипта избыточно – вместо
этого рядом со скриптом лежит max_ca_bundle.pem (certifi + Russian Trusted
Root CA + Russian Trusted Sub CA, взятые с сервера – он их уже проверяет
на практике; в .gitignore, как .env, готовится один раз на машину):

    ssh agropipe "cat /etc/ssl/certs/ca-certificates.crt" > /tmp/server_ca_bundle.crt
    .venv/bin/python -c "
import certifi, re, subprocess
certs = re.findall(r'-----BEGIN CERTIFICATE-----.*?-----END CERTIFICATE-----',
                    open('/tmp/server_ca_bundle.crt').read(), re.S)
keep = [c for c in certs if 'russian' in subprocess.run(
    ['openssl','x509','-noout','-subject'], input=c, capture_output=True, text=True
).stdout.lower()]
open('max_ca_bundle.pem', 'w').write(open(certifi.where()).read() + '\n'.join(keep))
"

Дублирующий канал не заводится – только другой транспорт того же вызова.
"""
import argparse
import fnmatch
import hashlib
import os
import shutil
import subprocess
import sys
import tarfile
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path

import yaml

from case_state import MUTATION_FILENAME
from state_atomicity import (
    atomic_publish_generated,
    atomic_unlink,
    atomic_write_text,
    case_tree_lock,
    is_atomic_temporary,
)

HERE = Path(__file__).resolve().parent
CASES_DIR = HERE / "cases"
DEFAULT_DEST = Path.home() / "backups" / "agropipe_cases"
CONFIG_PATH = HERE / "backup_config.yaml"
MIRROR_ROOT = Path.home() / ".agropipe_backup_mirror"
NOTIFY_CA_BUNDLE = HERE / "max_ca_bundle.pem"

HOURLY_WINDOW_HOURS = 24
DAILY_RETENTION_DAYS = 14
STALE_AFTER_HOURS = 24
RSYNC_TIMEOUT_SECONDS = 300

_TS_FORMAT = "%Y-%m-%d_%H%M%S"


def _cases_dir() -> Path:
    """Use the same canonical case tree as intake, never a release-local fallback."""
    configured = os.environ.get("AGROPIPE_CASES_DIR")
    path = Path(configured) if configured is not None else CASES_DIR
    if not path.is_absolute():
        raise ValueError("AGROPIPE_CASES_DIR must be absolute")
    if not path.is_dir():
        raise FileNotFoundError(f"нет {path}, снимать нечего")
    if path.resolve(strict=True) != path:
        raise ValueError("AGROPIPE_CASES_DIR must be canonical, without symlinks")
    if configured is not None and (
        path.stat().st_uid != os.geteuid() or path.stat().st_mode & 0o077
    ):
        raise PermissionError("AGROPIPE_CASES_DIR must be owned by the service user and private")
    if not os.access(path, os.R_OK | os.X_OK):
        raise PermissionError(f"нет доступа к {path}")
    if not os.access(path.parent, os.W_OK | os.X_OK):
        raise PermissionError(f"нет доступа к каталогу маркеров {path.parent}")
    return path


def _log(kind: str, **fields) -> None:
    stamp = datetime.now().isoformat(timespec="seconds")
    extra = " ".join(f"{k}={v}" for k, v in fields.items())
    print(f"{stamp} {kind} {extra}".rstrip())


# ---------- назначения ----------

@dataclass
class Destination:
    name: str
    kind: str          # "local" | "rsync"
    path: Path          # локальный путь, либо путь на удалённой машине
    ssh_host: str | None = None   # алиас из ~/.ssh/config, только для rsync

    def mirror_dir(self) -> Path:
        """Только для rsync: локальная папка-зеркало, на которой реально
        живут снапшот, манифест и ротация этого назначения."""
        return MIRROR_ROOT / self.name


def load_destinations(config_path: Path = CONFIG_PATH) -> tuple[list[Destination], list[str]]:
    """Возвращает (назначения, шаблоны исключения). Файла нет – одно
    назначение, DEFAULT_DEST, без исключений: поведение до этой задачи,
    сервер работает без изменений."""
    if not config_path.is_file():
        return [Destination(name="default", kind="local", path=DEFAULT_DEST)], []

    raw = yaml.safe_load(config_path.read_text(encoding="utf-8")) or {}
    exclude = list(raw.get("exclude") or [])
    destinations = []
    for entry in raw.get("destinations") or []:
        name = entry["name"]
        kind = entry["kind"]
        if kind == "local":
            destinations.append(Destination(name=name, kind="local",
                                              path=Path(entry["path"]).expanduser()))
        elif kind == "rsync":
            destinations.append(Destination(name=name, kind="rsync",
                                              path=Path(entry["path"]),
                                              ssh_host=entry["ssh_host"]))
        else:
            raise ValueError(f"backup_config.yaml: неизвестный kind={kind!r} у назначения {name!r}")
    if not destinations:
        raise ValueError("backup_config.yaml: список destinations пуст")
    return destinations, exclude


# ---------- снапшот и манифест (общая логика для всех назначений) ----------

def _excluded(rel_parts: tuple[str, ...], patterns: list[str]) -> bool:
    return any(fnmatch.fnmatch(part, pat) for part in rel_parts for pat in patterns)


def _automatically_excluded(rel_parts: tuple[str, ...], incomplete_cases: set[str]) -> bool:
    if not rel_parts:
        return False
    if rel_parts[0] in incomplete_cases or rel_parts[0].endswith(".casebuild"):
        return True
    return any(is_atomic_temporary(Path(part)) for part in rel_parts)


def _tar_filter(patterns: list[str], incomplete_cases: set[str]):
    def _filt(ti: tarfile.TarInfo) -> tarfile.TarInfo | None:
        # ti.name начинается с "cases/..." (arcname="cases")
        parts = Path(ti.name).parts[1:]
        if parts and (
            _excluded(parts, patterns) or _automatically_excluded(parts, incomplete_cases)
        ):
            return None
        return ti
    return _filt


def manifest_text(
    cases_dir: Path,
    exclude: list[str] | None = None,
    incomplete_cases: set[str] | None = None,
) -> str:
    """sha256 каждого файла, путь – относительно родителя cases_dir (не
    самого cases_dir), чтобы формат совпадал что для оригинала (HERE/cases),
    что для распакованного архива (tmp/cases) – сравнение текстом, без
    знания об абсолютных путях по обе стороны."""
    exclude = exclude or []
    incomplete_cases = incomplete_cases or set()
    lines = []
    for p in sorted(cases_dir.rglob("*")):
        if not p.is_file():
            continue
        rel = p.relative_to(cases_dir)
        if _excluded(rel.parts, exclude) or _automatically_excluded(
            rel.parts, incomplete_cases
        ):
            continue
        digest = hashlib.sha256(p.read_bytes()).hexdigest()
        lines.append(f"{digest}  {p.relative_to(cases_dir.parent).as_posix()}")
    return "\n".join(lines) + ("\n" if lines else "")


def _manifest_path(archive: Path) -> Path:
    return archive.with_name(archive.name.removesuffix(".tar.gz") + ".manifest.sha256")


def _excluded_sidecar_path(archive: Path) -> Path:
    return archive.with_name(archive.name.removesuffix(".tar.gz") + ".excluded.txt")


def make_snapshot(dest: Path, exclude: list[str] | None = None,
                   now: datetime | None = None) -> Path:
    """Пишет архив + манифест + список исключений в dest. dest здесь – рабочая
    папка снапшота: для назначения kind=local это сама папка назначения,
    для kind=rsync – локальное зеркало этого назначения (см. push_rsync)."""
    exclude = exclude or []
    now = now or datetime.now()
    cases_dir = _cases_dir()
    try:
        dest.resolve().relative_to(cases_dir)
    except ValueError:
        pass
    else:
        raise ValueError("назначение бэкапа должно быть вне cases/")
    dest.mkdir(parents=True, exist_ok=True)
    stamp = now.strftime(_TS_FORMAT)
    archive = dest / f"cases_{stamp}.tar.gz"
    with case_tree_lock(cases_dir):
        incomplete_cases = {
            marker.parent.relative_to(cases_dir).parts[0]
            for marker in cases_dir.rglob(MUTATION_FILENAME)
            if marker.parent != cases_dir
        }

        def write_archive(temporary: Path) -> None:
            with tarfile.open(temporary, "w:gz") as tar:
                tar.add(
                    cases_dir,
                    arcname="cases",
                    filter=_tar_filter(exclude, incomplete_cases),
                )

        def validate_archive(candidate: Path) -> None:
            with tarfile.open(candidate, "r:gz") as tar:
                for member in tar:
                    if not member.name.startswith("cases"):
                        raise ValueError(f"неожиданный путь в архиве: {member.name}")

        atomic_publish_generated(
            archive,
            write_archive,
            validator=validate_archive,
            expected_sha256=None,
        )
        atomic_write_text(
            _manifest_path(archive),
            manifest_text(cases_dir, exclude, incomplete_cases),
            expected_sha256=None,
        )
        atomic_write_text(
            _excluded_sidecar_path(archive),
            "\n".join(exclude) + ("\n" if exclude else ""),
            expected_sha256=None,
        )
    return archive


def _archive_time(archive: Path) -> datetime | None:
    ts_str = archive.name.removeprefix("cases_").removesuffix(".tar.gz")
    try:
        return datetime.strptime(ts_str, _TS_FORMAT)
    except ValueError:
        return None


def _delete_snapshot(archive: Path) -> None:
    atomic_unlink(archive)
    atomic_unlink(_manifest_path(archive))
    atomic_unlink(_excluded_sidecar_path(archive))


def rotate(dest: Path, now: datetime | None = None) -> None:
    now = now or datetime.now()
    entries: list[tuple[datetime, Path]] = []
    for archive in dest.glob("cases_*.tar.gz"):
        ts = _archive_time(archive)
        if ts is not None:
            entries.append((ts, archive))
    entries.sort()

    kept_daily: dict[str, tuple[datetime, Path]] = {}
    for ts, archive in entries:
        age = now - ts
        if age <= timedelta(hours=HOURLY_WINDOW_HOURS):
            continue  # моложе суток – хранится всегда
        if age > timedelta(days=DAILY_RETENTION_DAYS):
            _delete_snapshot(archive)
            continue
        day_key = ts.strftime("%Y-%m-%d")
        prev = kept_daily.get(day_key)
        if prev is None or ts < prev[0]:
            if prev is not None:
                _delete_snapshot(prev[1])
            kept_daily[day_key] = (ts, archive)
        else:
            _delete_snapshot(archive)


# ---------- доставка снапшота в назначение ----------

def push_local(archive: Path, dest: Destination) -> None:
    dest.path.mkdir(parents=True, exist_ok=True)
    for f in (archive, _manifest_path(archive), _excluded_sidecar_path(archive)):
        atomic_publish_generated(
            dest.path / f.name,
            lambda temporary, source=f: shutil.copy2(source, temporary),
            expected_sha256=None,
        )
    rotate(dest.path)


def push_rsync(archive: Path, dest: Destination) -> None:
    mirror = dest.mirror_dir()
    mirror.mkdir(parents=True, exist_ok=True)
    for f in (archive, _manifest_path(archive), _excluded_sidecar_path(archive)):
        atomic_publish_generated(
            mirror / f.name,
            lambda temporary, source=f: shutil.copy2(source, temporary),
            expected_sha256=None,
        )
    rotate(mirror)
    subprocess.run(["ssh", dest.ssh_host, f"mkdir -p {dest.path}"],
                    check=True, timeout=30, capture_output=True, text=True)
    # -c: сверка по содержимому, не по mtime/размеру – архивы маленькие,
    # а именно эта проверка и даёт право сказать "манифест сошёлся" по
    # ту сторону сети без отдельного скачивания обратно.
    subprocess.run(
        ["rsync", "-az", "-c", "--delete", f"{mirror}/", f"{dest.ssh_host}:{dest.path}/"],
        check=True, timeout=RSYNC_TIMEOUT_SECONDS, capture_output=True, text=True)


def verify_dir(cases_extract_root: Path) -> bool:
    """Локальная обёртка над verify_backup, без циклического импорта на
    уровне модуля (verify_backup импортирует manifest_text отсюда же)."""
    import verify_backup
    return verify_backup.verify(cases_extract_root)


# ---------- состояние: последний успех и уже отправленные уведомления ----------
# Тот же приём, что .disk_low_notified в intake.py: файл-маркер рядом с
# каноническим cases/, наличие/отсутствие – и есть дедупликация.

def _last_success_marker(name: str) -> Path:
    return _cases_dir().parent / f".backup_state_last_success_{name}"


def _stale_notified_marker(name: str) -> Path:
    return _cases_dir().parent / f".backup_state_stale_notified_{name}"


def _alldown_notified_marker() -> Path:
    return _cases_dir().parent / ".backup_state_alldown_notified"


def _notify_owner(text: str) -> None:
    """Лучшее усилие: не удалось – в лог, вызывающий код не падает.
    Тот же MAX API, что и intake.MaxAPI.send_text (тот же эндпоинт, тот же
    заголовок, тот же payload), но собственным httpx-вызовом – см. docstring
    модуля про max_ca_bundle.pem."""
    try:
        from dotenv import load_dotenv
        load_dotenv(HERE / ".env")
        token = os.environ.get("MAX_BOT_TOKEN")
        owner_id = os.environ.get("OWNER_USER_ID")
        if not token or not owner_id:
            _log("notify_owner_disabled", reason="MAX_BOT_TOKEN/OWNER_USER_ID не заданы в .env")
            return
        if not NOTIFY_CA_BUNDLE.is_file():
            _log("notify_owner_disabled",
                 reason=f"нет {NOTIFY_CA_BUNDLE.name} – TLS до MAX не поднимется, см. docstring")
            return
        import httpx
        r = httpx.post(
            "https://platform-api2.max.ru/messages",
            params={"user_id": int(owner_id)},
            headers={"Authorization": token},
            json={"text": text},
            timeout=10,
            verify=str(NOTIFY_CA_BUNDLE),
        )
        r.raise_for_status()
        _log("notify_owner_sent", text=text)
    except Exception as e:
        _log("notify_owner_error", error=repr(e))


# ---------- прогон ----------

def run_once(destinations: list[Destination] | None = None,
             exclude: list[str] | None = None,
             now: datetime | None = None) -> tuple[int, dict[str, bool]]:
    """Возвращает (код возврата, {имя назначения: успех}). Код 0 – все
    назначения приняли снапшот и манифест на каждом сошёлся; 1 – хотя бы
    одно назначение отказало, даже если остальные сработали (TASK_mac_backup.md,
    п.3: "код возврата отличен от нуля" именно для этого случая, не только
    для полного отказа). Полный отказ (ни одно назначение не сработало) –
    отдельная, более громкая строка в логе и уведомление владельцу."""
    _cases_dir()  # Fail before touching staging or destinations.
    if destinations is None:
        destinations, exclude = load_destinations()
    exclude = exclude or []
    now = now or datetime.now()

    staging = MIRROR_ROOT / "_staging"
    if staging.is_dir():
        shutil.rmtree(staging)
    archive = make_snapshot(staging, exclude, now)

    ok: dict[str, bool] = {}
    for dest in destinations:
        try:
            if dest.kind == "local":
                push_local(archive, dest)
                verified = verify_dir(dest.path)
                staging_dir = dest.path
            else:
                push_rsync(archive, dest)
                verified = verify_dir(dest.mirror_dir())
                staging_dir = dest.mirror_dir()
            if not verified:
                raise RuntimeError(f"манифест не сошёлся после записи в {staging_dir}")
            ok[dest.name] = True
            atomic_write_text(_last_success_marker(dest.name), now.isoformat())
            atomic_unlink(_stale_notified_marker(dest.name))
            _log("backup_ok", destination=dest.name)
        except Exception as e:
            ok[dest.name] = False
            _log("backup_failed", destination=dest.name, error=repr(e))

    shutil.rmtree(staging, ignore_errors=True)

    for dest in destinations:
        if ok.get(dest.name):
            continue
        marker = _last_success_marker(dest.name)
        last = None
        if marker.is_file():
            try:
                last = datetime.fromisoformat(marker.read_text(encoding="utf-8"))
            except ValueError:
                last = None
        stale = last is None or (now - last) > timedelta(hours=STALE_AFTER_HOURS)
        if stale:
            since = last.isoformat() if last else "ни разу не проходила"
            _log("backup_stale", destination=dest.name, last_success=since)
            notified = _stale_notified_marker(dest.name)
            if not notified.is_file():
                atomic_write_text(notified, now.isoformat(), expected_sha256=None)
                _notify_owner(
                    f"Бэкап cases/: назначение «{dest.name}» не проходит дольше "
                    f"{STALE_AFTER_HOURS} ч. (последний успех: {since}).")

    alldown_marker = _alldown_notified_marker()
    if not any(ok.values()):
        _log("backup_all_destinations_failed")
        if not alldown_marker.is_file():
            atomic_write_text(alldown_marker, now.isoformat(), expected_sha256=None)
            _notify_owner("Бэкап cases/: ни одно назначение не сработало в этом прогоне.")
    else:
        atomic_unlink(alldown_marker)

    return (0 if all(ok.values()) else 1), ok


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--dest", type=Path,
                         help="снять только в эту локальную папку, игнорируя backup_config.yaml")
    parser.add_argument("--config", type=Path, default=CONFIG_PATH)
    args = parser.parse_args()

    try:
        if args.dest:
            dests, excl = [Destination(name="manual", kind="local", path=args.dest)], []
        else:
            dests, excl = load_destinations(args.config)

        code, ok = run_once(dests, excl)
        for d in dests:
            print(f"назначение {d.name}: {'OK' if ok.get(d.name) else 'ОТКАЗ, см. лог выше'}")
    except Exception as exc:
        print(f"backup failed: {exc}", file=sys.stderr)
        code = 1
    sys.exit(code)
