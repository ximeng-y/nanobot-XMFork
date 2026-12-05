from importlib.resources import files as pkg_files
from pathlib import Path

import pytest

from nanobot.agent import memory as memory_module
from nanobot.agent.context import BotPromptMemory, ContextBuilder
from nanobot.agent.memory import MemoryStore
from nanobot.agent.skills import SkillsLoader


@pytest.fixture(autouse=True)
def _fake_bot_memory_git_store(monkeypatch: pytest.MonkeyPatch) -> None:
    class FakeGitStore:
        pass

    monkeypatch.setattr(
        memory_module.GitStore,
        "for_bot_memory",
        staticmethod(lambda workspace, *, local=False: FakeGitStore()),
        raising=False,
    )


def _write_skill(root: Path, name: str, body: str) -> Path:
    skill_dir = root / name
    skill_dir.mkdir(parents=True)
    path = skill_dir / "SKILL.md"
    path.write_text(
        f"---\nname: {name}\ndescription: {name} test skill\n---\n\n{body}",
        encoding="utf-8",
    )
    return path


def _bot_workspace(tmp_path: Path) -> tuple[Path, Path]:
    shared = tmp_path / "workspace"
    bot = shared / "default"
    bot.mkdir(parents=True)
    return shared, bot


def test_bot_prompt_combines_scoped_memory_and_keeps_persona(tmp_path: Path) -> None:
    shared, bot = _bot_workspace(tmp_path)
    global_store = MemoryStore.for_bot_memory(shared)
    local_store = MemoryStore.for_bot_memory(bot, local=True)
    (bot / "AGENTS.md").write_text("Bot persona and address rules.", encoding="utf-8")
    global_store.user_file.write_text("Global user facts.", encoding="utf-8")
    global_store.memory_file.write_text("Global lasting memory.", encoding="utf-8")
    local_store.user_file.write_text("Bot-specific user facts.", encoding="utf-8")
    local_store.memory_file.write_text("Bot-specific lasting memory.", encoding="utf-8")

    builder = ContextBuilder(
        bot,
        bot_memory=BotPromptMemory(shared, global_store, local_store),
        memory_store=local_store,
    )
    prompt = builder.build_system_prompt()

    assert "Bot persona and address rules." in prompt
    assert "## Global User Profile\n\nGlobal user facts." in prompt
    assert "## Global Long-term Memory\n\nGlobal lasting memory." in prompt
    assert "## Bot User Profile\n\nBot-specific user facts." in prompt
    assert "## Bot Long-term Memory\n\nBot-specific lasting memory." in prompt
    assert str(global_store.wiki_dir.resolve()) in prompt
    assert str(local_store.wiki_dir.resolve()) in prompt
    assert str(global_store.memory_file.resolve()) in prompt
    assert str(global_store.user_file.resolve()) in prompt
    assert str(global_store.history_file.resolve()) in prompt
    assert str(local_store.memory_file.resolve()) in prompt
    assert str(local_store.user_file.resolve()) in prompt
    assert str(local_store.history_file.resolve()) in prompt
    assert str(local_store.persona_file.resolve()) in prompt
    assert "the current Bot's settings take precedence" in prompt


def test_bot_prompt_skips_unmodified_memory_templates_but_not_agents_template(tmp_path: Path) -> None:
    shared, bot = _bot_workspace(tmp_path)
    global_store = MemoryStore.for_bot_memory(shared)
    local_store = MemoryStore.for_bot_memory(bot, local=True)
    templates = pkg_files("nanobot") / "templates"
    user_template = (templates / "USER.md").read_text(encoding="utf-8")
    memory_template = (templates / "memory" / "MEMORY.md").read_text(encoding="utf-8")
    agents_template = (templates / "AGENTS.md").read_text(encoding="utf-8")
    global_store.user_file.write_text("\n", encoding="utf-8")
    global_store.memory_file.write_text("", encoding="utf-8")
    local_store.user_file.write_text(user_template, encoding="utf-8")
    local_store.memory_file.write_text(memory_template, encoding="utf-8")
    (bot / "AGENTS.md").write_text(agents_template, encoding="utf-8")

    builder = ContextBuilder(
        bot,
        bot_memory=BotPromptMemory(shared, global_store, local_store),
    )
    prompt = builder.build_system_prompt()

    assert "Agent Instructions" in prompt
    assert "## Global User Profile" not in prompt
    assert "## Global Long-term Memory" not in prompt
    assert "## Bot User Profile" not in prompt
    assert "## Bot Long-term Memory" not in prompt


