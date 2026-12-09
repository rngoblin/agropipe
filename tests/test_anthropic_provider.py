from __future__ import annotations

import base64
import json
import shutil
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace

import pytest
from PIL import Image

from llm_execution import ExecutionDisposition
from llm_execution.anthropic_provider import (
    ANTHROPIC_SDK_VERSION,
    AnthropicProvider,
    AnthropicProviderConfig,
    AnthropicStageGeneration,
)
from llm_execution.providers import ProviderStatus
from llm_execution.stages import build_request, hydrate_request


ROOT = Path(__file__).resolve().parent.parent
FIXTURES = ROOT / "fixtures"
MODEL = "claude-test-model"
SECRET_KEY = "sk-ant-test-sentinel-never-logged"


def _usage(**updates):
    values = {
        "input_tokens": 120,
        "output_tokens": 80,
        "cache_read_input_tokens": 20,
        "cache_creation_input_tokens": 0,
    }
    values.update(updates)
    return SimpleNamespace(**values)


def _success(payload: dict, *, stop_reason: str = "end_turn"):
    return SimpleNamespace(
        id="msg_synthetic_success",
        _request_id="req_synthetic_success",
        type="message",
        role="assistant",
        model=MODEL,
        stop_reason=stop_reason,
        stop_details=None,
        content=[SimpleNamespace(type="text", text=json.dumps(payload, ensure_ascii=False))],
        usage=_usage(),
    )


class _FakeMessages:
    def __init__(self, outcomes):
        self.outcomes = list(outcomes)
        self.calls = []

    def create(self, **kwargs):
        self.calls.append(kwargs)
        outcome = self.outcomes[min(len(self.calls) - 1, len(self.outcomes) - 1)]
        if isinstance(outcome, BaseException):
            raise outcome
        return outcome


class _FakeClient:
    def __init__(self, *outcomes):
        self.messages = _FakeMessages(outcomes)
        self.options = []

    def with_options(self, **kwargs):
        self.options.append(kwargs)
        return self


class _SDKError(Exception):
    """Ошибка SDK несёт сообщение провайдера, которое нельзя сохранять."""

    def __init__(self, *, status_code=None, type=None, request_id=None, body=None):
        super().__init__(
            "synthetic provider detail: поле у обочины, хозяйство Кургансемена, "
            f"key={SECRET_KEY}"
        )
        self.status_code = status_code
        self.type = type
        self.request_id = request_id
        self.body = body


class _PreSendError(ConnectionError):
    request_not_sent = True


def _stage_generation():
    # Замер 2026-09-16: у проходов разные аппетиты, общего значения нет.
    return {
        "extraction": AnthropicStageGeneration(max_output_tokens=16000, effort="low"),
        "reasoning": AnthropicStageGeneration(max_output_tokens=48000, effort="high"),
    }


def _config(**updates) -> AnthropicProviderConfig:
    values = {
        "api_key": SECRET_KEY,
        "model": MODEL,
        "timeout_seconds": 90,
        "max_output_tokens": 48000,
        "stage_generation": _stage_generation(),
    }
    values.update(updates)
    return AnthropicProviderConfig(**values)


def _write_jpeg(path: Path, color: tuple[int, int, int]) -> None:
    Image.new("RGB", (16, 16), color).save(path, "JPEG")


def _extraction_case(tmp_path: Path, name: str = "synthetic_extraction") -> Path:
    case_dir = tmp_path / name
    photos = case_dir / "photos"
    photos.mkdir(parents=True)
    (case_dir / "intake.md").write_text(
        "съёмка: 10.09.2026\nобращение: 10.09.2026\nтип: оценка_состояния\n",
        encoding="utf-8",
    )
    (case_dir / "voice.txt").write_text("Цель уборки – зерно.\n", encoding="utf-8")
    for index, stem in enumerate(("paper", "field", "row", "split", "ruler", "frame"), 1):
        _write_jpeg(photos / f"{stem}.jpg", (index * 20, 40, 80))
    return case_dir


def _reasoning_case(tmp_path: Path, name: str = "synthetic_reasoning") -> Path:
    case_dir = tmp_path / name
    case_dir.mkdir(parents=True)
    for source, target in (
        ("extraction_kukuruza_zerno.json", "extraction.json"),
        ("r09/score_kukuruza_zerno.json", "score.json"),
        ("cropcalc_kukuruza_zerno.json", "cropcalc.json"),
    ):
        shutil.copy2(FIXTURES / source, case_dir / target)
    return case_dir


def _payload(name: str) -> dict:
    return json.loads((FIXTURES / name).read_text(encoding="utf-8"))


