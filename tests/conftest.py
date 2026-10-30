from __future__ import annotations

import hashlib
import json
import os
import shutil
import subprocess
import tempfile
from pathlib import Path

import pytest
from PIL import Image


REPO_ROOT = Path(__file__).resolve().parent.parent
REAL_CASES = REPO_ROOT / "cases"
PROTECTED_PATHS = (
    REPO_ROOT / ".env",
    REPO_ROOT / "backup_config.yaml",
    REPO_ROOT / "heartbeat.txt",
    REPO_ROOT / ".heartbeat_stale_notified",
    REPO_ROOT / ".failure_notify_last",
    REPO_ROOT / ".disk_low_notified",
    REPO_ROOT / "max_ca_bundle.pem",
    REPO_ROOT / "geo_cache.json",
    REPO_ROOT / "webhook.log",
    REPO_ROOT / "dashboard" / ".cache",
    # Состояние прода: журнал аудита дашборда, очередь ingress, копии манифестов
    # сборки, блокировки. 2026-09-15 тесты дописывали сюда журнал аудита, и
    # снимок этого не видел – .state не был в списке.
    REPO_ROOT / ".state",
)

# Пути dashboard.config, которые код пишет. Вычисляются при импорте от
# REPO_ROOT и переменных окружения; в процессе pytest окружение не задано, и
# без подмены тест, дошедший до AuditLog/IngressStore/миниатюр, пишет в
# настоящий .state и корень репозитория.
DASHBOARD_WRITABLE_PATHS = {
    "STATE_DIR": "state",
    "INGRESS_DB_PATH": "state/webhook_ingress.sqlite3",
    "AUDIT_LOG_PATH": "state/dashboard_audit.jsonl",
    "OFFHOST_BACKUP_STATUS_PATH": "state/offhost_backup_status.json",
    "THUMB_CACHE_DIR": "thumbs",
    "WEBHOOK_LOG_PATH": "webhook.log",
    "HEARTBEAT_PATH": "heartbeat.txt",
}


def _digest_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _snapshot_path(path: Path) -> dict:
    if not path.exists() and not path.is_symlink():
        return {"exists": False}

    entries = []
    candidates = [path]
    if path.is_dir() and not path.is_symlink():
        candidates.extend(sorted(path.rglob("*")))
    for item in candidates:
        stat = item.lstat()
        rel = "." if item == path else item.relative_to(path).as_posix()
        row = {
            "path": rel,
            "mode": stat.st_mode,
            "size": stat.st_size,
            "mtime_ns": stat.st_mtime_ns,
        }
        if item.is_symlink():
            row["kind"] = "symlink"
            row["target"] = os.readlink(item)
        elif item.is_file():
            row["kind"] = "file"
            row["sha256"] = _digest_file(item)
        elif item.is_dir():
            row["kind"] = "dir"
        else:
            row["kind"] = "other"
        entries.append(row)

    payload = json.dumps(entries, ensure_ascii=False, sort_keys=True).encode("utf-8")
    return {
        "exists": True,
        "entries": len(entries),
        "sha256": hashlib.sha256(payload).hexdigest(),
    }


def _git_status() -> str:
    result = subprocess.run(
        ["git", "status", "--porcelain=v1", "--untracked-files=all"],
        cwd=REPO_ROOT,
        capture_output=True,
        text=True,
        check=True,
    )
    return result.stdout


def _git_workspace_snapshot() -> dict:
    result = subprocess.run(
        ["git", "ls-files", "--cached", "--others", "--exclude-standard", "-z"],
        cwd=REPO_ROOT,
        capture_output=True,
        check=True,
    )
    rows = []
    for raw_name in sorted(name for name in result.stdout.split(b"\0") if name):
        name = raw_name.decode("utf-8", errors="surrogateescape")
        path = REPO_ROOT / name
        stat = path.lstat()
        row = {
            "path": name,
            "mode": stat.st_mode,
            "size": stat.st_size,
            "mtime_ns": stat.st_mtime_ns,
        }
        if path.is_symlink():
            row["kind"] = "symlink"
            row["target"] = os.readlink(path)
        elif path.is_file():
            row["kind"] = "file"
            row["sha256"] = _digest_file(path)
        else:
            row["kind"] = "other"
        rows.append(row)
    payload = json.dumps(rows, ensure_ascii=False, sort_keys=True).encode(
        "utf-8", errors="surrogateescape")
    return {
        "entries": len(rows),
        "sha256": hashlib.sha256(payload).hexdigest(),
    }


def _snapshot_glob(pattern: str) -> dict:
    paths = sorted(REPO_ROOT.glob(pattern))
    rows = [
        {
            "path": path.relative_to(REPO_ROOT).as_posix(),
            "snapshot": _snapshot_path(path),
        }
        for path in paths
    ]
    payload = json.dumps(rows, ensure_ascii=False, sort_keys=True).encode("utf-8")
    return {
        "entries": len(rows),
        "sha256": hashlib.sha256(payload).hexdigest(),
    }


