from __future__ import annotations

import importlib.util
import json
import socket
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

ROOT = Path(__file__).resolve().parent.parent
DEPLOY = ROOT / "deploy/server-a"
INSTALLED_CONFIG = "/etc/agropipe/server-a/provider-hosts.conf"


def _load():
    path = ROOT / "deploy/server-a/egress_policy.py"
    spec = importlib.util.spec_from_file_location("server_a_egress_policy", path)
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


policy = _load()


def _load_verifier():
    sys.modules["egress_policy"] = policy
    path = ROOT / "deploy/server-a/verify_egress_policy.py"
    spec = importlib.util.spec_from_file_location("server_a_verify_egress_policy", path)
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


verifier = _load_verifier()


class _HealthySocket:
    def __enter__(self):
        return self

    def __exit__(self, *_args):
        return None

    def sendall(self, _content):
        return None

    def recv(self, _size):
        return b"HTTP/1.1 200 OK\r\nContent-Length: 2\r\n\r\n{}"


@pytest.mark.fast
def test_local_health_waits_through_service_restart_gap(monkeypatch):
    attempts = iter((ConnectionRefusedError("starting"), _HealthySocket()))

    def connect(*_args, **_kwargs):
        result = next(attempts)
        if isinstance(result, Exception):
            raise result
        return result

    monkeypatch.setattr(verifier.socket, "create_connection", connect)
    monkeypatch.setattr(verifier.time, "sleep", lambda _seconds: None)

    verifier._local_http_ready(8000, "/health", 1.0)


def _answers(host: str):
    assert host == "api.openai.com"
    return [
        (socket.AF_INET, socket.SOCK_STREAM, 6, "", ("203.0.113.8", 443)),
        (socket.AF_INET6, socket.SOCK_STREAM, 6, "", ("2001:db8::8", 443, 0, 0)),
    ]


def _global_answers(host: str):
    assert host == "api.openai.com"
    return [
        (socket.AF_INET, socket.SOCK_STREAM, 6, "", ("8.8.8.8", 443)),
        (socket.AF_INET6, socket.SOCK_STREAM, 6, "", ("2606:4700:4700::1111", 443, 0, 0)),
    ]


@pytest.mark.fast
def test_renderer_owns_one_accept_default_table_and_blocks_both_families():
    rendered = policy.render_policy(
        policy.AddressSet(("8.8.8.8", "1.1.1.1"), ("2606:4700:4700::1111",))
    )
    assert "destroy table inet agropipe_a_egress" in rendered
    assert 'comment "agropipe-managed:a-egress/v1"' in rendered
    assert "type filter hook output priority -20; policy accept" in rendered
    assert "ip daddr @provider_v4 tcp dport 443" in rendered
    assert "ip6 daddr @provider_v6 tcp dport 443" in rendered
    assert "ip daddr @provider_v4 udp dport 443" in rendered
    assert "ip6 daddr @provider_v6 udp dport 443" in rendered
    assert "flush ruleset" not in rendered
    assert "policy drop" not in rendered
    assert "10.77.0.2" not in rendered
    assert rendered.count("table inet") == 2  # destroy command plus declaration


@pytest.mark.fast
def test_host_config_rejects_wildcards_ips_duplicates_and_empty(tmp_path):
    config = tmp_path / "hosts"
    for value in ("*.openai.com\n", "1.2.3.4\n", "# only comment\n"):
        config.write_text(value)
        with pytest.raises(RuntimeError):
            policy.load_hosts(config)
    config.write_text("api.openai.com\nAPI.OPENAI.COM.\n")
    with pytest.raises(RuntimeError, match="duplicate"):
        policy.load_hosts(config)
    config.write_text("# provider\napi.openai.com # API\n")
    assert policy.load_hosts(config) == ("api.openai.com",)


@pytest.mark.fast
def test_resolver_collects_all_ipv4_ipv6_and_rejects_non_global():
    addresses = policy.resolve_hosts(("api.openai.com",), _global_answers)
    assert addresses.ipv4 == ("8.8.8.8",)
    assert addresses.ipv6 == ("2606:4700:4700::1111",)

    def poisoned(_host):
        return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("127.0.0.1", 443))]

    with pytest.raises(RuntimeError, match="non-global"):
        policy.resolve_hosts(("api.openai.com",), poisoned)


@pytest.mark.fast
def test_dry_run_is_mutation_free(tmp_path, monkeypatch):
    config = tmp_path / "hosts"
    config.write_text("api.openai.com\n")
    state = tmp_path / "must-not-exist"
    checked: list[str] = []
    monkeypatch.setattr(policy, "_check_batch", lambda batch, nft: checked.append(batch))
    result = policy.refresh(
        config=config, state_dir=state, nft="nft", dry_run=True,
        resolver=_global_answers,
    )
    assert result["status"] == "DRY_RUN"
    assert result["mutated"] is False
    assert checked and not state.exists()


@pytest.mark.fast
def test_dns_failure_uses_exact_matching_last_known_cache(tmp_path, monkeypatch):
    config = tmp_path / "hosts"
    config.write_text("api.openai.com\n")
    state = tmp_path / "state"
    state.mkdir()
    (state / "last-known.json").write_text(json.dumps({
        "schema": policy.CACHE_SCHEMA,
        "hosts": ["api.openai.com"],
        "current_ipv4": ["8.8.8.8"], "current_ipv6": [],
        "applied_ipv4": ["8.8.8.8"], "applied_ipv6": [],
    }))
    checked: list[str] = []
    monkeypatch.setattr(policy, "_check_batch", lambda batch, nft: checked.append(batch))

    def failed(_host):
        raise socket.gaierror("offline")

    result = policy.refresh(
        config=config, state_dir=state, nft="nft", dry_run=True, resolver=failed,
    )
    assert result["source"] == "last-known-cache"
    assert "8.8.8.8" in checked[0]
    config.write_text("other.openai.com\n")
    with pytest.raises(RuntimeError, match="does not match"):
        policy.refresh(config=config, state_dir=state, nft="nft", dry_run=True, resolver=failed)


