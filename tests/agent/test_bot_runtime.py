from __future__ import annotations

import shutil
import tempfile
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from nanobot.agent.bot_runtime import (
    BotLockedError,
    BotRuntimeResolver,
    BotSelectionError,
    BotUnavailableError,
    bot_turn_context,
    current_bot_binding,
    run_dream_for_store,
)
from nanobot.agent.context import BotPromptMemory, ContextBuilder
from nanobot.agent.loop import AgentLoop
from nanobot.agent.memory import ArchiveTarget
from nanobot.bots import migrate_workspace
from nanobot.bus.events import InboundMessage
from nanobot.bus.queue import MessageBus
from nanobot.command.builtin import cmd_new
from nanobot.command.router import CommandContext
from nanobot.config.schema import ModelPresetConfig
from nanobot.providers.base import GenerationSettings, LLMProvider, LLMResponse
from nanobot.providers.factory import ProviderSnapshot
from nanobot.session.bot_identity import (
    BOT_ID_METADATA_KEY,
    BOT_LOCKED_METADATA_KEY,
    mark_trusted_bot_id,
    preserve_bot_identity_on_reset,
)
from nanobot.session.manager import Session, SessionPolicy
from nanobot.session.model_selection import SessionModelPreset


@pytest.fixture
def runtime_assembly_workspace() -> Iterator[Path]:
    """Keep real registry and store fixtures inside this worktree's .XMTEMP."""
    base = Path(__file__).resolve().parents[2] / ".XMTEMP" / "runtime-tests"
    base.mkdir(parents=True, exist_ok=True)
    path = Path(tempfile.mkdtemp(prefix="bot-runtime-", dir=base))
    try:
        yield path
    finally:
        shutil.rmtree(path)


@dataclass(frozen=True)
class _MemorySettings:
    use_global: bool
    contribute_global: bool
    enable_local: bool


@dataclass(frozen=True)
class _Profile:
    id: str
    name: str
    kind: str = "custom"
    channel_origin: str | None = None
    default_model_preset: str | None = None
    access_mode: str = "restricted"
    memory: _MemorySettings = _MemorySettings(False, False, True)
    deleted_at: str | None = None


class _Registry:
    def __init__(self, root: Path) -> None:
        self.root = root
        self.profiles = {
            "default": _Profile(
                "default",
                "Nanobot",
                kind="default",
                memory=_MemorySettings(True, True, False),
            ),
            "writer": _Profile(
                "writer",
                "Writer",
                default_model_preset="bot-model",
                memory=_MemorySettings(True, False, True),
            ),
            "reviewer": _Profile(
                "reviewer",
                "Reviewer",
                memory=_MemorySettings(False, True, True),
            ),
            "missing": _Profile(
                "missing",
                "Missing Model",
                default_model_preset="removed-model",
                memory=_MemorySettings(False, False, True),
            ),
            "twin-one": _Profile("twin-one", "Twin", memory=_MemorySettings(False, False, True)),
            "twin-two": _Profile("twin-two", "Twin", memory=_MemorySettings(False, False, True)),
            "deleted": _Profile("deleted", "Old Bot", deleted_at="2026-12-05"),
        }
        for bot_id in self.profiles:
            (root / bot_id).mkdir(parents=True, exist_ok=True)

    def get(self, bot_id: str, *, include_deleted: bool = False) -> _Profile | None:
        profile = self.profiles.get(bot_id)
        if profile is None:
            return None
        if profile.deleted_at is not None and not include_deleted:
            return None
        return profile

    def list(self, *, include_deleted: bool = False) -> list[_Profile]:
        return [
            profile
            for profile in self.profiles.values()
            if include_deleted or profile.deleted_at is None
        ]

    def bot_dir(self, bot_id: str) -> Path:
        return self.root / bot_id

    def ensure_default(self) -> _Profile:
        return self.profiles["default"]

    def ensure_channel(self, channel_name: str, **kwargs: Any) -> _Profile:
        bot_id = f"channel_{channel_name}"
        profile = _Profile(
            bot_id,
            channel_name,
            kind="channel",
            channel_origin=channel_name,
            memory=_MemorySettings(True, False, True),
        )
        self.profiles[bot_id] = profile
        (self.root / bot_id).mkdir(parents=True, exist_ok=True)
        return profile


