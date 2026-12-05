import base64
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

from nanobot.agent.dream import run_dream
from nanobot.agent.memory import MemoryStore
from nanobot.agent.skill_metadata import BUILTIN_SKILLS_DIR
from nanobot.bus.events import OutboundMessage


def response(reason: str = "completed", content: str = "done") -> OutboundMessage:
    return OutboundMessage(
        channel="cli",
        chat_id="dream",
        content=content,
        metadata={"_stop_reason": reason},
    )


def loop_for(store: MemoryStore, process):
    return SimpleNamespace(
        context=SimpleNamespace(memory=store),
        sessions=SimpleNamespace(
            state=SimpleNamespace(prune_dream_sessions=AsyncMock()),
        ),
        dream_runtime=MagicMock(return_value=None),
        process_direct=process,
    )


def test_scoped_dream_prompts_use_layout_templates(tmp_path):
    shared = tmp_path / "shared"
    global_store = MemoryStore.for_bot_memory(shared)
    bot_store = MemoryStore.for_bot_memory(shared / "bots" / "writer", local=True)

    global_prompt = global_store.default_dream_prompt()
    bot_prompt = bot_store.default_dream_prompt()

    assert "SOUL.md" not in global_prompt
    assert "SOUL.md" not in bot_prompt
    assert "multiple Bots" in global_prompt
    assert "cross-Bot" in global_prompt
    assert "Do not read or modify global memory" in bot_prompt
    assert str(global_store.memory_file.resolve()) in global_prompt
    assert str(bot_store.persona_file.resolve()) in bot_prompt


@pytest.mark.asyncio
async def test_global_dream_tools_allow_only_global_memory_writes(tmp_path):
    shared = tmp_path / "shared"
    global_store = MemoryStore.for_bot_memory(shared)
    other_bot = MemoryStore.for_bot_memory(shared / "bots" / "other", local=True)
    global_store.memory_file.write_text("# Global memory\n", encoding="utf-8")
    global_store.user_file.write_text("# Global user\n", encoding="utf-8")
    (shared / "AGENTS.md").write_text("root persona\n", encoding="utf-8")
    (shared / "skills" / "shared").mkdir(parents=True)
    (shared / "skills" / "shared" / "SKILL.md").write_text(
        "# Shared skill\n",
        encoding="utf-8",
    )
    other_bot.memory_file.write_text("# Other Bot\n", encoding="utf-8")
    other_bot.persona_file.write_text("other persona\n", encoding="utf-8")
    tools = global_store.build_dream_tools()

    assert "Global memory" in await tools.execute(
        "read_file", {"path": ".agents/memory/MEMORY.md"},
    )
    assert "Shared skill" in await tools.execute(
        "read_file", {"path": "skills/shared/SKILL.md"},
    )
    assert "Error" not in await tools.execute(
        "read_file", {"path": str(BUILTIN_SKILLS_DIR / "skill-creator" / "SKILL.md")},
    )
    assert "Error" in await tools.execute("read_file", {"path": "AGENTS.md"})
    assert "Error" in await tools.execute(
        "read_file", {"path": str(other_bot.memory_file)},
    )

    assert "Successfully wrote" in await tools.execute(
        "write_file", {"path": ".agents/memory/MEMORY.md", "content": "# Updated global\n"},
    )
    assert "Successfully wrote" in await tools.execute(
        "write_file", {"path": ".agents/memory/USER.md", "content": "# Updated user\n"},
    )
    assert "Successfully wrote" in await tools.execute(
        "write_file", {"path": ".agents/memory/wiki/note.md", "content": "# Note\n"},
    )
    assert "Successfully wrote" in await tools.execute(
        "write_file", {"path": "skills/global/SKILL.md", "content": "# Global skill\n"},
    )
    assert global_store.memory_file.read_text(encoding="utf-8") == "# Updated global\n"
    assert global_store.user_file.read_text(encoding="utf-8") == "# Updated user\n"
    assert (shared / "skills" / "global" / "SKILL.md").read_text(encoding="utf-8") == "# Global skill\n"

    root_persona = (shared / "AGENTS.md").read_text(encoding="utf-8")
    assert "Error" in await tools.execute(
        "write_file", {"path": "AGENTS.md", "content": "changed\n"},
    )
    assert (shared / "AGENTS.md").read_text(encoding="utf-8") == root_persona
    assert "Error" in await tools.execute(
        "write_file", {"path": str(other_bot.memory_file), "content": "changed\n"},
    )
    assert other_bot.memory_file.read_text(encoding="utf-8") == "# Other Bot\n"


