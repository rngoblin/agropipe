from __future__ import annotations

import ast
import base64
import json
import shutil
import socket
from dataclasses import replace
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace

import pytest
from PIL import Image

from llm_execution import ExecutionDisposition, ExecutionStatus, LLMExecutor, RetryPolicy
from llm_execution.openai_provider import (
    OPENAI_SDK_VERSION,
    OpenAIProvider,
    OpenAIProviderConfig,
    structured_output_schema,
)
from llm_execution.providers import HydratedMedia, ProviderStatus
from llm_execution.stages import build_request, hydrate_request
from server_boundary import b_service
from server_boundary.limits import BoundaryLimits
from server_boundary.server_b import ServerBService


ROOT = Path(__file__).resolve().parent.parent
FIXTURES = ROOT / "fixtures"
RECORDED = FIXTURES / "openai_adapter"
MODEL = "openai-test-model"


def _namespace(value):
    if isinstance(value, dict):
        return SimpleNamespace(**{key: _namespace(item) for key, item in value.items()})
    if isinstance(value, list):
        return [_namespace(item) for item in value]
    return value


def _recorded(name: str):
    return _namespace(json.loads((RECORDED / name).read_text(encoding="utf-8")))


def _usage():
    return SimpleNamespace(
        input_tokens=120,
        output_tokens=80,
        total_tokens=200,
        input_tokens_details=SimpleNamespace(cached_tokens=20),
    )


def _success(payload: dict, *, response_id: str = "resp_synthetic_success"):
    return SimpleNamespace(
        id=response_id,
        _request_id="req_synthetic_success",
        status="completed",
        model=MODEL,
        output_text=json.dumps(payload, ensure_ascii=False),
        output=[],
        usage=_usage(),
        error=None,
        incomplete_details=None,
    )


class _FakeResponses:
    def __init__(self, outcomes):
        self.outcomes = list(outcomes)
        self.calls = []

    def create(self, **kwargs):
        self.calls.append(kwargs)
        index = min(len(self.calls) - 1, len(self.outcomes) - 1)
        outcome = self.outcomes[index]
        if isinstance(outcome, BaseException):
            raise outcome
        return outcome


class _FakeClient:
    def __init__(self, *outcomes):
        self.responses = _FakeResponses(outcomes)
        self.options = []

    def with_options(self, **kwargs):
        self.options.append(kwargs)
        return self


class _SDKError(Exception):
    def __init__(self, *, status_code=None, code=None, request_id=None, body=None):
        super().__init__("synthetic secret-bearing provider detail")
        self.status_code = status_code
        self.code = code
        self.request_id = request_id
        self.body = body


class _PreSendError(ConnectionError):
    request_not_sent = True


def _config(**updates) -> OpenAIProviderConfig:
    values = {
        "api_key": None,
        "model": MODEL,
        "timeout_seconds": 90,
        "max_output_tokens": 12000,
    }
    values.update(updates)
    return OpenAIProviderConfig(**values)


def _write_jpeg(path: Path, color: tuple[int, int, int]) -> None:
    image = Image.new("RGB", (16, 16), color)
    image.save(path, "JPEG")


def _extraction_case(tmp_path: Path, name: str = "synthetic_extraction") -> Path:
    case_dir = tmp_path / name
    photos = case_dir / "photos"
    photos.mkdir(parents=True)
    (case_dir / "intake.md").write_text(
        "съёмка: 10.09.2026\nобращение: 10.09.2026\nтип: оценка_состояния\n",
        encoding="utf-8",
    )
    (case_dir / "voice.txt").write_text("Цель уборки – зерно.\n", encoding="utf-8")
    names = ("paper", "field", "row", "split", "ruler", "frame")
    for index, name in enumerate(names, start=1):
        _write_jpeg(photos / f"{name}.jpg", (index * 20, 40, 80))
    return case_dir


def _reasoning_case(tmp_path: Path, name: str = "synthetic_reasoning") -> Path:
    case_dir = tmp_path / name
    case_dir.mkdir(parents=True)
    mapping = {
        "extraction_kukuruza_zerno.json": "extraction.json",
        "r09/score_kukuruza_zerno.json": "score.json",
        "cropcalc_kukuruza_zerno.json": "cropcalc.json",
    }
    for source, target in mapping.items():
        shutil.copy2(FIXTURES / source, case_dir / target)
    return case_dir


