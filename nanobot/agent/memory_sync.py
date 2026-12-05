from __future__ import annotations

import asyncio
import os
import shutil
import stat
from pathlib import Path
from typing import TYPE_CHECKING, Any, Literal
from uuid import uuid4

from loguru import logger

from nanobot.agent.context import background_system_prompt
from nanobot.agent.memory import MemoryStore
from nanobot.agent.memory_imports import is_path_link
from nanobot.utils.prompt_templates import render_template

if TYPE_CHECKING:
    from nanobot.agent.loop import AgentLoop


_SYNC_ITEMS = ("MEMORY.md", "USER.md", "wiki")
_DEFAULT_TEMPLATES = {
    "MEMORY.md": "memory/MEMORY.md",
    "USER.md": "USER.md",
}


def has_bot_memory(source: MemoryStore) -> bool:
    """Return whether a Bot memory store has custom durable content."""
    if getattr(source, "layout", None) != "bot":
        return False

    try:
        _validate_store_paths(source, expected_layout="bot")
        for name, template_name in _DEFAULT_TEMPLATES.items():
            path = source.memory_dir / name
            if not os.path.lexists(path):
                continue
            _assert_regular_file(path)
            content = path.read_text(encoding="utf-8")
            if _has_custom_text(content, template_name):
                return True

        wiki_dir = source.memory_dir / "wiki"
        if not os.path.lexists(wiki_dir):
            return False
        _assert_directory(wiki_dir)
        return any(
            path.read_bytes().strip()
            for path in _iter_safe_tree_files(wiki_dir)
        )
    except (OSError, UnicodeError, ValueError):
        return False


async def sync_memory_to_global(
    loop: AgentLoop,
    *,
    source: MemoryStore,
    destination: MemoryStore,
    bot_name: str,
    mode: Literal["merge", "overwrite"],
) -> dict[str, Any]:
    """Synchronize one Bot's MEMORY.md, USER.md, and wiki into global memory."""
    if mode not in {"merge", "overwrite"}:
        return _error_result(f"Unsupported memory sync mode: {mode}")

    safe_bot_name = " ".join(bot_name.split())
    if not safe_bot_name:
        return _error_result("Bot name is required for memory synchronization.")

    try:
        _validate_store_pair(source, destination)
        if not has_bot_memory(source):
            return {
                "status": "empty",
                "summary": f"Bot {safe_bot_name} has no custom memory to synchronize.",
            }
        if not destination.git.is_initialized():
            raise RuntimeError("Global memory Git store is not initialized.")
    except Exception as exc:
        return _error_result(str(exc))

    async with destination.dream_lock:
        try:
            if mode == "overwrite":
                return await _sync_overwrite(
                    source,
                    destination,
                    bot_name=safe_bot_name,
                )
            return await _sync_merge(
                loop,
                source,
                destination,
                bot_name=safe_bot_name,
            )
        except Exception as exc:
            logger.exception("Memory synchronization from Bot {} failed", safe_bot_name)
            return _error_result(str(exc))


async def _sync_overwrite(
    source: MemoryStore,
    destination: MemoryStore,
    *,
    bot_name: str,
) -> dict[str, Any]:
    staging_dir = _new_temp_dir(destination.memory_dir, "staging")
    backup_dir = _new_temp_dir(destination.memory_dir, "backup")
    displaced_dir = _new_temp_dir(destination.memory_dir, "displaced")
    restore_dir = _new_temp_dir(destination.memory_dir, "restore")
    touched_items: set[str] = set()
    preserve_temp = False
    try:
        _copy_selected_items(source.memory_dir, staging_dir)

        # Commit any pre-existing global memory edits so the overwrite has a
        # recoverable snapshot before the selected paths are replaced.
        destination.git.auto_commit(
            f"sync: backup global memory before overwrite from bot {bot_name}"
        )
        _replace_selected_items(
            destination.memory_dir,
            staging_dir,
            backup_dir,
            touched_items,
        )
        commit_sha = destination.git.auto_commit(
            f"sync: overwrite global memory from bot {bot_name}"
        )
        return {
            "status": "completed",
            "summary": (
                f"Overwrote global MEMORY.md, USER.md, and wiki/ with memory "
                f"from Bot {bot_name}."
            ),
            **({"commit_sha": commit_sha} if commit_sha else {}),
        }
    except (Exception, asyncio.CancelledError):
        if touched_items:
            try:
                _restore_selected_items(
                    destination.memory_dir,
                    backup_dir,
                    displaced_dir,
                    restore_dir,
                    names=touched_items,
                )
            except Exception:
                preserve_temp = True
                raise
        raise
    finally:
        _cleanup_temp_dir(staging_dir, destination.memory_dir)
        if not preserve_temp:
            _cleanup_temp_dir(backup_dir, destination.memory_dir)
            _cleanup_temp_dir(displaced_dir, destination.memory_dir)
            _cleanup_temp_dir(restore_dir, destination.memory_dir)


