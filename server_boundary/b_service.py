"""Executable mTLS Server B process configured only from external state."""
from __future__ import annotations

import argparse
import importlib.metadata
import importlib.util
import ipaddress
import json
import math
import os
import platform
import shutil
import socket
import ssl
import stat
import subprocess
import sys
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable

from llm_execution import MockLLMProvider
from llm_execution.anthropic_provider import (
    ANTHROPIC_SDK_VERSION,
    AnthropicProvider,
    AnthropicProviderConfig,
    AnthropicStageGeneration,
)
from llm_execution.contracts import StageName
from llm_execution.openai_provider import (
    OPENAI_SDK_VERSION,
    OpenAIProvider,
    OpenAIProviderConfig,
    StageGeneration,
)
from safe_errors import sanitize_log_record

from .durable_store import SQLiteBJobStore
from .limits import BoundaryLimits, KIB, MIB
from .network_server import BoundaryApplication, create_mtls_server, serve_until_idle
from .release import PROTOCOL_VERSIONS, ReleaseIdentity, load_release_identity
from .security import canonical_json_bytes
from .server_b import ServerBService
from .tls_preflight import CertificateStatus, inspect_certificate, validate_key_pair


@dataclass(frozen=True)
class RuntimeConfig:
    limits: BoundaryLimits
    environment_file: Path
    hmac_file: Path
    temporary_root: Path
    database_path: Path
    tls_certificate: Path
    tls_private_key: Path
    tls_server_ca: Path
    tls_client_ca: Path
    tls_server_name: str
    a_verification_keys: dict[str, bytes]
    signing_key_id: str
    signing_secret: bytes
    provider_name: str
    mock_delay_seconds: float
    host: str
    port: int
    release_manifest: Path
    expected_release_sha: str
    minimum_free_bytes: int
    require_ntp_sync: bool
    certificate_warning_days: int
    certificate_critical_days: int
    provider_config: OpenAIProviderConfig | AnthropicProviderConfig | None = None
    execution_profile: str = "default-mock"


def _required(name: str) -> str:
    value = os.environ.get(name)
    if not value:
        raise RuntimeError(f"required environment value is missing: {name}")
    return value


def _positive_int(name: str, default: int) -> int:
    value = int(os.environ.get(name, str(default)))
    if value <= 0:
        raise RuntimeError(f"environment value must be positive: {name}")
    return value


def _nonnegative_int(name: str, default: int) -> int:
    value = int(os.environ.get(name, str(default)))
    if value < 0:
        raise RuntimeError(f"environment value cannot be negative: {name}")
    return value


def _boolean(name: str, default: bool = False) -> bool:
    raw = os.environ.get(name, "1" if default else "0").strip().casefold()
    if raw in {"1", "true", "yes", "on"}:
        return True
    if raw in {"0", "false", "no", "off"}:
        return False
    raise RuntimeError(f"environment value must be boolean: {name}")


def _keyring(name: str) -> dict[str, bytes]:
    try:
        raw = json.loads(_required(name))
        keys = {str(key): bytes.fromhex(str(value)) for key, value in raw.items()}
    except (ValueError, TypeError, json.JSONDecodeError) as exc:
        raise RuntimeError(f"environment keyring is not valid: {name}") from exc
    if not keys or any(len(secret) < 32 for secret in keys.values()):
        raise RuntimeError(f"environment keyring has no valid 256-bit key: {name}")
    return keys


def _absolute_path(name: str) -> Path:
    path = Path(_required(name))
    if not path.is_absolute():
        raise RuntimeError(f"runtime path must be absolute: {name}")
    normalized = Path(os.path.abspath(path))
    if normalized == Path(normalized.anchor):
        raise RuntimeError(f"runtime path cannot be a filesystem root: {name}")
    return normalized


def _private_bind_host() -> str:
    value = os.environ.get("AGROPIPE_B_HOST", "127.0.0.1").strip()
    try:
        address = ipaddress.ip_address(value)
    except ValueError as exc:
        raise RuntimeError("AGROPIPE_B_HOST must be an explicit IP address") from exc
    if address.version != 4:
        raise RuntimeError("IPv6 bind is not supported in P1.1")
    if address.is_unspecified or address.is_multicast:
        raise RuntimeError("AGROPIPE_B_HOST cannot be a wildcard or multicast address")
    private_networks = (
        ipaddress.ip_network("10.0.0.0/8"),
        ipaddress.ip_network("172.16.0.0/12"),
        ipaddress.ip_network("192.168.0.0/16"),
    )
    if address.is_loopback and not _boolean("AGROPIPE_B_ALLOW_LOOPBACK"):
        raise RuntimeError("loopback bind requires explicit staging approval")
    if not address.is_loopback and not any(address in network for network in private_networks):
        raise RuntimeError("AGROPIPE_B_HOST must be loopback or a private network address")
    return value


def _validate_bind_is_assigned(host: str) -> None:
    probe = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        probe.bind((host, 0))
    except OSError as exc:
        raise RuntimeError("AGROPIPE_B_HOST is not assigned to a local interface") from exc
    finally:
        probe.close()


def _provider_name() -> str:
    value = os.environ.get("AGROPIPE_B_PROVIDER", "mock").strip().lower()
    if value not in PROVIDERS:
        raise RuntimeError("unsupported Server B provider")
    return value


