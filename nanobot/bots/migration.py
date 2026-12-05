from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import stat
import tempfile
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import TYPE_CHECKING, cast
from uuid import UUID

from filelock import FileLock
from loguru import logger

from nanobot.bots._templates import load_default_persona, load_legacy_template
from nanobot.bots.models import AccessMode, validate_access_mode
from nanobot.bots.registry import BotRegistry
from nanobot.utils.atomic_file import atomic_write_text, read_atomic_bytes, replace_atomic
from nanobot.utils.gitstore import GitStore

if TYPE_CHECKING:
    from dulwich.objects import Blob
    from dulwich.refs import Ref
    from dulwich.repo import Repo

_LAYOUT_VERSION = 2
_MIGRATION_LOCK_TIMEOUT_SECONDS = 30
_STATE_MAX_BYTES = 1024 * 1024
_HANDOFF_MARKER_NAME = "handoff.json"
_HANDOFF_MARKER_MAX_BYTES = 256 * 1024
_HANDOFF_STATUSES = {"prepared", "finalizing"}
_HANDOFF_SOURCE_NAMES = (
    "memory",
    "USER.md",
    "SOUL.md",
    "AGENTS.md",
    "HEARTBEAT.md",
    "prompts",
)
_PRESERVED_ROOT_NAMES = {
    ".agents",
    ".nanobot",
    "default",
    "skills",
    "cron",
    "triggers",
}
_HANDLED_ROOT_NAMES = {
    "SOUL.md",
    "AGENTS.md",
    "USER.md",
    "memory",
    "HEARTBEAT.md",
    "prompts",
}
_LEGACY_TREE_PATHS = {
    ".gitignore",
    "SOUL.md",
    "USER.md",
    "memory/MEMORY.md",
    "memory/.dream_cursor",
}
_LEGACY_TREE_PREFIXES = ("memory/wiki/",)
_LEGACY_AUTHOR = b"nanobot <nanobot@dream>"
_LEGACY_CORE_KEYS = {
    b"repositoryformatversion", b"filemode", b"symlinks", b"bare", b"logallrefupdates",
}
LegacyHandoffBackupHashes = Callable[[str], Mapping[str, str] | None]


class BotMigrationError(RuntimeError):
    """Raised when a legacy workspace cannot be migrated without data loss."""


class BotMigrationConflictError(BotMigrationError):
    pass


def _other_root_entries(workspace: Path, *, has_git_metadata: bool) -> tuple[Path, ...]:
    reserved = {os.path.normcase(name) for name in _PRESERVED_ROOT_NAMES | _HANDLED_ROOT_NAMES}
    if has_git_metadata:
        reserved.update({".git", ".gitignore"})
    return tuple(
        path for path in sorted(workspace.iterdir(), key=lambda entry: entry.name)
        if os.path.normcase(path.name) not in reserved
    )


def workspace_migration_sources(workspace: Path) -> tuple[Path, ...]:
    """列出尚须归位的额外根条目，供启动租约和更新备份共用。"""
    workspace = workspace.absolute()
    if not workspace.is_dir():
        return ()
    resolved = workspace.resolve()
    state_path = resolved / ".agents" / "state.json"
    _check_workspace_path(resolved, state_path)
    if _read_state(state_path).get("layout_version") is not None:
        return ()
    if Path.home().resolve().is_relative_to(resolved):
        raise BotMigrationError("Choose a dedicated workspace before migrating the Bot layout")
    git_dir = workspace / ".git"
    entries = _other_root_entries(workspace, has_git_metadata=_entry_exists(git_dir))
    if _is_legacy_memory_repository(resolved):
        entries += (git_dir, workspace / ".gitignore")
    return entries


@dataclass(frozen=True)
class _HandoffMarker:
    job_id: str
    participant: str
    status: str
    source_names: tuple[str, ...]


def _handoff_marker_path(workspace: Path) -> Path:
    return workspace / ".agents" / _HANDOFF_MARKER_NAME


def _validate_handoff_source_name(name: object) -> str:
    if (not isinstance(name, str) or not name or name in {".", ".."}
            or Path(name).is_absolute() or Path(name).name != name
            or "/" in name or "\\" in name or "\0" in name):
        raise BotMigrationError("legacy handoff marker contains an invalid source name")
    return name


