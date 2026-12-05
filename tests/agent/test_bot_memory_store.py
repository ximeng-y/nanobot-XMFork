from pathlib import Path

from nanobot.agent import memory as memory_module
from nanobot.agent.memory import MemoryStore


def test_for_bot_memory_scopes_roots_and_imports(tmp_path: Path, monkeypatch) -> None:
    calls: list[tuple[Path, bool]] = []

    class FakeGitStore:
        pass

    def fake_for_bot_memory(workspace: Path, *, local: bool = False) -> FakeGitStore:
        calls.append((workspace, local))
        return FakeGitStore()

    monkeypatch.setattr(
        memory_module.GitStore,
        "for_bot_memory",
        staticmethod(fake_for_bot_memory),
        raising=False,
    )

    workspace = tmp_path / "workspace"
    bot_dir = workspace / "bots" / "writer"
    global_store = MemoryStore.for_bot_memory(workspace)
    bot_store = MemoryStore.for_bot_memory(bot_dir, local=True)

    global_root = workspace / ".agents" / "memory"
    bot_root = bot_dir / ".agents" / "memory"
    assert global_store.layout == "global"
    assert bot_store.layout == "bot"
    assert global_store.memory_dir == global_root
    assert bot_store.memory_dir == bot_root
    assert global_root != bot_root

    assert global_store.memory_file == global_root / "MEMORY.md"
    assert global_store.user_file == global_root / "USER.md"
    assert global_store.history_file == global_root / "history.jsonl"
    assert global_store.legacy_history_file == global_root / "HISTORY.md"
    assert global_store.wiki_dir == global_root / "wiki"
    assert global_store._cursor_file == global_root / ".cursor"
    assert global_store._dream_cursor_file == global_root / ".dream_cursor"
    assert global_store.imports.memory_dir == global_root
    assert global_store.imports.root == global_root / "imports"
    assert global_store.imports.pending_dir == global_root / "imports" / "pending"

    assert bot_store.memory_file == bot_root / "MEMORY.md"
    assert bot_store.history_file == bot_root / "history.jsonl"
    assert bot_store.imports.pending_dir == bot_root / "imports" / "pending"
    assert bot_store.imports.root != global_store.imports.root

    assert global_store.persona_file is None
    assert global_store.soul_file is None
    assert global_store.read_soul() == ""
    global_store.write_soul("ignored")
    assert not (workspace / "SOUL.md").exists()
    assert not (global_root / "SOUL.md").exists()

    assert bot_store.persona_file == bot_dir / "AGENTS.md"
    assert bot_store.soul_file == bot_store.persona_file
    bot_store.write_soul("# Persona")
    assert bot_store.persona_file.read_text(encoding="utf-8") == "# Persona"

    assert calls == [(workspace.resolve(), False), (bot_dir.resolve(), True)]