@pytest.mark.asyncio
async def test_bot_dream_tools_allow_only_own_memory_and_persona(tmp_path):
    shared = tmp_path / "shared"
    bot_store = MemoryStore.for_bot_memory(shared / "bots" / "writer", local=True)
    global_store = MemoryStore.for_bot_memory(shared)
    other_bot = MemoryStore.for_bot_memory(shared / "bots" / "other", local=True)
    bot_store.memory_file.write_text("# Bot memory\n", encoding="utf-8")
    bot_store.user_file.write_text("# Bot user\n", encoding="utf-8")
    bot_store.persona_file.write_text("# Bot persona\n", encoding="utf-8")
    bot_store.workspace.joinpath("skills", "writer").mkdir(parents=True)
    bot_store.workspace.joinpath("skills", "writer", "SKILL.md").write_text(
        "# Writer skill\n",
        encoding="utf-8",
    )
    global_store.memory_file.write_text("# Global memory\n", encoding="utf-8")
    other_bot.memory_file.write_text("# Other Bot\n", encoding="utf-8")
    other_bot.persona_file.write_text("other persona\n", encoding="utf-8")
    tools = bot_store.build_dream_tools()

    assert "Bot memory" in await tools.execute(
        "read_file", {"path": ".agents/memory/MEMORY.md"},
    )
    assert "Bot persona" in await tools.execute("read_file", {"path": "AGENTS.md"})
    assert "Writer skill" in await tools.execute(
        "read_file", {"path": "skills/writer/SKILL.md"},
    )
    assert "Error" in await tools.execute(
        "read_file", {"path": str(global_store.memory_file)},
    )
    assert "Error" in await tools.execute(
        "read_file", {"path": str(other_bot.persona_file)},
    )

    assert "Successfully wrote" in await tools.execute(
        "write_file", {"path": ".agents/memory/MEMORY.md", "content": "# Updated Bot memory\n"},
    )
    assert "Successfully wrote" in await tools.execute(
        "write_file", {"path": ".agents/memory/USER.md", "content": "# Updated Bot user\n"},
    )
    assert "Successfully wrote" in await tools.execute(
        "write_file", {"path": ".agents/memory/wiki/note.md", "content": "# Bot note\n"},
    )
    assert "Successfully wrote" in await tools.execute(
        "write_file", {"path": "skills/local/SKILL.md", "content": "# Local skill\n"},
    )
    assert "Successfully wrote" in await tools.execute(
        "write_file", {"path": "AGENTS.md", "content": "# Updated Bot persona\n"},
    )
    assert bot_store.memory_file.read_text(encoding="utf-8") == "# Updated Bot memory\n"
    assert bot_store.persona_file.read_text(encoding="utf-8") == "# Updated Bot persona\n"

    assert "Error" in await tools.execute(
        "write_file", {"path": str(global_store.memory_file), "content": "changed\n"},
    )
    assert "Error" in await tools.execute(
        "write_file", {"path": str(other_bot.persona_file), "content": "changed\n"},
    )
    assert global_store.memory_file.read_text(encoding="utf-8") == "# Global memory\n"
    assert other_bot.persona_file.read_text(encoding="utf-8") == "other persona\n"


