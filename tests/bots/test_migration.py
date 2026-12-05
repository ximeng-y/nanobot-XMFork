from __future__ import annotations

import hashlib
import json
import os
import subprocess
from collections.abc import Callable
from pathlib import Path
from uuid import uuid4

import pytest

from nanobot.bots import (
    BotMigrationConflictError,
    BotMigrationError,
    finalize_legacy_workspace_migration,
    migrate_workspace,
    prepare_legacy_workspace_migration,
)
from nanobot.bots._templates import load_default_persona, load_legacy_template
from nanobot.bots.migration import workspace_migration_sources
from nanobot.utils.gitstore import GitStore, GitStoreError


def _write(path: Path, content: str | bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    if isinstance(content, bytes):
        path.write_bytes(content)
    else:
        path.write_text(content, encoding="utf-8")


def _legacy_workspace(tmp_path: Path) -> tuple[Path, str, str, str]:
    workspace = tmp_path / "legacy-workspace"
    workspace.mkdir()
    workspace_id = "a" * 32
    _write(workspace / ".nanobot" / "workspace-id", f"{workspace_id}\n")

    soul = "# Soul\n\nCustom personality.\n"
    agents = "# Agent Instructions\n\nCustom workspace rules.\n"
    user = "# User\n\nDurable user profile.\n"
    _write(workspace / "SOUL.md", soul)
    _write(workspace / "AGENTS.md", agents)
    _write(workspace / "USER.md", user)
    _write(workspace / "memory" / "MEMORY.md", "# Memory\n\nLegacy memory.\n")
    _write(workspace / "memory" / "history.jsonl", '{"role":"user"}\n')
    _write(workspace / "memory" / ".cursor", "cursor\n")
    _write(workspace / "memory" / ".dream_cursor", "dream\n")
    _write(workspace / "memory" / "wiki" / "page.md", "# Wiki\n\nLegacy page.\n")
    _write(workspace / "memory" / "imports" / "pending" / "item.md", "pending import\n")
    _write(workspace / "HEARTBEAT.md", "heartbeat\n")
    _write(workspace / "prompts" / "README.md", "prompt override\n")
    _write(workspace / "notes.txt", "ordinary user file\n")
    _write(workspace / "assets" / "photo.bin", b"\x00\x01\x02")
    _write(workspace / "skills" / "shared.md", "shared skill\n")
    _write(workspace / "cron" / "jobs.json", "{}\n")
    _write(workspace / "triggers" / "local.json", "{}\n")

    legacy_store = GitStore(
        workspace,
        tracked_files=["SOUL.md", "USER.md", "memory/MEMORY.md"],
        tracked_dirs=["memory/wiki"],
        tracked_state_files=("memory/.dream_cursor",),
        allow_nested_repo=True,
    )
    assert legacy_store.init() is True
    assert legacy_store.log()
    return workspace, soul, agents, user


def test_migrates_real_legacy_workspace_losslessly_and_idempotently(
    tmp_path: Path,
) -> None:
    workspace, soul, agents, user = _legacy_workspace(tmp_path)
    workspace_id_before = (workspace / ".nanobot" / "workspace-id").read_bytes()
    sources = workspace_migration_sources(workspace)
    assert {workspace / name for name in (".git", ".gitignore", "notes.txt", "assets")} <= set(sources)

    registry = migrate_workspace(workspace, default_access_mode="full")
    assert workspace_migration_sources(workspace) == ()

    memory_root = workspace / ".agents" / "memory"
    assert (memory_root / "MEMORY.md").read_text(encoding="utf-8") == (
        "# Memory\n\nLegacy memory.\n"
    )
    assert (memory_root / "history.jsonl").read_text(encoding="utf-8") == '{"role":"user"}\n'
    assert (memory_root / ".cursor").read_text(encoding="utf-8") == "cursor\n"
    assert (memory_root / ".dream_cursor").read_text(encoding="utf-8") == "dream\n"
    assert (memory_root / "wiki" / "page.md").is_file()
    assert (memory_root / "imports" / "pending" / "item.md").is_file()
    assert (memory_root / "USER.md").read_text(encoding="utf-8") == user

    default_dir = workspace / "default"
    persona = (default_dir / "AGENTS.md").read_text(encoding="utf-8")
    assert soul in persona
    assert agents in persona
    assert "## Legacy AGENTS.md Content" in persona
    assert (workspace / ".agents" / "migration-backup" / "persona" / "SOUL.md").read_text(
        encoding="utf-8"
    ) == soul
    assert (workspace / ".agents" / "migration-backup" / "persona" / "AGENTS.md").read_text(
        encoding="utf-8"
    ) == agents
    assert (default_dir / "HEARTBEAT.md").read_text(encoding="utf-8") == "heartbeat\n"
    assert (default_dir / "prompts" / "README.md").is_file()
    assert (default_dir / "notes.txt").read_text(encoding="utf-8") == "ordinary user file\n"
    assert (default_dir / "assets" / "photo.bin").read_bytes() == b"\x00\x01\x02"

    assert (workspace / "skills" / "shared.md").is_file()
    assert (workspace / "cron" / "jobs.json").is_file()
    assert (workspace / "triggers" / "local.json").is_file()
    assert (workspace / ".nanobot" / "workspace-id").read_bytes() == workspace_id_before
    assert not (workspace / "memory").exists()
    assert not (workspace / "SOUL.md").exists()
    assert not (workspace / "AGENTS.md").exists()
    assert not (workspace / "USER.md").exists()

    backup_repo = workspace / ".agents" / "migration-backup" / "legacy-memory.git"
    assert (backup_repo / "HEAD").is_file()
    assert (backup_repo / "objects").is_dir()
    assert (
        workspace / ".agents" / "migration-backup" / "legacy-memory.gitignore"
    ).is_file()
    assert not (workspace / ".git").exists()

    profiles = registry.list()
    assert [profile.id for profile in profiles] == ["default"]
    assert profiles[0].access_mode == "full"
    assert GitStore.for_bot_memory(workspace).is_initialized()
    assert GitStore.for_bot_memory(default_dir, local=True).is_initialized()

    state_path = workspace / ".agents" / "state.json"
    state = json.loads(state_path.read_text(encoding="utf-8"))
    assert state["layout_version"] == 2
    assert state["migration_summary"]["legacy_memory_repository"] is True

    bots_path = workspace / ".agents" / "bots.json"
    bots_before = bots_path.read_bytes()
    state_before = state_path.read_bytes()
    second = migrate_workspace(workspace, default_access_mode="full")
    assert [profile.id for profile in second.list()] == ["default"]
    assert bots_path.read_bytes() == bots_before
    assert state_path.read_bytes() == state_before


def test_legacy_handoff_stages_copies_until_explicit_finalization(tmp_path: Path) -> None:
    workspace, soul, agents, user = _legacy_workspace(tmp_path)
    job_id, participant = str(uuid4()), "a" * 64
    source_bytes = {
        name: (workspace / name).read_bytes()
        for name in ("SOUL.md", "AGENTS.md", "USER.md", "HEARTBEAT.md", "prompts/README.md", "notes.txt")
    }
    git_index_before = (workspace / ".git/index").read_bytes()
    gitignore_before = (workspace / ".gitignore").read_bytes()

    registry, finalize = prepare_legacy_workspace_migration(
        workspace,
        job_id=job_id,
        participant=participant,
        default_access_mode="full",
    )

    assert registry.get("default") is not None
    assert all((workspace / name).read_bytes() == content for name, content in source_bytes.items())
    assert (workspace / "memory/MEMORY.md").is_file()
    assert (workspace / ".git/HEAD").is_file()
    assert (workspace / ".git/index").read_bytes() == git_index_before
    assert (workspace / ".gitignore").read_bytes() == gitignore_before
    assert (workspace / ".agents/state.json").exists() is False
    marker = json.loads((workspace / ".agents/handoff.json").read_text(encoding="utf-8"))
    assert marker["job_id"] == job_id
    assert marker["status"] == "prepared"
    assert (workspace / ".agents/memory/MEMORY.md").read_text(encoding="utf-8") == (
        "# Memory\n\nLegacy memory.\n"
    )
    assert (workspace / ".agents/memory/USER.md").read_text(encoding="utf-8") == user
    assert soul in (workspace / "default/AGENTS.md").read_text(encoding="utf-8")
    assert agents in (workspace / "default/AGENTS.md").read_text(encoding="utf-8")
    assert (workspace / "default/prompts/README.md").read_text(encoding="utf-8") == "prompt override\n"
    assert (workspace / "default/notes.txt").read_text(encoding="utf-8") == "ordinary user file\n"

    repeated_registry, repeated_finalize = prepare_legacy_workspace_migration(
        workspace,
        job_id=job_id,
        participant=participant,
        default_access_mode="full",
    )
    assert repeated_registry.get("default") is not None
    assert all((workspace / name).read_bytes() == content for name, content in source_bytes.items())
    assert (workspace / "memory/MEMORY.md").is_file()
    assert (workspace / ".git/HEAD").is_file()
    assert (workspace / ".git/index").read_bytes() == git_index_before
    assert (workspace / ".gitignore").read_bytes() == gitignore_before

    finalize()
    repeated_finalize()
    finalize_legacy_workspace_migration(
        workspace,
        job_id=job_id,
        participant=participant,
        default_access_mode="full",
    )

    assert not (workspace / "SOUL.md").exists()
    assert not (workspace / "AGENTS.md").exists()
    assert not (workspace / "USER.md").exists()
    assert not (workspace / "HEARTBEAT.md").exists()
    assert not (workspace / "prompts").exists()
    assert not (workspace / "notes.txt").exists()
    assert not (workspace / "memory").exists()
    assert not (workspace / ".git").exists()
    assert (workspace / ".agents/memory/MEMORY.md").read_text(encoding="utf-8") == (
        "# Memory\n\nLegacy memory.\n"
    )
    assert (workspace / ".agents/memory/USER.md").read_text(encoding="utf-8") == user
    assert (workspace / "default/prompts/README.md").read_text(encoding="utf-8") == "prompt override\n"
    assert (workspace / "default/notes.txt").read_text(encoding="utf-8") == "ordinary user file\n"
    state = json.loads((workspace / ".agents/state.json").read_text(encoding="utf-8"))
    assert state["layout_version"] == 2
    assert state["migration_summary"]["legacy_handoff_job_id"] == job_id


def test_interrupted_legacy_handoff_finalization_resumes_from_preserved_sides(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from nanobot.bots import migration as migration_module

    workspace = tmp_path / "workspace"
    source_bytes = {
        "SOUL.md": b"persona\n",
        "AGENTS.md": b"instructions\n",
        "USER.md": b"user\n",
        "memory/MEMORY.md": b"memory\n",
        "HEARTBEAT.md": b"heartbeat\n",
        "prompts/README.md": b"prompt\n",
        "notes.txt": b"note\n",
    }
    for name, content in source_bytes.items():
        _write(workspace / name, content)
    job_id, participant = str(uuid4()), "a" * 64
    _, finalize = prepare_legacy_workspace_migration(
        workspace,
        job_id=job_id,
        participant=participant,
    )

    merge_move = migration_module._merge_move

    def interrupted(current: Path, source: Path, destination: Path, moved: list[str]) -> None:
        if source.name == "HEARTBEAT.md":
            raise BotMigrationError("fixture interruption")
        merge_move(current, source, destination, moved)

    with monkeypatch.context() as patch:
        patch.setattr(migration_module, "_merge_move", interrupted)
        with pytest.raises(BotMigrationError, match="fixture interruption"):
            finalize()

    marker = json.loads((workspace / ".agents/handoff.json").read_text(encoding="utf-8"))
    assert marker["status"] == "finalizing"
    assert not (workspace / ".agents/state.json").exists()
    assert not (workspace / "AGENTS.md").exists()
    assert (workspace / ".agents/migration-backup/persona/AGENTS.md").read_bytes() == (
        source_bytes["AGENTS.md"]
    )
    assert (workspace / "HEARTBEAT.md").read_bytes() == source_bytes["HEARTBEAT.md"]
    assert (workspace / "default/HEARTBEAT.md").read_bytes() == source_bytes["HEARTBEAT.md"]

    finalize()

    assert json.loads(
        (workspace / ".agents/state.json").read_text(encoding="utf-8")
    )["layout_version"] == 2
    assert (workspace / ".agents/memory/USER.md").read_bytes() == source_bytes["USER.md"]
    assert (workspace / ".agents/memory/MEMORY.md").read_bytes() == source_bytes["memory/MEMORY.md"]
    assert (workspace / "default/HEARTBEAT.md").read_bytes() == source_bytes["HEARTBEAT.md"]
    assert (workspace / "default/prompts/README.md").read_bytes() == source_bytes["prompts/README.md"]
    assert (workspace / "default/notes.txt").read_bytes() == source_bytes["notes.txt"]


def test_legacy_handoff_retry_does_not_overwrite_changed_staged_copy(tmp_path: Path) -> None:
    workspace = tmp_path / "workspace"
    _write(workspace / "SOUL.md", "legacy persona\n")
    _write(workspace / "memory/MEMORY.md", "legacy memory\n")
    job_id, participant = str(uuid4()), "a" * 64
    prepare_legacy_workspace_migration(
        workspace,
        job_id=job_id,
        participant=participant,
    )
    staged = workspace / ".agents/memory/MEMORY.md"
    staged.write_text("changed after staging\n", encoding="utf-8")

    with pytest.raises(BotMigrationConflictError, match="different staged content"):
        prepare_legacy_workspace_migration(
            workspace,
            job_id=job_id,
            participant=participant,
        )

    assert (workspace / "memory/MEMORY.md").read_text(encoding="utf-8") == "legacy memory\n"
    assert staged.read_text(encoding="utf-8") == "changed after staging\n"
    assert not (workspace / ".agents/state.json").exists()


def test_legacy_handoff_predecessor_requires_verified_restoration(tmp_path: Path) -> None:
    workspace = tmp_path / "workspace"
    _write(workspace / "SOUL.md", "legacy persona\n")
    _write(workspace / "memory/MEMORY.md", "legacy memory\n")
    previous_job, participant = str(uuid4()), "a" * 64
    prepare_legacy_workspace_migration(
        workspace,
        job_id=previous_job,
        participant=participant,
    )
    marker_path = workspace / ".agents/handoff.json"
    original_marker = marker_path.read_text(encoding="utf-8")

    with pytest.raises(BotMigrationConflictError, match="no verified restoration"):
        prepare_legacy_workspace_migration(
            workspace,
            job_id=str(uuid4()),
            participant=participant,
        )
    with pytest.raises(BotMigrationConflictError, match="different update participant"):
        prepare_legacy_workspace_migration(
            workspace,
            job_id=str(uuid4()),
            participant="b" * 64,
        )

    marker = json.loads(original_marker)
    marker["status"] = "finalizing"
    marker_path.write_text(json.dumps(marker), encoding="utf-8")
    with pytest.raises(BotMigrationConflictError, match="already finalizing"):
        prepare_legacy_workspace_migration(
            workspace,
            job_id=str(uuid4()),
            participant=participant,
        )

    marker_path.write_text(original_marker, encoding="utf-8")
    _write(workspace / ".agents/state.json", '{"layout_version": 2}\n')
    with pytest.raises(BotMigrationConflictError, match="completed update job"):
        prepare_legacy_workspace_migration(
            workspace,
            job_id=str(uuid4()),
            participant=participant,
        )

    assert marker_path.read_text(encoding="utf-8") == original_marker
    assert (workspace / "SOUL.md").read_text(encoding="utf-8") == "legacy persona\n"
    assert (workspace / "memory/MEMORY.md").read_text(encoding="utf-8") == "legacy memory\n"


def test_legacy_handoff_takeover_rejects_different_staged_content(
    tmp_path: Path,
) -> None:
    workspace = tmp_path / "workspace"
    _write(workspace / "SOUL.md", "legacy persona\n")
    _write(workspace / "memory/MEMORY.md", "legacy memory\n")
    previous_job, participant = str(uuid4()), "a" * 64
    prepare_legacy_workspace_migration(
        workspace,
        job_id=previous_job,
        participant=participant,
    )
    staged = workspace / ".agents/memory/MEMORY.md"
    staged.write_text("foreign staged content\n", encoding="utf-8")
    source = workspace / "memory/MEMORY.md"
    backup_hashes = {str(source): hashlib.sha256(source.read_bytes()).hexdigest()}

    def previous_backup_hashes(job_id: str):
        assert job_id == previous_job
        return backup_hashes

    with pytest.raises(BotMigrationConflictError, match="different staged content"):
        prepare_legacy_workspace_migration(
            workspace,
            job_id=str(uuid4()),
            participant=participant,
            legacy_handoff_backup_hashes=previous_backup_hashes,
        )

    marker = json.loads((workspace / ".agents/handoff.json").read_text(encoding="utf-8"))
    assert marker["job_id"] == previous_job
    assert marker["status"] == "prepared"
    assert (workspace / "memory/MEMORY.md").read_text(encoding="utf-8") == "legacy memory\n"
    assert staged.read_text(encoding="utf-8") == "foreign staged content\n"


def test_legacy_handoff_takeover_refreshes_copy_proven_by_previous_backup(
    tmp_path: Path,
) -> None:
    workspace = tmp_path / "workspace"
    _write(workspace / "SOUL.md", "legacy persona\n")
    _write(workspace / "memory/MEMORY.md", "legacy memory\n")
    source_cursor = workspace / "memory/.dream_cursor"
    _write(source_cursor, "1")
    previous_job, participant = str(uuid4()), "a" * 64
    prepare_legacy_workspace_migration(
        workspace,
        job_id=previous_job,
        participant=participant,
    )
    staged_cursor = workspace / ".agents/memory/.dream_cursor"
    assert staged_cursor.read_text(encoding="utf-8") == "1"
    previous_hash = hashlib.sha256(source_cursor.read_bytes()).hexdigest()
    source_cursor.write_text("2", encoding="utf-8")
    retry_job = str(uuid4())

    def previous_backup_hashes(job_id: str):
        assert job_id == previous_job
        return {str(source_cursor): previous_hash}

    prepare_legacy_workspace_migration(
        workspace,
        job_id=retry_job,
        participant=participant,
        legacy_handoff_backup_hashes=previous_backup_hashes,
    )

    assert source_cursor.read_text(encoding="utf-8") == "2"
    assert staged_cursor.read_text(encoding="utf-8") == "2"
    marker = json.loads((workspace / ".agents/handoff.json").read_text(encoding="utf-8"))
    assert marker["job_id"] == retry_job
    assert marker["status"] == "prepared"


def test_legacy_handoff_preserves_plain_gitignore_across_git_store_init(tmp_path: Path) -> None:
    workspace = tmp_path / "workspace"
    _write(workspace / "SOUL.md", "persona\n")
    _write(workspace / "memory/MEMORY.md", "memory\n")
    _write(workspace / ".gitignore", "custom-ignore/\n*.tmp\n")
    job_id, participant = str(uuid4()), "a" * 64
    _, finalize = prepare_legacy_workspace_migration(
        workspace,
        job_id=job_id,
        participant=participant,
    )

    assert (workspace / ".gitignore").read_text(encoding="utf-8") == "custom-ignore/\n*.tmp\n"
    staged = (workspace / "default/.gitignore").read_text(encoding="utf-8")
    assert staged.startswith("custom-ignore/\n*.tmp\n")
    assert "/*" in staged

    prepare_legacy_workspace_migration(
        workspace,
        job_id=job_id,
        participant=participant,
    )
    finalize()

    assert not (workspace / ".gitignore").exists()
    assert (workspace / "default/.gitignore").read_text(encoding="utf-8") == staged


def test_migration_conflict_preserves_both_sides_and_can_resume(tmp_path: Path) -> None:
    workspace = tmp_path / "workspace"
    _write(workspace / "memory" / "MEMORY.md", "legacy memory\n")
    _write(workspace / "SOUL.md", "# Custom\n")
    conflict = workspace / ".agents" / "memory" / "MEMORY.md"
    _write(conflict, "existing new memory\n")
    state_path = workspace / ".agents" / "state.json"

    with pytest.raises(BotMigrationConflictError, match="overwrite"):
        migrate_workspace(workspace)

    assert (workspace / "memory" / "MEMORY.md").read_text(encoding="utf-8") == "legacy memory\n"
    assert conflict.read_text(encoding="utf-8") == "existing new memory\n"
    assert not state_path.exists()

    conflict.unlink()
    registry = migrate_workspace(workspace)

    assert registry.get("default") is not None
    assert (workspace / ".agents" / "memory" / "MEMORY.md").read_text(
        encoding="utf-8"
    ) == "legacy memory\n"
    assert json.loads(state_path.read_text(encoding="utf-8"))["layout_version"] == 2


def test_old_defaults_are_recognized_while_custom_content_is_preserved(
    tmp_path: Path,
) -> None:
    default_only = tmp_path / "default-only"
    _write(default_only / "SOUL.md", load_legacy_template("legacy/SOUL.md"))
    _write(default_only / "AGENTS.md", load_legacy_template("AGENTS.md"))
    migrate_workspace(default_only)
    assert (default_only / "default" / "AGENTS.md").read_text(
        encoding="utf-8"
    ) == load_default_persona()

    custom_agents = tmp_path / "custom-agents"
    _write(custom_agents / "SOUL.md", load_legacy_template("SOUL.md"))
    _write(custom_agents / "AGENTS.md", "# Custom workspace rules\n")
    migrate_workspace(custom_agents)
    merged = (custom_agents / "default" / "AGENTS.md").read_text(encoding="utf-8")
    assert merged.startswith(load_default_persona().rstrip())
    assert "# Custom workspace rules\n" in merged

    custom_soul = tmp_path / "custom-soul"
    _write(custom_soul / "SOUL.md", "# Custom persona\n")
    _write(custom_soul / "AGENTS.md", load_legacy_template("AGENTS.md"))
    migrate_workspace(custom_soul)
    assert (custom_soul / "default" / "AGENTS.md").read_text(
        encoding="utf-8"
    ) == "# Custom persona\n"


def test_fresh_workspace_initializes_v2_without_legacy_files(tmp_path: Path) -> None:
    workspace = tmp_path / "fresh"

    registry = migrate_workspace(workspace)

    assert registry.get("default") is not None
    assert (workspace / "default" / "AGENTS.md").is_file()
    assert (workspace / ".agents" / "memory" / ".git").is_dir()
    assert json.loads(
        (workspace / ".agents" / "state.json").read_text(encoding="utf-8")
    )["layout_version"] == 2


def test_custom_workspace_git_repository_is_left_untouched(tmp_path: Path) -> None:
    workspace = tmp_path / "custom-repo"
    workspace.mkdir()
    subprocess.run(["git", "init", "--quiet", str(workspace)], check=True)
    _write(workspace / ".gitignore", "custom-ignore\n")
    _write(workspace / "SOUL.md", "# Custom Soul\n")
    _write(workspace / "USER.md", "# User\n")
    _write(workspace / "memory" / "MEMORY.md", "legacy\n")
    git_dir_before = (workspace / ".git").resolve()
    assert workspace_migration_sources(workspace) == ()

    migrate_workspace(workspace)

    assert (workspace / ".git").resolve() == git_dir_before
    assert (workspace / ".git").is_dir()
    assert (workspace / ".gitignore").read_text(encoding="utf-8") == "custom-ignore\n"
    assert (workspace / ".agents" / "memory" / ".git").is_dir()


@pytest.mark.parametrize("kind", ["symlink", "junction"])
@pytest.mark.parametrize("side", ["source", "destination"])
def test_migration_rejects_linked_memory_subdirectory_without_moving_files(
    tmp_path: Path, request: pytest.FixtureRequest, kind: str, side: str,
) -> None:
    workspace = tmp_path / "workspace"
    outside = tmp_path / "outside"
    _write(outside / "keep.md", "outside\n")
    source = workspace / "memory" / "wiki"
    destination = workspace / ".agents" / "memory" / "wiki"
    link = source if side == "source" else destination
    link.parent.mkdir(parents=True)
    safe = destination if side == "source" else source
    _write(safe / "page.md", "workspace\n")
    if kind == "junction":
        make_junction: Callable[[Path, Path], None] = request.getfixturevalue("make_junction")
        make_junction(link, outside)
    else:
        try:
            link.symlink_to(outside, target_is_directory=True)
        except OSError as exc:
            pytest.skip(f"symlinks unavailable: {exc}")

    with pytest.raises(BotMigrationConflictError, match="linked path"):
        migrate_workspace(workspace)

    assert (safe / "page.md").read_bytes() == b"workspace" + os.linesep.encode()
    assert {path.name for path in outside.iterdir()} == {"keep.md"}
    assert not (workspace / ".agents" / "state.json").exists()


def test_resume_uses_archived_persona_and_does_not_overwrite_edits(tmp_path: Path) -> None:
    workspace = tmp_path / "workspace"
    _write(workspace / "SOUL.md", "Custom soul")
    _write(workspace / "AGENTS.md", "Custom agents")
    _write(workspace / "notes.txt", "source notes")
    _write(workspace / "default" / "notes.txt", "conflicting notes")
    persona_path = workspace / "default" / "AGENTS.md"

    with pytest.raises(BotMigrationConflictError, match="notes.txt"):
        migrate_workspace(workspace)
    original = persona_path.read_bytes()
    assert b"Custom soul" in original and b"Custom agents" in original
    assert not (workspace / "SOUL.md").exists()
    assert not (workspace / "AGENTS.md").exists()

    (workspace / "default" / "notes.txt").unlink()
    persona_path.write_bytes(b"Edited after first attempt")
    with pytest.raises(BotMigrationConflictError, match="different Bot persona"):
        migrate_workspace(workspace)
    assert persona_path.read_bytes() == b"Edited after first attempt"
    assert not (workspace / ".agents" / "state.json").exists()

    persona_path.write_bytes(original)
    registry = migrate_workspace(workspace)
    assert (workspace / "default" / "notes.txt").read_bytes() == b"source notes"
    assert registry.read_persona("default").encode() == original


@pytest.mark.skipif(os.name != "nt", reason="Windows path name comparison")
def test_windows_migration_preserves_mixed_case_reserved_directories(tmp_path: Path) -> None:
    workspace = tmp_path / "workspace"
    workspace_id = b"1234567890abcdef1234567890abcdef\n"
    _write(workspace / ".Nanobot" / "workspace-id", workspace_id)
    _write(workspace / ".AGENTS" / "marker.txt", b"retain")
    _write(workspace / "Skills" / "sample.md", b"shared")
    _write(workspace / "Heartbeat.md", b"move")

    registry = migrate_workspace(workspace)

    assert (workspace / ".Nanobot" / "workspace-id").read_bytes() == workspace_id
    assert (workspace / ".AGENTS" / "marker.txt").read_bytes() == b"retain"
    assert (workspace / "Skills" / "sample.md").read_bytes() == b"shared"
    assert (registry.bot_dir("default") / "HEARTBEAT.md").read_bytes() == b"move"


@pytest.mark.parametrize("user_change", ["extra-ref", "staged", "user-commit"])
def test_old_memory_repo_with_user_changes_is_not_archived(
    tmp_path: Path, user_change: str,
) -> None:
    workspace, _, _, _ = _legacy_workspace(tmp_path)
    git = ["git", "-C", str(workspace)]
    if user_change == "extra-ref":
        subprocess.run([*git, "branch", "personal"], check=True)
        # 检查 packed refs，不只检查松散分支文件。
        subprocess.run([*git, "pack-refs", "--all"], check=True)
    else:
        _write(workspace / "SOUL.md", "User's staged persona")
        subprocess.run([*git, "add", "SOUL.md"], check=True)
        if user_change == "user-commit":
            subprocess.run(
                [*git, "-c", "user.name=Fixture", "-c", "user.email=fixture@example.com",
                 "commit", "-qm", "User commit"],
                check=True,
            )
    refs = subprocess.check_output([*git, "show-ref"])
    index = (workspace / ".git" / "index").read_bytes()

    migrate_workspace(workspace)

    assert subprocess.check_output([*git, "show-ref"]) == refs
    assert (workspace / ".git" / "index").read_bytes() == index
    assert not (workspace / ".agents" / "migration-backup" / "legacy-memory.git").exists()


def test_legacy_repo_is_kept_until_global_baseline_succeeds(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    workspace, _, _, _ = _legacy_workspace(tmp_path)
    initialize = GitStore.init

    def fail_global_init(store: GitStore) -> bool:
        if store._workspace == workspace / ".agents" / "memory":
            raise GitStoreError("fixture baseline failure")
        return initialize(store)

    with monkeypatch.context() as patch:
        patch.setattr(GitStore, "init", fail_global_init)
        with pytest.raises(GitStoreError, match="fixture baseline failure"):
            migrate_workspace(workspace)
    assert (workspace / ".git" / "HEAD").is_file()
    assert (workspace / ".gitignore").is_file()
    assert not (workspace / ".agents" / "state.json").exists()

    migrate_workspace(workspace)
    assert GitStore.for_bot_memory(workspace).log()
    assert (workspace / ".agents" / "migration-backup" / "legacy-memory.git" / "HEAD").is_file()


def test_migration_refuses_existing_user_repo_in_default_bot(tmp_path: Path) -> None:
    workspace, _, _, _ = _legacy_workspace(tmp_path)
    default = workspace / "default"
    _write(default / "notes.txt", b"user file")
    git = ["git", "-C", str(default)]
    subprocess.run([*git, "init", "--quiet"], check=True)
    subprocess.run([*git, "add", "notes.txt"], check=True)
    index = (default / ".git" / "index").read_bytes()
    head = (default / ".git" / "HEAD").read_bytes()

    with pytest.raises(BotMigrationConflictError, match="unmanaged Bot memory repository"):
        migrate_workspace(workspace)

    assert (default / ".git" / "index").read_bytes() == index
    assert (default / ".git" / "HEAD").read_bytes() == head
    assert (workspace / "SOUL.md").is_file()
    assert (workspace / ".git" / "HEAD").is_file()
