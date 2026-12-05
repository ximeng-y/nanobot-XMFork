from __future__ import annotations

import asyncio
import inspect
import re
from collections.abc import Awaitable, Callable, Collection, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Protocol, cast

from loguru import logger as default_logger

from nanobot.security.workspace_access import WorkspaceScope, build_workspace_scope
from nanobot.session.manager import SessionManager
from nanobot.webui.mutation import MutationResult
from nanobot.webui.session_identity import is_webui_session_key, webui_session_key

_BOT_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]{0,63}$")
_BOT_MUTATION_ACTIONS = frozenset({
    "bots.create",
    "bots.update",
    "bots.duplicate",
    "bots.delete",
    "bots.avatar.update",
    "bots.sync_memory_to_global",
})
_EXTERNAL_KEY_DENYLIST = frozenset({
    "cli",
    "cron",
    "dream",
    "heartbeat",
    "internal",
    "sdk",
    "subagent",
    "system",
    "tui",
    "webui",
})
_RESERVED_BOT_FIELDS = frozenset({
    "persona_summary",
    "has_local_memory",
    "bound_channels",
    "default_model_missing",
})


class BotsAPIError(ValueError):
    """Bot transport failure with a stable HTTP/WebSocket status and kind."""

    def __init__(self, status: int, message: str, *, kind: str | None = None) -> None:
        super().__init__(message)
        self.status = status
        self.message = message
        self.kind = kind


class BotRegistryLike(Protocol):
    """The public surface supplied by ``nanobot.bots.registry.BotRegistry``."""

    def get(self, bot_id: str, *, include_deleted: bool = False) -> Any | None: ...

    def list(self, *, include_deleted: bool = False) -> list[Any]: ...

    def bot_dir(self, bot_id: str) -> Path: ...

    def create(
        self,
        name: str,
        *,
        agents_md: str | None = None,
        avatar: Mapping[str, object] | None = None,
        default_model_preset: str | None = None,
        access_mode: str | None = None,
        memory: Mapping[str, object] | None = None,
    ) -> Any: ...

    def update(
        self,
        bot_id: str,
        *,
        name: str | None = None,
        agents_md: str | None = None,
        avatar: Mapping[str, object] | None = None,
        default_model_preset: str | None | object = ...,
        access_mode: str | None = None,
        memory: Mapping[str, object] | None = None,
    ) -> Any: ...

    def duplicate(self, source_bot_id: str, *, name: str | None = None) -> Any: ...

    def delete(
        self,
        bot_id: str,
        *,
        delete_workspace_dir: bool = False,
        active_channels: Collection[str] = (),
    ) -> Any: ...

    def read_avatar(self, bot_id: str) -> Any: ...

    def read_persona(self, bot_id: str) -> str: ...

    def ensure_channel(
        self,
        channel_name: str,
        *,
        name: str | None = None,
        default_model_preset: str | None = None,
        access_mode: str | None = None,
        memory: Mapping[str, object] | None = None,
    ) -> Any: ...


@dataclass(frozen=True, slots=True)
class BotAvatarPayload:
    content: bytes
    content_type: str
    version: str


@dataclass(frozen=True, slots=True)
class BotSessionAccess:
    bot_id: str
    bot_name: str
    bot_deleted: bool
    bot_locked: bool
    source_channel: str
    read_only: bool
    default_model_preset: str | None = None
    default_model_missing: bool = False
    workspace_scope: WorkspaceScope | None = None


@dataclass(frozen=True, slots=True)
class WebUIChatBotIdentity:
    bot_id: str
    bot_name: str
    access_mode: str
    workspace_scope: WorkspaceScope
    locked: bool
    deleted: bool
    default_model_preset: str | None = None
    default_model_missing: bool = False

    def metadata(self) -> dict[str, str]:
        return {
            "bot_id": self.bot_id,
            "bot_name_snapshot": self.bot_name,
        }

    def public_fields(self) -> dict[str, Any]:
        return {
            "bot_id": self.bot_id,
            "bot_name": self.bot_name,
            "bot_deleted": self.deleted,
            "bot_locked": self.locked,
            "source_channel": "websocket",
            "read_only": self.deleted,
            "workspace_scope": self.workspace_scope.payload(),
            "default_model_preset": self.default_model_preset,
            "default_model_missing": self.default_model_missing,
        }


