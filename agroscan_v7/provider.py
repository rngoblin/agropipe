"""Qwen Chat Completions. Real inference is restricted to ProxyAPI Qwen4-Max."""

from dataclasses import dataclass, field, asdict, InitVar
import hashlib
import logging
from contextlib import contextmanager
from contextvars import ContextVar
import json
import os
import re
import time
from urllib.parse import urlsplit
import httpx
from .store import canonical


_PHONE_ID = re.compile(r"[0-9]{1,4}(?:-[0-9]{2,4}){2,4}")
LIVE_PROVIDER = "proxyapi"
LIVE_MODEL = "qwen/qwen4-max"
LIVE_ENDPOINT = "https://api.proxyapi.ru/v1/chat/completions"


class ProviderContractError(ValueError):
    pass


def strict_json(raw):
    def pairs(items):
        result = {}
        for key, value in items:
            if key in result:
                raise ProviderContractError("duplicate_json_key")
            result[key] = value
        return result

    def constant(_):
        raise ProviderContractError("nonfinite_json")

    try:
        return json.loads(raw, object_pairs_hook=pairs, parse_constant=constant)
    except (ValueError, TypeError, RecursionError):
        raise ProviderContractError("invalid_json") from None


@dataclass(frozen=True)
class QwenConfig:
    endpoint: str = "https://offline.ap-southeast-1.maas.aliyuncs.com/compatible-mode/v1/chat/completions"
    model: str = "qwen4-max"
    api_key: str = field(default="", repr=False, compare=False)
    provider: str = "alibaba"
    timeout_seconds: int = 30
    connect_timeout_seconds: int | None = None
    read_timeout_seconds: int | None = None
    write_timeout_seconds: int | None = None
    pool_timeout_seconds: int | None = None
    max_input_tokens: int = 100_000
    max_output_tokens: int = 4096

    def __post_init__(self):
        if (
            not isinstance(self.api_key, str)
            or len(self.api_key) > 512
            or any(ord(c) < 32 for c in self.api_key)
        ):
            raise ProviderContractError("invalid_credentials")
        if self.provider not in ("alibaba", "proxyapi"):
            raise ProviderContractError("invalid_provider")
        url = urlsplit(self.endpoint)
        if (
            url.scheme != "https"
            or not url.hostname
            or not re.fullmatch(r"[a-z0-9.-]+", url.hostname)
            or "\\" in self.endpoint
            or url.username
            or url.password
            or url.query
            or url.fragment
            or url.port not in (None, 443)
            or (
                self.provider == "alibaba"
                and not (
                    url.hostname.endswith(".maas.aliyuncs.com")
                    or url.hostname
                    in ("dashscope.aliyuncs.com", "dashscope-intl.aliyuncs.com")
                )
            )
            or (
                self.provider == "alibaba"
                and url.path != "/compatible-mode/v1/chat/completions"
            )
            or (
                self.provider == "proxyapi"
                and (
                    url.hostname != "api.proxyapi.ru"
                    or url.path != "/v1/chat/completions"
                )
            )
        ):
            raise ProviderContractError("invalid_endpoint")
        model_valid = (
            (self.model == LIVE_MODEL)
            if self.provider == "proxyapi"
            else (
                re.fullmatch(r"qwen[0-9a-z.-]+", self.model)
                and "preview" not in self.model
            )
        )
        if not model_valid:
            raise ProviderContractError("invalid_model")
        for name, maximum in (
            ("timeout_seconds", 120),
            ("max_input_tokens", 100_000),
            ("max_output_tokens", 8192),
        ):
            value = getattr(self, name)
            if type(value) is not int or not 1 <= value <= maximum:
                raise ProviderContractError("invalid_limit")

        for name in (
            "connect_timeout_seconds",
            "read_timeout_seconds",
            "write_timeout_seconds",
            "pool_timeout_seconds",
        ):
            value = getattr(self, name)
            if value is not None and (type(value) is not int or not 1 <= value <= 300):
                raise ProviderContractError("invalid_timeout")

    @property
    def http_timeout(self):
        return httpx.Timeout(
            connect=self.connect_timeout_seconds or self.timeout_seconds,
            read=self.read_timeout_seconds or self.timeout_seconds,
            write=self.write_timeout_seconds or self.timeout_seconds,
            pool=self.pool_timeout_seconds or self.timeout_seconds,
        )

    @property
    def request_window_seconds(self):
        values = [
            self.connect_timeout_seconds,
            self.read_timeout_seconds,
            self.write_timeout_seconds,
            self.pool_timeout_seconds,
        ]
        return (
            sum(v or self.timeout_seconds for v in values)
            if any(v is not None for v in values)
            else self.timeout_seconds
        )

    @classmethod
    def from_env(cls, *, live=False):
        provider = os.environ.get("AGROSCAN_V7_QWEN_PROVIDER", LIVE_PROVIDER if live else "alibaba")
        if live and provider != LIVE_PROVIDER:
            raise ProviderContractError("proxyapi_profile_required")
        return cls(
            provider=provider,
            model=LIVE_MODEL if provider == LIVE_PROVIDER else "qwen4-max",
            endpoint=os.environ.get(
                "AGROSCAN_V7_QWEN_ENDPOINT",
                LIVE_ENDPOINT if provider == LIVE_PROVIDER else cls.endpoint,
            ),
            api_key=os.environ.get("AGROSCAN_V7_QWEN_API_KEY", ""),
        )

    def require_live_profile(self):
        if (self.provider, self.model, self.endpoint) != (LIVE_PROVIDER, LIVE_MODEL, LIVE_ENDPOINT):
            raise ProviderContractError("proxyapi_profile_required")
        if not self.api_key:
            raise ProviderContractError("canary_proxyapi_credentials_required")

    @property
    def output_reservation_tokens(self):
        # Official Chat Completions contract permits up to ten excess tokens.
        return self.max_output_tokens + 10

    @property
    def digest(self):
        public = {k: v for k, v in asdict(self).items() if k != "api_key"}
        # Preserve historical fingerprints when no explicit phase overrides exist.
        public = {k: v for k, v in public.items() if v is not None}
        # Preserve existing Alibaba authorization fingerprints.
        if self.provider == "alibaba":
            public.pop("provider")
        public["output_reservation_tokens"] = self.output_reservation_tokens
        return hashlib.sha256(canonical(public).encode()).hexdigest()


