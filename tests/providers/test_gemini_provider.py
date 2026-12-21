"""Gemini 原生 GenerateContent 适配器的请求组装与响应投影。"""

from __future__ import annotations

import json

import httpx
import pytest

from nanobot.providers import gemini_provider as gemini_provider_module
from nanobot.providers.base import LLMResponse
from nanobot.providers.gemini_provider import GeminiProvider, normalize_base_url
from nanobot.providers.registry import create_dynamic_spec
from nanobot.providers.replay import message_has_replay


def _provider(**kwargs: object) -> GeminiProvider:
    return GeminiProvider(
        api_key="test-key",
        api_base=kwargs.pop("api_base", "https://gateway.test/v1"),  # type: ignore[arg-type]
        default_model="gemini-3-pro",
        provider_name=str(kwargs.pop("provider_name", "newapi")),
        **kwargs,  # type: ignore[arg-type]
    )


def _replay_message(*parts: dict[str, object]) -> dict[str, object]:
    return {
        "role": "assistant",
        "content": "shown text",
        "provider_replay": {
            "protocol": "gemini_generate_content",
            "provider": "newapi",
            "model": "gemini-3-pro",
            "content": {"role": "model", "parts": list(parts)},
        },
    }


def test_base_url_normalization_keeps_one_protocol_base() -> None:
    assert normalize_base_url("https://generativelanguage.googleapis.com/v1beta/openai/")[0] == (
        "https://generativelanguage.googleapis.com/v1beta"
    )
    assert normalize_base_url("https://host")[0] == "https://host/v1beta"
    assert normalize_base_url("https://host/")[0] == "https://host/v1beta"
    assert normalize_base_url("https://host/prefix/v1")[0] == "https://host/prefix/v1beta"
    assert normalize_base_url("https://host/v1beta/")[0] == "https://host/v1beta"


def test_request_url_keeps_configured_query_and_adds_sse() -> None:
    provider = _provider(extra_query={"key": "value"})
    url = provider._request_url("gemini-3-pro", "streamGenerateContent")
    assert url.startswith("https://gateway.test/v1beta/models/gemini-3-pro:streamGenerateContent?")
    assert "key=value" in url and "alt=sse" in url
    assert provider._request_url("gemini-3-pro", "generateContent").endswith(
        ":generateContent?key=value",
    )


def test_model_name_strips_only_connection_and_models_prefix() -> None:
    provider = _provider(spec=create_dynamic_spec("newapi"))
    assert provider._request_model_name("newapi/gemini-3-pro") == "gemini-3-pro"
    assert provider._request_model_name("models/gemini-3-pro") == "gemini-3-pro"
    assert provider._request_model_name("publishers/google/gemini-3-pro") == (
        "publishers/google/gemini-3-pro"
    )


def test_replay_payload_is_reused_only_for_matching_source() -> None:
    provider = _provider()
    parts = [{"text": "answer", "thoughtSignature": "SIG"}]
    contents = provider._convert_contents(
        [{"role": "user", "content": "hi"}, _replay_message(*parts)],
        "gemini-3-pro",
    )
    assert contents[1] == {"role": "model", "parts": parts}

    other_model = provider._convert_contents(
        [{"role": "user", "content": "hi"}, _replay_message(*parts)],
        "gemini-2.5-pro",
    )
    assert other_model[1] == {"role": "model", "parts": [{"text": "shown text"}]}

    other_provider = GeminiProvider(
        api_key="k", api_base="https://host/v1", default_model="m", provider_name="gemini",
    )
    assert other_provider._convert_contents(
        [{"role": "user", "content": "hi"}, _replay_message(*parts)],
        "gemini-3-pro",
    )[1] == {"role": "model", "parts": [{"text": "shown text"}]}


