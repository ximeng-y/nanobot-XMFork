"""Read-only memory browsing and imported-source management for WebUI."""

from __future__ import annotations

import os
import re
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from nanobot.agent.memory_imports import MemoryImportError, MemoryImportStore, is_path_link

_GLOBAL_RESIDENT_PATHS = (
    "SOUL.md",
    "USER.md",
    "memory/MEMORY.md",
)
_BOT_RESIDENT_PATHS = (
    "AGENTS.md",
    "USER.md",
    "memory/MEMORY.md",
)
_BOT_SCOPE_RE = re.compile(r"^bot:([A-Za-z0-9][A-Za-z0-9_-]{0,63})$")


class MemoryAPIError(ValueError):
    """A WebUI memory request failure with an HTTP-compatible status."""

    def __init__(self, status: int, message: str):
        super().__init__(message)
        self.status = status
        self.message = message


@dataclass(frozen=True, slots=True)
class _MemorySurface:
    scope: str
    workspace: Path
    resident_paths: tuple[str, ...]
    imports: MemoryImportStore


class WebUIMemoryService:
    """Serve only the agent's documented memory surface."""

    def __init__(
        self,
        workspace: Path,
        *,
        bot_workspace: Callable[[str], Path | None] | None = None,
    ):
        self.workspace = Path(workspace).expanduser().resolve()
        self._bot_workspace = bot_workspace
        self._surfaces: dict[str, _MemorySurface] = {}
        self._global = self._surface_for_workspace(
            "global",
            self.workspace,
            _GLOBAL_RESIDENT_PATHS,
        )
        self._surfaces["global"] = self._global

    @property
    def max_import_bytes(self) -> int:
        return self._global.imports.MAX_IMPORT_BYTES

    @property
    def imports(self) -> MemoryImportStore:
        """Keep the existing global import manager available to callers."""
        return self._global.imports

    @staticmethod
    def _surface_for_workspace(
        scope: str,
        workspace: Path,
        resident_paths: tuple[str, ...],
    ) -> _MemorySurface:
        root = Path(workspace).expanduser().resolve()
        return _MemorySurface(
            scope=scope,
            workspace=root,
            resident_paths=resident_paths,
            imports=MemoryImportStore(root),
        )

    @staticmethod
    def _scope_name(scope: object) -> str:
        if scope is None:
            return "global"
        if not isinstance(scope, str):
            raise MemoryAPIError(400, "Invalid memory scope")
        if scope == "global":
            return scope
        if _BOT_SCOPE_RE.fullmatch(scope) is None:
            raise MemoryAPIError(400, "Invalid memory scope")
        return scope

    def _surface(self, scope: object) -> _MemorySurface:
        name = self._scope_name(scope)
        surface = self._surfaces.get(name)
        if surface is not None:
            return surface
        bot_id = name.removeprefix("bot:")
        if self._bot_workspace is None:
            raise MemoryAPIError(404, "Bot not found")
        try:
            workspace = self._bot_workspace(bot_id)
        except Exception as exc:
            raise MemoryAPIError(404, "Bot not found") from exc
        if workspace is None:
            raise MemoryAPIError(404, "Bot not found")
        # Bot workspaces are resolved from the live registry on every request so
        # a soft-deleted Bot cannot keep serving cached memory.
        return self._surface_for_workspace(name, workspace, _BOT_RESIDENT_PATHS)

    @staticmethod
    def _parts(path: object) -> list[str] | None:
        if not isinstance(path, str) or not path or len(path) > 1024:
            return None
        if (
            path.startswith("/")
            or "\\" in path
            or ":" in path
            or "\x00" in path
            or any(ord(char) < 32 for char in path)
        ):
            return None
        parts = path.split("/")
        if any(
            not part
            or part in {".", ".."}
            or part.endswith((" ", "."))
            for part in parts
        ):
            return None
        return parts

    def _path_has_links(self, root: Path, parts: Sequence[str]) -> bool:
        current = root
        for part in parts:
            current = current / part
            if is_path_link(current):
                return True
        return False

    def _document_path(self, surface: _MemorySurface, path: object) -> Path:
        parts = self._parts(path)
        if parts is None:
            raise MemoryAPIError(400, "Invalid memory document path")
        normalized = "/".join(parts)
        if normalized in surface.resident_paths:
            root = surface.workspace
            relative = parts
        elif (
            len(parts) >= 3
            and parts[0] == "memory"
            and parts[1] == "wiki"
            and parts[-1].lower().endswith(".md")
        ):
            root = surface.workspace / "memory" / "wiki"
            relative = parts[2:]
            if self._path_has_links(surface.workspace, parts[:2]):
                raise MemoryAPIError(404, "Memory document not found")
        else:
            raise MemoryAPIError(404, "Memory document not found")

        if is_path_link(root) or self._path_has_links(root, relative):
            raise MemoryAPIError(404, "Memory document not found")
        candidate = root.joinpath(*relative)
        try:
            resolved_root = root.resolve(strict=True)
            resolved = candidate.resolve(strict=True)
            resolved.relative_to(resolved_root)
        except (OSError, ValueError) as exc:
            raise MemoryAPIError(404, "Memory document not found") from exc
        if not resolved.is_file():
            raise MemoryAPIError(404, "Memory document not found")
        return resolved

    def _documents(self, surface: _MemorySurface) -> list[dict[str, str]]:
        paths: list[str] = []
        for relative in surface.resident_paths:
            parts = relative.split("/")
            if self._path_has_links(surface.workspace, parts):
                continue
            path = surface.workspace.joinpath(*parts)
            if path.is_file():
                paths.append(relative)

        wiki_root = surface.workspace / "memory" / "wiki"
        if (
            wiki_root.is_dir()
            and not self._path_has_links(surface.workspace, ["memory", "wiki"])
        ):
            for directory, dirnames, filenames in os.walk(wiki_root, followlinks=False):
                base = Path(directory)
                dirnames[:] = [
                    name
                    for name in dirnames
                    if not is_path_link(base / name)
                    and not name.endswith((" ", "."))
                    and ":" not in name
                ]
                for filename in filenames:
                    if not filename.lower().endswith(".md"):
                        continue
                    path = base / filename
                    if is_path_link(path) or not path.is_file():
                        continue
                    relative = path.relative_to(surface.workspace).as_posix()
                    if self._parts(relative) is not None:
                        paths.append(relative)
        return [{"path": path} for path in sorted(set(paths))]

    def payload(self, scope: object = "global") -> dict[str, Any]:
        try:
            surface = self._surface(scope)
            documents = self._documents(surface)
            imports = surface.imports.list_entries()
        except OSError as exc:
            raise MemoryAPIError(500, "Memory files could not be read") from exc
        return {
            "documents": documents,
            "imports": imports,
            "max_import_bytes": self.max_import_bytes,
        }

    def read_document(self, path: object, scope: object = "global") -> dict[str, str]:
        surface = self._surface(scope)
        document = self._document_path(surface, path)
        try:
            content = document.read_bytes().decode("utf-8-sig")
        except (OSError, UnicodeDecodeError) as exc:
            raise MemoryAPIError(404, "Memory document not found") from exc
        return {"path": "/".join(self._parts(path) or ()), "content": content}

    def read_import(self, import_id: object, scope: object = "global") -> dict[str, Any]:
        surface = self._surface(scope)
        try:
            entry, content = surface.imports.read_import(import_id)
        except MemoryImportError as exc:
            raise MemoryAPIError(exc.status, exc.message) from exc
        return {"entry": entry, "content": content}

    def import_file(
        self,
        name: object,
        content_base64: object,
        scope: object = "global",
    ) -> dict[str, Any]:
        surface = self._surface(scope)
        try:
            return surface.imports.import_bytes(name, content_base64)
        except MemoryImportError as exc:
            raise MemoryAPIError(exc.status, exc.message) from exc

    def delete_archived(self, ids: object, scope: object = "global") -> dict[str, list[str]]:
        surface = self._surface(scope)
        try:
            return surface.imports.delete_archived(ids)
        except MemoryImportError as exc:
            raise MemoryAPIError(exc.status, exc.message) from exc