def _read_handoff_marker(workspace: Path) -> _HandoffMarker | None:
    path = _handoff_marker_path(workspace)
    _check_workspace_path(workspace, path)
    if not _entry_exists(path):
        return None
    _assert_regular_unlinked(path)
    if path.stat().st_size > _HANDOFF_MARKER_MAX_BYTES:
        raise BotMigrationError(f"legacy handoff marker is too large: {path}")
    try:
        raw = json.loads(read_atomic_bytes(path, max_bytes=_HANDOFF_MARKER_MAX_BYTES + 1))
    except (OSError, UnicodeError, json.JSONDecodeError) as exc:
        raise BotMigrationError(f"legacy handoff marker could not be loaded: {path}") from exc
    if not isinstance(raw, dict):
        raise BotMigrationError("legacy handoff marker root must be an object")
    payload = cast(dict[str, object], raw)
    job_id = payload.get("job_id")
    participant = payload.get("participant")
    status = payload.get("status")
    source_names = payload.get("source_names")
    try:
        valid_job_id = isinstance(job_id, str) and str(UUID(job_id)) == job_id
    except ValueError:
        valid_job_id = False
    if (payload.get("schema_version") != 1
            or not valid_job_id
            or not isinstance(participant, str) or not re.fullmatch(r"[0-9a-f]{64}", participant)
            or not isinstance(status, str) or status not in _HANDOFF_STATUSES
            or not isinstance(source_names, list)):
        raise BotMigrationError(f"legacy handoff marker is invalid: {path}")
    raw_names = cast(list[object], source_names)
    if len(raw_names) > 40_000:
        raise BotMigrationError(f"legacy handoff marker has too many sources: {path}")
    names = tuple(_validate_handoff_source_name(name) for name in raw_names)
    if len({os.path.normcase(name) for name in names}) != len(names):
        raise BotMigrationError(f"legacy handoff marker has duplicate source names: {path}")
    return _HandoffMarker(cast(str, job_id), participant, status, names)


def _write_handoff_marker(workspace: Path, marker: _HandoffMarker) -> None:
    path = _handoff_marker_path(workspace)
    _check_workspace_path(workspace, path)
    content = json.dumps({
        "schema_version": 1,
        "job_id": marker.job_id,
        "participant": marker.participant,
        "status": marker.status,
        "source_names": list(marker.source_names),
    }, ensure_ascii=False, separators=(",", ":")) + "\n"
    if len(content.encode("utf-8")) > _HANDOFF_MARKER_MAX_BYTES:
        raise BotMigrationError("legacy handoff marker is too large")
    atomic_write_text(path, content)


def legacy_handoff_marker_state(
    workspace: Path,
    *,
    job_id: str,
    participant: str,
    legacy_handoff_backup_hashes: LegacyHandoffBackupHashes | None = None,
) -> str | None:
    """Return this handoff's staging state after validating a restored predecessor."""
    workspace = Path(workspace).absolute()
    marker = _read_handoff_marker(workspace)
    if marker is None:
        return None
    if marker.participant != participant:
        raise BotMigrationConflictError(
            "legacy workspace staging belongs to a different update participant"
        )
    layout_version = _read_state(workspace / ".agents" / "state.json").get("layout_version")
    if layout_version == _LAYOUT_VERSION:
        if marker.job_id != job_id:
            raise BotMigrationConflictError(
                "legacy workspace staging belongs to a completed update job"
            )
        return "completed"
    if layout_version is None:
        if marker.job_id != job_id:
            if marker.status != "prepared":
                raise BotMigrationConflictError(
                    "legacy workspace staging belongs to an update that is already finalizing"
                )
            backup_hashes = (
                legacy_handoff_backup_hashes(marker.job_id)
                if legacy_handoff_backup_hashes is not None
                else None
            )
            if backup_hashes is None:
                raise BotMigrationConflictError(
                    "legacy workspace staging has no verified restoration of the prior service"
                )
        return marker.status
    raise BotMigrationError(f"unsupported workspace layout_version: {layout_version!r}")


def _legacy_handoff_source_names(
    workspace: Path,
    *,
    legacy_memory_repository: bool,
    has_git_metadata: bool,
) -> tuple[str, ...]:
    names: dict[str, str] = {}
    for name in _HANDOFF_SOURCE_NAMES:
        if _entry_exists(workspace / name):
            names[os.path.normcase(name)] = name
    for entry in _other_root_entries(workspace, has_git_metadata=has_git_metadata):
        names[os.path.normcase(entry.name)] = entry.name
    if legacy_memory_repository:
        for name in (".git", ".gitignore"):
            if _entry_exists(workspace / name):
                names[os.path.normcase(name)] = name
    return tuple(sorted(names.values(), key=lambda name: (os.path.normcase(name), name)))