def _safety_snapshot() -> dict:
    return {
        "git_status": _git_status(),
        "git_workspace": _git_workspace_snapshot(),
        "real_cases": _snapshot_path(REAL_CASES),
        "protected_paths": {
            path.relative_to(REPO_ROOT).as_posix(): _snapshot_path(path)
            for path in PROTECTED_PATHS
        },
        "protected_patterns": {
            ".backup_state_*": _snapshot_glob(".backup_state_*"),
        },
    }


@pytest.fixture(autouse=True)
def sandboxed_dashboard_paths(tmp_path, monkeypatch):
    """Каждый тест видит пишущие пути dashboard.config внутри своего tmp_path.
    Каталоги не создаются; тест, которому нужны свои пути, подменяет их поверх
    (как dashboard_env в test_dashboard_control_plane.py)."""
    import dashboard.config as dashboard_config

    root = tmp_path / "_sandboxed_dashboard"
    for name, relative in DASHBOARD_WRITABLE_PATHS.items():
        monkeypatch.setattr(dashboard_config, name, root / relative)


def _server_b_parent_rule_passes(directory: Path) -> bool:
    """То же правило, что b_service применяет к каталогу с ключами: вся цепочка
    предков принадлежит root или текущему пользователю и не открыта на запись
    группе и остальным. Правило не копируется – вызывается сама служба."""
    from server_boundary import b_service

    try:
        b_service._validate_parent(directory / ".runtime-root-probe", "test runtime root")
    except RuntimeError:
        return False
    return True


def _private_dir(path: Path) -> Path:
    path.mkdir(parents=True, exist_ok=True, mode=0o700)
    path.chmod(0o700)  # явно: umask раннера не должен решать права
    return path


@pytest.fixture(scope="session")
def service_runtime_factory(tmp_path_factory):
    """Каталоги, которые тесты подсовывают Server B (ключи, TLS, база, temp).

    b_service требует безопасную цепочку предков до корня файловой системы. На
    раннере GitHub tmp_path лежит под /tmp с правами 1777 – эту цепочку служба
    правильно отвергает (2026-09-15, 9 падений гейта). Ослаблять проверку нельзя,
    поэтому корень выбирается: tmp_path, если его цепочка проходит правило
    службы, иначе RUNNER_TEMP, XDG_RUNTIME_DIR или ~/.cache. Все создаваемые
    уровни – 0700. Каталог сессии удаляется в конце."""
    created: list[Path] = []
    fallback_session: list[Path] = []

    def make(name: str) -> Path:
        candidate = tmp_path_factory.mktemp(name)
        candidate.chmod(0o700)
        if _server_b_parent_rule_passes(candidate):
            return candidate
        if not fallback_session:
            bases = [
                os.environ.get("RUNNER_TEMP"),
                os.environ.get("XDG_RUNTIME_DIR"),
                str(Path.home() / ".cache"),
            ]
            for base in (Path(item) for item in bases if item):
                if base.is_dir() or base == Path.home() / ".cache":
                    base.mkdir(parents=True, exist_ok=True, mode=0o700)
                    if _server_b_parent_rule_passes(base):
                        session_root = Path(tempfile.mkdtemp(prefix="agropipe-server-b-tests-", dir=base))
                        fallback_session.append(_private_dir(session_root))
                        break
            else:
                pytest.fail(
                    "нет каталога, проходящего правило путей Server B: tmp_path, "
                    "RUNNER_TEMP, XDG_RUNTIME_DIR и ~/.cache открыты на запись "
                    "группе/остальным или принадлежат чужому владельцу"
                )
        directory = _private_dir(fallback_session[0] / f"{name}-{len(created)}")
        created.append(directory)
        return directory

    yield make
    for session_root in fallback_session:
        shutil.rmtree(session_root, ignore_errors=True)


@pytest.fixture
def service_runtime_root(service_runtime_factory):
    return service_runtime_factory("server-b-runtime")


@pytest.fixture(scope="session", autouse=True)
def regression_safety_guard():
    before = _safety_snapshot()
    yield
    after = _safety_snapshot()

    checks = {
        "git_tree_unchanged": (
            before["git_status"] == after["git_status"]
            and before["git_workspace"] == after["git_workspace"]
        ),
        "real_cases_unchanged": before["real_cases"] == after["real_cases"],
        "production_state_unchanged": (
            before["protected_paths"] == after["protected_paths"]
            and before["protected_patterns"] == after["protected_patterns"]
        ),
    }
    report = {"checks": checks, "before": before, "after": after}
    report_path = REPO_ROOT / "build" / "test-results" / "safety.json"
    report_path.parent.mkdir(parents=True, exist_ok=True)
    report_path.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")

    print(f"\nSAFETY report: {report_path}")
    for name, passed in checks.items():
        print(f"SAFETY {'PASS' if passed else 'FAIL'}: {name}")

    failed = [name for name, passed in checks.items() if not passed]
    if failed:
        pytest.fail("regression gate changed protected state: " + ", ".join(failed))