def test_tool_results_reuse_native_id_and_group_parallel_calls() -> None:
    provider = _provider()
    assistant = _replay_message(
        {"functionCall": {"id": "n1", "name": "read_file", "args": {"path": "a"}}},
        {"functionCall": {"id": "n2", "name": "list_dir", "args": {"path": "."}}},
    )
    # 真实会话消息同时带有内部执行 ID，原生 id 通过两者对齐后回传。
    assistant["tool_calls"] = [
        {
            "id": "internal-1", "type": "function",
            "function": {"name": "read_file", "arguments": "{\"path\":\"a\"}"},
        },
        {
            "id": "internal-2", "type": "function",
            "function": {"name": "list_dir", "arguments": "{\"path\":\".\"}"},
        },
    ]
    contents = provider._convert_contents(
        [
            {"role": "user", "content": "go"},
            assistant,
            {
                "role": "tool", "tool_call_id": "internal-1", "name": "read_file",
                "content": "A",
            },
            {
                "role": "tool", "tool_call_id": "internal-2", "name": "list_dir",
                "content": {"entries": ["a"]},
            },
        ],
        "gemini-3-pro",
    )
    assert len(contents) == 3
    assert contents[2]["role"] == "user"
    assert contents[2]["parts"] == [
        {"functionResponse": {"name": "read_file", "response": {"result": "A"}, "id": "n1"}},
        {"functionResponse": {
            "name": "list_dir", "response": {"entries": ["a"]}, "id": "n2",
        }},
    ]


def test_native_call_without_id_gets_no_fabricated_native_id() -> None:
    provider = _provider()
    contents = provider._convert_contents(
        [
            {"role": "user", "content": "go"},
            {
                "role": "assistant",
                "content": "",
                "tool_calls": [{
                    "id": "internal-1", "type": "function",
                    "function": {"name": "read_file", "arguments": "{\"path\":\"a\"}"},
                }],
            },
            {
                "role": "tool", "tool_call_id": "internal-1", "name": "read_file",
                "content": "A",
            },
        ],
        "gemini-3-pro",
    )
    assert contents[1]["parts"] == [{"functionCall": {"name": "read_file", "args": {"path": "a"}}}]
    assert "id" not in contents[2]["parts"][0]["functionResponse"]


def test_request_body_maps_tools_thinking_and_images() -> None:
    provider = _provider()
    body = provider._build_body(
        [
            {"role": "system", "content": "SYS"},
            {
                "role": "user",
                "content": [
                    {"type": "image_url", "image_url": {"url": "data:image/png;base64,AA"}},
                    {"type": "text", "text": "describe"},
                ],
            },
        ],
        [{
            "type": "function",
            "function": {
                "name": "read_file", "description": "read",
                "parameters": {"type": "object", "properties": {"path": {"type": "string"}}},
            },
        }],
        "gemini-3-pro",
        512,
        0.2,
        "high",
        {"function": {"name": "read_file"}},
    )
    assert body["systemInstruction"] == {"parts": [{"text": "SYS"}]}
    assert body["contents"][0]["parts"] == [
        {"inlineData": {"mimeType": "image/png", "data": "AA"}},
        {"text": "describe"},
    ]
    assert body["generationConfig"] == {
        "temperature": 0.2,
        "maxOutputTokens": 512,
        "thinkingConfig": {"thinkingLevel": "HIGH"},
    }
    assert body["tools"][0]["functionDeclarations"][0]["parametersJsonSchema"] == {
        "type": "object", "properties": {"path": {"type": "string"}},
    }
    assert body["toolConfig"] == {
        "functionCallingConfig": {"mode": "ANY", "allowedFunctionNames": ["read_file"]},
    }


def test_explicit_thinking_config_wins_as_a_whole_unit() -> None:
    provider = _provider(extra_body={"generationConfig": {"thinkingConfig": {
        "thinkingBudget": 1024, "includeThoughts": True,
    }}})
    body = provider._build_body(
        [{"role": "user", "content": "hi"}], None, "gemini-2.5-pro", 256, 0.1, "high", None,
    )
    assert body["generationConfig"]["thinkingConfig"] == {
        "thinkingBudget": 1024, "includeThoughts": True,
    }


@pytest.mark.parametrize("effort", ["none", "max", "ultra"])
def test_unmappable_effort_fails_explicitly(effort: str) -> None:
    provider = _provider()
    with pytest.raises(Exception, match="no equivalent"):
        provider._build_body(
            [{"role": "user", "content": "hi"}], None, "gemini-3-pro", 256, 0.1, effort, None,
        )