async def _sync_merge(
    loop: AgentLoop,
    source: MemoryStore,
    destination: MemoryStore,
    *,
    bot_name: str,
) -> dict[str, Any]:
    backup_dir = _new_temp_dir(destination.memory_dir, "backup")
    displaced_dir = _new_temp_dir(destination.memory_dir, "displaced")
    restore_dir = _new_temp_dir(destination.memory_dir, "restore")
    restore_needed = False
    preserve_temp = False
    try:
        _copy_selected_items(destination.memory_dir, backup_dir)
        tools = _build_sync_tools(source, destination)
        prompt = render_template(
            "agent/memory_sync.md",
            strip=True,
            bot_name=bot_name,
            source_root=str(source.memory_dir),
            destination_root=str(destination.memory_dir),
            source_inventory=_inventory(source.memory_dir),
            destination_inventory=_inventory(destination.memory_dir),
        )

        async def silent(*_args: Any, **_kwargs: Any) -> None:
            pass

        restore_needed = True
        with background_system_prompt(prompt):
            response = await loop.process_direct(
                prompt,
                session_key=MemoryStore.dream_session_key(),
                ephemeral=True,
                tools=tools,
                on_progress=silent,
                runtime=loop.dream_runtime(),
            )
        if not MemoryStore.dream_run_completed(response):
            reason = MemoryStore.dream_incompletion_reason(response)
            raise RuntimeError(f"Memory merge did not complete: {reason}")

        commit_sha = destination.git.auto_commit(
            f"sync: merge memory from bot {bot_name}"
        )
        summary = _response_summary(response, bot_name=bot_name)
        return {
            "status": "completed",
            "summary": summary,
            **({"commit_sha": commit_sha} if commit_sha else {}),
        }
    except (Exception, asyncio.CancelledError):
        if restore_needed:
            try:
                _restore_selected_items(
                    destination.memory_dir,
                    backup_dir,
                    displaced_dir,
                    restore_dir,
                )
            except Exception:
                preserve_temp = True
                raise
        raise
    finally:
        if not preserve_temp:
            _cleanup_temp_dir(backup_dir, destination.memory_dir)
            _cleanup_temp_dir(displaced_dir, destination.memory_dir)
            _cleanup_temp_dir(restore_dir, destination.memory_dir)


def _build_sync_tools(source: MemoryStore, destination: MemoryStore) -> Any:
    from nanobot.agent.tools.apply_patch import ApplyPatchTool
    from nanobot.agent.tools.file_state import FileStates
    from nanobot.agent.tools.filesystem import EditFileTool, ReadFileTool, WriteFileTool
    from nanobot.agent.tools.registry import ToolRegistry

    tools = ToolRegistry()
    file_states = FileStates()
    writable_files = [destination.memory_file, destination.user_file]

    tools.register(ReadFileTool(  # pyright: ignore[reportAbstractUsage]
        workspace=destination.memory_dir,
        allowed_dir=destination.memory_dir,
        extra_read_allowed_dirs=[source.memory_dir],
        file_states=file_states,
    ))
    for tool_type in (EditFileTool, WriteFileTool, ApplyPatchTool):
        tools.register(tool_type(  # pyright: ignore[reportAbstractUsage]
            workspace=destination.memory_dir,
            allowed_dir=destination.wiki_dir,
            extra_write_allowed_files=writable_files,
            file_states=file_states,
        ))
    return tools


def _validate_store_pair(source: MemoryStore, destination: MemoryStore) -> None:
    _validate_store_paths(source, expected_layout="bot")
    _validate_store_paths(destination, expected_layout="global")
    if _same_path(source.workspace, destination.workspace):
        raise ValueError("Source and destination memory roots must be different.")
    if _same_path(source.memory_dir, destination.memory_dir):
        raise ValueError("Source and destination memory directories must be different.")
    if _paths_overlap(source.memory_dir, destination.memory_dir):
        raise ValueError("Source and destination memory directories must not overlap.")


