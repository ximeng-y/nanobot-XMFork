from __future__ import annotations

import inspect
import re
from collections.abc import Callable, Iterable, Mapping
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any, Iterator, Literal, Protocol, cast

from loguru import logger

from nanobot.security.workspace_access import (
    WorkspaceScope,
    build_workspace_scope,
    default_access_mode,
)
from nanobot.session.bot_identity import (
    BOT_ID_METADATA_KEY,
    BOT_ID_TRUSTED_METADATA_KEY,
    BOT_LOCKED_METADATA_KEY,
    BOT_NAME_SNAPSHOT_METADATA_KEY,
    apply_bot_identity,
    bot_id_from_metadata,
    bot_identity_is_locked,
    mark_trusted_bot_id,
    trusted_bot_id_from_metadata,
)
from nanobot.session.keys import channel_base_name

_BOT_ID_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{0,63}$")
_INTERNAL_CHANNELS = frozenset({"cli", "system", "subagent"})
_LOCAL_MEMORY = "bot"
_GLOBAL_MEMORY = "global"
_CRON_TRIGGER_META = "_cron_trigger"
_DREAM_BINDING: ContextVar[BotTurnBinding | None] = ContextVar(
    "nanobot_bot_dream_binding",
    default=None,
)
_CURRENT_BOT_BINDING: ContextVar[BotTurnBinding | None] = ContextVar(
    "nanobot_current_bot_binding",
    default=None,
)


class BotRuntimeError(RuntimeError):
    """Base error for an unavailable Bot runtime identity."""


class BotLockedError(BotRuntimeError):
    """Raised when a persisted session tries to switch Bot identity."""


class BotUnavailableError(BotRuntimeError):
    """Raised when a Bot is missing or has been deleted."""


class BotSelectionError(BotRuntimeError):
    """Raised when a CLI or UI selector does not identify one active Bot."""


class _BotRegistry(Protocol):
    root: Path

    def get(self, bot_id: str, *, include_deleted: bool = False) -> Any:
        ...

    def list(self, *, include_deleted: bool = False) -> list[Any]:
        ...

    def bot_dir(self, bot_id: str) -> Path:
        ...

    def ensure_default(self) -> Any:
        ...

    def ensure_channel(self, channel_name: str, **kwargs: Any) -> Any:
        ...


@dataclass(frozen=True, slots=True)
class BotProfileSnapshot:
    """Immutable, storage-independent view of one Bot profile."""

    bot_id: str
    name: str
    kind: Literal["default", "custom", "channel"]
    channel_origin: str | None
    default_model_preset: str | None
    access_mode: Literal["restricted", "full"]
    use_global: bool
    contribute_global: bool
    enable_local: bool
    deleted_at: str | None = None
    profile: Any = field(default=None, repr=False, compare=False)

    @property
    def deleted(self) -> bool:
        return self.deleted_at is not None


@dataclass(frozen=True, slots=True)
class BotTurnBinding:
    """All Bot-scoped values captured at one turn boundary."""

    profile: BotProfileSnapshot
    bot_dir: Path
    workspace_scope: WorkspaceScope
    temporary: bool
    include_persona: bool
    include_memory: bool
    default_model_preset: str | None
    default_model_missing: bool
    archive_targets: tuple[Literal["global", "bot"], ...]
    context_builder: Any = field(default=None, repr=False, compare=False)
    global_store: Any = field(default=None, repr=False, compare=False)
    local_store: Any = field(default=None, repr=False, compare=False)
    memory_exclusions: tuple[Path, ...] = ()
    memory_write_exclusions: tuple[Path, ...] = ()

    @property
    def bot_id(self) -> str:
        return self.profile.bot_id

    @property
    def bot_name(self) -> str:
        return self.profile.name

    def identity_metadata(self, *, locked: bool, channel: str | None = None) -> dict[str, Any]:
        metadata: dict[str, Any] = {}
        apply_bot_identity(
            metadata,
            bot_id=self.bot_id,
            bot_name=self.bot_name,
            workspace_scope=self.workspace_scope.metadata(),
            locked=locked,
            channel=channel,
        )
        return metadata


