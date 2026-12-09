"""Транзакция релиза Server B и профили owner-test (TASK_owner_test_path.md, часть 2).

Настоящий deploy/server-b/install_release.sh исполняется во временном корне
(AGROPIPE_B_INSTALL_ROOT) с заглушками systemctl, pip, chown, install и mv в
PATH. Проверяются решения скрипта – какой сокет включён, какие SHA выставлены,
что вернул откат, – а не сам systemd.

Решения владельца от 17.09: включается обратно только тот профиль owner-test,
который был включён до активации; ни одного – ни один; два – отказ без
изменений; ключ требуется только у включённого; список профилей выводится
из юнитов релиза, а не перечнем в скрипте. Переменная корня под root
запрещена, и этот запрет заперт отдельной проверкой.
"""
from __future__ import annotations

import hashlib
import importlib.util
import io
import json
import os
import re
import subprocess
import sys
import tarfile
import tempfile
from pathlib import Path

import pytest


ROOT = Path(__file__).resolve().parents[1]
DEPLOY = ROOT / "deploy/server-b"
SCRIPT = DEPLOY / "install_release.sh"
OLD = "a" * 40
NEW = "b" * 40
PLACEHOLDER = "REPLACE_WITH_FULL_40_CHARACTER_COMMIT_SHA"
MAIN = "agropipe-server-b.service"
# Третий профиль появляется только в архиве теста: транзакция должна
# подхватить его сама, по правилу имён юнитов, без правки скрипта.
PROFILES = ("openai", "anthropic", "spare")
BEGIN_MARK = "ROOT-GUARD BEGIN"
END_MARK = "ROOT-GUARD END"
HANDLER_BEGIN = "ERR-HANDLER BEGIN"
HANDLER_END = "ERR-HANDLER END"
ROLLBACK_INCOMPLETE = 70

_spec = importlib.util.spec_from_file_location("release_tool_for_tests", DEPLOY / "release_tool.py")
assert _spec is not None and _spec.loader is not None
release_tool = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(release_tool)


def test_packaged_protocol_manifest_matches_runtime_validator():
    from server_boundary.release import PROTOCOL_VERSIONS

    assert release_tool.PROTOCOLS == PROTOCOL_VERSIONS
    assert release_tool.PROTOCOLS['pilot_routed_job_schema'] == 'agro.remote_llm.job/v1.3'

def _system_readlink_is_gnu_like() -> bool:
    """readlink -f на несуществующей последней компоненте: GNU coreutils печатает
    путь и выходит с 0, BSD (мак) – ошибка. Проверяется поведение, не uname."""
    with tempfile.TemporaryDirectory() as directory:
        missing = os.path.join(directory, "missing")
        completed = subprocess.run(
            ["readlink", "-f", missing],
            env={"PATH": "/usr/bin:/bin"},
            capture_output=True,
            text=True,
        )
    return completed.returncode == 0 and completed.stdout.strip().endswith("/missing")


# На Linux (CI и сервер) скрипт идёт с настоящим coreutils; модель GNU
# подставляется только там, где системный readlink ведёт себя иначе.
MODEL_GNU_READLINK = not _system_readlink_is_gnu_like()

not_root = pytest.mark.skipif(
    os.geteuid() == 0,
    reason="переменная корня под root запрещена самим скриптом",
)


def _socket(profile: str) -> str:
    return f"agropipe-server-b-{profile}-test.socket"


def _service(profile: str) -> str:
    return f"agropipe-server-b-{profile}-test.service"


def _code(script: str) -> str:
    return "\n".join(
        line for line in script.splitlines() if not line.lstrip().startswith("#")
    )


def _sha256(content: bytes) -> str:
    return "sha256:" + hashlib.sha256(content).hexdigest()


_SYSTEMCTL = r'''#!{python}
import os
import sys
from pathlib import Path

state = Path(os.environ["STUB_STATE"])
args = [value for value in sys.argv[1:] if value != "--quiet"]
with (state / "log").open("a", encoding="utf-8") as log:
    log.write(" ".join(args) + "\n")
now = "--now" in args
args = [value for value in args if value != "--now"]
verb, units = args[0], args[1:]


def members(kind):
    return {{path.name for path in (state / kind).iterdir()}}


def mark(kind, unit, present):
    path = state / kind / unit
    if present:
        path.touch()
    elif path.exists():
        path.unlink()


if verb == "daemon-reload":
    sys.exit(0)
if verb in {{"is-active", "is-enabled"}}:
    kind = "active" if verb == "is-active" else "enabled"
    sys.exit(0 if units[0] in members(kind) else 1)
unit = units[0]
if f"{{verb}} {{unit}}" in os.environ.get("STUB_FAIL", "").split(";"):
    sys.exit(1)
if verb == "enable":
    mark("enabled", unit, True)
if verb == "disable":
    mark("enabled", unit, False)
if verb in {{"disable", "stop"}} and (verb == "stop" or now):
    mark("active", unit, False)
if verb in {{"start", "restart"}} or (verb == "enable" and now):
    # Общий порт owner-test: второй сокет не поднимается, пока активен первый.
    if unit.endswith("-test.socket") and any(
        other.endswith("-test.socket") and other != unit for other in members("active")
    ):
        sys.exit(1)
    mark("active", unit, True)
'''

_INSTALL = r'''#!{python}
import shutil
import sys

args = sys.argv[1:]
mode = None
paths = []
index = 0
while index < len(args):
    if args[index] in ("-o", "-g"):
        index += 2
        continue
    if args[index] == "-m":
        mode = int(args[index + 1], 8)
        index += 2
        continue
    paths.append(args[index])
    index += 1
source, target = paths
shutil.copyfile(source, target)
if mode is not None:
    import os
    os.chmod(target, mode)
'''