@pytest.mark.fast
def test_cold_dns_failure_refuses_empty_policy(tmp_path):
    config = tmp_path / "hosts"
    config.write_text("api.openai.com\n")

    def failed(_host):
        raise socket.gaierror("offline")

    with pytest.raises(RuntimeError, match="resolution failed"):
        policy.refresh(
            config=config, state_dir=tmp_path / "state", nft="nft",
            dry_run=True, resolver=failed,
        )


@pytest.mark.fast
def test_refresh_rolls_back_table_and_cache_when_post_check_fails(tmp_path, monkeypatch):
    config = tmp_path / "hosts"
    config.write_text("api.openai.com\n")
    state = tmp_path / "state"
    state.mkdir()
    previous_cache = b'{"old":true}\n'
    (state / "last-known.json").write_bytes(previous_cache)
    # Make the old cache unreadable to refresh while retaining exact rollback evidence.
    monkeypatch.setattr(policy, "load_cache", lambda path, hosts: None)
    previous = f'table inet {policy.TABLE} {{ comment "{policy.OWNER}" }}\n'
    monkeypatch.setattr(policy, "current_table", lambda nft: previous)
    monkeypatch.setattr(policy, "_check_batch", lambda batch, nft: None)
    applied: list[str] = []
    restored: list[str | None] = []
    monkeypatch.setattr(policy, "_apply_batch", lambda batch, nft: applied.append(batch))
    monkeypatch.setattr(policy, "_restore_table", lambda table, nft: restored.append(table))
    monkeypatch.setattr(
        policy.subprocess, "run",
        lambda *args, **kwargs: SimpleNamespace(returncode=1, stdout="", stderr="health failed"),
    )
    with pytest.raises(RuntimeError, match="post-apply"):
        policy.refresh(
            config=config, state_dir=state, nft="nft", dry_run=False,
            resolver=_global_answers, post_check=("verify",),
        )
    assert len(applied) == 1
    assert restored == [previous]
    assert (state / "last-known.json").read_bytes() == previous_cache
    backups = list((state / "backups").iterdir())
    assert len(backups) == 1 and (backups[0] / "rolled-back").is_file()


@pytest.mark.fast
def test_unowned_table_is_never_replaced(tmp_path, monkeypatch):
    config = tmp_path / "hosts"
    config.write_text("api.openai.com\n")
    monkeypatch.setattr(policy, "current_table", lambda nft: "table inet agropipe_a_egress {}")
    monkeypatch.setattr(policy, "_check_batch", lambda batch, nft: None)
    with pytest.raises(RuntimeError, match="unowned"):
        policy.refresh(
            config=config, state_dir=tmp_path / "state", nft="nft",
            dry_run=False, resolver=_global_answers,
        )


@pytest.mark.fast
def test_shipped_host_list_names_every_provider_the_project_can_call():
    # Server A provider-blind: хост каждого провайдера, к которому ходит B,
    # обязан быть в запрещающем списке A ещё до того, как адаптер принят.
    hosts = policy.load_hosts(DEPLOY / "provider-hosts.conf")
    assert set(hosts) >= {"api.openai.com", "api.anthropic.com"}


@pytest.mark.fast
def test_provider_host_list_is_shipped_under_a_provider_neutral_name():
    for name in (
        "agropipe-a-egress.service",
        "verify_egress_policy.py",
    ):
        assert INSTALLED_CONFIG in (DEPLOY / name).read_text(encoding="utf-8"), name
    assert json.loads((DEPLOY / "egress_targets.json").read_text())[2]["target"] == INSTALLED_CONFIG
    assert 'config_target="${targets[2]}"' in (DEPLOY / "install_egress_policy.sh").read_text()
    # Rollback alone must recognize an old unit's preserved OpenAI-only config.
    # Installed active config still comes exclusively from the neutral target spec.
    for path in sorted(DEPLOY.glob("*")):
        if path.is_file() and path.name not in {"README.md", "egress_rollback.py"}:
            text = path.read_text(encoding="utf-8")
            assert "openai-provider-hosts" not in text, path.name
    # README называет старое имя ровно в одном качестве – файл, который
    # оператор удаляет руками после раскатки, а не действующая настройка.
    readme = (DEPLOY / "README.md").read_text(encoding="utf-8")
    assert readme.count("openai-provider-hosts.conf") == 2  # абзац и команда rm
    assert "`provider-hosts.conf`" in readme


@pytest.mark.fast
def test_systemd_timer_and_installer_preserve_single_state_owner():
    service = (ROOT / "deploy/server-a/agropipe-a-egress.service").read_text()
    timer = (ROOT / "deploy/server-a/agropipe-a-egress.timer").read_text()
    installer = (ROOT / "deploy/server-a/install_egress_policy.sh").read_text()
    assert "Before=agropipe-bot.service agropipe-dashboard.service" in service
    assert "ReadWritePaths=/var/lib/agropipe-a-egress" in service
    assert "OnUnitActiveSec=5min" in timer and "Persistent=true" in timer
    assert "--dry-run" in installer and "mutated" not in installer
    assert "flush ruleset" not in installer
    assert "delete table inet agropipe_a_egress" in installer
    assert "before-owned-table.nft" in installer
    assert "--post-check \"$verify_bin\"" in installer
