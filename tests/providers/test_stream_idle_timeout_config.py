from __future__ import annotations

from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import httpx
import pytest
from openai.types.chat import ChatCompletionChunk

import nanobot.providers.openai_codex_provider as codex_provider
from nanobot.providers.anthropic_provider import AnthropicProvider
from nanobot.providers.base import (
    DEFAULT_STREAM_IDLE_TIMEOUT_S,
    MAX_STREAM_IDLE_TIMEOUT_S,
    build_stream_request_timeout,
    resolve_stream_idle_timeout_s,
)
from nanobot.providers.bedrock_provider import BedrockProvider
from nanobot.providers.openai_compat_provider import OpenAICompatProvider
from nanobot.providers.openai_responses import ResponsesBackend


class _AsyncStream:
    def __init__(self, chunks: list[Any]) -> None:
        self._chunks = chunks
        self._idx = 0
        self.close = AsyncMock()

    def __aiter__(self) -> _AsyncStream:
        return self

    async def __anext__(self) -> Any:
        if self._idx >= len(self._chunks):
            raise StopAsyncIteration
        chunk = self._chunks[self._idx]
        self._idx += 1
        return chunk


class _AnthropicStream(_AsyncStream):
    def __init__(self, chunks: list[Any]) -> None:
        super().__init__(chunks)
        self.get_final_message = AsyncMock(return_value=SimpleNamespace(
            content=[SimpleNamespace(type="text", text="ok")],
            stop_reason="end_turn",
            usage=SimpleNamespace(input_tokens=1, output_tokens=1),
        ))

    async def __aenter__(self) -> _AnthropicStream:
        return self

    async def __aexit__(self, *_exc: object) -> None:
        pass


class _ResponsesSDKStream(_AsyncStream):
    async def __aenter__(self) -> _ResponsesSDKStream:
        return self

    async def __aexit__(self, *_exc: object) -> None:
        pass


class _BedrockClient:
    def converse_stream(self, **_kwargs: Any) -> dict[str, Any]:
        return {"stream": iter([
            {"contentBlockDelta": {"contentBlockIndex": 0, "delta": {"text": "ok"}}},
            {"messageStop": {"stopReason": "end_turn"}},
        ])}


def test_stream_idle_timeout_default_is_360(monkeypatch) -> None:
    monkeypatch.delenv("NANOBOT_STREAM_IDLE_TIMEOUT_S", raising=False)
    assert resolve_stream_idle_timeout_s() == 360.0


def test_build_stream_request_timeout_splits_connect_and_read() -> None:
    default_tuple = build_stream_request_timeout(360.0)
    assert default_tuple == (15.0, 360.0, 90.0, 90.0)
    parsed_default = httpx.Timeout(default_tuple)
    assert parsed_default.connect == 15.0
    assert parsed_default.read == 360.0
    assert parsed_default.write == 90.0
    assert parsed_default.pool == 90.0

    custom_tuple = build_stream_request_timeout(240.0, write_timeout_s=45.0, pool_timeout_s=None)
    assert custom_tuple == (15.0, 240.0, 45.0, None)
    parsed_custom = httpx.Timeout(custom_tuple)
    assert parsed_custom.connect == 15.0
    assert parsed_custom.read == 240.0
    assert parsed_custom.write == 45.0
    assert parsed_custom.pool is None


def test_stream_idle_timeout_parser_rejects_invalid_values() -> None:
    assert resolve_stream_idle_timeout_s(env_value="abc") == DEFAULT_STREAM_IDLE_TIMEOUT_S
    assert resolve_stream_idle_timeout_s(env_value="-1") == DEFAULT_STREAM_IDLE_TIMEOUT_S
    assert resolve_stream_idle_timeout_s(env_value="0") == DEFAULT_STREAM_IDLE_TIMEOUT_S


def test_stream_idle_timeout_parser_accepts_and_clamps_numeric_values() -> None:
    assert resolve_stream_idle_timeout_s(env_value="1.5") == 1.5
    assert resolve_stream_idle_timeout_s(env_value="7200") == MAX_STREAM_IDLE_TIMEOUT_S


@pytest.mark.asyncio
async def test_openai_compat_stream_ignores_invalid_idle_timeout_env(monkeypatch) -> None:
    monkeypatch.setenv("NANOBOT_STREAM_IDLE_TIMEOUT_S", "abc")
    provider = OpenAICompatProvider(api_key="sk-test", api_base="https://example.com/v1")

    chunk = ChatCompletionChunk.model_validate({
        "id": "chatcmpl-timeout",
        "object": "chat.completion.chunk",
        "created": 0,
        "model": "test-model",
        "choices": [{"index": 0, "delta": {"content": "ok"}, "finish_reason": "stop"}],
    })
    stream = _AsyncStream([chunk])
    create_mock = AsyncMock(return_value=stream)
    provider._client = SimpleNamespace(
        chat=SimpleNamespace(completions=SimpleNamespace(
            create=create_mock,
        )),
    )

    result = await provider.chat_stream(messages=[{"role": "user", "content": "hi"}])

    assert result.content == "ok"
    stream.close.assert_awaited_once()
    timeout = create_mock.await_args.kwargs["timeout"]
    assert isinstance(timeout, httpx.Timeout)
    assert timeout.connect == 15.0
    assert timeout.read == 360.0
    assert timeout.write == 90.0
    assert timeout.pool == 90.0