_PYTHON3 = '''#!/bin/bash
# set_expected_release: python3 - <файл> <sha>; сбой по «set-sha <имя файла> <sha>».
if [ "$1" = "-" ]; then
  case ";${{STUB_FAIL:-}};" in
    *";set-sha $(basename "$2") $3;"*) exit 1 ;;
  esac
fi
if [ "$1" = "-m" ] && [ "$2" = "venv" ]; then
  mkdir -p "$3/bin"
  cp "$(dirname "$0")/venv-python" "$3/bin/python"
  chmod +x "$3/bin/python"
  exit 0
fi
exec "{python}" "$@"
'''

# python окружения релиза: пишет каждый вызов pip в pip.log («<окружение> -m pip
# <команда> …») и падает по «pip <команда> <окружение>».
_VENV_PYTHON = '''#!/bin/bash
venv="$(basename "$(dirname "$(dirname "$0")")")"
echo "$venv $*" >> "$STUB_STATE/pip.log"
case ";${{STUB_FAIL:-}};" in
  *";pip $3 $venv;"*) exit 1 ;;
esac
exit 0
'''

# readlink -f как в GNU coreutils на сервере: путь печатается и для
# несуществующей последней компоненты (BSD readlink на маке выходит с ошибкой).
_READLINK = '''#!/bin/bash
if [ "$1" = "-f" ]; then
  exec "{python}" -c 'import os, sys; print(os.path.realpath(sys.argv[1]))' "$2"
fi
exec /usr/bin/readlink "$@"
'''

_MV = '''#!/bin/bash
if [ "$1" = "-Tf" ]; then
  case ";${{STUB_FAIL:-}};" in
    *";mv current;"*) exit 1 ;;
  esac
fi
if [ "$1" = "-Tf" ]; then
  exec "{python}" -c 'import os, sys; os.replace(sys.argv[1], sys.argv[2])' "$2" "$3"
fi
exec /bin/mv "$@"
'''

# cp падает по «cp <имя юнита>» только при копировании В каталог юнитов
# (восстановление в откате), а не при снятии копии – где бы копии ни лежали.
# ln падает по «ln <имя цели>» – у отката цель releases/<старый>.
_CP = '''#!/bin/bash
for last in "$@"; do :; done
case "$last" in
  */etc/systemd/system/*)
    case ";${{STUB_FAIL:-}};" in
      *";cp $(basename "$last");"*) exit 1 ;;
    esac
    ;;
esac
exec /bin/cp "$@"
'''

_LN = '''#!/bin/bash
case ";${{STUB_FAIL:-}};" in
  *";ln $(basename "$2");"*) exit 1 ;;
esac
exec /bin/ln "$@"
'''