def _payload(name: str) -> dict:
    return json.loads((FIXTURES / name).read_text(encoding="utf-8"))


def _provider(outcome, **config_updates):
    client = _FakeClient(outcome)
    return OpenAIProvider(_config(**config_updates), client=client), client


def _assert_strict_objects(node):
    if isinstance(node, dict):
        if isinstance(node.get("properties"), dict):
            assert node["additionalProperties"] is False
            assert node["required"] == list(node["properties"])
        assert "default" not in node
        assert "ge" not in node
        assert "le" not in node
        for value in node.values():
            _assert_strict_objects(value)
    elif isinstance(node, list):
        for value in node:
            _assert_strict_objects(value)


@pytest.mark.fast
def test_dependency_isolation_and_exact_sdk_pin():
    base = (ROOT / "requirements-server-b.txt").read_text(encoding="utf-8").casefold()
    optional = (ROOT / "requirements-server-b-openai.txt").read_text(encoding="utf-8")
    server_a = (ROOT / "requirements-server-a.txt").read_text(encoding="utf-8").casefold()
    assert "openai" not in base
    assert "openai" not in server_a
    assert "-r requirements-server-b.txt" in optional
    assert f"openai=={OPENAI_SDK_VERSION}" in optional
    assert ">=" not in next(line for line in optional.splitlines() if line.startswith("openai"))


@pytest.mark.fast
def test_runtime_openai_occurrences_are_confined_to_server_b_adapter_and_config():
    allowed = {
        Path("evals/live_openai.py"),
        Path("llm_execution/openai_provider.py"),
        Path("server_boundary/b_service.py"),
        Path("server_boundary/openai_financial.py"),
        Path("server_boundary/b_routes.py"),  # B-only catalog resolves credential references.
        Path("deploy/server-b/one_job_guard.py"),  # B-only operator endpoint guard; no SDK import.
    }
    markers = ("OPENAI_API_KEY", "api.openai.com", "OpenAI(", "AsyncOpenAI(", "responses.create")
    for path in ROOT.rglob("*.py"):
        relative = path.relative_to(ROOT)
        if relative.parts[0] in {"tests", ".venv", "build"}:
            continue
        source = path.read_text(encoding="utf-8")
        if any(marker in source for marker in markers):
            assert relative in allowed, relative
        tree = ast.parse(source)
        imports = {
            alias.name.split(".", 1)[0]
            for node in ast.walk(tree)
            if isinstance(node, ast.Import)
            for alias in node.names
        }
        imports.update(
            node.module.split(".", 1)[0]
            for node in ast.walk(tree)
            if isinstance(node, ast.ImportFrom) and node.module
        )
        if "openai" in imports:
            assert relative == Path("llm_execution/openai_provider.py")


@pytest.mark.fast
def test_provider_selection_accepts_only_mock_or_openai(monkeypatch):
    monkeypatch.setenv("AGROPIPE_B_PROVIDER", "mock")
    assert b_service._provider_name() == "mock"
    monkeypatch.setenv("AGROPIPE_B_PROVIDER", "openai")
    assert b_service._provider_name() == "openai"
    monkeypatch.setenv("AGROPIPE_B_PROVIDER", "fallback")
    with pytest.raises(RuntimeError, match="unsupported"):
        b_service._provider_name()


@pytest.mark.fast
def test_mock_config_needs_no_openai_key_or_sdk(monkeypatch):
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    assert b_service.PROVIDERS["mock"].load_config(BoundaryLimits()) is None


@pytest.mark.fast
def test_openai_config_missing_key_fails_closed(monkeypatch):
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    monkeypatch.setenv("AGROPIPE_B_OPENAI_MODEL", MODEL)
    with pytest.raises(RuntimeError, match="OPENAI_API_KEY"):
        b_service.PROVIDERS["openai"].load_config(BoundaryLimits())