def test_no_effort_omits_thinking_config() -> None:
    provider = _provider()
    body = provider._build_body(
        [{"role": "user", "content": "hi"}], None, "gemini-3-pro", 256, 0.1, None, None,
    )
    assert "thinkingConfig" not in body["generationConfig"]
    assert "tools" not in body and "toolConfig" not in body


def test_response_keeps_native_parts_and_usage() -> None:
    provider = _provider()
    payload = {
        "candidates": [{
            "content": {"role": "model", "parts": [
                {"text": "plan", "thought": True},
                {"text": "answer", "thoughtSignature": "SIG"},
                {"text": "", "thoughtSignature": "TAIL"},
            ]},
            "finishReason": "STOP",
        }],
        "usageMetadata": {
            "promptTokenCount": 100,
            "candidatesTokenCount": 10,
            "cachedContentTokenCount": 80,
            "thoughtsTokenCount": 5,
            "totalTokenCount": 115,
        },
    }
    response = provider._response_from_payload(payload, "gemini-3-pro")
    assert response.content == "answer"
    assert response.reasoning_content == "plan"
    assert response.finish_reason == "stop"
    assert response.usage is not None
    assert (response.usage.input_tokens, response.usage.output_tokens) == (100, 10)
    assert response.usage.cache_read_tokens == 80
    assert response.usage.cache_write_tokens is None
    assert response.usage.total_tokens == 115
    assert response.provider_replay is not None
    assert response.provider_replay.to_record()["content"]["parts"][2] == {
        "text": "", "thoughtSignature": "TAIL",
    }
    assert message_has_replay({"provider_replay": response.provider_replay.to_record()})


def test_signature_only_native_part_still_saves_as_replay() -> None:
    assert message_has_replay(_replay_message({"text": "", "thoughtSignature": "S"}))


def test_missing_cache_count_stays_unreported() -> None:
    provider = _provider()
    response = provider._response_from_payload({
        "candidates": [{"content": {"parts": [{"text": "ok"}]}, "finishReason": "STOP"}],
        "usageMetadata": {"promptTokenCount": 4, "candidatesTokenCount": 2},
    }, "gemini-3-pro")
    assert response.usage is not None
    assert response.usage.cache_read_tokens is None


def test_filter_and_error_finish_reasons() -> None:
    provider = _provider()
    blocked = provider._response_from_payload(
        {"promptFeedback": {"blockReason": "SAFETY"}}, "gemini-3-pro",
    )
    assert blocked.finish_reason == "content_filter"
    assert blocked.provider_replay is None

    malformed = provider._response_from_payload({
        "candidates": [{"content": {"parts": [{"text": "x"}]}, "finishReason": "MALFORMED_FUNCTION_CALL"}],
    }, "gemini-3-pro")
    assert malformed.finish_reason == "error"
    assert malformed.provider_replay is None


def test_tool_call_response_marks_tool_calls() -> None:
    provider = _provider()
    response = provider._response_from_payload({
        "candidates": [{
            "content": {"parts": [{"functionCall": {"name": "read_file", "args": {"path": "a"}}}]},
            "finishReason": "STOP",
        }],
    }, "gemini-3-pro")
    assert response.finish_reason == "tool_calls"
    assert [call.name for call in response.tool_calls] == ["read_file"]


@pytest.mark.asyncio
async def test_stream_reads_sse_events_and_keeps_signature_only_tail() -> None:
    provider = _provider()
    body = (
        b"data: {\"candidates\":[{\"content\":{\"parts\":[{\"text\":\"hel\"}]}}]}\n\n"
        b"data: {\"candidates\":[{\"content\":{\"parts\":[{\"text\":\"lo\"}]}}]}\n\n"
        b"data: {\"candidates\":[{\"content\":{\"parts\":[{\"text\":\"\",\"thoughtSignature\":\"S\"}]},"
        b"\"finishReason\":\"STOP\"}],\"usageMetadata\":{\"promptTokenCount\":7,"
        b"\"candidatesTokenCount\":3}}\n\n"
        b"data: [DONE]\n\n"
    )

    def handler(request: httpx.Request) -> httpx.Response:
        assert "alt=sse" in str(request.url)
        assert request.headers["x-goog-api-key"] == "test-key"
        return httpx.Response(200, content=body)

    deltas: list[str] = []

    async def on_delta(text: str) -> None:
        deltas.append(text)

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        provider._client = client
        response = await provider.chat_stream(
            [{"role": "user", "content": "hi"}],
            model="gemini-3-pro",
            on_content_delta=on_delta,
        )
    assert deltas == ["hel", "lo"]
    assert response.content == "hello"
    assert response.finish_reason == "stop"
    assert response.usage is not None and response.usage.input_tokens == 7
    assert response.provider_replay is not None
    assert json.loads(json.dumps(response.provider_replay.to_record()))["content"]["parts"][-1] == {
        "text": "", "thoughtSignature": "S",
    }