class BotsGatewayService:
    """Transport-facing Bot operations backed only by public core interfaces."""

    def __init__(
        self,
        registry: BotRegistryLike,
        *,
        session_manager: SessionManager | None = None,
        default_persona: Callable[[], str] | None = None,
        channel_bot_id: Callable[[str], str | None] | None = None,
        channel_bot_changed: Callable[[str, str, str | None], None] | None = None,
        bound_channels: Callable[[str], Collection[str]] | None = None,
        active_channels: Callable[[str], Collection[str]] | None = None,
        has_local_memory: Callable[[str], bool] | None = None,
        model_preset_exists: Callable[[str], bool] | None = None,
        sync_memory: Callable[[str, str], Mapping[str, Any] | Awaitable[Mapping[str, Any]]] | None = None,
        source_channel: Callable[[str], str | None] | None = None,
        logger: Any = default_logger,
    ) -> None:
        self.registry = registry
        self._sessions = session_manager
        self._default_persona = default_persona or _public_default_persona
        self._channel_bot_id = channel_bot_id
        self._channel_bot_changed = channel_bot_changed
        self._bound_channels = bound_channels
        self._active_channels = active_channels
        self._has_local_memory = has_local_memory
        self._model_preset_exists = model_preset_exists
        self._sync_memory = sync_memory
        self._source_channel = source_channel
        self._logger = logger
        self._drafts: dict[str, WebUIChatBotIdentity] = {}

    def list_payload(self) -> dict[str, Any]:
        profiles = self._registry_call(self.registry.list, include_deleted=True)
        active: list[dict[str, Any]] = []
        deleted: list[dict[str, Any]] = []
        for profile in profiles:
            data = self._profile_data(profile)
            if data.get("deleted_at") is not None:
                deleted.append(self._summary(profile, deleted=True))
            else:
                active.append(self._summary(profile))
        return {
            "bots": active,
            "deleted_bots": deleted,
            "default_bot_id": "default",
            "default_agents_md": self._default_persona(),
        }

    def detail_payload(self, bot_id: str) -> dict[str, Any]:
        profile = self._active_profile(bot_id)
        payload = self._summary(profile)
        payload["agents_md"] = self._registry_call(self.registry.read_persona, bot_id)
        return payload

    def avatar_payload(self, bot_id: str) -> BotAvatarPayload:
        _validate_bot_id(bot_id)
        try:
            prepared = self._registry_call(self.registry.read_avatar, bot_id)
        except Exception:
            prepared = self._placeholder_avatar()
        avatar = getattr(prepared, "avatar", None)
        content = getattr(prepared, "content", None)
        content_type = getattr(prepared, "content_type", None)
        version = getattr(avatar, "version", None)
        if (
            not isinstance(content, bytes)
            or not isinstance(content_type, str)
            or not content_type.startswith("image/")
            or not isinstance(version, str)
            or not version
        ):
            raise BotsAPIError(500, "Bot avatar is unavailable")
        return BotAvatarPayload(content=content, content_type=content_type, version=version)

    async def sync_memory_to_global(self, bot_id: str, mode: object) -> dict[str, Any]:
        self._active_profile(bot_id)
        if mode not in {"merge", "overwrite"}:
            raise BotsAPIError(400, "mode must be 'merge' or 'overwrite'")
        if self._sync_memory is None:
            raise BotsAPIError(503, "Bot memory sync is unavailable")
        result = self._sync_memory(bot_id, cast(str, mode))
        if inspect.isawaitable(result):
            result = await result
        if not isinstance(result, Mapping):
            raise BotsAPIError(500, "Bot memory sync returned an invalid result")
        payload = dict(result)
        payload.setdefault("status", "ok")
        return payload

    async def dispatch_mutation(self, action: str, payload: Mapping[str, Any]) -> MutationResult:
        if action not in _BOT_MUTATION_ACTIONS:
            return MutationResult.failure(404, "unknown WebUI mutation action")
        try:
            if action == "bots.sync_memory_to_global":
                result = await self.sync_memory_to_global(
                    _required_bot_id(payload.get("bot_id")),
                    payload.get("mode"),
                )
                return MutationResult.success(result)
            if action == "bots.create":
                profile = await asyncio.to_thread(self._create_bot, payload)
            elif action == "bots.update":
                profile = await asyncio.to_thread(self._update_bot, payload)
            elif action == "bots.duplicate":
                profile = await asyncio.to_thread(self._duplicate_bot, payload)
            elif action == "bots.delete":
                profile = await asyncio.to_thread(self._delete_bot, payload)
            else:
                profile = await asyncio.to_thread(self._update_avatar, payload)
            return MutationResult.success({"bot": self._summary(profile)})
        except BotsAPIError as exc:
            return MutationResult.failure(exc.status, exc.message, kind=exc.kind)
        except Exception as exc:
            failure = self._registry_error(exc)
            if failure.status >= 500:
                self._logger.exception("Bot mutation '{}' failed", action)
            return MutationResult.failure(failure.status, failure.message, kind=failure.kind)

    def bot_workspace(self, bot_id: str) -> Path | None:
        try:
            profile = self.registry.get(bot_id)
        except Exception:
            return None
        if profile is None or getattr(profile, "deleted_at", None) is not None:
            return None
        try:
            return Path(self.registry.bot_dir(bot_id)).expanduser().resolve(strict=False)
        except Exception:
            return None

    def channel_bot_id(self, channel: str, instance_id: str = "default") -> str | None:
        if self._channel_bot_id is None:
            return None
        try:
            value = self._channel_bot_id(channel, instance_id)
        except Exception:
            self._logger.exception("failed to resolve Bot binding for channel '{}'", channel)
            return None
        return value if isinstance(value, str) and value else None

    def resolve_channel_bot(
        self,
        channel: str,
        instance_id: str,
        requested_bot_id: str | None,
        enabled: bool,
    ) -> str | None:
        if requested_bot_id:
            profile = self._active_profile(requested_bot_id)
            return cast(str, self._profile_data(profile)["id"])
        current = self.channel_bot_id(channel, instance_id)
        if current is not None:
            profile = self.registry.get(current)
            if profile is not None and getattr(profile, "deleted_at", None) is None:
                return current
        if not enabled:
            return None
        profile = self._registry_call(self.registry.ensure_channel, channel)
        return cast(str, self._profile_data(profile)["id"])

    def notify_channel_bot_changed(
        self,
        channel: str,
        instance_id: str,
        bot_id: str | None,
    ) -> None:
        if self._channel_bot_changed is None:
            return
        self._channel_bot_changed(channel, instance_id, bot_id)

    def source_channel_for_key(self, session_key: str) -> str | None:
        if self._source_channel is not None:
            try:
                value = self._source_channel(session_key)
            except Exception:
                self._logger.exception("failed to classify session key '{}'", session_key)
                return None
            return value if isinstance(value, str) and value and value != "websocket" else None
        return _known_external_channel(session_key)

    def project_sessions(
        self,
        rows: Sequence[Mapping[str, Any]],
    ) -> dict[str, BotSessionAccess]:
        profiles = {
            profile_id: profile
            for profile in self._registry_call(self.registry.list, include_deleted=True)
            for profile_id in [self._profile_data(profile).get("id")]
            if isinstance(profile_id, str)
        }
        projected: dict[str, BotSessionAccess] = {}
        for row in rows:
            session_key = row.get("key")
            if not isinstance(session_key, str):
                continue
            raw_metadata = row.get("metadata")
            metadata = cast(Mapping[str, Any], raw_metadata) if isinstance(raw_metadata, Mapping) else {}
            access = self._project_session(session_key, metadata, profiles)
            if access is not None:
                projected[session_key] = access
        return projected

    async def project_session(
        self,
        session_key: str,
        metadata: Mapping[str, Any],
    ) -> BotSessionAccess | None:
        profiles = {
            profile_id: profile
            for profile in await asyncio.to_thread(
                self._registry_call, self.registry.list, include_deleted=True,
            )
            for profile_id in [self._profile_data(profile).get("id")]
            if isinstance(profile_id, str)
        }
        return self._project_session(session_key, metadata, profiles)

    def is_external_session_key(self, session_key: str) -> bool:
        return self.source_channel_for_key(session_key) is not None

    async def set_chat_bot(
        self,
        chat_id: str,
        bot_id: object,
        access_mode: object = None,
    ) -> WebUIChatBotIdentity:
        requested_bot_id = _required_bot_id(bot_id)
        key = webui_session_key(chat_id)
        if key in self._drafts:
            profile = self._active_profile(requested_bot_id)
            scope = self._scope_for_profile(profile, access_mode)
            identity = self._identity(profile, scope, locked=False)
            self._drafts[key] = identity
            return identity
        metadata = await self._read_metadata(chat_id)
        if metadata is not None:
            current = self._metadata_bot_id(metadata)
            if current != requested_bot_id:
                raise BotsAPIError(409, "bot_locked", kind="bot_locked")
            profile = self.registry.get(requested_bot_id)
            if profile is None or getattr(profile, "deleted_at", None) is not None:
                raise BotsAPIError(409, "bot_locked", kind="bot_locked")
            effective_access = (
                access_mode
                if access_mode not in (None, "", "default")
                else self._metadata_access_mode(metadata, "restricted")
            )
            scope = self._scope_for_profile(profile, effective_access)
            return self._identity(profile, scope, locked=True)

        profile = self._active_profile(requested_bot_id)
        scope = self._scope_for_profile(profile, access_mode)
        identity = self._identity(profile, scope, locked=False)
        self._drafts[webui_session_key(chat_id)] = identity
        return identity

    async def stage_new_chat(
        self,
        chat_id: str,
        *,
        bot_id: object = "default",
        access_mode: object = None,
    ) -> WebUIChatBotIdentity:
        requested_bot_id = _required_bot_id(bot_id)
        profile = self._active_profile(requested_bot_id)
        scope = self._scope_for_profile(profile, access_mode)
        identity = self._identity(profile, scope, locked=False)
        self._drafts[webui_session_key(chat_id)] = identity
        return identity

    async def identity_for_chat(self, chat_id: str) -> WebUIChatBotIdentity | None:
        key = webui_session_key(chat_id)
        draft = self._drafts.get(key)
        metadata = await self._read_metadata(chat_id)
        if metadata is None and draft is not None:
            profile = self.registry.get(draft.bot_id, include_deleted=True)
            if profile is None or getattr(profile, "deleted_at", None) is not None:
                return WebUIChatBotIdentity(
                    bot_id=draft.bot_id,
                    bot_name=draft.bot_name,
                    access_mode=draft.access_mode,
                    workspace_scope=draft.workspace_scope,
                    locked=False,
                    deleted=True,
                    default_model_preset=draft.default_model_preset,
                    default_model_missing=draft.default_model_missing,
                )
            scope = self._scope_for_profile(profile, draft.access_mode)
            identity = self._identity(profile, scope, locked=False)
            self._drafts[key] = identity
            return identity
        if metadata is None:
            return None
        self._drafts.pop(key, None)
        bot_id = self._metadata_bot_id(metadata)
        profile = self.registry.get(bot_id, include_deleted=True)
        if profile is None or getattr(profile, "deleted_at", None) is not None:
            model_preset, model_missing = self._session_profile_model(profile)
            return WebUIChatBotIdentity(
                bot_id=bot_id,
                bot_name=self._metadata_bot_name(metadata, bot_id),
                access_mode=self._metadata_access_mode(metadata, "restricted"),
                workspace_scope=build_workspace_scope(
                    self._default_workspace(),
                    self._metadata_access_mode(metadata, "restricted"),
                    source_channel="websocket",
                ),
                locked=True,
                deleted=True,
                default_model_preset=model_preset,
                default_model_missing=model_missing,
            )
        scope = self._scope_for_profile(
            profile,
            self._metadata_access_mode(metadata, "restricted"),
        )
        return self._identity(profile, scope, locked=True)

    def confirm_persisted(self, chat_id: str) -> None:
        self._drafts.pop(webui_session_key(chat_id), None)

    def discard_draft(self, chat_id: str) -> None:
        self._drafts.pop(webui_session_key(chat_id), None)

    def clear_drafts(self, chat_ids: Collection[str]) -> None:
        for chat_id in chat_ids:
            self.discard_draft(chat_id)

    def _create_bot(self, payload: Mapping[str, Any]) -> Any:
        kwargs = self._mutation_kwargs(payload, create=True)
        return self.registry.create(cast(str, kwargs.pop("name")), **kwargs)

    def _update_bot(self, payload: Mapping[str, Any]) -> Any:
        bot_id = _required_bot_id(payload.get("bot_id"))
        kwargs = self._mutation_kwargs(payload, create=False)
        if not kwargs:
            raise BotsAPIError(400, "no Bot fields to update")
        return self.registry.update(bot_id, **kwargs)

    def _duplicate_bot(self, payload: Mapping[str, Any]) -> Any:
        source_bot_id = _required_bot_id(payload.get("source_bot_id"))
        name = payload.get("name")
        if name is not None and not isinstance(name, str):
            raise BotsAPIError(400, "name must be a string")
        return self.registry.duplicate(source_bot_id, name=name)

    def _delete_bot(self, payload: Mapping[str, Any]) -> Any:
        bot_id = _required_bot_id(payload.get("bot_id"))
        delete_workspace_dir = payload.get("delete_workspace_dir", False)
        if not isinstance(delete_workspace_dir, bool):
            raise BotsAPIError(400, "delete_workspace_dir must be a boolean")
        active_channels: Collection[str] = ()
        if self._active_channels is not None:
            active_channels = self._active_channels(bot_id)
        return self.registry.delete(
            bot_id,
            delete_workspace_dir=delete_workspace_dir,
            active_channels=active_channels,
        )

    def _update_avatar(self, payload: Mapping[str, Any]) -> Any:
        bot_id = _required_bot_id(payload.get("bot_id"))
        avatar = payload.get("avatar")
        if not isinstance(avatar, Mapping):
            raise BotsAPIError(400, "avatar must be an object")
        return self.registry.update(bot_id, avatar=cast(Mapping[str, object], avatar))

    def _mutation_kwargs(
        self,
        payload: Mapping[str, Any],
        *,
        create: bool,
    ) -> dict[str, Any]:
        allowed = {
            "name",
            "agents_md",
            "avatar",
            "default_model_preset",
            "access_mode",
            "memory",
        }
        unknown = set(payload) - allowed - {"bot_id"}
        if unknown:
            raise BotsAPIError(400, f"unknown Bot field: {sorted(unknown)[0]}")

        kwargs: dict[str, Any] = {}
        if create or "name" in payload:
            name = payload.get("name")
            if not isinstance(name, str) or not name.strip():
                raise BotsAPIError(400, "name is required")
            kwargs["name"] = name
        if "agents_md" in payload:
            agents_md = payload.get("agents_md")
            if not isinstance(agents_md, str):
                raise BotsAPIError(400, "agents_md must be a string")
            kwargs["agents_md"] = agents_md
        if "avatar" in payload:
            avatar = payload.get("avatar")
            if not isinstance(avatar, Mapping):
                raise BotsAPIError(400, "avatar must be an object")
            kwargs["avatar"] = cast(Mapping[str, object], avatar)
        if "default_model_preset" in payload:
            preset = payload.get("default_model_preset")
            if preset is not None and not isinstance(preset, str):
                raise BotsAPIError(400, "default_model_preset must be a string or null")
            kwargs["default_model_preset"] = preset
        if "access_mode" in payload:
            access_mode = payload.get("access_mode")
            if access_mode not in {"restricted", "full"}:
                raise BotsAPIError(400, "access_mode must be 'restricted' or 'full'")
            kwargs["access_mode"] = access_mode
        if "memory" in payload:
            memory = payload.get("memory")
            if not isinstance(memory, Mapping):
                raise BotsAPIError(400, "memory must be an object")
            kwargs["memory"] = cast(Mapping[str, object], memory)
        return kwargs

    def _summary(self, profile: Any, *, deleted: bool = False) -> dict[str, Any]:
        data = self._profile_data(profile)
        bot_id = cast(str, data["id"])
        persona_summary = ""
        if not deleted:
            try:
                persona_summary = _persona_summary(self.registry.read_persona(bot_id))
            except Exception:
                self._logger.exception("failed to read Bot persona summary for '{}'", bot_id)
        data.update({
            "persona_summary": persona_summary,
            "has_local_memory": False if deleted else self._has_memory(bot_id),
            "bound_channels": [] if deleted else self._channels(bot_id),
            "default_model_missing": self._model_missing(data.get("default_model_preset")),
        })
        return data

    def _profile_data(self, profile: Any) -> dict[str, Any]:
        if hasattr(profile, "to_dict"):
            raw = profile.to_dict()
        elif isinstance(profile, Mapping):
            raw = dict(profile)
        else:
            raise BotsAPIError(500, "Bot registry returned an invalid profile")
        if not isinstance(raw, Mapping):
            raise BotsAPIError(500, "Bot registry returned an invalid profile")
        data = dict(raw)
        data.update({key: data[key] for key in _RESERVED_BOT_FIELDS if key in data})
        return data

    def _active_profile(self, bot_id: str) -> Any:
        _validate_bot_id(bot_id)
        profile = self._registry_call(self.registry.get, bot_id)
        if profile is None or getattr(profile, "deleted_at", None) is not None:
            raise BotsAPIError(404, "Bot not found")
        return profile

    def _has_memory(self, bot_id: str) -> bool:
        if self._has_local_memory is None:
            return False
        try:
            return bool(self._has_local_memory(bot_id))
        except Exception:
            self._logger.exception("failed to inspect local memory for Bot '{}'", bot_id)
            return False

    def _channels(self, bot_id: str) -> list[str]:
        if self._bound_channels is None:
            return []
        try:
            channels = self._bound_channels(bot_id)
        except Exception:
            self._logger.exception("failed to list channel bindings for Bot '{}'", bot_id)
            return []
        return sorted({item for item in channels if isinstance(item, str) and item})

    def _model_missing(self, preset: object) -> bool:
        if preset is None:
            return False
        if not isinstance(preset, str) or not preset:
            return True
        if self._model_preset_exists is None:
            return False
        try:
            return not bool(self._model_preset_exists(preset))
        except Exception:
            self._logger.exception("failed to validate Bot model preset '{}'", preset)
            return False

    def _project_session(
        self,
        session_key: str,
        metadata: Mapping[str, Any],
        profiles: Mapping[str, Any],
    ) -> BotSessionAccess | None:
        source_channel = self.source_channel_for_key(session_key)
        if source_channel is None:
            if not is_webui_session_key(session_key):
                return None
            bot_id = self._metadata_bot_id(metadata)
            profile = profiles.get(bot_id)
            deleted = profile is None or getattr(profile, "deleted_at", None) is not None
            model_preset, model_missing = self._session_profile_model(profile)
            bot_name = self._metadata_bot_name(metadata, bot_id)
            if not deleted:
                bot_name = self._profile_name(profile, bot_name)
            return BotSessionAccess(
                bot_id=bot_id,
                bot_name=bot_name,
                bot_deleted=deleted,
                bot_locked=True,
                source_channel="websocket",
                read_only=deleted,
                default_model_preset=model_preset,
                default_model_missing=model_missing,
                workspace_scope=self._scope_for_session_profile(profile, metadata),
            )

        snapshot_id = self._metadata_bot_id(metadata)
        bot_id = self.channel_bot_id(source_channel) or snapshot_id
        profile = profiles.get(bot_id)
        deleted = profile is None or getattr(profile, "deleted_at", None) is not None
        model_preset, model_missing = self._session_profile_model(profile)
        bot_name = self._metadata_bot_name(metadata, bot_id)
        if not deleted:
            bot_name = self._profile_name(profile, bot_name)
        return BotSessionAccess(
            bot_id=bot_id,
            bot_name=bot_name,
            bot_deleted=deleted,
            bot_locked=True,
            source_channel=source_channel,
            read_only=True,
            default_model_preset=model_preset,
            default_model_missing=model_missing,
            workspace_scope=self._scope_for_session_profile(profile, metadata),
        )

    def _scope_for_session_profile(
        self,
        profile: Any | None,
        metadata: Mapping[str, Any],
    ) -> WorkspaceScope | None:
        if profile is None:
            return None
        try:
            return self._scope_for_profile(
                profile,
                self._metadata_access_mode(metadata, "restricted"),
            )
        except Exception:
            return None

    def _session_profile_model(self, profile: Any | None) -> tuple[str | None, bool]:
        if profile is None:
            return None, False
        data = self._profile_data(profile)
        preset = data.get("default_model_preset")
        return (
            preset if isinstance(preset, str) and preset else None,
            self._model_missing(preset),
        )

    def _identity(
        self,
        profile: Any,
        scope: WorkspaceScope,
        *,
        locked: bool,
    ) -> WebUIChatBotIdentity:
        data = self._profile_data(profile)
        model_preset, model_missing = self._session_profile_model(profile)
        return WebUIChatBotIdentity(
            bot_id=cast(str, data["id"]),
            bot_name=cast(str, data["name"]),
            access_mode=scope.access_mode,
            workspace_scope=scope,
            locked=locked,
            deleted=False,
            default_model_preset=model_preset,
            default_model_missing=model_missing,
        )

    def _scope_for_profile(self, profile: Any, access_mode: object) -> WorkspaceScope:
        data = self._profile_data(profile)
        bot_id = cast(str, data["id"])
        requested = data.get("access_mode", "restricted") if access_mode in (None, "", "default") else access_mode
        if requested not in {"restricted", "full"}:
            raise BotsAPIError(400, "access_mode must be 'restricted' or 'full'")
        try:
            directory = self.registry.bot_dir(bot_id)
        except Exception as exc:
            raise self._registry_error(exc) from exc
        return build_workspace_scope(
            Path(directory).expanduser().resolve(strict=False),
            cast(str, requested),
            source_channel="websocket",
        )

    def _default_workspace(self) -> Path:
        default = self.registry.get("default", include_deleted=True)
        if default is None:
            raise BotsAPIError(503, "default Bot is unavailable")
        return Path(self.registry.bot_dir("default")).expanduser().resolve(strict=False)

    async def _read_metadata(self, chat_id: str) -> Mapping[str, Any] | None:
        if self._sessions is None:
            return None
        snapshot = await self._sessions.state.read_metadata(webui_session_key(chat_id))
        if snapshot is None:
            return None
        metadata = snapshot.get("metadata")
        return cast(Mapping[str, Any], metadata) if isinstance(metadata, Mapping) else {}

    @staticmethod
    def _metadata_bot_id(metadata: Mapping[str, Any]) -> str:
        value = metadata.get("bot_id")
        return value if isinstance(value, str) and _BOT_ID_RE.fullmatch(value) else "default"

    @staticmethod
    def _metadata_bot_name(metadata: Mapping[str, Any], bot_id: str) -> str:
        value = metadata.get("bot_name_snapshot")
        return value if isinstance(value, str) and value else bot_id

    @staticmethod
    def _metadata_access_mode(metadata: Mapping[str, Any], default: str) -> str:
        raw_scope = metadata.get("workspace_scope")
        if isinstance(raw_scope, Mapping):
            value = raw_scope.get("access_mode")
            if value in {"restricted", "full"}:
                return cast(str, value)
        return default

    def _scope_from_metadata(self, metadata: Mapping[str, Any]) -> WorkspaceScope | None:
        raw_scope = metadata.get("workspace_scope")
        if not isinstance(raw_scope, Mapping):
            return None
        try:
            return build_workspace_scope(
                raw_scope.get("project_path") or raw_scope.get("path") or self._default_workspace(),
                raw_scope.get("access_mode", "restricted"),
                source_channel="websocket",
            )
        except Exception:
            return None

    @staticmethod
    def _profile_name(profile: Any | None, fallback: str) -> str:
        if profile is None:
            return fallback
        if isinstance(profile, Mapping):
            name = profile.get("name")
        else:
            name = getattr(profile, "name", None)
        return name if isinstance(name, str) and name else fallback

    @staticmethod
    def _registry_call(call: Callable[..., Any], *args: Any, **kwargs: Any) -> Any:
        try:
            return call(*args, **kwargs)
        except Exception as exc:
            raise BotsGatewayService._registry_error(exc) from exc

    @staticmethod
    def _registry_error(exc: Exception) -> BotsAPIError:
        if isinstance(exc, BotsAPIError):
            return exc
        name = type(exc).__name__
        if name == "BotNotFoundError":
            return BotsAPIError(404, "Bot not found")
        if name in {"BotConflictError", "BotProtectedError"}:
            return BotsAPIError(409, str(exc) or "Bot is in use")
        if name == "BotRegistryError":
            return BotsAPIError(500, str(exc) or "Bot registry failed")
        if isinstance(exc, ValueError):
            return BotsAPIError(400, str(exc) or "invalid Bot operation")
        return BotsAPIError(500, "Bot operation failed")

    def _placeholder_avatar(self) -> Any:
        try:
            from nanobot.bots.avatar import avatar_placeholder
        except ImportError as exc:
            raise BotsAPIError(503, "Bot avatar is unavailable") from exc
        return avatar_placeholder()


def _required_bot_id(value: object) -> str:
    if not isinstance(value, str):
        raise BotsAPIError(400, "bot_id is required")
    _validate_bot_id(value)
    return value


def _validate_bot_id(value: str) -> None:
    if _BOT_ID_RE.fullmatch(value) is None:
        raise BotsAPIError(400, "invalid bot_id")


def _public_default_persona() -> str:
    try:
        from nanobot.bots.registry import default_persona
    except ImportError:
        return ""
    return default_persona()


def _persona_summary(persona: str) -> str:
    paragraphs = [line.strip() for line in persona.splitlines() if line.strip()]
    for paragraph in paragraphs:
        if not paragraph.startswith(("#", "```")):
            return paragraph[:240]
    return ""


def _known_external_channel(session_key: str) -> str | None:
    if ":" not in session_key:
        return None
    prefix = session_key.split(":", 1)[0]
    if not prefix or prefix in _EXTERNAL_KEY_DENYLIST:
        return None
    try:
        from nanobot.channels.registry import load_channel_plugin

        plugin = load_channel_plugin(prefix)
    except Exception:
        return None
    return None if plugin.name == "websocket" else plugin.name