@dataclass(frozen=True)
class Usage:
    input_tokens: int
    output_tokens: int
    cached_input_tokens: int = 0


@dataclass(frozen=True)
class Request:
    body_json: str = field(repr=False)
    estimated_input_tokens: int

    @property
    def digest(self):
        return hashlib.sha256(self.body_json.encode()).hexdigest()


@dataclass(frozen=True)
class Response:
    category: str
    content: str = field(default="", repr=False)
    usage: Usage | None = None
    request_id: str | None = None
    elapsed: float = 0.0
    http_status: int | None = None
    reported_model: str | None = None
    reasoning_tokens: int | None = None
    transport_request_id: str | None = None
    provider_error_code: str | None = None
    body_sha256: str | None = None
    finish_reason: str | None = None
    receipt_status: str = "NOT_CAPTURED"
    diagnostic_content: InitVar[bytes] = b""

    def __post_init__(self, diagnostic_content):
        # Deliberately excluded from dataclass fields/asdict and repr: ordinary
        # response serialization must never become a raw diagnostic log.
        object.__setattr__(self, "_diagnostic_body", diagnostic_content)

    @property
    def diagnostic_body(self):
        return self._diagnostic_body

    @property
    def content_hash(self):
        return hashlib.sha256(self.content.encode()).hexdigest()


