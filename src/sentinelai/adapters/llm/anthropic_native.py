"""Adapter for Anthropic Claude through the official Anthropic SDK (Messages API).

It implements the same ``LLMProvider`` port as the OpenAI-compatible adapter and keeps the
same guarantees:

- One error vocabulary: SDK exceptions map to ``sentinelai.domain.llm`` errors.
- The gateway owns retries, so the SDK runs with ``max_retries=0``. The gateway parks a step
  on a rate limit instead of hammering the provider.
- The key is registered with the process-wide log redaction filter. Provider text (content,
  errors, IDs) is scrubbed of it before it leaves this module.
- Request bodies are never logged.

Structured output uses ``output_config.format`` (JSON schema). Claude has no "JSON object"
mode, so that mode raises ``UnsupportedFeatureError`` without a network call, and the
gateway falls through to prompt-only extraction. Temperature is not sent: current Claude
models reject sampling parameters.
"""

from __future__ import annotations

import time
from datetime import UTC, datetime
from types import TracebackType
from typing import Any, Self

import anthropic
import httpx2
from pydantic import SecretStr

from sentinelai import __version__
from sentinelai.adapters.redaction import register_secret
from sentinelai.domain.llm import (
    AuthenticationError,
    CompletionRequest,
    CompletionResult,
    InvalidRequestError,
    ModelNotFoundError,
    ProviderError,
    ProviderUnavailableError,
    RateLimitedError,
    RequestTooLargeError,
    Role,
    StructuredMode,
    UnsupportedFeatureError,
    Usage,
    parse_anthropic_rate_limit_headers,
)
from sentinelai.domain.providers import ProviderSpec

MAX_ERROR_DETAIL_CHARS = 300
_FORMAT_HINTS = ("output_config", "json_schema", "schema", "format")