def _run(tmp_path, outcome, *, stage: str = "extraction", **config_updates):
    case_dir = (
        _extraction_case(tmp_path) if stage == "extraction" else _reasoning_case(tmp_path)
    )
    request = build_request(stage, case_dir)
    inputs = hydrate_request(request, case_dir)
    client = _FakeClient(outcome)
    provider = AnthropicProvider(_config(**config_updates), client=client)
    return provider.execute(request, inputs), provider, client, inputs


@pytest.mark.fast
def test_dependency_isolation_and_exact_sdk_pin():
    base = (ROOT / "requirements-server-b.txt").read_text(encoding="utf-8").casefold()
    optional = (ROOT / "requirements-server-b-anthropic.txt").read_text(encoding="utf-8")
    server_a = (ROOT / "requirements-server-a.txt").read_text(encoding="utf-8").casefold()
    assert "anthropic" not in base
    assert "anthropic" not in server_a
    assert "-r requirements-server-b.txt" in optional
    assert f"anthropic=={ANTHROPIC_SDK_VERSION}" in optional
    pinned = next(line for line in optional.splitlines() if line.startswith("anthropic"))
    assert ">=" not in pinned


@pytest.mark.fast
def test_request_is_a_messages_call_with_system_prompt_and_no_schema(tmp_path):
    response, _provider, client, inputs = _run(
        tmp_path, _success(_payload("extraction_kukuruza_zerno.json"))
    )

    outgoing = client.messages.calls[0]
    assert response.status == ProviderStatus.SUCCESS
    assert outgoing["model"] == MODEL
    assert outgoing["system"] == inputs.prompt_text
    assert [message["role"] for message in outgoing["messages"]] == ["user"]
    assert outgoing["thinking"] == {"type": "adaptive"}
    # Структурированный вывод не используется: схемы не компилируются в грамматику,
    # контракт держат структурные валидаторы после ответа.
    assert "format" not in outgoing.get("output_config", {})
    for absent in ("tools", "tool_choice", "temperature", "top_p", "top_k", "instructions"):
        assert absent not in outgoing


@pytest.mark.fast
@pytest.mark.parametrize(
    ("stage", "expected_tokens", "expected_effort"),
    (("extraction", 16000, "low"), ("reasoning", 48000, "high")),
)
def test_ceiling_and_effort_come_from_config_per_stage(
    tmp_path, stage, expected_tokens, expected_effort
):
    _response, _provider, client, _inputs = _run(
        tmp_path,
        _success(_payload(f"{stage}_kukuruza_zerno.json")),
        stage=stage,
    )

    outgoing = client.messages.calls[0]
    assert outgoing["max_tokens"] == expected_tokens
    assert outgoing["output_config"]["effort"] == expected_effort
    assert "max_output_tokens" not in outgoing


@pytest.mark.fast
def test_images_are_base64_source_blocks_in_canonical_order(tmp_path):
    _response, _provider, client, inputs = _run(
        tmp_path, _success(_payload("extraction_kukuruza_zerno.json"))
    )

    blocks = client.messages.calls[0]["messages"][0]["content"]
    images = [block for block in blocks if block["type"] == "image"]
    assert len(images) == len(inputs.ordered_media)
    assert [base64.b64decode(block["source"]["data"]) for block in images] == [
        item.content for item in inputs.ordered_media
    ]
    assert all(block["source"]["type"] == "base64" for block in images)
    assert all(block["source"]["media_type"] == "image/jpeg" for block in images)
    references = [
        block["text"]
        for block in blocks
        if block["type"] == "text" and block["text"].startswith("<image ")
    ]
    assert references == [
        f'<image position="{item.position}" file="{Path(item.relative_path).name}">'
        for item in inputs.ordered_media
    ]
    for image in images:
        assert blocks[blocks.index(image) - 1]["text"] in references


@pytest.mark.fast
def test_reasoning_request_carries_artifacts_and_no_images(tmp_path):
    _response, _provider, client, inputs = _run(
        tmp_path, _success(_payload("reasoning_kukuruza_zerno.json")), stage="reasoning"
    )

    blocks = client.messages.calls[0]["messages"][0]["content"]
    text = "\n".join(block["text"] for block in blocks)
    assert inputs.ordered_media == ()
    assert all(block["type"] == "text" for block in blocks)
    assert [item.role for item in inputs.artifacts] == [
        "extraction", "score", "cropcalc", "refbook",
    ]
    for role in ("extraction", "score", "cropcalc", "refbook"):
        assert f'role="{role}"' in text