def build_request(config, *, prompt, context, images=()):
    from .images import validate_inline

    validate_inline(images)
    if "json" not in prompt.lower():
        raise ProviderContractError("json_instruction_required")
    content = [{"type": "text", "text": canonical(context)}]
    for image in images:
        content.extend(
            [
                {"type": "text", "text": "Source photo ID: " + image["id"]},
                {"type": "image_url", "image_url": {"url": image["data_uri"]}},
            ]
        )
    text_bytes = len(prompt.encode()) + len(canonical(context).encode())
    # Conservative offline admission bound; not a verified provider tokenizer.
    upper = text_bytes + len(images) * 16384
    if upper > config.max_input_tokens:
        raise ProviderContractError("input_bound_exceeded")
    body = {
        "model": config.model,
        "messages": [
            {"role": "system", "content": prompt},
            {"role": "user", "content": content},
        ],
        "stream": False,
        "enable_thinking": False,
        "max_completion_tokens": config.max_output_tokens,
        "response_format": {"type": "json_object"},
    }
    if config.provider == "proxyapi":
        body.pop("enable_thinking")
        body["reasoning_effort"] = "minimal"
    raw = canonical(body)
    if len(raw.encode()) > 12_000_000:
        raise ProviderContractError("request_too_large")
    request = Request(raw, min(upper, max(1, text_bytes // 3) + len(images) * 2048))
    validate_request(config, request)
    return request


class QwenProvider:
    def __init__(self, config, *, transport=None):
        if type(transport) is not httpx.MockTransport:
            raise ProviderContractError("live_financial_hold")
        self.config = config
        self._transport = transport
        self.live = False

    @classmethod
    def for_canary(cls, config):
        config.require_live_profile()
        obj = object.__new__(cls)
        obj.config, obj._transport, obj.live = config, None, True
        return obj

    @classmethod
    def for_public_beta(cls, config, store):
        from .budget import policy_for, _public_gate, FinancialHold

        with store.db() as db:
            policy = policy_for(db)
            if policy.scope != "public_beta" or policy.config_hash != config.digest:
                raise FinancialHold("public_worker_authority_mismatch")
            _public_gate(store, db, policy)
        return cls.for_canary(config)

    @classmethod
    def for_closed_e2e(cls, config, store):
        return cls.for_isolated_scope(config, store, "closed_e2e")

    @classmethod
    def for_isolated_scope(cls, config, store, scope):
        from .budget import ISOLATED_SCOPES, policy_for, require_worker_authority, FinancialHold

        with store.db() as db:
            policy = policy_for(db)
            if scope not in ISOLATED_SCOPES or policy.scope != scope or policy.config_hash != config.digest:
                raise FinancialHold("closed_e2e_authority_mismatch")
            require_worker_authority(store, db, policy, config=config)
        return cls.for_canary(config)

    def execute_reserved(self, store, lease, request):
        from .budget import ISOLATED_SCOPES, dispatch, policy_for

        if self.live:
            self.config.require_live_profile()
            with store.db() as db:
                closed = policy_for(db).scope in ISOLATED_SCOPES
            if closed:
                from .closed_e2e import verify_billing

                verify_billing(store, self.config, before_dispatch=True)
        dispatch(store, lease, request, self.config, live=self.live)
        if self.live:
            if type(self._transport) is httpx.MockTransport:
                return _exchange(self.config, request, self._transport)
            return _exchange(
                self.config,
                request,
                httpx.HTTPTransport(retries=0),
                _authorized_probe=True,
            )
        return self.execute(request)

    def execute(self, request):
        if self.live:
            raise ProviderContractError("reservation_required")
        return _exchange(self.config, request, self._transport)


_http_exchange_active = ContextVar("agroscan_v7_http_exchange", default=False)


class _HTTPDiagnosticFilter(logging.Filter):
    def filter(self, record):
        # httpcore DEBUG can include response headers; httpx INFO includes the
        # untrusted reason phrase. Suppress only this v7 call's transport logs.
        return not _http_exchange_active.get()


_http_diagnostic_filter = _HTTPDiagnosticFilter()


@contextmanager
def _quiet_http_diagnostics():
    names = {
        "httpx",
        "httpcore",
        "httpcore.connection",
        "httpcore.http11",
        "httpcore.http2",
        "httpcore.proxy",
        "httpcore.socks",
    }
    names.update(
        n
        for n in list(logging.Logger.manager.loggerDict)
        if n.startswith(("httpx.", "httpcore."))
    )
    for name in names:
        logging.getLogger(name).addFilter(_http_diagnostic_filter)
    token = _http_exchange_active.set(True)
    try:
        yield
    finally:
        _http_exchange_active.reset(token)


@_quiet_http_diagnostics()
def _exchange(config, request, transport, *, _authorized_probe=False):
    """Wire exchange only. Caller must reserve authority before live transport."""
    if type(transport) is not httpx.MockTransport:
        config.require_live_profile()
        if not _authorized_probe:
            raise ProviderContractError("proxyapi_live_hold")
    validate_request(config, request)
    started = time.monotonic()
    metadata = {}
    observed_id = None
    usage = None
    received_bytes = 0

    def result(category, content="", usage=None, request_id=None):
        from .diagnostics import summarize_body

        return Response(
            category,
            content,
            usage,
            request_id or observed_id,
            time.monotonic() - started,
            diagnostic_content=summarize_body(received_bytes),
            **metadata,
        )

    try:
        with httpx.Client(
            transport=transport,
            timeout=config.http_timeout,
            follow_redirects=False,
            trust_env=False,
        ) as client:
            with client.stream(
                "POST",
                config.endpoint,
                headers={
                    "Authorization": "Bearer " + (config.api_key or "offline-only"),
                    "Content-Type": "application/json",
                },
                content=request.body_json.encode(),
            ) as response:
                status = response.status_code
                metadata["http_status"] = status
                header_id = response.headers.get("x-request-id", "")
                if (
                    re.fullmatch(r"[A-Za-z0-9_-]{1,160}", header_id)
                    and not _PHONE_ID.fullmatch(header_id)
                    and not (config.api_key and config.api_key in header_id)
                ):
                    metadata["transport_request_id"] = header_id
                chunks = []
                for chunk in response.iter_bytes():
                    received_bytes += len(chunk)
                    if received_bytes > 1_000_000:
                        return result("response_too_large")
                    chunks.append(chunk)
        raw = b"".join(chunks)
        metadata["body_sha256"] = hashlib.sha256(raw).hexdigest()
        if status != 200:
            # Never retain arbitrary error messages or an untrusted error code.
            try:
                code = strict_json(raw).get("error", {}).get("code")
                if isinstance(code, str) and code in {
                    "invalid_api_key",
                    "invalid_request_error",
                    "rate_limit_exceeded",
                    "insufficient_quota",
                    "model_not_found",
                    "data_inspection_failed",
                }:
                    metadata["provider_error_code"] = code
            except (ValueError, AttributeError, TypeError):
                pass
            return result(
                "rate_limited"
                if status == 429
                else "server_error"
                if status >= 500
                else "authentication_error"
                if status in (401, 403)
                else "http_rejected"
            )
        envelope = strict_json(raw)
        ident = envelope["id"]
        if not isinstance(ident, str) or not re.fullmatch(
            r"[A-Za-z0-9_-]{1,160}", ident
        ):
            raise ProviderContractError("invalid_request_id")
        if _PHONE_ID.fullmatch(ident) or (config.api_key and config.api_key in ident):
            raise ProviderContractError("invalid_request_id")
        observed_id = ident
        if envelope.get("model") != config.model:
            raise ProviderContractError("model_mismatch")
        metadata["reported_model"] = config.model
        early_choices = envelope.get("choices")
        if (
            isinstance(early_choices, list)
            and len(early_choices) == 1
            and isinstance(early_choices[0], dict)
        ):
            early_finish = early_choices[0].get("finish_reason")
            if early_finish in (
                "stop",
                "length",
                "content_filter",
                "tool_calls",
                "function_call",
            ):
                metadata["finish_reason"] = early_finish
        raw_usage = envelope["usage"]
        counts = [
            raw_usage["prompt_tokens"],
            raw_usage["completion_tokens"],
            raw_usage["total_tokens"],
        ]
        if (
            any(type(n) is not int or n < 0 for n in counts)
            or sum(counts[:2]) != counts[2]
        ):
            raise ProviderContractError("invalid_usage")
        details = raw_usage.get("completion_tokens_details") or {}
        reasoning = details.get("reasoning_tokens", 0)
        if type(reasoning) is not int or not 0 <= reasoning <= counts[1]:
            raise ProviderContractError("invalid_reasoning_usage")
        metadata["reasoning_tokens"] = details.get("reasoning_tokens")
        prompt_details = raw_usage.get("prompt_tokens_details")
        if prompt_details is None:
            prompt_details = {}
        if not isinstance(prompt_details, dict):
            raise ProviderContractError("invalid_cached_usage")
        cached = prompt_details.get("cached_tokens", 0)
        if type(cached) is not int or not 0 <= cached <= counts[0]:
            raise ProviderContractError("invalid_cached_usage")
        # Reasoning is included in completion_tokens, never added a second time.
        usage = Usage(*counts[:2], cached_input_tokens=cached)
        choices = envelope["choices"]
        if not isinstance(choices, list) or len(choices) != 1:
            raise ProviderContractError("invalid_choices")
        choice = choices[0]
        message = choice["message"]
        if (
            message.get("tool_calls")
            or message.get("function_call")
            or message.get("refusal")
        ):
            return result("refusal_or_tool", usage=usage, request_id=ident)
        finish = choice.get("finish_reason")
        if finish in (
            "stop",
            "length",
            "content_filter",
            "tool_calls",
            "function_call",
        ):
            metadata["finish_reason"] = finish
        else:
            return result("invalid_finish_reason", usage=usage, request_id=ident)
        if finish == "length":
            return result("output_limit", usage=usage, request_id=ident)
        if finish != "stop":
            return result("incomplete", usage=usage, request_id=ident)
        content = message["content"]
        if message.get("role") != "assistant" or not isinstance(content, str):
            raise ProviderContractError("invalid_message")
        if not content.strip():
            return result("empty_completion", usage=usage, request_id=ident)
        checked_content = content
        try:
            # Decode JSON escapes too: a key echoed as \uXXXX must not survive
            # later schema parsing into a checkpoint, PDF or diagnostic output.
            checked_content = canonical(strict_json(content))
        except ProviderContractError:
            pass  # Domain validation still rejects malformed JSON downstream.
        if config.api_key and (
            config.api_key in content or config.api_key in checked_content
        ):
            return result("credential_echo", usage=usage, request_id=ident)
        return result("success", content, usage, ident)
    except KeyboardInterrupt:
        # A user interrupt does not cancel provider billing. Let the caller
        # durably settle UNKNOWN, retaining the one-use dispatch and exposure.
        return result("interrupted", usage=usage)
    except httpx.TimeoutException:
        return result("timeout")
    except httpx.TransportError:
        return result("network_error")
    except (ValueError, KeyError, TypeError, IndexError, AttributeError):
        return result("invalid_envelope", usage=usage)


def validate_request(config, request):
    """Do not permit manually constructed Request objects to bypass model/caps."""
    if (
        not isinstance(request, Request)
        or not isinstance(request.body_json, str)
        or len(request.body_json.encode()) > 12_000_000
    ):
        raise ProviderContractError("invalid_request")
    body = strict_json(request.body_json)
    if not isinstance(body, dict) or set(body) != {
        "model",
        "messages",
        "stream",
        "reasoning_effort" if config.provider == "proxyapi" else "enable_thinking",
        "max_completion_tokens",
        "response_format",
    }:
        raise ProviderContractError("invalid_request_fields")
    if (
        body["model"] != config.model
        or body["stream"] is not False
        or (
            body.get("reasoning_effort") != "minimal"
            if config.provider == "proxyapi"
            else body.get("enable_thinking") is not False
        )
        or type(body["max_completion_tokens"]) is not int
        or body["max_completion_tokens"] != config.max_output_tokens
        or body["response_format"] != {"type": "json_object"}
    ):
        raise ProviderContractError("request_config_mismatch")
    messages = body["messages"]
    if (
        not isinstance(messages, list)
        or len(messages) != 2
        or any(
            not isinstance(m, dict) or set(m) != {"role", "content"} for m in messages
        )
        or [m["role"] for m in messages] != ["system", "user"]
        or not isinstance(messages[0]["content"], str)
        or "json" not in messages[0]["content"].lower()
    ):
        raise ProviderContractError("invalid_messages")
    content = messages[1]["content"]
    if not isinstance(content, list) or not content:
        raise ProviderContractError("invalid_content")
    text_bytes = len(messages[0]["content"].encode())
    images = []
    import base64

    for part in content:
        if not isinstance(part, dict):
            raise ProviderContractError("invalid_content")
        if (
            set(part) == {"type", "text"}
            and part["type"] == "text"
            and isinstance(part["text"], str)
        ):
            text_bytes += len(part["text"].encode())
        elif set(part) == {"type", "image_url"} and part["type"] == "image_url":
            value = part["image_url"]
            if (
                not isinstance(value, dict)
                or set(value) != {"url"}
                or not isinstance(value["url"], str)
            ):
                raise ProviderContractError("invalid_image_part")
            uri = value["url"]
            if not uri.startswith("data:image/jpeg;base64,") or len(uri) > 2_800_000:
                raise ProviderContractError("inline_image_required")
            try:
                raw = base64.b64decode(uri.split(",", 1)[1], validate=True)
            except ValueError:
                raise ProviderContractError("invalid_image_base64") from None
            hashed = hashlib.sha256(raw).hexdigest()
            images.append(
                {
                    "id": f"photo-{len(images) + 1}",
                    "data_uri": uri,
                    "sha256": hashed,
                    "source_sha256": hashed,
                }
            )
        else:
            raise ProviderContractError("invalid_content_part")
    from .images import validate_inline

    validate_inline(images)
    if text_bytes + len(images) * 16384 > config.max_input_tokens:
        raise ProviderContractError("input_bound_exceeded")
    if (
        type(request.estimated_input_tokens) is not int
        or not 0 < request.estimated_input_tokens <= config.max_input_tokens
    ):
        raise ProviderContractError("invalid_estimate")