class Server:
    """Временный Server B: /opt и /etc внутри tmp, systemd – файл состояния."""

    def __init__(self, tmp_path: Path, *, installed=(), keys=(), enabled=(), active=None, clean=False):
        # clean: чистый хост – нет current и прежнего релиза, нет юнитов, основная
        # служба не включена, в env вместо SHA заглушка из примера.
        self.root = tmp_path / "root"
        self.server_b = self.root / "opt/agropipe/server-b"
        self.config = self.root / "etc/agropipe/server-b"
        self.units = self.root / "etc/systemd/system"
        self.state = tmp_path / "systemd"
        self.bin = tmp_path / "bin"
        for directory in (
            self.server_b / "releases",
            self.config,
            self.units,
            self.state / "enabled",
            self.state / "active",
            self.bin,
        ):
            directory.mkdir(parents=True)
        (self.state / "log").touch()
        (self.state / "pip.log").touch()
        previous_sha = PLACEHOLDER if clean else OLD
        if not clean:
            (self.server_b / "releases" / OLD).mkdir()
            (self.server_b / "current").symlink_to(f"releases/{OLD}")
        for name in ("server-b", *(f"{profile}-test" for profile in installed)):
            (self.config / f"{name}.env").write_text(
                f"AGROPIPE_B_EXPECTED_RELEASE_SHA={previous_sha}\n", encoding="utf-8"
            )
        for profile in keys:
            (self.config / f"{profile}-eval.env").write_text("KEY=sentinel\n", encoding="utf-8")
        # «Включён» по умолчанию – enabled и active сразу; active задаётся
        # отдельно для смешанных состояний.
        active = enabled if active is None else active
        main = () if clean else (MAIN,)
        for unit in (*main, *(_socket(profile) for profile in enabled)):
            (self.state / "enabled" / unit).touch()
        for unit in (*main, *(_socket(profile) for profile in active)):
            (self.state / "active" / unit).touch()
        self._stubs()
        self.archive, self.manifest = self._release(tmp_path)

    def _stubs(self) -> None:
        python = sys.executable
        for name, template in (
            ("systemctl", _SYSTEMCTL),
            ("install", _INSTALL),
            ("python3", _PYTHON3),
            ("mv", _MV),
            ("cp", _CP),
            ("ln", _LN),
            ("venv-python", _VENV_PYTHON),
            *((("readlink", _READLINK),) if MODEL_GNU_READLINK else ()),
        ):
            path = self.bin / name
            path.write_text(template.format(python=python), encoding="utf-8")
            path.chmod(0o755)
        chown = self.bin / "chown"
        chown.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
        chown.chmod(0o755)

    def _release(self, tmp_path: Path) -> tuple[Path, Path]:
        requirements = b"# test requirements\n"
        files = {
            "requirements-server-b.txt": requirements,
            "server_boundary/b_service.py": b"",
            f"deploy/server-b/{MAIN}": (DEPLOY / MAIN).read_bytes(),
        }
        template = {
            suffix: (DEPLOY / f"agropipe-server-b-anthropic-test.{suffix}").read_text(encoding="utf-8")
            for suffix in ("service", "socket")
        }
        for profile in PROFILES:
            files[f"requirements-server-b-{profile}.txt"] = requirements
            for suffix, text in template.items():
                unit = text.replace("anthropic", profile).replace("Anthropic", profile)
                if profile in ("openai", "anthropic"):
                    unit = (DEPLOY / f"agropipe-server-b-{profile}-test.{suffix}").read_text(encoding="utf-8")
                files[f"deploy/server-b/agropipe-server-b-{profile}-test.{suffix}"] = unit.encode()
        archive = tmp_path / "release.tar.gz"
        with tarfile.open(archive, "w:gz") as target:
            for name, content in files.items():
                member = tarfile.TarInfo(f"agropipe-server-b/{name}")
                member.size = len(content)
                target.addfile(member, io.BytesIO(content))
        manifest = tmp_path / "release.manifest.json"
        manifest.write_text(
            json.dumps({
                "schema": release_tool.SCHEMA,
                "release_id": "git-test",
                "commit_sha": NEW,
                "archive_sha256": _sha256(archive.read_bytes()),
                "requirements_profile": "requirements-server-b.txt",
                "requirements_sha256": _sha256(requirements),
                "protocols": release_tool.PROTOCOLS,
            }),
            encoding="utf-8",
        )
        return archive, manifest

    def run(self, *, activate: bool = True, fail: str | None = None):
        environment = {
            "PATH": f"{self.bin}:/usr/bin:/bin",
            "HOME": str(self.root),
            "AGROPIPE_B_INSTALL_ROOT": str(self.root),
            "STUB_STATE": str(self.state),
        }
        if fail:
            environment["STUB_FAIL"] = fail
        command = [
            "bash", str(SCRIPT),
            "--archive", str(self.archive),
            "--manifest", str(self.manifest),
            "--expected-commit", NEW,
        ]
        if activate:
            command.append("--activate")
        return subprocess.run(command, env=environment, capture_output=True, text=True)

    def snapshot(self) -> dict:
        return {
            # Куда ведёт ссылка, а не её текст: откат пишет абсолютный путь.
            "current": (
                os.path.realpath(self.server_b / "current")
                if (self.server_b / "current").is_symlink()
                else None
            ),
            "sha": {
                path.name: path.read_text(encoding="utf-8")
                for path in sorted(self.config.glob("*.env"))
                if not path.name.endswith("-eval.env")
            },
            "enabled": sorted(path.name for path in (self.state / "enabled").iterdir()),
            "active": sorted(path.name for path in (self.state / "active").iterdir()),
        }

    def sockets(self, kind: str) -> set[str]:
        return {
            path.name for path in (self.state / kind).iterdir()
            if path.name.endswith("-test.socket")
        }

    def pip_calls(self) -> list[str]:
        return (self.state / "pip.log").read_text(encoding="utf-8").splitlines()

    def release_tree(self) -> dict[str, bytes]:
        release = self.server_b / "releases" / NEW
        return {
            str(path.relative_to(release)): path.read_bytes()
            for path in sorted(release.rglob("*"))
            if path.is_file()
        }

    def rollback_root(self) -> Path:
        return self.root / "var/lib/agropipe/server-b/rollback"

    def calls(self) -> list[str]:
        return (self.state / "log").read_text(encoding="utf-8").splitlines()

    def socket_shutdowns(self) -> list[str]:
        return [
            line for line in self.calls()
            if line.split(" ", 1)[0] in ("disable", "stop")
            and line.endswith("-test.socket")
        ]

    def mutating_calls(self) -> list[str]:
        verbs = ("enable", "disable", "start", "stop", "restart")
        return [
            line for line in (self.state / "log").read_text(encoding="utf-8").splitlines()
            if line.split(" ", 1)[0] in verbs
        ]


def _explain(completed) -> str:
    return f"exit {completed.returncode}\nstdout:\n{completed.stdout}\nstderr:\n{completed.stderr}"


# ---- поведение транзакции ------------------------------------------------


@not_root
@pytest.mark.integration
@pytest.mark.parametrize("profile", ("openai", "anthropic"))
def test_activation_re_enables_only_the_profile_that_was_enabled(tmp_path, profile):
    server = Server(tmp_path, installed=PROFILES, keys=(profile,), enabled=(profile,))
    completed = server.run()
    assert completed.returncode == 0, _explain(completed)
    assert f"до активации: {profile}\n" in completed.stdout
    assert server.sockets("enabled") == {_socket(profile)}
    assert server.sockets("active") == {_socket(profile)}
    assert not any((server.state / "active" / _service(name)).exists() for name in PROFILES)
    assert MAIN in server.snapshot()["active"]
    assert os.readlink(server.server_b / "current") == f"releases/{NEW}"
    assert not (server.root / "var/lib/agropipe/server-b/rollback" / NEW).exists()
    expected = f"AGROPIPE_B_EXPECTED_RELEASE_SHA={NEW}\n"
    assert set(server.snapshot()["sha"].values()) == {expected}
    release = server.server_b / "releases" / NEW
    for name in PROFILES:
        assert (release / f".venv-{name}/bin/python").exists(), name
        assert (server.units / _socket(name)).is_file(), name
        assert (server.units / _service(name)).is_file(), name