def _execution_profile(provider_name: str) -> str:
    value = os.environ.get("AGROPIPE_B_EXECUTION_PROFILE", "default-mock").strip()
    allowed = {plugin.execution_profile for plugin in PROVIDERS.values()}
    if value not in allowed:
        raise RuntimeError("unsupported Server B execution profile")
    expected = PROVIDERS[provider_name].execution_profile
    if value != expected:
        raise RuntimeError("Server B provider and execution profile do not match")
    return value


def _mock_delay_seconds() -> float:
    try:
        value = float(os.environ.get("AGROPIPE_B_MOCK_DELAY_SECONDS", "0"))
    except ValueError as exc:
        raise RuntimeError("AGROPIPE_B_MOCK_DELAY_SECONDS must be numeric") from exc
    if not math.isfinite(value) or not 0 <= value <= 30:
        raise RuntimeError("AGROPIPE_B_MOCK_DELAY_SECONDS must be between 0 and 30")
    return value


def _limits() -> BoundaryLimits:
    return BoundaryLimits(
        max_request_bytes=_positive_int("AGROPIPE_B_MAX_REQUEST_MIB", 12) * MIB,
        max_response_bytes=_positive_int("AGROPIPE_B_MAX_RESPONSE_MIB", 4) * MIB,
        max_images=_positive_int("AGROPIPE_B_MAX_IMAGES", 12),
        max_single_image_bytes=_positive_int("AGROPIPE_B_MAX_IMAGE_KIB", 512) * KIB,
        max_text_artifact_bytes=_positive_int("AGROPIPE_B_MAX_TEXT_KIB", 256) * KIB,
        max_provider_timeout_seconds=float(os.environ.get("AGROPIPE_B_PROVIDER_TIMEOUT", "120")),
        execution_timeout_seconds=float(os.environ.get("AGROPIPE_B_EXECUTION_TIMEOUT", "135")),
        max_concurrent_jobs=_positive_int("AGROPIPE_B_MAX_CONCURRENT", 2),
        max_pending_jobs=_nonnegative_int("AGROPIPE_B_MAX_PENDING", 4),
    )


def _optional_float(name: str) -> float | None:
    raw = os.environ.get(name)
    if raw is None or not raw.strip():
        return None
    try:
        value = float(raw)
    except ValueError as exc:
        raise RuntimeError(f"environment value must be numeric: {name}") from exc
    if not math.isfinite(value):
        raise RuntimeError(f"environment value must be finite: {name}")
    return value


def _stage_generation(
    tokens_template: str,
    effort_template: str,
    build: Callable[[int, str], Any],
) -> dict[str, Any]:
    """Потолок вывода и усилие на каждый проход, без значений по умолчанию в коде.

    У проходов разные аппетиты: извлечению хватает одного потолка, рассуждению
    нужен заметно больший (замер 2026-09-16). Общее значение на оба прохода
    прячет эту разницу, поэтому его здесь нет.

    Имена переменных и допустимые значения усилия у каждого провайдера свои,
    поэтому шаблоны имён и сборка значения приходят из записи таблицы.
    """
    generation: dict[str, Any] = {}
    for stage in StageName:
        suffix = stage.value.upper()
        tokens_name = tokens_template.format(stage=suffix)
        effort_name = effort_template.format(stage=suffix)
        tokens = int(_required(tokens_name))
        if tokens <= 0:
            raise RuntimeError(f"environment value must be positive: {tokens_name}")
        try:
            generation[stage.value] = build(tokens, _required(effort_name))
        except ValueError as exc:
            raise RuntimeError(f"{effort_name} is invalid: {exc}") from exc
    return generation


def _openai_provider_config(limits: BoundaryLimits) -> OpenAIProviderConfig:
    if limits.execution_timeout_seconds - limits.max_provider_timeout_seconds < 5:
        raise RuntimeError("OpenAI timeout requires at least five seconds of outer margin")
    api_key = _required("OPENAI_API_KEY")
    model = _required("AGROPIPE_B_OPENAI_MODEL")
    stage_generation = _stage_generation(
        "AGROPIPE_B_OPENAI_MAX_OUTPUT_TOKENS_{stage}",
        "AGROPIPE_B_OPENAI_REASONING_EFFORT_{stage}",
        lambda tokens, effort: StageGeneration(
            max_output_tokens=tokens, reasoning_effort=effort
        ),
    )
    reasoning_stage = stage_generation[StageName.REASONING.value]
    try:
        return OpenAIProviderConfig(
            api_key=api_key,
            model=model,
            timeout_seconds=limits.max_provider_timeout_seconds,
            # Общие поля остаются верхней границей и тем, что показывает
            # готовность; в вызов идут значения прохода.
            max_output_tokens=max(
                item.max_output_tokens for item in stage_generation.values()
            ),
            sdk_margin_seconds=float(
                os.environ.get("AGROPIPE_B_OPENAI_SDK_MARGIN_SECONDS", "0")
            ),
            max_concurrent_calls=_positive_int(
                "AGROPIPE_B_OPENAI_MAX_CONCURRENT_CALLS", 2
            ),
            reasoning_effort=reasoning_stage.reasoning_effort,
            temperature=_optional_float("AGROPIPE_B_OPENAI_TEMPERATURE"),
            image_detail=os.environ.get("AGROPIPE_B_OPENAI_IMAGE_DETAIL", "auto"),
            stage_generation=stage_generation,
        )
    except ValueError as exc:
        raise RuntimeError(f"OpenAI provider configuration is invalid: {exc}") from exc


