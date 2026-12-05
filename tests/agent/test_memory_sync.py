from __future__ import annotations

import asyncio
import os
import shutil
import stat
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import pytest

from nanobot.agent import memory_sync as memory_sync_module
from nanobot.agent.memory import MemoryStore
from nanobot.agent.memory_sync import has_bot_memory, sync_memory_to_global
from nanobot.utils.prompt_templates import render_template


def _stores(tmp_path: Path) -> tuple[MemoryStore, MemoryStore, Path]:
    workspace = tmp_path / "workspace"
    workspace.mkdir(parents=True)
    bot_dir = workspace / "bots" / "writer"
    destination = MemoryStore.for_bot_memory(workspace)
    source = MemoryStore.for_bot_memory(bot_dir, local=True)
    return source, destination, bot_dir


def _write(path: Path, content: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content, encoding="utf-8")


def _initialize_global(store: MemoryStore) -> None:
    _write(store.memory_file, "# Global Memory\n\n- Existing global fact\n")
    _write(store.user_file, "# User Profile\n\n- Existing user fact\n")
    _write(store.wiki_dir / "index.md", "# Wiki\n\n- Existing wiki fact\n")
    store._dream_cursor_file.write_text("7", encoding="utf-8")
    assert store.git.init() is True


class _MergeLoop:
    def __init__(
        self,
        source: MemoryStore,
        destination: MemoryStore,
        *,
        stop_reason: str = "completed",
    ) -> None:
        self.source = source
        self.destination = destination
        self.stop_reason = stop_reason
        self.runtime = object()
        self.captured: dict[str, Any] = {}

    def dream_runtime(self) -> object:
        return self.runtime

    async def process_direct(self, prompt: str, **kwargs: Any) -> object:
        self.captured = {"prompt": prompt, **kwargs}
        assert self.destination.dream_lock.locked()

        tools = kwargs["tools"]
        assert set(tools.tool_names) == {
            "apply_patch",
            "edit_file",
            "read_file",
            "write_file",
        }
        source_memory = await tools.execute(
            "read_file",
            {"path": str(self.source.memory_file)},
        )
        assert "Bot-specific fact" in source_memory

        history_write = await tools.execute(
            "write_file",
            {"path": str(self.destination.history_file), "content": "changed\n"},
        )
        source_write = await tools.execute(
            "write_file",
            {"path": str(self.source.memory_file), "content": "changed\n"},
        )
        self.captured["blocked_writes"] = (history_write, source_write)

        await tools.execute(
            "write_file",
            {
                "path": str(self.destination.memory_file),
                "content": "# Global Memory\n\n- Existing global fact\n- Bot-specific fact\n",
            },
        )
        await tools.execute(
            "write_file",
            {
                "path": str(self.destination.wiki_dir / "bot-page.md"),
                "content": "# Bot Page\n\n- Integrated detail\n",
            },
        )
        return SimpleNamespace(
            content="Merged the Bot's durable memory.",
            metadata={"_stop_reason": self.stop_reason},
        )


class _CancelMergeLoop(_MergeLoop):
    async def process_direct(self, prompt: str, **kwargs: Any) -> object:
        await super().process_direct(prompt, **kwargs)
        raise asyncio.CancelledError


def test_has_bot_memory_ignores_empty_and_default_templates(tmp_path: Path) -> None:
    source, _, _ = _stores(tmp_path)
    source.memory_file.write_text(render_template("memory/MEMORY.md"), encoding="utf-8")
    source.user_file.write_text(render_template("USER.md"), encoding="utf-8")
    source.wiki_dir.mkdir()
    _write(source.wiki_dir / "empty.md", "  \n")

    assert has_bot_memory(source) is False

    for item in ("MEMORY.md", "USER.md", "wiki"):
        source, _, _ = _stores(tmp_path / item)
        _write(source.memory_file, render_template("memory/MEMORY.md"))
        _write(source.user_file, render_template("USER.md"))
        source.wiki_dir.mkdir()
        if item == "wiki":
            _write(source.wiki_dir / "custom.md", "# Custom\n")
        else:
            _write(source.memory_dir / item, "# Custom Bot Memory\n")
        assert has_bot_memory(source) is True


def test_has_bot_memory_rejects_linked_content(tmp_path: Path) -> None:
    source, _, _ = _stores(tmp_path)
    outside = tmp_path / "outside.md"
    _write(outside, "# Outside\n")
    try:
        os.symlink(outside, source.memory_file)
    except OSError as exc:
        pytest.skip(f"File symlinks are unavailable: {exc}")

    assert has_bot_memory(source) is False