@not_root
@pytest.mark.integration
def test_activation_with_no_enabled_profile_enables_none(tmp_path):
    server = Server(tmp_path, installed=("openai", "anthropic"), keys=(), enabled=())
    completed = server.run()
    assert completed.returncode == 0, _explain(completed)
    assert "до активации: ни одного\n" in completed.stdout
    assert server.sockets("enabled") == set()
    assert server.sockets("active") == set()
    assert MAIN in server.snapshot()["active"]
    assert set(server.snapshot()["sha"].values()) == {f"AGROPIPE_B_EXPECTED_RELEASE_SHA={NEW}\n"}
    release = server.server_b / "releases" / NEW
    assert (release / ".venv-openai/bin/python").exists()
    assert (release / ".venv-anthropic/bin/python").exists()


@not_root
@pytest.mark.integration
def test_profile_without_environment_file_is_not_installed(tmp_path):
    server = Server(tmp_path, installed=("anthropic",), keys=("anthropic",), enabled=("anthropic",))
    completed = server.run()
    assert completed.returncode == 0, _explain(completed)
    release = server.server_b / "releases" / NEW
    for name in ("openai", "spare"):
        assert not (release / f".venv-{name}").exists(), name
        assert not (server.units / _socket(name)).exists(), name
        assert not (server.config / f"{name}-test.env").exists(), name
    assert server.sockets("enabled") == {_socket("anthropic")}


@not_root
@pytest.mark.integration
def test_activation_refuses_two_enabled_profiles_without_changes(tmp_path):
    server = Server(
        tmp_path,
        installed=("openai", "anthropic"),
        keys=("openai", "anthropic"),
        enabled=("openai", "anthropic"),
    )
    before = server.snapshot()
    completed = server.run()
    assert completed.returncode != 0, _explain(completed)
    assert "enabled or active" in completed.stderr
    for name in ("openai", "anthropic"):
        assert f"{_socket(name)} (enabled=yes, active=yes)" in completed.stderr
    assert server.snapshot() == before
    assert server.mutating_calls() == []


@not_root
@pytest.mark.integration
@pytest.mark.parametrize(
    ("enabled", "active", "state"),
    [
        (("anthropic",), (), "enabled=yes, active=no"),
        ((), ("anthropic",), "enabled=no, active=yes"),
    ],
    ids=("enabled-not-active", "active-not-enabled"),
)
def test_mixed_socket_state_is_refused_without_changes(tmp_path, enabled, active, state):
    server = Server(
        tmp_path,
        installed=("openai", "anthropic"),
        keys=("anthropic",),
        enabled=enabled,
        active=active,
    )
    before = server.snapshot()
    completed = server.run()
    assert completed.returncode != 0, _explain(completed)
    assert _socket("anthropic") in completed.stderr
    assert state in completed.stderr
    assert server.snapshot() == before
    assert server.mutating_calls() == []


@not_root
@pytest.mark.integration
def test_enabled_socket_of_uninstalled_profile_is_refused_without_changes(tmp_path):
    # Сокет OpenAI включён, а openai-test.env нет: вернуть такой профиль
    # транзакция не может, поэтому отказ, а не «ни одного».
    server = Server(tmp_path, installed=("anthropic",), keys=("openai",), enabled=("openai",))
    before = server.snapshot()
    completed = server.run()
    assert completed.returncode != 0, _explain(completed)
    assert _socket("openai") in completed.stderr
    assert "openai-test.env is missing" in completed.stderr
    assert server.snapshot() == before
    assert server.mutating_calls() == []


@not_root
@pytest.mark.integration
def test_enabled_profile_without_key_is_refused_without_changes(tmp_path):
    server = Server(tmp_path, installed=("openai", "anthropic"), keys=("openai",), enabled=("anthropic",))
    before = server.snapshot()
    completed = server.run()
    assert completed.returncode != 0, _explain(completed)
    assert server.snapshot() == before
    assert server.mutating_calls() == []


@not_root
@pytest.mark.integration
@pytest.mark.parametrize("profile", ("openai", "anthropic"))
def test_failed_activation_restores_the_profile_that_was_enabled(tmp_path, profile):
    server = Server(tmp_path, installed=PROFILES, keys=(profile,), enabled=(profile,))
    before = server.snapshot()
    completed = server.run(fail=f"start {_service(profile)}")
    assert completed.returncode != 0, _explain(completed)
    after = server.snapshot()
    assert after["current"] == before["current"]
    assert after["sha"] == before["sha"]
    assert server.sockets("enabled") == {_socket(profile)}
    assert server.sockets("active") == {_socket(profile)}
    assert MAIN in after["active"]


@not_root
@pytest.mark.integration
def test_failed_activation_without_enabled_profile_enables_none(tmp_path):
    server = Server(tmp_path, installed=("openai", "anthropic"), keys=(), enabled=())
    before = server.snapshot()
    completed = server.run(fail=f"restart {MAIN}")
    assert completed.returncode != 0, _explain(completed)
    after = server.snapshot()
    assert after["current"] == before["current"]
    assert after["sha"] == before["sha"]
    assert server.sockets("enabled") == set()
    assert server.sockets("active") == set()