def _anthropic_provider_config(limits: BoundaryLimits) -> AnthropicProviderConfig:
    if limits.execution_timeout_seconds - limits.max_provider_timeout_seconds < 5:
        raise RuntimeError("Anthropic timeout requires at least five seconds of outer margin")
    api_key = _required("ANTHROPIC_API_KEY")
    model = _required("AGROPIPE_B_ANTHROPIC_MODEL")
    stage_generation = _stage_generation(
        "AGROPIPE_B_ANTHROPIC_MAX_OUTPUT_TOKENS_{stage}",
        "AGROPIPE_B_ANTHROPIC_EFFORT_{stage}",
        lambda tokens, effort: AnthropicStageGeneration(
            max_output_tokens=tokens, effort=effort
        ),
    )
    reasoning_stage = stage_generation[StageName.REASONING.value]
    try:
        return AnthropicProviderConfig(
            api_key=api_key,
            model=model,
            timeout_seconds=limits.max_provider_timeout_seconds,
            # Общие поля остаются верхней границей и тем, что показывает
            # готовность; в вызов идут значения прохода.
            max_output_tokens=max(
                item.max_output_tokens for item in stage_generation.values()
            ),
            sdk_margin_seconds=float(
                os.environ.get("AGROPIPE_B_ANTHROPIC_SDK_MARGIN_SECONDS", "0")
            ),
            max_concurrent_calls=_positive_int(
                "AGROPIPE_B_ANTHROPIC_MAX_CONCURRENT_CALLS", 2
            ),
            effort=reasoning_stage.effort,
            stage_generation=stage_generation,
        )
    except ValueError as exc:
        raise RuntimeError(f"Anthropic provider configuration is invalid: {exc}") from exc


def _validate_provider_config(config: RuntimeConfig) -> None:
    PROVIDERS[config.provider_name].validate(config)


def _validate_mock_config(config: RuntimeConfig) -> None:
    if config.provider_config is not None:
        raise RuntimeError("Mock provider cannot carry provider configuration")


def _validate_openai_config(config: RuntimeConfig) -> None:
    if config.provider_config is None:
        raise RuntimeError("OpenAI provider configuration is incomplete")
    if not config.provider_config.api_key:
        raise RuntimeError("OpenAI provider API key is missing")
    if importlib.util.find_spec("openai") is None:
        raise RuntimeError("OpenAI provider SDK is not installed")
    try:
        installed = importlib.metadata.version("openai")
    except importlib.metadata.PackageNotFoundError as exc:
        raise RuntimeError("OpenAI provider SDK is not installed") from exc
    if installed != OPENAI_SDK_VERSION:
        raise RuntimeError("OpenAI provider SDK version does not match the pinned profile")


def _validate_anthropic_config(config: RuntimeConfig) -> None:
    if config.provider_config is None:
        raise RuntimeError("Anthropic provider configuration is incomplete")
    if not config.provider_config.api_key:
        raise RuntimeError("Anthropic provider API key is missing")
    if importlib.util.find_spec("anthropic") is None:
        raise RuntimeError("Anthropic provider SDK is not installed")
    try:
        installed = importlib.metadata.version("anthropic")
    except importlib.metadata.PackageNotFoundError as exc:
        raise RuntimeError("Anthropic provider SDK is not installed") from exc
    if installed != ANTHROPIC_SDK_VERSION:
        raise RuntimeError("Anthropic provider SDK version does not match the pinned profile")


def _validate_execution_profile(config: RuntimeConfig) -> None:
    plugin = PROVIDERS[config.provider_name]
    if config.execution_profile != plugin.execution_profile:
        raise RuntimeError("Server B provider and execution profile do not match")
    plugin.validate_profile(config)


def _validate_mock_profile(config: RuntimeConfig) -> None:
    """Профиль по умолчанию ничего сверх соответствия провайдеру не требует."""


def _validate_owner_test_isolation(config: RuntimeConfig) -> None:
    """Изоляция owner-test от рабочего профиля – общая для всех провайдеров."""
    if config.provider_config is None:
        raise RuntimeError("owner-test execution profile requires its provider configuration")
    if config.port == 8443:
        raise RuntimeError("owner-test execution profile cannot use the default Mock port")
    if config.limits.max_concurrent_jobs != 1 or config.limits.max_pending_jobs != 0:
        raise RuntimeError("owner-test execution profile requires one worker and no queue")
    if len(config.a_verification_keys) != 1 or not all(
        key_id.startswith("a-owner-test-") for key_id in config.a_verification_keys
    ):
        raise RuntimeError("owner-test execution profile requires its isolated A HMAC key")
    if not config.signing_key_id.startswith("b-owner-test-"):
        raise RuntimeError("owner-test execution profile requires its isolated B HMAC key")


def _require_every_stage(provider) -> None:
    # Потолок вывода и усилие приходят из конфига отдельно на каждый проход,
    # поэтому профиль требует их наличия, а не конкретных чисел.
    if not provider.stage_generation or set(provider.stage_generation) != {
        stage.value for stage in StageName
    }:
        raise RuntimeError("owner-test profile requires generation values for every stage")


def _validate_owner_test_profile(config: RuntimeConfig) -> None:
    _validate_owner_test_isolation(config)
    provider = config.provider_config
    if (
        provider.temperature is not None
        or provider.sdk_margin_seconds != 10.0
        or provider.max_concurrent_calls != 1
    ):
        raise RuntimeError("owner-test OpenAI execution profile is not exact")
    _require_every_stage(provider)