@pytest.mark.fast
def test_openai_check_config_requires_sdk_without_network(tmp_path, monkeypatch):
    config = b_service.RuntimeConfig(
        limits=BoundaryLimits(),
        environment_file=tmp_path / "env",
        hmac_file=tmp_path / "hmac",
        temporary_root=tmp_path / "tmp",
        database_path=tmp_path / "db.sqlite3",
        tls_certificate=tmp_path / "cert",
        tls_private_key=tmp_path / "key",
        tls_server_ca=tmp_path / "ca",
        tls_client_ca=tmp_path / "ca",
        tls_server_name="localhost",
        a_verification_keys={"test": b"a" * 32},
        signing_key_id="test",
        signing_secret=b"b" * 32,
        provider_name="openai",
        mock_delay_seconds=0,
        host="127.0.0.1",
        port=8443,
        release_manifest=tmp_path / "release.json",
        expected_release_sha="a" * 40,
        minimum_free_bytes=1,
        require_ntp_sync=False,
        certificate_warning_days=30,
        certificate_critical_days=7,
        provider_config=replace(_config(), api_key="not-a-key-test-sentinel"),
    )
    monkeypatch.setattr(b_service.importlib.util, "find_spec", lambda name: None)
    with pytest.raises(RuntimeError, match="SDK is not installed"):
        b_service._validate_provider_config(config)

    monkeypatch.setattr(b_service.importlib.util, "find_spec", lambda name: object())
    monkeypatch.setattr(b_service.importlib.metadata, "version", lambda name: "0.0.0")
    with pytest.raises(RuntimeError, match="does not match the pinned profile"):
        b_service._validate_provider_config(config)


@pytest.mark.fast
def test_openai_timeout_requires_outer_margin(monkeypatch):
    limits = BoundaryLimits(max_provider_timeout_seconds=100, execution_timeout_seconds=104)
    with pytest.raises(RuntimeError, match="outer margin"):
        b_service.PROVIDERS["openai"].load_config(limits)


@pytest.mark.fast
@pytest.mark.parametrize("stage", ["extraction", "reasoning"])
def test_structured_output_schema_uses_current_domain_model(stage):
    schema = structured_output_schema(stage)
    expected_id = "agro.extraction/v2.0" if stage == "extraction" else "agro.reasoning/v2.0"
    assert schema["properties"]["schema"]["const"] == expected_id
    _assert_strict_objects(schema)


@pytest.mark.fast
def test_request_uses_responses_api_store_false_and_exact_prompt(tmp_path):
    case_dir = _extraction_case(tmp_path)
    request = build_request("extraction", case_dir)
    inputs = hydrate_request(request, case_dir)
    provider, client = _provider(_success(_payload("extraction_kukuruza_zerno.json")))

    response = provider.execute(request, inputs)

    outgoing = client.responses.calls[0]
    assert response.status == ProviderStatus.SUCCESS
    assert outgoing["model"] == MODEL
    assert outgoing["store"] is False
    assert outgoing["stream"] is False
    assert outgoing["instructions"] == inputs.prompt_text
    assert outgoing["text"]["format"]["type"] == "json_schema"
    assert outgoing["text"]["format"]["strict"] is True
    assert "messages" not in outgoing
    assert response.model == MODEL
    assert response.sanitized_response["requested_model"] == MODEL
    assert response.sanitized_response["returned_model"] == MODEL
    assert response.sanitized_response["model_match"] is True


@pytest.mark.fast
def test_multimodal_images_are_jpeg_data_urls_in_canonical_order(tmp_path):
    case_dir = _extraction_case(tmp_path)
    request = build_request("extraction", case_dir)
    inputs = hydrate_request(request, case_dir)
    provider, client = _provider(_success(_payload("extraction_kukuruza_zerno.json")))

    provider.execute(request, inputs)

    blocks = client.responses.calls[0]["input"][0]["content"]
    images = [block for block in blocks if block["type"] == "input_image"]
    assert len(images) == len(inputs.ordered_media)
    decoded = [base64.b64decode(block["image_url"].split(",", 1)[1]) for block in images]
    assert decoded == [item.content for item in inputs.ordered_media]
    assert all(block["image_url"].startswith("data:image/jpeg;base64,") for block in images)
    references = [
        block["text"]
        for block in blocks
        if block["type"] == "input_text" and block["text"].startswith("<image ")
    ]
    assert references == [
        f'<image position="{item.position}" file="{Path(item.relative_path).name}">'
        for item in inputs.ordered_media
    ]
    for image in images:
        index = blocks.index(image)
        assert blocks[index - 1]["text"] in references


@pytest.mark.fast
def test_provider_does_not_forward_case_identity_paths_or_original_filenames(tmp_path):
    case_dir = _extraction_case(tmp_path, "SECRET_CLIENT_123")
    request = build_request("extraction", case_dir)
    inputs = hydrate_request(request, case_dir)
    first = replace(inputs.ordered_media[0], relative_path="private/Original Client Name.jpg")
    inputs = replace(inputs, ordered_media=(first, *inputs.ordered_media[1:]))
    provider, client = _provider(_success(_payload("extraction_kukuruza_zerno.json")))

    response = provider.execute(request, inputs)

    assert response.status == ProviderStatus.PROVIDER_ERROR
    assert response.error_category == "provider_input_rejected"
    assert provider.calls == 0
    assert client.responses.calls == []