@not_root
@pytest.mark.integration
def test_unpack_prepares_the_release_and_changes_nothing_else(tmp_path):
    server = Server(tmp_path, installed=("openai", "anthropic"), keys=(), enabled=("anthropic",))
    before = server.snapshot()
    completed = server.run(activate=False)
    assert completed.returncode == 0, _explain(completed)
    release = server.server_b / "releases" / NEW
    for venv in (".venv", ".venv-openai", ".venv-anthropic"):
        assert (release / venv / "bin/python").exists(), venv
        assert f"{venv} -m pip install" in " ".join(server.pip_calls()), venv
        assert f"{venv} -m pip check" in " ".join(server.pip_calls()), venv
    assert server.snapshot() == before
    assert list(server.units.iterdir()) == []
    assert server.calls() == []
    assert not server.rollback_root().exists()


@not_root
@pytest.mark.integration
def test_repeat_unpack_of_the_same_release_is_a_no_op(tmp_path):
    server = Server(tmp_path, installed=("openai",))
    assert server.run(activate=False).returncode == 0
    tree = server.release_tree()
    (server.state / "pip.log").write_text("", encoding="utf-8")
    completed = server.run(activate=False)
    assert completed.returncode == 0, _explain(completed)
    assert "already unpacked" in completed.stdout
    assert server.release_tree() == tree
    assert not [call for call in server.pip_calls() if "pip install" in call]


@not_root
@pytest.mark.integration
@pytest.mark.parametrize("current_points_to_it", (False, True), ids=("not-current", "current"))
@pytest.mark.parametrize("activate", (False, True), ids=("unpack", "activate"))
def test_a_different_release_under_an_unpacked_sha_is_refused(tmp_path, current_points_to_it, activate):
    server = Server(tmp_path, installed=("openai",), keys=("openai",), enabled=("openai",))
    assert server.run(activate=False).returncode == 0
    installed_manifest = server.server_b / "releases" / NEW / "release-manifest.json"
    value = json.loads(installed_manifest.read_text(encoding="utf-8"))
    value["release_id"] = "git-another-build"
    installed_manifest.write_text(json.dumps(value), encoding="utf-8")
    if current_points_to_it:
        (server.server_b / "current").unlink()
        (server.server_b / "current").symlink_to(f"releases/{NEW}")
    tree = server.release_tree()
    before = server.snapshot()
    completed = server.run(activate=activate)
    assert completed.returncode == 1, _explain(completed)
    assert "never overwritten" in completed.stderr
    assert server.release_tree() == tree
    assert server.snapshot() == before
    assert server.mutating_calls() == []


@not_root
@pytest.mark.integration
def test_activate_on_an_unpacked_release_verifies_runtimes_without_rebuilding(tmp_path):
    server = Server(tmp_path, installed=("openai", "anthropic"), keys=("openai",), enabled=("openai",))
    assert server.run(activate=False).returncode == 0
    (server.state / "pip.log").write_text("", encoding="utf-8")
    completed = server.run()
    assert completed.returncode == 0, _explain(completed)
    calls = server.pip_calls()
    assert not [call for call in calls if "pip install" in call], calls
    for venv in (".venv", ".venv-openai", ".venv-anthropic"):
        assert f"{venv} -m pip check" in calls, venv
    assert os.readlink(server.server_b / "current") == f"releases/{NEW}"


@not_root
@pytest.mark.integration
def test_activate_refuses_an_unpacked_release_missing_a_profile_runtime(tmp_path):
    # Профиль установлен после распаковки: --activate окружения распакованного
    # релиза не строит – это правило. Отказ называет профиль и даёт готовые
    # команды, и эти команды действительно чинят релиз.
    server = Server(tmp_path, installed=("openai",), keys=("openai",), enabled=("openai",))
    assert server.run(activate=False).returncode == 0
    (server.config / "anthropic-test.env").write_text(
        f"AGROPIPE_B_EXPECTED_RELEASE_SHA={OLD}\n", encoding="utf-8"
    )
    before = server.snapshot()
    completed = server.run()
    assert completed.returncode == 1, _explain(completed)
    assert server.snapshot() == before
    assert server.mutating_calls() == []

    release = server.server_b / "releases" / NEW
    assert f"Owner-test profile anthropic is installed ({server.config / 'anthropic-test.env'})" in completed.stderr
    assert f"{release / '.venv-anthropic'} is missing" in completed.stderr
    commands = [
        line.strip()[len("sudo "):]
        for line in completed.stderr.splitlines()
        if line.startswith("  sudo ")
    ]
    assert len(commands) == 2, _explain(completed)
    remove, unpack = commands
    assert f'rm -rf "{release}"' in remove
    assert f'test "$(readlink -f {server.server_b / "current"})" != "{release}"' in remove
    assert f'--archive "{server.archive}"' in unpack and f'--manifest "{server.manifest}"' in unpack
    assert f"--expected-commit {NEW}" in unpack and "--activate" not in unpack

    environment = {
        "PATH": f"{server.bin}:/usr/bin:/bin",
        "HOME": str(server.root),
        "AGROPIPE_B_INSTALL_ROOT": str(server.root),
        "STUB_STATE": str(server.state),
    }
    for command in commands:
        ran = subprocess.run(["bash", "-c", command], env=environment, capture_output=True, text=True)
        assert ran.returncode == 0, _explain(ran)
    assert (release / ".venv-anthropic/bin/python").exists()
    assert server.run().returncode == 0


