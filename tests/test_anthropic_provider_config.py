"""Провайдер anthropic в таблице PROVIDERS службы Server B.

Добавление провайдера – это запись в таблице, а не развилка в коде службы.
Настройки приходят только из окружения: модель, ключ и по два значения на
каждый проход, значений по умолчанию в коде нет.
"""
from __future__ import annotations

from dataclasses import replace

import pytest

from llm_execution.anthropic_provider import (
    ANTHROPIC_SDK_VERSION,
    AnthropicProvider,
    AnthropicProviderConfig,
)
from llm_execution.contracts import StageName
from llm_execution.stages import build_request, hydrate_request
from server_boundary import b_service
from server_boundary.limits import BoundaryLimits

from test_anthropic_provider import (
    _FakeClient,
    _extraction_case,
    _payload,
    _reasoning_case,
    _success,
)


REQUIRED_ENV = {
    "ANTHROPIC_API_KEY": "sk-ant-test-sentinel",
    "AGROPIPE_B_ANTHROPIC_MODEL": "configured-claude-model",
    "AGROPIPE_B_ANTHROPIC_MAX_OUTPUT_TOKENS_EXTRACTION": "16000",
    "AGROPIPE_B_ANTHROPIC_MAX_OUTPUT_TOKENS_REASONING": "48000",
    "AGROPIPE_B_ANTHROPIC_EFFORT_EXTRACTION": "low",
    "AGROPIPE_B_ANTHROPIC_EFFORT_REASONING": "high",
}


def _environment(monkeypatch, **overrides) -> None:
    values = {
        **REQUIRED_ENV,
        "AGROPIPE_B_ANTHROPIC_SDK_MARGIN_SECONDS": "10",
        "AGROPIPE_B_ANTHROPIC_MAX_CONCURRENT_CALLS": "1",
        **overrides,
    }
    for name, value in values.items():
        if value is None:
            monkeypatch.delenv(name, raising=False)
        else:
            monkeypatch.setenv(name, value)


def _limits(**updates) -> BoundaryLimits:
    values = {
        "max_provider_timeout_seconds": 180,
        "execution_timeout_seconds": 195,
        "max_concurrent_jobs": 1,
        "max_pending_jobs": 0,
    }
    values.update(updates)
    return BoundaryLimits(**values)


def _runtime_config(tmp_path, provider_config, **updates) -> b_service.RuntimeConfig:
    values = {
        "limits": _limits(),
        "environment_file": tmp_path / "env",
        "hmac_file": tmp_path / "hmac",
        "temporary_root": tmp_path / "tmp",
        "database_path": tmp_path / "db.sqlite3",
        "tls_certificate": tmp_path / "cert",
        "tls_private_key": tmp_path / "key",
        "tls_server_ca": tmp_path / "ca",
        "tls_client_ca": tmp_path / "ca",
        "tls_server_name": "localhost",
        "a_verification_keys": {"a-owner-test-1": b"a" * 32},
        "signing_key_id": "b-owner-test-1",
        "signing_secret": b"b" * 32,
        "provider_name": "anthropic",
        "execution_profile": "owner-test-anthropic",
        "mock_delay_seconds": 0,
        "host": "127.0.0.1",
        "port": 8445,
        "release_manifest": tmp_path / "release.json",
        "expected_release_sha": "a" * 40,
        "minimum_free_bytes": 1,
        "require_ntp_sync": False,
        "certificate_warning_days": 30,
        "certificate_critical_days": 7,
        "provider_config": provider_config,
    }
    values.update(updates)
    return b_service.RuntimeConfig(**values)


@pytest.mark.fast
def test_anthropic_is_a_table_entry_with_its_own_profile(monkeypatch):
    monkeypatch.setenv("AGROPIPE_B_PROVIDER", "anthropic")
    assert b_service._provider_name() == "anthropic"
    plugin = b_service.PROVIDERS["anthropic"]
    assert plugin.name == "anthropic"
    assert plugin.execution_profile == "owner-test-anthropic"
    # Профиль у каждого провайдера свой: чужой профиль не подходит.
    monkeypatch.setenv("AGROPIPE_B_EXECUTION_PROFILE", "owner-test-openai")
    with pytest.raises(RuntimeError, match="do not match"):
        b_service._execution_profile("anthropic")
    monkeypatch.setenv("AGROPIPE_B_EXECUTION_PROFILE", "owner-test-anthropic")
    assert b_service._execution_profile("anthropic") == "owner-test-anthropic"


