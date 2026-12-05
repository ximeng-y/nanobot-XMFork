from __future__ import annotations

import hashlib
import json
import os
import secrets
import shutil
import stat
import uuid
from collections.abc import Collection, Mapping
from dataclasses import replace
from datetime import UTC, datetime
from pathlib import Path
from typing import cast

from filelock import FileLock

from nanobot.bots._templates import load_default_persona
from nanobot.bots.avatar import (
    Avatar,
    PreparedAvatar,
    avatar_placeholder,
    is_static_avatar_svg,
    prepare_avatar,
)
from nanobot.bots.models import (
    AccessMode,
    BotMemorySettings,
    BotProfile,
    bot_memory_settings_from_mapping,
    bot_profile_from_mapping,
    default_memory_settings,
    normalize_channel_name,
    validate_access_mode,
    validate_bot_id,
    validate_display_name,
    validate_model_preset,
)
from nanobot.utils.atomic_file import atomic_write_text, read_atomic_bytes, replace_atomic

_SCHEMA_VERSION = 1
_REGISTRY_LOCK_TIMEOUT_SECONDS = 30
_REGISTRY_MAX_BYTES = 4 * 1024 * 1024
_AVATAR_MAX_BYTES = 2 * 1024 * 1024
_AVATAR_FILES = ("avatar.svg", "avatar.png", "avatar.jpg")


class BotRegistryError(RuntimeError):
    """Raised when the Bot registry cannot safely complete an operation."""


class BotNotFoundError(BotRegistryError):
    pass


class BotConflictError(BotRegistryError):
    pass


class BotProtectedError(BotRegistryError):
    pass


