"""Gemini 原生 GenerateContent 适配器。

只使用现有 httpx 与标准库完成请求组装、SSE 读取和响应投影；不引入
Google SDK。完整原生 Content 通过 ``ProviderReplay`` 保存，供同一来源的
后续请求原样回传，从而保护服务端可复用的输入前缀。
"""

from __future__ import annotations

import asyncio
import json
import os
import re
import uuid
from collections.abc import AsyncIterator, Awaitable, Callable, Mapping
from copy import deepcopy
from typing import TYPE_CHECKING, Any, cast
from urllib.parse import quote, urlencode, urlsplit, urlunsplit

import httpx
from loguru import logger

from nanobot.llm_usage.types import LLMUsage
from nanobot.providers.base import (
    LLMProvider,
    LLMResponse,
    ToolCallRequest,
    build_stream_request_timeout,
    resolve_stream_idle_timeout_s,
    tool_arguments_object_for_replay,
)
from nanobot.providers.images import prepare_message_images
from nanobot.providers.replay import (
    GEMINI_GENERATE_CONTENT,
    ProviderReplay,
    content_parts,
)

if TYPE_CHECKING:
    from nanobot.providers.registry import ProviderSpec

_DEFAULT_BASE = "https://generativelanguage.googleapis.com/v1beta"
_REQUEST_TIMEOUT_ENV = "NANOBOT_GEMINI_TIMEOUT_S"
_DEFAULT_REQUEST_TIMEOUT_S = 120.0

# 通用档位与官方 thinkingLevel 枚举一一对应；其余取值无法保证等价。
_THINKING_LEVELS = {
    "minimal": "MINIMAL",
    "low": "LOW",
    "medium": "MEDIUM",
    "high": "HIGH",
    "xhigh": "XHIGH",
}

_FILTER_REASONS = frozenset({
    "SAFETY",
    "RECITATION",
    "BLOCKLIST",
    "PROHIBITED_CONTENT",
    "SPII",
    "IMAGE_SAFETY",
    "LANGUAGE",
})

_USAGE_COUNT_FIELDS = (
    "promptTokenCount",
    "candidatesTokenCount",
    "cachedContentTokenCount",
    "totalTokenCount",
)


class UnsupportedReasoningEffortError(ValueError):
    """通用档位在原生协议中没有等价取值。"""


def _float_env(name: str, default: float) -> float:
    raw = os.environ.get(name)
    if raw is None or not raw.strip():
        return default
    try:
        value = float(raw)
    except (TypeError, ValueError):
        logger.warning("Ignoring invalid {}={!r}; using {}", name, raw, default)
        return default
    if value <= 0:
        logger.warning("Ignoring non-positive {}={!r}; using {}", name, raw, default)
        return default
    return value


def normalize_base_url(api_base: str | None) -> tuple[str, dict[str, str]]:
    """把配置地址收敛成一个原生协议基地址，并返回其原有 query。"""
    raw = (api_base or _DEFAULT_BASE).strip()
    if not raw:
        raw = _DEFAULT_BASE
    parsed = urlsplit(raw)
    path = parsed.path.rstrip("/")
    if path.endswith("/openai"):
        # 内置兼容默认地址以 /v1beta/openai/ 结尾。
        path = path[: -len("/openai")]
    elif path.endswith("/v1"):
        path = path[: -len("/v1")] + "/v1beta"
    elif not path:
        path = "/v1beta"
    query: dict[str, str] = {}
    if parsed.query:
        for key, value in (item.split("=", 1) if "=" in item else (item, "")
                           for item in parsed.query.split("&") if item):
            query[key] = value
    return urlunsplit((parsed.scheme, parsed.netloc, path, "", "")), query


def _content_blocks(content: Any) -> list[dict[str, Any]]:
    """把消息正文规整为块列表，便于按原顺序转换。"""
    if isinstance(content, list):
        blocks: list[dict[str, Any]] = []
        for item in cast(list[object], content):
            if isinstance(item, dict):
                blocks.append(cast(dict[str, Any], item))
            elif isinstance(item, str):
                blocks.append({"type": "text", "text": item})
            else:
                blocks.append({"type": "text", "text": str(item)})
        return blocks
    if content is None:
        return []
    return [{"type": "text", "text": str(content)}]