@pytest.mark.fast
def test_provider_labels_unknown_sanitized_slot_with_canonical_media_name(tmp_path):
    case_dir = _extraction_case(tmp_path)
    (case_dir / "photos" / "paper.jpg").rename(case_dir / "photos" / "media_001.jpg")
    request = build_request("extraction", case_dir)
    inputs = hydrate_request(request, case_dir)
    provider, client = _provider(_success(_payload("extraction_kukuruza_zerno.json")))

    provider.execute(request, inputs)

    blocks = client.responses.calls[0]["input"][0]["content"]
    assert any(
        block.get("text") == '<image position="6" file="media_001.jpg">'
        for block in blocks
    )


@pytest.mark.fast
def test_reasoning_request_contains_provider_neutral_artifacts_and_no_images(tmp_path):
    case_dir = _reasoning_case(tmp_path)
    request = build_request("reasoning", case_dir)
    inputs = hydrate_request(request, case_dir)
    provider, client = _provider(_success(_payload("reasoning_kukuruza_zerno.json")))

    provider.execute(request, inputs)

    blocks = client.responses.calls[0]["input"][0]["content"]
    text = "\n".join(block["text"] for block in blocks)
    assert [item.role for item in inputs.artifacts] == ["extraction", "score", "cropcalc", "refbook"]
    assert "role=\"extraction\"" in text
    assert "role=\"score\"" in text
    assert "role=\"cropcalc\"" in text
    assert "role=\"refbook\"" in text
    assert not [block for block in blocks if block["type"] == "input_image"]


@pytest.mark.integration
def test_fake_extraction_passes_existing_structural_and_semantic_validation(tmp_path):
    case_dir = _extraction_case(tmp_path)
    request = build_request("extraction", case_dir)
    provider, _ = _provider(_success(_payload("extraction_kukuruza_zerno.json")))

    result = LLMExecutor(provider).execute(request, case_dir)

    assert result.status == ExecutionStatus.SUCCESS
    assert result.validation.structural.value == "passed"
    assert result.validation.semantic.value == "passed"
    assert result.provenance.provider == "openai"
    assert result.provenance.prompt_hash == request.prompt_hash
    assert result.provenance.input_manifest_hash == request.input_manifest_hash
    assert result.provenance.provider_request_id == "req_synthetic_success"


@pytest.mark.integration
def test_fake_reasoning_passes_existing_structural_and_semantic_validation(tmp_path):
    case_dir = _reasoning_case(tmp_path)
    request = build_request("reasoning", case_dir)
    provider, _ = _provider(_success(_payload("reasoning_kukuruza_zerno.json")))

    result = LLMExecutor(provider).execute(request, case_dir)

    assert result.status == ExecutionStatus.SUCCESS
    assert result.validation.structural.value == "passed"
    assert result.validation.semantic.value == "passed"
    assert result.accepted_artifact_reference == "reasoning.json"


@pytest.mark.integration
def test_schema_invalid_json_is_rejected_by_existing_structural_validator(tmp_path):
    case_dir = _extraction_case(tmp_path)
    request = build_request("extraction", case_dir)
    payload = _payload("extraction_kukuruza_zerno.json")
    payload.pop("schema")
    provider, _ = _provider(_success(payload))

    result = LLMExecutor(provider).execute(request, case_dir)

    assert result.status == ExecutionStatus.INVALID_OUTPUT
    assert result.error_category == "structural_validation"
    assert not (case_dir / "extraction.json").exists()


@pytest.mark.integration
def test_semantic_invalid_json_is_rejected_by_existing_semantic_checker(tmp_path):
    case_dir = _extraction_case(tmp_path)
    request = build_request("extraction", case_dir)
    payload = _payload("extraction_kukuruza_zerno.json")
    payload["followup_question"] = "Уточните данные " + "очень " * 35 + "?"
    provider, _ = _provider(_success(payload))

    result = LLMExecutor(provider).execute(request, case_dir)

    assert result.status == ExecutionStatus.INVALID_OUTPUT
    assert result.error_category == "semantic_validation"
    assert not (case_dir / "extraction.json").exists()