@not_root
@pytest.mark.integration
def test_printed_release_removal_is_refused_for_the_current_release(tmp_path):
    server = Server(tmp_path, installed=("openai",), keys=("openai",), enabled=("openai",))
    assert server.run(activate=False).returncode == 0
    (server.config / "anthropic-test.env").write_text(
        f"AGROPIPE_B_EXPECTED_RELEASE_SHA={OLD}\n", encoding="utf-8"
    )
    (server.server_b / "current").unlink()
    (server.server_b / "current").symlink_to(f"releases/{NEW}")
    completed = server.run()
    assert completed.returncode == 1, _explain(completed)
    remove = next(
        line.strip()[len("sudo "):]
        for line in completed.stderr.splitlines()
        if line.startswith("  sudo ") and "rm -rf" in line
    )
    ran = subprocess.run(
        ["bash", "-c", remove],
        env={"PATH": f"{server.bin}:/usr/bin:/bin"},
        capture_output=True,
        text=True,
    )
    assert ran.returncode != 0
    assert (server.server_b / "releases" / NEW / "release-manifest.json").exists()


@not_root
@pytest.mark.integration
def test_activate_refuses_an_unpacked_release_whose_pip_check_fails(tmp_path):
    server = Server(tmp_path, installed=("openai",), keys=("openai",), enabled=("openai",))
    assert server.run(activate=False).returncode == 0
    before = server.snapshot()
    completed = server.run(fail="pip check .venv-openai")
    assert completed.returncode == 1, _explain(completed)
    assert "pip check failed for" in completed.stderr
    assert server.snapshot() == before
    assert server.mutating_calls() == []


@not_root
@pytest.mark.integration
def test_first_activation_on_a_clean_host(tmp_path):
    server = Server(tmp_path, clean=True)
    completed = server.run()
    assert completed.returncode == 0, _explain(completed)
    assert "до активации: ни одного\n" in completed.stdout
    assert os.readlink(server.server_b / "current") == f"releases/{NEW}"
    assert (server.config / "server-b.env").read_text(encoding="utf-8") == (
        f"AGROPIPE_B_EXPECTED_RELEASE_SHA={NEW}\n"
    )
    assert sorted(path.name for path in server.units.iterdir()) == [MAIN]
    assert (server.state / "enabled" / MAIN).exists()
    assert (server.state / "active" / MAIN).exists()
    assert server.sockets("enabled") == set()
    assert not (server.rollback_root() / NEW).exists()


@not_root
@pytest.mark.integration
def test_failed_first_activation_leaves_the_host_clean(tmp_path):
    server = Server(tmp_path, clean=True)
    before = server.snapshot()
    completed = server.run(fail=f"restart {MAIN}")
    assert completed.returncode == 1, _explain(completed)
    assert "ROLLBACK INCOMPLETE" not in completed.stderr
    assert server.snapshot() == before
    assert before["current"] is None
    assert not (server.server_b / "current").is_symlink()
    assert list(server.units.iterdir()) == []
    assert not (server.state / "enabled" / MAIN).exists()
    assert not (server.state / "active" / MAIN).exists()
    assert not (server.rollback_root() / NEW).exists()


@pytest.mark.fast
def test_release_transaction_names_no_provider():
    # Заменяет test_release_transaction_is_not_extended_to_anthropic: решение
    # 17.09 отменено частью 2. Профили выводятся из юнитов релиза, поэтому
    # имя провайдера в коде транзакции – признак перечня, а не правила.
    code = _code(SCRIPT.read_text(encoding="utf-8"))
    assert not re.search(r"openai|anthropic", code, re.IGNORECASE)
    assert "agropipe-server-b-*-test.socket" in code


# ---- запор переменной корня ----------------------------------------------


def _marked_block(begin_mark: str, end_mark: str) -> str:
    lines = SCRIPT.read_text(encoding="utf-8").splitlines()
    begins = [index for index, line in enumerate(lines) if begin_mark in line]
    ends = [index for index, line in enumerate(lines) if end_mark in line]
    assert len(begins) == 1, (
        f"метка {begin_mark!r} должна быть в install_release.sh ровно один раз, "
        f"найдено {len(begins)}: без неё тест проверял бы пустоту"
    )
    assert len(ends) == 1, (
        f"метка {end_mark!r} должна быть в install_release.sh ровно один раз, "
        f"найдено {len(ends)}: без неё тест проверял бы пустоту"
    )
    assert begins[0] < ends[0], f"метки {begin_mark!r} и {end_mark!r} переставлены"
    block = "\n".join(lines[begins[0] + 1:ends[0]])
    assert _code(block).strip(), f"блок между {begin_mark!r} и {end_mark!r} пуст"
    return block


def _guard_block() -> str:
    block = _marked_block(BEGIN_MARK, END_MARK)
    assert "AGROPIPE_B_INSTALL_ROOT" in _code(block), "блок ROOT-GUARD не читает переменную корня"
    return block


def _run_guard(fake_euid: int, install_root: str | None):
    block = _guard_block()
    assert block.count('"$EUID"') >= 2, (
        "блок ROOT-GUARD должен сравнивать \"$EUID\" дважды (с переменной и без); "
        "иначе подстановка ниже ничего не подменит"
    )
    substituted = block.replace('"$EUID"', '"$FAKE_EUID"')
    assert not re.search(r"(?<!FAKE_)EUID", _code(substituted))
    program = "usage() { echo usage >&2; }\n" + substituted + "\necho GUARD-PASSED\n"
    environment = {"PATH": "/usr/bin:/bin", "FAKE_EUID": str(fake_euid)}
    if install_root is not None:
        environment["AGROPIPE_B_INSTALL_ROOT"] = install_root
    return subprocess.run(["bash", "-c", program], env=environment, capture_output=True, text=True)