@pytest.mark.asyncio
async def test_stream_without_finish_reason_fails_without_replay_or_tools() -> None:
    provider = _provider()
    body = (
        "data: " + json.dumps({
            "candidates": [{"content": {"parts": [
                {"text": "partial"},
                {"functionCall": {"name": "read_file", "args": {"path": "a"}}},
            ]}}],
            "usageMetadata": {"promptTokenCount": 5, "candidatesTokenCount": 2},
        }) + "\n\n"
    ).encode()

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, content=body)

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        provider._client = client
        response = await provider.chat_stream(
            [{"role": "user", "content": "hi"}], model="gemini-3-pro",
        )
    assert response.finish_reason == "error"
    assert response.error_kind == "connection"
    assert response.error_should_retry is True
    assert response.tool_calls == []
    assert response.provider_replay is None
    assert response.usage is not None and response.usage.input_tokens == 5


@pytest.mark.asyncio
async def test_stream_usage_merges_fields_across_frames() -> None:
    provider = _provider()
    frames = [
        {
            "candidates": [{"content": {"parts": [{"text": "hi"}]}}],
            "usageMetadata": {
                "promptTokenCount": 100,
                "candidatesTokenCount": 1,
                "cachedContentTokenCount": 80,
            },
        },
        {
            "candidates": [{
                "content": {"parts": [{"text": "!"}]}, "finishReason": "STOP",
            }],
            "usageMetadata": {
                "promptTokenCount": 101,
                "candidatesTokenCount": 20,
                "totalTokenCount": 121,
            },
        },
        {"usageMetadata": {"cachedContentTokenCount": 90, "totalTokenCount": 130}},
    ]
    body = "".join(f"data: {json.dumps(frame)}\n\n" for frame in frames).encode()

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, content=body)

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        provider._client = client
        response = await provider.chat_stream(
            [{"role": "user", "content": "hi"}], model="gemini-3-pro",
        )
    assert response.usage is not None
    assert (response.usage.input_tokens, response.usage.output_tokens) == (101, 20)
    assert response.usage.cache_read_tokens == 90
    assert response.usage.total_tokens == 130


@pytest.mark.asyncio
async def test_stream_usage_explicit_zero_overrides_cache_count() -> None:
    provider = _provider()
    frames = [
        {
            "candidates": [{
                "content": {"parts": [{"text": "hi"}]}, "finishReason": "STOP",
            }],
            "usageMetadata": {
                "promptTokenCount": 10,
                "candidatesTokenCount": 2,
                "cachedContentTokenCount": 8,
                "totalTokenCount": 12,
            },
        },
        {
            "usageMetadata": {
                "promptTokenCount": 10,
                "candidatesTokenCount": 2,
                "cachedContentTokenCount": 0,
                "totalTokenCount": 12,
            },
        },
    ]
    body = "".join(f"data: {json.dumps(frame)}\n\n" for frame in frames).encode()

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, content=body)

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        provider._client = client
        response = await provider.chat_stream(
            [{"role": "user", "content": "hi"}], model="gemini-3-pro",
        )
    assert response.usage is not None
    assert response.usage.cache_read_tokens == 0
    assert response.usage.total_tokens == 12


@pytest.mark.asyncio
async def test_http_error_surfaces_structured_summary() -> None:
    provider = _provider()

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(400, json={"error": {
            "code": 400, "status": "INVALID_ARGUMENT", "message": "bad signature",
        }})

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        provider._client = client
        response = await provider.chat([{"role": "user", "content": "hi"}], model="gemini-3-pro")
    assert isinstance(response, LLMResponse)
    assert response.finish_reason == "error"
    assert response.error_status_code == 400
    assert response.error_type == "INVALID_ARGUMENT"
    assert "bad signature" in (response.content or "")