@contextmanager
def bot_turn_context(binding: BotTurnBinding) -> Iterator[BotTurnBinding]:
    """Expose one immutable Bot binding to nested tool and runner contexts."""
    token = _CURRENT_BOT_BINDING.set(binding)
    try:
        yield binding
    finally:
        _CURRENT_BOT_BINDING.reset(token)


def current_bot_binding() -> BotTurnBinding | None:
    """Return the Bot binding captured for the active turn, if any."""
    return _CURRENT_BOT_BINDING.get()


@dataclass(frozen=True, slots=True)
class BotDeletionSnapshot:
    """Minimal facts needed before hiding or deleting a Bot."""

    bot_id: str
    profile: BotProfileSnapshot | None
    bound_channels: tuple[str, ...]
    session_keys: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class _ArchiveOriginFallback:
    bot_id: str
    bot_name: str
    channel: str | None


@dataclass(frozen=True, slots=True)
class _ArchiveTargetFallback:
    store: Any
    origin: _ArchiveOriginFallback | None = None


def _mapping_bool(value: object, name: str) -> bool:
    if isinstance(value, Mapping):
        value = cast(Mapping[object, object], value).get(name)
    elif hasattr(value, name):
        value = getattr(value, name)
    return bool(value)


def _profile_field(profile: object, *names: str, default: Any = None) -> Any:
    if isinstance(profile, Mapping):
        data = cast(Mapping[object, object], profile)
        for name in names:
            if name in data:
                return data[name]
        return default
    for name in names:
        if hasattr(profile, name):
            return getattr(profile, name)
    return default


def _profile_snapshot(profile: object) -> BotProfileSnapshot:
    bot_id = str(_profile_field(profile, "bot_id", "id"))
    memory = _profile_field(profile, "memory", default={})
    access_mode = str(_profile_field(profile, "access_mode", default="restricted"))
    if access_mode not in {"restricted", "full"}:
        access_mode = "restricted"
    kind = str(_profile_field(profile, "kind", default="custom"))
    if kind not in {"default", "custom", "channel"}:
        kind = "custom"
    return BotProfileSnapshot(
        bot_id=bot_id,
        name=str(_profile_field(profile, "name", default=bot_id)),
        kind=cast(Literal["default", "custom", "channel"], kind),
        channel_origin=cast(str | None, _profile_field(profile, "channel_origin", default=None)),
        default_model_preset=cast(
            str | None,
            _profile_field(profile, "default_model_preset", default=None),
        ),
        access_mode=cast(Literal["restricted", "full"], access_mode),
        use_global=_mapping_bool(memory, "use_global"),
        contribute_global=_mapping_bool(memory, "contribute_global"),
        enable_local=_mapping_bool(memory, "enable_local"),
        deleted_at=cast(str | None, _profile_field(profile, "deleted_at", default=None)),
        profile=profile,
    )


def _fallback_default_profile(
    workspace: Path,
    *,
    default_restrict_to_workspace: bool,
) -> BotProfileSnapshot:
    return BotProfileSnapshot(
        bot_id="default",
        name="Nanobot",
        kind="default",
        channel_origin=None,
        default_model_preset=None,
        access_mode=default_access_mode(default_restrict_to_workspace),
        use_global=True,
        contribute_global=True,
        enable_local=False,
        profile=None,
    )


def _normalise_bot_id(value: object, *, default: str = "default") -> str:
    if not isinstance(value, str) or not value.strip():
        return default
    bot_id = value.strip()
    if not _BOT_ID_RE.fullmatch(bot_id):
        raise BotUnavailableError(f"invalid Bot id: {bot_id!r}")
    return bot_id