@pytest.mark.fast
def test_install_root_is_refused_for_root(tmp_path):
    refused = _run_guard(0, str(tmp_path))
    assert refused.returncode == 2, _explain(refused)
    assert "GUARD-PASSED" not in refused.stdout
    assert "refused for root" in refused.stderr


@pytest.mark.fast
@pytest.mark.parametrize(
    ("fake_euid", "install_root", "passes"),
    [
        (0, None, True),
        (1000, "tmp", True),
        (1000, None, False),
        (1000, "relative/path", False),
        (1000, "/", False),
        (1000, "missing", False),
    ],
)
def test_root_guard_keeps_production_and_test_modes_apart(tmp_path, fake_euid, install_root, passes):
    value = {"tmp": str(tmp_path), "missing": str(tmp_path / "missing")}.get(install_root, install_root)
    completed = _run_guard(fake_euid, value)
    assert ("GUARD-PASSED" in completed.stdout) is passes, _explain(completed)
    if not passes:
        assert completed.returncode == 2, _explain(completed)


@pytest.mark.fast
def test_install_root_is_read_only_inside_the_guard():
    script = SCRIPT.read_text(encoding="utf-8")
    block = _guard_block()
    outside = _code(script.replace(block, ""))
    assert "AGROPIPE_B_INSTALL_ROOT" not in outside, (
        "переменная корня читается вне блока ROOT-GUARD – в обход запора"
    )
    assert _code(block).count("${AGROPIPE_B_INSTALL_ROOT") == 1


@not_root
@pytest.mark.fast
def test_script_requires_root_without_install_root(tmp_path):
    completed = subprocess.run(
        ["bash", str(SCRIPT), "--archive", "x", "--manifest", "y", "--expected-commit", NEW],
        env={"PATH": "/usr/bin:/bin"},
        capture_output=True,
        text=True,
    )
    assert completed.returncode == 2, _explain(completed)
    assert "Usage" in completed.stderr


@not_root
@pytest.mark.integration
def test_failure_before_switching_current_restores_unit_files_byte_for_byte(tmp_path):
    server = Server(tmp_path, installed=("openai", "anthropic"), keys=("openai",), enabled=("openai",))
    existing = (MAIN, _service("openai"), _socket("openai"))
    for unit in existing:
        (server.units / unit).write_bytes(f"# прежний юнит {unit}\n".encode())
        (server.units / unit).chmod(0o644)
    before_bytes = {unit: (server.units / unit).read_bytes() for unit in existing}
    before = server.snapshot()
    completed = server.run(fail="mv current")
    assert completed.returncode != 0, _explain(completed)
    for unit in existing:
        assert (server.units / unit).read_bytes() == before_bytes[unit], unit
    # Юнитов Anthropic до активации не было – откат их удаляет.
    assert not (server.units / _service("anthropic")).exists()
    assert not (server.units / _socket("anthropic")).exists()
    assert "daemon-reload" in server.calls()
    after = server.snapshot()
    assert after["current"] == before["current"]
    assert after["sha"] == before["sha"]
    # Откат прошёл целиком – копии удалены.
    assert not (server.root / "var/lib/agropipe/server-b/rollback" / NEW).exists()


@not_root
@pytest.mark.integration
@pytest.mark.parametrize("profile", ("openai", "anthropic"))
@pytest.mark.parametrize("fail", (None, "start"), ids=("success", "failure"))
def test_activation_never_shuts_down_an_owner_test_socket(tmp_path, profile, fail):
    # Условие, на котором откат не включает сокет обратно: активация его
    # никогда не выключает и не останавливает. Если это изменится, откату
    # придётся возвращать сокет, и этот тест об этом напомнит.
    server = Server(tmp_path, installed=PROFILES, keys=(profile,), enabled=(profile,))
    completed = server.run(fail=f"start {_service(profile)}" if fail else None)
    assert (completed.returncode == 0) is (fail is None), _explain(completed)
    assert server.socket_shutdowns() == []


# ---- обработчик сбоя и откат до конца ------------------------------------


@not_root
@pytest.mark.integration
def test_failure_inside_a_function_rolls_back_every_sha(tmp_path):
    # set_expected_release – функция; без errtrace сбой в ней на втором env
    # выходил без отката и оставлял server-b.env с новым SHA.
    server = Server(tmp_path, installed=("openai", "anthropic"), keys=("openai",), enabled=("openai",))
    before = server.snapshot()
    completed = server.run(fail=f"set-sha anthropic-test.env {NEW}")
    assert completed.returncode == 1, _explain(completed)
    assert "ROLLBACK INCOMPLETE" not in completed.stderr
    after = server.snapshot()
    assert after["sha"] == before["sha"]
    assert after["current"] == before["current"]
    assert server.sockets("enabled") == {_socket("openai")}


@pytest.mark.fast
def test_error_handler_rolls_back_once_when_a_substitution_fails():
    block = _marked_block(HANDLER_BEGIN, HANDLER_END)
    assert "BASH_SUBSHELL" in _code(block), "обработчик не отличает подоболочку от основного процесса"
    program = "\n".join((
        "set -euo pipefail",
        "set -o errtrace",
        'rollback_activation() { echo ROLLBACK-RAN >&2; exit "$1"; }',
        block,
        "trap on_transaction_error ERR",
        'value="$(false; echo inner)"',
        "echo UNREACHABLE",
    ))
    completed = subprocess.run(
        ["bash", "-c", program], env={"PATH": "/usr/bin:/bin"}, capture_output=True, text=True
    )
    assert completed.returncode != 0, _explain(completed)
    assert "UNREACHABLE" not in completed.stdout
    assert completed.stderr.count("ROLLBACK-RAN") == 1, _explain(completed)