@pytest.mark.integration
def test_malformed_json_is_not_repaired_or_published(tmp_path):
    case_dir = _extraction_case(tmp_path)
    request = build_request("extraction", case_dir)
    provider, _ = _provider(_success({}))
    provider._client.responses.outcomes[0].output_text = "{invalid"

    result = LLMExecutor(provider).execute(request, case_dir)

    assert result.status == ExecutionStatus.INVALID_OUTPUT
    assert result.error_category == "invalid_json"
    assert not (case_dir / "extraction.json").exists()


@pytest.mark.integration
@pytest.mark.parametrize(
    ("returned_model", "persisted_model"),
    (
        ("gpt-5.6-terra", "gpt-5.6-terra"),
        (None, None),
        ("malformed model value", None),
    ),
)
def test_returned_model_is_exact_and_never_substituted(
    tmp_path,
    returned_model,
    persisted_model,
):
    case_dir = _extraction_case(tmp_path)
    request = build_request("extraction", case_dir)
    raw = _success(_payload("extraction_kukuruza_zerno.json"))
    raw.model = returned_model
    provider, _ = _provider(raw)

    result = LLMExecutor(provider).execute(request, case_dir)

    assert result.status == ExecutionStatus.PROVIDER_ERROR
    assert result.execution_disposition == ExecutionDisposition.TERMINAL
    assert result.error_category == "provider_model_mismatch"
    assert not (case_dir / "extraction.json").exists()
    stored_path = next(case_dir.glob("llm_attempts/*/attempts/*/provider_response.json"))
    stored = json.loads(stored_path.read_text(encoding="utf-8"))
    evidence = stored["sanitized_response"]
    assert evidence["requested_model"] == MODEL
    assert evidence["returned_model"] == persisted_model
    assert evidence["model_match"] is False
    assert stored["model"] == (persisted_model or "unavailable")


@pytest.mark.fast
def test_refusal_is_normalized_without_raw_refusal_text(tmp_path):
    case_dir = _extraction_case(tmp_path)
    request = build_request("extraction", case_dir)
    provider, _ = _provider(_recorded("refusal.json"))

    response = provider.execute(request, hydrate_request(request, case_dir))

    assert response.status == ProviderStatus.REFUSAL
    assert response.execution_disposition == ExecutionDisposition.TERMINAL
    assert response.error_category == "provider_refusal"
    assert "synthetic refusal text" not in json.dumps(response.sanitized_response)


@pytest.mark.fast
@pytest.mark.parametrize(
    ("error", "category"),
    [
        (_SDKError(status_code=401, request_id="req_auth"), "authentication_failure"),
        (_SDKError(status_code=404, request_id="req_model"), "permission_or_model_unavailable"),
    ],
)
def test_auth_and_model_errors_are_terminal(error, category, tmp_path):
    case_dir = _extraction_case(tmp_path)
    request = build_request("extraction", case_dir)
    provider, _ = _provider(error)

    response = provider.execute(request, hydrate_request(request, case_dir))

    assert response.status == ProviderStatus.PROVIDER_ERROR
    assert response.execution_disposition == ExecutionDisposition.TERMINAL
    assert response.error_category == category
    assert "secret-bearing" not in response.error_message


@pytest.mark.integration
def test_rate_limit_is_safe_retryable_and_owned_by_executor(tmp_path):
    case_dir = _extraction_case(tmp_path)
    request = build_request("extraction", case_dir)
    client = _FakeClient(
        _SDKError(status_code=429, code="rate_limit_exceeded"),
        _success(_payload("extraction_kukuruza_zerno.json")),
    )
    provider = OpenAIProvider(_config(), client=client)

    result = LLMExecutor(provider, RetryPolicy(max_attempts=2)).execute(request, case_dir)

    assert result.status == ExecutionStatus.SUCCESS
    assert provider.calls == 2
    assert len(client.responses.calls) == 2