def _validate_owner_test_anthropic_profile(config: RuntimeConfig) -> None:
    _validate_owner_test_isolation(config)
    provider = config.provider_config
    if provider.sdk_margin_seconds != 10.0 or provider.max_concurrent_calls != 1:
        raise RuntimeError("owner-test Anthropic execution profile is not exact")
    _require_every_stage(provider)


def _build_provider(config: RuntimeConfig):
    return PROVIDERS[config.provider_name].build(config)


def _build_mock(config: RuntimeConfig):
    return MockLLMProvider(delay_seconds=config.mock_delay_seconds)


def _build_openai(config: RuntimeConfig):
    if config.provider_config is None:
        raise RuntimeError("configured Server B provider is unavailable")
    return OpenAIProvider(config.provider_config)


def _build_anthropic(config: RuntimeConfig):
    if config.provider_config is None:
        raise RuntimeError("configured Server B provider is unavailable")
    return AnthropicProvider(config.provider_config)


def _mock_readiness(config: RuntimeConfig) -> dict:
    return {"model": "deterministic-mock-v1", "reasoning_effort": None, "store": None}


def _openai_readiness(config: RuntimeConfig) -> dict:
    provider = config.provider_config
    return {
        "model": provider.model,
        "reasoning_effort": provider.reasoning_effort,
        "store": False,
    }


def _anthropic_readiness(config: RuntimeConfig) -> dict:
    provider = config.provider_config
    return {
        "model": provider.model,
        # Усилие прохода рассуждения – то же значение, что показывает OpenAI.
        "reasoning_effort": provider.effort,
        # Параметра store у Anthropic нет; «False» было бы выдуманным свойством.
        "store": None,
    }


def _mock_safe_status(config: RuntimeConfig) -> dict:
    return {"mode": "mock", "sdk": "not-required"}


def _openai_safe_status(config: RuntimeConfig) -> dict:
    return {
        "credentials": "present",
        "model": config.provider_config.model,
        "sdk": "installed",
        "store": False,
    }


def _anthropic_safe_status(config: RuntimeConfig) -> dict:
    return {
        "credentials": "present",
        "model": config.provider_config.model,
        "sdk": "installed",
    }


@dataclass(frozen=True)
class ProviderPlugin:
    """Одна запись таблицы провайдеров.

    Всё, что служба знает о провайдере, живёт здесь: имя, соответствующий
    профиль исполнения, загрузка настроек, две проверки, сборка и то, что
    провайдер показывает в готовности. Развилок `if mock / if openai`
    в коде службы нет – добавление провайдера это запись в таблице.
    """

    name: str
    execution_profile: str
    load_config: Callable[
        [BoundaryLimits], OpenAIProviderConfig | AnthropicProviderConfig | None
    ]
    validate: Callable[[RuntimeConfig], None]
    validate_profile: Callable[[RuntimeConfig], None]
    build: Callable[[RuntimeConfig], object]
    readiness: Callable[[RuntimeConfig], dict]
    safe_status: Callable[[RuntimeConfig], dict]
    ready: Callable[[RuntimeConfig], bool]
    mock_delay: Callable[[RuntimeConfig], float | None]
    # Служба гасится по простою только там, где вызов оплачивается поштучно
    # и запускается оператором вручную.
    idle_shutdown: bool = False


PROVIDERS: dict[str, ProviderPlugin] = {
    "mock": ProviderPlugin(
        name="mock",
        execution_profile="default-mock",
        load_config=lambda limits: None,
        validate=_validate_mock_config,
        validate_profile=_validate_mock_profile,
        build=_build_mock,
        readiness=_mock_readiness,
        safe_status=_mock_safe_status,
        ready=lambda config: True,
        mock_delay=lambda config: config.mock_delay_seconds,
    ),
    "openai": ProviderPlugin(
        name="openai",
        execution_profile="owner-test-openai",
        load_config=_openai_provider_config,
        validate=_validate_openai_config,
        validate_profile=_validate_owner_test_profile,
        build=_build_openai,
        readiness=_openai_readiness,
        safe_status=_openai_safe_status,
        ready=lambda config: config.provider_config is not None,
        mock_delay=lambda config: None,
        idle_shutdown=True,
    ),
    "anthropic": ProviderPlugin(
        name="anthropic",
        execution_profile="owner-test-anthropic",
        load_config=_anthropic_provider_config,
        validate=_validate_anthropic_config,
        validate_profile=_validate_owner_test_anthropic_profile,
        build=_build_anthropic,
        readiness=_anthropic_readiness,
        safe_status=_anthropic_safe_status,
        ready=lambda config: config.provider_config is not None,
        mock_delay=lambda config: None,
        idle_shutdown=True,
    ),
}