class BotRegistry:
    """Atomic, path-safe persistence for Bot profiles under one workspace root."""

    def __init__(
        self,
        root: Path,
        *,
        default_access_mode: AccessMode = "restricted",
    ) -> None:
        self.root = Path(root).expanduser().resolve(strict=False)
        self.default_access_mode: AccessMode = validate_access_mode(default_access_mode)
        self._agents_dir = self.root / ".agents"
        self.registry_path = self._agents_dir / "bots.json"
        self._lock = FileLock(
            str(self._agents_dir / "bots.lock"),
            timeout=_REGISTRY_LOCK_TIMEOUT_SECONDS,
        )

    def get(self, bot_id: str, *, include_deleted: bool = False) -> BotProfile | None:
        """Return one immutable profile snapshot, or None when it is unavailable."""
        validate_bot_id(bot_id)
        for profile in self._load():
            if profile.id != bot_id:
                continue
            if profile.deleted_at is not None and not include_deleted:
                return None
            return profile
        return None

    def list(self, *, include_deleted: bool = False) -> list[BotProfile]:
        """Return all immutable profile snapshots in stable registry order."""
        profiles = self._load()
        if not include_deleted:
            profiles = [profile for profile in profiles if profile.deleted_at is None]
        return sorted(profiles, key=lambda profile: 0 if profile.kind == "default" else 1)

    def bot_dir(self, bot_id: str) -> Path:
        """Return the verified workspace directory path for *bot_id*."""
        validate_bot_id(bot_id)
        path = self.root / bot_id
        self._assert_direct_child(path)
        if _entry_exists(path):
            if _is_link_like(path):
                raise BotRegistryError(f"Bot workspace must not be a link or junction: {path}")
            if not path.is_dir():
                raise BotRegistryError(f"Bot workspace is not a directory: {path}")
        return path

    def ensure_default(self) -> BotProfile:
        """Create or repair the fixed default Bot without changing its display identity."""
        self._ensure_agents_dir()
        with self._lock:
            profiles = self._load_unlocked()
            existing = _find_profile(profiles, "default")
            if existing is not None:
                if existing.kind != "default" or existing.deleted_at is not None:
                    raise BotRegistryError("the default Bot registry entry is invalid")
                repaired = self._ensure_profile_assets(existing)
                if repaired != existing:
                    index = profiles.index(existing)
                    profiles[index] = repaired
                    self._save_unlocked(profiles)
                return repaired

            now = _utc_now()
            prepared = prepare_avatar()
            profile = BotProfile(
                id="default",
                name="Nanobot",
                kind="default",
                channel_origin=None,
                avatar=prepared.avatar,
                default_model_preset=None,
                access_mode=self.default_access_mode,
                memory=default_memory_settings("default"),
                created_at=now,
                updated_at=now,
                deleted_at=None,
            )
            profile = self._materialize_profile(profile, prepared, default_persona())
            profiles.append(profile)
            self._save_unlocked(profiles)
            return profile

    def ensure_channel(
        self,
        channel_name: str,
        *,
        name: str | None = None,
        default_model_preset: str | None = None,
        access_mode: AccessMode | None = None,
        memory: BotMemorySettings | Mapping[str, object] | None = None,
    ) -> BotProfile:
        """Ensure one enabled channel has its stable automatic Bot."""
        normalized_channel = normalize_channel_name(channel_name)
        bot_id = f"channel_{normalized_channel}"
        self.ensure_default()
        self._ensure_agents_dir()
        with self._lock:
            profiles = self._load_unlocked()
            existing = _find_profile(profiles, bot_id)
            if existing is not None:
                if existing.kind != "channel" or existing.channel_origin != normalized_channel:
                    raise BotConflictError(f"channel Bot registry entry conflicts with {bot_id}")
                candidate = (
                    existing
                    if existing.deleted_at is None
                    else replace(existing, deleted_at=None, updated_at=_utc_now())
                )
                repaired = self._ensure_profile_assets(candidate)
                if repaired != existing:
                    profiles[profiles.index(existing)] = repaired
                    self._save_unlocked(profiles)
                return repaired

            now = _utc_now()
            prepared = prepare_avatar()
            profile = BotProfile(
                id=bot_id,
                name=validate_display_name(name or normalized_channel),
                kind="channel",
                channel_origin=normalized_channel,
                avatar=prepared.avatar,
                default_model_preset=validate_model_preset(default_model_preset),
                access_mode=validate_access_mode(access_mode or self.default_access_mode),
                memory=(
                    default_memory_settings("channel")
                    if memory is None
                    else bot_memory_settings_from_mapping(memory)
                ),
                created_at=now,
                updated_at=now,
                deleted_at=None,
            )
            profile = self._materialize_profile(profile, prepared, default_persona())
            profiles.append(profile)
            self._save_unlocked(profiles)
            return profile

    def create(
        self,
        name: str,
        *,
        agents_md: str | None = None,
        avatar: PreparedAvatar | Mapping[str, object] | None = None,
        default_model_preset: str | None = None,
        access_mode: AccessMode | None = None,
        memory: BotMemorySettings | Mapping[str, object] | None = None,
    ) -> BotProfile:
        """Create one custom Bot and return its frozen snapshot."""
        clean_name = validate_display_name(name)
        if agents_md is not None and not isinstance(cast(object, agents_md), str):
            raise ValueError("agents_md must be text")
        prepared = _prepare_avatar_input(avatar)
        persona = _persona_text(agents_md)
        self._ensure_agents_dir()
        with self._lock:
            profiles = self._load_unlocked()
            bot_id = self._new_custom_id(profiles)
            now = _utc_now()
            profile = BotProfile(
                id=bot_id,
                name=clean_name,
                kind="custom",
                channel_origin=None,
                avatar=prepared.avatar,
                default_model_preset=validate_model_preset(default_model_preset),
                access_mode=validate_access_mode(access_mode or self.default_access_mode),
                memory=(
                    default_memory_settings("custom")
                    if memory is None
                    else bot_memory_settings_from_mapping(memory)
                ),
                created_at=now,
                updated_at=now,
                deleted_at=None,
            )
            profile = self._materialize_profile(profile, prepared, persona)
            profiles.append(profile)
            self._save_unlocked(profiles)
            return profile

    def update(
        self,
        bot_id: str,
        *,
        name: str | None = None,
        agents_md: str | None = None,
        avatar: PreparedAvatar | Mapping[str, object] | None = None,
        default_model_preset: str | None | object = ...,
        access_mode: AccessMode | None = None,
        memory: BotMemorySettings | Mapping[str, object] | None = None,
    ) -> BotProfile:
        """Update mutable Bot fields without changing its ID or workspace path."""
        validate_bot_id(bot_id)
        if agents_md is not None and not isinstance(cast(object, agents_md), str):
            raise ValueError("agents_md must be text")
        prepared = _prepare_avatar_input(avatar) if avatar is not None else None
        self._ensure_agents_dir()
        with self._lock:
            profiles = self._load_unlocked()
            existing = _require_profile(profiles, bot_id)
            if existing.deleted_at is not None:
                raise BotConflictError(f"deleted Bot cannot be updated: {bot_id}")

            updated = replace(
                existing,
                name=existing.name if name is None else validate_display_name(name),
                default_model_preset=(
                    existing.default_model_preset
                    if default_model_preset is ...
                    else validate_model_preset(default_model_preset)
                ),
                access_mode=(
                    existing.access_mode
                    if access_mode is None
                    else validate_access_mode(access_mode)
                ),
                memory=(
                    existing.memory
                    if memory is None
                    else bot_memory_settings_from_mapping(memory)
                ),
                updated_at=_utc_now(),
            )
            bot_path = self.bot_dir(bot_id)
            self._ensure_safe_directory(bot_path)
            if agents_md is not None:
                self._write_persona(bot_path, agents_md)
            if prepared is not None:
                updated = replace(updated, avatar=prepared.avatar)
            profiles[profiles.index(existing)] = updated
            if prepared is None:
                self._save_unlocked(profiles)
            else:
                self._save_avatar_update(bot_path, existing, prepared, profiles)
            return updated

    def duplicate(self, source_bot_id: str, *, name: str | None = None) -> BotProfile:
        """Copy settings and persona, but never local memory or avatar assets."""
        source = self.get(source_bot_id)
        if source is None:
            raise BotNotFoundError(f"Bot not found: {source_bot_id}")
        persona = self.read_persona(source_bot_id)
        duplicate_name = validate_display_name(name or _duplicate_name(source.name))
        return self.create(
            duplicate_name,
            agents_md=persona,
            default_model_preset=source.default_model_preset,
            access_mode=source.access_mode,
            memory=source.memory,
        )

    def delete(
        self,
        bot_id: str,
        *,
        delete_workspace_dir: bool = False,
        active_channels: Collection[str] = (),
    ) -> BotProfile:
        """Soft-delete a Bot and optionally remove its validated workspace tree."""
        validate_bot_id(bot_id)
        normalized_active_channels = {
            normalize_channel_name(channel_name) for channel_name in active_channels
        }
        self._ensure_agents_dir()
        with self._lock:
            profiles = self._load_unlocked()
            existing = _require_profile(profiles, bot_id)
            if existing.kind == "default":
                raise BotProtectedError("the default Bot cannot be deleted")
            if (
                existing.kind == "channel"
                and existing.channel_origin in normalized_active_channels
            ):
                raise BotProtectedError(
                    f"Bot is still bound to enabled channel: {existing.channel_origin}"
                )
            if existing.deleted_at is None:
                deleted = replace(existing, deleted_at=_utc_now(), updated_at=_utc_now())
                profiles[profiles.index(existing)] = deleted
                self._save_unlocked(profiles)
            else:
                deleted = existing

        if delete_workspace_dir:
            self._delete_workspace_tree(bot_id)
        return deleted

    def read_avatar(self, bot_id: str) -> PreparedAvatar:
        """Read one validated avatar, falling back to the fixed placeholder."""
        validate_bot_id(bot_id)
        profile = self.get(bot_id, include_deleted=True)
        if profile is None or profile.deleted_at is not None:
            return avatar_placeholder()
        bot_path = self.bot_dir(bot_id)
        avatar_dir = bot_path / ".agents"
        if not _safe_existing_directory(avatar_dir):
            return avatar_placeholder()
        path = avatar_dir / profile.avatar.file
        if not _entry_exists(path) or _is_link_like(path) or not path.is_file():
            return avatar_placeholder()
        try:
            content = read_atomic_bytes(path, max_bytes=_AVATAR_MAX_BYTES + 1)
        except OSError:
            return avatar_placeholder()
        if len(content) > _AVATAR_MAX_BYTES:
            return avatar_placeholder()
        if _short_version(content) != profile.avatar.version:
            return avatar_placeholder()
        content_type = _avatar_content_type(profile.avatar)
        if content_type is None or not _matches_avatar_type(content, profile.avatar):
            return avatar_placeholder()
        return PreparedAvatar(
            avatar=profile.avatar,
            content=content,
            content_type=content_type,
        )

    def read_persona(self, bot_id: str) -> str:
        """Return one Bot's persona, rejecting unknown Bots and linked paths."""
        profile = self.get(bot_id)
        if profile is None:
            raise BotNotFoundError(f"Bot not found: {bot_id}")
        path = self.bot_dir(bot_id) / "AGENTS.md"
        if not _entry_exists(path):
            return default_persona()
        if _is_link_like(path) or not path.is_file():
            raise BotRegistryError(f"Bot persona path is unsafe: {path}")
        try:
            return path.read_text(encoding="utf-8")
        except (OSError, UnicodeError) as exc:
            raise BotRegistryError(f"Bot persona could not be read: {path}") from exc

    def _load(self) -> list[BotProfile]:
        if not _entry_exists(self.registry_path):
            return []
        return self._load_unlocked()

    def _load_unlocked(self) -> list[BotProfile]:
        path = self.registry_path
        if _is_link_like(path):
            raise BotRegistryError(f"Bot registry must not be a link: {path}")
        if not path.exists():
            return []
        if not path.is_file():
            raise BotRegistryError(f"Bot registry is not a file: {path}")
        try:
            content = read_atomic_bytes(path, max_bytes=_REGISTRY_MAX_BYTES + 1)
            if len(content) > _REGISTRY_MAX_BYTES:
                raise BotRegistryError(f"Bot registry is too large: {path}")
            raw = json.loads(content.decode("utf-8"))
        except BotRegistryError:
            raise
        except (OSError, UnicodeError, json.JSONDecodeError) as exc:
            raise BotRegistryError(f"Bot registry could not be loaded: {path}") from exc
        if not isinstance(raw, dict):
            raise BotRegistryError("Bot registry root must be an object")
        payload = cast(dict[str, object], raw)
        if payload.get("schema_version") != _SCHEMA_VERSION:
            raise BotRegistryError("unsupported Bot registry schema_version")
        raw_bots = payload.get("bots")
        if not isinstance(raw_bots, list):
            raise BotRegistryError("Bot registry bots must be an array")
        raw_bots = cast(list[object], raw_bots)
        profiles: list[BotProfile] = []
        seen: set[str] = set()
        for raw_profile in raw_bots:
            try:
                profile = bot_profile_from_mapping(raw_profile)
            except (TypeError, ValueError) as exc:
                raise BotRegistryError("Bot registry contains an invalid entry") from exc
            if profile.id in seen:
                raise BotRegistryError(f"Bot registry contains a duplicate id: {profile.id}")
            if profile.kind == "default" and profile.deleted_at is not None:
                raise BotRegistryError("the default Bot cannot be deleted")
            seen.add(profile.id)
            profiles.append(profile)
        return profiles

    def _save_unlocked(self, profiles: list[BotProfile]) -> None:
        self._ensure_agents_dir()
        payload = {
            "schema_version": _SCHEMA_VERSION,
            "updated_at": _utc_now(),
            "bots": [profile.to_dict() for profile in profiles],
        }
        atomic_write_text(
            self.registry_path,
            json.dumps(payload, ensure_ascii=False, indent=2) + "\n",
        )

    def _new_custom_id(self, profiles: list[BotProfile]) -> str:
        existing_ids = {profile.id for profile in profiles}
        for _ in range(64):
            candidate = f"bot_{secrets.token_hex(4)}"
            if candidate in existing_ids:
                continue
            path = self.root / candidate
            if not _entry_exists(path):
                return candidate
        raise BotRegistryError("could not allocate a unique custom Bot id")

    def _materialize_profile(
        self,
        profile: BotProfile,
        prepared: PreparedAvatar,
        persona: str,
    ) -> BotProfile:
        bot_path = self.bot_dir(profile.id)
        self._ensure_safe_directory(bot_path)
        persona_path = bot_path / "AGENTS.md"
        if _entry_exists(persona_path):
            if _is_link_like(persona_path) or not persona_path.is_file():
                raise BotRegistryError(f"Bot persona path is unsafe: {persona_path}")
        else:
            self._write_persona(bot_path, persona)
        avatar = self._adopt_or_write_avatar(bot_path, prepared)
        self._ensure_safe_directory(bot_path / ".agents" / "memory")
        return replace(profile, avatar=avatar)

    def _adopt_or_write_avatar(
        self,
        bot_path: Path,
        prepared: PreparedAvatar,
    ) -> Avatar:
        avatar_dir = bot_path / ".agents"
        self._ensure_safe_directory(avatar_dir)
        existing = [
            avatar_dir / filename
            for filename in _AVATAR_FILES
            if _entry_exists(avatar_dir / filename)
        ]
        if not existing:
            self._write_avatar(bot_path, prepared)
            return prepared.avatar
        if len(existing) != 1:
            raise BotConflictError(
                f"multiple avatar files already exist for Bot workspace: {bot_path}"
            )
        path = existing[0]
        if _is_link_like(path) or not path.is_file():
            raise BotRegistryError(f"Bot avatar path is unsafe: {path}")
        content = read_atomic_bytes(path, max_bytes=_AVATAR_MAX_BYTES + 1)
        version = _short_version(content)
        avatar = Avatar(
            type="svg" if path.name == "avatar.svg" else "image",
            file=path.name,
            seed=(
                prepared.avatar.seed
                if path.name == "avatar.svg" and content == prepared.content
                else None
            ),
            version=version,
        )
        if len(content) > _AVATAR_MAX_BYTES or not _matches_avatar_type(content, avatar):
            if avatar.type == "svg":
                return avatar_placeholder().avatar
            raise BotConflictError(f"existing Bot avatar content is invalid: {path}")
        return avatar

    def _ensure_profile_assets(self, profile: BotProfile) -> BotProfile:
        bot_path = self.bot_dir(profile.id)
        self._ensure_safe_directory(bot_path)
        self._ensure_safe_directory(bot_path / ".agents")
        self._ensure_safe_directory(bot_path / ".agents" / "memory")
        persona_path = bot_path / "AGENTS.md"
        if not _entry_exists(persona_path):
            self._write_persona(bot_path, default_persona())
        elif _is_link_like(persona_path) or not persona_path.is_file():
            raise BotRegistryError(f"Bot persona path is unsafe: {persona_path}")

        avatar_path = bot_path / ".agents" / profile.avatar.file
        if _entry_exists(avatar_path):
            if _is_link_like(avatar_path) or not avatar_path.is_file():
                raise BotRegistryError(f"Bot avatar path is unsafe: {avatar_path}")
            return profile

        if profile.avatar.type == "svg" and profile.avatar.seed is not None:
            prepared = prepare_avatar({"type": "svg", "seed": profile.avatar.seed})
        else:
            prepared = prepare_avatar()
        avatar = self._adopt_or_write_avatar(bot_path, prepared)
        return replace(profile, avatar=avatar, updated_at=_utc_now())

    def _write_persona(self, bot_path: Path, content: str) -> None:
        if not isinstance(cast(object, content), str):
            raise ValueError("agents_md must be text")
        persona_path = bot_path / "AGENTS.md"
        if _entry_exists(persona_path) and _is_link_like(persona_path):
            raise BotRegistryError(f"Bot persona path is unsafe: {persona_path}")
        atomic_write_text(persona_path, content)

    def _write_avatar(self, bot_path: Path, prepared: PreparedAvatar) -> None:
        avatar_dir = bot_path / ".agents"
        self._ensure_safe_directory(avatar_dir)
        target = _safe_avatar_target(avatar_dir, prepared.avatar.file)
        _atomic_write_bytes(target, prepared.content)

    def _save_avatar_update(
        self,
        bot_path: Path,
        existing: BotProfile,
        prepared: PreparedAvatar,
        profiles: list[BotProfile],
    ) -> None:
        avatar_dir = bot_path / ".agents"
        self._ensure_safe_directory(avatar_dir)
        self._finish_avatar_cleanup(avatar_dir, existing.avatar.file)
        target = _safe_avatar_target(avatar_dir, prepared.avatar.file)
        previous = (
            read_atomic_bytes(target, max_bytes=_AVATAR_MAX_BYTES + 1)
            if _entry_exists(target)
            else None
        )
        if previous is not None and len(previous) > _AVATAR_MAX_BYTES:
            raise BotConflictError(f"Existing avatar is too large to replace safely: {target}")

        cleanup_path: Path | None = None
        if existing.avatar.file != prepared.avatar.file:
            old_path = avatar_dir / existing.avatar.file
            if _entry_exists(old_path) and not _is_link_like(old_path) and old_path.is_file():
                content = read_atomic_bytes(old_path, max_bytes=_AVATAR_MAX_BYTES + 1)
                if len(content) <= _AVATAR_MAX_BYTES and (
                    _short_version(content) == existing.avatar.version
                    and _matches_avatar_type(content, existing.avatar)
                ):
                    cleanup_path = _avatar_cleanup_path(avatar_dir, existing.avatar.file)
                    _atomic_write_bytes(cleanup_path, content)

        try:
            _atomic_write_bytes(target, prepared.content)
            self._save_unlocked(profiles)
        except Exception:
            # 原子替换已发布、但后续同步报错时，以实际可读的注册表为准。
            try:
                published = _find_profile(self._load_unlocked(), existing.id)
            except BotRegistryError:
                published = None
            if published != _find_profile(profiles, existing.id):
                if previous is None:
                    target.unlink()
                else:
                    _atomic_write_bytes(target, previous)
                if cleanup_path is not None:
                    _discard_avatar_cleanup(cleanup_path)
            raise

        if cleanup_path is not None:
            self._finish_avatar_cleanup(avatar_dir, prepared.avatar.file)

    def _finish_avatar_cleanup(self, avatar_dir: Path, current_file: str) -> None:
        """Retry cleanup only for old avatars staged from verified managed content."""
        for filename in _AVATAR_FILES:
            cleanup_path = _avatar_cleanup_path(avatar_dir, filename)
            if not _entry_exists(cleanup_path):
                continue
            if _is_link_like(cleanup_path) or not cleanup_path.is_file():
                continue
            try:
                staged = read_atomic_bytes(cleanup_path, max_bytes=_AVATAR_MAX_BYTES + 1)
            except OSError:
                continue
            if len(staged) > _AVATAR_MAX_BYTES or not _matches_avatar_type(
                staged,
                Avatar(
                    type="svg" if filename == "avatar.svg" else "image",
                    file=filename,
                    seed=None,
                    version=_short_version(staged),
                ),
            ):
                _discard_avatar_cleanup(cleanup_path)
                continue

            old_path = avatar_dir / filename
            if not _entry_exists(old_path):
                _discard_avatar_cleanup(cleanup_path)
                continue
            if _is_link_like(old_path) or not old_path.is_file():
                _discard_avatar_cleanup(cleanup_path)
                continue
            try:
                current = read_atomic_bytes(old_path, max_bytes=_AVATAR_MAX_BYTES + 1)
            except OSError:
                continue
            if current != staged:
                _discard_avatar_cleanup(cleanup_path)
                continue
            if filename == current_file:
                _discard_avatar_cleanup(cleanup_path)
                continue
            try:
                old_path.unlink()
            except OSError:
                continue
            _discard_avatar_cleanup(cleanup_path)

    def _ensure_agents_dir(self) -> None:
        self._ensure_safe_directory(self.root)
        self._ensure_safe_directory(self._agents_dir)
        lock_path = Path(self._lock.lock_file)
        if _is_link_like(lock_path):
            raise BotRegistryError(f"Bot registry lock must not be a link: {lock_path}")

    def _ensure_safe_directory(self, path: Path) -> None:
        if _entry_exists(path):
            if _is_link_like(path):
                raise BotRegistryError(f"directory must not be a link or junction: {path}")
            if not path.is_dir():
                raise BotRegistryError(f"path is not a directory: {path}")
            return
        path.mkdir(parents=True, exist_ok=False)

    def _assert_direct_child(self, path: Path) -> None:
        try:
            resolved_parent = path.parent.resolve(strict=False)
        except OSError as exc:
            raise BotRegistryError(f"Bot workspace path could not be resolved: {path}") from exc
        if resolved_parent != self.root or path.name in {"", ".", ".."}:
            raise BotRegistryError(f"Bot workspace escapes its configured root: {path}")

    def _delete_workspace_tree(self, bot_id: str) -> None:
        path = self.bot_dir(bot_id)
        if not _entry_exists(path):
            return
        if _is_link_like(path):
            raise BotRegistryError(f"refusing to delete a linked Bot workspace: {path}")
        self._assert_direct_child(path)
        shutil.rmtree(path)