@pytest.mark.integration
def test_usage_bearing_failed_rate_limit_is_ambiguous_and_never_retried(tmp_path):
    case_dir = _extraction_case(tmp_path)
    request = build_request("extraction", case_dir)
    failed = SimpleNamespace(
        id="resp_generated_rate_limit",
        _request_id="req_generated_rate_limit",
        status="failed",
        model=MODEL,
        output_text=None,
        output=[],
        usage=_usage(),
        error=SimpleNamespace(code="rate_limit_exceeded"),
        incomplete_details=None,
    )
    client = _FakeClient(
        failed,
        _success(_payload("extraction_kukuruza_zerno.json")),
    )
    provider = OpenAIProvider(_config(), client=client)

    result = LLMExecutor(provider, RetryPolicy(max_attempts=2)).execute(request, case_dir)

    assert result.status == ExecutionStatus.AMBIGUOUS
    assert result.execution_disposition == ExecutionDisposition.AMBIGUOUS
    assert result.error_category == "ambiguous_rate_limit_after_generation"
    assert result.provenance.usage.output_tokens == 80
    assert provider.calls == 1
    assert len(client.responses.calls) == 1


@pytest.mark.integration
def test_partial_output_failed_rate_limit_is_ambiguous_and_never_retried(tmp_path):
    case_dir = _extraction_case(tmp_path)
    request = build_request("extraction", case_dir)
    failed = SimpleNamespace(
        id="resp_partial_rate_limit",
        _request_id="req_partial_rate_limit",
        status="failed",
        model=MODEL,
        output_text="partial generated output",
        output=[],
        usage=None,
        error=SimpleNamespace(code="rate_limit_exceeded"),
        incomplete_details=None,
    )
    client = _FakeClient(failed, _success(_payload("extraction_kukuruza_zerno.json")))
    provider = OpenAIProvider(_config(), client=client)

    result = LLMExecutor(provider, RetryPolicy(max_attempts=2)).execute(request, case_dir)

    assert result.status == ExecutionStatus.AMBIGUOUS
    assert result.error_category == "ambiguous_rate_limit_after_generation"
    assert provider.calls == 1
    assert len(client.responses.calls) == 1


@pytest.mark.integration
@pytest.mark.parametrize("error_code", ("rate_limit_exceeded", "insufficient_quota"))
def test_usage_bearing_rate_limit_exception_is_ambiguous_and_never_retried(
    tmp_path,
    error_code,
):
    case_dir = _extraction_case(tmp_path)
    request = build_request("extraction", case_dir)
    client = _FakeClient(
        _SDKError(
            status_code=429,
            code=error_code,
            body={"error": {"usage": {"output_tokens": 5}}},
        ),
        _success(_payload("extraction_kukuruza_zerno.json")),
    )
    provider = OpenAIProvider(_config(), client=client)

    result = LLMExecutor(provider, RetryPolicy(max_attempts=2)).execute(request, case_dir)

    assert result.status == ExecutionStatus.AMBIGUOUS
    assert result.error_category == "ambiguous_rate_limit_after_generation"
    assert provider.calls == 1
    assert len(client.responses.calls) == 1


@pytest.mark.fast
def test_quota_limit_is_terminal_not_retryable(tmp_path):
    case_dir = _extraction_case(tmp_path)
    request = build_request("extraction", case_dir)
    provider, _ = _provider(_SDKError(status_code=429, code="insufficient_quota"))
    response = provider.execute(request, hydrate_request(request, case_dir))
    assert response.execution_disposition == ExecutionDisposition.TERMINAL
    assert response.error_category == "provider_quota_unavailable"


@pytest.mark.integration
@pytest.mark.parametrize(
    ("error", "category"),
    [
        (TimeoutError("synthetic timeout"), "ambiguous_provider_timeout"),
        (ConnectionResetError("synthetic reset"), "ambiguous_connection_failure"),
        (_SDKError(status_code=500, request_id="req_5xx"), "ambiguous_provider_5xx"),
    ],
)
def test_post_dispatch_failures_are_ambiguous_and_never_retried(error, category, tmp_path):
    case_dir = _extraction_case(tmp_path)
    request = build_request("extraction", case_dir)
    client = _FakeClient(error, _success(_payload("extraction_kukuruza_zerno.json")))
    provider = OpenAIProvider(_config(), client=client)

    result = LLMExecutor(provider, RetryPolicy(max_attempts=2)).execute(request, case_dir)

    assert result.status == ExecutionStatus.AMBIGUOUS
    assert result.execution_disposition == ExecutionDisposition.AMBIGUOUS
    assert result.error_category == category
    assert provider.calls == 1
    assert len(client.responses.calls) == 1