def _validate_store_paths(store: MemoryStore, *, expected_layout: str) -> None:
    if getattr(store, "layout", None) != expected_layout:
        raise ValueError(
            f"Expected a {expected_layout} memory store, got "
            f"{getattr(store, 'layout', None)!r}."
        )

    memory_dir = Path(os.path.abspath(store.memory_dir))
    _assert_no_link_chain(memory_dir)
    expected_paths = {
        "memory_file": memory_dir / "MEMORY.md",
        "user_file": memory_dir / "USER.md",
        "wiki_dir": memory_dir / "wiki",
    }
    for attribute, expected in expected_paths.items():
        actual = Path(os.path.abspath(getattr(store, attribute)))
        if not _same_path(actual, expected):
            raise ValueError(f"Memory store has an unsafe {attribute} path.")
        if not _is_within(memory_dir, actual):
            raise ValueError(f"Memory store {attribute} escapes its memory directory.")
        _assert_selected_path(actual, is_directory=attribute == "wiki_dir")


def _assert_selected_path(path: Path, *, is_directory: bool) -> None:
    if not os.path.lexists(path):
        return
    if is_path_link(path):
        raise ValueError(f"Memory sync refuses to follow link: {path}")
    if is_directory:
        _assert_directory(path)
        _assert_safe_tree(path)
    else:
        _assert_regular_file(path)


def _assert_safe_tree(root: Path) -> None:
    if is_path_link(root):
        raise ValueError(f"Memory sync refuses to follow link: {root}")
    _assert_directory(root)
    with os.scandir(root) as entries:
        for entry in entries:
            path = Path(entry.path)
            if entry.is_symlink() or is_path_link(path):
                raise ValueError(f"Memory sync refuses to follow link: {path}")
            if entry.is_dir(follow_symlinks=False):
                _assert_safe_tree(path)
            elif entry.is_file(follow_symlinks=False):
                _assert_regular_file(path)
            else:
                raise ValueError(f"Memory sync found an unsupported filesystem entry: {path}")


def _iter_safe_tree_files(root: Path) -> list[Path]:
    _assert_safe_tree(root)
    files: list[Path] = []
    with os.scandir(root) as entries:
        for entry in entries:
            path = Path(entry.path)
            if entry.is_dir(follow_symlinks=False):
                files.extend(_iter_safe_tree_files(path))
            else:
                files.append(path)
    return sorted(files, key=lambda path: path.relative_to(root.parent).as_posix())


def _assert_no_link_chain(path: Path) -> None:
    absolute = Path(os.path.abspath(path))
    current = Path(absolute.anchor)
    for part in absolute.parts[1:]:
        current /= part
        if not os.path.lexists(current):
            return
        if is_path_link(current):
            raise ValueError(f"Memory sync refuses to follow link: {current}")


def _assert_regular_file(path: Path) -> None:
    info = path.lstat()
    if not stat.S_ISREG(info.st_mode):
        raise ValueError(f"Memory sync expected a regular file: {path}")


def _assert_directory(path: Path) -> None:
    info = path.lstat()
    if not stat.S_ISDIR(info.st_mode):
        raise ValueError(f"Memory sync expected a directory: {path}")


def _is_within(root: Path, path: Path) -> bool:
    try:
        return os.path.commonpath([
            os.path.normcase(os.path.abspath(root)),
            os.path.normcase(os.path.abspath(path)),
        ]) == os.path.normcase(os.path.abspath(root))
    except ValueError:
        return False


def _paths_overlap(first: Path, second: Path) -> bool:
    return _is_within(first, second) or _is_within(second, first)


def _same_path(first: Path, second: Path) -> bool:
    return os.path.normcase(os.path.abspath(first)) == os.path.normcase(
        os.path.abspath(second)
    )


def _has_custom_text(content: str, template_name: str) -> bool:
    normalized = _normalize_text(content)
    if not normalized:
        return False
    return normalized != _normalize_text(render_template(template_name, strip=True))


def _normalize_text(content: str) -> str:
    return content.replace("\r\n", "\n").strip()


def _new_temp_dir(memory_dir: Path, kind: str) -> Path:
    path = memory_dir / f".memory-sync-{kind}-{uuid4().hex}"
    path.mkdir()
    return path


def _copy_selected_items(source_root: Path, target_root: Path) -> None:
    for name in _SYNC_ITEMS:
        source = source_root / name
        if not os.path.lexists(source):
            continue
        target = target_root / name
        if name == "wiki":
            _copy_tree(source, target)
        else:
            _assert_regular_file(source)
            shutil.copyfile(source, target)


