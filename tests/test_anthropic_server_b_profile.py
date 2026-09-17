"""Профиль owner-test Anthropic на Server B: юнит, сокет, env-пример, ключ.

Решения владельца от 17.09: порт тот же, что у OpenAI (8444), сокеты
взаимоисключающие и переключаются оператором вручную; файл HMAC общий;
профиль ставится отдельным установщиком. С части 2
TASK_owner_test_path.md транзакция релиза обслуживает его вместе с остальными
(tests/test_install_release.py).
"""
from __future__ import annotations

import re
import subprocess
from pathlib import Path

import pytest

from server_boundary import b_service
from server_boundary.limits import BoundaryLimits


ROOT = Path(__file__).resolve().parents[1]
DEPLOY = ROOT / "deploy/server-b"
UNIT = DEPLOY / "agropipe-server-b-anthropic-test.service"
SOCKET = DEPLOY / "agropipe-server-b-anthropic-test.socket"
OPENAI_UNIT = DEPLOY / "agropipe-server-b-openai-test.service"
OPENAI_SOCKET = DEPLOY / "agropipe-server-b-openai-test.socket"
EXAMPLE = DEPLOY / "anthropic-test.env.example"
PROVISION = DEPLOY / "provision_anthropic_eval_key.sh"
INSTALLER = DEPLOY / "install_anthropic_test_profile.sh"
KEY_FILE = "/etc/agropipe/server-b/anthropic-eval.env"
SHARED_HMAC = "/etc/agropipe/server-b/openai-test-hmac.env"


def _text(path: Path) -> str:
    return path.read_text(encoding="utf-8")


def _directives(unit: str, name: str) -> list[str]:
    return [
        line.split("=", 1)[1]
        for line in unit.splitlines()
        if line.startswith(name + "=")
    ]


def _code(script: str) -> str:
    """Скрипт без строк-комментариев: отрицательные проверки смотрят на код,
    а не на пояснения, которые нарочно называют запрещённое."""
    return "\n".join(
        line for line in script.splitlines() if not line.lstrip().startswith("#")
    )


def _example_values() -> dict[str, str]:
    values = {}
    for line in _text(EXAMPLE).splitlines():
        if line and not line.startswith("#"):
            name, value = line.split("=", 1)
            values[name] = value
    return values


@pytest.mark.fast
def test_unit_differs_from_the_openai_unit_only_by_provider_names():
    # Правилом, а не перечнем: юнит Anthropic – это юнит OpenAI с заменой имени
    # провайдера, кроме общего файла HMAC. Любая потерянная строка усиления,
    # включая UMask=0077, здесь всплывает как расхождение.
    expected = {
        line.replace("openai-eval.env", "anthropic-eval.env")
        .replace("OpenAI", "Anthropic")
        .replace("openai", "anthropic")
        for line in _text(OPENAI_UNIT).splitlines()
    }
    expected.discard(f"EnvironmentFile={SHARED_HMAC.replace('openai', 'anthropic')}")
    expected.discard(f"Environment=AGROPIPE_B_HMAC_FILE={SHARED_HMAC.replace('openai', 'anthropic')}")
    expected |= {f"EnvironmentFile={SHARED_HMAC}", f"Environment=AGROPIPE_B_HMAC_FILE={SHARED_HMAC}"}
    assert set(_text(UNIT).splitlines()) == expected


@pytest.mark.fast
def test_unit_inherits_private_umask_for_the_job_database():
    # check-config создаёт jobs.sqlite3 с правами из umask процесса, а служба
    # затем требует 0600 (TAILS.md). Под systemd это держится только здесь.
    assert _directives(_text(UNIT), "UMask") == ["0077"]
    assert _directives(_text(UNIT), "User") == ["agropipe-b"]


@pytest.mark.fast
def test_key_reaches_the_process_through_environment_never_argv():
    unit = _text(UNIT)
    assert KEY_FILE in _directives(unit, "EnvironmentFile")
    assert "ANTHROPIC_API_KEY" not in unit
    for name in ("ExecStartPre", "ExecStart", "ExecStartPost", "ExecStop"):
        for command in _directives(unit, name):
            # systemd подставляет $VAR и ${VAR} в строку команды – в аргументы,
            # которые видны в ps любому пользователю машины.
            assert "$" not in command, (name, command)
            assert "key" not in command.casefold(), (name, command)


@pytest.mark.fast
def test_socket_shares_the_owner_test_port_and_never_switches_by_itself():
    socket = _text(SOCKET)
    openai_socket = _text(OPENAI_SOCKET)
    assert _directives(socket, "ListenStream") == _directives(openai_socket, "ListenStream")
    assert _directives(socket, "Service") == ["agropipe-server-b-anthropic-test.service"]
    assert _directives(socket, "Accept") == ["no"]
    # Переключение – действие оператора. Conflicts= молча гасил бы соседний сокет.
    for unit in (socket, _text(UNIT)):
        assert _directives(unit, "Conflicts") == []