def test_temporary_bot_chat_keeps_persona_and_removes_all_memory_access(tmp_path: Path) -> None:
    shared, bot = _bot_workspace(tmp_path)
    global_store = MemoryStore.for_bot_memory(shared)
    local_store = MemoryStore.for_bot_memory(bot, local=True)
    (bot / "AGENTS.md").write_text("Temporary chat persona.", encoding="utf-8")
    global_store.user_file.write_text("Global user facts.", encoding="utf-8")
    global_store.memory_file.write_text("Global lasting memory.", encoding="utf-8")
    local_store.user_file.write_text("Bot user facts.", encoding="utf-8")
    local_store.memory_file.write_text("Bot lasting memory.", encoding="utf-8")

    builder = ContextBuilder(
        bot,
        bot_memory=BotPromptMemory(shared, global_store, local_store),
        memory_store=local_store,
    )
    messages = builder.build_messages(
        [],
        "Use $memory to recall this.",
        include_persona=True,
        include_memory=False,
    )
    prompt = messages[0]["content"]
    user_message = messages[-1]["content"]

    assert "Temporary chat persona." in prompt
    assert "## Global User Profile" not in prompt
    assert "## Bot Long-term Memory" not in prompt
    assert str(global_store.memory_dir.resolve()) not in prompt
    assert str(local_store.memory_dir.resolve()) not in prompt
    assert "**memory**" not in prompt
    assert "[Active Skills" not in user_message
    assert "### Skill: memory" not in user_message


def test_include_persona_false_omits_bot_agents_file(tmp_path: Path) -> None:
    shared, bot = _bot_workspace(tmp_path)
    global_store = MemoryStore.for_bot_memory(shared)
    (bot / "AGENTS.md").write_text("Persona that must not load.", encoding="utf-8")
    builder = ContextBuilder(
        bot,
        bot_memory=BotPromptMemory(shared, global_store, None),
    )

    prompt = builder.build_system_prompt(include_persona=False)

    assert "Persona that must not load." not in prompt


def test_bot_memory_switch_matrix_controls_sections_and_memory_skill(tmp_path: Path) -> None:
    shared, bot = _bot_workspace(tmp_path)
    global_store = MemoryStore.for_bot_memory(shared)
    local_store = MemoryStore.for_bot_memory(bot, local=True)
    global_store.user_file.write_text("Global only user.", encoding="utf-8")
    global_store.memory_file.write_text("Global only memory.", encoding="utf-8")
    local_store.user_file.write_text("Bot only user.", encoding="utf-8")
    local_store.memory_file.write_text("Bot only memory.", encoding="utf-8")
    (bot / "AGENTS.md").write_text("Persona stays enabled.", encoding="utf-8")

    global_builder = ContextBuilder(
        bot,
        bot_memory=BotPromptMemory(shared, global_store, None),
    )
    global_prompt = global_builder.build_system_prompt()
    assert "## Global User Profile" in global_prompt
    assert "## Global Long-term Memory" in global_prompt
    assert "## Bot User Profile" not in global_prompt
    assert "Persona stays enabled." in global_prompt
    assert "**memory**" in global_prompt

    local_builder = ContextBuilder(
        bot,
        bot_memory=BotPromptMemory(shared, None, local_store),
    )
    local_prompt = local_builder.build_system_prompt()
    assert "## Global User Profile" not in local_prompt
    assert "## Bot User Profile" in local_prompt
    assert "## Bot Long-term Memory" in local_prompt
    assert "Persona stays enabled." in local_prompt
    assert "**memory**" in local_prompt

    disabled_builder = ContextBuilder(
        bot,
        bot_memory=BotPromptMemory(shared, None, None),
    )
    disabled_prompt = disabled_builder.build_system_prompt()
    assert "## Global User Profile" not in disabled_prompt
    assert "## Bot User Profile" not in disabled_prompt
    assert "Persona stays enabled." in disabled_prompt
    assert "**memory**" not in disabled_prompt
    assert disabled_builder.build_explicit_skill_context(
        "$memory",
        include_memory=True,
        has_cron=True,
    ) is None