def _copy_tree(source: Path, target: Path) -> None:
    if is_path_link(source):
        raise ValueError(f"Memory sync refuses to follow link: {source}")
    _assert_directory(source)
    target.mkdir()
    with os.scandir(source) as entries:
        for entry in entries:
            source_path = Path(entry.path)
            target_path = target / entry.name
            if entry.is_symlink() or is_path_link(source_path):
                raise ValueError(f"Memory sync refuses to follow link: {source_path}")
            if entry.is_dir(follow_symlinks=False):
                _copy_tree(source_path, target_path)
            elif entry.is_file(follow_symlinks=False):
                _assert_regular_file(source_path)
                shutil.copyfile(source_path, target_path)
            else:
                raise ValueError(
                    f"Memory sync found an unsupported filesystem entry: {source_path}"
                )


def _replace_selected_items(
    destination_root: Path,
    staging_root: Path,
    backup_root: Path,
    touched_items: set[str],
) -> None:
    for name in _SYNC_ITEMS:
        destination = destination_root / name
        staged = staging_root / name
        backup = backup_root / name
        if os.path.lexists(destination):
            os.replace(destination, backup)
            touched_items.add(name)
        if os.path.lexists(staged):
            os.replace(staged, destination)
            touched_items.add(name)


def _restore_selected_items(
    destination_root: Path,
    backup_root: Path,
    displaced_root: Path,
    restore_root: Path,
    *,
    names: set[str] | None = None,
) -> None:
    failures: list[str] = []
    try:
        _copy_selected_items(backup_root, restore_root)
    except Exception as exc:
        raise RuntimeError(
            "Memory sync rollback could not prepare restoration copies. "
            f"Backup preserved at {backup_root.resolve()}; "
            f"displaced files preserved at {displaced_root.resolve()}: {exc}"
        ) from exc

    for name in _SYNC_ITEMS:
        if names is not None and name not in names:
            continue
        destination = destination_root / name
        displaced = displaced_root / name
        restored = restore_root / name
        try:
            if os.path.lexists(destination):
                os.replace(destination, displaced)
            if os.path.lexists(restored):
                os.replace(restored, destination)
        except Exception as exc:
            failures.append(f"{name}: {exc}")
    if failures:
        raise RuntimeError(
            "Memory sync rollback failed. "
            f"Backup preserved at {backup_root.resolve()}; "
            f"displaced files preserved at {displaced_root.resolve()}; "
            f"restoration staging preserved at {restore_root.resolve()}. "
            + "; ".join(failures)
        )


def _remove_temp_dir(path: Path, memory_dir: Path) -> None:
    if not os.path.lexists(path):
        return
    expected_parent = os.path.normcase(os.path.abspath(path.parent))
    expected_memory_dir = os.path.normcase(os.path.abspath(memory_dir))
    if expected_parent != expected_memory_dir:
        raise RuntimeError(f"Refusing to remove unexpected temporary path: {path}")
    if not path.name.startswith(".memory-sync-"):
        raise RuntimeError(f"Refusing to remove unexpected temporary path: {path}")
    _remove_path(path)


def _cleanup_temp_dir(path: Path, memory_dir: Path) -> None:
    try:
        _remove_temp_dir(path, memory_dir)
    except OSError as exc:
        logger.warning("Could not remove memory sync temporary path {}: {}", path, exc)


def _remove_path(path: Path) -> None:
    if is_path_link(path) or not path.is_dir():
        path.unlink()
        return
    shutil.rmtree(path)


def _inventory(memory_dir: Path) -> str:
    lines: list[str] = []
    for name in _SYNC_ITEMS:
        path = memory_dir / name
        if not os.path.lexists(path):
            continue
        if name != "wiki":
            lines.append(name)
            continue
        for file_path in _iter_safe_tree_files(path):
            lines.append(file_path.relative_to(memory_dir).as_posix())
    return "\n".join(f"- {line}" for line in lines) or "- (none)"


def _response_summary(response: object, *, bot_name: str) -> str:
    content = getattr(response, "content", None)
    if isinstance(content, str) and content.strip():
        return content.strip()[:4000]
    return f"Merged memory from Bot {bot_name} into global memory."


def _error_result(message: str) -> dict[str, Any]:
    return {
        "status": "error",
        "error": message or "Memory synchronization failed.",
    }