class _Store:
    def __init__(self, workspace: Path, *, local: bool) -> None:
        self.workspace = workspace
        self.layout = "bot" if local else "global"
        self.memory_dir = workspace / ".agents" / "memory"
        self.wiki_dir = self.memory_dir / "wiki"
        self.imports = SimpleNamespace()


class _Context:
    def __init__(self, bot_id: str, *, include_memory: bool, include_persona: bool) -> None:
        self.bot_id = bot_id
        self.include_memory = include_memory
        self.include_persona = include_persona

    def build_messages(self, **kwargs: Any) -> list[dict[str, Any]]:
        return [{"role": "system", "content": f"context:{self.bot_id}:{self.include_memory}"}]


def _resolver(tmp_path: Path, *, presets: set[str] | None = None) -> BotRuntimeResolver:
    contexts: list[_Context] = []

    def context_factory(*, bot: Any, global_store: Any, local_store: Any) -> _Context:
        context = _Context(
            bot.bot_id,
            include_memory=bot.include_memory,
            include_persona=bot.include_persona,
        )
        contexts.append(context)
        return context

    resolver = BotRuntimeResolver(
        tmp_path,
        registry=_Registry(tmp_path),
        model_preset_names=(lambda: presets) if presets is not None else None,
        context_factory=context_factory,
        store_factory=lambda *, local, bot_dir: _Store(bot_dir, local=local),
    )
    resolver.contexts = contexts  # type: ignore[attr-defined]
    return resolver


def _trusted(bot_id: str) -> dict[str, Any]:
    metadata: dict[str, Any] = {}
    mark_trusted_bot_id(metadata, bot_id)
    return metadata


def test_draft_can_switch_bot_and_first_user_message_locks_identity(tmp_path: Path) -> None:
    resolver = _resolver(tmp_path)
    metadata: dict[str, Any] = {}

    initial = resolver.resolve_for_turn(
        metadata,
        channel="websocket",
        session_key="websocket:draft",
        message_metadata=_trusted("writer"),
        messages=[],
    )
    resolver.apply_session_identity(metadata, initial, locked=False, channel="websocket")
    assert metadata[BOT_ID_METADATA_KEY] == "writer"
    assert BOT_LOCKED_METADATA_KEY not in metadata

    switched = resolver.profile_for_session(
        metadata,
        channel="websocket",
        session_key="websocket:draft",
        message_metadata=_trusted("reviewer"),
        messages=[],
    )
    assert switched.bot_id == "reviewer"

    with pytest.raises(BotLockedError):
        resolver.profile_for_session(
            metadata,
            channel="websocket",
            session_key="websocket:draft",
            message_metadata=_trusted("default"),
            messages=[{"role": "user", "content": "first message"}],
        )

    # The first message persistence path writes the locked identity snapshot.
    resolver.apply_session_identity(metadata, initial, locked=True, channel="websocket")
    assert preserve_bot_identity_on_reset(metadata)[BOT_LOCKED_METADATA_KEY] is True


def test_old_websocket_workspace_metadata_maps_to_default_bot_scope(tmp_path: Path) -> None:
    resolver = _resolver(tmp_path)
    outside = tmp_path.parent / "outside"
    outside.mkdir(exist_ok=True)

    binding = resolver.resolve_for_turn(
        {
            "bot_id": "default",
            "workspace_scope": {
                "project_path": str(outside),
                "access_mode": "full",
            },
        },
        channel="websocket",
        session_key="websocket:legacy",
        messages=[{"role": "user", "content": "old"}],
    )

    assert binding.bot_id == "default"
    assert binding.workspace_scope.project_path == tmp_path / "default"
    assert binding.workspace_scope.access_mode == "restricted"