def _find_profile(profiles: list[BotProfile], bot_id: str) -> BotProfile | None:
    return next((profile for profile in profiles if profile.id == bot_id), None)


def _require_profile(profiles: list[BotProfile], bot_id: str) -> BotProfile:
    profile = _find_profile(profiles, bot_id)
    if profile is None:
        raise BotNotFoundError(f"Bot not found: {bot_id}")
    return profile


def default_persona() -> str:
    """Load the bundled personality used by new Bots."""
    try:
        return load_default_persona()
    except Exception as exc:
        raise BotRegistryError("bundled Bot persona template could not be loaded") from exc


def _persona_text(value: str | None) -> str:
    return default_persona() if value is None else value


def _prepare_avatar_input(
    value: PreparedAvatar | Mapping[str, object] | None,
) -> PreparedAvatar:
    if isinstance(value, PreparedAvatar):
        if (
            len(value.content) > _AVATAR_MAX_BYTES
            or _short_version(value.content) != value.avatar.version
            or not _matches_avatar_type(value.content, value.avatar)
        ):
            raise ValueError("prepared avatar content is invalid")
        return value
    return prepare_avatar(value)


def _safe_avatar_target(directory: Path, filename: str) -> Path:
    if filename not in _AVATAR_FILES:
        raise BotRegistryError("prepared avatar uses an unsupported file name")
    path = directory / filename
    if _entry_exists(path) and (_is_link_like(path) or not path.is_file()):
        raise BotRegistryError(f"Bot avatar path is unsafe: {path}")
    return path