@pytest.mark.fast
def test_config_is_loaded_from_environment_per_stage(monkeypatch):
    _environment(monkeypatch)
    config = b_service.PROVIDERS["anthropic"].load_config(_limits())

    assert isinstance(config, AnthropicProviderConfig)
    assert config.model == "configured-claude-model"
    assert config.api_key == "sk-ant-test-sentinel"
    assert config.timeout_seconds == 180
    assert config.sdk_margin_seconds == 10.0
    assert config.max_concurrent_calls == 1
    extraction = config.for_stage(StageName.EXTRACTION)
    reasoning = config.for_stage(StageName.REASONING)
    assert (extraction.max_output_tokens, extraction.effort) == (16_000, "low")
    assert (reasoning.max_output_tokens, reasoning.effort) == (48_000, "high")


@pytest.mark.fast
def test_stages_move_independently(monkeypatch):
    _environment(
        monkeypatch,
        AGROPIPE_B_ANTHROPIC_MAX_OUTPUT_TOKENS_REASONING="64000",
        AGROPIPE_B_ANTHROPIC_EFFORT_REASONING="xhigh",
    )
    config = b_service.PROVIDERS["anthropic"].load_config(_limits())

    assert config.for_stage(StageName.REASONING).max_output_tokens == 64_000
    assert config.for_stage(StageName.REASONING).effort == "xhigh"
    assert config.for_stage(StageName.EXTRACTION).max_output_tokens == 16_000
    assert config.for_stage(StageName.EXTRACTION).effort == "low"


@pytest.mark.fast
@pytest.mark.parametrize("name", sorted(REQUIRED_ENV))
def test_no_code_default_for_required_values(monkeypatch, name):
    _environment(monkeypatch, **{name: None})
    with pytest.raises(RuntimeError, match=name):
        b_service.PROVIDERS["anthropic"].load_config(_limits())


@pytest.mark.fast
def test_openai_variables_do_not_configure_anthropic(monkeypatch):
    # Имена переменных у провайдеров свои: значения OpenAI не подхватываются.
    _environment(
        monkeypatch,
        AGROPIPE_B_ANTHROPIC_EFFORT_REASONING=None,
        AGROPIPE_B_OPENAI_REASONING_EFFORT_REASONING="high",
    )
    with pytest.raises(RuntimeError, match="AGROPIPE_B_ANTHROPIC_EFFORT_REASONING"):
        b_service.PROVIDERS["anthropic"].load_config(_limits())


@pytest.mark.fast
@pytest.mark.parametrize("effort", ("minimal", "medium-high", "ultra"))
def test_effort_outside_the_anthropic_set_names_the_variable(monkeypatch, effort):
    _environment(monkeypatch, AGROPIPE_B_ANTHROPIC_EFFORT_EXTRACTION=effort)
    with pytest.raises(RuntimeError, match="AGROPIPE_B_ANTHROPIC_EFFORT_EXTRACTION"):
        b_service.PROVIDERS["anthropic"].load_config(_limits())


@pytest.mark.fast
def test_timeout_requires_outer_margin(monkeypatch):
    _environment(monkeypatch)
    with pytest.raises(RuntimeError, match="outer margin"):
        b_service.PROVIDERS["anthropic"].load_config(
            _limits(max_provider_timeout_seconds=100, execution_timeout_seconds=104)
        )