def test_external_channel_binding_is_authoritative_and_rebind_is_immediate(
    tmp_path: Path,
) -> None:
    resolver = _resolver(tmp_path)
    resolver.bind_channel("feishu", "writer")
    metadata = {"bot_id": "reviewer", BOT_LOCKED_METADATA_KEY: True}

    first = resolver.profile_for_session(
        metadata,
        channel="feishu.office:user-1",
        session_key="feishu:user-1",
        messages=[{"role": "user", "content": "hello"}],
    )
    resolver.bind_channel("feishu.office", "reviewer")
    second = resolver.profile_for_session(
        metadata,
        channel="feishu.office:user-1",
        session_key="feishu:user-1",
        messages=[{"role": "user", "content": "hello"}],
    )

    assert first.bot_id == "writer"
    assert second.bot_id == "reviewer"
    assert resolver.channel_bindings() == {"feishu": "reviewer"}


def test_cron_and_heartbeat_use_session_identity_not_current_channel(tmp_path: Path) -> None:
    resolver = _resolver(tmp_path)
    resolver.bind_channel("slack", "reviewer")

    cron = resolver.profile_for_session(
        {"bot_id": "writer", BOT_LOCKED_METADATA_KEY: True},
        channel="slack",
        session_key="slack:user-1",
        message_metadata={"_cron_trigger": {"job_id": "job-1"}},
    )
    heartbeat = resolver.profile_for_session(
        {},
        channel="cli",
        session_key="heartbeat",
    )

    assert cron.bot_id == "writer"
    assert heartbeat.bot_id == "default"


def test_deleted_bot_cannot_start_a_new_turn(tmp_path: Path) -> None:
    resolver = _resolver(tmp_path)

    with pytest.raises(BotUnavailableError, match="deleted"):
        resolver.profile_for_session(
            {"bot_id": "deleted", BOT_LOCKED_METADATA_KEY: True},
            channel="websocket",
            session_key="websocket:old",
            messages=[{"role": "user", "content": "continue"}],
        )


def test_temporary_turn_keeps_persona_but_excludes_both_memory_layers(
    tmp_path: Path,
) -> None:
    resolver = _resolver(tmp_path)
    binding = resolver.resolve_for_turn(
        {"bot_id": "writer", BOT_LOCKED_METADATA_KEY: True},
        channel="websocket",
        session_key="websocket:temporary",
        temporary=True,
        include_memory=True,
        include_persona=True,
    )

    assert binding.temporary is True
    assert binding.include_persona is True
    assert binding.include_memory is False
    assert binding.archive_targets == ()
    assert resolver.stores_for_binding(binding) == {}
    assert binding.global_store is None and binding.local_store is None
    assert tmp_path / "skills" / "memory" in binding.memory_exclusions
    assert (
        tmp_path / "writer" / ".agents" / "memory"
        in binding.memory_exclusions
    )
    assert binding.context_builder.include_memory is False
    assert binding.workspace_scope.read_only_roots == (tmp_path / "skills",)


