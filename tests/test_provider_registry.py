"""Провайдеры описаны таблицей, а не развилками if mock / if openai.

До переделки выбор провайдера был размазан по семи местам b_service:
разбор имени, соответствие профилю, загрузка настроек, две проверки,
сборка и отчёт о готовности. Второй провайдер требовал правки каждого.
Таблица делает добавление провайдера записью данных.
"""
from __future__ import annotations

from dataclasses import replace

import pytest

from llm_execution.providers import LLMProvider
from server_boundary import b_service
from server_boundary.limits import BoundaryLimits

from test_owner_test_e2e import _openai_runtime_config


@pytest.mark.fast
def test_registry_describes_every_supported_provider():
    registry = b_service.PROVIDERS
    assert set(registry) == {"mock", "openai", "anthropic"}
    for name, plugin in registry.items():
        assert plugin.name == name
        assert plugin.execution_profile
        assert callable(plugin.load_config)
        assert callable(plugin.validate)
        assert callable(plugin.build)


@pytest.mark.fast
def test_provider_name_and_profile_come_from_the_registry(monkeypatch):
    for name, plugin in b_service.PROVIDERS.items():
        monkeypatch.setenv("AGROPIPE_B_PROVIDER", name.upper())
        assert b_service._provider_name() == name
        monkeypatch.setenv("AGROPIPE_B_EXECUTION_PROFILE", plugin.execution_profile)
        assert b_service._execution_profile(name) == plugin.execution_profile

    # Имя вне таблицы; автоматического фолбэка на «похожего» провайдера нет.
    monkeypatch.setenv("AGROPIPE_B_PROVIDER", "fallback")
    with pytest.raises(RuntimeError, match="unsupported Server B provider"):
        b_service._provider_name()


@pytest.mark.fast
def test_profile_of_another_provider_is_refused(monkeypatch):
    monkeypatch.setenv("AGROPIPE_B_EXECUTION_PROFILE", "owner-test-openai")
    with pytest.raises(RuntimeError, match="do not match"):
        b_service._execution_profile("mock")


@pytest.mark.fast
def test_mock_carries_no_provider_configuration(monkeypatch):
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    assert b_service.PROVIDERS["mock"].load_config(BoundaryLimits()) is None


@pytest.mark.fast
def test_build_goes_through_the_registry(monkeypatch):
    config = _openai_runtime_config()
    built = []

    def fake_build(runtime_config):
        built.append(runtime_config.provider_name)
        return b_service.MockLLMProvider()

    monkeypatch.setitem(
        b_service.PROVIDERS,
        "openai",
        replace(b_service.PROVIDERS["openai"], build=fake_build),
    )
    provider = b_service._build_provider(config)

    assert built == ["openai"]
    assert isinstance(provider, LLMProvider)


@pytest.mark.fast
def test_provider_config_field_is_provider_neutral():
    config = _openai_runtime_config()
    assert config.provider_config is not None
    assert not hasattr(config, "openai_config")


@pytest.mark.fast
def test_service_source_has_no_provider_branches():
    """Развилки по имени провайдера в коде службы не возвращаются."""
    source = b_service.__file__
    text = open(source, encoding="utf-8").read()
    for forbidden in (
        'provider_name == "mock"',
        'provider_name == "openai"',
        'provider_name != "openai"',
        'execution_profile == "default-mock"',
        'execution_profile != "owner-test-openai"',
    ):
        assert forbidden not in text, forbidden