def _legacy_handoff_destination(
    workspace: Path,
    name: str,
    *,
    legacy_memory_repository: bool,
) -> Path:
    normalized = os.path.normcase(name)
    if normalized == os.path.normcase("memory"):
        return workspace / ".agents" / "memory"
    if normalized == os.path.normcase("USER.md"):
        return workspace / ".agents" / "memory" / "USER.md"
    if normalized in {os.path.normcase("SOUL.md"), os.path.normcase("AGENTS.md")}:
        return workspace / ".agents" / "migration-backup" / "persona" / name
    if normalized in {os.path.normcase("HEARTBEAT.md"), os.path.normcase("prompts")}:
        return workspace / "default" / name
    if legacy_memory_repository and normalized == os.path.normcase(".git"):
        return workspace / ".agents" / "migration-backup" / "legacy-memory.git"
    if legacy_memory_repository and normalized == os.path.normcase(".gitignore"):
        return workspace / ".agents" / "migration-backup" / "legacy-memory.gitignore"
    return workspace / "default" / name


def migrate_workspace(
    root: Path,
    *,
    default_access_mode: AccessMode = "restricted",
) -> BotRegistry:
    """Migrate one legacy workspace to layout v2, leaving v2 state untouched."""
    workspace = Path(root).expanduser().resolve(strict=False)
    access_mode = validate_access_mode(default_access_mode)
    _ensure_directory(workspace)
    agents_dir = workspace / ".agents"
    _ensure_directory(agents_dir)
    state_path = agents_dir / "state.json"
    lock = FileLock(
        str(agents_dir / "migration.lock"),
        timeout=_MIGRATION_LOCK_TIMEOUT_SECONDS,
    )

    with lock:
        state = _read_state(state_path)
        layout_version = state.get("layout_version")
        if layout_version == _LAYOUT_VERSION:
            return BotRegistry(workspace, default_access_mode=access_mode)
        if layout_version is not None:
            raise BotMigrationError(
                f"unsupported workspace layout_version: {layout_version!r}"
            )

        moved: list[str] = []
        legacy_memory_repo = _is_legacy_memory_repository(workspace)
        has_git_metadata = _entry_exists(workspace / ".git")
        if has_git_metadata and not legacy_memory_repo:
            logger.warning("Workspace Git repository at {} is not managed; leaving it in place", workspace)
        memory_root = agents_dir / "memory"
        default_dir = workspace / "default"
        global_store = GitStore.for_bot_memory(workspace)
        default_store = GitStore.for_bot_memory(default_dir, local=True)
        for worktree, store in ((memory_root, global_store), (default_dir, default_store)):
            _check_workspace_path(workspace, worktree)
            if _entry_exists(worktree / ".git") and not store.is_initialized():
                raise BotMigrationConflictError(
                    f"Refusing to migrate into unmanaged Bot memory repository: {worktree / '.git'}"
                )
        _ensure_directory(memory_root)

        legacy_memory = workspace / "memory"
        if _entry_exists(legacy_memory):
            _merge_move(workspace, legacy_memory, memory_root, moved)

        legacy_user = workspace / "USER.md"
        if _entry_exists(legacy_user):
            _merge_move(workspace, legacy_user, memory_root / "USER.md", moved)

        _ensure_directory(default_dir)
        persona = _merged_default_persona(workspace)
        _write_or_require_match(default_dir / "AGENTS.md", persona)
        _backup_persona_sources(workspace, agents_dir / "migration-backup" / "persona", moved)

        for name in ("HEARTBEAT.md", "prompts"):
            source = workspace / name
            if _entry_exists(source):
                _merge_move(workspace, source, default_dir / name, moved)

        for entry in _other_root_entries(workspace, has_git_metadata=has_git_metadata):
            _merge_move(workspace, entry, default_dir / entry.name, moved)

        registry = BotRegistry(workspace, default_access_mode=access_mode)
        registry.ensure_default()

        if global_store.init():
            logger.info("Initialized global Bot memory store at {}", memory_root)
        global_store.auto_commit("migration: import legacy global memory")

        default_store.init()
        default_store.auto_commit("migration: initialize default Bot memory")

        if legacy_memory_repo:
            _backup_legacy_memory_repository(workspace, agents_dir, moved)

        migrated_at = _utc_now()
        state.update(
            {
                "layout_version": _LAYOUT_VERSION,
                "migrated_at": migrated_at,
                "updated_at": migrated_at,
                "migration_summary": {
                    "legacy_memory_repository": legacy_memory_repo,
                    "moved": moved,
                },
            }
        )
        atomic_write_text(
            state_path,
            json.dumps(state, ensure_ascii=False, indent=2) + "\n",
        )
        return registry