@pytest.mark.asyncio
async def test_stream_overrides_connect_and_read_timeout_while_keeping_client_write_pool(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("NANOBOT_GEMINI_TIMEOUT_S", "45")
    monkeypatch.setenv("NANOBOT_STREAM_IDLE_TIMEOUT_S", "240")
    provider = _provider()
    original_client = httpx.AsyncClient
    seen: dict[str, object] = {}
    body = (
        b"data: {\"candidates\":[{\"content\":{\"parts\":[{\"text\":\"ok\"}]},"
        b"\"finishReason\":\"STOP\"}]}\n\n"
        b"data: [DONE]\n\n"
    )

    def handler(request: httpx.Request) -> httpx.Response:
        seen["timeout"] = request.extensions.get("timeout")
        return httpx.Response(200, content=body)

    def client_factory(**kwargs: object) -> httpx.AsyncClient:
        return original_client(transport=httpx.MockTransport(handler), **kwargs)  # type: ignore[arg-type]

    monkeypatch.setattr(gemini_provider_module.httpx, "AsyncClient", client_factory)

    try:
        response = await provider.chat_stream(
            [{"role": "user", "content": "hi"}], model="gemini-3-pro",
        )
    finally:
        await provider.aclose()

    assert response.content == "ok"
    assert response.finish_reason == "stop"
    assert seen["timeout"] == {
        "connect": 15.0,
        "read": 240.0,
        "write": 45.0,
        "pool": 45.0,
    }


@pytest.mark.asyncio
async def test_stream_uses_default_idle_timeout_and_non_stream_keeps_gemini_timeout(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("NANOBOT_STREAM_IDLE_TIMEOUT_S", raising=False)
    monkeypatch.delenv("NANOBOT_GEMINI_TIMEOUT_S", raising=False)
    original_client = httpx.AsyncClient
    seen_timeouts: list[object] = []
    stream_body = (
        b"data: {\"candidates\":[{\"content\":{\"parts\":[{\"text\":\"stream-ok\"}]},"
        b"\"finishReason\":\"STOP\"}]}\n\n"
        b"data: [DONE]\n\n"
    )

    def handler(request: httpx.Request) -> httpx.Response:
        seen_timeouts.append(request.extensions.get("timeout"))
        if "alt=sse" in str(request.url):
            return httpx.Response(200, content=stream_body)
        return httpx.Response(
            200,
            json={
                "candidates": [
                    {
                        "content": {"parts": [{"text": "chat-ok"}]},
                        "finishReason": "STOP",
                    },
                ],
            },
        )

    def client_factory(**kwargs: object) -> httpx.AsyncClient:
        return original_client(transport=httpx.MockTransport(handler), **kwargs)  # type: ignore[arg-type]

    monkeypatch.setattr(gemini_provider_module.httpx, "AsyncClient", client_factory)

    default_provider = _provider()
    try:
        stream_response = await default_provider.chat_stream(
            [{"role": "user", "content": "hi"}], model="gemini-3-pro",
        )
        chat_response = await default_provider.chat(
            [{"role": "user", "content": "hi"}], model="gemini-3-pro",
        )
    finally:
        await default_provider.aclose()

    assert stream_response.content == "stream-ok"
    assert chat_response.content == "chat-ok"
    assert seen_timeouts == [
        {"connect": 15.0, "read": 360.0, "write": 120.0, "pool": 120.0},
        {"connect": 120.0, "read": 120.0, "write": 120.0, "pool": 120.0},
    ]

    monkeypatch.setenv("NANOBOT_GEMINI_TIMEOUT_S", "45")
    custom_provider = _provider()
    seen_timeouts.clear()
    try:
        custom_chat = await custom_provider.chat(
            [{"role": "user", "content": "hi"}], model="gemini-3-pro",
        )
    finally:
        await custom_provider.aclose()

    assert custom_chat.content == "chat-ok"
    assert seen_timeouts == [
        {"connect": 45.0, "read": 45.0, "write": 45.0, "pool": 45.0},
    ]