@pytest.mark.fast
def test_env_example_matches_the_unit_and_loads_through_the_provider_table(monkeypatch):
    values = _example_values()
    unit = _text(UNIT)
    assert "ANTHROPIC_API_KEY" not in values
    assert not any("KEY" in name and "TLS" not in name for name in values)
    assert values["AGROPIPE_B_PROVIDER"] == "anthropic"
    assert values["AGROPIPE_B_EXECUTION_PROFILE"] == "owner-test-anthropic"
    assert values["AGROPIPE_B_ENV_FILE"] in _directives(unit, "EnvironmentFile")
    assert values["AGROPIPE_B_HMAC_FILE"] == SHARED_HMAC
    state = _directives(unit, "StateDirectory")[0]
    runtime = _directives(unit, "RuntimeDirectory")[0]
    assert values["AGROPIPE_B_DB"].startswith(f"/var/lib/{state}/")
    assert values["AGROPIPE_B_TEMP"].startswith(f"/run/{runtime}/")
    listen = _directives(_text(SOCKET), "ListenStream")[0]
    assert f"{values['AGROPIPE_B_HOST']}:{values['AGROPIPE_B_PORT']}" == listen

    for name, value in values.items():
        monkeypatch.setenv(name, value)
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-ant-example-sentinel")
    assert b_service._provider_name() == "anthropic"
    assert b_service._execution_profile("anthropic") == "owner-test-anthropic"
    limits = BoundaryLimits(
        max_provider_timeout_seconds=float(values["AGROPIPE_B_PROVIDER_TIMEOUT"]),
        execution_timeout_seconds=float(values["AGROPIPE_B_EXECUTION_TIMEOUT"]),
        max_concurrent_jobs=int(values["AGROPIPE_B_MAX_CONCURRENT"]),
        max_pending_jobs=int(values["AGROPIPE_B_MAX_PENDING"]),
    )
    config = b_service.PROVIDERS["anthropic"].load_config(limits)
    assert config.sdk_margin_seconds == 10.0
    assert config.max_concurrent_calls == 1


@pytest.mark.fast
def test_key_provisioning_is_interactive_private_and_fail_closed():
    script = _code(_text(PROVISION))
    assert f"destination={KEY_FILE}" in script
    assert "read -r -s" in script
    assert "$1" not in script
    assert "refusing to overwrite" in script
    assert "sk-ant-" in script
    assert "printf 'ANTHROPIC_API_KEY=%s\\n'" in script
    # Права и владелец выставляются до того, как файл появится под своим
    # именем, и проверяются после: 0640 root:agropipe-b, как у файлов рядом.
    publish = script.index('mv "$temporary" "$destination"')
    assert script.index("chmod 0600") < script.index("printf 'ANTHROPIC_API_KEY")
    assert script.index("chown root:agropipe-b") < publish
    assert script.index("chmod 0640") < publish
    assert '[ "$mode" != "640" ]' in script[publish:]
    assert '[ "$owner" != "root:agropipe-b" ]' in script[publish:]
    assert 'rm -f "$destination"' in script[publish:]
    assert "unset api_key" in script


@pytest.mark.fast
def test_installer_refuses_while_openai_owns_the_port_and_keeps_service_idle():
    script = _code(_text(INSTALLER))
    refuse = script.index("agropipe-server-b-openai-test.socket")
    enable = script.index("systemctl enable --now agropipe-server-b-anthropic-test.socket")
    assert refuse < enable
    assert "disable --now agropipe-server-b-openai-test" not in script
    assert "stop agropipe-server-b-openai-test" not in script
    assert '"$release/.venv-anthropic/bin/python" -m pip check' in script
    assert "requirements-server-b-anthropic.txt" in script
    assert "/etc/agropipe/server-b/anthropic-test.env" in script
    assert KEY_FILE in script
    assert "is-active --quiet agropipe-server-b-anthropic-test.service" in script
    assert "install_release" not in script


# ---- проверка порта OpenAI исполнением -------------------------------------
#
# Настоящий systemd: `is-enabled` у юнита без [Install] печатает `static` и
# выходит с кодом 0, как у включённого. Служба owner-test OpenAI – ровно такой
# юнит (её запускает сокет), поэтому проверка «is-active || is-enabled» у службы
# отказывала всегда, пока файл юнита лежит на B (переход A/B, шаг 8, 17.09).

PORT_CHECK_BEGIN = "==== OPENAI-PORT-CHECK BEGIN"
PORT_CHECK_END = "==== OPENAI-PORT-CHECK END"
OPENAI_SOCKET_NAME = "agropipe-server-b-openai-test.socket"
OPENAI_SERVICE_NAME = "agropipe-server-b-openai-test.service"