def test_real_registry_and_scoped_memory_assembly(
    runtime_assembly_workspace: Path,
) -> None:
    workspace = runtime_assembly_workspace
    registry = migrate_workspace(workspace)
    profile = registry.create(
        "Writer",
        agents_md="Writer persona.",
        memory={
            "use_global": True,
            "contribute_global": False,
            "enable_local": True,
        },
    )
    resolver = BotRuntimeResolver(
        workspace,
        registry=registry,
        timezone="UTC",
    )
    metadata = {"bot_id": profile.id, BOT_LOCKED_METADATA_KEY: True}
    messages = [{"role": "user", "content": "hello"}]

    binding = resolver.resolve_for_turn(
        metadata,
        channel="websocket",
        session_key="websocket:writer",
        messages=messages,
    )

    assert resolver.profile_for_session(
        metadata,
        channel="websocket",
        session_key="websocket:writer",
        messages=messages,
    ).bot_id == profile.id
    assert resolver.scope_for_session(
        metadata,
        channel="websocket",
        session_key="websocket:writer",
        messages=messages,
    ).project_path == registry.bot_dir(profile.id)
    assert isinstance(binding.context_builder, ContextBuilder)
    assert isinstance(binding.context_builder.bot_memory, BotPromptMemory)
    assert binding.global_store.layout == "global"
    assert binding.local_store.layout == "bot"
    assert binding.context_builder.memory is binding.local_store

    binding.global_store.user_file.write_text("Global user facts.", encoding="utf-8")
    binding.local_store.memory_file.write_text("Local writer facts.", encoding="utf-8")
    prompt = binding.context_builder.build_system_prompt()
    assert "Writer persona." in prompt
    assert "Global user facts." in prompt
    assert "Local writer facts." in prompt

    targets = resolver.archive_targets_for_binding(binding)
    assert targets
    assert all(isinstance(target, ArchiveTarget) for target in targets)
    assert [target.store.layout for target in targets] == ["bot"]

    temporary = resolver.resolve_for_turn(
        metadata,
        channel="websocket",
        session_key="websocket:temporary",
        messages=messages,
        temporary=True,
    )
    assert temporary.include_persona is True
    assert temporary.include_memory is False
    assert temporary.context_builder.bot_memory.global_store is None
    assert temporary.context_builder.bot_memory.local_store is None
    temporary_prompt = temporary.context_builder.build_system_prompt()
    assert "Writer persona." in temporary_prompt
    assert "Global user facts." not in temporary_prompt
    assert "Local writer facts." not in temporary_prompt


def test_archive_targets_use_latest_binding_and_normalized_channel(tmp_path: Path) -> None:
    resolver = _resolver(tmp_path)
    metadata = {"bot_id": "writer", BOT_LOCKED_METADATA_KEY: True}
    resolver.bind_channel("feishu", "reviewer")

    targets = resolver.archive_targets_for_session(
        "feishu.office:user-1",
        metadata,
    )

    assert {target.origin.bot_id for target in targets} == {"reviewer"}
    assert {target.origin.channel for target in targets} == {"feishu"}
    assert {target.store.layout for target in targets} == {"global", "bot"}


def test_archive_callback_skips_nonpersistent_turn(tmp_path: Path) -> None:
    resolver = _resolver(tmp_path)
    loop = object.__new__(AgentLoop)
    loop.bot_runtime = resolver
    loop.sessions = SimpleNamespace(
        state=SimpleNamespace(
            peek_header=lambda _key: Session(
                key="websocket:temporary",
                policy=SessionPolicy(persist=False),
            )
        )
    )

    assert AgentLoop._archive_targets_for_session(
        loop,
        "websocket:temporary",
        {"bot_id": "writer"},
    ) == ()


