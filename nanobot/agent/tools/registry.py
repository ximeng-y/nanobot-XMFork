from __future__ import annotations

import json
from typing import TYPE_CHECKING, Any, cast

from nanobot.agent.tools.base import Tool, ToolResult
from nanobot.agent.tools.context import ContextAware, current_request_context

if TYPE_CHECKING:
    from nanobot.runtime_context import RuntimeContextProvider

_ERROR_HINT = (
    "\n\n[Consider this result in the context of the user's goal "
    "and decide whether and how to proceed.]"
)

# 这些入口只使用受控文件操作，或不提供宿主机任意文件/进程访问。
# 其他普通轮次工具须根据实际的进程隔离或网络传输判断。
_BOT_MEMORY_SAFE_MODULES = frozenset({
    "nanobot.agent.tools.filesystem",
    "nanobot.agent.tools.apply_patch",
    "nanobot.agent.tools.search",
    "nanobot.agent.tools.web",
    "nanobot.agent.tools.message",
    "nanobot.agent.tools.subagent",
    "nanobot.agent.tools.sessions",
    "nanobot.agent.tools.session_messages",
    "nanobot.agent.tools.cron",
    "nanobot.agent.tools.image_generation",
    "nanobot.agent.tools.self",
    "nanobot.goal.tools",
})


def with_tool_error_hint(payload: str) -> str:
    """Append tool error guidance exactly once."""
    if payload.endswith(_ERROR_HINT):
        return payload
    return payload + _ERROR_HINT


def is_tool_error_result(result: Any) -> bool:
    return isinstance(result, ToolResult) and result.is_error