@not_root
@pytest.mark.integration
def test_rollback_continues_past_a_failed_unit_restore(tmp_path):
    server = Server(tmp_path, installed=("openai", "anthropic"), keys=("openai",), enabled=("openai",))
    existing = (MAIN, _service("openai"), _socket("openai"))
    for unit in existing:
        (server.units / unit).write_bytes(f"# прежний юнит {unit}\n".encode())
    before_bytes = {unit: (server.units / unit).read_bytes() for unit in existing}
    before = server.snapshot()
    failed_unit = _service("openai")
    completed = server.run(fail=f"mv current;cp {failed_unit}")
    assert completed.returncode == ROLLBACK_INCOMPLETE, _explain(completed)
    assert f"rollback step failed: restore-unit:{failed_unit}" in completed.stderr
    assert f"ROLLBACK INCOMPLETE: restore-unit:{failed_unit}" in completed.stderr
    # Прежнее состояние печатается для ручного ремонта по README.
    assert f"previous current: {os.path.realpath(server.server_b / 'releases' / OLD)}" in completed.stderr
    assert (
        f"previous expected SHAs: server-b.env={OLD} anthropic-test.env={OLD} openai-test.env={OLD}\n"
        in completed.stderr
    ), _explain(completed)
    assert "default service before activation: enabled=yes active=yes" in completed.stderr
    for unit in (MAIN, _socket("openai")):
        assert (server.units / unit).read_bytes() == before_bytes[unit], unit
    assert not (server.units / _service("anthropic")).exists()
    assert not (server.units / _socket("anthropic")).exists()
    assert "daemon-reload" in server.calls()
    assert server.snapshot()["sha"] == before["sha"]
    # При коде 70 прежние копии юнитов остаются в постоянном месте под корнем
    # хоста, по напечатанному пути, с правами 0700 – не во временном каталоге.
    kept = re.search(r"Previous unit files are kept in (\S+)", completed.stderr)
    assert kept, _explain(completed)
    backup = Path(kept.group(1))
    assert backup == server.root / "var/lib/agropipe/server-b/rollback" / NEW
    # Под корнем хоста, а не в системном временном каталоге. Не по префиксу
    # строки: на Linux сам корень теста лежит в /tmp/pytest-of-<user>/.
    assert backup.is_relative_to(server.root)
    assert oct(backup.stat().st_mode & 0o777) == oct(0o700)
    assert oct(backup.parent.stat().st_mode & 0o777) == oct(0o700)
    assert (backup / failed_unit).read_bytes() == before_bytes[failed_unit]


@not_root
@pytest.mark.integration
def test_rollback_restores_shas_even_when_the_current_link_cannot_be_restored(tmp_path):
    server = Server(tmp_path, installed=("openai", "anthropic"), keys=("openai",), enabled=("openai",))
    before = server.snapshot()
    completed = server.run(fail=f"start {_service('openai')};ln {OLD}")
    assert completed.returncode == ROLLBACK_INCOMPLETE, _explain(completed)
    assert "rollback step failed: restore-current" in completed.stderr
    assert "ROLLBACK INCOMPLETE: restore-current" in completed.stderr
    assert server.snapshot()["sha"] == before["sha"]
    reloads = [index for index, line in enumerate(server.calls()) if line == "daemon-reload"]
    starts = [index for index, line in enumerate(server.calls()) if line == f"start {_service('openai')}"]
    assert reloads and starts and reloads[-1] > starts[-1], "daemon-reload после сбоя не вызван"


@not_root
@pytest.mark.integration
@pytest.mark.parametrize("activate", (False, True), ids=("unpack", "activate"))
def test_rollback_copies_of_any_release_block_every_install(tmp_path, activate):
    # Копии SHA-1 остались от неполного отката; установка SHA-2 – отказ до
    # изменений: хост в смешанном состоянии, пока человек его не починит.
    server = Server(tmp_path, installed=("openai",), keys=("openai",), enabled=("openai",))
    leftover = server.rollback_root() / OLD
    leftover.mkdir(parents=True)
    (leftover / MAIN).write_bytes(b"# copy kept by an incomplete rollback\n")
    before = server.snapshot()
    completed = server.run(activate=activate)
    assert completed.returncode == 1, _explain(completed)
    assert str(server.rollback_root()) in completed.stderr
    assert OLD in completed.stderr
    assert "Repair the host by hand" in completed.stderr
    assert "then remove" in completed.stderr
    assert (leftover / MAIN).read_bytes() == b"# copy kept by an incomplete rollback\n"
    assert server.snapshot() == before
    assert server.calls() == []
    assert not (server.server_b / "releases" / NEW).exists()


@not_root
@pytest.mark.fast
def test_harness_readlink_behaves_like_gnu_coreutils(tmp_path):
    # Откат первой активации проверяется против readlink -f из GNU coreutils,
    # как на сервере: настоящим на Linux, моделью на маке.
    server = Server(tmp_path)
    missing = server.server_b / "missing"
    completed = subprocess.run(
        ["readlink", "-f", str(missing)],
        env={"PATH": f"{server.bin}:/usr/bin:/bin"},
        capture_output=True,
        text=True,
    )
    assert completed.returncode == 0, _explain(completed)
    assert completed.stdout.strip() == os.path.realpath(missing)
    assert (server.bin / "readlink").exists() is MODEL_GNU_READLINK