def test_scoped_dream_diff_uses_layout_tracking_paths(tmp_path):
    shared = tmp_path / "shared"
    global_store = MemoryStore.for_bot_memory(shared)
    bot_store = MemoryStore.for_bot_memory(shared / "bots" / "writer", local=True)
    global_store.memory_file.write_text("# Global\n", encoding="utf-8")
    global_store.user_file.write_text("# User\n", encoding="utf-8")
    bot_store.persona_file.write_text("# Persona\n", encoding="utf-8")
    bot_store.memory_file.write_text("# Bot\n", encoding="utf-8")
    bot_store.user_file.write_text("# Bot user\n", encoding="utf-8")
    global_store.git.init()
    global_store.git.auto_commit("initial global")
    bot_store.git.init()
    bot_store.git.auto_commit("initial bot")

    (shared / "AGENTS.md").write_text("not global\n", encoding="utf-8")
    global_store.memory_file.write_text("# Updated global\n", encoding="utf-8")
    global_diff = global_store.dream_content_diff()
    assert "AGENTS.md" not in global_diff
    assert "MEMORY.md" in global_diff and "Updated global" in global_diff

    bot_store.persona_file.write_text("# Updated persona\n", encoding="utf-8")
    bot_store.memory_file.write_text("# Updated bot\n", encoding="utf-8")
    bot_diff = bot_store.dream_content_diff()
    assert "AGENTS.md" in bot_diff and "Updated persona" in bot_diff
    assert ".agents/memory/MEMORY.md" in bot_diff and "Updated bot" in bot_diff