@pytest.mark.fast
def test_case_identity_in_media_path_is_rejected_before_the_sdk_call(tmp_path):
    case_dir = _extraction_case(tmp_path, "SECRET_CLIENT_123")
    request = build_request("extraction", case_dir)
    inputs = hydrate_request(request, case_dir)
    first = replace(inputs.ordered_media[0], relative_path="private/Original Client Name.jpg")
    inputs = replace(inputs, ordered_media=(first, *inputs.ordered_media[1:]))
    client = _FakeClient(_success(_payload("extraction_kukuruza_zerno.json")))
    provider = AnthropicProvider(_config(), client=client)

    response = provider.execute(request, inputs)

    assert response.status == ProviderStatus.PROVIDER_ERROR
    assert response.execution_disposition == ExecutionDisposition.TERMINAL
    assert response.error_category == "provider_input_rejected"
    assert provider.calls == 0
    assert client.messages.calls == []


@pytest.mark.fast
@pytest.mark.parametrize(
    ("error", "status", "disposition", "category"),
    (
        (
            _SDKError(status_code=401, type="authentication_error"),
            ProviderStatus.PROVIDER_ERROR,
            ExecutionDisposition.TERMINAL,
            "authentication_failure",
        ),
        (
            _SDKError(status_code=404, type="not_found_error"),
            ProviderStatus.PROVIDER_ERROR,
            ExecutionDisposition.TERMINAL,
            "permission_or_model_unavailable",
        ),
        (
            _SDKError(status_code=402, type="billing_error"),
            ProviderStatus.PROVIDER_ERROR,
            ExecutionDisposition.TERMINAL,
            "provider_quota_unavailable",
        ),
        (
            _SDKError(status_code=429, type="rate_limit_error"),
            ProviderStatus.RATE_LIMITED,
            ExecutionDisposition.SAFE_RETRYABLE,
            "rate_limit_before_inference",
        ),
        (
            _SDKError(status_code=529, type="overloaded_error"),
            ProviderStatus.PROVIDER_ERROR,
            ExecutionDisposition.AMBIGUOUS,
            "ambiguous_provider_5xx",
        ),
        (
            _SDKError(status_code=400, type="invalid_request_error"),
            ProviderStatus.PROVIDER_ERROR,
            ExecutionDisposition.TERMINAL,
            "provider_request_rejected",
        ),
        (
            _PreSendError("connection refused"),
            ProviderStatus.PROVIDER_ERROR,
            ExecutionDisposition.SAFE_RETRYABLE,
            "connect_failure_before_send",
        ),
        (
            TimeoutError("read timed out"),
            ProviderStatus.TIMEOUT,
            ExecutionDisposition.AMBIGUOUS,
            "ambiguous_provider_timeout",
        ),
    ),
)
def test_provider_errors_get_their_disposition(tmp_path, error, status, disposition, category):
    response, _provider, _client, _inputs = _run(tmp_path, error)

    assert response.status == status
    assert response.execution_disposition == disposition
    assert response.error_category == category


@pytest.mark.fast
def test_rate_limit_carrying_generation_evidence_is_ambiguous(tmp_path):
    error = _SDKError(
        status_code=429,
        type="rate_limit_error",
        body={"error": {"type": "rate_limit_error"}, "usage": {"output_tokens": 40}},
    )
    response, _provider, _client, _inputs = _run(tmp_path, error)

    assert response.status == ProviderStatus.RATE_LIMITED
    assert response.execution_disposition == ExecutionDisposition.AMBIGUOUS
    assert response.error_category == "ambiguous_rate_limit_after_generation"
    assert response.sanitized_response["generation_evidence"] is True


@pytest.mark.fast
def test_key_and_case_content_never_reach_the_normalized_failure(tmp_path):
    error = _SDKError(status_code=500, type="api_error", request_id="req_synthetic_failure")
    response, _provider, _client, _inputs = _run(tmp_path, error)

    serialized = response.model_dump_json()
    assert SECRET_KEY not in serialized
    assert "Кургансемена" not in serialized
    assert "synthetic provider detail" not in serialized
    assert response.sanitized_response["provider_request_id"] == "req_synthetic_failure"
    assert response.sanitized_response["provider_error_type"] == "api_error"


