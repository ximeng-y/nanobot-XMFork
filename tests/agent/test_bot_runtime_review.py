"""PR #34 核心运行时的离线功能验证，所有数据均为临时 fixture。"""

from __future__ import annotations

import asyncio
from copy import deepcopy
from functools import partial
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock

import pytest

from nanobot.agent.bot_runtime import BotRuntimeResolver, bot_turn_context
from nanobot.agent.loop import AgentLoop
from nanobot.agent.pending_inputs import PendingInputs
from nanobot.agent.tools.base import Tool
from nanobot.agent.tools.context import RequestContext, request_context
from nanobot.agent.tools.image_generation import ImageGenerationTool
from nanobot.agent.tools.image_generation_config import ImageGenerationToolConfig
from nanobot.agent.tools.message import MessageTool
from nanobot.agent.tools.registry import ToolRegistry
from nanobot.agent.tools.shell import ExecTool
from nanobot.bots import migrate_workspace
from nanobot.bus.events import InboundMessage
from nanobot.bus.queue import MessageBus
from nanobot.config import loader
from nanobot.execution.files import exclude_file_paths
from nanobot.providers.base import GenerationSettings, LLMProvider, LLMResponse, ToolCallRequest
from nanobot.providers.image_generation import ImageGenerationError
from nanobot.security.workspace_access import bind_workspace_scope, reset_workspace_scope
from nanobot.security.workspace_policy import WorkspaceBoundaryError
from nanobot.session.manager import Session, SessionPolicy
from nanobot.session.memory_settings import SESSION_MEMORY_METADATA_KEY, SessionMemorySettings