@pytest.mark.fast
@pytest.mark.parametrize("stage", (StageName.EXTRACTION, StageName.REASONING))
def test_configured_values_reach_the_call(tmp_path, monkeypatch, stage):
    _environment(monkeypatch)
    runtime = _runtime_config(
        tmp_path, b_service.PROVIDERS["anthropic"].load_config(_limits())
    )
    provider = b_service._build_provider(runtime)
    assert isinstance(provider, AnthropicProvider)
    assert provider.model_name == "configured-claude-model"

    client = _FakeClient(_success(_payload("extraction_kukuruza_zerno.json")))
    provider._client = client
    case_dir = (
        _extraction_case(tmp_path)
        if stage == StageName.EXTRACTION
        else _reasoning_case(tmp_path)
    )
    request = build_request(stage, case_dir)
    provider.execute(request, hydrate_request(request, case_dir))

    outgoing = client.messages.calls[0]
    expected = {StageName.EXTRACTION: (16_000, "low"), StageName.REASONING: (48_000, "high")}
    assert outgoing["model"] == "configured-claude-model"
    assert (outgoing["max_tokens"], outgoing["output_config"]["effort"]) == expected[stage]


@pytest.mark.fast
def test_check_config_requires_the_pinned_sdk_without_network(tmp_path, monkeypatch):
    _environment(monkeypatch)
    runtime = _runtime_config(
        tmp_path, b_service.PROVIDERS["anthropic"].load_config(_limits())
    )
    monkeypatch.setattr(b_service.importlib.util, "find_spec", lambda name: None)
    with pytest.raises(RuntimeError, match="SDK is not installed"):
        b_service._validate_provider_config(runtime)

    seen: list[str] = []
    monkeypatch.setattr(b_service.importlib.util, "find_spec", lambda name: seen.append(name) or object())
    monkeypatch.setattr(b_service.importlib.metadata, "version", lambda name: "0.0.0")
    with pytest.raises(RuntimeError, match="does not match the pinned profile"):
        b_service._validate_provider_config(runtime)
    assert seen == ["anthropic"]

    monkeypatch.setattr(b_service.importlib.metadata, "version", lambda name: ANTHROPIC_SDK_VERSION)
    b_service._validate_provider_config(runtime)


@pytest.mark.fast
def test_config_without_key_fails_closed(tmp_path, monkeypatch):
    _environment(monkeypatch)
    config = b_service.PROVIDERS["anthropic"].load_config(_limits())
    runtime = _runtime_config(tmp_path, replace(config, api_key=None))
    with pytest.raises(RuntimeError, match="key is missing"):
        b_service._validate_provider_config(runtime)
    with pytest.raises(RuntimeError, match="incomplete"):
        b_service._validate_provider_config(_runtime_config(tmp_path, None))


@pytest.mark.fast
@pytest.mark.parametrize(
    ("updates", "config_updates"),
    (
        ({}, {"sdk_margin_seconds": 0.0}),
        ({}, {"max_concurrent_calls": 2}),
        ({}, {"stage_generation": None}),
        ({"port": 8443}, {}),
        ({"signing_key_id": "b-production-1"}, {}),
        ({"limits": _limits(max_concurrent_jobs=2)}, {}),
    ),
)
def test_owner_test_anthropic_profile_is_exact(tmp_path, monkeypatch, updates, config_updates):
    _environment(monkeypatch)
    config = b_service.PROVIDERS["anthropic"].load_config(_limits())
    exact = _runtime_config(tmp_path, config)
    b_service._validate_execution_profile(exact)

    broken = _runtime_config(tmp_path, replace(config, **config_updates), **updates)
    with pytest.raises(RuntimeError, match="owner-test"):
        b_service._validate_execution_profile(broken)


@pytest.mark.fast
def test_readiness_and_status_do_not_invent_openai_properties(tmp_path, monkeypatch):
    _environment(monkeypatch)
    runtime = _runtime_config(
        tmp_path, b_service.PROVIDERS["anthropic"].load_config(_limits())
    )
    plugin = b_service.PROVIDERS["anthropic"]
    readiness = plugin.readiness(runtime)
    assert readiness["model"] == "configured-claude-model"
    assert readiness["reasoning_effort"] == "high"
    # У Anthropic нет параметра store; «False» было бы выдуманным свойством.
    assert readiness["store"] is None
    status = plugin.safe_status(runtime)
    assert status["model"] == "configured-claude-model"
    assert "sk-ant-test-sentinel" not in repr(readiness) + repr(status)
    assert plugin.ready(runtime) is True
    assert plugin.idle_shutdown is True

