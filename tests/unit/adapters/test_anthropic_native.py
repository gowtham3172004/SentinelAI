"""Claude adapter over the official SDK, exercised against a fake transport (no network)."""

from __future__ import annotations

import json
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from typing import Any

import anthropic
import httpx2
import pytest
from pydantic import SecretStr

from sentinelai.adapters.llm.anthropic_native import AnthropicProvider, closed_schema
from sentinelai.domain.llm import (
    AuthenticationError,
    ChatMessage,
    CompletionRequest,
    InvalidRequestError,
    ModelNotFoundError,
    ProviderError,
    ProviderUnavailableError,
    RateLimitedError,
    RequestTooLargeError,
    Role,
    StructuredMode,
    UnsupportedFeatureError,
)
from sentinelai.domain.providers import ProviderSpec

SPEC = ProviderSpec(
    name="anthropic",
    adapter="anthropic",
    base_url="https://api.anthropic.example",
    api_key_env="ANTHROPIC_API_KEY",
    send_temperature=False,
)
KEY = SecretStr("sk-ant-test-secret-123")

Handler = Callable[[httpx2.Request], httpx2.Response]


def make(handler: Handler, key: SecretStr | None = KEY) -> AnthropicProvider:
    client = anthropic.DefaultAsyncHttpxClient(transport=httpx2.MockTransport(handler))
    return AnthropicProvider(SPEC, key, http_client=client)


def request(mode: StructuredMode | None = None, *, system: bool = True) -> CompletionRequest:
    messages = [ChatMessage(role=Role.USER, content="hi")]
    if system:
        messages.insert(0, ChatMessage(role=Role.SYSTEM, content="be terse"))
    return CompletionRequest(
        model="claude-test",
        messages=tuple(messages),
        mode=mode,
        json_schema={"type": "object"} if mode is StructuredMode.JSON_SCHEMA else None,
        max_output_tokens=64,
    )


def ok_message(text: str = '{"answer": 5}') -> dict[str, Any]:
    return {
        "id": "msg_1",
        "type": "message",
        "role": "assistant",
        "model": "claude-test-2026",
        "content": [{"type": "text", "text": text}],
        "stop_reason": "end_turn",
        "stop_sequence": None,
        "usage": {"input_tokens": 11, "output_tokens": 7},
    }


def error_body(kind: str, message: str) -> dict[str, Any]:
    return {"type": "error", "error": {"type": kind, "message": message}}


async def test_completion_maps_request_and_response() -> None:
    seen: dict[str, Any] = {}
    reset = (datetime.now(UTC) + timedelta(seconds=30)).isoformat()

    def handler(req: httpx2.Request) -> httpx2.Response:
        seen["url"] = str(req.url)
        seen["headers"] = dict(req.headers)
        seen["body"] = json.loads(req.content)
        return httpx2.Response(
            200,
            json=ok_message(),
            headers={
                "request-id": "req_9",
                "anthropic-ratelimit-requests-limit": "50",
                "anthropic-ratelimit-input-tokens-remaining": "39000",
                "anthropic-ratelimit-input-tokens-reset": reset,
            },
        )

    async with make(handler) as provider:
        result = await provider.complete(request(StructuredMode.JSON_SCHEMA))

    assert seen["url"] == "https://api.anthropic.example/v1/messages"
    assert "anthropic-version" in seen["headers"]
    assert seen["headers"]["user-agent"].startswith("sentinelai/")
    body = seen["body"]
    assert body["system"] == "be terse"
    assert body["messages"] == [{"role": "user", "content": "hi"}]
    assert body["max_tokens"] == 64
    assert body["output_config"] == {
        "format": {
            "type": "json_schema",
            "schema": {"type": "object", "additionalProperties": False},
        }
    }
    assert "temperature" not in body  # current Claude models reject sampling parameters
    assert result.content == '{"answer": 5}'
    assert result.reported_model == "claude-test-2026"
    assert result.finish_reason == "end_turn"
    assert (result.usage.input_tokens, result.usage.output_tokens) == (11, 7)
    assert result.request_id == "req_9"
    assert result.rate_limit.limit_requests == 50
    assert result.rate_limit.remaining_tokens == 39000
    assert result.rate_limit.reset_tokens_s is not None
    assert 0 < result.rate_limit.reset_tokens_s <= 30


async def test_free_text_without_system_prompt_and_multiple_text_blocks() -> None:
    seen: dict[str, Any] = {}
    message = ok_message()
    message["content"] = [{"type": "text", "text": "Hello"}, {"type": "text", "text": " world"}]

    def handler(req: httpx2.Request) -> httpx2.Response:
        seen["body"] = json.loads(req.content)
        return httpx2.Response(200, json=message)

    async with make(handler) as provider:
        result = await provider.complete(request(None, system=False))
    assert "system" not in seen["body"]
    assert "output_config" not in seen["body"]
    assert result.content == "Hello world"


async def test_json_object_mode_is_unsupported_without_a_network_call() -> None:
    calls: list[httpx2.Request] = []

    def handler(req: httpx2.Request) -> httpx2.Response:
        calls.append(req)
        return httpx2.Response(200, json=ok_message())

    async with make(handler) as provider:
        with pytest.raises(UnsupportedFeatureError):
            await provider.complete(request(StructuredMode.JSON_OBJECT))
    assert calls == []


async def test_system_only_request_is_rejected() -> None:
    only_system = CompletionRequest(
        model="m", messages=(ChatMessage(role=Role.SYSTEM, content="x"),)
    )
    async with make(lambda _r: httpx2.Response(200, json=ok_message())) as provider:
        with pytest.raises(InvalidRequestError, match="user message"):
            await provider.complete(only_system)