@pytest.mark.asyncio
async def test_anthropic_stream_ignores_invalid_idle_timeout_env(monkeypatch) -> None:
    monkeypatch.setenv("NANOBOT_STREAM_IDLE_TIMEOUT_S", "abc")
    provider = AnthropicProvider(api_key="sk-test")
    provider._client = MagicMock()
    provider._client.messages.stream = MagicMock(return_value=_AnthropicStream([]))

    result = await provider.chat_stream(messages=[{"role": "user", "content": "hi"}])

    assert result.content == "ok"
    timeout = provider._client.messages.stream.call_args.kwargs["timeout"]
    assert isinstance(timeout, httpx.Timeout)
    assert timeout.connect == 15.0
    assert timeout.read == 360.0
    assert timeout.write == 90.0
    assert timeout.pool == 90.0


@pytest.mark.asyncio
async def test_responses_sdk_request_splits_stream_timeout_and_preserves_non_stream(
    monkeypatch,
) -> None:
    monkeypatch.setenv("NANOBOT_STREAM_IDLE_TIMEOUT_S", "240")
    backend = ResponsesBackend()

    stream_events = [
        SimpleNamespace(type="response.output_text.delta", delta="ok"),
        SimpleNamespace(
            type="response.completed",
            response=SimpleNamespace(status="completed", usage=None, output=[]),
        ),
    ]
    stream_create = AsyncMock(return_value=_ResponsesSDKStream(stream_events))
    stream_client = SimpleNamespace(responses=SimpleNamespace(create=stream_create))

    stream_result = await backend.sdk_request(
        stream_client,
        {"model": "gpt-5.4", "input": [], "stream": True},
        provider="openai",
    )

    assert stream_result.content == "ok"
    assert stream_result.finish_reason == "stop"
    stream_timeout = stream_create.await_args.kwargs["timeout"]
    assert isinstance(stream_timeout, httpx.Timeout)
    assert stream_timeout.connect == 15.0
    assert stream_timeout.read == 240.0
    assert stream_timeout.write == 90.0
    assert stream_timeout.pool == 90.0

    non_stream_response = SimpleNamespace(
        status="completed",
        usage=None,
        output=[
            SimpleNamespace(
                type="message",
                content=[SimpleNamespace(type="output_text", text="sync-ok")],
            ),
        ],
    )
    non_stream_create = AsyncMock(return_value=non_stream_response)
    non_stream_client = SimpleNamespace(responses=SimpleNamespace(create=non_stream_create))

    non_stream_result = await backend.sdk_request(
        non_stream_client,
        {"model": "gpt-5.4", "input": [], "stream": False},
        provider="openai",
    )

    assert non_stream_result.content == "sync-ok"
    assert non_stream_result.finish_reason == "stop"
    assert "timeout" not in non_stream_create.await_args.kwargs


@pytest.mark.asyncio
async def test_bedrock_stream_ignores_invalid_idle_timeout_env(monkeypatch) -> None:
    monkeypatch.setenv("NANOBOT_STREAM_IDLE_TIMEOUT_S", "abc")
    provider = BedrockProvider(region="us-east-1", client=_BedrockClient())

    result = await provider.chat_stream(messages=[{"role": "user", "content": "hi"}])

    assert result.content == "ok"


@pytest.mark.asyncio
async def test_codex_stream_ignores_invalid_idle_timeout_env(monkeypatch) -> None:
    monkeypatch.setenv("NANOBOT_STREAM_IDLE_TIMEOUT_S", "abc")
    original_client = httpx.AsyncClient
    seen: dict[str, Any] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["request_timeout"] = request.extensions.get("timeout")
        return httpx.Response(
            200, request=request,
            text='data: {"type":"response.completed","response":{"status":"completed"}}\n\n',
        )

    def fake_client(*, timeout: Any, verify: bool) -> httpx.AsyncClient:
        seen["timeout"] = timeout
        return original_client(transport=httpx.MockTransport(handler), timeout=timeout)

    monkeypatch.setattr(codex_provider.httpx, "AsyncClient", fake_client)

    await codex_provider._request_codex(
        "https://codex.example/responses",
        {},
        {"input": []},
        verify=True,
    )

    parsed_timeout = httpx.Timeout(seen["timeout"])
    assert parsed_timeout.connect == 15.0
    assert parsed_timeout.read == 360.0
    assert parsed_timeout.write == 90.0
    assert parsed_timeout.pool == 90.0
    assert seen["request_timeout"] == {
        "connect": 15.0,
        "read": 360.0,
        "write": 90.0,
        "pool": 90.0,
    }