@pytest.mark.integration
def test_proven_no_send_connect_failure_can_be_retried(tmp_path):
    case_dir = _extraction_case(tmp_path)
    request = build_request("extraction", case_dir)
    client = _FakeClient(
        _PreSendError("synthetic pre-send"),
        _success(_payload("extraction_kukuruza_zerno.json")),
    )
    provider = OpenAIProvider(_config(), client=client)
    result = LLMExecutor(provider, RetryPolicy(max_attempts=2)).execute(request, case_dir)
    assert result.status == ExecutionStatus.SUCCESS
    assert provider.calls == 2


@pytest.mark.fast
def test_truncation_is_terminal_and_preserves_usage(tmp_path):
    case_dir = _extraction_case(tmp_path)
    request = build_request("extraction", case_dir)
    provider, _ = _provider(_recorded("incomplete.json"))

    response = provider.execute(request, hydrate_request(request, case_dir))

    assert response.status == ProviderStatus.TRUNCATED
    assert response.execution_disposition == ExecutionDisposition.TERMINAL
    assert response.error_category == "output_incomplete"
    assert response.usage.input_tokens == 21
    assert response.usage.cached_input_tokens == 4


@pytest.mark.fast
def test_content_filter_is_policy_block_not_truncation(tmp_path):
    case_dir = _extraction_case(tmp_path)
    request = build_request("extraction", case_dir)
    provider, _ = _provider(_recorded("policy_block.json"))
    response = provider.execute(request, hydrate_request(request, case_dir))
    assert response.status == ProviderStatus.PROVIDER_ERROR
    assert response.execution_disposition == ExecutionDisposition.TERMINAL
    assert response.error_category == "content_policy_block"


@pytest.mark.fast
def test_completed_response_without_output_is_malformed_and_terminal(tmp_path):
    case_dir = _extraction_case(tmp_path)
    request = build_request("extraction", case_dir)
    malformed = SimpleNamespace(status="completed", id="resp_empty", model=MODEL, output=[], usage=None)
    provider, _ = _provider(malformed)
    response = provider.execute(request, hydrate_request(request, case_dir))
    assert response.status == ProviderStatus.PROVIDER_ERROR
    assert response.execution_disposition == ExecutionDisposition.TERMINAL
    assert response.error_category == "malformed_provider_response"


@pytest.mark.integration
def test_usage_and_provider_request_id_reach_provider_neutral_provenance(tmp_path):
    case_dir = _extraction_case(tmp_path)
    request = build_request("extraction", case_dir)
    provider, _ = _provider(_success(_payload("extraction_kukuruza_zerno.json")))
    result = LLMExecutor(provider).execute(request, case_dir)
    assert result.provenance.provider_request_id == "req_synthetic_success"
    assert result.provenance.usage.input_tokens == 120
    assert result.provenance.usage.output_tokens == 80
    assert result.provenance.usage.cached_input_tokens == 20

    remote = ServerBService._build_result(
        SimpleNamespace(stage=SimpleNamespace(value="extraction"),
            job_id="job_" + "a" * 32,
            correlation_id="corr_" + "b" * 32,
            request_checksum="sha256:" + "c" * 64,
        ),
        result,
        datetime.now(timezone.utc),
    )
    assert remote.provenance.provider_request_id == "req_synthetic_success"
    assert remote.provenance.usage.cached_input_tokens == 20


@pytest.mark.fast
def test_sdk_retries_are_disabled_per_call(tmp_path):
    case_dir = _extraction_case(tmp_path)
    request = build_request("extraction", case_dir)
    provider, client = _provider(_success(_payload("extraction_kukuruza_zerno.json")))
    provider.execute(request, hydrate_request(request, case_dir))
    assert client.options == [{"timeout": 90, "max_retries": 0}]
    assert len(client.responses.calls) == 1


@pytest.mark.fast
def test_non_jpeg_or_non_reencoded_media_is_rejected_before_sdk_call(tmp_path):
    case_dir = _extraction_case(tmp_path)
    request = build_request("extraction", case_dir)
    inputs = hydrate_request(request, case_dir)
    invalid = HydratedMedia(
        position=1,
        relative_path="raw.png",
        media_type="image/png",
        content=b"raw client bytes",
    )
    inputs = replace(inputs, ordered_media=(invalid, *inputs.ordered_media[1:]))
    provider, client = _provider(_success(_payload("extraction_kukuruza_zerno.json")))
    response = provider.execute(request, inputs)
    assert response.error_category == "provider_input_rejected"
    assert provider.calls == 0
    assert client.responses.calls == []