class BotRuntimeResolver:
    """Resolve one immutable Bot identity for every turn.

    The resolver intentionally accepts a registry-like object instead of
    importing the registry module.  Until the Bot foundation branch is merged,
    the resolver can run in legacy/default mode with ``registry=None``.
    """

    def __init__(
        self,
        workspace: str | Path,
        *,
        registry: _BotRegistry | None = None,
        default_bot_id: str = "default",
        scoped_channel: str = "websocket",
        default_restrict_to_workspace: bool = True,
        timezone: str | None = None,
        disabled_skills: Iterable[str] | None = None,
        model_preset_names: Callable[[], Iterable[str]] | None = None,
        channel_binding_provider: Callable[[str], str | None] | None = None,
        context_factory: Callable[..., Any] | None = None,
        store_factory: Callable[..., Any] | None = None,
    ) -> None:
        self.workspace = Path(workspace).expanduser().resolve(strict=False)
        self.registry = registry
        self.default_bot_id = _normalise_bot_id(default_bot_id)
        self.scoped_channel = scoped_channel
        self.default_restrict_to_workspace = default_restrict_to_workspace
        self.timezone = timezone
        self.disabled_skills = tuple(disabled_skills or ())
        self._model_preset_names = model_preset_names
        self._channel_binding_provider = channel_binding_provider
        self._context_factory = context_factory
        self._store_factory = store_factory
        self._channel_bindings: dict[str, str] = {}
        self._global_store: Any = None
        self._local_stores: dict[str, Any] = {}
        self._contexts: dict[tuple[Any, ...], Any] = {}

    @property
    def root(self) -> Path:
        return self.workspace

    @property
    def enabled(self) -> bool:
        """Whether the PR1 Bot registry is installed for this runtime."""
        return self.registry is not None

    def ensure_default(self) -> BotProfileSnapshot:
        if self.registry is None:
            return _fallback_default_profile(
                self.workspace,
                default_restrict_to_workspace=self.default_restrict_to_workspace,
            )
        profile = self.registry.ensure_default()
        return _profile_snapshot(profile)

    def ensure_channel(self, channel_name: str, **kwargs: Any) -> BotProfileSnapshot:
        if self.registry is None:
            raise BotUnavailableError("Bot registry is not configured")
        return _profile_snapshot(self.registry.ensure_channel(channel_name, **kwargs))

    def get_profile(
        self,
        bot_id: str,
        *,
        include_deleted: bool = False,
    ) -> BotProfileSnapshot | None:
        bot_id = _normalise_bot_id(bot_id)
        if self.registry is None:
            return (
                _fallback_default_profile(
                    self.workspace,
                    default_restrict_to_workspace=self.default_restrict_to_workspace,
                )
                if bot_id == "default"
                else None
            )
        profile = self.registry.get(bot_id, include_deleted=include_deleted)
        return _profile_snapshot(profile) if profile is not None else None

    def _profile_or_raise(self, bot_id: str) -> BotProfileSnapshot:
        profile = self.get_profile(bot_id)
        if profile is None:
            profile = self.get_profile(bot_id, include_deleted=True)
            if profile is not None:
                raise BotUnavailableError(f"Bot is deleted: {bot_id}")
            raise BotUnavailableError(f"Bot not found: {bot_id}")
        return profile

    def profile_by_selector(self, selector: str) -> BotProfileSnapshot:
        """Resolve an exact active Bot id or one unique active display name."""
        value = selector.strip()
        if not value:
            raise BotSelectionError("Bot selector must not be empty")
        try:
            profile = self.get_profile(value)
        except BotUnavailableError:
            # Display names are not required to satisfy the Bot-id grammar.
            profile = None
        if profile is not None:
            return profile
        if self.registry is None:
            raise BotSelectionError(f"Bot not found: {value}")
        matches = [
            _profile_snapshot(profile)
            for profile in self.registry.list()
            if _profile_field(profile, "name") == value
        ]
        if not matches:
            raise BotSelectionError(f"Bot not found: {value}")
        if len(matches) > 1:
            raise BotSelectionError(f"Bot name is not unique: {value}")
        return matches[0]

    def _bot_dir(self, bot_id: str) -> Path:
        if self.registry is None:
            return self.workspace
        return self.registry.bot_dir(bot_id)

    def bot_dir_for(self, bot_id: str) -> Path:
        """Return the verified workspace directory for an active Bot."""
        self._profile_or_raise(bot_id)
        return self._bot_dir(bot_id)

    def bot_dirs(self, *, include_deleted: bool = True) -> tuple[Path, ...]:
        """Return every registered Bot directory for data leases and backups."""
        if self.registry is None:
            return ()
        return tuple(
            self.registry.bot_dir(str(_profile_field(profile, "bot_id", "id")))
            for profile in self.registry.list(include_deleted=include_deleted)
        )

    def _available_preset_names(self) -> set[str]:
        if self._model_preset_names is None:
            return set()
        try:
            return set(self._model_preset_names())
        except Exception:
            logger.exception("Could not inspect model presets for Bot runtime")
            return set()

    def _default_model_missing(self, profile: BotProfileSnapshot) -> bool:
        preset = profile.default_model_preset
        if not preset:
            return False
        names = self._available_preset_names()
        return self._model_preset_names is not None and preset not in names

    def default_model_missing(self, bot_id: str) -> bool:
        profile = self._profile_or_raise(bot_id)
        return self._default_model_missing(profile)

    def _global_memory_paths(self) -> tuple[Path, ...]:
        paths = [self.workspace / ".agents" / "memory"]
        legacy_memory = self.workspace / "memory"
        if legacy_memory != paths[0]:
            paths.append(legacy_memory)
        legacy_user = self.workspace / "USER.md"
        return tuple(paths + [legacy_user])

    def _bot_memory_paths(self, bot_dir: Path) -> tuple[Path, ...]:
        return (bot_dir / ".agents" / "memory", bot_dir / "USER.md")

    def _memory_skill_paths(self, bot_dir: Path) -> tuple[Path, ...]:
        return (
            self.workspace / "skills" / "memory",
            bot_dir / "skills" / "memory",
        )

    def _build_scope(
        self,
        profile: BotProfileSnapshot,
        *,
        bot_dir: Path,
        channel: str | None,
        temporary: bool,
    ) -> tuple[
        WorkspaceScope,
        tuple[Path, ...],
        tuple[Path, ...],
        tuple[Path, ...],
    ]:
        global_memory = self._global_memory_paths()
        bot_memory = self._bot_memory_paths(bot_dir)
        memory_skills = self._memory_skill_paths(bot_dir)
        read_only_roots: list[Path] = [self.workspace / "skills"]
        if not temporary and profile.use_global:
            read_only_roots.extend(global_memory)
        if bot_dir == self.workspace:
            # Legacy mode has one physical workspace; keep the existing paths
            # visible rather than weakening the old single-Bot behavior.
            read_only_roots = []

        excluded: list[Path] = []
        if temporary or not profile.use_global:
            excluded.extend(global_memory)
        if temporary or not profile.enable_local:
            excluded.extend(bot_memory)
        if temporary:
            read_only_roots = [self.workspace / "skills"]
            excluded.extend(memory_skills)
        elif profile.use_global is False and profile.enable_local is False:
            excluded.extend(memory_skills)

        scope = build_workspace_scope(
            bot_dir,
            profile.access_mode,
            source_channel=channel,
            read_only_roots=tuple(read_only_roots),
            read_only_files=(),
        )
        return scope, tuple(dict.fromkeys(excluded)), tuple(dict.fromkeys(memory_skills)), ()

    def _build_store(self, *, local: bool, bot_dir: Path) -> Any:
        if self._store_factory is not None:
            return self._store_factory(local=local, bot_dir=bot_dir)
        try:
            from nanobot.agent.memory import MemoryStore

            factory = getattr(MemoryStore, "for_bot_memory", None)
            if factory is None:
                return None
            return factory(bot_dir if local else self.workspace, local=local)
        except Exception:
            logger.exception("Could not create {} Bot memory store", "local" if local else "global")
            return None

    def global_store(self) -> Any:
        if self._global_store is None:
            self._global_store = self._build_store(local=False, bot_dir=self.workspace)
        return self._global_store

    def local_store(self, bot_id: str) -> Any:
        if bot_id not in self._local_stores:
            self._local_stores[bot_id] = self._build_store(
                local=True,
                bot_dir=self._bot_dir(bot_id),
            )
        return self._local_stores[bot_id]

    def stores_for_binding(self, binding: BotTurnBinding) -> dict[str, Any]:
        if binding.temporary:
            return {}
        stores: dict[str, Any] = {}
        if binding.profile.contribute_global:
            store = self.global_store()
            if store is not None:
                stores[_GLOBAL_MEMORY] = store
        if binding.profile.enable_local:
            store = self.local_store(binding.bot_id)
            if store is not None:
                stores[_LOCAL_MEMORY] = store
        return stores

    @staticmethod
    def current_dream_binding() -> BotTurnBinding | None:
        """Return the immutable Bot scope installed for the active Dream run."""
        return _DREAM_BINDING.get()

    @staticmethod
    def current_turn_binding() -> BotTurnBinding | None:
        """Return the immutable Bot scope bound for the active agent turn."""
        return _CURRENT_BOT_BINDING.get()

    @contextmanager
    def dream_turn(
        self,
        *,
        bot_id: str | None = None,
        global_memory: bool = False,
    ) -> Iterator[BotTurnBinding]:
        """Bind the target identity while one Dream process runs.

        PR2's ``run_dream`` owns prompt and tool construction.  This context
        supplies the matching turn scope without changing that public API.
        """
        if global_memory:
            profile = self.ensure_default()
            scope = build_workspace_scope(
                self.workspace,
                default_access_mode(self.default_restrict_to_workspace),
                source_channel="dream",
            )
            binding = BotTurnBinding(
                profile=profile,
                bot_dir=self.workspace,
                workspace_scope=scope,
                temporary=False,
                include_persona=False,
                include_memory=True,
                default_model_preset=None,
                default_model_missing=False,
                archive_targets=(),
                global_store=self.global_store(),
            )
        else:
            profile = self._profile_or_raise(bot_id or self.default_bot_id)
            binding = self._snapshot(
                profile,
                channel="dream",
                temporary=False,
                include_memory=True,
            )
        token = _DREAM_BINDING.set(binding)
        try:
            yield binding
        finally:
            _DREAM_BINDING.reset(token)

    def context_for_bot(
        self,
        bot_id: str,
        *,
        include_deleted: bool = False,
    ) -> Any:
        """Return the cached prompt builder for one Bot workspace."""
        profile = self.get_profile(bot_id, include_deleted=include_deleted)
        if profile is None:
            raise BotUnavailableError(f"Bot not found: {bot_id}")
        return self._snapshot(
            profile,
            channel=None,
            temporary=False,
            include_memory=True,
        ).context_builder

    def context_for_workspace(self, workspace: str | Path) -> Any:
        """Return a Bot prompt builder for a persisted workspace path."""
        target = Path(workspace).expanduser().resolve(strict=False)
        if self.registry is None:
            return None
        for profile in self.registry.list(include_deleted=True):
            bot_id = str(_profile_field(profile, "bot_id", "id"))
            if self.registry.bot_dir(bot_id).resolve(strict=False) == target:
                return self.context_for_bot(bot_id, include_deleted=True)
        return None

    @staticmethod
    def _archive_target(store: Any, origin: Any) -> Any:
        """Use PR2's archive target type when available."""
        try:
            from nanobot.agent.memory import ArchiveTarget
        except ImportError:
            return _ArchiveTargetFallback(store=store, origin=origin)
        return ArchiveTarget(store=store, origin=origin)

    @staticmethod
    def _archive_origin(bot_id: str, bot_name: str, channel: str | None) -> Any:
        try:
            from nanobot.agent.memory import ArchiveOrigin
        except ImportError:
            return _ArchiveOriginFallback(
                bot_id=bot_id,
                bot_name=bot_name,
                channel=channel,
            )
        return ArchiveOrigin(bot_id=bot_id, bot_name=bot_name, channel=channel)

    def archive_targets_for_binding(self, binding: BotTurnBinding) -> tuple[Any, ...]:
        """Return write targets captured by one immutable turn binding."""
        if binding.temporary or not binding.archive_targets:
            return ()
        targets: list[Any] = []
        origin = self._archive_origin(
            binding.bot_id,
            binding.bot_name,
            channel_base_name(binding.workspace_scope.source_channel) or "internal",
        )
        for target in binding.archive_targets:
            store = (
                binding.global_store
                if target == _GLOBAL_MEMORY
                else binding.local_store
            )
            if store is not None:
                targets.append(self._archive_target(store, origin))
        return tuple(targets)

    def archive_targets_for_session(
        self,
        session_key: str,
        metadata: Mapping[str, Any] | None = None,
    ) -> tuple[Any, ...]:
        """Resolve the current Bot switches for a session archive callback.

        Consolidation must follow the latest channel binding and session
        identity, not a stale turn object.  A deleted Bot still compacts into
        a session checkpoint, but contributes no memory-journal targets.
        """
        channel = channel_base_name(session_key)
        try:
            profile = self.profile_for_session(
                metadata or {},
                channel=channel,
                session_key=session_key,
            )
        except BotRuntimeError:
            return ()
        binding = self._snapshot(
            profile,
            channel=channel,
            temporary=False,
            include_memory=True,
        )
        return self.archive_targets_for_binding(binding)

    def latest_binding_for_session(
        self,
        metadata: object,
        *,
        channel: str | None = None,
        session_key: str | None = None,
        messages: object = None,
        temporary: bool = False,
        include_memory: bool = True,
        include_persona: bool = True,
    ) -> BotTurnBinding:
        """Resolve a session without accepting unmarked inbound Bot ids."""
        return self.resolve_for_turn(
            metadata,
            channel=channel,
            session_key=session_key,
            messages=messages,
            temporary=temporary,
            include_memory=include_memory,
            include_persona=include_persona,
        )

    def _context_for_binding(self, binding: BotTurnBinding) -> Any:
        profile = binding.profile
        key = (
            profile.bot_id,
            profile.deleted_at,
            profile.access_mode,
            profile.use_global,
            profile.contribute_global,
            profile.enable_local,
            binding.temporary,
            str(binding.bot_dir),
        )
        if key in self._contexts:
            return self._contexts[key]

        # Memory contribution and memory reading are separate switches.  A
        # Bot may write to the global archive while still being forbidden to
        # read global memory; do not leak that store into its prompt.
        global_store = (
            self.global_store()
            if not binding.temporary and profile.use_global
            else None
        )
        local_store = (
            self.local_store(profile.bot_id)
            if not binding.temporary and profile.enable_local
            else None
        )
        context = None
        if self._context_factory is not None:
            context = self._context_factory(
                bot=binding,
                global_store=global_store,
                local_store=local_store,
            )
        else:
            try:
                from nanobot.agent.context import BotPromptMemory, ContextBuilder

                prompt_memory = BotPromptMemory(
                    shared_workspace=self.workspace,
                    global_store=global_store,
                    local_store=local_store,
                )
                context = ContextBuilder(
                    binding.bot_dir,
                    timezone=self.timezone,
                    disabled_skills=list(self.disabled_skills),
                    bot_memory=prompt_memory,
                    memory_store=local_store,
                )
            except ImportError:
                context = None
        self._contexts[key] = context
        return context

    def _archive_targets(
        self,
        profile: BotProfileSnapshot,
        *,
        temporary: bool,
    ) -> tuple[Literal["global", "bot"], ...]:
        if temporary:
            return ()
        targets: list[Literal["global", "bot"]] = []
        if profile.contribute_global:
            targets.append(_GLOBAL_MEMORY)
        if profile.enable_local:
            targets.append(_LOCAL_MEMORY)
        return tuple(targets)

    def _snapshot(
        self,
        profile: BotProfileSnapshot,
        *,
        channel: str | None,
        temporary: bool,
        include_memory: bool,
        include_persona: bool = True,
    ) -> BotTurnBinding:
        bot_dir = self._bot_dir(profile.bot_id)
        scope, excluded, write_excluded, _ = self._build_scope(
            profile,
            bot_dir=bot_dir,
            channel=channel,
            temporary=temporary,
        )
        effective_include_memory = (
            include_memory and not temporary and (profile.use_global or profile.enable_local)
        )
        if not effective_include_memory and not temporary:
            excluded.extend(self._memory_skill_paths(bot_dir))
        binding = BotTurnBinding(
            profile=profile,
            bot_dir=bot_dir,
            workspace_scope=scope,
            temporary=temporary,
            include_persona=include_persona,
            include_memory=effective_include_memory,
            default_model_preset=profile.default_model_preset,
            default_model_missing=self._default_model_missing(profile),
            archive_targets=self._archive_targets(profile, temporary=temporary),
            memory_exclusions=tuple(dict.fromkeys(excluded)),
            memory_write_exclusions=write_excluded,
        )
        context = self._context_for_binding(binding)
        local_store = (
            self.local_store(profile.bot_id)
            if not temporary and profile.enable_local
            else None
        )
        global_store = (
            self.global_store()
            if not temporary and (profile.use_global or profile.contribute_global)
            else None
        )
        return replace(
            binding,
            context_builder=context,
            global_store=global_store,
            local_store=local_store,
        )

    def _selected_bot_id(
        self,
        metadata: object,
        message_metadata: object,
        *,
        channel: str | None,
        session_key: str | None,
        messages: object,
    ) -> str:
        base = channel_base_name(channel)
        # Inbound metadata is client-controlled on the WebSocket path.  Only
        # the server-side draft/session resolver may mark a selection trusted.
        incoming = trusted_bot_id_from_metadata(message_metadata)
        persisted = bot_id_from_metadata(metadata)
        locked = bot_identity_is_locked(metadata, messages)
        cron_turn = (
            isinstance(message_metadata, Mapping)
            and isinstance(
                cast(Mapping[object, object], message_metadata).get(_CRON_TRIGGER_META),
                Mapping,
            )
        )

        if session_key == "heartbeat":
            return self.default_bot_id

        if not cron_turn and base not in {self.scoped_channel, *_INTERNAL_CHANNELS}:
            bound = self.channel_binding(base)
            return _normalise_bot_id(bound, default=self.default_bot_id)

        if cron_turn or locked:
            selected = persisted or self.default_bot_id
            if incoming is not None and incoming != selected:
                raise BotLockedError(
                    f"session is locked to Bot {selected!r}; cannot switch to {incoming!r}"
                )
            return selected

        return _normalise_bot_id(
            incoming or persisted,
            default=self.default_bot_id,
        )

    def profile_for_session(
        self,
        metadata: object,
        *,
        channel: str | None = None,
        session_key: str | None = None,
        message_metadata: object = None,
        messages: object = None,
    ) -> BotProfileSnapshot:
        return self._profile_or_raise(self._selected_bot_id(
            metadata,
            message_metadata,
            channel=channel,
            session_key=session_key,
            messages=messages,
        ))

    def scope_for_session(
        self,
        metadata: object,
        *,
        channel: str | None = None,
        session_key: str | None = None,
        message_metadata: object = None,
        messages: object = None,
        temporary: bool = False,
    ) -> WorkspaceScope:
        profile = self.profile_for_session(
            metadata,
            channel=channel,
            session_key=session_key,
            message_metadata=message_metadata,
            messages=messages,
        )
        return self._snapshot(
            profile,
            channel=channel,
            temporary=temporary,
            include_memory=True,
        ).workspace_scope

    def resolve_for_turn(
        self,
        metadata: object,
        *,
        channel: str | None = None,
        session_key: str | None = None,
        message_metadata: object = None,
        messages: object = None,
        temporary: bool = False,
        include_memory: bool = True,
        include_persona: bool = True,
    ) -> BotTurnBinding:
        profile = self.profile_for_session(
            metadata,
            channel=channel,
            session_key=session_key,
            message_metadata=message_metadata,
            messages=messages,
        )
        return self._snapshot(
            profile,
            channel=channel,
            temporary=temporary,
            include_memory=include_memory,
            include_persona=include_persona,
        )

    def session_is_external(self, channel: str | None) -> bool:
        return channel_base_name(channel) not in {self.scoped_channel, *_INTERNAL_CHANNELS}

    def bind_channel(self, channel: str, bot_id: str) -> None:
        bot_id = _normalise_bot_id(bot_id)
        self._profile_or_raise(bot_id)
        base = channel_base_name(channel) or channel
        self._channel_bindings[base] = bot_id

    def unbind_channel(self, channel: str) -> None:
        base = channel_base_name(channel) or channel
        self._channel_bindings.pop(base, None)

    def channel_binding(self, channel: str | None) -> str | None:
        if not channel:
            return None
        base = channel_base_name(channel) or channel
        if self._channel_binding_provider is not None:
            try:
                resolved = self._channel_binding_provider(base)
            except Exception:
                logger.exception("Could not resolve channel Bot binding for {}", base)
                resolved = None
            if isinstance(resolved, str) and resolved.strip():
                return resolved.strip()
        return self._channel_bindings.get(base) or self._channel_bindings.get(channel)

    def channel_bindings(self) -> dict[str, str]:
        return dict(self._channel_bindings)

    def deletion_snapshot(
        self,
        bot_id: str,
        *,
        session_keys: Iterable[str] = (),
    ) -> BotDeletionSnapshot:
        profile = self.get_profile(bot_id, include_deleted=True)
        bound = tuple(sorted(
            channel
            for channel, bound_id in self._channel_bindings.items()
            if bound_id == bot_id
        ))
        return BotDeletionSnapshot(
            bot_id=bot_id,
            profile=profile,
            bound_channels=bound,
            session_keys=tuple(session_keys),
        )

    def apply_session_identity(
        self,
        metadata: dict[str, Any],
        binding: BotTurnBinding,
        *,
        locked: bool,
        channel: str | None = None,
    ) -> None:
        apply_bot_identity(
            metadata,
            bot_id=binding.bot_id,
            bot_name=binding.bot_name,
            workspace_scope=binding.workspace_scope.metadata(),
            locked=locked,
            channel=channel,
        )