@pytest.mark.asyncio
async def test_dream_turn_binding_is_visible_to_scoped_store_run(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    resolver = _resolver(tmp_path)
    loop = SimpleNamespace(
        bot_runtime=resolver,
        context=SimpleNamespace(memory=_Store(tmp_path, local=False)),
    )
    seen: list[tuple[str, str, Any]] = []

    async def fake_run_dream(
        _loop: Any,
        *,
        commit_prefix: str,
        store: Any,
        session_key: str,
    ) -> str:
        binding = BotRuntimeResolver.current_dream_binding()
        assert binding is not None
        seen.append((commit_prefix, session_key, binding))
        return "ok"

    monkeypatch.setattr(
        "nanobot.agent.bot_runtime.run_dream",
        fake_run_dream,
    )
    local_store = resolver.local_store("writer")

    result = await run_dream_for_store(
        loop,
        local_store,
        commit_prefix="dream: test",
        bot_id="writer",
    )

    assert result == "ok"
    assert seen[0][0] == "dream: test"
    assert seen[0][1].startswith("dream:")
    assert seen[0][2].bot_id == "writer"
    assert seen[0][2].bot_dir == tmp_path / "writer"
    assert BotRuntimeResolver.current_dream_binding() is None


def test_bot_turn_context_exposes_immutable_binding(tmp_path: Path) -> None:
    resolver = _resolver(tmp_path)
    binding = resolver.resolve_for_turn(
        {"bot_id": "writer"},
        channel="websocket",
        session_key="websocket:context",
    )

    assert current_bot_binding() is None
    with bot_turn_context(binding):
        assert current_bot_binding() is binding
    assert current_bot_binding() is None


@pytest.mark.asyncio
async def test_new_keeps_selected_bot_as_an_unlocked_draft(tmp_path: Path) -> None:
    resolver = _resolver(tmp_path)
    binding = resolver.resolve_for_turn(
        {"bot_id": "writer", BOT_LOCKED_METADATA_KEY: True},
        channel="websocket",
        session_key="websocket:new",
        messages=[{"role": "user", "content": "old turn"}],
    )
    session = Session(
        key="websocket:new",
        metadata={
            "bot_id": "writer",
            BOT_LOCKED_METADATA_KEY: True,
        },
    )
    session.last_archived = len(session.messages)
    updates: list[dict[str, Any]] = []

    async def reset(_key: str) -> None:
        session.messages.clear()

    async def update_metadata(
        _key: str,
        metadata: dict[str, Any],
        *,
        remove: tuple[str, ...] = (),
        create_if_missing: bool = False,
    ) -> None:
        assert create_if_missing is True
        updates.append(dict(metadata))
        for name in remove:
            session.metadata.pop(name, None)
        session.metadata.update(metadata)

    async def cancel_active_tasks(_key: str) -> None:
        return None

    loop = SimpleNamespace(
        bot_runtime=resolver,
        sessions=SimpleNamespace(
            state=SimpleNamespace(
                reset=reset,
                update_metadata=update_metadata,
            ),
        ),
        _cancel_active_tasks=cancel_active_tasks,
        discard_session_file_state=lambda _key: None,
    )
    msg = InboundMessage(
        channel="websocket",
        sender_id="user",
        chat_id="new",
        content="/new",
    )
    ctx = CommandContext(
        msg=msg,
        session=session,
        key=session.key,
        raw="/new",
        loop=loop,
        bot=binding,
    )

    reply = await cmd_new(ctx)

    assert reply.content == "New session started."
    assert updates[0]["bot_id"] == "writer"
    assert BOT_LOCKED_METADATA_KEY not in updates[0]
    assert resolver.profile_for_session(
        session.metadata,
        channel="websocket",
        session_key=session.key,
        message_metadata=_trusted("reviewer"),
        messages=[],
    ).bot_id == "reviewer"
    with pytest.raises(BotLockedError):
        resolver.profile_for_session(
            session.metadata,
            channel="websocket",
            session_key=session.key,
            message_metadata=_trusted("reviewer"),
            messages=[{"role": "user", "content": "first persisted message"}],
        )


def test_bot_default_model_missing_is_introspectable(tmp_path: Path) -> None:
    resolver = _resolver(tmp_path, presets={"global-model"})

    binding = resolver.resolve_for_turn(
        {"bot_id": "writer"},
        channel="websocket",
        session_key="websocket:model",
    )

    assert binding.default_model_preset == "bot-model"
    assert binding.default_model_missing is True
    assert resolver.default_model_missing("writer") is True


class _RecordingProvider(LLMProvider):
    def __init__(self, model: str) -> None:
        super().__init__(provider_name=model)
        self.model = model
        self.calls: list[str | None] = []
        self.generation = GenerationSettings(max_tokens=256, temperature=0.1)

    async def chat(self, messages, tools=None, model=None, **kwargs):
        self.calls.append(model)
        return LLMResponse(content="ok", finish_reason="stop")

    def get_default_model(self) -> str:
        return self.model

    def estimate_prompt_tokens(self, messages, tools=None, model=None) -> tuple[int, str]:
        return 100, "test"


@pytest.mark.asyncio
async def test_real_registry_provider_and_store_assembly_drives_bot_turn(
    runtime_assembly_workspace: Path,
) -> None:
    workspace = runtime_assembly_workspace
    registry = migrate_workspace(workspace)
    profile = registry.create(
        "Provider Writer",
        agents_md="Provider persona.",
        default_model_preset="bot-model",
        memory={
            "use_global": True,
            "contribute_global": False,
            "enable_local": True,
        },
    )
    resolver = BotRuntimeResolver(
        workspace,
        registry=registry,
        model_preset_names=lambda: {"default", "bot-model"},
        timezone="UTC",
    )
    global_provider = _RecordingProvider("global-model")
    bot_provider = _RecordingProvider("bot-model")
    presets = {
        "default": ModelPresetConfig(model="global-model", context_window_tokens=8_000),
        "bot-model": ModelPresetConfig(model="bot-model", context_window_tokens=16_000),
    }
    providers = {"default": global_provider, "bot-model": bot_provider}

    def load_preset(name: str) -> ProviderSnapshot:
        preset = presets[name]
        return ProviderSnapshot(
            provider=providers[name],
            model=preset.model,
            context_window_tokens=preset.context_window_tokens,
            signature=(name, preset.model),
        )

    loop = AgentLoop(
        bus=MessageBus(),
        provider=global_provider,
        workspace=workspace,
        model="global-model",
        context_window_tokens=8_000,
        model_presets=presets,
        preset_snapshot_loader=load_preset,
        bot_runtime=resolver,
    )

    response = await loop.process_direct(
        "hello",
        session_key="websocket:real-provider",
        channel="websocket",
        bot_id=profile.id,
    )

    assert response is not None and response.content == "ok"
    assert bot_provider.calls == ["bot-model"]
    assert global_provider.calls == []
    session = loop.sessions.get_or_create("websocket:real-provider")
    assert session.metadata["bot_id"] == profile.id
    assert session.metadata["bot_name_snapshot"] == "Provider Writer"
    assert resolver.global_store().layout == "global"
    assert resolver.local_store(profile.id).layout == "bot"


@pytest.mark.asyncio
async def test_model_priority_session_then_bot_then_global_with_missing_fallback(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    global_provider = _RecordingProvider("global-model")
    bot_provider = _RecordingProvider("bot-model")
    presets = {
        "default": ModelPresetConfig(model="global-model", context_window_tokens=8_000),
        "bot-model": ModelPresetConfig(model="bot-model", context_window_tokens=16_000),
    }
    providers = {"default": global_provider, "bot-model": bot_provider}
    resolver = _resolver(tmp_path, presets=set(presets))

    def load_preset(name: str) -> ProviderSnapshot:
        preset = presets[name]
        return ProviderSnapshot(
            provider=providers[name],
            model=preset.model,
            context_window_tokens=preset.context_window_tokens,
            signature=(name, preset.model),
        )

    loop = AgentLoop(
        bus=MessageBus(),
        provider=global_provider,
        workspace=tmp_path,
        model="global-model",
        context_window_tokens=8_000,
        model_presets=presets,
        preset_snapshot_loader=load_preset,
        bot_runtime=resolver,
    )
    session = loop.sessions.get_or_create("websocket:model-priority")
    writer = resolver.resolve_for_turn(
        {"bot_id": "writer"},
        channel="websocket",
        session_key=session.key,
    )

    runtime = await loop.runtime_for_session(session, bot=writer)
    assert runtime.model == "bot-model"

    session.metadata.update(
        SessionModelPreset(base_preset="default").metadata_update()
    )
    runtime = await loop.runtime_for_session(session, bot=writer)
    assert runtime.model == "global-model"

    session.metadata.clear()
    missing = resolver.resolve_for_turn(
        {"bot_id": "missing"},
        channel="websocket",
        session_key=session.key,
    )
    warnings: list[str] = []
    monkeypatch.setattr(
        "nanobot.agent.loop.logger.warning",
        lambda message, *args, **kwargs: warnings.append(str(message)),
    )
    runtime = await loop.runtime_for_session(session, bot=missing)
    assert runtime.model == "global-model"
    assert any("missing model preset" in warning for warning in warnings)


def test_cli_selector_accepts_unique_name_and_rejects_duplicate_name(tmp_path: Path) -> None:
    resolver = _resolver(tmp_path)

    assert resolver.profile_by_selector("Writer").bot_id == "writer"
    with pytest.raises(BotSelectionError, match="not unique"):
        resolver.profile_by_selector("Twin")