def _inline_image(block: Mapping[str, Any]) -> dict[str, Any] | None:
    """把已有的 data URI 图片块转换为原生 inlineData。"""
    if block.get("type") != "image_url":
        return None
    container = block.get("image_url")
    if not isinstance(container, Mapping):
        return None
    url = cast(Mapping[str, Any], container).get("url")
    if not isinstance(url, str):
        return None
    match = re.match(r"data:([^;,]+);base64,(.+)", url, re.DOTALL)
    if match is None:
        return None
    return {
        "inlineData": {
            "mimeType": match.group(1),
            "data": match.group(2),
        },
    }


def _tool_result_object(content: Any) -> dict[str, Any]:
    """工具结果必须回传 JSON 对象，文本结果稳定包成 result 字段。"""
    if isinstance(content, dict):
        return deepcopy(cast(dict[str, Any], content))
    if isinstance(content, list):
        blocks = _content_blocks(content)
        texts = [str(block.get("text", "")) for block in blocks if block.get("type") == "text"]
        if len(texts) == len(blocks):
            return {"result": "\n".join(texts)}
        return {"result": deepcopy(blocks)}
    return {"result": "" if content is None else str(content)}


class GeminiProvider(LLMProvider):
    """Gemini 原生 GenerateContent 请求适配器。"""

    def __init__(
        self,
        api_key: str | None = None,
        api_base: str | None = None,
        default_model: str = "gemini-3-pro",
        extra_headers: dict[str, str] | None = None,
        *,
        provider_name: str = "gemini",
        extra_body: dict[str, Any] | None = None,
        extra_query: dict[str, str] | None = None,
        proxy: str | None = None,
        spec: ProviderSpec | None = None,
    ) -> None:
        super().__init__(api_key, api_base, provider_name=provider_name)
        self.default_model = default_model
        self._spec = spec
        self._extra_body = dict(extra_body or {})
        self._base_url, base_query = normalize_base_url(api_base)
        self._base_query: dict[str, str] = {**base_query, **(extra_query or {})}
        self._proxy = proxy or None
        self._default_headers = {"x-goog-api-key": api_key or "no-key"}
        if extra_headers:
            self._default_headers.update(extra_headers)
        self._client: httpx.AsyncClient | None = None
        self._client_lock = asyncio.Lock()

    # ------------------------------------------------------------------ 客户端

    async def _ensure_client(self) -> httpx.AsyncClient:
        if self._client is not None:
            return self._client
        async with self._client_lock:
            if self._client is None:
                # 代理只来自项目配置，避免与隐式环境代理形成两套来源。
                self._client = httpx.AsyncClient(
                    proxy=self._proxy,
                    trust_env=False,
                    timeout=_float_env(_REQUEST_TIMEOUT_ENV, _DEFAULT_REQUEST_TIMEOUT_S),
                )
        return self._client

    async def aclose(self) -> None:
        client = self._client
        self._client = None
        if client is not None:
            await client.aclose()

    def get_default_model(self) -> str:
        return self.default_model

    @property
    def preserves_user_message_boundaries(self) -> bool:
        return True

    # ------------------------------------------------------------------ 请求

    def _request_model_name(self, model: str) -> str:
        """只去除连接前缀和可识别的 models/ 前缀。"""
        name = self._spec.request_model_name(model) if self._spec is not None else model
        if name.startswith("models/"):
            name = name[len("models/"):]
        return name

    def _request_url(self, model: str, method: str) -> str:
        query = dict(self._base_query)
        if method == "streamGenerateContent":
            query["alt"] = "sse"
        encoded = urlencode(query)
        suffix = f"?{encoded}" if encoded else ""
        return (
            f"{self._base_url}/models/{quote(model, safe='/')}:{method}{suffix}"
        )

    @staticmethod
    def _system_parts(messages: list[dict[str, Any]]) -> list[dict[str, Any]]:
        parts: list[dict[str, Any]] = []
        for message in messages:
            if message.get("role") != "system":
                continue
            for block in _content_blocks(message.get("content")):
                if block.get("type") == "text":
                    text = block.get("text")
                    if isinstance(text, str) and text:
                        parts.append({"text": text})
        return parts

    def _replay_for(self, message: Mapping[str, Any], model: str) -> dict[str, Any] | None:
        replay = ProviderReplay.from_record(message.get("provider_replay"))
        if replay is None:
            return None
        if not replay.matches(
            protocol=GEMINI_GENERATE_CONTENT,
            provider=self.provider_name,
            model=model,
        ):
            return None
        return deepcopy(replay.content)

    @staticmethod
    def _assistant_content(
        message: Mapping[str, Any], replay_content: dict[str, Any] | None,
    ) -> tuple[dict[str, Any], list[dict[str, Any]]]:
        """返回原生 model Content 与其有序 functionCall 列表。"""
        if replay_content is not None:
            content = replay_content
            content["role"] = "model"
            calls = [
                cast(dict[str, Any], part["functionCall"])
                for part in content_parts(replay_content)
                if isinstance(part.get("functionCall"), dict)
            ]
            return content, calls

        parts: list[dict[str, Any]] = []
        text = message.get("content")
        for block in _content_blocks(text):
            if block.get("type") == "text":
                value = block.get("text")
                if isinstance(value, str) and value:
                    parts.append({"text": value})
        calls: list[dict[str, Any]] = []
        for raw in cast(list[object], message.get("tool_calls") or []):
            if not isinstance(raw, dict):
                continue
            call = cast(dict[str, Any], raw)
            function = cast(dict[str, Any], call.get("function") or {})
            native_call: dict[str, Any] = {
                "name": function.get("name", ""),
                "args": tool_arguments_object_for_replay(function.get("arguments")),
            }
            parts.append({"functionCall": native_call})
            calls.append(native_call)
        if not parts:
            parts.append({"text": ""})
        return {"role": "model", "parts": parts}, calls

    def _convert_contents(
        self, messages: list[dict[str, Any]], model: str,
    ) -> list[dict[str, Any]]:
        contents: list[dict[str, Any]] = []
        # 内部执行 ID -> 原生调用身份，用于回传 functionResponse。
        call_identity: dict[str, tuple[str, str | None]] = {}
        for message in messages:
            role = message.get("role")
            if role == "system":
                continue
            if role == "assistant":
                replay_content = self._replay_for(message, model)
                content, native_calls = self._assistant_content(message, replay_content)
                canonical = [
                    cast(dict[str, Any], raw)
                    for raw in cast(list[object], message.get("tool_calls") or [])
                    if isinstance(raw, dict)
                ]
                for index, call in enumerate(canonical):
                    call_id = call.get("id")
                    if not isinstance(call_id, str) or not call_id:
                        continue
                    native = native_calls[index] if index < len(native_calls) else None
                    function = cast(dict[str, Any], call.get("function") or {})
                    native_id = native.get("id") if native is not None else None
                    call_identity[call_id] = (
                        str(function.get("name", "")),
                        native_id if isinstance(native_id, str) and native_id else None,
                    )
                contents.append(content)
                continue
            if role == "tool":
                part = self._tool_response_part(message, call_identity)
                if contents and contents[-1].get("role") == "user" and _is_tool_group(
                    contents[-1],
                ):
                    cast(list[Any], contents[-1]["parts"]).append(part)
                else:
                    contents.append({"role": "user", "parts": [part]})
                continue
            parts: list[dict[str, Any]] = []
            for block in _content_blocks(message.get("content")):
                if block.get("type") == "text":
                    value = block.get("text")
                    if isinstance(value, str) and value:
                        parts.append({"text": value})
                    continue
                image = _inline_image(block)
                if image is not None:
                    parts.append(image)
            if parts:
                contents.append({"role": "user", "parts": parts})
        return contents

    @staticmethod
    def _tool_response_part(
        message: Mapping[str, Any], call_identity: Mapping[str, tuple[str, str | None]],
    ) -> dict[str, Any]:
        call_id = message.get("tool_call_id")
        identity = call_identity.get(str(call_id)) if call_id else None
        name = identity[0] if identity is not None else str(message.get("name") or "tool")
        function_response: dict[str, Any] = {
            "name": name,
            "response": _tool_result_object(message.get("content")),
        }
        native_id = identity[1] if identity is not None else None
        if native_id:
            function_response["id"] = native_id
        return {"functionResponse": function_response}

    @staticmethod
    def _tool_declarations(tools: list[dict[str, Any]] | None) -> list[dict[str, Any]]:
        declarations: list[dict[str, Any]] = []
        for tool in tools or []:
            function = tool.get("function") if isinstance(tool.get("function"), dict) else tool
            record = cast(dict[str, Any], function)
            name = record.get("name")
            if not isinstance(name, str) or not name:
                continue
            declaration: dict[str, Any] = {
                "name": name,
                "description": record.get("description", ""),
                "parametersJsonSchema": record.get(
                    "parameters", {"type": "object", "properties": {}},
                ),
            }
            declarations.append(declaration)
        return declarations

    @staticmethod
    def _tool_config(
        tool_choice: str | dict[str, Any] | None,
    ) -> dict[str, Any] | None:
        if tool_choice is None or tool_choice == "auto":
            mode = "AUTO"
        elif tool_choice == "required":
            mode = "ANY"
        elif tool_choice == "none":
            mode = "NONE"
        elif isinstance(tool_choice, dict):
            function = cast(dict[str, Any], tool_choice.get("function") or {})
            name = function.get("name")
            if not isinstance(name, str) or not name:
                mode = "AUTO"
            else:
                return {
                    "functionCallingConfig": {
                        "mode": "ANY",
                        "allowedFunctionNames": [name],
                    },
                }
        else:
            mode = "AUTO"
        return {"functionCallingConfig": {"mode": mode}}

    @staticmethod
    def _thinking_config(reasoning_effort: str | None) -> dict[str, Any]:
        effort = (reasoning_effort or "").strip().lower()
        if not effort:
            return {}
        level = _THINKING_LEVELS.get(effort)
        if level is None:
            raise UnsupportedReasoningEffortError(
                f"Gemini native requests have no equivalent for reasoning_effort="
                f"'{reasoning_effort}'. Use minimal, low, medium, high or xhigh, "
                "or set generationConfig.thinkingConfig explicitly."
            )
        return {"thinkingConfig": {"thinkingLevel": level}}

    def _build_body(
        self,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]] | None,
        model: str,
        max_tokens: int,
        temperature: float,
        reasoning_effort: str | None,
        tool_choice: str | dict[str, Any] | None,
    ) -> dict[str, Any]:
        explicit = deepcopy(self._extra_body)
        body: dict[str, Any] = {}
        system_parts = self._system_parts(messages)
        if system_parts:
            body["systemInstruction"] = {"parts": system_parts}
        body["contents"] = self._convert_contents(messages, model)

        generation: dict[str, Any] = {"temperature": temperature}
        if max_tokens:
            generation["maxOutputTokens"] = max(1, int(max_tokens))
        explicit_generation = explicit.pop("generationConfig", None)
        if isinstance(explicit_generation, Mapping):
            # 显式配置按单元覆盖默认值；thinkingConfig 整块替换，不拼接。
            for key, value in cast(Mapping[str, Any], explicit_generation).items():
                generation[key] = deepcopy(value)
        if "thinkingConfig" not in generation:
            generation.update(self._thinking_config(reasoning_effort))
        if generation:
            body["generationConfig"] = generation

        declarations = self._tool_declarations(tools)
        if declarations and "tools" not in explicit:
            body["tools"] = [{"functionDeclarations": declarations}]
            tool_config = self._tool_config(tool_choice)
            if tool_config is not None:
                body["toolConfig"] = tool_config
        for key, value in explicit.items():
            body[key] = deepcopy(value)
        return body

    # ------------------------------------------------------------------ 响应

    @staticmethod
    def _finish_reason(raw: str | None, tool_calls: list[ToolCallRequest]) -> str:
        reason = (raw or "").upper()
        if reason in _FILTER_REASONS:
            return "content_filter"
        if not reason:
            return "tool_calls" if tool_calls else "stop"
        if reason == "STOP":
            return "tool_calls" if tool_calls else "stop"
        if reason == "MAX_TOKENS":
            return "length"
        # MALFORMED_FUNCTION_CALL、UNEXPECTED_TOOL_CALL、OTHER 等均视为失败。
        return "error"

    @staticmethod
    def _project_parts(
        parts: list[dict[str, Any]],
    ) -> tuple[str | None, str | None, list[ToolCallRequest]]:
        texts: list[str] = []
        thoughts: list[str] = []
        tool_calls: list[ToolCallRequest] = []
        for part in parts:
            text = part.get("text")
            if isinstance(text, str):
                if part.get("thought") is True:
                    thoughts.append(text)
                elif text:
                    texts.append(text)
                continue
            function_call = part.get("functionCall")
            if isinstance(function_call, Mapping):
                call = cast(Mapping[str, Any], function_call)
                raw_id = call.get("id")
                call_id = raw_id if isinstance(raw_id, str) and raw_id else _internal_tool_id()
                tool_calls.append(ToolCallRequest(
                    id=call_id,
                    name=str(call.get("name") or ""),
                    arguments=deepcopy(call.get("args", {})),
                ))
        return ("".join(texts) or None, "".join(thoughts) or None, tool_calls)

    @staticmethod
    def _merge_usage_counts(counts: dict[str, int], metadata: Any) -> None:
        """按字段覆盖累计值；缺失或无效字段保留之前已收到的计数。"""
        if not isinstance(metadata, Mapping):
            return
        data = cast(Mapping[str, Any], metadata)
        for key in _USAGE_COUNT_FIELDS:
            value = data.get(key)
            if _is_count(value):
                counts[key] = cast(int, value)

    @classmethod
    def _usage(cls, metadata: Any) -> LLMUsage | None:
        counts: dict[str, int] = {}
        cls._merge_usage_counts(counts, metadata)
        return cls._usage_from_counts(counts)

    @staticmethod
    def _usage_from_counts(counts: Mapping[str, int]) -> LLMUsage | None:
        prompt = counts.get("promptTokenCount")
        candidates = counts.get("candidatesTokenCount")
        if prompt is None or candidates is None:
            return None
        return LLMUsage.reported(
            input_tokens=prompt,
            output_tokens=candidates,
            total_tokens=counts.get("totalTokenCount"),
            cache_read_tokens=counts.get("cachedContentTokenCount"),
            cache_write_tokens=None,
        )

    def _response_from_payload(
        self, payload: Mapping[str, Any], model: str,
    ) -> LLMResponse:
        candidates = payload.get("candidates")
        candidate = (
            cast(list[dict[str, Any]], candidates)[0]
            if isinstance(candidates, list) and candidates
            and isinstance(cast(list[object], candidates)[0], dict)
            else None
        )
        usage = self._usage(payload.get("usageMetadata"))
        if candidate is None:
            feedback = payload.get("promptFeedback")
            blocked = (
                isinstance(feedback, Mapping)
                and cast(Mapping[str, Any], feedback).get("blockReason") is not None
            )
            if blocked:
                return LLMResponse(
                    content=None, finish_reason="content_filter", usage=usage,
                )
            return LLMResponse(
                content="Error calling LLM: Gemini response contained no candidates.",
                finish_reason="error",
                error_kind="server_error",
                error_should_retry=True,
                usage=usage,
            )

        content = candidate.get("content")
        native_content = deepcopy(dict(cast(Mapping[str, Any], content))) if isinstance(
            content, Mapping
        ) else {}
        parts = content_parts(native_content)
        text, thoughts, tool_calls = self._project_parts(parts)
        finish_reason = self._finish_reason(
            candidate.get("finishReason") if isinstance(candidate.get("finishReason"), str)
            else None,
            tool_calls,
        )
        replay = None
        if finish_reason != "error" and parts:
            native_content["role"] = "model"
            replay = ProviderReplay(
                protocol=GEMINI_GENERATE_CONTENT,
                provider=self.provider_name,
                model=model,
                content=native_content,
            )
        return LLMResponse(
            content=text,
            tool_calls=tool_calls if finish_reason != "content_filter" else [],
            finish_reason=finish_reason,
            usage=usage,
            reasoning_content=thoughts,
            provider_replay=replay,
        )

    @classmethod
    def _error_response(
        cls, status_code: int, headers: Any, body: str,
    ) -> LLMResponse:
        message = body.strip()[:500]
        error_type: str | None = None
        error_code: str | None = None
        try:
            parsed = json.loads(body)
        except Exception:
            parsed = None
        if isinstance(parsed, dict):
            error = cast(dict[str, Any], parsed).get("error")
            if isinstance(error, dict):
                detail = cast(dict[str, Any], error)
                status = detail.get("status")
                if isinstance(status, str) and status:
                    error_type = status
                code = detail.get("code")
                if isinstance(code, int) and not isinstance(code, bool):
                    error_code = str(code)
                text = detail.get("message")
                if isinstance(text, str) and text.strip():
                    message = text.strip()[:500]
        retry_after = cls._extract_retry_after_from_headers(headers)
        error_kind: str | None = None
        if status_code in {408, 504}:
            error_kind = "timeout"
        return LLMResponse(
            content=f"Error calling LLM: HTTP {status_code}: {message}" if message else (
                f"Error calling LLM: HTTP {status_code}"
            ),
            finish_reason="error",
            retry_after=retry_after,
            error_status_code=status_code,
            error_kind=error_kind,
            error_type=error_type,
            error_code=error_code,
            error_retry_after_s=retry_after,
        )

    # ------------------------------------------------------------------ 调用

    async def chat(
        self,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]] | None = None,
        model: str | None = None,
        max_tokens: int = 4096,
        temperature: float = 0.7,
        reasoning_effort: str | None = None,
        tool_choice: str | dict[str, Any] | None = None,
    ) -> LLMResponse:
        model_name = self._request_model_name(model or self.default_model)
        try:
            body = self._build_body(
                await prepare_message_images(messages), tools, model_name,
                max_tokens, temperature, reasoning_effort, tool_choice,
            )
        except UnsupportedReasoningEffortError as exc:
            return LLMResponse(
                content=f"Error calling LLM: {exc}",
                finish_reason="error",
                error_kind="invalid_reasoning_effort",
                error_should_retry=False,
            )
        client = await self._ensure_client()
        try:
            response = await client.post(
                self._request_url(model_name, "generateContent"),
                json=body,
                headers=self._default_headers,
            )
        except httpx.HTTPError as exc:
            return self._error_response_from_exception(exc)
        if response.status_code >= 400:
            return self._error_response(response.status_code, response.headers, response.text)
        try:
            payload = response.json()
        except Exception:
            return LLMResponse(
                content="Error calling LLM: Gemini response was not valid JSON.",
                finish_reason="error",
                error_kind="server_error",
                error_should_retry=True,
            )
        if not isinstance(payload, Mapping):
            return LLMResponse(
                content="Error calling LLM: Gemini response was not a JSON object.",
                finish_reason="error",
                error_kind="server_error",
                error_should_retry=True,
            )
        return self._response_from_payload(cast(Mapping[str, Any], payload), model_name)

    async def chat_stream(
        self,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]] | None = None,
        model: str | None = None,
        max_tokens: int = 4096,
        temperature: float = 0.7,
        reasoning_effort: str | None = None,
        tool_choice: str | dict[str, Any] | None = None,
        on_content_delta: Callable[[str], Awaitable[None]] | None = None,
        on_thinking_delta: Callable[[str], Awaitable[None]] | None = None,
        on_tool_call_delta: Callable[[dict[str, Any]], Awaitable[None]] | None = None,
    ) -> LLMResponse:
        _ = on_tool_call_delta
        model_name = self._request_model_name(model or self.default_model)
        try:
            body = self._build_body(
                await prepare_message_images(messages), tools, model_name,
                max_tokens, temperature, reasoning_effort, tool_choice,
            )
        except UnsupportedReasoningEffortError as exc:
            return LLMResponse(
                content=f"Error calling LLM: {exc}",
                finish_reason="error",
                error_kind="invalid_reasoning_effort",
                error_should_retry=False,
            )
        idle_timeout_s = resolve_stream_idle_timeout_s()
        client = await self._ensure_client()
        stream_timeout = build_stream_request_timeout(
            idle_timeout_s,
            write_timeout_s=client.timeout.write,
            pool_timeout_s=client.timeout.pool,
        )
        parts: list[dict[str, Any]] = []
        texts: list[str] = []
        thoughts: list[str] = []
        finish_raw: str | None = None
        usage_counts: dict[str, int] = {}
        blocked = False
        try:
            async with client.stream(
                "POST",
                self._request_url(model_name, "streamGenerateContent"),
                json=body,
                headers=self._default_headers,
                timeout=stream_timeout,
            ) as response:
                if response.status_code >= 400:
                    raw = (await response.aread()).decode("utf-8", "replace")
                    return self._error_response(
                        response.status_code, response.headers, raw,
                    )
                async for payload in _iter_sse_payloads(response, idle_timeout_s):
                    candidates = payload.get("candidates")
                    candidate = (
                        cast(list[dict[str, Any]], candidates)[0]
                        if isinstance(candidates, list) and candidates
                        and isinstance(cast(list[object], candidates)[0], dict)
                        else None
                    )
                    metadata = payload.get("usageMetadata")
                    if isinstance(metadata, Mapping):
                        self._merge_usage_counts(usage_counts, metadata)
                    feedback = payload.get("promptFeedback")
                    if (
                        candidate is None and isinstance(feedback, Mapping)
                        and cast(Mapping[str, Any], feedback).get("blockReason") is not None
                    ):
                        blocked = True
                        continue
                    if candidate is None:
                        continue
                    content = candidate.get("content")
                    if isinstance(content, Mapping):
                        for part in content_parts(cast(dict[str, Any], content)):
                            parts.append(part)
                            text = part.get("text")
                            if not isinstance(text, str):
                                continue
                            if part.get("thought") is True:
                                thoughts.append(text)
                                if text and on_thinking_delta is not None:
                                    await on_thinking_delta(text)
                            elif text:
                                texts.append(text)
                                if on_content_delta is not None:
                                    await on_content_delta(text)
                    reason = candidate.get("finishReason")
                    if isinstance(reason, str) and reason:
                        finish_raw = reason
        except asyncio.TimeoutError:
            return LLMResponse(
                content=(
                    f"Error calling LLM: stream stalled for more than "
                    f"{idle_timeout_s:g} seconds"
                ),
                finish_reason="error",
                error_kind="timeout",
            )
        except httpx.HTTPError as exc:
            return self._error_response_from_exception(exc)

        usage = self._usage_from_counts(usage_counts)
        if blocked and not parts:
            return LLMResponse(content=None, finish_reason="content_filter", usage=usage)
        if finish_raw is None:
            return LLMResponse(
                content="Error calling LLM: Gemini stream ended before a finish reason was received.",
                finish_reason="error",
                error_kind="connection",
                error_should_retry=True,
                usage=usage,
            )

        _, _, tool_calls = self._project_parts(parts)
        finish_reason = self._finish_reason(finish_raw, tool_calls)
        replay = None
        if finish_reason != "error" and parts:
            replay = ProviderReplay(
                protocol=GEMINI_GENERATE_CONTENT,
                provider=self.provider_name,
                model=model_name,
                content={"role": "model", "parts": deepcopy(parts)},
            )
        return LLMResponse(
            content="".join(texts) or None,
            tool_calls=tool_calls if finish_reason != "content_filter" else [],
            finish_reason=finish_reason,
            usage=usage,
            reasoning_content="".join(thoughts) or None,
            provider_replay=replay,
        )