@pytest.mark.fast
def test_adapter_with_fake_client_never_uses_dns_or_network(tmp_path, monkeypatch):
    case_dir = _extraction_case(tmp_path)
    request = build_request("extraction", case_dir)
    inputs = hydrate_request(request, case_dir)
    provider, client = _provider(_success(_payload("extraction_kukuruza_zerno.json")))

    def blocked(*args, **kwargs):
        raise AssertionError("external network access attempted")

    monkeypatch.setattr(socket, "socket", blocked)
    monkeypatch.setattr(socket, "create_connection", blocked)
    response = provider.execute(request, inputs)
    assert response.status == ProviderStatus.SUCCESS
    assert len(client.responses.calls) == 1


@pytest.mark.fast
def test_request_timeout_and_output_limit_are_bounded_by_b_config(tmp_path):
    case_dir = _extraction_case(tmp_path)
    request = build_request("extraction", case_dir)
    provider, client = _provider(
        _success(_payload("extraction_kukuruza_zerno.json")),
        timeout_seconds=60,
        max_output_tokens=4000,
    )
    provider.execute(request, hydrate_request(request, case_dir))
    assert client.options[0]["timeout"] == 60
    assert client.responses.calls[0]["max_output_tokens"] == 4000


@pytest.mark.fast
def test_generation_settings_are_explicit_not_hardcoded(tmp_path):
    case_dir = _extraction_case(tmp_path)
    request = build_request("extraction", case_dir)
    provider, client = _provider(
        _success(_payload("extraction_kukuruza_zerno.json")),
        reasoning_effort="medium",
        temperature=0.2,
    )
    provider.execute(request, hydrate_request(request, case_dir))
    outgoing = client.responses.calls[0]
    assert outgoing["reasoning"] == {"effort": "medium"}
    assert outgoing["temperature"] == 0.2


@pytest.mark.fast
def test_default_generation_omits_model_specific_temperature_and_reasoning(tmp_path):
    case_dir = _extraction_case(tmp_path)
    request = build_request("extraction", case_dir)
    provider, client = _provider(_success(_payload("extraction_kukuruza_zerno.json")))
    provider.execute(request, hydrate_request(request, case_dir))
    outgoing = client.responses.calls[0]
    assert "reasoning" not in outgoing
    assert "temperature" not in outgoing


@pytest.mark.fast
@pytest.mark.parametrize('payload',[
    {'usage': {'input_tokens':120,'output_tokens':80,'total_tokens':200}},
    {'output': [{'type':'message','content':[{'type':'output_text','text':'PRIVATE_ERROR_OUTPUT'}]}]},
])
def test_sdk_nested_error_body_keeps_full_http_generation_evidence(tmp_path,payload):
    error=_SDKError(status_code=429,code='rate_limit_exceeded',body={'message':'PRIVATE_ERROR_DETAIL'})
    error.response=SimpleNamespace(json=lambda:{'error':error.body,**payload})
    provider,client=_provider(error)
    case=_extraction_case(tmp_path)
    request=build_request('extraction',case)
    result=provider.execute(request,hydrate_request(request,case))
    assert result.execution_disposition==ExecutionDisposition.AMBIGUOUS
    assert result.error_category=='ambiguous_rate_limit_after_generation'
    assert len(client.responses.calls)==1
    assert 'PRIVATE_ERROR' not in result.model_dump_json()
    if 'usage' in payload:
        assert result.usage.canonical.output_total_tokens==80


@pytest.mark.fast
@pytest.mark.parametrize('invalid_json',[False,True])
def test_http_exception_payload_falls_back_without_leaking_text(tmp_path,invalid_json):
    error=_SDKError(status_code=429,code='rate_limit_exceeded',body={'usage':{'input_tokens':1,'output_tokens':2,'total_tokens':3}})
    def http_json():
        if invalid_json: raise ValueError('PRIVATE_HTTP_ERROR')
        return 'PRIVATE_HTTP_ERROR'
    error.response=SimpleNamespace(json=http_json)
    provider,_=_provider(error)
    case=_extraction_case(tmp_path)
    request=build_request('extraction',case)
    result=provider.execute(request,hydrate_request(request,case))
    assert result.execution_disposition==ExecutionDisposition.AMBIGUOUS
    assert result.usage.canonical.output_total_tokens==2
    assert 'PRIVATE_HTTP_ERROR' not in result.model_dump_json()