@pytest.fixture(scope="session")
def sandbox_root(tmp_path_factory: pytest.TempPathFactory) -> Path:
    return tmp_path_factory.mktemp("agropipe-regression")


@pytest.fixture(scope="session")
def hermetic_env(sandbox_root: Path) -> dict[str, str]:
    state_root = sandbox_root / "state"
    state_root.mkdir(parents=True, exist_ok=True)
    env = os.environ.copy()
    env.update({
        "PYTHONDONTWRITEBYTECODE": "1",
        "MAX_BOT_TOKEN": "regression-fake-token",
        "MAX_WEBHOOK_SECRET": "regression-webhook-secret",
        "OWNER_USER_ID": "900000099",
        "AGROPIPE_CASES_DIR": str(state_root / "cases"),
        "AGROPIPE_THUMB_CACHE_DIR": str(state_root / "thumb-cache"),
        "AGROPIPE_HEARTBEAT_PATH": str(state_root / "heartbeat.txt"),
        "AGROPIPE_WEBHOOK_LOG": str(state_root / "webhook.log"),
        "AGROPIPE_INGRESS_DB": str(state_root / "webhook-ingress.sqlite3"),
        "AGROPIPE_STATE_DIR": str(state_root),
        "DASHBOARD_AUDIT_LOG": str(state_root / "dashboard-audit.jsonl"),
        "DASHBOARD_OPERATOR_USERNAME": "test-operator",
        "DASHBOARD_PASSWORD_HASH": "$argon2id$v=19$m=65536,t=3,p=4$VmESAfccAlo4PCrvjbIAhg$dgR0n4uKvv81TNOJo7fzlS9Tk86qRWzh+6i+KNcdUhE",
        "DASHBOARD_COOKIE_SECURE": "0",
    })
    return env


def _copy(src: Path, dst: Path) -> None:
    dst.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(src, dst)


def _synthetic_photo(dst: Path, index: int) -> None:
    dst.parent.mkdir(parents=True, exist_ok=True)
    color = ((index * 53) % 255, (index * 97) % 255, (index * 149) % 255)
    Image.new("RGB", (48, 48), color=color).save(dst, "JPEG")


@pytest.fixture(scope="session")
def outbound_cases_root(sandbox_root: Path) -> Path:
    root = sandbox_root / "outbound" / "cases"
    case = root / "test_01"
    photos = case / "photos"
    photos.mkdir(parents=True)
    _copy(REPO_ROOT / "fixtures/regression/outbound_case/intake.md", case / "intake.md")
    _copy(REPO_ROOT / "fixtures/extraction_kukuruza_zerno.json", case / "extraction.json")
    _copy(REPO_ROOT / "fixtures/cropcalc_kukuruza_zerno.json", case / "cropcalc.json")
    for index, name in enumerate(
            ("paper.jpg", "field.jpg", "row.jpg", "split.jpg", "ruler.jpg", "frame.jpg"),
            start=1):
        _synthetic_photo(photos / name, index)
    return root


def _stage_render_case(root: Path, name: str, fixture_name: str) -> None:
    case_dir = root / name
    photos_dir = case_dir / "photos"
    photos_dir.mkdir(parents=True)
    data = json.loads((REPO_ROOT / "experiments/visual-v2/fixtures" / fixture_name)
                      .read_text(encoding="utf-8"))
    for index, photo in enumerate(data.get("photos", []), start=1):
        dst = photos_dir / f"photo_{index:02d}.jpg"
        _synthetic_photo(dst, index)
        photo["src"] = dst.resolve().as_uri()
    (case_dir / "case.json").write_text(
        json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")


@pytest.fixture(scope="session")
def artifact_cases_root(sandbox_root: Path) -> Path:
    root = sandbox_root / "artifacts" / "cases"
    root.mkdir(parents=True)

    nut = root / "nut_saratov"
    nut.mkdir()
    _copy(REPO_ROOT / "fixtures/reasoning_nut_saratov.json", nut / "reasoning.json")
    _copy(REPO_ROOT / "fixtures/score_nut_saratov.json", nut / "score.json")
    _copy(REPO_ROOT / "fixtures/extraction_nut_saratov.json", nut / "extraction.json")

    _stage_render_case(root, "buguruslan_corn", "buguruslan_corn.json")
    _stage_render_case(root, "kurgan_sunflower", "kurgan_sunflower.json")
    return root


@pytest.fixture
def reasoning_keys(tmp_path, monkeypatch):
    """Synthetic credentials only, outside repository/release/case trees."""
    directory=tmp_path/'credentials';directory.mkdir(mode=0o700)
    path=directory/'reasoning-test1'
    fd=os.open(path,os.O_CREAT|os.O_EXCL|os.O_WRONLY,0o600)
    with os.fdopen(fd,'wb') as f:f.write(os.urandom(32))
    monkeypatch.setenv('CREDENTIALS_DIRECTORY',str(directory))
    monkeypatch.setenv('AGROPIPE_REASONING_KEY_ID','test1')
    from server_boundary.reasoning_crypto import ReasoningKeys
    return ReasoningKeys()