def _is_count(value: object) -> bool:
    return isinstance(value, int) and not isinstance(value, bool) and value >= 0


def _internal_tool_id() -> str:
    return f"call_{uuid.uuid4().hex[:24]}"


def _is_tool_group(content: Mapping[str, Any]) -> bool:
    parts = content.get("parts")
    if not isinstance(parts, list) or not parts:
        return False
    return all(
        isinstance(part, Mapping) and "functionResponse" in cast(Mapping[str, Any], part)
        for part in cast(list[object], parts)
    )


async def _iter_sse_payloads(
    response: httpx.Response, idle_timeout_s: float,
) -> AsyncIterator[dict[str, Any]]:
    """按空行切分 SSE 事件，只解析 data 行。

    空闲超时按网络读取衡量：任何一行到达都会重置等待，因此长时间但持续
    活跃的生成流不会被整段超时打断。
    """
    lines = response.aiter_lines()
    buffer: list[str] = []
    while True:
        try:
            line = await asyncio.wait_for(lines.__anext__(), timeout=idle_timeout_s)
        except StopAsyncIteration:
            break
        if line == "":
            payload = _decode_event(buffer)
            buffer = []
            if payload is not None:
                yield payload
            continue
        if line.startswith(":"):
            continue
        if line.startswith("data:"):
            buffer.append(line[len("data:"):].lstrip())
    payload = _decode_event(buffer)
    if payload is not None:
        yield payload


def _decode_event(data_lines: list[str]) -> dict[str, Any] | None:
    if not data_lines:
        return None
    raw = "\n".join(data_lines).strip()
    if not raw or raw == "[DONE]":
        return None
    try:
        parsed = json.loads(raw)
    except Exception:
        logger.debug("Ignoring non-JSON Gemini stream event ({} bytes)", len(raw))
        return None
    return cast(dict[str, Any], parsed) if isinstance(parsed, dict) else None