class AnthropicProvider:
    def __init__(
        self,
        spec: ProviderSpec,
        api_key: SecretStr | None,
        *,
        http_client: httpx2.AsyncClient | None = None,
        timeout_s: float = 60.0,
    ) -> None:
        if api_key is None or not api_key.get_secret_value():
            raise AuthenticationError(
                f"{spec.name}: no API key configured (set {spec.api_key_env} in the environment "
                "or in the secrets file shown by `sentinelai config path`)"
            )
        self._spec = spec
        self._api_key = api_key
        register_secret(api_key.get_secret_value())
        # base_url is passed explicitly so ANTHROPIC_BASE_URL in the environment cannot
        # silently redirect requests (and the key) somewhere else.
        self._client = anthropic.AsyncAnthropic(
            api_key=api_key.get_secret_value(),
            base_url=spec.base_url,
            timeout=timeout_s,
            max_retries=0,
            http_client=http_client,
            default_headers={"User-Agent": f"sentinelai/{__version__}"},
        )

    @property
    def name(self) -> str:
        return self._spec.name

    async def aclose(self) -> None:
        await self._client.close()

    async def __aenter__(self) -> Self:
        return self

    async def __aexit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        traceback: TracebackType | None,
    ) -> None:
        await self.aclose()

    # ------------------------------------------------------------------ public API

    async def list_models(self) -> list[str]:
        try:
            page = await self._client.models.list(limit=1000)
            names = [model.id async for model in page]
        except anthropic.APIError as exc:
            raise self._error(exc, None) from None
        return [self._redact(name) for name in names]

    async def complete(self, request: CompletionRequest) -> CompletionResult:
        params = self._params(request)
        started = time.monotonic()
        try:
            raw = await self._client.messages.with_raw_response.create(**params)
            message = await raw.parse()
        except anthropic.APIError as exc:
            raise self._error(exc, request.mode) from None
        latency_ms = int((time.monotonic() - started) * 1000)

        text = "".join(block.text for block in message.content if block.type == "text")
        request_id = raw.headers.get("request-id") or message.id
        # Provider-returned text is untrusted: never let it carry our credential onward.
        return CompletionResult(
            model=request.model,
            reported_model=self._redact(str(message.model)) if message.model else None,
            content=self._redact(text),
            finish_reason=message.stop_reason,
            usage=Usage(
                input_tokens=int(message.usage.input_tokens or 0),
                output_tokens=int(message.usage.output_tokens or 0),
            ),
            rate_limit=parse_anthropic_rate_limit_headers(raw.headers, datetime.now(UTC)),
            latency_ms=latency_ms,
            request_id=self._redact(str(request_id)) if request_id else None,
        )

    # ------------------------------------------------------------------ internals

    def _params(self, request: CompletionRequest) -> dict[str, Any]:
        system = "\n\n".join(m.content for m in request.messages if m.role is Role.SYSTEM)
        turns = [
            {"role": m.role.value, "content": m.content}
            for m in request.messages
            if m.role is not Role.SYSTEM
        ]
        if not turns:
            raise InvalidRequestError(f"{self.name}: a request needs at least one user message")
        params: dict[str, Any] = {
            "model": request.model,
            "max_tokens": request.max_output_tokens,
            "messages": turns,
        }
        if system:
            params["system"] = system
        if request.mode is StructuredMode.JSON_SCHEMA:
            if request.json_schema is None:
                raise InvalidRequestError("json_schema mode requires a schema")
            params["output_config"] = {
                "format": {"type": "json_schema", "schema": closed_schema(request.json_schema)}
            }
        elif request.mode is StructuredMode.JSON_OBJECT:
            raise UnsupportedFeatureError(
                f"{self.name}: no JSON-object mode (use a JSON schema or prompt-only)"
            )
        return params

    def _redact(self, text: str) -> str:
        secret = self._api_key.get_secret_value()
        return text.replace(secret, "***") if secret else text

    def _error(  # noqa: PLR0911 - one return per error class reads clearest
        self, exc: anthropic.APIError, structured: StructuredMode | None
    ) -> ProviderError:
        if isinstance(exc, anthropic.APITimeoutError):
            return ProviderUnavailableError(f"{self.name}: request timed out")
        if isinstance(exc, anthropic.APIConnectionError):
            return ProviderUnavailableError(f"{self.name}: connection failed")
        if not isinstance(exc, anthropic.APIStatusError):
            return ProviderUnavailableError(f"{self.name}: malformed response")

        status = exc.status_code
        detail = self._redact(_error_detail(exc.body))[:MAX_ERROR_DETAIL_CHARS]
        message = f"{self.name}: HTTP {status}" + (f" ({detail})" if detail else "")
        snapshot = parse_anthropic_rate_limit_headers(exc.response.headers, datetime.now(UTC))

        if status in (401, 403):
            return AuthenticationError(message, status_code=status)
        if status == 404:
            return ModelNotFoundError(message, status_code=status)
        if status == 413:
            return RequestTooLargeError(message, status_code=status)
        if status == 429:
            return RateLimitedError(
                message, status_code=status, retry_after_s=snapshot.retry_after_s, snapshot=snapshot
            )
        if status >= 500:  # includes 529 overloaded
            return ProviderUnavailableError(message, status_code=status)
        if structured is not None and any(hint in detail.lower() for hint in _FORMAT_HINTS):
            return UnsupportedFeatureError(message, status_code=status)
        return InvalidRequestError(message, status_code=status)


def closed_schema(schema: Any) -> Any:
    """Copy of ``schema`` with ``additionalProperties: false`` on every object that lacks it.

    Claude's structured outputs require closed objects. Pydantic omits the keyword by default,
    and the gateway ignores extra fields anyway, so closing them loses nothing.
    """
    if isinstance(schema, list):
        return [closed_schema(item) for item in schema]
    if not isinstance(schema, dict):
        return schema
    closed = {key: closed_schema(value) for key, value in schema.items()}
    if closed.get("type") == "object" and "additionalProperties" not in closed:
        closed["additionalProperties"] = False
    return closed


def _error_detail(body: object) -> str:
    """The human-readable message from an Anthropic error body, or ``""``."""
    if isinstance(body, dict):
        error = body.get("error")
        if isinstance(error, dict):
            return str(error.get("message") or error.get("type") or "")
        return str(body.get("message") or "")
    return ""