def _require_handoff_marker(
    workspace: Path,
    *,
    job_id: str,
    participant: str,
    allow_predecessor: bool = False,
    legacy_handoff_backup_hashes: LegacyHandoffBackupHashes | None = None,
) -> _HandoffMarker:
    marker = _read_handoff_marker(workspace)
    if marker is None:
        raise BotMigrationConflictError("legacy workspace staging marker is missing")
    if (marker.job_id, marker.participant) != (job_id, participant):
        if not allow_predecessor:
            raise BotMigrationConflictError(
                "legacy workspace staging belongs to a different update participant"
            )
        legacy_handoff_marker_state(
            workspace,
            job_id=job_id,
            participant=participant,
            legacy_handoff_backup_hashes=legacy_handoff_backup_hashes,
        )
    return marker


def prepare_legacy_workspace_migration(
    root: Path,
    *,
    job_id: str,
    participant: str,
    default_access_mode: AccessMode = "restricted",
    legacy_handoff_backup_hashes: LegacyHandoffBackupHashes | None = None,
) -> tuple[BotRegistry, Callable[[], None]]:
    """Copy legacy sources into the real Bot layout while retaining every old path."""
    workspace = Path(root).expanduser().resolve(strict=False)
    access_mode = validate_access_mode(default_access_mode)
    _ensure_directory(workspace)
    agents_dir = workspace / ".agents"
    default_dir = workspace / "default"
    marker = _read_handoff_marker(workspace)
    if marker is None:
        if _entry_exists(agents_dir) or _entry_exists(default_dir):
            raise BotMigrationConflictError(
                "An existing .agents or default workspace was not created by this handoff"
            )
        legacy_memory_repository = _is_legacy_memory_repository(workspace)
        has_git_metadata = _entry_exists(workspace / ".git")
        _ensure_directory(agents_dir)
        marker = _HandoffMarker(
            job_id,
            participant,
            "prepared",
            _legacy_handoff_source_names(
                workspace,
                legacy_memory_repository=legacy_memory_repository,
                has_git_metadata=has_git_metadata,
            ),
        )
        try:
            _write_handoff_marker(workspace, marker)
        except BaseException:
            try:
                agents_dir.rmdir()
            except OSError:
                pass
            raise
    else:
        legacy_handoff_marker_state(
            workspace,
            job_id=job_id,
            participant=participant,
            legacy_handoff_backup_hashes=legacy_handoff_backup_hashes,
        )

    lock = FileLock(
        str(agents_dir / "migration.lock"),
        timeout=_MIGRATION_LOCK_TIMEOUT_SECONDS,
    )
    with lock:
        marker = _require_handoff_marker(
            workspace,
            job_id=job_id,
            participant=participant,
            allow_predecessor=True,
            legacy_handoff_backup_hashes=legacy_handoff_backup_hashes,
        )
        state = _read_state(agents_dir / "state.json")
        layout_version = state.get("layout_version")
        if layout_version == _LAYOUT_VERSION:
            registry = BotRegistry(workspace, default_access_mode=access_mode)
        elif layout_version is not None:
            raise BotMigrationError(
                f"unsupported workspace layout_version: {layout_version!r}"
            )
        else:
            marker, registry = _prepare_legacy_handoff_locked(
                workspace,
                marker,
                job_id=job_id,
                participant=participant,
                access_mode=access_mode,
                legacy_handoff_backup_hashes=legacy_handoff_backup_hashes,
            )

    def finalize() -> None:
        finalize_legacy_workspace_migration(
            workspace,
            job_id=job_id,
            participant=participant,
            default_access_mode=access_mode,
        )

    return registry, finalize