_SYSTEMCTL_STUB = r'''#!{python}
import os
import sys

args = [value for value in sys.argv[1:] if value != "--quiet"]
verb, unit = args[0], args[1]


def listed(name):
    return unit in os.environ.get(name, "").split()


if verb == "is-active":
    sys.exit(0 if listed("STUB_ACTIVE") else 3)
if verb == "is-enabled":
    # Коды настоящего systemctl: enabled и static – 0, disabled – 1.
    if listed("STUB_ENABLED"):
        print("enabled")
        sys.exit(0)
    if listed("STUB_STATIC"):
        print("static")
        sys.exit(0)
    print("disabled")
    sys.exit(1)
sys.exit(99)
'''


def _port_check_block() -> str:
    lines = _text(INSTALLER).splitlines()
    begins = [index for index, line in enumerate(lines) if PORT_CHECK_BEGIN in line]
    ends = [index for index, line in enumerate(lines) if PORT_CHECK_END in line]
    assert len(begins) == 1 and len(ends) == 1, (
        "метки OPENAI-PORT-CHECK должны быть в установщике ровно по одному разу: "
        "без них тест проверял бы пустоту"
    )
    assert begins[0] < ends[0], "метки OPENAI-PORT-CHECK переставлены"
    block = "\n".join(lines[begins[0] + 1:ends[0]])
    assert "systemctl" in _code(block), "блок OPENAI-PORT-CHECK не опрашивает systemctl"
    return block


def _run_port_check(tmp_path: Path, *, active=(), enabled=(), static=()):
    import sys

    stub = tmp_path / "bin" / "systemctl"
    stub.parent.mkdir()
    stub.write_text(_SYSTEMCTL_STUB.format(python=sys.executable), encoding="utf-8")
    stub.chmod(0o755)
    program = "set -euo pipefail\n" + _port_check_block() + "\necho PORT-CHECK-PASSED\n"
    environment = {
        "PATH": f"{stub.parent}:/usr/bin:/bin",
        "STUB_ACTIVE": " ".join(active),
        "STUB_ENABLED": " ".join(enabled),
        "STUB_STATIC": " ".join(static),
    }
    return subprocess.run(["bash", "-c", program], env=environment, capture_output=True, text=True)


@pytest.mark.fast
def test_stub_reports_static_with_exit_zero_like_systemd(tmp_path):
    # Без этого тест ниже прошёл бы на заглушке, которая static не умеет.
    stub_dir = tmp_path / "probe"
    stub_dir.mkdir()
    import sys

    stub = stub_dir / "systemctl"
    stub.write_text(_SYSTEMCTL_STUB.format(python=sys.executable), encoding="utf-8")
    stub.chmod(0o755)
    completed = subprocess.run(
        [str(stub), "is-enabled", OPENAI_SERVICE_NAME],
        env={"STUB_STATIC": OPENAI_SERVICE_NAME},
        capture_output=True,
        text=True,
    )
    assert (completed.returncode, completed.stdout.strip()) == (0, "static")


@pytest.mark.fast
def test_static_idle_openai_service_does_not_block_installation(tmp_path):
    # Состояние B после шага 3 перехода A/B: сокет disabled + inactive, служба
    # static + inactive. Порт свободен – установщик идёт дальше.
    completed = _run_port_check(tmp_path, static=(OPENAI_SERVICE_NAME,))
    assert completed.returncode == 0, completed.stderr
    assert "PORT-CHECK-PASSED" in completed.stdout


@pytest.mark.fast
def test_running_openai_service_still_blocks_installation(tmp_path):
    completed = _run_port_check(
        tmp_path, active=(OPENAI_SERVICE_NAME,), static=(OPENAI_SERVICE_NAME,)
    )
    assert completed.returncode == 1
    assert "PORT-CHECK-PASSED" not in completed.stdout
    assert OPENAI_SERVICE_NAME in completed.stderr


@pytest.mark.fast
@pytest.mark.parametrize(
    ("active", "enabled"),
    (((OPENAI_SOCKET_NAME,), ()), ((), (OPENAI_SOCKET_NAME,))),
    ids=("socket-active", "socket-enabled"),
)
def test_active_or_enabled_openai_socket_still_blocks_installation(tmp_path, active, enabled):
    completed = _run_port_check(
        tmp_path, active=active, enabled=enabled, static=(OPENAI_SERVICE_NAME,)
    )
    assert completed.returncode == 1
    assert "PORT-CHECK-PASSED" not in completed.stdout
    assert OPENAI_SOCKET_NAME in completed.stderr


@pytest.mark.fast
@pytest.mark.parametrize("script", (PROVISION, INSTALLER), ids=lambda p: p.name)
def test_shell_scripts_parse(script):
    completed = subprocess.run(["bash", "-n", str(script)], capture_output=True, text=True)
    assert completed.returncode == 0, completed.stderr