@pytest.mark.asyncio
async def test_overwrite_replaces_only_selected_memory_and_commits(
    tmp_path: Path,
) -> None:
    source, destination, _ = _stores(tmp_path)
    _initialize_global(destination)
    _write(source.memory_file, "# Bot Memory\n\n- Bot-only detail\n")
    _write(source.user_file, "# Bot User\n\n- Bot user detail\n")
    _write(source.wiki_dir / "guide.md", "# Bot Wiki\n\n- Bot wiki detail\n")

    history = destination.history_file
    cursor = destination._cursor_file
    imports = destination.imports.pending_dir / "note.md"
    skills = destination.workspace / "skills" / "keep.txt"
    persona = destination.workspace / "AGENTS.md"
    _write(history, '{"cursor": 7}\n')
    _write(cursor, "7\n")
    _write(imports, "pending import\n")
    _write(skills, "keep skill\n")
    _write(persona, "# Persona\n")
    before = {
        path: path.read_bytes()
        for path in (history, cursor, destination._dream_cursor_file, imports, skills, persona)
    }
    source_before = {
        path: path.read_bytes()
        for path in (source.memory_file, source.user_file, source.wiki_dir / "guide.md")
    }

    result = await sync_memory_to_global(
        SimpleNamespace(),
        source=source,
        destination=destination,
        bot_name="writer",
        mode="overwrite",
    )

    assert result["status"] == "completed", result
    assert result["commit_sha"]
    assert destination.memory_file.read_text(encoding="utf-8") == (
        "# Bot Memory\n\n- Bot-only detail\n"
    )
    assert destination.user_file.read_text(encoding="utf-8") == (
        "# Bot User\n\n- Bot user detail\n"
    )
    assert (destination.wiki_dir / "guide.md").read_text(encoding="utf-8") == (
        "# Bot Wiki\n\n- Bot wiki detail\n"
    )
    assert not (destination.wiki_dir / "index.md").exists()
    for path, content in before.items():
        assert path.read_bytes() == content
    for path, content in source_before.items():
        assert path.read_bytes() == content
    assert destination.git.log(1)[0].message == (
        "sync: overwrite global memory from bot writer"
    )
    assert destination.git.summarize_working_tree(
        ["MEMORY.md", "USER.md"],
        directories=["wiki"],
    ) == ""