@pytest.mark.fast
def test_refusal_is_normalized_without_the_provider_explanation(tmp_path):
    refused = _success({}, stop_reason="refusal")
    refused.content = []
    refused.stop_details = SimpleNamespace(
        type="refusal",
        category="cyber",
        explanation="подробность провайдера, которую нельзя сохранять",
    )
    response, _provider, _client, _inputs = _run(tmp_path, refused)

    assert response.status == ProviderStatus.REFUSAL
    assert response.execution_disposition == ExecutionDisposition.TERMINAL
    assert response.error_category == "provider_refusal"
    assert response.sanitized_response["stop_category"] == "cyber"
    assert "подробность" not in response.model_dump_json()


@pytest.mark.fast
def test_output_cut_by_the_ceiling_is_terminal_not_retried(tmp_path):
    truncated = _success({"partial": True}, stop_reason="max_tokens")
    response, _provider, _client, _inputs = _run(tmp_path, truncated)

    assert response.status == ProviderStatus.TRUNCATED
    assert response.execution_disposition == ExecutionDisposition.TERMINAL
    assert response.error_category == "output_incomplete"
    assert response.usage.output_tokens == 80


@pytest.mark.fast
@pytest.mark.parametrize("stop_reason", ("tool_use", "pause_turn", "stop_sequence", None))
def test_unexpected_stop_reason_is_ambiguous(tmp_path, stop_reason):
    response, _provider, _client, _inputs = _run(
        tmp_path, _success(_payload("extraction_kukuruza_zerno.json"), stop_reason=stop_reason)
    )

    assert response.execution_disposition == ExecutionDisposition.AMBIGUOUS
    assert response.error_category == "ambiguous_unexpected_stop_reason"


@pytest.mark.fast
@pytest.mark.parametrize("returned", ("claude-other-model", None, 17))
def test_returned_model_is_exact_and_never_substituted(tmp_path, returned):
    answer = _success(_payload("extraction_kukuruza_zerno.json"))
    answer.model = returned
    response, _provider, _client, _inputs = _run(tmp_path, answer)

    assert response.status == ProviderStatus.PROVIDER_ERROR
    assert response.execution_disposition == ExecutionDisposition.TERMINAL
    assert response.error_category == "provider_model_mismatch"
    assert response.sanitized_response["model_match"] is not True


@pytest.mark.fast
def test_usage_is_taken_as_returned_without_inventing_a_total(tmp_path):
    response, _provider, _client, _inputs = _run(
        tmp_path, _success(_payload("extraction_kukuruza_zerno.json"))
    )

    assert response.usage.input_tokens == 120
    assert response.usage.output_tokens == 80
    assert response.usage.cached_input_tokens == 20
    # Anthropic не возвращает общего числа, а складывать нельзя: input_tokens
    # не включает прочитанное из кеша. Правило 7 – ничего не достраивать.
    assert response.usage.total_tokens is None


@pytest.mark.fast
def test_thinking_blocks_are_not_mistaken_for_the_answer(tmp_path):
    payload = _payload("extraction_kukuruza_zerno.json")
    answer = _success(payload)
    answer.content = [
        SimpleNamespace(type="thinking", thinking="рассуждение модели"),
        SimpleNamespace(type="text", text=json.dumps(payload, ensure_ascii=False)),
    ]
    response, _provider, _client, _inputs = _run(tmp_path, answer)

    assert response.status == ProviderStatus.SUCCESS
    assert json.loads(response.output_text) == payload


@pytest.mark.fast
def test_sdk_margin_and_retries_are_bounded_per_call(tmp_path):
    _response, _provider, client, _inputs = _run(
        tmp_path,
        _success(_payload("extraction_kukuruza_zerno.json")),
        sdk_margin_seconds=10.0,
    )

    assert client.options == [{"timeout": 80.0, "max_retries": 0}]


@pytest.mark.fast
def test_effort_outside_the_anthropic_set_is_refused_by_config():
    # У Anthropic нет ни "minimal", ни "ultra": набор свой, не общий с OpenAI.
    with pytest.raises(ValueError, match="effort"):
        AnthropicStageGeneration(max_output_tokens=16000, effort="minimal")
    with pytest.raises(ValueError, match="effort"):
        _config(effort="ultra", stage_generation=None)


@pytest.mark.fast
def test_adapter_needs_no_network_and_no_key_with_an_injected_client(tmp_path, monkeypatch):
    def forbidden(*_args, **_kwargs):
        raise AssertionError("адаптер не должен ходить в сеть с подменным клиентом")

    monkeypatch.setattr("socket.getaddrinfo", forbidden)
    monkeypatch.setattr("socket.create_connection", forbidden)
    response, provider, _client, _inputs = _run(
        tmp_path, _success(_payload("extraction_kukuruza_zerno.json")), api_key=None
    )

    assert response.status == ProviderStatus.SUCCESS
    assert provider.calls == 1