def migrate_bot_workspace(
    workspace: str | Path,
    *,
    default_access_mode: Literal["restricted", "full"] = "restricted",
) -> Any:
    """Run the foundation branch migration when that module is available."""
    try:
        from nanobot.bots import migrate_workspace
    except ModuleNotFoundError as exc:
        if exc.name != "nanobot.bots":
            raise
        logger.debug("Bot registry is not installed; using legacy workspace runtime")
        return None
    return migrate_workspace(
        Path(workspace).expanduser().resolve(strict=False),
        default_access_mode=default_access_mode,
    )


def make_bot_runtime_resolver(
    workspace: str | Path,
    *,
    registry: _BotRegistry | None = None,
    default_restrict_to_workspace: bool = True,
    **kwargs: Any,
) -> BotRuntimeResolver:
    """Build a resolver with a real registry when the foundation is present."""
    root = Path(workspace).expanduser().resolve(strict=False)
    if registry is None:
        try:
            from nanobot.bots import BotRegistry

            registry = BotRegistry(
                root,
                default_access_mode=default_access_mode(default_restrict_to_workspace),
            )
        except ModuleNotFoundError as exc:
            if exc.name != "nanobot.bots":
                raise
            registry = None
    return BotRuntimeResolver(
        root,
        registry=registry,
        default_restrict_to_workspace=default_restrict_to_workspace,
        **kwargs,
    )