@pytest.mark.asyncio
async def test_overwrite_rolls_back_windows_style_partial_replace(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    source, destination, _ = _stores(tmp_path)
    _initialize_global(destination)
    _write(source.memory_file, "# Replacement Memory\n")
    _write(source.user_file, "# Replacement User\n")
    _write(source.wiki_dir / "new.md", "# Replacement Wiki\n")
    original_memory = destination.memory_file.read_bytes()
    original_user = destination.user_file.read_bytes()
    original_wiki = (destination.wiki_dir / "index.md").read_bytes()

    real_replace = os.replace
    failure_raised = False

    def fail_once(source_path: os.PathLike[str], target_path: os.PathLike[str]) -> None:
        nonlocal failure_raised
        assert destination.dream_lock.locked()
        if not failure_raised and Path(target_path) == destination.user_file:
            failure_raised = True
            raise OSError("simulated Windows replace failure")
        real_replace(source_path, target_path)

    monkeypatch.setattr(memory_sync_module.os, "replace", fail_once)

    result = await sync_memory_to_global(
        SimpleNamespace(),
        source=source,
        destination=destination,
        bot_name="writer",
        mode="overwrite",
    )

    assert result["status"] == "error"
    assert "simulated Windows replace failure" in result["error"]
    assert destination.memory_file.read_bytes() == original_memory
    assert destination.user_file.read_bytes() == original_user
    assert (destination.wiki_dir / "index.md").read_bytes() == original_wiki
    assert not (destination.wiki_dir / "new.md").exists()
    assert destination.git.log(1)[0].message == "init: nanobot memory store"


@pytest.mark.asyncio
async def test_merge_uses_restricted_dream_tools_and_commits(tmp_path: Path) -> None:
    source, destination, _ = _stores(tmp_path)
    _initialize_global(destination)
    _write(source.memory_file, "# Bot Memory\n\n- Bot-specific fact\n")
    _write(source.user_file, "# Bot User\n\n- Bot user fact\n")
    _write(source.wiki_dir / "source-page.md", "# Source Page\n")
    loop = _MergeLoop(source, destination)
    history_before = destination.history_file.read_bytes() if destination.history_file.exists() else None
    cursor_before = destination._dream_cursor_file.read_bytes()
    source_before = source.memory_file.read_bytes()

    result = await sync_memory_to_global(
        loop,
        source=source,
        destination=destination,
        bot_name="writer",
        mode="merge",
    )

    assert result["status"] == "completed", result
    assert result["summary"] == "Merged the Bot's durable memory."
    assert result["commit_sha"]
    assert "- Bot-specific fact" in destination.memory_file.read_text(encoding="utf-8")
    assert (destination.wiki_dir / "bot-page.md").exists()
    assert source.memory_file.read_bytes() == source_before
    assert destination._dream_cursor_file.read_bytes() == cursor_before
    assert (
        destination.history_file.read_bytes() if destination.history_file.exists() else None
    ) == history_before
    assert loop.captured["ephemeral"] is True
    assert loop.captured["runtime"] is loop.runtime
    assert loop.captured["session_key"].startswith("dream:")
    assert "source-page.md" in loop.captured["prompt"]
    assert "outside allowed directory" in loop.captured["blocked_writes"][0]
    assert "outside allowed directory" in loop.captured["blocked_writes"][1]
    assert destination.git.log(1)[0].message == "sync: merge memory from bot writer"
    assert destination.git.summarize_working_tree(
        ["MEMORY.md", "USER.md"],
        directories=["wiki"],
    ) == ""


@pytest.mark.asyncio
async def test_incomplete_merge_restores_global_memory(tmp_path: Path) -> None:
    source, destination, _ = _stores(tmp_path)
    _initialize_global(destination)
    _write(source.memory_file, "# Bot Memory\n\n- Bot-specific fact\n")
    _write(source.user_file, "# Bot User\n")
    _write(source.wiki_dir / "source-page.md", "# Source Page\n")
    original_memory = destination.memory_file.read_bytes()
    original_wiki = (destination.wiki_dir / "index.md").read_bytes()
    loop = _MergeLoop(source, destination, stop_reason="error")

    result = await sync_memory_to_global(
        loop,
        source=source,
        destination=destination,
        bot_name="writer",
        mode="merge",
    )

    assert result["status"] == "error"
    assert "stop_reason: error" in result["error"]
    assert destination.memory_file.read_bytes() == original_memory
    assert (destination.wiki_dir / "index.md").read_bytes() == original_wiki
    assert not (destination.wiki_dir / "bot-page.md").exists()
    assert destination.git.log(1)[0].message == "init: nanobot memory store"


@pytest.mark.asyncio
async def test_incomplete_merge_restores_read_only_wiki_and_uncommitted_page(
    tmp_path: Path,
) -> None:
    source, destination, _ = _stores(tmp_path)
    _initialize_global(destination)
    _write(source.memory_file, "# Bot Memory\n\n- Bot-specific fact\n")
    _write(source.user_file, "# Bot User\n")
    _write(source.wiki_dir / "source-page.md", "# Source Page\n")
    uncommitted = destination.wiki_dir / "uncommitted.md"
    _write(uncommitted, "# Uncommitted note\n")
    original_wiki = (destination.wiki_dir / "index.md").read_bytes()
    os.chmod(destination.wiki_dir / "index.md", stat.S_IREAD)

    try:
        result = await sync_memory_to_global(
            _MergeLoop(source, destination, stop_reason="error"),
            source=source,
            destination=destination,
            bot_name="writer",
            mode="merge",
        )

        assert result["status"] == "error"
        assert (destination.wiki_dir / "index.md").read_bytes() == original_wiki
        assert uncommitted.read_text(encoding="utf-8") == "# Uncommitted note\n"
        assert not (destination.wiki_dir / "bot-page.md").exists()
    finally:
        for path in destination.memory_dir.glob(".memory-sync-*"):
            for file_path in path.rglob("*"):
                os.chmod(file_path, stat.S_IWRITE)
            shutil.rmtree(path, ignore_errors=True)
        os.chmod(destination.wiki_dir / "index.md", stat.S_IWRITE)


@pytest.mark.asyncio
async def test_cancelled_merge_restores_global_memory_before_propagating(
    tmp_path: Path,
) -> None:
    source, destination, _ = _stores(tmp_path)
    _initialize_global(destination)
    _write(source.memory_file, "# Bot Memory\n\n- Bot-specific fact\n")
    _write(source.user_file, "# Bot User\n")
    _write(source.wiki_dir / "source-page.md", "# Source Page\n")
    original_memory = destination.memory_file.read_bytes()
    original_wiki = (destination.wiki_dir / "index.md").read_bytes()

    with pytest.raises(asyncio.CancelledError):
        await sync_memory_to_global(
            _CancelMergeLoop(source, destination),
            source=source,
            destination=destination,
            bot_name="writer",
            mode="merge",
        )

    assert destination.memory_file.read_bytes() == original_memory
    assert (destination.wiki_dir / "index.md").read_bytes() == original_wiki
    assert not (destination.wiki_dir / "bot-page.md").exists()
    assert list(destination.memory_dir.glob(".memory-sync-*")) == []


@pytest.mark.asyncio
async def test_failed_rollback_preserves_backup_and_displaced_paths(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    source, destination, _ = _stores(tmp_path)
    _initialize_global(destination)
    _write(source.memory_file, "# Bot Memory\n\n- Bot-specific fact\n")
    _write(source.user_file, "# Bot User\n")
    _write(source.wiki_dir / "source-page.md", "# Source Page\n")
    original_memory = destination.memory_file.read_bytes()
    original_user = destination.user_file.read_bytes()
    original_wiki = (destination.wiki_dir / "index.md").read_bytes()
    real_replace = os.replace

    def fail_user_restore(
        source_path: os.PathLike[str],
        target_path: os.PathLike[str],
    ) -> None:
        if (
            Path(target_path) == destination.user_file
            and Path(source_path).parent.name.startswith(".memory-sync-restore-")
        ):
            raise OSError("simulated rollback failure")
        real_replace(source_path, target_path)

    monkeypatch.setattr(memory_sync_module.os, "replace", fail_user_restore)

    result = await sync_memory_to_global(
        _MergeLoop(source, destination, stop_reason="error"),
        source=source,
        destination=destination,
        bot_name="writer",
        mode="merge",
    )

    assert result["status"] == "error"
    assert "Memory sync rollback failed" in result["error"]
    backup_dir = next(destination.memory_dir.glob(".memory-sync-backup-*"))
    displaced_dir = next(destination.memory_dir.glob(".memory-sync-displaced-*"))
    assert str(backup_dir.resolve()) in result["error"]
    assert str(displaced_dir.resolve()) in result["error"]
    assert (backup_dir / "MEMORY.md").read_bytes() == original_memory
    assert (backup_dir / "USER.md").read_bytes() == original_user
    assert (backup_dir / "wiki" / "index.md").read_bytes() == original_wiki
    assert (displaced_dir / "USER.md").exists()


@pytest.mark.asyncio
async def test_merge_provider_receives_only_background_prompt(
    tmp_path: Path,
) -> None:
    from nanobot.agent.loop import AgentLoop
    from nanobot.bus.queue import MessageBus
    from nanobot.providers.base import GenerationSettings, LLMResponse

    source, destination, _ = _stores(tmp_path)
    _initialize_global(destination)
    _write(source.memory_file, "# Bot Memory\n\n- Bot-specific fact\n")
    _write(source.user_file, "# Bot User\n")
    _write(source.wiki_dir / "source-page.md", "# Source Page\n")
    loop_workspace = tmp_path / "normal-loop"
    loop_workspace.mkdir()
    (loop_workspace / "AGENTS.md").write_text(
        "NORMAL_LOOP_PERSONA_MARKER",
        encoding="utf-8",
    )
    skill_dir = loop_workspace / "skills" / "always"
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
    prompts: list[list[dict[str, Any]]] = []
    provider = MagicMock(aclose=AsyncMock())
    provider.get_default_model.return_value = "test-model"
    provider.supports_tools = True
    provider.generation = GenerationSettings()
    provider.estimate_prompt_tokens.return_value = (1_000, "test-provider")

    async def chat(**kwargs: Any) -> LLMResponse:
        prompts.append(kwargs["messages"])
        return LLMResponse(content="completed", finish_reason="stop")

    provider.chat_stream_with_retry = AsyncMock(side_effect=chat)
    loop = AgentLoop(
        bus=MessageBus(),
        provider=provider,
        workspace=loop_workspace,
        context_window_tokens=100_000,
    )
    loop.context.memory.write_memory("NORMAL_LOOP_MEMORY_MARKER")
    loop.context.memory.write_user("NORMAL_LOOP_USER_MARKER")

    result = await sync_memory_to_global(
        loop,
        source=source,
        destination=destination,
        bot_name="writer",
        mode="merge",
    )

    assert result["status"] == "completed", result
    background_prompt = prompts[0][0]["content"]
    assert "You are synchronizing one Bot's private durable memory" in background_prompt
    for marker in (
        "NORMAL_LOOP_PERSONA_MARKER",
        "NORMAL_LOOP_MEMORY_MARKER",
        "NORMAL_LOOP_USER_MARKER",
        "NORMAL_SKILL_BODY_MARKER",
    ):
        assert marker not in background_prompt

    await loop.process_direct("Use $always", session_key="cli:normal")
    normal_messages = prompts[-1]
    assert "NORMAL_LOOP_PERSONA_MARKER" in normal_messages[0]["content"]
    assert "NORMAL_SKILL_BODY_MARKER" in "\n".join(
        str(message.get("content", "")) for message in normal_messages
    )