def finalize_legacy_workspace_migration(
    root: Path,
    *,
    job_id: str,
    participant: str,
    default_access_mode: AccessMode = "restricted",
) -> BotRegistry:
    """Commit the staged migration after exact activation, then open task intake."""
    workspace = Path(root).expanduser().resolve(strict=False)
    access_mode = validate_access_mode(default_access_mode)
    _ensure_directory(workspace)
    agents_dir = workspace / ".agents"
    _ensure_directory(agents_dir)
    lock = FileLock(
        str(agents_dir / "migration.lock"),
        timeout=_MIGRATION_LOCK_TIMEOUT_SECONDS,
    )
    with lock:
        marker = _require_handoff_marker(
            workspace,
            job_id=job_id,
            participant=participant,
        )
        state = _read_state(agents_dir / "state.json")
        layout_version = state.get("layout_version")
        if layout_version == _LAYOUT_VERSION:
            return BotRegistry(workspace, default_access_mode=access_mode)
        if layout_version is not None:
            raise BotMigrationError(
                f"unsupported workspace layout_version: {layout_version!r}"
            )

        marker = _HandoffMarker(
            marker.job_id,
            marker.participant,
            "finalizing",
            marker.source_names,
        )
        _write_handoff_marker(workspace, marker)
        marker, registry = _prepare_legacy_handoff_locked(
            workspace,
            marker,
            job_id=job_id,
            participant=participant,
            access_mode=access_mode,
        )
        legacy_memory_repository = any(
            os.path.normcase(name) == os.path.normcase(".git")
            for name in marker.source_names
        )
        for name in marker.source_names:
            source = workspace / name
            destination = _legacy_handoff_destination(
                workspace,
                name,
                legacy_memory_repository=legacy_memory_repository,
            )
            if _entry_exists(source):
                _merge_move(workspace, source, destination, [])
            elif not _entry_exists(destination):
                raise BotMigrationError(
                    f"staged legacy workspace source is missing on both sides: {source}"
                )

        registry.ensure_default()
        global_store = GitStore.for_bot_memory(workspace)
        default_store = GitStore.for_bot_memory(workspace / "default", local=True)
        if global_store.init():
            logger.info("Initialized global Bot memory store at {}", agents_dir / "memory")
        global_store.auto_commit("migration: import legacy global memory")
        default_store.init()
        default_store.auto_commit("migration: initialize default Bot memory")

        migrated_at = _utc_now()
        state.update(
            {
                "layout_version": _LAYOUT_VERSION,
                "migrated_at": migrated_at,
                "updated_at": migrated_at,
                "migration_summary": {
                    "legacy_memory_repository": legacy_memory_repository,
                    "moved": list(marker.source_names),
                    "legacy_handoff_job_id": job_id,
                },
            }
        )
        atomic_write_text(
            agents_dir / "state.json",
            json.dumps(state, ensure_ascii=False, indent=2) + "\n",
        )
        return registry


def _merged_default_persona(workspace: Path) -> str:
    soul = _read_persona_source(workspace, "SOUL.md")
    agents = _read_persona_source(workspace, "AGENTS.md")
    soul_custom = soul is not None and not _is_known_soul_default(soul)
    agents_custom = agents is not None and not _is_known_agents_default(agents)
    default = load_default_persona()

    if soul_custom and agents_custom:
        assert soul is not None and agents is not None
        return f"{soul}\n\n## Legacy AGENTS.md Content\n\n{agents}"
    if soul_custom:
        assert soul is not None
        return soul
    if agents_custom:
        assert agents is not None
        return f"{default.rstrip()}\n\n## Legacy AGENTS.md Content\n\n{agents}"
    return default


def _read_persona_source(workspace: Path, name: str) -> str | None:
    backup = workspace / ".agents" / "migration-backup" / "persona" / name
    _check_workspace_path(workspace, backup)
    source = _read_optional_text(workspace / name)
    archived = _read_optional_text(backup)
    if source is not None and archived is not None and source != archived:
        raise BotMigrationConflictError(f"legacy persona differs from its backup: {backup}")
    return source if source is not None else archived


def _is_known_soul_default(content: str) -> bool:
    return any(
        content.strip() == template.strip()
        for template in (
            load_legacy_template("SOUL.md"),
            load_legacy_template("legacy/SOUL.md"),
        )
    )


def _is_known_agents_default(content: str) -> bool:
    return any(
        content.strip() == template.strip()
        for template in (
            load_legacy_template("AGENTS.md"),
            load_default_persona(),
        )
    )


def _read_optional_text(path: Path) -> str | None:
    if not _entry_exists(path):
        return None
    _assert_regular_unlinked(path)
    try:
        return path.read_text(encoding="utf-8")
    except (OSError, UnicodeError) as exc:
        raise BotMigrationError(f"could not read legacy persona file: {path}") from exc


def _backup_persona_sources(workspace: Path, backup_dir: Path, moved: list[str]) -> None:
    for name in ("SOUL.md", "AGENTS.md"):
        source = workspace / name
        if _entry_exists(source):
            _merge_move(workspace, source, backup_dir / name, moved)


def _backup_legacy_memory_repository(
    workspace: Path,
    agents_dir: Path,
    moved: list[str],
) -> None:
    backup_dir = agents_dir / "migration-backup"
    git_backup = backup_dir / "legacy-memory.git"
    _check_workspace_path(workspace, git_backup)
    if _entry_exists(git_backup):
        raise BotMigrationConflictError(f"Git backup already exists: {git_backup}")
    gitignore = workspace / ".gitignore"
    if _entry_exists(gitignore):
        _merge_move(workspace, gitignore, backup_dir / "legacy-memory.gitignore", moved)
    _merge_move(workspace, workspace / ".git", git_backup, moved)


def _is_legacy_memory_repository(workspace: Path) -> bool:
    git_dir = workspace / ".git"
    if not git_dir.is_dir() or _is_link_like(git_dir):
        return False
    try:
        from dulwich.repo import Repo

        gitignore = workspace / ".gitignore"
        if not _entry_exists(gitignore):
            gitignore = workspace / ".agents" / "migration-backup" / "legacy-memory.gitignore"
        _check_workspace_path(workspace, gitignore)
        _assert_regular_unlinked(gitignore)
        _assert_no_links_in_tree(git_dir)
        with Repo(str(workspace)) as repo:
            return _is_managed_legacy_history(repo, gitignore.read_bytes())
    except Exception:
        return False