def _runtime_config() -> RuntimeConfig:
    try:
        signing_secret = bytes.fromhex(_required("AGROPIPE_B_SIGNING_SECRET_HEX"))
    except ValueError as exc:
        raise RuntimeError("Server B signing secret is not valid hex") from exc
    if len(signing_secret) < 32:
        raise RuntimeError("Server B signing secret must contain at least 256 bits")
    limits = _limits()
    provider_name = _provider_name()
    execution_profile = _execution_profile(provider_name)
    return RuntimeConfig(
        limits=limits,
        environment_file=_absolute_path("AGROPIPE_B_ENV_FILE"),
        hmac_file=_absolute_path("AGROPIPE_B_HMAC_FILE"),
        temporary_root=_absolute_path("AGROPIPE_B_TEMP"),
        database_path=_absolute_path("AGROPIPE_B_DB"),
        tls_certificate=_absolute_path("AGROPIPE_B_TLS_CERT"),
        tls_private_key=_absolute_path("AGROPIPE_B_TLS_KEY"),
        tls_server_ca=_absolute_path("AGROPIPE_B_TLS_SERVER_CA"),
        tls_client_ca=_absolute_path("AGROPIPE_B_TLS_CLIENT_CA"),
        tls_server_name=_required("AGROPIPE_B_TLS_SERVER_NAME"),
        a_verification_keys=_keyring("AGROPIPE_A_HMAC_KEYS"),
        signing_key_id=_required("AGROPIPE_B_SIGNING_KEY_ID"),
        signing_secret=signing_secret,
        provider_name=provider_name,
        mock_delay_seconds=_mock_delay_seconds(),
        host=_private_bind_host(),
        port=_positive_int("AGROPIPE_B_PORT", 8443),
        release_manifest=_absolute_path("AGROPIPE_B_RELEASE_MANIFEST"),
        expected_release_sha=_required("AGROPIPE_B_EXPECTED_RELEASE_SHA"),
        minimum_free_bytes=_positive_int("AGROPIPE_B_MIN_FREE_MIB", 256) * MIB,
        require_ntp_sync=_boolean("AGROPIPE_B_REQUIRE_NTP_SYNC"),
        certificate_warning_days=_positive_int("AGROPIPE_B_CERT_WARNING_DAYS", 30),
        certificate_critical_days=_positive_int("AGROPIPE_B_CERT_CRITICAL_DAYS", 7),
        provider_config=PROVIDERS[provider_name].load_config(limits),
        execution_profile=execution_profile,
    )


def _owned_by_trusted_principal(path: Path, name: str, metadata: os.stat_result) -> None:
    if metadata.st_uid not in {0, os.geteuid()}:
        raise RuntimeError(f"runtime path has an untrusted owner: {name}")


def _regular_file(path: Path, name: str) -> os.stat_result:
    if path.is_symlink():
        raise RuntimeError(f"runtime path must not be a symlink: {name}")
    try:
        metadata = path.stat()
    except OSError as exc:
        raise RuntimeError(f"runtime file is missing or unreadable: {name}") from exc
    if not stat.S_ISREG(metadata.st_mode):
        raise RuntimeError(f"runtime path must be a regular file: {name}")
    return metadata


def _validate_secret_file(path: Path, name: str) -> None:
    metadata = _regular_file(path, name)
    _owned_by_trusted_principal(path, name, metadata)
    mode = stat.S_IMODE(metadata.st_mode)
    if not mode & stat.S_IRUSR:
        raise RuntimeError(f"runtime secret is not owner-readable: {name}")
    if mode & 0o027:
        raise RuntimeError(f"runtime secret permissions are unsafe: {name}")
    if mode & stat.S_IRGRP and metadata.st_gid not in set(os.getgroups()) | {os.getegid()}:
        raise RuntimeError(f"runtime secret group is not available to the service: {name}")
    if not os.access(path, os.R_OK):
        raise RuntimeError(f"runtime secret is unreadable by the service: {name}")


def _validate_public_file(path: Path, name: str) -> None:
    metadata = _regular_file(path, name)
    _owned_by_trusted_principal(path, name, metadata)
    if stat.S_IMODE(metadata.st_mode) & 0o022:
        raise RuntimeError(f"public TLS material must not be group/world writable: {name}")
    if not os.access(path, os.R_OK):
        raise RuntimeError(f"runtime file is unreadable: {name}")


def _validate_parent(path: Path, name: str) -> None:
    parent = path.parent
    for directory in (parent, *parent.parents):
        if directory.is_symlink():
            raise RuntimeError(f"runtime parent directory must not be a symlink: {name}")
        try:
            metadata = directory.stat()
        except OSError as exc:
            raise RuntimeError(f"runtime parent directory is unavailable: {name}") from exc
        if not stat.S_ISDIR(metadata.st_mode):
            raise RuntimeError(f"runtime parent must be a directory: {name}")
        _owned_by_trusted_principal(directory, name, metadata)
        if stat.S_IMODE(metadata.st_mode) & 0o022:
            raise RuntimeError(f"runtime parent directory is group/world writable: {name}")
        if not os.access(directory, os.X_OK):
            raise RuntimeError(f"runtime parent directory is not traversable: {name}")


def _ensure_private_directory(path: Path, name: str) -> None:
    if path.is_symlink():
        raise RuntimeError(f"runtime directory must not be a symlink: {name}")
    if not path.exists():
        path.mkdir(parents=True, mode=0o700)
    metadata = path.stat()
    if not stat.S_ISDIR(metadata.st_mode):
        raise RuntimeError(f"runtime path must be a directory: {name}")
    _owned_by_trusted_principal(path, name, metadata)
    mode = stat.S_IMODE(metadata.st_mode)
    if mode & 0o077 or mode & 0o700 != 0o700:
        raise RuntimeError(f"runtime directory must be private mode 0700: {name}")
    if not os.access(path, os.R_OK | os.W_OK | os.X_OK):
        raise RuntimeError(f"runtime directory is not writable: {name}")