class ToolRegistry:
    """
    Registry for agent tools.

    Allows dynamic registration and execution of tools.
    """

    def __init__(self):
        self._tools: dict[str, Tool] = {}
        self._preferred_tools: dict[str, str] = {}
        self._cached_definitions: list[dict[str, Any]] | None = None

    def register(self, tool: Tool) -> None:
        """Register a tool."""
        self._tools[tool.name] = tool
        # 同名新实例不再继承旧工具被其他工具遮蔽的关系。
        self._preferred_tools.pop(tool.name, None)
        self._cached_definitions = None

    def unregister(self, name: str) -> None:
        """Unregister a tool by name."""
        self._tools.pop(name, None)
        self._cached_definitions = None

    def registered_tools(self) -> tuple[Tool, ...]:
        """供工具连接管理使用，不受当前轮次的可见性影响。"""
        return tuple(self._tools.values())

    def get(self, name: str) -> Tool | None:
        """Get a tool by name."""
        tool = self._tools.get(name)
        preferred = self._tools.get(self._preferred_tools.get(name, ""))
        if preferred is not None and self._available_in_turn(preferred):
            return None
        return tool if tool is not None and self._available_in_turn(tool) else None

    def prefer_tool(self, name: str, *, over: set[str]) -> None:
        """仅在首选工具本轮可用时隐藏替代工具，保留按权限选择的原生入口。"""
        self._preferred_tools.update(dict.fromkeys(over, name))

    @staticmethod
    def _available_in_turn(tool: Tool) -> bool:
        from nanobot.agent.bot_runtime import current_bot_binding
        from nanobot.session.keys import is_dream_session

        binding = current_bot_binding()
        request = current_request_context()
        if request is not None and is_dream_session(request.session_key or ""):
            return True
        if binding is None and (
            request is None or (request.persist_session and request.bot_id is None)
        ):
            return True
        if type(tool).__module__ in _BOT_MEMORY_SAFE_MODULES:
            return True
        if binding is None or binding.temporary or (request is not None and not request.persist_session):
            return False

        from nanobot.agent.tools.mcp import MCPPromptWrapper, MCPResourceWrapper, MCPToolWrapper
        from nanobot.agent.tools.shell import ExecTool

        if isinstance(tool, ExecTool):
            return tool.preserves_bot_memory(binding)
        return isinstance(tool, (MCPToolWrapper, MCPResourceWrapper, MCPPromptWrapper)) and (
            tool.uses_http_transport
        )

    def get_runtime_context_providers(self) -> list[RuntimeContextProvider]:
        """Return tool-owned providers in stable tool-name order."""
        providers: list[RuntimeContextProvider] = []
        for name in sorted(self._tools):
            tool = self.get(name)
            if tool is None:
                continue
            provider = tool.runtime_context_provider()
            if provider is not None:
                providers.append(provider)
        return providers

    @staticmethod
    def _lookup_key(name: str) -> str:
        """Normalize names for suggestions only; never for execution."""
        return "".join(ch.lower() for ch in name if ch.isalnum())

    def _suggest_name(self, name: str) -> str | None:
        key = self._lookup_key(str(name or ""))
        if not key:
            return None
        matches = [
            registered
            for registered in self._tools
            if self._lookup_key(registered) == key
        ]
        if len(matches) == 1:
            return matches[0]
        return None

    def has(self, name: str) -> bool:
        """Check if a tool is registered."""
        return self.get(name) is not None

    @staticmethod
    def _schema_name(schema: dict[str, Any]) -> str:
        """Extract a normalized tool name from either OpenAI or flat schemas."""
        fn = schema.get("function")
        if isinstance(fn, dict):
            name = cast(dict[str, Any], fn).get("name")
            if isinstance(name, str):
                return name
        name = schema.get("name")
        return name if isinstance(name, str) else ""

    def get_definitions(self) -> list[dict[str, Any]]:
        """Get tool definitions with stable ordering for cache-friendly prompts.

        Built-in tools are sorted first as a stable prefix, then MCP tools are
        sorted and appended. The result is cached until the next
        register/unregister call.
        """
        if self._cached_definitions is None:
            definitions = [tool.to_schema() for tool in self._tools.values()]
            builtins: list[dict[str, Any]] = []
            mcp_tools: list[dict[str, Any]] = []
            for schema in definitions:
                name = self._schema_name(schema)
                if name.startswith("mcp_"):
                    mcp_tools.append(schema)
                else:
                    builtins.append(schema)

            builtins.sort(key=self._schema_name)
            mcp_tools.sort(key=self._schema_name)
            self._cached_definitions = builtins + mcp_tools

        available = set(self.tool_names)
        return [
            schema for schema in self._cached_definitions
            if self._schema_name(schema) in available
        ]

    def prepare_call(
        self,
        name: str,
        params: Any,
    ) -> tuple[Tool | None, Any, str | None]:
        """Resolve and validate one tool call without changing argument values."""
        tool = self.get(name)
        if not tool:
            suggestion = self._suggest_name(str(name))
            hint = f" Did you mean '{suggestion}'? Tool names must match exactly." if suggestion else ""
            return None, params, (
                ToolResult.error(
                    f"Error: Tool '{name}' not found.{hint} Available: {', '.join(self.tool_names)}"
                )
            )
        # Compatibility for external tools that still implement the legacy
        # setter protocol. Built-ins read the authoritative ContextVar
        # directly and never copy routing state.
        if isinstance(tool, ContextAware) and (ctx := current_request_context()) is not None:
            tool.set_context(ctx)

        params = self._coerce_params(tool, params)
        if not isinstance(params, dict):
            return tool, params, (
                ToolResult.error(
                    f"Error: Tool '{name}' parameters must be a JSON object, got "
                    f"{type(params).__name__}. Use named parameters like "
                    'tool_name(param1="value1", param2="value2") matching the tool schema.'
                )
            )

        arguments = cast(dict[str, Any], params)
        errors = tool.validate_params(arguments)
        if errors:
            return tool, arguments, (
                ToolResult.error(f"Error: Invalid parameters for tool '{name}': " + "; ".join(errors))
            )
        return tool, arguments, None

    @classmethod
    def _coerce_argument_value(cls, value: Any) -> Any:
        if value is None:
            return {}
        if not isinstance(value, str):
            return value

        stripped = value.strip()
        if not stripped:
            return {}

        if not stripped.startswith(("{", "[")):
            return value

        try:
            parsed = json.loads(stripped)
        except Exception:
            return value

        return parsed

    @classmethod
    def _coerce_params(cls, tool: Tool, params: Any) -> Any:
        params = cls._coerce_argument_value(params)
        return cls._unwrap_arguments_payload(tool, params)

    @classmethod
    def _unwrap_arguments_payload(cls, tool: Tool, params: Any) -> Any:
        if not isinstance(params, dict):
            return params
        arguments_payload = cast(dict[str, Any], params)
        if set(arguments_payload) != {"arguments"}:
            return arguments_payload
        properties = (tool.parameters or {}).get("properties", {})
        if isinstance(properties, dict) and "arguments" in properties:
            return arguments_payload
        return cls._coerce_argument_value(arguments_payload.get("arguments"))

    async def execute(self, name: str, params: Any) -> Any:
        """Execute a tool by name with given parameters."""
        tool, params, error = self.prepare_call(name, params)
        if error:
            return ToolResult.error(with_tool_error_hint(str(error)))

        try:
            assert tool is not None  # guarded by prepare_call()
            result = await tool.execute(**params)
            if is_tool_error_result(result):
                return ToolResult.error(
                    with_tool_error_hint(str(result)),
                    error_code=result.error_code if isinstance(result, ToolResult) else None,
                )
            return result
        except Exception as e:
            return ToolResult.error(with_tool_error_hint(f"Error executing {name}: {str(e)}"))

    @property
    def tool_names(self) -> list[str]:
        """Get list of registered tool names."""
        return [name for name in self._tools if self.get(name) is not None]

    def __len__(self) -> int:
        return len(self.tool_names)

    def __contains__(self, name: str) -> bool:
        return self.has(name)