def _is_managed_legacy_history(repo: Repo, gitignore: bytes) -> bool:
    from dulwich import porcelain
    from dulwich.object_store import iter_tree_contents

    head = cast("Ref", b"HEAD")
    head_ref = repo.refs.get_symrefs().get(head)
    if head_ref is None or not head_ref.startswith(b"refs/heads/"):
        return False
    if set(repo.get_refs()) != {head, head_ref}:
        return False
    config = repo.get_config()
    if any(
        section != (b"core",) or any(key not in _LEGACY_CORE_KEYS for key, _ in config.items(section))
        for section in config.sections()
    ) or any(porcelain.get_tree_changes(repo).values()):
        return False

    for index, entry in enumerate(repo.get_walker(include=[repo.head()])):
        commit = entry.commit
        if commit.author != _LEGACY_AUTHOR or commit.committer != _LEGACY_AUTHOR:
            return False
        if len(commit.parents) > 1:
            return False
        paths: set[str] = set()
        for item in iter_tree_contents(repo.object_store, commit.tree):
            path = item.path.decode("utf-8")
            if not stat.S_ISREG(item.mode) or not (
                path in _LEGACY_TREE_PATHS or path.startswith(_LEGACY_TREE_PREFIXES)
            ):
                return False
            paths.add(path)
            if index == 0 and path == ".gitignore":
                blob = cast("Blob", repo[item.sha])
                if blob.data.splitlines() != gitignore.splitlines():
                    return False
        if index == 0 and ".gitignore" not in paths:
            return False
        if not commit.parents:
            return (
                commit.message.strip() == b"init: nanobot memory store"
                and "memory/MEMORY.md" in paths
                and {b"/*", b"!SOUL.md", b"!USER.md", b"!memory/MEMORY.md"}
                <= set(gitignore.splitlines())
            )
    return False


def _check_workspace_path(workspace: Path, path: Path) -> None:
    if not path.is_relative_to(workspace):
        raise BotMigrationConflictError(f"migration path is not inside the workspace: {path}")
    relative = path.relative_to(workspace)
    if not relative.parts or ".." in relative.parts:
        raise BotMigrationConflictError(f"migration path is not inside the workspace: {path}")
    current = workspace
    for part in relative.parts:
        current /= part
        if _is_link_like(current):
            raise BotMigrationConflictError(f"migration refuses linked path: {current}")
    if not path.resolve(strict=False).is_relative_to(workspace):
        raise BotMigrationConflictError(f"migration path escapes the workspace: {path}")


def _merge_move(workspace: Path, source: Path, destination: Path, moved: list[str]) -> None:
    _check_workspace_path(workspace, source)
    _check_workspace_path(workspace, destination)
    if not _entry_exists(destination):
        _assert_no_links_in_tree(source)
        _ensure_parent_directory(destination.parent)
        os.replace(source, destination)
        moved.append(source.name)
        return

    destination_metadata = destination.lstat()
    source_metadata = source.lstat()
    if stat.S_ISDIR(source_metadata.st_mode) and stat.S_ISDIR(destination_metadata.st_mode):
        for child in sorted(source.iterdir(), key=lambda path: path.name):
            _merge_move(workspace, child, destination / child.name, moved)
        source.rmdir()
        return
    if stat.S_ISREG(source_metadata.st_mode) and stat.S_ISREG(destination_metadata.st_mode):
        if _files_equal(source, destination):
            source.unlink()
            return
        if _gitignore_prefix_matches(source, destination):
            source.unlink()
            return
        raise BotMigrationConflictError(
            f"migration would overwrite different content: {destination}"
        )
    raise BotMigrationConflictError(
        f"migration found incompatible paths at source={source} destination={destination}"
    )


def _backup_hash_key(path: Path) -> str:
    return os.path.normcase(str(Path(path).absolute()))


def _file_sha256(path: Path) -> str:
    with path.open("rb") as handle:
        return hashlib.file_digest(handle, "sha256").hexdigest()


def _replace_file_from_source(source: Path, destination: Path) -> None:
    descriptor, temp_name = tempfile.mkstemp(prefix=".migration-", suffix=".tmp", dir=destination.parent)
    os.close(descriptor)
    temp = Path(temp_name)
    try:
        shutil.copy2(source, temp)
        with temp.open("rb+") as handle:
            os.fsync(handle.fileno())
        replace_atomic(temp, destination)
    finally:
        temp.unlink(missing_ok=True)