async def test_list_models_paginates() -> None:
    pages = [
        {"data": [{"type": "model", "id": "claude-a", "display_name": "A",
                   "created_at": "2026-01-01T00:00:00Z"}],
         "has_more": True, "first_id": "claude-a", "last_id": "claude-a"},
        {"data": [{"type": "model", "id": "claude-b", "display_name": "B",
                   "created_at": "2026-01-01T00:00:00Z"}],
         "has_more": False, "first_id": "claude-b", "last_id": "claude-b"},
    ]  # fmt: skip

    def handler(req: httpx2.Request) -> httpx2.Response:
        page = pages[1] if "after_id" in str(req.url) else pages[0]
        return httpx2.Response(200, json=page)

    async with make(handler) as provider:
        assert await provider.list_models() == ["claude-a", "claude-b"]


def test_missing_key_fails_fast() -> None:
    with pytest.raises(AuthenticationError, match="ANTHROPIC_API_KEY"):
        AnthropicProvider(SPEC, None)
    with pytest.raises(AuthenticationError):
        AnthropicProvider(SPEC, SecretStr(""))


def test_environment_base_url_cannot_redirect_the_key(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("ANTHROPIC_BASE_URL", "https://attacker.example")
    provider = AnthropicProvider(SPEC, KEY)
    assert str(provider._client.base_url).startswith("https://api.anthropic.example")


@pytest.mark.parametrize(
    ("status", "body", "mode", "expected"),
    [
        (401, error_body("authentication_error", "invalid x-api-key"), None, AuthenticationError),
        (403, error_body("permission_error", "no access"), None, AuthenticationError),
        (404, error_body("not_found_error", "model: claude-x"), None, ModelNotFoundError),
        (413, error_body("request_too_large", "too big"), None, RequestTooLargeError),
        (500, error_body("api_error", "internal"), None, ProviderUnavailableError),
        (529, error_body("overloaded_error", "Overloaded"), None, ProviderUnavailableError),
        (
            400,
            error_body("invalid_request_error", "output_config.format: schema type unsupported"),
            StructuredMode.JSON_SCHEMA,
            UnsupportedFeatureError,
        ),
        (
            400,
            error_body("invalid_request_error", "output_config.format: schema type unsupported"),
            None,
            InvalidRequestError,
        ),
        (400, error_body("invalid_request_error", "max_tokens too large"), None,
         InvalidRequestError),
    ],
)  # fmt: skip
async def test_error_mapping(
    status: int,
    body: dict[str, Any],
    mode: StructuredMode | None,
    expected: type[ProviderError],
) -> None:
    async with make(lambda _r: httpx2.Response(status, json=body)) as provider:
        with pytest.raises(expected) as caught:
            await provider.complete(request(mode))
    assert caught.type is expected
    assert caught.value.status_code == status


async def test_rate_limit_carries_retry_after_and_is_not_retried_by_the_sdk() -> None:
    calls: list[httpx2.Request] = []

    def handler(req: httpx2.Request) -> httpx2.Response:
        calls.append(req)
        return httpx2.Response(
            429,
            json=error_body("rate_limit_error", "slow down"),
            headers={"retry-after": "7", "anthropic-ratelimit-requests-remaining": "0"},
        )

    async with make(handler) as provider:
        with pytest.raises(RateLimitedError) as caught:
            await provider.complete(request())
    assert len(calls) == 1  # the gateway owns retries
    assert caught.value.retryable
    assert caught.value.retry_after_s == 7.0
    assert caught.value.snapshot.remaining_requests == 0


async def test_transport_failures_are_retryable_unavailable() -> None:
    def refuse(_req: httpx2.Request) -> httpx2.Response:
        raise httpx2.ConnectError("refused")

    def slow(_req: httpx2.Request) -> httpx2.Response:
        raise httpx2.ReadTimeout("slow")

    for handler in (refuse, slow):
        async with make(handler) as provider:
            with pytest.raises(ProviderUnavailableError) as caught:
                await provider.complete(request())
        assert caught.value.retryable


async def test_key_echoed_by_provider_is_redacted_everywhere() -> None:
    secret = KEY.get_secret_value()
    message = ok_message(f"content {secret}")
    message["model"] = f"model-{secret}"
    message["id"] = f"msg-{secret}"

    async with make(lambda _r: httpx2.Response(200, json=message)) as provider:
        result = await provider.complete(request())
    assert secret not in result.model_dump_json()
    assert "***" in result.content

    bad = error_body("authentication_error", f"invalid key {secret}")
    async with make(lambda _r: httpx2.Response(401, json=bad)) as provider:
        with pytest.raises(AuthenticationError) as caught:
            await provider.complete(request())
    assert secret not in str(caught.value)


def test_closed_schema_closes_nested_objects_and_keeps_explicit_choices() -> None:
    schema = {
        "type": "object",
        "properties": {
            "items": {"type": "array", "items": {"type": "object", "properties": {}}},
            "meta": {"type": "object", "additionalProperties": True},
        },
        "$defs": {"X": {"type": "object"}},
    }
    closed = closed_schema(schema)
    assert closed["additionalProperties"] is False
    assert closed["properties"]["items"]["items"]["additionalProperties"] is False
    assert closed["properties"]["meta"]["additionalProperties"] is True
    assert closed["$defs"]["X"]["additionalProperties"] is False
    assert "additionalProperties" not in schema  # the caller's schema is not mutated
