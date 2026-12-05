from __future__ import annotations

import json
import os
import stat
from datetime import UTC, datetime
from pathlib import Path
from typing import TYPE_CHECKING, cast

from filelock import FileLock
from loguru import logger

from nanobot.bots._templates import load_default_persona, load_legacy_template
from nanobot.bots.models import AccessMode, validate_access_mode
from nanobot.bots.registry import BotRegistry
from nanobot.utils.atomic_file import atomic_write_text
from nanobot.utils.gitstore import GitStore

if TYPE_CHECKING:
    from dulwich.objects import Commit, ObjectID

_LAYOUT_VERSION = 2
_MIGRATION_LOCK_TIMEOUT_SECONDS = 30
_STATE_MAX_BYTES = 1024 * 1024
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


class BotMigrationError(RuntimeError):
    """Raised when a legacy workspace cannot be migrated without data loss."""


class BotMigrationConflictError(BotMigrationError):
    pass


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
        memory_root = agents_dir / "memory"
        _ensure_directory(memory_root)

        legacy_memory = workspace / "memory"
        if _entry_exists(legacy_memory):
            _merge_move(legacy_memory, memory_root, moved)

        legacy_user = workspace / "USER.md"
        if _entry_exists(legacy_user):
            _merge_move(legacy_user, memory_root / "USER.md", moved)

        default_dir = workspace / "default"
        _ensure_directory(default_dir)
        persona = _merged_default_persona(workspace)
        _write_or_require_match(default_dir / "AGENTS.md", persona)
        _backup_persona_sources(workspace, agents_dir / "migration-backup" / "persona", moved)

        for name in ("HEARTBEAT.md", "prompts"):
            source = workspace / name
            if _entry_exists(source):
                _merge_move(source, default_dir / name, moved)

        if legacy_memory_repo:
            _backup_legacy_memory_repository(workspace, agents_dir, moved)

        has_git_metadata = _entry_exists(workspace / ".git")
        for entry in sorted(workspace.iterdir(), key=lambda path: path.name):
            if entry.name in _PRESERVED_ROOT_NAMES or entry.name in _HANDLED_ROOT_NAMES:
                continue
            if has_git_metadata and entry.name in {".git", ".gitignore"}:
                continue
            _merge_move(entry, default_dir / entry.name, moved)

        registry = BotRegistry(workspace, default_access_mode=access_mode)
        registry.ensure_default()

        global_store = GitStore.for_bot_memory(workspace)
        if global_store.init():
            logger.info("Initialized global Bot memory store at {}", memory_root)
        global_store.auto_commit("migration: import legacy global memory")

        default_store = GitStore.for_bot_memory(default_dir, local=True)
        default_store.init()
        default_store.auto_commit("migration: initialize default Bot memory")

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


def _merged_default_persona(workspace: Path) -> str:
    soul = _read_optional_text(workspace / "SOUL.md")
    agents = _read_optional_text(workspace / "AGENTS.md")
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
            _merge_move(source, backup_dir / name, moved)


def _backup_legacy_memory_repository(
    workspace: Path,
    agents_dir: Path,
    moved: list[str],
) -> None:
    backup_dir = agents_dir / "migration-backup"
    _merge_move(workspace / ".git", backup_dir / "legacy-memory.git", moved)
    gitignore = workspace / ".gitignore"
    if _entry_exists(gitignore):
        _merge_move(gitignore, backup_dir / "legacy-memory.gitignore", moved)


def _is_legacy_memory_repository(workspace: Path) -> bool:
    git_dir = workspace / ".git"
    gitignore = workspace / ".gitignore"
    if not _entry_exists(git_dir):
        return False
    if _is_link_like(git_dir) or not git_dir.is_dir():
        logger.warning(
            "Workspace Git metadata at {} is not a regular directory; leaving it untouched",
            git_dir,
        )
        return False
    if not _entry_exists(gitignore) or _is_link_like(gitignore) or not gitignore.is_file():
        logger.warning(
            "Workspace Git repository at {} is not the known nanobot memory store; leaving it untouched",
            git_dir,
        )
        return False
    try:
        gitignore_lines = set(gitignore.read_text(encoding="utf-8").splitlines())
        if "/*" not in gitignore_lines or not (
            {"!SOUL.md", "!USER.md", "!memory/"} & gitignore_lines
        ):
            return False

        from dulwich.object_store import iter_tree_contents
        from dulwich.repo import Repo

        with Repo(str(workspace)) as repo:
            head = repo.head()
            commit_obj = repo[head]
            if commit_obj.type_name != b"commit":
                return False
            commit = cast("Commit", commit_obj)
            if b"nanobot@dream" not in commit.author:
                return False
            tree_id = cast("ObjectID", commit.tree)
            tree_paths = [
                entry.path.decode("utf-8")
                for entry in iter_tree_contents(
                    repo.object_store,
                    tree_id,
                )
                if stat.S_ISREG(entry.mode)
            ]
    except Exception:
        logger.warning(
            "Could not identify Workspace Git metadata at {}; leaving it untouched",
            git_dir,
        )
        return False

    if not tree_paths:
        return False
    allowed = all(
        path in _LEGACY_TREE_PATHS or path.startswith(_LEGACY_TREE_PREFIXES)
        for path in tree_paths
    )
    has_memory_content = any(
        path in {"SOUL.md", "USER.md", "memory/MEMORY.md"} for path in tree_paths
    )
    return allowed and has_memory_content


def _merge_move(source: Path, destination: Path, moved: list[str]) -> None:
    _assert_no_links_in_tree(source)
    if not _entry_exists(destination):
        _ensure_parent_directory(destination.parent)
        os.replace(source, destination)
        moved.append(source.name)
        return

    destination_metadata = destination.lstat()
    source_metadata = source.lstat()
    if stat.S_ISDIR(source_metadata.st_mode) and stat.S_ISDIR(destination_metadata.st_mode):
        for child in sorted(source.iterdir(), key=lambda path: path.name):
            _merge_move(child, destination / child.name, moved)
        source.rmdir()
        return
    if stat.S_ISREG(source_metadata.st_mode) and stat.S_ISREG(destination_metadata.st_mode):
        if _files_equal(source, destination):
            source.unlink()
            return
        raise BotMigrationConflictError(
            f"migration would overwrite different content: {destination}"
        )
    raise BotMigrationConflictError(
        f"migration found incompatible paths at source={source} destination={destination}"
    )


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