def _refresh_proven_staged_copy(
    source: Path,
    destination: Path,
    backup_hashes: Mapping[str, str] | None,
) -> bool:
    if backup_hashes is None:
        return False
    expected = backup_hashes.get(_backup_hash_key(source))
    if expected is None or _file_sha256(destination) != expected:
        return False
    _replace_file_from_source(source, destination)
    return True


def _copy_merge(
    workspace: Path,
    source: Path,
    destination: Path,
    backup_hashes: Mapping[str, str] | None = None,
) -> None:
    """Copy legacy bytes into a staging target without overwriting existing data."""
    _check_workspace_path(workspace, source)
    _check_workspace_path(workspace, destination)
    if not _entry_exists(destination):
        _assert_no_links_in_tree(source)
        _ensure_parent_directory(destination.parent)
        source_metadata = source.lstat()
        if stat.S_ISDIR(source_metadata.st_mode):
            shutil.copytree(source, destination, copy_function=shutil.copy2)
            return
        if stat.S_ISREG(source_metadata.st_mode):
            shutil.copy2(source, destination)
            return
        raise BotMigrationConflictError(
            f"migration found an unsupported source path: {source}"
        )

    destination_metadata = destination.lstat()
    source_metadata = source.lstat()
    if stat.S_ISDIR(source_metadata.st_mode) and stat.S_ISDIR(destination_metadata.st_mode):
        for child in sorted(source.iterdir(), key=lambda path: path.name):
            _copy_merge(workspace, child, destination / child.name, backup_hashes)
        return
    if stat.S_ISREG(source_metadata.st_mode) and stat.S_ISREG(destination_metadata.st_mode):
        if _files_equal(source, destination):
            return
        if _refresh_proven_staged_copy(source, destination, backup_hashes):
            return
        if _gitignore_prefix_matches(source, destination):
            return
        raise BotMigrationConflictError(
            f"migration would overwrite different staged content: {destination}"
        )
    raise BotMigrationConflictError(
        f"migration found incompatible paths at source={source} destination={destination}"
    )


def _prepare_legacy_handoff_locked(
    workspace: Path,
    marker: _HandoffMarker,
    *,
    job_id: str,
    participant: str,
    access_mode: AccessMode,
    legacy_handoff_backup_hashes: LegacyHandoffBackupHashes | None = None,
) -> tuple[_HandoffMarker, BotRegistry]:
    """Create a complete Bot layout from copies while every legacy source stays in place."""
    markers_dir = workspace / ".agents"
    default_dir = workspace / "default"
    memory_root = markers_dir / "memory"
    legacy_memory_repository = any(
        os.path.normcase(name) == os.path.normcase(".git")
        for name in marker.source_names
    )
    has_git_metadata = legacy_memory_repository or _entry_exists(workspace / ".git")
    current_sources = _legacy_handoff_source_names(
        workspace,
        legacy_memory_repository=legacy_memory_repository,
        has_git_metadata=has_git_metadata,
    )
    names = {os.path.normcase(name): name for name in marker.source_names}
    for name in current_sources:
        names[os.path.normcase(name)] = name
    source_names = tuple(sorted(names.values(), key=lambda name: (os.path.normcase(name), name)))
    backup_hashes: Mapping[str, str] | None = None
    if marker.job_id != job_id:
        trusted = (
            legacy_handoff_backup_hashes(marker.job_id)
            if legacy_handoff_backup_hashes is not None
            else None
        )
        if trusted is None:
            raise BotMigrationConflictError(
                "legacy workspace staging has no verified restoration of the prior service"
            )
        backup_hashes = {
            _backup_hash_key(Path(path)): digest
            for path, digest in trusted.items()
        }

    if marker.status == "prepared":
        for name in source_names:
            if not _entry_exists(workspace / name):
                raise BotMigrationError(f"legacy handoff source disappeared before activation: {name}")

    global_store = GitStore.for_bot_memory(workspace)
    default_store = GitStore.for_bot_memory(default_dir, local=True)
    for worktree, store in ((memory_root, global_store), (default_dir, default_store)):
        _check_workspace_path(workspace, worktree)
        if _entry_exists(worktree / ".git") and not store.is_initialized():
            raise BotMigrationConflictError(
                f"Refusing to migrate into unmanaged Bot memory repository: {worktree / '.git'}"
            )
    _ensure_directory(memory_root)

    for name in source_names:
        source = workspace / name
        destination = _legacy_handoff_destination(
            workspace,
            name,
            legacy_memory_repository=legacy_memory_repository,
        )
        if not _entry_exists(source):
            if marker.status == "finalizing" and _entry_exists(destination):
                continue
            raise BotMigrationError(
                f"staged legacy workspace source is missing on both sides: {source}"
            )
        _copy_merge(workspace, source, destination, backup_hashes)

    _write_or_require_match(default_dir / "AGENTS.md", _merged_default_persona(workspace))
    registry = BotRegistry(workspace, default_access_mode=access_mode)
    registry.ensure_default()
    if global_store.init():
        logger.info("Initialized global Bot memory store at {}", memory_root)
    global_store.auto_commit("migration: stage legacy global memory")
    default_store.init()
    default_store.auto_commit("migration: stage default Bot memory")

    if _read_handoff_marker(workspace) != marker:
        raise BotMigrationConflictError("legacy workspace staging changed during preparation")
    staged = _HandoffMarker(job_id, participant, marker.status, source_names)
    _write_handoff_marker(workspace, staged)
    return staged, registry