def _avatar_cleanup_path(directory: Path, filename: str) -> Path:
    return directory / f".{filename}.cleanup"


def _discard_avatar_cleanup(path: Path) -> None:
    try:
        path.unlink(missing_ok=True)
    except OSError:
        pass


def _duplicate_name(source_name: str) -> str:
    suffix = " 副本"
    return f"{source_name[: 64 - len(suffix)]}{suffix}"


def _utc_now() -> str:
    return datetime.now(UTC).isoformat(timespec="microseconds").replace("+00:00", "Z")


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


def _safe_existing_directory(path: Path) -> bool:
    if not _entry_exists(path):
        return False
    return not _is_link_like(path) and path.is_dir()


def _atomic_write_bytes(path: Path, content: bytes) -> None:
    tmp = path.with_name(f".{path.name}.{uuid.uuid4().hex}.tmp")
    try:
        with open(tmp, "xb") as handle:
            handle.write(content)
            handle.flush()
            os.fsync(handle.fileno())
        replace_atomic(tmp, path)
    finally:
        tmp.unlink(missing_ok=True)


def _short_version(content: bytes) -> str:
    return hashlib.sha256(content).hexdigest()[:12]


def _avatar_content_type(avatar: Avatar) -> str | None:
    if avatar.file == "avatar.svg":
        return "image/svg+xml"
    if avatar.file == "avatar.png":
        return "image/png"
    if avatar.file == "avatar.jpg":
        return "image/jpeg"
    return None


def _matches_avatar_type(content: bytes, avatar: Avatar) -> bool:
    if avatar.file == "avatar.svg":
        return is_static_avatar_svg(content)
    if avatar.file == "avatar.png":
        return content.startswith(b"\x89PNG\r\n\x1a\n")
    if avatar.file == "avatar.jpg":
        return content.startswith(b"\xff\xd8\xff")
    return False