def _validate_database_path(path: Path) -> None:
    if path.is_symlink():
        raise RuntimeError("AGROPIPE_B_DB must not be a symlink")
    if not path.exists():
        return
    metadata = _regular_file(path, "AGROPIPE_B_DB")
    _owned_by_trusted_principal(path, "AGROPIPE_B_DB", metadata)
    mode = stat.S_IMODE(metadata.st_mode)
    if mode & 0o077 or mode & 0o600 != 0o600:
        raise RuntimeError("AGROPIPE_B_DB must be private mode 0600")
    if not os.access(path, os.R_OK | os.W_OK):
        raise RuntimeError("AGROPIPE_B_DB is not readable and writable")


def _ntp_status(required: bool) -> str:
    if datetime.now(timezone.utc).year < 2024:
        raise RuntimeError("system clock is outside the supported range")
    if not required:
        return "not-required"
    try:
        completed = subprocess.run(
            ["timedatectl", "show", "--property=NTPSynchronized", "--value"],
            check=True,
            capture_output=True,
            text=True,
            timeout=10,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        raise RuntimeError("NTP synchronization status is unavailable") from exc
    if completed.stdout.strip().casefold() != "yes":
        raise RuntimeError("host clock is not synchronized")
    return "synchronized"


def _validate_runtime_paths(config: RuntimeConfig) -> dict:
    _validate_provider_config(config)
    _validate_execution_profile(config)
    _validate_secret_file(config.environment_file, "AGROPIPE_B_ENV_FILE")
    _validate_secret_file(config.hmac_file, "AGROPIPE_B_HMAC_FILE")
    _validate_secret_file(config.tls_private_key, "AGROPIPE_B_TLS_KEY")
    _validate_public_file(config.tls_certificate, "AGROPIPE_B_TLS_CERT")
    _validate_public_file(config.tls_server_ca, "AGROPIPE_B_TLS_SERVER_CA")
    _validate_public_file(config.tls_client_ca, "AGROPIPE_B_TLS_CLIENT_CA")
    _validate_public_file(config.release_manifest, "AGROPIPE_B_RELEASE_MANIFEST")

    for name, path in (
        ("AGROPIPE_B_ENV_FILE", config.environment_file),
        ("AGROPIPE_B_HMAC_FILE", config.hmac_file),
        ("AGROPIPE_B_TLS_KEY", config.tls_private_key),
        ("AGROPIPE_B_TLS_CERT", config.tls_certificate),
        ("AGROPIPE_B_TLS_SERVER_CA", config.tls_server_ca),
        ("AGROPIPE_B_TLS_CLIENT_CA", config.tls_client_ca),
    ):
        _validate_parent(path, name)

    _validate_parent(config.release_manifest.resolve(strict=True), "AGROPIPE_B_RELEASE_MANIFEST")

    _ensure_private_directory(config.temporary_root, "AGROPIPE_B_TEMP")
    _ensure_private_directory(config.database_path.parent, "AGROPIPE_B_DB parent")
    _validate_database_path(config.database_path)
    _validate_parent(config.temporary_root / ".path-safety", "AGROPIPE_B_TEMP")
    _validate_parent(config.database_path, "AGROPIPE_B_DB")

    _validate_bind_is_assigned(config.host)
    free_bytes = min(
        shutil.disk_usage(config.temporary_root).free,
        shutil.disk_usage(config.database_path.parent).free,
    )
    if free_bytes < config.minimum_free_bytes:
        raise RuntimeError("Server B state filesystem has insufficient free space")

    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.minimum_version = ssl.TLSVersion.TLSv1_2
    try:
        context.load_cert_chain(
            str(config.tls_certificate),
            str(config.tls_private_key),
        )
        context.load_verify_locations(cafile=str(config.tls_client_ca))
    except ssl.SSLError as exc:
        raise RuntimeError("Server B TLS material is not usable") from exc

    validate_key_pair(config.tls_certificate, config.tls_private_key)
    certificate = inspect_certificate(
        config.tls_certificate,
        ca_certificate=config.tls_server_ca,
        purpose="server",
        expected_identity=config.tls_server_name,
        warning_days=config.certificate_warning_days,
        critical_days=config.certificate_critical_days,
    )
    release = load_release_identity(config.release_manifest, config.expected_release_sha)
    store = SQLiteBJobStore(config.database_path)
    store.initialize()
    database = store.health()
    if not database["ok"]:
        raise RuntimeError("Server B SQLite readiness checks failed")
    return {
        "certificate": certificate,
        "release": release,
        "database": database,
        "free_bytes": free_bytes,
        "ntp": _ntp_status(config.require_ntp_sync),
    }


def _safe_config_status(config: RuntimeConfig, validated: dict) -> dict:
    certificate: CertificateStatus = validated["certificate"]
    release: ReleaseIdentity = validated["release"]
    provider_config = PROVIDERS[config.provider_name].safe_status(config)
    return {
        "ok": True,
        "provider": config.provider_name,
        "execution_profile": config.execution_profile,
        "provider_config": provider_config,
        "mock_delay_seconds": config.mock_delay_seconds,
        "host": config.host,
        "port": config.port,
        "python": platform.python_version(),
        "release": release.safe_status(),
        "protocols": dict(PROTOCOL_VERSIONS),
        "tls": certificate.as_dict(),
        "environment_file": "validated",
        "hmac_file": "validated",
        "a_verification_keys": len(config.a_verification_keys),
        "database": validated["database"],
        "free_bytes": validated["free_bytes"],
        "ntp": validated["ntp"],
        "limits": {
            "max_request_bytes": config.limits.max_request_bytes,
            "max_response_bytes": config.limits.max_response_bytes,
            "max_images": config.limits.max_images,
            "max_concurrent_jobs": config.limits.max_concurrent_jobs,
            "max_pending_jobs": config.limits.max_pending_jobs,
        },
    }


def _runtime_readiness(config: RuntimeConfig, state_store: SQLiteBJobStore) -> dict:
    database = state_store.health()
    directories_ok = all(
        path.is_dir() and os.access(path, os.R_OK | os.W_OK | os.X_OK)
        for path in (config.temporary_root, config.database_path.parent)
    )
    free_bytes = min(
        shutil.disk_usage(config.temporary_root).free,
        shutil.disk_usage(config.database_path.parent).free,
    )
    return {
        "ok": bool(
            database["ok"]
            and directories_ok
            and free_bytes >= config.minimum_free_bytes
            and PROVIDERS[config.provider_name].ready(config)
        ),
        "database": database,
        "directories": "ready" if directories_ok else "unavailable",
        "free_bytes": free_bytes,
        "execution_profile": config.execution_profile,
        **PROVIDERS[config.provider_name].readiness(config),
    }


def _pilot_readiness(pilot_budget):
    from .multi_case_budget import PilotBudgetStop
    try:
        status = pilot_budget.readiness()
    except PilotBudgetStop:
        # Never disclose guard exception text in startup or HTTP diagnostics.
        return {'ready': False, 'reason': 'pilot_budget_guard_failed'}
    if not status['policy_valid'] and status.get('accounting_mode') != 'observe-v1':
        status['reason'] = 'pilot_policy_invalid'
    return status


def _routed_readiness(config, state_store, routes, case_budget=None, pilot_budget=None):
    base = _runtime_readiness(config,state_store)
    if not routes:
        return base
    statuses = {}
    for key,bound in routes.items():
        try:
            statuses[key] = bound.verify(release=config.expected_release_sha,
                                         database_schema=state_store.SCHEMA_VERSION)
        except (ValueError, RuntimeError):
            statuses[key] = {'available':False,'compatible':False}
    result = {key:base[key] for key in ('ok','database','directories','free_bytes')} | {
        'routes':statuses,
        'provider_timeout_seconds':config.limits.max_provider_timeout_seconds,
        'execution_timeout_seconds':config.limits.execution_timeout_seconds}
    from .reasoning_crypto import ReasoningKeys, EncryptionError
    try:result['protected_reasoning'] = ReasoningKeys().check()
    except EncryptionError:result['protected_reasoning'] = {'ready': False, 'reason': 'reasoning_key_unavailable'}
    result['ok'] = result['ok'] and result['protected_reasoning']['ready']
    if case_budget is not None:
        result['first_case_budget'] = case_budget.readiness()
        if pilot_budget is None:
            result['ok'] = result['ok'] and result['first_case_budget']['ready']
    infrastructure_ok = result['ok'] and all(v.get('available') is True and v.get('compatible') is True for v in statuses.values())
    result['infrastructure_ok'] = bool(infrastructure_ok)
    if pilot_budget is not None:
        result['pilot_budget'] = _pilot_readiness(pilot_budget)
        result['ok'] = result['ok'] and result['pilot_budget']['ready']
        from .deployment_readiness import describe
        result['deployment'] = describe(infrastructure_ok=infrastructure_ok, budget=result['pilot_budget'],
            ledger=getattr(pilot_budget, 'ledger', None), state_store=state_store)
    return result


def _metadata_log(row: dict) -> None:
    payload = sanitize_log_record({"event": "server_b_state", **row})
    sys.stderr.buffer.write(canonical_json_bytes(payload) + b"\n")
    sys.stderr.buffer.flush()


def _cleanup_stale_temporary(root: Path) -> int:
    root.mkdir(parents=True, exist_ok=True)
    removed = 0
    for path in root.iterdir():
        if not path.name.startswith("remote_job_"):
            continue
        if path.is_symlink() or path.is_file():
            path.unlink()
        elif path.is_dir():
            shutil.rmtree(path)
        else:
            continue
        removed += 1
    return removed


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Run or validate the Server B service")
    parser.add_argument("action", nargs="?", choices=("serve", "check-config"), default="serve")
    args = parser.parse_args(argv)

    config = _runtime_config()
    validated = _validate_runtime_paths(config)
    routes = {}
    route_catalog = os.environ.get('AGROPIPE_B_ROUTE_CATALOG')
    if route_catalog:
        if (config.port == 8443 or config.limits.max_concurrent_jobs != 1
                or config.limits.max_pending_jobs != 0
                or not config.signing_key_id.startswith('b-owner-test-')
                or len(config.a_verification_keys) != 1
                or not all(k.startswith('a-owner-test-') for k in config.a_verification_keys)):
            raise RuntimeError('routed runtime requires isolated owner-only service')
        # check-config must not migrate or create the B database.
        if config.database_path.exists():
            import sqlite3
            with sqlite3.connect(config.database_path.as_uri() + '?mode=ro', uri=True) as database:
                if database.execute('PRAGMA user_version').fetchone()[0] != SQLiteBJobStore.SCHEMA_VERSION:
                    raise RuntimeError('routed runtime database schema incompatible')
        from .b_routes import load_catalog
        routes = load_catalog(route_catalog,release=config.expected_release_sha)
    case_budget = None
    budget_path = os.environ.get('AGROPIPE_R10_BUDGET_DB')
    from .first_case_budget import require_runtime_ledger
    require_runtime_ledger(config.port, config.provider_name, routes, budget_path)
    if budget_path is not None:
        from .first_case_budget import CaseBudget
        if (config.port != 8444 or not routes or config.provider_name not in {'anthropic','openai'}
                or any(bound.provider.provider_name != config.provider_name for bound in routes.values())):
            raise RuntimeError('first-case budget requires isolated routed Anthropic 8444')
        # Historical allowance remains visible but expired pricing can never
        # admit its dispatch. The independent pilot policy has its own validity.
        case_budget = CaseBudget(budget_path,
                                 allow_expired_readonly=bool(os.environ.get('AGROPIPE_PILOT_BUDGET_DB')))
    pilot_budget = None
    pilot_budget_path = os.environ.get('AGROPIPE_PILOT_BUDGET_DB')
    if config.port==8444 and config.provider_name=='openai':
        from .deployment_readiness import hold_reason,REASONS
        if (not pilot_budget_path or os.environ.get('AGROPIPE_COST_ACCOUNTING_MODE')!='production-v1'
            or hold_reason() not in REASONS or not routes
            or any(r.provider.provider_name!='openai' or r.provider.model_name!='gpt-5.6-sol' for r in routes.values())):raise RuntimeError('OpenAI production requires cumulative ledger and financial HOLD')
    if pilot_budget_path is not None:
        from .multi_case_budget import RoutedPilotBudget
        if (config.port != 8444 or not routes or config.provider_name not in {'anthropic','openai'}
                or not all(route.route.compatibility.job_protocol == '1.3'
                           for route in routes.values())):
            raise RuntimeError('pilot budget requires a scoped Anthropic pilot route on 8444')
        evidence_path = _absolute_path('AGROPIPE_PILOT_PRICING_EVIDENCE')
        pilot_budget = RoutedPilotBudget(
            pilot_budget_path, evidence_path,
            os.environ.get('AGROPIPE_PILOT_DECISION_SHA256', ''),
        )
    elif any(route.route.compatibility.job_protocol == '1.3'
             for route in routes.values()):
        raise RuntimeError('pilot route requires an independent persistent budget ledger')
    status = _safe_config_status(config, validated)
    if routes:
        status['routes'] = {key:value.route.readiness() for key,value in routes.items()}
    if case_budget is not None:
        status['first_case_budget'] = case_budget.snapshot()
    if pilot_budget is not None:
        status['pilot_budget'] = _pilot_readiness(pilot_budget)
    if args.action == "check-config":
        sys.stdout.buffer.write(canonical_json_bytes(status) + b"\n")
        return 0

    removed = _cleanup_stale_temporary(config.temporary_root)
    if removed:
        _metadata_log({"status": "stale_temporary_removed", "entries": removed})
    state_store = SQLiteBJobStore(config.database_path)
    state_store.initialize()
    recovered = state_store.recover_running(datetime.now(timezone.utc))
    if recovered:
        _metadata_log({"status": "recovered_ambiguous", "jobs": recovered})
    provider = _build_provider(config)
    _metadata_log({
        "status": "starting",
        "provider": provider.provider_name,
        "model": provider.model_name,
        "mock_delay_seconds": PROVIDERS[config.provider_name].mock_delay(config),
    })
    service = ServerBService(
        a_verification_keys=config.a_verification_keys,
        signing_key_id=config.signing_key_id,
        signing_secret=config.signing_secret,
        temporary_root=config.temporary_root,
        provider=provider,
        state_store=state_store,
        execution_profile_id=config.execution_profile,
        routes=routes, release=config.expected_release_sha,
        case_budget=case_budget,
        pilot_budget=pilot_budget,
        limits=config.limits,
        log_sink=_metadata_log,
        terminal_retention_days=_positive_int("AGROPIPE_B_TERMINAL_RETENTION_DAYS", 30),
        tombstone_retention_days=_positive_int("AGROPIPE_B_TOMBSTONE_RETENTION_DAYS", 90),
    )
    maintenance = service.maintenance()
    if any(maintenance.values()):
        _metadata_log({"status": "maintenance", **maintenance})
    application = BoundaryApplication(
        service,
        config.limits,
        diagnostics={
            "release": config.expected_release_sha,
            "protocols": dict(PROTOCOL_VERSIONS),
        },
        readiness_check=lambda: _routed_readiness(config, state_store, routes,
                                                  case_budget, pilot_budget),
    )
    server = create_mtls_server(
        host=config.host,
        port=config.port,
        application=application,
        server_certificate=config.tls_certificate,
        server_private_key=config.tls_private_key,
        client_ca_certificate=config.tls_client_ca,
    )
    lifecycle = getattr(pilot_budget, 'pricing_lifecycle', None)
    try:
        if lifecycle is not None:
            # Uses this service's existing UID/environment/credentials; no new
            # service or credential loader. check-config returned before here.
            lifecycle.start(key=os.environ.get('ANTHROPIC_API_KEY'))
        idle_timeout = _nonnegative_int("AGROPIPE_B_IDLE_SHUTDOWN_SECONDS", 0)
        if idle_timeout and not routes and not PROVIDERS[config.provider_name].idle_shutdown:
            raise RuntimeError("idle shutdown is allowed only for the scoped owner-test profile")
        serve_until_idle(server, idle_timeout_seconds=idle_timeout)
    finally:
        if lifecycle is not None:
            lifecycle.stop()
        server.server_close()
        _metadata_log({"status": "stopped", "reason": "idle_or_signal"})
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