def _write_or_require_match(path: Path, content: str) -> None:
    if _entry_exists(path):
        _assert_regular_unlinked(path)
        try:
            existing = path.read_text(encoding="utf-8")
        except (OSError, UnicodeError) as exc:
            raise BotMigrationError(f"could not read existing Bot persona: {path}") from exc
        if existing != content:
            raise BotMigrationConflictError(
                f"migration would overwrite a different Bot persona: {path}"
            )
        return
    _ensure_parent_directory(path.parent)
    atomic_write_text(path, content)


def _assert_no_links_in_tree(path: Path) -> None:
    if _is_link_like(path):
        raise BotMigrationConflictError(f"migration refuses linked path: {path}")
    if not path.is_dir():
        return
    for child in path.iterdir():
        _assert_no_links_in_tree(child)


def _assert_regular_unlinked(path: Path) -> None:
    if _is_link_like(path):
        raise BotMigrationConflictError(f"migration refuses linked path: {path}")
    if not path.is_file():
        raise BotMigrationConflictError(f"migration expected a regular file: {path}")


def _ensure_parent_directory(path: Path) -> None:
    if _entry_exists(path):
        if _is_link_like(path) or not path.is_dir():
            raise BotMigrationConflictError(
                f"migration parent path is not a safe directory: {path}"
            )
        return
    _ensure_parent_directory(path.parent)
    path.mkdir(exist_ok=False)


def _ensure_directory(path: Path) -> None:
    if _entry_exists(path):
        if _is_link_like(path):
            raise BotMigrationError(f"migration state path must not be a link: {path}")
        if not path.is_dir():
            raise BotMigrationError(f"migration state path is not a directory: {path}")
        return
    _ensure_parent_directory(path.parent)
    path.mkdir(exist_ok=False)


def _read_state(path: Path) -> dict[str, object]:
    if not _entry_exists(path):
        return {}
    _assert_regular_unlinked(path)
    if path.stat().st_size > _STATE_MAX_BYTES:
        raise BotMigrationError(f"workspace state file is too large: {path}")
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, json.JSONDecodeError) as exc:
        raise BotMigrationError(f"workspace state file could not be loaded: {path}") from exc
    if not isinstance(raw, dict):
        raise BotMigrationError("workspace state root must be an object")
    return cast(dict[str, object], raw)


def _files_equal(left: Path, right: Path) -> bool:
    if left.stat().st_size != right.stat().st_size:
        return False
    with left.open("rb") as left_handle, right.open("rb") as right_handle:
        while True:
            left_chunk = left_handle.read(1024 * 1024)
            right_chunk = right_handle.read(1024 * 1024)
            if left_chunk != right_chunk:
                return False
            if not left_chunk:
                return True


def _gitignore_prefix_matches(source: Path, destination: Path) -> bool:
    """Accept GitStore's additive ignore entries without discarding later user lines."""
    if os.path.normcase(source.name) != os.path.normcase(".gitignore"):
        return False
    try:
        source_lines = source.read_text(encoding="utf-8").splitlines()
        destination_lines = destination.read_text(encoding="utf-8").splitlines()
    except (OSError, UnicodeError) as exc:
        raise BotMigrationError(f"could not compare staged ignore files: {source}") from exc
    return destination_lines[:len(source_lines)] == source_lines


def _entry_exists(path: Path) -> bool:
    return os.path.lexists(path)


def _is_link_like(path: Path) -> bool:
    try:
        metadata = path.lstat()
    except FileNotFoundError:
        return False
    except OSError:
        return True
    if stat.S_ISLNK(metadata.st_mode):
        return True
    attributes = getattr(metadata, "st_file_attributes", 0)
    return bool(attributes & getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0x400))


def _utc_now() -> str:
    return datetime.now(UTC).isoformat(timespec="microseconds").replace("+00:00", "Z")
