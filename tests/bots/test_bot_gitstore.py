from __future__ import annotations

from pathlib import Path

from nanobot.utils.gitstore import GitStore


def test_global_bot_memory_store_uses_agents_memory_worktree(tmp_path: Path) -> None:
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    workspace.joinpath("MEMORY.md").write_text("workspace root memory\n", encoding="utf-8")
    workspace.joinpath(".agents", "memory").mkdir(parents=True)
    workspace.joinpath(".agents", "memory", "MEMORY.md").write_text(
        "global bot memory\n",
        encoding="utf-8",
    )
    workspace.joinpath(".agents", "memory", "USER.md").write_text(
        "global user\n",
        encoding="utf-8",
    )
    workspace.joinpath(".agents", "memory", "wiki").mkdir()
    workspace.joinpath(".agents", "memory", "wiki", "page.md").write_text(
        "wiki page\n",
        encoding="utf-8",
    )

    store = GitStore.for_bot_memory(workspace)
    assert store.init() is True

    assert store._workspace == workspace / ".agents" / "memory"
    assert (store._workspace / ".git").is_dir()
    assert store._content_files == ["MEMORY.md", "USER.md"]
    assert store._tracked_dirs == ["wiki"]
    assert store._state_files == (".dream_cursor",)
    assert (workspace / "MEMORY.md").read_text(encoding="utf-8") == "workspace root memory\n"
    assert store.log()[0].sha


def test_local_bot_memory_store_is_explicitly_nested_and_tracks_bot_files(
    tmp_path: Path,
) -> None:
    parent = tmp_path / "user-repo"
    parent.mkdir()
    (parent / ".git").mkdir()
    bot_dir = parent / "bot_12345678"
    bot_dir.mkdir()
    bot_dir.joinpath("AGENTS.md").write_text("# Persona\n", encoding="utf-8")

    store = GitStore.for_bot_memory(bot_dir, local=True)
    assert store.init() is True

    assert store._workspace == bot_dir
    assert (bot_dir / ".git").is_dir()
    assert not (parent / ".git" / "index").exists()
    assert store._content_files == [
        "AGENTS.md",
        ".agents/memory/MEMORY.md",
        ".agents/memory/USER.md",
    ]
    assert store._tracked_dirs == [".agents/memory/wiki"]
    assert store._state_files == (".agents/memory/.dream_cursor",)