@pytest.fixture(autouse=True)
def _fixture_instance(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(loader, "_current_config_path", tmp_path.parent / "instance" / "config.json")


class _Provider(LLMProvider):
    """只返回预设响应，不连接模型或启动 Shell。"""

    def __init__(self, responses: list[LLMResponse] | None = None) -> None:
        super().__init__(provider_name="fixture")
        self.generation = GenerationSettings(max_tokens=2048)
        self.responses = list(responses or [])
        self.requests: list[dict[str, Any]] = []

    def get_default_model(self) -> str:
        return "fixture-model"

    def estimate_prompt_tokens(self, messages, tools=None, model=None) -> tuple[int, str]:
        return 100, "fixture"

    async def chat(self, messages, tools=None, **kwargs) -> LLMResponse:
        self.requests.append(deepcopy({"messages": messages, "tools": tools}))
        return self.responses.pop(0) if self.responses else LLMResponse(content="fixture checkpoint")


def _loop(workspace: Path, *, provider: _Provider, runtime=None) -> AgentLoop:
    return AgentLoop(
        bus=MessageBus(),
        workspace=workspace,
        provider=provider,
        bot_runtime=runtime,
        context_window_tokens=16_000,
        restrict_to_workspace=True,
    )


class _GenericTool(Tool):
    _plugin_discoverable = False

    @property
    def name(self) -> str:
        return "fixture_extension"

    @property
    def description(self) -> str:
        return "Offline general tool fixture."

    @property
    def parameters(self) -> dict[str, Any]:
        return {"type": "object"}

    async def execute(self, **kwargs) -> str:
        raise AssertionError("General tools must be rejected before execution.")

    def runtime_context_provider(self):
        async def context(request):
            raise AssertionError("Filtered tools must not contribute prompt context.")
        return context


@pytest.mark.parametrize("a_enabled", [False, True])
@pytest.mark.parametrize("direct_compact", [False, True])
async def test_rebind_preserves_source_history_and_new_b_turns(
    tmp_path: Path, a_enabled: bool, direct_compact: bool,
) -> None:
    registry = migrate_workspace(tmp_path)
    a = registry.create("Bot A", memory={
        "use_global": a_enabled, "contribute_global": a_enabled, "enable_local": a_enabled,
    })
    b = registry.create("Bot B", memory={
        "use_global": True, "contribute_global": True, "enable_local": True,
    })
    runtime = BotRuntimeResolver(tmp_path, registry=registry)
    runtime.bind_channel("feishu", a.id)
    provider = _Provider()
    loop = _loop(tmp_path, provider=provider, runtime=runtime)
    key = "feishu.office:fixture-chat"
    try:
        await loop.process_direct("A original fixture note", session_key=key, channel="feishu.office")
        original = await loop.sessions.state.get(key)
        original_messages = deepcopy(original.messages)
        global_store = runtime.global_store()
        a_store = runtime.local_store(a.id)
        b_store = runtime.local_store(b.id)
        for store in (global_store, a_store, b_store):
            store._cursor_file.write_text("7", encoding="utf-8")
            store._dream_cursor_file.write_text("3", encoding="utf-8")

        runtime.bind_channel("feishu", b.id)
        if direct_compact:
            await loop.process_direct("/compact", session_key=key, channel="feishu.office")
            after_command = await loop.sessions.state.get(key)
            assert after_command.metadata["bot_id"] == b.id
            assert after_command.generation == original.generation
            assert after_command.messages[:len(original_messages)] == original_messages
            assert not b_store._read_entries()
            if not a_enabled:
                assert not global_store._read_entries()

        await loop.process_direct("B new fixture note", session_key=key, channel="feishu.office")
        provider.responses.append(LLMResponse(content="A original fixture note; B new fixture note"))
        await loop.process_direct("/compact", session_key=key, channel="feishu.office")
        current = await loop.sessions.state.get(key)
        assert current.key == key
        assert current.generation == original.generation
        assert current.metadata["bot_id"] == b.id
        assert current.messages[:len(original_messages)] == original_messages
        assert any("B new fixture note" in str(row.get("content")) for row in current.messages)
        assert current.last_archived > original.last_archived
        assert current.metadata["_last_summary"]["text"]

        a_entries = a_store._read_entries()
        b_entries = b_store._read_entries()
        global_entries = global_store._read_entries()
        assert bool(a_entries) is a_enabled
        assert b_entries and global_entries
        for entry in b_entries:
            assert entry["bot_id"] == b.id
            assert entry["channel"] == "feishu"
            assert "B new fixture note" in entry["content"]
            assert "A original fixture note" not in entry["content"]
            assert entry["session_key"] == key
        for entry in a_entries:
            assert entry["bot_id"] == a.id
            assert "A original fixture note" in entry["content"]
            assert "B new fixture note" not in entry["content"]
        assert {entry["bot_id"] for entry in global_entries} == (
            {a.id, b.id} if a_enabled else {b.id}
        )
        for store in (global_store, a_store, b_store):
            assert store._dream_cursor_file.read_text(encoding="utf-8") == "3"
            assert int(store._cursor_file.read_text(encoding="utf-8")) >= 7
    finally:
        await loop.aclose()


async def test_session_memory_read_control_applies_to_bot_prompts_and_files(
    tmp_path: Path,
) -> None:
    registry = migrate_workspace(tmp_path)
    profile = registry.create(
        "Memory Bot", agents_md="Fixture Bot persona",
        memory={"use_global": True, "contribute_global": True, "enable_local": True},
    )
    runtime = BotRuntimeResolver(tmp_path, registry=registry)
    global_file = runtime.global_store().memory_file
    local_file = runtime.local_store(profile.id).memory_file
    global_file.write_text("Global fixture memory", encoding="utf-8")
    local_file.write_text("Local fixture memory", encoding="utf-8")
    provider = _Provider([
        LLMResponse(content=None, tool_calls=[
            ToolCallRequest(id="global-read", name="read_file", arguments={"path": str(global_file)}),
            ToolCallRequest(id="local-read", name="read_file", arguments={"path": str(local_file)}),
        ]),
        LLMResponse(content="done"),
    ])
    loop = _loop(tmp_path, provider=provider, runtime=runtime)
    key = "websocket:bot-without-memory"
    try:
        session = await loop.sessions.state.get(key)
        await loop.sessions.state.mutate_metadata(
            key,
            lambda metadata: metadata.update({
                "bot_id": profile.id,
                SESSION_MEMORY_METADATA_KEY: SessionMemorySettings(
                    use_memory=False,
                ).metadata_value(),
            }),
            expected_generation=session.generation,
        )

        await loop.process_direct(
            "Read the memory files.", session_key=key, channel="websocket", bot_id=profile.id,
        )

        prompt = str(provider.requests[0]["messages"])
        assert "Fixture Bot persona" in prompt
        assert "Global fixture memory" not in prompt
        assert "Local fixture memory" not in prompt
        results = {
            row["tool_call_id"]: row["content"]
            for row in provider.requests[1]["messages"] if row["role"] == "tool"
        }
        assert "Error" in results["global-read"]
        assert "Error" in results["local-read"]
    finally:
        await loop.aclose()


@pytest.mark.parametrize("mode", ["full", "restricted"])
@pytest.mark.parametrize("temporary", [False, True])
@pytest.mark.parametrize("subtask", [False, True])
async def test_actual_turn_file_guards_and_tool_decisions(
    tmp_path: Path, mode: str, temporary: bool, subtask: bool,
) -> None:
    registry = migrate_workspace(tmp_path)
    profile = registry.create(
        "Scoped Bot", agents_md="Fixture Bot persona", access_mode=mode,
        memory={"use_global": True, "contribute_global": True, "enable_local": True},
    )
    runtime = BotRuntimeResolver(tmp_path, registry=registry)
    bot_dir = registry.bot_dir(profile.id)
    global_file = runtime.global_store().memory_file
    local_file = runtime.local_store(profile.id).memory_file
    global_file.write_text("Global fixture memory", encoding="utf-8")
    local_file.write_text("Local fixture memory", encoding="utf-8")
    calls = [
        ToolCallRequest(id="persona", name="read_file", arguments={"path": "AGENTS.md"}),
        ToolCallRequest(id="memory-skill", name="read_file", arguments={"path": "skills/memory/SKILL.md"}),
        ToolCallRequest(id="global-read", name="read_file", arguments={"path": str(global_file)}),
        ToolCallRequest(id="global-write", name="write_file", arguments={
            "path": str(global_file), "content": "Changed global",
        }),
        ToolCallRequest(id="local-read", name="read_file", arguments={"path": str(local_file)}),
        ToolCallRequest(id="local-write", name="write_file", arguments={
            "path": str(local_file), "content": "Changed local",
        }),
        ToolCallRequest(id="artifact", name="write_file", arguments={
            "path": "fixture-result.txt", "content": "Ordinary project artifact",
        }),
    ]
    provider = _Provider([LLMResponse(content=None, tool_calls=calls), LLMResponse(content="done")])
    loop = _loop(tmp_path, provider=provider, runtime=runtime)
    key = "websocket:fixture-scope"
    try:
        session = await loop.sessions.state.get(key)
        session.metadata["bot_id"] = profile.id
        if temporary:
            await loop.sessions.state.register_transient(key)
        binding = runtime.resolve_for_turn(
            {"bot_id": profile.id}, channel="websocket", session_key=key, temporary=temporary,
        )
        if subtask:
            await loop.subagents.run_inline(
                task="Read fixture files and write the ordinary artifact.",
                session_key=key,
                runtime=loop.runtime_resolver.admit(),
                workspace_scope=binding.workspace_scope,
                bot=binding,
                session_policy=SessionPolicy(persist=not temporary),
            )
        else:
            await loop.process_direct(
                "Read fixture files and write the ordinary artifact.",
                session_key=key, channel="websocket", bot_id=profile.id,
            )
        assert len(provider.requests) == 2
        definitions = {row["function"]["name"] for row in provider.requests[0]["tools"]}
        assert {"read_file", "write_file", "web_fetch", "grep", "find_files"} <= definitions
        assert not definitions.intersection({"exec", "rg", "exec_session", "run_cli_app"})
        results = {
            row["tool_call_id"]: row["content"]
            for row in provider.requests[1]["messages"] if row["role"] == "tool"
        }
        assert "Fixture Bot persona" in results["persona"]
        assert "Error" in results["global-write"]
        assert global_file.read_text(encoding="utf-8") == "Global fixture memory"
        assert (bot_dir / "fixture-result.txt").read_text(encoding="utf-8") == "Ordinary project artifact"
        if temporary:
            assert "Error" in results["memory-skill"]
            assert "Error" in results["global-read"]
            assert "Error" in results["local-read"]
            assert "Error" in results["local-write"]
            assert local_file.read_text(encoding="utf-8") == "Local fixture memory"
            assert "Global fixture memory" not in str(provider.requests[0]["messages"])
            assert "Local fixture memory" not in str(provider.requests[0]["messages"])
        else:
            assert "Global fixture memory" in results["global-read"]
            assert "Local fixture memory" in results["local-read"]
            assert local_file.read_text(encoding="utf-8") == "Changed local"
    finally:
        await loop.aclose()


async def test_legacy_external_history_is_archived_as_default_before_first_binding(
    tmp_path: Path,
) -> None:
    registry = migrate_workspace(tmp_path)
    b = registry.create(
        "New Bot", memory={"use_global": True, "contribute_global": True, "enable_local": True},
    )
    runtime = BotRuntimeResolver(tmp_path, registry=registry)
    runtime.bind_channel("feishu", b.id)
    provider = _Provider()
    loop = _loop(tmp_path, provider=provider, runtime=runtime)
    key = "feishu.office:legacy-fixture"
    empty_key = "feishu.office:new-fixture"
    old = Session(key=key)
    old.add_message("user", "Previously archived fixture")
    old.commit_summary_checkpoint("Previous fixture summary")
    old.add_message("user", "Unlabeled legacy fixture")
    loop.sessions.save(old)
    try:
        seed = await loop.sessions.state.get(key)
        assert "bot_id" not in seed.metadata
        assert seed.last_archived > 0
        store = runtime.global_store()
        cursor = store.append_history("Previously archived fixture", session_key=key)
        store.set_last_dream_cursor(cursor)

        await loop.process_direct("/compact", session_key=key, channel="feishu.office")
        current = await loop.sessions.state.get(key)
        entries = store.read_unprocessed_history(cursor)
        assert len(entries) == 1
        assert entries[0]["bot_id"] == runtime.default_bot_id
        assert entries[0]["channel"] == "feishu"
        assert entries[0]["cursor"] == cursor + 1
        assert "Unlabeled legacy fixture" in entries[0]["content"]
        assert "Previously archived fixture" not in entries[0]["content"]
        assert store.get_last_dream_cursor() == cursor
        assert not runtime.local_store(b.id).read_unprocessed_history(0)
        assert current.generation == seed.generation
        assert current.messages[:len(seed.messages)] == seed.messages
        assert current.last_archived > seed.last_archived
        assert current.metadata["bot_id"] == b.id
        assert not provider.requests

        await loop.process_direct("First input", session_key=empty_key, channel="feishu.office")
        empty = await loop.sessions.state.get(empty_key)
        assert empty.metadata["bot_id"] == b.id
        assert empty.last_archived == 0
        assert store.get_latest_cursor() == cursor + 1
        assert len(provider.requests) == 1
    finally:
        await loop.aclose()


@pytest.mark.parametrize("changed_permission", [None, "workspace", "memory"])
async def test_followup_with_changed_scope_stays_queued(
    tmp_path: Path, changed_permission: str | None,
) -> None:
    registry = migrate_workspace(tmp_path)
    profile = registry.create("Scope Bot", access_mode="full")
    runtime = BotRuntimeResolver(tmp_path, registry=registry)
    provider = _Provider()
    loop = _loop(tmp_path, provider=provider, runtime=runtime)
    key = "websocket:fixture-followup"
    try:
        await loop.process_direct("Initial fixture input", session_key=key, channel="websocket", bot_id=profile.id)
        session = await loop.sessions.state.get(key)
        binding = runtime.resolve_for_turn(session.metadata, channel="websocket", session_key=key)
        llm_runtime = loop.runtime_resolver.admit()
        request = RequestContext(
            channel="websocket", chat_id="fixture-followup", session_key=key,
            runtime=llm_runtime, workspace_scope=binding.workspace_scope,
            bot_id=binding.bot_id, bot_name=binding.bot_name,
        )
        if changed_permission == "workspace":
            registry.update(profile.id, access_mode="restricted")
        elif changed_permission == "memory":
            registry.update(profile.id, memory={
                "use_global": True, "contribute_global": False, "enable_local": False,
            })
            updated = runtime.resolve_for_turn(session.metadata, channel="websocket", session_key=key)
            assert updated.workspace_scope == binding.workspace_scope
            assert updated.memory_exclusions != binding.memory_exclusions
        message = InboundMessage(
            channel="websocket", sender_id="fixture-user", chat_id="fixture-followup",
            content="Queued fixture followup",
        )
        queue: asyncio.Queue[InboundMessage] = asyncio.Queue()
        queue.put_nowait(message)
        pending = PendingInputs(queue, prepare=partial(
            loop._prepare_injected_input, request=request, runtime=llm_runtime,
            session=session, tools=loop.tools, bot=binding,
        ))
        rows = await pending.drain()
        if changed_permission is not None:
            assert rows == []
            assert queue.get_nowait() is message
            await loop.process_direct(message.content, session_key=key, channel="websocket")
            current = await loop.sessions.state.get(key)
            assert current.metadata["workspace_scope"]["access_mode"] == (
                "restricted" if changed_permission == "workspace" else "full"
            )
            assert any(message.content in str(row.get("content")) for row in current.messages)
        else:
            assert len(rows) == 1
            assert message.content in rows[0]["content"]
            assert queue.empty()
    finally:
        await loop.aclose()


async def test_sdk_without_bot_runtime_keeps_single_workspace_archive(tmp_path: Path) -> None:
    provider = _Provider()
    loop = _loop(tmp_path, provider=provider)
    try:
        await loop.process_direct("SDK fixture note", session_key="cli:fixture-sdk")
        await loop.process_direct("/compact", session_key="cli:fixture-sdk")
        entries = loop.context.memory._read_entries()
        assert len(entries) == 1
        assert "fixture checkpoint" in entries[0]["content"]
        assert "bot_id" not in entries[0]
        session = await loop.sessions.state.get("cli:fixture-sdk")
        assert session.metadata["_last_summary"]["text"]
    finally:
        await loop.aclose()


@pytest.mark.parametrize("key", ["dream:fixture", "websocket:fixture-ephemeral"])
async def test_sdk_dream_and_ephemeral_do_not_archive(tmp_path: Path, key: str) -> None:
    provider = _Provider()
    loop = _loop(tmp_path, provider=provider)
    try:
        if not key.startswith("dream:"):
            await loop.sessions.state.register_transient(key)
        await loop.process_direct("Private fixture note", session_key=key)
        await loop.process_direct("/compact", session_key=key)
        assert not loop.context.memory._read_entries()
    finally:
        await loop.aclose()


@pytest.mark.parametrize("mode", ["full", "restricted"])
@pytest.mark.parametrize("temporary", [False, True])
async def test_tool_filter_rejects_general_tools_before_execution(
    tmp_path: Path, mode: str, temporary: bool,
) -> None:
    registry = migrate_workspace(tmp_path)
    profile = registry.create("Filter Bot", access_mode=mode)
    runtime = BotRuntimeResolver(tmp_path, registry=registry)
    loop = _loop(tmp_path, provider=_Provider(), runtime=runtime)
    try:
        tools = loop.tools
        tools.register(_GenericTool())
        assert tools.has("exec") and tools.has("fixture_extension")
        binding = runtime.resolve_for_turn(
            {"bot_id": profile.id}, channel="websocket", temporary=temporary,
        )
        request = RequestContext(
            channel="websocket", chat_id="fixture-filter", session_key="websocket:fixture-filter",
            persist_session=not temporary, bot_id=binding.bot_id,
        )
        await loop._resolve_runtime_context_for_request(
            request, tools, include_memory=not temporary,
        )
        with request_context(request), bot_turn_context(binding):
            for name in ("exec", "rg", "run_cli_app", "exec_session", "list_exec_sessions", "fixture_extension"):
                assert tools.get(name) is None
                tool, _, error = tools.prepare_call(name, {})
                assert tool is None and error and "not found" in error
            assert tools.has("read_file") and tools.has("subagent")
            assert tools.has("grep") and tools.has("find_files")
        assert tools.has("exec") and tools.has("fixture_extension")
    finally:
        await loop.aclose()


async def test_configured_shell_requires_a_compatible_sandbox_and_effective_permission(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    registry = migrate_workspace(tmp_path)
    profile = registry.create("Shell Bot", access_mode="full")
    runtime = BotRuntimeResolver(tmp_path, registry=registry)
    binding = runtime.resolve_for_turn({"bot_id": profile.id}, channel="websocket")
    sandbox = ExecTool(working_dir=str(tmp_path), sandbox="bwrap")
    overlapping_bind = ExecTool(
        working_dir=str(tmp_path), sandbox="bwrap",
        sandbox_rw_binds=[str(tmp_path / ".agents" / "memory")],
    )
    media = tmp_path.parent / "fixture-media"
    monkeypatch.setattr("nanobot.execution.sandbox.get_media_dir", lambda: media)
    monkeypatch.setattr("nanobot.execution.sandbox.resolve_sandbox_launcher", lambda *a, **k: "/usr/bin/bwrap")
    monkeypatch.setattr("nanobot.agent.tools.shell._IS_WINDOWS", False)
    monkeypatch.setattr("nanobot.execution.sandbox.supported_sandbox_backend", lambda: "bwrap")
    execute_session = AsyncMock(return_value="fixture")
    monkeypatch.setattr(sandbox, "_execute_session", execute_session)

    tools = ToolRegistry()
    tools.register(sandbox)
    token = bind_workspace_scope(binding.workspace_scope)
    try:
        with bot_turn_context(binding):
            assert tools.get("exec") is sandbox
            assert not overlapping_bind.preserves_bot_memory(binding)
            assert await tools.execute("exec", {"command": "echo fixture"}) == "fixture"
            prepared = execute_session.await_args.args[0]
            assert prepared.command[:2] == ["/usr/bin/bwrap", "--unshare-pid"]
            assert execute_session.await_args.kwargs["until_exit"] is True
            outside = sandbox._prepare_command(["echo", "fixture"], working_dir=str(tmp_path))
            assert isinstance(outside, str) and "outside" in outside
        temporary = runtime.resolve_for_turn({"bot_id": profile.id}, channel="websocket", temporary=True)
        with bot_turn_context(temporary):
            assert not tools.has("exec")
        registry.update(profile.id, memory={
            "use_global": True, "contribute_global": False, "enable_local": False,
        })
        without_local = runtime.resolve_for_turn({"bot_id": profile.id}, channel="websocket")
        with bot_turn_context(without_local):
            assert not tools.has("exec")
        monkeypatch.setattr("nanobot.execution.sandbox.supported_sandbox_backend", lambda: None)
        with bot_turn_context(binding):
            assert not tools.has("exec")
    finally:
        reset_workspace_scope(token)


@pytest.mark.parametrize("mode", ["full", "restricted"])
async def test_temporary_attachment_reads_obey_memory_exclusions(tmp_path: Path, mode: str) -> None:
    registry = migrate_workspace(tmp_path)
    profile = registry.create("Attachment Bot", access_mode=mode)
    runtime = BotRuntimeResolver(tmp_path, registry=registry)
    binding = runtime.resolve_for_turn(
        {"bot_id": profile.id}, channel="websocket", temporary=True,
    )
    message = MessageTool(workspace=tmp_path, restrict_to_workspace=True)
    images = ImageGenerationTool(workspace=tmp_path, config=ImageGenerationToolConfig())
    token = bind_workspace_scope(binding.workspace_scope)
    try:
        with bot_turn_context(binding), exclude_file_paths(*binding.memory_exclusions):
            for memory_dir in (tmp_path / ".agents" / "memory", binding.bot_dir / ".agents" / "memory"):
                image = memory_dir / "fixture.png"
                image.write_bytes(b"fixture image")
                with pytest.raises(WorkspaceBoundaryError):
                    message._resolve_media([str(image)])
                with pytest.raises(ImageGenerationError):
                    images._resolve_reference_image(str(image))
            ordinary = binding.bot_dir / "fixture-artifact.png"
            assert message._resolve_media([str(ordinary)]) == [str(ordinary)]
    finally:
        reset_workspace_scope(token)


async def test_global_dream_retains_dedicated_memory_tools(tmp_path: Path) -> None:
    registry = migrate_workspace(tmp_path)
    runtime = BotRuntimeResolver(tmp_path, registry=registry)
    store = runtime.global_store()
    provider = _Provider([
        LLMResponse(content=None, tool_calls=[ToolCallRequest(
            id="dream-write", name="write_file",
            arguments={"path": ".agents/memory/MEMORY.md", "content": "Dream fixture memory"},
        )]),
        LLMResponse(content="done"),
    ])
    loop = _loop(tmp_path, provider=provider, runtime=runtime)
    try:
        dedicated = store.build_dream_tools()
        with runtime.dream_turn(global_memory=True):
            await loop.process_direct(
                "Organize fixture memory.", session_key="dream:fixture", tools=dedicated,
                _session_policy=SessionPolicy(persist=False, allow_memory=True, include_persona=False),
            )
        assert store.memory_file.read_text(encoding="utf-8") == "Dream fixture memory"
        assert not store._read_entries()
        assert {row["function"]["name"] for row in provider.requests[0]["tools"]} == set(dedicated.tool_names)
    finally:
        await loop.aclose()
