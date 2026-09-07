from __future__ import annotations

import re
from pathlib import Path

import pytest

from server_boundary import b_service


ROOT = Path(__file__).resolve().parent.parent


@pytest.mark.fast
def test_p1_0_accepts_only_mock_provider(monkeypatch):
    monkeypatch.setenv("AGROPIPE_B_PROVIDER", "mock")
    assert b_service._provider_name() == "mock"

    monkeypatch.setenv("AGROPIPE_B_PROVIDER", "openai")
    with pytest.raises(RuntimeError, match="permits only the mock provider"):
        b_service._provider_name()


@pytest.mark.fast
@pytest.mark.parametrize("address", ["0.0.0.0", "::", "8.8.8.8", "169.254.1.1"])
def test_p1_0_rejects_nonprivate_bind(monkeypatch, address):
    monkeypatch.setenv("AGROPIPE_B_HOST", address)
    with pytest.raises(RuntimeError):
        b_service._private_bind_host()


@pytest.mark.fast
@pytest.mark.parametrize("address", ["127.0.0.1", "10.8.0.2", "172.20.1.2", "192.168.50.2", "fd00::2"])
def test_p1_0_accepts_loopback_and_private_bind(monkeypatch, address):
    monkeypatch.setenv("AGROPIPE_B_HOST", address)
    assert b_service._private_bind_host() == address


@pytest.mark.fast
def test_server_b_unit_has_required_hardening_and_preflight():
    unit = (ROOT / "deploy/server-b/agropipe-server-b.service").read_text(encoding="utf-8")
    for required in (
        "User=agropipe-b",
        "UMask=0077",
        "check-config",
        "NoNewPrivileges=true",
        "PrivateTmp=true",
        "PrivateDevices=true",
        "ProtectSystem=strict",
        "ProtectHome=true",
        "CapabilityBoundingSet=",
        "RestrictAddressFamilies=AF_UNIX AF_INET AF_INET6",
    ):
        assert required in unit
    assert "EnvironmentFile=/etc/agropipe/server-b.env" in unit
    assert "OPENAI_API_KEY" not in unit


@pytest.mark.fast
def test_server_b_env_example_contains_no_usable_secret():
    example = (ROOT / "deploy/server-b/server-b.env.example").read_text(encoding="utf-8")
    assert "AGROPIPE_B_PROVIDER=mock" in example
    assert "AGROPIPE_B_HOST=127.0.0.1" in example
    assert "REPLACE_WITH_64_HEX_CHARACTERS" in example
    assert not re.search(r"(?m)^AGROPIPE_B_SIGNING_SECRET_HEX=[0-9a-fA-F]{64,}$", example)
    assert "OPENAI_API_KEY" not in example