def test_bot_memory_does_not_create_legacy_flat_paths_and_reuses_memory_store(tmp_path: Path) -> None:
    shared, bot = _bot_workspace(tmp_path)
    legacy_store = MemoryStore.for_bot_memory(shared)
    scoped_store = MemoryStore.for_bot_memory(bot, local=True)
    builder = ContextBuilder(
        bot,
        bot_memory=BotPromptMemory(shared, None, None),
        memory_store=legacy_store,
    )

    assert builder.memory is legacy_store
    assert not (bot / "memory").exists()

    no_store_builder = ContextBuilder(
        bot,
        bot_memory=BotPromptMemory(shared, None, None),
    )
    assert no_store_builder.memory is None
    assert not (bot / "memory").exists()

    scoped_without_legacy_store = ContextBuilder(
        bot,
        bot_memory=BotPromptMemory(shared, None, scoped_store),
    )
    assert scoped_without_legacy_store.memory is None
    assert not (bot / "memory").exists()


def test_skills_prefer_bot_then_global_then_builtin(tmp_path: Path) -> None:
    shared, bot = _bot_workspace(tmp_path)
    bot_skills = bot / "skills"
    global_skills = shared / "skills"
    builtin_skills = tmp_path / "builtin"
    bot_path = _write_skill(bot_skills, "shared-name", "# Bot version")
    _write_skill(bot_skills, "bot-only", "# Bot only")
    _write_skill(global_skills, "shared-name", "# Global version")
    _write_skill(global_skills, "global-only", "# Global only")
    _write_skill(builtin_skills, "shared-name", "# Builtin version")
    _write_skill(builtin_skills, "builtin-only", "# Builtin only")

    loader = SkillsLoader(
        shared,
        builtin_skills_dir=builtin_skills,
        bot_skills_dir=bot_skills,
    )
    skills = {entry["name"]: entry for entry in loader.list_skills(filter_unavailable=False)}

    assert skills["shared-name"]["source"] == "bot"
    assert skills["shared-name"]["path"] == str(bot_path)
    assert skills["bot-only"]["source"] == "bot"
    assert skills["global-only"]["source"] == "workspace"
    assert skills["builtin-only"]["source"] == "builtin"
    assert "# Bot version" in (loader.load_skill("shared-name") or "")


def test_context_builder_uses_bot_and_global_skill_directories(tmp_path: Path) -> None:
    shared, bot = _bot_workspace(tmp_path)
    _write_skill(bot / "skills", "bot-helper", "# Bot helper")
    _write_skill(shared / "skills", "global-helper", "# Global helper")
    builder = ContextBuilder(
        bot,
        bot_memory=BotPromptMemory(shared, None, None),
    )

    messages = builder.build_messages([], "Use $bot-helper and $global-helper.")
    prompt = messages[0]["content"]
    user_message = messages[-1]["content"]

    assert "**bot-helper**" in prompt
    assert "**global-helper**" in prompt
    assert "### Skill: bot-helper" in user_message
    assert "# Bot helper" in user_message
    assert "### Skill: global-helper" in user_message
    assert "# Global helper" in user_message