async def run_dream_for_store(
    loop: Any,
    store: Any,
    *,
    commit_prefix: str,
    bot_id: str | None = None,
    global_memory: bool = False,
) -> Any:
    """Run one Dream target under the matching Bot scope.

    The Dream dependency owns prompt construction and commit finalization.  This
    adapter only supplies the immutable scope for the turn and bridges the old
    shared-store API while the scoped ``store=`` parameter is being landed.
    """
    from nanobot.agent.dream import run_dream
    from nanobot.agent.memory import MemoryStore

    parameters = inspect.signature(run_dream).parameters
    runtime = getattr(loop, "bot_runtime", None)

    async def _invoke() -> Any:
        kwargs: dict[str, Any] = {"commit_prefix": commit_prefix}
        if "store" in parameters:
            kwargs["store"] = store
        else:
            base_store = getattr(getattr(loop, "context", None), "memory", None)
            if store is not base_store:
                return None
        if "session_key" in parameters:
            kwargs["session_key"] = MemoryStore.dream_session_key()
        return await run_dream(loop, **kwargs)

    if runtime is None:
        return await _invoke()
    with runtime.dream_turn(
        bot_id=bot_id,
        global_memory=global_memory,
    ):
        return await _invoke()


__all__ = [
    "BOT_ID_METADATA_KEY",
    "BOT_ID_TRUSTED_METADATA_KEY",
    "BOT_LOCKED_METADATA_KEY",
    "BOT_NAME_SNAPSHOT_METADATA_KEY",
    "BotDeletionSnapshot",
    "BotLockedError",
    "BotProfileSnapshot",
    "BotRuntimeError",
    "BotRuntimeResolver",
    "BotSelectionError",
    "BotTurnBinding",
    "BotUnavailableError",
    "bot_turn_context",
    "current_bot_binding",
    "mark_trusted_bot_id",
    "make_bot_runtime_resolver",
    "migrate_bot_workspace",
    "run_dream_for_store",
    "trusted_bot_id_from_metadata",
]