@pytest.mark.asyncio
async def test_run_dream_targets_store_and_skips_model_without_pending_work(tmp_path):
    shared = tmp_path / "shared"
    global_store = MemoryStore.for_bot_memory(shared)
    bot_store = MemoryStore.for_bot_memory(shared / "bots" / "writer", local=True)
    global_store.append_history("global pending record")
    prompts: list[str] = []
    session_keys: list[str] = []

    async def process(prompt, **kwargs):
        prompts.append(prompt)
        session_keys.append(kwargs["session_key"])
        return response()

    loop = loop_for(global_store, process)

    empty_result = await run_dream(
        loop,
        commit_prefix="dream: scoped",
        store=bot_store,
        session_key="dream:scoped-test",
    )
    assert empty_result.had_input is False
    assert prompts == []
    loop.dream_runtime.assert_not_called()
    assert global_store.get_last_dream_cursor() == 0

    bot_store.append_history("bot pending record")
    result = await run_dream(
        loop,
        commit_prefix="dream: scoped",
        store=bot_store,
        session_key="dream:scoped-test",
    )

    assert result.error is None
    assert result.had_input
    assert len(prompts) == 1
    assert str(bot_store.history_file.resolve()) in prompts[0]
    assert session_keys == ["dream:scoped-test"]
    assert bot_store.get_last_dream_cursor() == 1
    assert global_store.get_last_dream_cursor() == 0
    assert global_store.build_dream_prompt() is not None
    loop.dream_runtime.assert_called_once()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("layout", "custom"),
    [("legacy", True), ("global", True), ("bot", True), ("bot", False)],
)
async def test_dream_provider_receives_only_effective_background_prompt(tmp_path, layout, custom):
    from nanobot.agent.loop import AgentLoop
    from nanobot.bus.queue import MessageBus
    from nanobot.providers.base import GenerationSettings, LLMResponse

    shared = tmp_path / "shared"
    shared.mkdir()
    target = shared / "bots" / "writer"
    if layout == "legacy":
        store = MemoryStore(target)
    else:
        store = MemoryStore.for_bot_memory(shared if layout == "global" else target, local=layout == "bot")
    default_prompt = store.default_dream_prompt()
    custom_prompt = "CUSTOM_DREAM_RULE: Keep only confirmed decisions."
    if custom:
        store.dream_prompt_file.parent.mkdir(parents=True)
        store.dream_prompt_file.write_text(custom_prompt + "\n", encoding="utf-8")
    (shared / "AGENTS.md").write_text(
        "NORMAL_LOOP_PERSONA_MARKER",
        encoding="utf-8",
    )
    skill_dir = shared / "skills" / "always"
    skill_dir.mkdir(parents=True)
    (skill_dir / "SKILL.md").write_text(
        "---\n"
        "name: always\n"
        "description: Always load this test skill.\n"
        "always: true\n"
        "---\n\n"
        "NORMAL_SKILL_BODY_MARKER",
        encoding="utf-8",
    )
    if store.persona_file is not None:
        store.persona_file.write_text("TARGET_BOT_PERSONA_CONTENT_MARKER", encoding="utf-8")
    store.append_history("pending history")
    imported_content = "# Source\nImported content mentioning $always"
    imported = store.imports.import_bytes(
        "source.md",
        base64.b64encode(imported_content.encode("utf-8")).decode("ascii"),
    )
    prompts = []
    provider = MagicMock(aclose=AsyncMock())
    provider.get_default_model.return_value = "test-model"
    provider.supports_tools = True
    provider.generation = GenerationSettings()
    provider.estimate_prompt_tokens.return_value = (1_000, "test-provider")

    async def chat(**kwargs):
        messages = kwargs["messages"]
        prompts.append(messages)
        if custom and len(prompts) == 1:
            store.dream_prompt_file.write_text("CUSTOM_DREAM_RULE_AFTER_HISTORY", encoding="utf-8")
        text = "\n".join(str(message.get("content", "")) for message in messages)
        marker = "DREAM-IMPORT-COMPLETE:"
        if marker in text:
            import_id = text.split(marker, 1)[1].splitlines()[0].strip()
            return LLMResponse(
                content=f"{marker}{import_id}",
                finish_reason="stop",
            )
        return LLMResponse(content="completed", finish_reason="stop")

    provider.chat_stream_with_retry = AsyncMock(side_effect=chat)
    loop = AgentLoop(
        bus=MessageBus(),
        provider=provider,
        workspace=shared,
        context_window_tokens=100_000,
    )
    loop.context.memory.write_memory("NORMAL_LOOP_MEMORY_MARKER")
    loop.context.memory.write_user("NORMAL_LOOP_USER_MARKER")

    result = await run_dream(
        loop,
        commit_prefix="dream: scoped",
        store=store,
        session_key="dream:scoped-test",
    )

    assert result.error is None
    assert len(prompts) == 2
    system_prompt = custom_prompt if custom else default_prompt
    for messages in prompts:
        assert [message["content"] for message in messages if message["role"] == "system"] == [system_prompt]
        user_text = "\n".join(str(message["content"]) for message in messages if message["role"] == "user")
        assert default_prompt not in user_text
        for marker in (
            "CUSTOM_DREAM_RULE",
            "NORMAL_LOOP_PERSONA_MARKER",
            "NORMAL_LOOP_MEMORY_MARKER",
            "NORMAL_LOOP_USER_MARKER",
            "NORMAL_SKILL_BODY_MARKER",
            "TARGET_BOT_PERSONA_CONTENT_MARKER",
        ):
            assert marker not in user_text
    assert str(store.history_file.resolve()) in prompts[0][-1]["content"]
    assert "Read lines 1-1" in prompts[0][-1]["content"]
    assert imported_content in prompts[1][-1]["content"]
    entries = {entry["id"]: entry["status"] for entry in store.imports.list_entries()}
    assert entries[imported["id"]] == "archived"

    await loop.process_direct("Use $always", session_key="cli:normal")
    normal_messages = prompts[-1]
    assert "NORMAL_LOOP_PERSONA_MARKER" in normal_messages[0]["content"]
    assert "NORMAL_SKILL_BODY_MARKER" in "\n".join(
        str(message.get("content", "")) for message in normal_messages
    )
    assert system_prompt not in normal_messages[0]["content"]
