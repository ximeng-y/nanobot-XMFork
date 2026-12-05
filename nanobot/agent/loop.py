from __future__ import annotations

import asyncio
import dataclasses
import os
import time
import weakref
from collections.abc import Coroutine, Iterable, Mapping
from contextlib import AbstractContextManager, AsyncExitStack, ExitStack, nullcontext, suppress
from copy import deepcopy
from dataclasses import dataclass, field
from datetime import datetime
from enum import Enum, auto
from functools import partial
from pathlib import Path
from typing import TYPE_CHECKING, Any, Awaitable, Callable, Literal, TypeVar, cast

from loguru import logger

from nanobot.agent import context as agent_context
from nanobot.agent import model_presets as preset_helpers
from nanobot.agent.autocompact import AutoCompact
from nanobot.agent.bot_runtime import (
    BotLockedError,
    BotRuntimeError,
    BotRuntimeResolver,
    BotTurnBinding,
    bot_turn_context,
)
from nanobot.agent.context import ContextBuilder, TranscriptInput
from nanobot.agent.cron_turns import CronTurnCoordinator
from nanobot.agent.execution_policy import ExecutionControlError, ExecutionPolicy, ExecutionScope
from nanobot.agent.hook import AgentHook, AgentTurnHookFactory
from nanobot.agent.memory import Consolidator
from nanobot.agent.model_runtime import ModelRuntimeResolver
from nanobot.agent.pending_inputs import PendingInputs
from nanobot.agent.runner import AgentCheckpoint, AgentRunner, AgentRunResult, AgentRunSpec
from nanobot.agent.session_inbox import SessionExecutionClosedError, SessionInbox, SessionInboxes
from nanobot.agent.subagent import SubagentManager
from nanobot.agent.tools.context import (
    RequestContext,
    bind_request_context,
    request_context,
    reset_request_context,
)
from nanobot.agent.tools.exec_session import ExecSessionManager
from nanobot.agent.tools.file_state import FileStateStore, bind_file_states, reset_file_states
from nanobot.agent.tools.message import capture_message_deliveries
from nanobot.agent.tools.registry import ToolRegistry
from nanobot.agent.tools.runtime_control import AgentRuntimeControl
from nanobot.agent.turn_delivery import (
    TurnDelivery,
    TurnDeliveryFactory,
)
from nanobot.agent.turn_delivery import TurnRoute as TurnRoute
from nanobot.agent.turn_hooks import AgentTurnHookSpec, build_agent_turn_hook
from nanobot.bus.events import (
    INBOUND_META_MODEL_OPTIONS,
    INBOUND_META_RUNTIME_CONTROL,
    INBOUND_META_USER_SHELL,
    RUNTIME_CONTROL_SESSION_DISCARD,
    InboundMessage,
    OutboundMessage,
)
from nanobot.bus.outbound_events import (
    StreamDeltaEvent,
    StreamedResponseEvent,
    StreamEndEvent,
)
from nanobot.bus.queue import MessageBus
from nanobot.bus.runtime_events import SessionMemoryContributed
from nanobot.command import CommandContext, CommandRouter
from nanobot.command.builtin import register_core_commands
from nanobot.command.router import CommandExpansion, command_text
from nanobot.config.network import NetworkConfig
from nanobot.config.schema import AgentDefaults, ModelPresetConfig
from nanobot.events import NO_EVENTS, AgentEvent, EventSink
from nanobot.execution.files import exclude_file_paths
from nanobot.llm_usage.context import source_from_request
from nanobot.providers.base import LLMProvider, LLMUsage, ProviderConversationState
from nanobot.providers.factory import ProviderSnapshot
from nanobot.providers.model_options import ModelOptions
from nanobot.runtime_admission import RuntimeMaintenanceError
from nanobot.runtime_context import (
    RUNTIME_CONTEXT_HISTORY_META,
    RUNTIME_CONTEXT_MESSAGE_META,
    RuntimeContextBlock,
    RuntimeContextProvider,
    append_runtime_context,
    resolve_runtime_context,
    runtime_context_blocks_from_metadata,
)
from nanobot.security.workspace_access import (
    WORKSPACE_SCOPE_METADATA_KEY,
    WorkspaceScope,
    WorkspaceScopeResolver,
    bind_workspace_scope,
    reset_workspace_scope,
)
from nanobot.session import turn_continuation
from nanobot.session.automation_turns import automation_history_overrides
from nanobot.session.bot_identity import (
    BOT_LOCKED_METADATA_KEY,
    bot_id_from_metadata,
    bot_identity_is_locked,
    mark_trusted_bot_id,
    trusted_bot_id_from_metadata,
)
from nanobot.session.conversation import (
    CONVERSATION_OPERATION_META,
    CONVERSATION_REPLAY_NODE_META,
    CONVERSATION_REQUEST_DESCRIPTOR_META,
    sanitize_request_descriptor,
)
from nanobot.session.history_visibility import HIDDEN_HISTORY_META
from nanobot.session.image_attachments import persist_user_image_blocks
from nanobot.session.keys import channel_base_name, is_dream_session
from nanobot.session.manager import SESSION_CACHE_MAX_SIZE, Session, SessionManager, SessionPolicy
from nanobot.session.message_metadata import input_history_metadata, persisted_message
from nanobot.session.model_selection import (
    SESSION_MODEL_KEYS,
    SessionModelPreset,
)
from nanobot.session.recovery import (
    PENDING_FOLLOWUP_ID_KEY,
    RECOVERY_INBOUND_METADATA_KEY,
    REQUEST_ORIGIN_METADATA_KEY,
    RecoveryAdmission,
    RequestOrigin,
    pending_followups,
    request_origin_from_metadata,
    restore_pending_interruption,
    restore_runtime_checkpoint,
)
from nanobot.session.sqlite_store import SessionConflictError
from nanobot.session.state import SessionOperationQueueFullError
from nanobot.session.summary import (
    SUMMARY_CONTINUATION_TEXT,
    SessionSummary,
    SessionSummaryCheckpoint,
)
from nanobot.triggers.local_turns import LocalTriggerTurnCoordinator
from nanobot.utils.cancellation import shield_and_drain, task_is_cancelling
from nanobot.utils.document import reference_non_image_attachments
from nanobot.utils.helpers import image_placeholder_text
from nanobot.utils.llm_runtime import LLMRuntime
from nanobot.utils.progress_events import output_events
from nanobot.utils.runtime import (
    EMPTY_FINAL_RESPONSE_MESSAGE,
)

if TYPE_CHECKING:
    from nanobot.attachments.service import AttachmentService
    from nanobot.config.schema import (
        ChannelsConfig,
        Config,
        ToolsConfig,
    )
    from nanobot.cron.service import CronService
    from nanobot.triggers.local_store import LocalTriggerStore

_T = TypeVar("_T")
_SUBAGENT_PROVIDER_TASK_META = "subagent_provider_task_id"
_SUBAGENT_TERMINAL_WAIT_SECONDS = 300.0


def _prompt_scope_metadata(metadata: Mapping[str, Any]) -> dict[str, Any]:
    key = WORKSPACE_SCOPE_METADATA_KEY
    return {key: deepcopy(metadata[key])} if key in metadata else {}


class TurnKind(Enum):
    USER = auto()
    SYSTEM = auto()


@dataclass
class TurnContext:
    msg: InboundMessage
    session_key: str
    turn_id: str
    runtime: LLMRuntime | None
    kind: TurnKind
    delivery: TurnDelivery
    original_user_text: str | None = None
    session: Session | None = None

    history: list[dict[str, Any]] = field(default_factory=list)
    transcript_input: TranscriptInput | None = None
    provider_state: ProviderConversationState | None = field(default=None, repr=False)
    request_context: RequestContext | None = None
    runtime_context_blocks: list[RuntimeContextBlock] = field(default_factory=list)
    attributes: dict[str, Any] = field(default_factory=dict)

    final_content: str | None = None
    all_messages: list[dict[str, Any]] = field(default_factory=list)
    stop_reason: str = ""
    failure_error_kind: str | None = None
    streamed_content: bool = False

    input_persisted_early: bool = False
    save_skip: int = 0

    outbound: OutboundMessage | None = None
    suppress_response: bool = False

    events: EventSink = NO_EVENTS
    streaming: bool = False
    on_runtime_admitted: Callable[[LLMRuntime], Awaitable[None]] | None = None

    pending_queue: asyncio.Queue[InboundMessage] | None = None
    pending_summary: SessionSummary | None = None
    summary_checkpoint: SessionSummaryCheckpoint | None = None
    provider_compaction_applied: bool = False

    ephemeral: bool = False
    # SDK temporary turns use an isolated draft; gateway temporary chats retain owner state.
    commit_session: bool = True
    run_extra_hooks_for_ephemeral: bool = False
    hooks: list[AgentHook] = field(default_factory=list)
    hook_factories: list[AgentTurnHookFactory] = field(default_factory=list)
    tools: ToolRegistry | None = None
    bot: BotTurnBinding | None = None

    turn_wall_started_at: float = field(default_factory=time.time)
    run_started_at: float = field(init=False, repr=False)
    turn_latency_ms: int | None = None
    usage: LLMUsage | None = None

    def require_runtime(self) -> LLMRuntime:
        """Return the runtime established by the BUILD stage."""
        if self.runtime is None:
            raise RuntimeError("turn runtime is not initialized; BUILD must run before this stage")
        return self.runtime

    def require_session(self) -> Session:
        """Return the session established by the RESTORE stage."""
        if self.session is None:
            raise RuntimeError("turn session is not initialized; RESTORE must run before this stage")
        return self.session


class AgentLoop:
    """
    The agent loop is the core processing engine.

    It:
    1. Receives messages from the bus
    2. Builds context with history, memory, skills
    3. Calls the LLM
    4. Executes tool calls
    5. Sends responses back
    """

    @property
    def tool_names(self) -> list[str]:
        return self.tools.tool_names

    @property
    def provider(self) -> LLMProvider:
        """Provider selected for future turn admissions."""
        return self.runtime_resolver.runtime.provider

    @property
    def model(self) -> str:
        """Model selected for future turn admissions."""
        return self.runtime_resolver.runtime.model

    @property
    def context_window_tokens(self) -> int:
        """Context limit selected for future turn admissions."""
        return self.runtime_resolver.runtime.context_window_tokens

    @property
    def model_presets(self) -> Mapping[str, ModelPresetConfig]:
        """Configured model presets exposed for selection and display."""
        return self.runtime_resolver.model_presets

    @property
    def model_preset(self) -> str | None:
        return self.runtime_resolver.model_preset

    @model_preset.setter
    def model_preset(self, name: str | None) -> None:
        self.set_model_preset(name)

    def llm_runtime(self) -> LLMRuntime:
        """Resolve the immutable default used to admit the next turn."""
        previous = self.runtime_resolver.runtime
        runtime = self.runtime_resolver.admit()
        if (
            runtime.model != previous.model
            or runtime.model_preset != previous.model_preset
            or runtime.snapshot_signature != previous.snapshot_signature
        ):
            self._publish_runtime_selection(runtime)
        return runtime

    def dream_runtime(self) -> LLMRuntime | None:
        """Resolve Dream's model selection without changing the primary default."""
        self._refresh_background_model_selection()
        if self.dream_model_preset:
            return self.runtime_resolver.resolve_single_preset(self.dream_model_preset)
        return self.llm_runtime()

    def title_runtime(self, turn_runtime: LLMRuntime) -> LLMRuntime | None:
        """Resolve the title model after a WebUI turn has ended."""
        self._refresh_background_model_selection()
        if self.topic_model_mode == "current":
            return turn_runtime
        if self.topic_model_mode == "default":
            return self.llm_runtime()
        if self.topic_model_mode == "preset" and self.topic_model_preset:
            return self.runtime_resolver.resolve_single_preset(self.topic_model_preset)
        raise ValueError("invalid topic generation model selection")

    _RUNTIME_CHECKPOINT_KEY = "runtime_checkpoint"
    _PENDING_USER_TURN_KEY = "pending_user_turn"
    _PROVIDER_STATE_CHECKPOINT_VERSION_KEY = "provider_state_checkpoint_version"
    _PROVIDER_STATE_CHECKPOINT_VERSION = "v1"

    def __init__(
        self,
        bus: MessageBus,
        provider: LLMProvider,
        workspace: Path,
        model: str | None = None,
        max_iterations: int | None = None,
        max_concurrent_subagents: int | None = None,
        context_window_tokens: int | None = None,
        max_tool_result_chars: int | None = None,
        provider_retry_mode: str = "standard",
        cron_service: CronService | None = None,
        restrict_to_workspace: bool = False,
        session_manager: SessionManager | None = None,
        tool_registry: ToolRegistry | None = None,
        channels_config: ChannelsConfig | None = None,
        timezone: str | None = None,
        session_ttl_minutes: int = 0,
        hooks: list[AgentHook] | None = None,
        hook_factories: list[AgentTurnHookFactory] | None = None,
        disabled_skills: list[str] | None = None,
        tools_config: ToolsConfig | None = None,
        network_config: NetworkConfig | None = None,
        provider_snapshot_loader: Callable[..., ProviderSnapshot] | None = None,
        provider_signature: tuple[object, ...] | None = None,
        model_presets: dict[str, ModelPresetConfig] | None = None,
        preset_catalog_loader: preset_helpers.PresetCatalogLoader | None = None,
        model_preset: str | None = None,
        dream_model_preset: str | None = None,
        preset_snapshot_loader: preset_helpers.PresetSnapshotLoader | None = None,
        turn_delivery_factory: TurnDeliveryFactory | None = None,
        runtime_model_publisher: Callable[[str, str | None], None] | None = None,
        restart_mode: str = "auto",
        local_trigger_store: LocalTriggerStore | None = None,
        idle_compact_check_interval_seconds: int = 0,
        recovery_admission: RecoveryAdmission | None = None,
        attachment_service: AttachmentService | None = None,
        builtin_assembly: Callable[[SessionManager, MessageBus, ToolRegistry, CommandRouter], ExecutionPolicy] | None = None,
        topic_model_mode: Literal["current", "default", "preset"] = "current",
        topic_model_preset: str | None = None,
        background_model_loader: preset_helpers.BackgroundModelLoader | None = None,
        single_preset_snapshot_loader: preset_helpers.SinglePresetSnapshotLoader | None = None,
        bot_runtime: BotRuntimeResolver | None = None,
    ):
        from nanobot.config.schema import ToolsConfig

        _tc = tools_config or ToolsConfig()
        defaults = AgentDefaults()
        self.bus = bus
        self.execution_policy: ExecutionPolicy | None = None
        self._recovery_admission = recovery_admission
        if turn_delivery_factory is not None:
            if turn_delivery_factory.bus is not bus:
                raise ValueError("turn delivery factory must use the agent message bus")
            self.turn_delivery_factory = turn_delivery_factory
        else:
            self.turn_delivery_factory = TurnDeliveryFactory(bus)
        self.runtime_event_publisher = self.turn_delivery_factory.runtime_event_publisher
        self.channels_config = channels_config
        self.restart_mode = restart_mode
        self._runtime_model_publisher = runtime_model_publisher
        self.workspace = workspace
        initial_model = model or provider.get_default_model()
        self.max_iterations = (
            max_iterations if max_iterations is not None else defaults.max_tool_iterations
        )
        initial_context_window = (
            context_window_tokens
            if context_window_tokens is not None
            else defaults.context_window_tokens
        )
        configured_presets = model_presets or {}
        self.runtime_resolver = ModelRuntimeResolver(
            LLMRuntime.capture(
                provider,
                initial_model,
                context_window_tokens=initial_context_window,
                snapshot_signature=provider_signature,
            ),
            model_presets=configured_presets,
            preset_catalog_loader=preset_catalog_loader,
            configured_default_preset=model_preset,
            provider_snapshot_loader=provider_snapshot_loader,
            preset_snapshot_loader=preset_snapshot_loader,
            single_preset_snapshot_loader=single_preset_snapshot_loader,
        )
        self.dream_model_preset = dream_model_preset
        self.topic_model_mode = topic_model_mode
        self.topic_model_preset = topic_model_preset
        self._background_model_loader = background_model_loader
        self._background_model_refresh_required = False
        self.max_tool_result_chars = (
            max_tool_result_chars
            if max_tool_result_chars is not None
            else defaults.max_tool_result_chars
        )
        self.provider_retry_mode = provider_retry_mode
        self.tools_config = _tc
        self.network_config = network_config or NetworkConfig()
        self.web_config = _tc.web
        self.exec_config = _tc.exec
        self.cron_service = cron_service
        self.local_trigger_store = local_trigger_store
        self.attachment_service = attachment_service
        self.restrict_to_workspace = restrict_to_workspace
        self.workspace_scopes = WorkspaceScopeResolver(
            default_workspace=workspace,
            default_restrict_to_workspace=restrict_to_workspace,
        )
        self.bot_runtime = (
            bot_runtime
            if bot_runtime is not None and bot_runtime.enabled
            else None
        )
        self._start_time = time.time()
        self._extra_hooks: list[AgentHook] = hooks or []
        self._hook_factories: list[AgentTurnHookFactory] = hook_factories or []

        self.context = ContextBuilder(workspace, timezone=timezone, disabled_skills=disabled_skills)
        self.sessions = session_manager or SessionManager(workspace)
        # One file-read/write tracker per logical session. The tool registry is
        # shared by this loop, so tools resolve the active state via contextvars.
        self._file_state_store = FileStateStore(max_sessions=SESSION_CACHE_MAX_SIZE)
        # SessionManager owns every durable deletion entrypoint, including the
        # WebUI and fork rollback paths.  Observe that boundary once instead of
        # duplicating cleanup in each consumer.
        self.sessions.set_delete_observer(self._file_state_store.discard)
        self.tools = tool_registry if tool_registry is not None else ToolRegistry()
        self._exec_session_manager = ExecSessionManager()
        self.runner = AgentRunner()
        assert self.context.memory is not None
        self.consolidator = Consolidator(
            store=self.context.memory,
            sessions=self.sessions,
            build_messages=self._build_compaction_messages,
            get_tool_definitions=self.tools.get_definitions,
            resolve_prompt_context=self._resolve_persisted_prompt_context,
            archive_targets=(
                self._archive_targets_for_session if self.bot_runtime is not None else None
            ),
            on_memory_contributed=self._publish_session_memory_contributed,
        )
        self.subagents = SubagentManager(
            workspace=workspace,
            bus=bus,
            tools_config=_tc,
            network_config=self.network_config,
            max_tool_result_chars=self.max_tool_result_chars,
            restrict_to_workspace=restrict_to_workspace,
            disabled_skills=disabled_skills,
            max_iterations=self.max_iterations,
            max_concurrent_subagents=max_concurrent_subagents,
            consolidator=self.consolidator,
            session_manager=self.sessions,
        )
        self._running = False
        self._runtime_context_providers: list[RuntimeContextProvider] = []
        self._active_tasks: dict[str, set[asyncio.Task[Any]]] = {}
        self._background_tasks: set[asyncio.Task[Any]] = set()
        self._close_lock = asyncio.Lock()
        self._session_locks: weakref.WeakValueDictionary[str, asyncio.Lock] = (
            weakref.WeakValueDictionary()
        )
        # A queue is installed before its single session worker is scheduled.
        # It remains the only admission path until that worker atomically
        # observes the queue empty and removes it.
        self._pending_queues = SessionInboxes()
        self._preserve_inflight_turns_on_shutdown = False
        self._cron_turns = CronTurnCoordinator(enqueue=self._enqueue_session_message)
        self._local_trigger_turns = LocalTriggerTurnCoordinator(enqueue=self._enqueue_session_message)
        self._automation_turn_coordinators = (
            self._cron_turns,
            self._local_trigger_turns,
        )
        # NANOBOT_MAX_CONCURRENT_REQUESTS: unset or <=0 means unlimited.
        _max = int(os.environ.get("NANOBOT_MAX_CONCURRENT_REQUESTS", "0"))
        self._concurrency_gate: asyncio.Semaphore | None = (
            asyncio.Semaphore(_max) if _max > 0 else None
        )
        self.auto_compact = AutoCompact(
            sessions=self.sessions,
            consolidator=self.consolidator,
            session_ttl_minutes=session_ttl_minutes,
            bind_events=self._idle_events,
            session_lock=self._get_session_lock,
        )
        self._idle_compact_check_interval_s = idle_compact_check_interval_seconds
        self._next_idle_compact_check_at = time.monotonic()
        self._idle_compact_check_running = False
        if model_preset:
            self.set_model_preset(model_preset, publish_update=False)
        self.commands = CommandRouter()
        register_core_commands(self.commands)
        if builtin_assembly is not None:
            self.execution_policy = builtin_assembly(self.sessions, self.bus, self.tools, self.commands)
        self._register_default_tools(provider_snapshot_loader=provider_snapshot_loader)

    def _archive_targets_for_session(
        self,
        session_key: str,
        metadata: Mapping[str, Any] | None = None,
    ) -> tuple[Any, ...]:
        """Resolve archive stores at the consolidation boundary, not at startup."""
        if self.bot_runtime is None or is_dream_session(session_key):
            return ()
        session = self.sessions.state.peek_header(session_key)
        if session is None or not session.policy.persist:
            return ()
        return self.bot_runtime.archive_targets_for_session(
            session_key, metadata if metadata is not None else session.metadata,
        )

    def _resolve_persisted_prompt_context(
        self,
        session: Session,
    ) -> tuple[str | None, Path]:
        """Restore the Bot prompt workspace when no inbound message is available."""
        channel = channel_base_name(session.key)
        if self.bot_runtime is not None:
            try:
                binding = self.bot_runtime.latest_binding_for_session(
                    session.metadata,
                    channel=channel,
                    session_key=session.key,
                    messages=session.messages,
                    include_memory=True,
                )
                return channel, binding.bot_dir
            except BotRuntimeError:
                logger.warning(
                    "Persisted session {} no longer resolves to an active Bot; "
                    "using the shared maintenance scope",
                    session.key,
                )
        scope = self.workspace_scopes.for_turn(
            channel=channel,
            message_metadata=None,
            session_metadata=session.metadata,
        )
        return channel, scope.project_path

    @classmethod
    def from_config(
        cls,
        config: Config,
        bus: MessageBus | None = None,
        *,
        tool_registry: ToolRegistry,
        **extra: Any,
    ) -> AgentLoop:
        """Create an AgentLoop from config with the common parameter set.

        The tool registry is caller-owned so application composition can share
        it with infrastructure such as an ``MCPProvider``.

        Extra keyword arguments are forwarded to ``AgentLoop.__init__``,
        allowing callers to override or extend the standard config-derived
        parameters (e.g. ``cron_service``, ``session_manager``).
        """
        from nanobot.providers.factory import make_provider

        if bus is None:
            bus = MessageBus()
        defaults = config.agents.defaults
        if "session_manager" not in extra:
            data_dir = config.runtime_data_dir
            extra["session_manager"] = SessionManager(
                config.workspace_path,
                sessions_root=data_dir / "sessions" if data_dir is not None else None,
            )
        if "attachment_service" not in extra and config.runtime_data_dir is not None:
            from nanobot.attachments.runtime import get_attachment_service

            extra["attachment_service"] = get_attachment_service(
                data_dir=config.runtime_data_dir,
                sessions_root=config.runtime_data_dir / "sessions",
                config=config.attachments,
            )
        provider = extra.pop("provider", None) or make_provider(config)
        resolved = config.resolve_preset()
        model = extra.pop("model", None) or resolved.model
        context_window_tokens = extra.pop("context_window_tokens", None) or resolved.context_window_tokens
        provider_snapshot_loader = extra.pop("provider_snapshot_loader", None)
        preset_snapshot_loader = extra.pop("preset_snapshot_loader", None) or preset_helpers.make_preset_snapshot_loader(
            config,
            provider_snapshot_loader,
        )
        single_preset_snapshot_loader = (
            extra.pop("single_preset_snapshot_loader", None)
            or preset_helpers.make_single_preset_snapshot_loader(
                config,
                provider_snapshot_loader,
            )
        )
        return cls(
            bus=bus,
            provider=provider,
            workspace=config.workspace_path,
            model=model,
            max_iterations=defaults.max_tool_iterations,
            max_concurrent_subagents=defaults.max_concurrent_subagents,
            context_window_tokens=context_window_tokens,
            max_tool_result_chars=defaults.max_tool_result_chars,
            provider_retry_mode=defaults.provider_retry_mode,
            restrict_to_workspace=config.tools.restrict_to_workspace,
            channels_config=config.channels,
            timezone=defaults.timezone,
            disabled_skills=defaults.disabled_skills,
            session_ttl_minutes=defaults.session_ttl_minutes,
            idle_compact_check_interval_seconds=defaults.idle_compact_check_interval_seconds,
            tools_config=config.tools,
            network_config=config.network,
            model_presets=preset_helpers.configured_model_presets(config),
            model_preset=defaults.model_preset,
            dream_model_preset=defaults.dream.model_override,
            topic_model_mode=defaults.topic_generation.model_mode,
            topic_model_preset=defaults.topic_generation.model_preset,
            restart_mode=config.gateway.restart_mode,
            provider_snapshot_loader=provider_snapshot_loader,
            preset_snapshot_loader=preset_snapshot_loader,
            single_preset_snapshot_loader=single_preset_snapshot_loader,
            tool_registry=tool_registry,
            **extra,
        )

    def _sync_subagent_runtime_limits(self) -> None:
        self.subagents.max_iterations = self.max_iterations

    def set_runtime_max_iterations(self, value: int) -> None:
        self.max_iterations = value
        self._sync_subagent_runtime_limits()

    def invalidate_runtime_config(self) -> None:
        """Invalidate runtime config for lazy refresh at the next admission."""
        self.runtime_resolver.invalidate()
        self._background_model_refresh_required = True

    def refresh_runtime_config(self) -> LLMRuntime:
        """Refresh runtime config now and publish the canonical selection."""
        self.invalidate_runtime_config()
        self._refresh_background_model_selection()
        runtime = self.runtime_resolver.admit()
        self._publish_runtime_selection(runtime)
        return runtime

    def _refresh_background_model_selection(self) -> None:
        if not self._background_model_refresh_required:
            return
        if self._background_model_loader is not None:
            selection = self._background_model_loader()
            self.dream_model_preset = selection.dream_model_preset
            self.topic_model_mode = selection.topic_model_mode
            self.topic_model_preset = selection.topic_model_preset
        self._background_model_refresh_required = False

    def _context_for_bot(self, ctx: TurnContext) -> ContextBuilder:
        """Return the immutable prompt builder captured for this turn."""
        if ctx.bot is not None and ctx.bot.context_builder is not None:
            return cast(ContextBuilder, ctx.bot.context_builder)
        return self.context

    def _effective_turn_scope(
        self,
        ctx: TurnContext,
    ) -> WorkspaceScope:
        if ctx.bot is not None:
            return ctx.bot.workspace_scope
        return self.workspace_scopes.default()

    def _capture_bot_binding(
        self,
        *,
        session: Session,
        msg: InboundMessage,
        session_key: str,
        ephemeral: bool,
    ) -> BotTurnBinding | None:
        if self.bot_runtime is None:
            return None
        if is_dream_session(session_key):
            dream_binding = self.bot_runtime.current_dream_binding()
            if dream_binding is not None:
                return dream_binding
        # ``allow_memory`` is an internal Dream import escape hatch. User-facing
        # temporary chats must always stay ephemeral, even if a caller sets it.
        temporary = bool(
            ephemeral
            and not (is_dream_session(session_key) and session.policy.allow_memory)
        )
        include_memory = bool(session.effective_include_memory and not temporary)
        return self.bot_runtime.resolve_for_turn(
            session.metadata,
            channel=msg.channel,
            session_key=session_key,
            message_metadata=msg.metadata,
            messages=session.messages,
            temporary=temporary,
            include_memory=include_memory,
            include_persona=session.policy.include_persona,
        )

    async def _persist_bot_header(
        self,
        *,
        session: Session,
        binding: BotTurnBinding,
        channel: str,
        external: bool,
    ) -> None:
        """Persist the non-transcript identity header without locking a draft."""
        assert self.bot_runtime is not None
        locked = not external and bot_identity_is_locked(session.metadata, session.messages)
        self.bot_runtime.apply_session_identity(
            session.metadata,
            binding,
            locked=locked,
            channel=channel,
        )
        if not session.policy.persist or not session.persisted:
            return
        updates = {
            key: value
            for key, value in session.metadata.items()
            if key in {
                "bot_id",
                "bot_name_snapshot",
                "workspace_scope",
                BOT_LOCKED_METADATA_KEY,
                "_nanobot_bot_channel",
            }
        }
        try:
            await self.sessions.state.update_metadata(
                session.key,
                updates,
                expected_generation=session.generation,
            )
        except Exception:
            # A session header is an optimization for commands; the first
            # user-message commit remains the durable lock boundary.
            logger.exception("Could not persist Bot identity header for {}", session.key)

    async def _bot_binding_for_message(
        self,
        msg: InboundMessage,
        session_key: str,
    ) -> BotTurnBinding | None:
        """Resolve the same Bot identity for commands handled outside a turn."""
        if self.bot_runtime is None:
            return None
        session = self.sessions.state.peek_header(session_key)
        if session is None:
            session = await self.sessions.state.read(session_key)
        if session is None:
            return self.bot_runtime.resolve_for_turn(
                {},
                channel=msg.channel,
                session_key=session_key,
                message_metadata=msg.metadata,
                temporary=True,
            )
        return self._capture_bot_binding(
            session=session,
            msg=msg,
            session_key=session_key,
            ephemeral=not session.policy.persist,
        )

    def _resolve_session_runtime(
        self,
        session: Session,
        name: str | None,
        *,
        recover_removed: bool,
    ) -> LLMRuntime | None:
        if name is None:
            return self.llm_runtime()
        try:
            return self.runtime_resolver.resolve_preset(name)
        except KeyError:
            if not recover_removed or name in self.runtime_resolver.model_presets:
                raise
            logger.warning(
                "Session '{}' references removed model preset '{}'; falling back to default",
                session.key,
                name,
            )
            for key in SESSION_MODEL_KEYS:
                session.metadata.pop(key, None)
            return None

    async def runtime_for_session(
        self,
        session: Session,
        *,
        recover_removed: bool = True,
        input_metadata: Mapping[str, Any] | None = None,
        bot: BotTurnBinding | None = None,
    ) -> LLMRuntime:
        """Capture this input's choices independently of later session updates."""
        selection = SessionModelPreset.from_metadata(session.metadata)
        desired_preset = selection.base_preset
        bot_fallback = (
            bot.default_model_preset
            if bot is not None and bot.default_model_preset and not bot.default_model_missing
            else None
        )
        if desired_preset is None:
            desired_preset = bot_fallback
        try:
            runtime = (
                self.runtime_resolver.resolve_preset(desired_preset)
                if desired_preset is not None
                else self.llm_runtime()
            )
        except KeyError:
            if not recover_removed or desired_preset in self.runtime_resolver.model_presets:
                raise
            logger.warning(
                "Session '{}' references removed model preset '{}'; falling back{}",
                session.key,
                desired_preset,
                " to the Bot default" if bot_fallback else " to the global default",
            )
            if selection.base_preset is not None:
                for key in SESSION_MODEL_KEYS:
                    session.metadata.pop(key, None)
                await self.sessions.state.update_metadata(
                    session.key,
                    {},
                    remove=SESSION_MODEL_KEYS,
                    expected_generation=session.generation,
                )
            runtime = (
                self.runtime_resolver.resolve_preset(bot_fallback)
                if bot_fallback is not None
                else self.llm_runtime()
            )
        if desired_preset is None and bot is not None and bot.default_model_missing:
            logger.warning(
                "Bot '{}' references missing model preset '{}'; using the global default",
                bot.bot_id,
                bot.default_model_preset,
            )
        options = (
            ModelOptions.parse(input_metadata[INBOUND_META_MODEL_OPTIONS])
            if input_metadata is not None and INBOUND_META_MODEL_OPTIONS in input_metadata
            else selection.overrides
        )
        return self.runtime_resolver.apply_model_options(runtime, options)

    async def runtime_for_descriptor(
        self,
        session: Session,
        descriptor: Mapping[str, Any],
    ) -> LLMRuntime:
        """Restore a saved non-secret request selection without changing defaults."""
        preset = descriptor.get("preset")
        runtime = (
            self.runtime_resolver.resolve_preset(preset)
            if isinstance(preset, str) and preset
            else self.llm_runtime()
        )
        model = descriptor.get("model")
        if isinstance(model, str) and model and model != runtime.model:
            runtime = dataclasses.replace(runtime, model=model)
        provider = descriptor.get("provider")
        if (
            isinstance(provider, str)
            and provider
            and provider != getattr(runtime.provider, "provider_name", None)
        ):
            raise ValueError(
                "the configured model connection no longer matches this message"
            )
        options = descriptor.get("model_options")
        if isinstance(options, Mapping):
            runtime = self.runtime_resolver.apply_model_options(
                runtime,
                ModelOptions.parse(cast(Mapping[str, Any], options)),
            )
        generation = descriptor.get("generation")
        if isinstance(generation, Mapping):
            generation = cast(Mapping[str, Any], generation)
            temperature = generation.get("temperature")
            max_tokens = generation.get("max_tokens")
            reasoning_effort = generation.get("reasoning_effort")
            runtime = runtime.with_generation_overrides(
                temperature=float(temperature) if isinstance(temperature, (int, float)) else None,
                max_tokens=int(max_tokens) if isinstance(max_tokens, int) else None,
                reasoning_effort=(
                    str(reasoning_effort)
                    if isinstance(reasoning_effort, str)
                    else None
                ),
            )
        context_window = descriptor.get("context_window")
        if isinstance(context_window, int) and context_window > 0:
            runtime = dataclasses.replace(
                runtime,
                context_window_tokens=context_window,
            )
        return runtime

    async def set_session_model_preset(
        self,
        session_key: str,
        name: str,
    ) -> LLMRuntime:
        """Validate and persist one session's preset selection without blocking."""
        runtime = self.runtime_resolver.resolve_preset(name)
        await self.sessions.state.update_metadata(
            session_key,
            SessionModelPreset(runtime.model_preset).metadata_update(),
            remove=SESSION_MODEL_KEYS,
            create_if_missing=True,
        )
        return runtime

    def _publish_runtime_selection(
        self,
        runtime: LLMRuntime,
        *,
        publish_update: bool = True,
    ) -> None:
        if not publish_update:
            return
        if self._runtime_model_publisher is not None:
            self._runtime_model_publisher(runtime.model, runtime.model_preset)
        self.runtime_event_publisher.runtime_model_changed(
            runtime.model,
            runtime.model_preset,
        )

    def set_model_preset(
        self,
        name: str | None,
        *,
        publish_update: bool = True,
    ) -> LLMRuntime:
        """Select a named default runtime for future turns."""
        old_model = self.model
        runtime = self.runtime_resolver.select_preset(name)
        self._publish_runtime_selection(runtime, publish_update=publish_update)
        logger.info(
            "Runtime model switched for next turn: {} -> {}",
            old_model,
            runtime.model,
        )
        return runtime

    def set_runtime_model(self, model: str) -> LLMRuntime:
        """Select a model on the current provider for future turns."""
        return self.runtime_resolver.select_model(model)

    def set_runtime_context_window(self, context_window_tokens: int) -> LLMRuntime:
        """Select a context limit for future turns."""
        return self.runtime_resolver.select_context_window(context_window_tokens)

    def _register_default_tools(
        self,
        *,
        provider_snapshot_loader: Callable[..., ProviderSnapshot] | None,
    ) -> None:
        from nanobot.agent.tools.context import ToolContext
        from nanobot.agent.tools.loader import ToolLoader
        from nanobot.agent.tools.session_messages import session_message_runtime_context

        self.register_runtime_context_provider(session_message_runtime_context)
        runtime_control = AgentRuntimeControl(self)
        self.register_runtime_context_provider(runtime_control.workspace_context)
        self.register_runtime_context_provider(
            partial(turn_continuation.iteration_limit_context, self.sessions.state),
        )
        ctx = ToolContext(
            config=self.tools_config,
            network=self.network_config,
            workspace=str(self.workspace),
            bus=self.bus,
            subagent_manager=self.subagents,
            cron_service=self.cron_service,
            exec_session_manager=self._exec_session_manager,
            sessions=self.sessions,
            attachment_service=self.attachment_service,
            provider_snapshot_loader=provider_snapshot_loader,
            timezone=self.context.timezone or "UTC",
            workspace_sandbox=self.workspace_scopes.sandbox_status,
            runtime_control=runtime_control,
        )
        loader = ToolLoader()
        registered = loader.load(ctx, self.tools)

        logger.info("Registered {} tools: {}", len(registered), registered)

    def _build_compaction_messages(
        self,
        *,
        history: list[dict[str, Any]],
        current_message: str | None,
        channel: str | None = None,
        session_summary: SessionSummary | None = None,
        workspace: Path | None = None,
        include_memory: bool = True,
    ) -> list[dict[str, Any]]:
        context = None
        if self.bot_runtime is not None:
            if workspace is not None:
                context = self.bot_runtime.context_for_workspace(workspace)
            else:
                binding = self.bot_runtime.current_turn_binding()
                context = binding.context_builder if binding is not None else None
        return (context or self.context).build_messages(
            history=history,
            current_message=current_message,
            channel=channel,
            session_summary=session_summary,
            workspace=workspace,
            include_memory=include_memory,
            has_cron=self.tools.has("cron"),
        )

    def _publish_session_memory_contributed(self, session_key: str) -> None:
        self.bus.publish_nowait(SessionMemoryContributed(session_key=session_key))

    def register_runtime_context_provider(
        self,
        provider: RuntimeContextProvider,
    ) -> Callable[[], None]:
        """Register a per-turn context provider and return an unsubscribe callback."""
        if provider in self._runtime_context_providers:
            return lambda: None
        self._runtime_context_providers.append(provider)

        def _unsubscribe() -> None:
            with suppress(ValueError):
                self._runtime_context_providers.remove(provider)

        return _unsubscribe

    async def submit_cron_turn(self, msg: InboundMessage) -> OutboundMessage | None:
        return await self._cron_turns.submit(msg)

    async def submit_local_trigger_turn(self, msg: InboundMessage) -> OutboundMessage | None:
        return await self._local_trigger_turns.submit(msg)

    def pending_cron_job_ids_for_session(self, session_key: str) -> set[str]:
        inbox = self._pending_queues.get(session_key)
        return self._cron_turns.pending_job_ids_for_session(session_key, inbox.deferred if inbox else ())

    def pending_local_trigger_ids_for_session(self, session_key: str) -> set[str]:
        inbox = self._pending_queues.get(session_key)
        return self._local_trigger_turns.pending_trigger_ids_for_session(
            session_key, inbox.deferred if inbox else (),
        )

    async def _persist_user_message_early(
        self,
        msg: InboundMessage,
        session: Session,
        runtime_context_blocks: list[RuntimeContextBlock] | None = None,
        bot: BotTurnBinding | None = None,
        **kwargs: Any,
    ) -> bool:
        if not turn_continuation.should_persist_user_message(msg.metadata):
            return False
        media_paths = [
            path
            for path in (msg.media or [])
            if isinstance(cast(object, path), str) and path
        ]
        content_value = cast(object, msg.content)
        has_text = isinstance(content_value, str) and content_value.strip()
        if has_text or media_paths or runtime_context_blocks:
            if bot is not None and self.bot_runtime is not None:
                external = self.bot_runtime.session_is_external(msg.channel)
                self.bot_runtime.apply_session_identity(
                    session.metadata,
                    bot,
                    locked=not external and not bot.temporary,
                    channel=msg.channel,
                )
            extra = input_history_metadata(msg) | ({"media": list(media_paths)} if media_paths else {}) | agent_context.session_extra(msg.metadata)
            extra.update(kwargs)
            if HIDDEN_HISTORY_META in msg.metadata:
                extra[HIDDEN_HISTORY_META] = msg.metadata[HIDDEN_HISTORY_META]
            text = content_value if isinstance(content_value, str) else ""
            text_override, automation_extra = automation_history_overrides(msg.metadata)
            if text_override is not None:
                text = text_override
            extra.update(automation_extra)
            user_content = await self.runner.prepare_prompt(
                (
                    cast(ContextBuilder, bot.context_builder).build_user_content
                    if bot is not None and bot.context_builder is not None
                    else self.context.build_user_content
                ),
                text,
                image_paths=media_paths,
            ) if media_paths else text
            if isinstance(user_content, list) and session.policy.persist:
                user_content = await shield_and_drain(asyncio.to_thread(
                    persist_user_image_blocks,
                    user_content,
                    session_key=session.key,
                    attachment_service=self.attachment_service,
                ))
            content, runtime_context_meta = append_runtime_context(user_content, runtime_context_blocks or ())
            if runtime_context_meta is not None:
                extra[RUNTIME_CONTEXT_HISTORY_META] = runtime_context_meta
            if INBOUND_META_MODEL_OPTIONS in msg.metadata:
                # Save choices with their input, in the same order as preset commands.
                selection = SessionModelPreset.from_metadata(session.metadata)
                for key in SESSION_MODEL_KEYS:
                    session.metadata.pop(key, None)
                session.metadata.update(SessionModelPreset(
                    selection.base_preset, ModelOptions.parse(msg.metadata[INBOUND_META_MODEL_OPTIONS]),
                ).metadata_update())
            session.add_message("user", content, **extra)
            self._mark_pending_user_turn(session)
            followup_id = msg.metadata.get(PENDING_FOLLOWUP_ID_KEY)
            if isinstance(followup_id, str) and followup_id:
                session.consumed_followup_ids |= {followup_id}
            await self.sessions.state.prepare_input(session)
            return True
        return False

    def _build_transcript_input(self, ctx: TurnContext) -> TranscriptInput:
        assert ctx.session is not None
        return TranscriptInput(
            history=ctx.history,
            current_message=ctx.msg.content,
            media=ctx.msg.media if ctx.kind is TurnKind.USER else None,
            session_summary=ctx.pending_summary,
            runtime_context_blocks=ctx.runtime_context_blocks,
            input_metadata=(
                None
                if turn_continuation.internal_continuation_inbound(ctx.msg.metadata)
                else input_history_metadata(ctx.msg)
            ),
        )

    async def _request_context_for_turn(self, ctx: TurnContext) -> RequestContext:
        assert ctx.session is not None
        origin: RequestOrigin = {
            "message_id": ctx.msg.metadata.get("message_id"),
            "turn_id": ctx.delivery.route.turn_id or ctx.turn_id,
        }
        if turn_continuation.internal_continuation_inbound(ctx.msg.metadata):
            origin = request_origin_from_metadata(ctx.msg.metadata) or origin
        if origin != request_origin_from_metadata(ctx.session.metadata):
            ctx.session.metadata[REQUEST_ORIGIN_METADATA_KEY] = origin
            if ctx.original_user_text is None:
                # No new user row will persist this turn's owner before execution.
                await self.sessions.state.update_metadata(
                    ctx.session.key,
                    {REQUEST_ORIGIN_METADATA_KEY: origin},
                    expected_generation=ctx.session.generation,
                )
        scope = (
            ctx.bot.workspace_scope
            if ctx.bot is not None
            else await self.runner.prepare_prompt(
                self.workspace_scopes.for_turn,
                channel=ctx.delivery.route.channel,
                message_metadata=_prompt_scope_metadata(ctx.msg.metadata),
                session_metadata=_prompt_scope_metadata(ctx.session.metadata),
            )
        )
        return RequestContext(
            channel=ctx.delivery.route.channel,
            chat_id=ctx.delivery.route.chat_id,
            message_id=origin["message_id"],
            session_key=ctx.session_key,
            session_generation=ctx.session.generation,
            original_user_text=ctx.original_user_text,
            runtime=ctx.runtime,
            metadata=dict(ctx.msg.metadata or {}),
            attributes=dict(ctx.attributes),
            sender_id=ctx.msg.sender_id,
            turn_id=origin["turn_id"],
            workspace=scope.project_path,
            workspace_scope=scope,
            bot_id=ctx.bot.bot_id if ctx.bot is not None else None,
            bot_name=ctx.bot.bot_name if ctx.bot is not None else None,
            log_content=ctx.session.policy.log_content and not ctx.ephemeral,
            persist_session=ctx.session.policy.persist and not ctx.ephemeral,
            can_receive_background_results=self._running,
        )

    async def _resolve_runtime_context_for_turn(
        self,
        ctx: TurnContext,
    ) -> list[RuntimeContextBlock]:
        assert ctx.request_context is not None and ctx.session is not None
        return await self._resolve_runtime_context_for_request(
            ctx.request_context,
            ctx.tools if ctx.tools is not None else self.tools,
            include_memory=(
                ctx.session.effective_include_memory
                and (ctx.bot is None or ctx.bot.include_memory)
            ),
            context=self._context_for_bot(ctx),
        )

    async def _resolve_runtime_context_for_request(
        self,
        request: RequestContext,
        tools: ToolRegistry,
        *,
        include_memory: bool,
        context: ContextBuilder | None = None,
    ) -> list[RuntimeContextBlock]:
        with request_context(request):
            providers = [
                *tools.get_runtime_context_providers(),
                *self._runtime_context_providers,
            ]
            blocks = runtime_context_blocks_from_metadata(request.metadata)
            blocks.extend(await resolve_runtime_context(providers, request))
        text = request.original_user_text or ""
        prompt_context = context or self.context
        skill_context = (
            await self.runner.prepare_prompt(
                prompt_context.build_explicit_skill_context, text,
                include_memory=include_memory, has_cron=tools.has("cron"),
            )
            if "$" in text else None
        )
        if skill_context is not None and skill_context not in blocks:
            blocks.append(skill_context)
        return blocks

    async def _prepare_command_expansion(
        self, ctx: CommandContext, result: CommandExpansion,
    ) -> InboundMessage | OutboundMessage:
        session = ctx.session
        if session is None:
            if ctx.msg.require_existing_session or ctx.msg.session_generation is not None:
                session = await self.sessions.state.read(ctx.key)
                if session is None:
                    raise SessionConflictError("command session no longer exists")
            else:
                session = await self.sessions.state.get(ctx.key)
        if ctx.msg.session_generation is not None and session.generation != ctx.msg.session_generation:
            raise SessionConflictError("command belongs to a replaced session")
        if result.temporary_session_error is not None and not session.policy.persist:
            return OutboundMessage(
                channel=ctx.msg.channel,
                chat_id=ctx.msg.chat_id,
                content=result.temporary_session_error,
                metadata={**dict(ctx.msg.metadata or {}), "render_as": "text"},
            )
        session.add_message("user", ctx.msg.content, _command=True, media=list(ctx.msg.media))
        await self.sessions.state.prepare_input(session)
        return result.message

    async def _dispatch_command_inline(
        self,
        msg: InboundMessage,
        raw: str,
        dispatch_fn: Callable[
            [CommandContext], Awaitable[CommandExpansion | InboundMessage | OutboundMessage | None],
        ],
    ) -> None:
        if self.commands.requires_session_queue(raw):
            await self._enqueue_session_message(msg)
            return

        async def dispatch_and_publish() -> None:
            _, automation_metadata = automation_history_overrides(msg.metadata)
            bot = await self._bot_binding_for_message(msg, msg.session_key)
            ctx = CommandContext(
                msg=msg, session=None, key=msg.session_key, raw=raw, loop=self,
                is_user_turn=(
                    msg.is_user_input and msg.channel != "system"
                    and msg.sender_id != "subagent" and not automation_metadata
                    and not turn_continuation.internal_continuation_inbound(msg.metadata)
                ),
                bot=bot,
            )
            result = await dispatch_fn(ctx)
            if isinstance(result, CommandExpansion):
                result = await self._prepare_command_expansion(ctx, result)
            if isinstance(result, InboundMessage):
                await self._enqueue_session_message(result)
            elif result is not None:
                await self.bus.publish_outbound(result)

        # A shell command may run for up to the configured exec timeout. Keep
        # the inbound consumer responsive when it runs beside an active turn.
        if (msg.metadata or {}).get(INBOUND_META_USER_SHELL) is True:
            self.schedule_background(dispatch_and_publish())
            return
        await dispatch_and_publish()

    def _track_active_task(self, key: str, task: asyncio.Task[Any]) -> None:
        tasks = self._active_tasks.setdefault(key, set())
        tasks.add(task)
        task.add_done_callback(partial(self._active_task_done, key, tasks))

    def _active_task_done(
        self,
        key: str,
        tasks: set[asyncio.Task[Any]],
        task: asyncio.Task[Any],
    ) -> None:
        tasks.discard(task)
        if not tasks and self._active_tasks.get(key) is tasks:
            self._active_tasks.pop(key, None)

    @staticmethod
    def _request_worker_cancellation(tasks: Iterable[asyncio.Task[Any]]) -> int:
        # A cancelling worker still owns its cleanup. Another controller should
        # join it instead of interrupting that cleanup with a second cancel().
        return sum(1 for task in tasks if not task.done() and not task.cancelling() and task.cancel())

    async def _cancel_active_tasks(self, key: str) -> int:
        with self._pending_queues.controlling(key):
            return await self._cancel_session_work(key)

    async def _cancel_session_work(self, key: str) -> int:
        pending = self._pending_queues.get(key)
        current = asyncio.current_task()
        tracked = self._active_tasks.get(key, set())
        # A command running on the session worker must keep its task and inbox
        # registered until the worker finishes; only other tasks can be stopped.
        owns_queue = current in tracked
        tasks = tuple(task for task in tracked if task is not current)
        cancelled = self._request_worker_cancellation(tasks)
        journal_session = await self.sessions.state.read(key)
        journaled_followup_ids = (
            tuple(
                followup_id
                for followup in pending_followups(journal_session)
                if isinstance(
                    followup_id := followup.metadata.get(PENDING_FOLLOWUP_ID_KEY),
                    str,
                )
            )
            if journal_session is not None
            else ()
        )
        if tasks:
            await asyncio.shield(asyncio.gather(*tasks, return_exceptions=True))
            for task in tasks:
                self._active_task_done(key, tracked, task)
        if tasks and not owns_queue and pending is not None and self._pending_queues.get(key) is pending:
            # A task cancelled before its first step never enters the worker's
            # cleanup handler. Only reclaim that worker's original inbox.
            await self._cancel_pending_messages(key, pending, asyncio.CancelledError())
        if journaled_followup_ids and journal_session is not None:
            # Explicit session cancellation owns the follow-ups accepted before
            # it began. Gateway shutdown uses aclose() directly and keeps this
            # journal intact for startup recovery.
            await self.sessions.state.acknowledge_followups(key, journaled_followup_ids)
        sub_cancelled = await self.subagents.cancel_by_session(key)
        exec_cancelled = await self._exec_session_manager.terminate_by_owner(key)
        return cancelled + sub_cancelled + exec_cancelled

    async def discard_session(self, key: str) -> None:
        """Stop active work for *key* and forget its cached session."""
        with self.bus.admission.activity(), self._pending_queues.controlling(key, discard=True):
            try:
                await self.sessions.state.discard(key)
                await self._cancel_session_work(key)
            finally:
                self.discard_session_file_state(key)

    def discard_session_file_state(self, key: str) -> None:
        """Forget ephemeral file-read state for a reset or removed session."""
        self._file_state_store.discard(key)

    def _can_inject_message(self, msg: InboundMessage) -> bool:
        if turn_continuation.internal_continuation_inbound(msg.metadata) or any(
            coordinator.owns_turn(msg) for coordinator in self._automation_turn_coordinators
        ):
            return False
        return msg.channel == "system" or not self.commands.is_dispatchable_command(
            command_text(msg)
        )

    def _idle_events(
        self,
        session_key: str,
    ) -> EventSink:
        session = self.sessions.state.peek_header(session_key)
        if session is None:
            return NO_EVENTS
        return self.turn_delivery_factory.session_events(
            session_key, session.metadata, generation=session.generation,
        )

    def _remember_session_route(
        self,
        session: Session,
        msg: InboundMessage,
        *,
        delivery: TurnDelivery,
        is_user_turn: bool,
    ) -> None:
        if (
            not is_user_turn
            or msg.channel in {"cli", "system"}
            or msg.sender_id == "subagent"
        ):
            return
        _, automation_metadata = automation_history_overrides(msg.metadata)
        if automation_metadata:
            return
        delivery.remember_session_route(session.metadata)

    async def _prepare_injected_input(
        self,
        message: InboundMessage,
        *,
        request: RequestContext,
        runtime: LLMRuntime,
        session: Session | None,
        tools: ToolRegistry,
        context: ContextBuilder | None = None,
        bot: BotTurnBinding | None = None,
    ) -> dict[str, Any] | None:
        # Commands and independent turns retain their own worker and completion.
        if not self._can_inject_message(message):
            return None
        content = message.content
        image_paths = message.media if message.media else None
        if image_paths:
            content, image_paths = reference_non_image_attachments(content, image_paths)
            image_paths = image_paths or None
        prompt_context = context or self.context
        user_content = await self.runner.prepare_prompt(
            prompt_context.build_user_content, content, image_paths=image_paths,
        ) if image_paths else content
        row: dict[str, Any] = {
            "role": "user", "content": user_content,
            "_meta": input_history_metadata(message),
        }
        if image_paths:
            row["_meta"]["media"] = image_paths
        if HIDDEN_HISTORY_META in message.metadata:
            row[HIDDEN_HISTORY_META] = message.metadata[HIDDEN_HISTORY_META]
        metadata_value = cast(object, message.metadata)
        metadata = message.metadata if isinstance(metadata_value, dict) else {}
        if message.is_user_input:
            active_session_key = session.key if session is not None else request.session_key
            route = self.turn_delivery_factory.input_route(message, active_session_key or message.session_key)
            if request.bot_id is not None and self.bot_runtime is not None:
                incoming_bot_id = trusted_bot_id_from_metadata(metadata)
                if (
                    incoming_bot_id is not None
                    and incoming_bot_id != request.bot_id
                    and not self.bot_runtime.session_is_external(route.channel)
                ):
                    return None
                if session is not None:
                    current_binding = self._capture_bot_binding(
                        session=session,
                        msg=message,
                        session_key=active_session_key or message.session_key,
                        ephemeral=bot.temporary if bot is not None else False,
                    )
                    if (
                        bot is None
                        or current_binding is None
                        or current_binding.bot_id != request.bot_id
                        or set(current_binding.memory_exclusions) != set(bot.memory_exclusions)
                        or set(current_binding.memory_write_exclusions) != set(bot.memory_write_exclusions)
                        or current_binding.include_memory != bot.include_memory
                    ):
                        return None
                    bot = current_binding
                scope = bot.workspace_scope if bot is not None else None
            else:
                scope = await self.runner.prepare_prompt(
                    self.workspace_scopes.for_turn,
                    channel=route.channel,
                    message_metadata=_prompt_scope_metadata(metadata),
                    session_metadata=(
                        _prompt_scope_metadata(session.metadata)
                        if session is not None
                        else None
                    ),
                )
            # A follow-up cannot inherit another input's tool authority.
            # Leave it for the FIFO worker to run with its own scope.
            if scope is None or scope != request.workspace_scope:
                return None
            pending_request = RequestContext(
                channel=route.channel,
                chat_id=route.chat_id,
                message_id=metadata.get("message_id"),
                session_key=active_session_key,
                session_generation=session.generation if session is not None else None,
                original_user_text=message.content,
                runtime=runtime,
                metadata=dict(metadata),
                attributes=dict(request.attributes),
                sender_id=message.sender_id,
                turn_id=request.turn_id,
                workspace=scope.project_path,
                workspace_scope=request.workspace_scope,
                bot_id=request.bot_id,
                bot_name=request.bot_name,
                log_content=request.log_content,
                persist_session=request.persist_session,
            )
            blocks = await self._resolve_runtime_context_for_request(
                pending_request,
                tools,
                include_memory=(
                    (session is None or session.effective_include_memory)
                    and (bot is None or bot.include_memory)
                ),
                context=(
                    cast(ContextBuilder, bot.context_builder)
                    if bot is not None and bot.context_builder is not None
                    else prompt_context
                ),
            )
            row["content"], runtime_marker = append_runtime_context(user_content, blocks)
            if runtime_marker is not None:
                row["_meta"][RUNTIME_CONTEXT_MESSAGE_META] = runtime_marker
        if message.sender_id == "subagent" and metadata.get("injected_event") == "subagent_result":
            subagent_marker: dict[str, Any] = {"kind": "subagent_result"}
            task_id = metadata.get("subagent_task_id")
            if isinstance(task_id, str) and task_id:
                subagent_marker["subagent_task_id"] = task_id
                row["subagent_task_id"] = task_id
            row[HIDDEN_HISTORY_META] = subagent_marker
            row["injected_event"] = "subagent_result"
        followup_id = metadata.get(PENDING_FOLLOWUP_ID_KEY)
        if isinstance(followup_id, str) and followup_id:
            row[PENDING_FOLLOWUP_ID_KEY] = followup_id
        return row

    async def _checkpoint_turn(self, session: Session, payload: AgentCheckpoint) -> None:
        public_payload: dict[str, Any] = dict(payload)
        preceding = Session(key=session.key, policy=session.policy)
        await shield_and_drain(asyncio.to_thread(
            self._save_turn, preceding, payload["preceding_messages"], skip=0,
        ))
        public_payload["preceding_messages"] = preceding.messages
        public_payload["consumed_followup_ids"] = sorted(preceding.consumed_followup_ids)
        public_payload.pop("provider_state", None)
        previous_state = session.provider_state
        if "provider_state" in payload:
            session.provider_state = payload["provider_state"]
            public_payload[self._PROVIDER_STATE_CHECKPOINT_VERSION_KEY] = (
                self._PROVIDER_STATE_CHECKPOINT_VERSION
            )
        try:
            await self._set_runtime_checkpoint(session, public_payload)
        except BaseException:
            session.provider_state = previous_state
            raise

    async def _run_agent_loop(
        self,
        transcript_input: TranscriptInput,
        events: EventSink = NO_EVENTS,
        streaming: bool = False,
        *,
        runtime: LLMRuntime,
        session: Session | None = None,
        pending_queue: asyncio.Queue[InboundMessage] | None = None,
        ephemeral: bool = False,
        run_extra_hooks_for_ephemeral: bool = False,
        hooks: list[AgentHook] | None = None,
        hook_factories: list[AgentTurnHookFactory] | None = None,
        tools: ToolRegistry | None = None,
        request_context: RequestContext | None = None,
        provider_state: ProviderConversationState | None = None,
        initial_message: InboundMessage | None = None,
        commit_session: bool = True,
        bot: BotTurnBinding | None = None,
    ) -> AgentRunResult:
        self._sync_subagent_runtime_limits()

        ephemeral = ephemeral or (session is not None and not session.policy.persist)
        # Detached SDK turns can share a durable key without owning that session.
        retain_session_state = (
            commit_session and session is not None and (not ephemeral or not session.policy.persist)
        )

        request_ctx = request_context or RequestContext(
            channel="cli",
            chat_id="direct",
            session_key=session.key if session is not None else None,
            runtime=runtime,
            can_receive_background_results=self._running,
        )
        active_session_key = session.key if session else request_ctx.session_key
        consolidation_session_key = active_session_key or "agent:transient"
        is_dream_turn = (active_session_key or "").startswith("dream:")
        request_metadata = request_ctx.metadata
        effective_scope = (
            bot.workspace_scope
            if bot is not None
            else await self.runner.prepare_prompt(
                self.workspace_scopes.for_turn,
                channel=request_ctx.channel,
                message_metadata=_prompt_scope_metadata(request_metadata),
                session_metadata=(
                    _prompt_scope_metadata(session.metadata)
                    if session is not None
                    else None
                ),
            )
        )
        include_memory = (
            (session is None or session.effective_include_memory)
            and (bot is None or bot.include_memory)
        )
        include_persona = (
            bot.include_persona
            if bot is not None
            else session is None or session.policy.include_persona
        )
        effective_tools = tools if tools is not None else self.tools
        has_cron = effective_tools.has("cron")
        prompt_context = (
            cast(ContextBuilder, bot.context_builder)
            if bot is not None and bot.context_builder is not None
            else self.context
        )
        transcript_kwargs: dict[str, Any] = {
            "channel": request_ctx.channel,
            "workspace": effective_scope.project_path,
            "include_persona": include_persona,
            "include_memory": include_memory,
            "has_cron": has_cron,
        }
        transcript_builder = partial(
            prompt_context.build_transcript,
            **transcript_kwargs,
        )
        if initial_message is not None and turn_continuation.internal_continuation_inbound(initial_message.metadata):
            build_transcript = transcript_builder

            def transcript_builder(transcript: TranscriptInput) -> list[dict[str, Any]]:
                messages = build_transcript(transcript)
                if transcript.current_message is not None:
                    messages[-1][HIDDEN_HISTORY_META] = {"kind": "internal_continuation"}
                return messages

        if request_context is None:
            request_ctx = dataclasses.replace(
                request_ctx,
                workspace=effective_scope.project_path,
            )
        request_ctx = dataclasses.replace(
            request_ctx,
            workspace_scope=effective_scope,
            session_generation=(
                session.generation if session is not None else request_ctx.session_generation
            ),
            log_content=(
                request_ctx.log_content and not ephemeral
                and (session is None or session.policy.log_content)
            ),
            persist_session=(
                request_ctx.persist_session and not ephemeral
                and (session is None or session.policy.persist)
            ),
        )
        with ExitStack() as turn_scope_stack:
            turn_scope_stack.callback(
                reset_file_states, bind_file_states(self._file_state_store.for_session(active_session_key)),
            )
            turn_scope_stack.callback(reset_request_context, bind_request_context(request_ctx))
            turn_scope_stack.callback(reset_workspace_scope, bind_workspace_scope(effective_scope))
            if bot is not None:
                turn_scope_stack.enter_context(bot_turn_context(bot))
            if bot is not None and bot.memory_exclusions and not is_dream_turn:
                turn_scope_stack.enter_context(exclude_file_paths(*bot.memory_exclusions))
            elif not include_memory and not is_dream_turn:
                memory = self.context.memory
                assert memory is not None
                skills = self.context.skills
                assert skills.builtin_skills is not None
                memory_paths = (memory.user_file, memory.memory_dir)
                if memory.soul_file is not None:
                    memory_paths = (memory.soul_file, *memory_paths)
                turn_scope_stack.enter_context(exclude_file_paths(
                    *memory_paths,
                    skills.workspace_skills / "memory", skills.builtin_skills / "memory",
                ))
            if bot is not None and bot.memory_write_exclusions and not is_dream_turn:
                turn_scope_stack.enter_context(
                    exclude_file_paths(*bot.memory_write_exclusions, writes_only=True)
                )
            heartbeat_file = (
                bot.bot_dir / "HEARTBEAT.md"
                if bot is not None
                else self.workspace / "HEARTBEAT.md"
            )
            if not include_memory and not has_cron:
                turn_scope_stack.enter_context(
                    exclude_file_paths(heartbeat_file, writes_only=True)
                )
            execution_scope: ExecutionScope | None = None
            if self.execution_policy is not None:
                execution_scope = turn_scope_stack.enter_context(self.execution_policy.scope(
                    active_session_key,
                    session.generation if session is not None else request_ctx.session_generation,
                    persistent=request_ctx.persist_session,
                ))
                if initial_message is not None:
                    execution_scope.consume_inputs((initial_message,))

            pending_inputs = PendingInputs(
                queue=pending_queue,
                prepare=partial(
                    self._prepare_injected_input,
                    request=request_ctx,
                    runtime=runtime,
                    session=session,
                    tools=effective_tools,
                    context=prompt_context,
                    bot=bot,
                ),
                consume=execution_scope.consume_inputs if execution_scope is not None else None,
                session_key=session.key if session is not None else None,
                running_subagents=(
                    partial(self.subagents.get_running_count_by_session, session.key)
                    if session is not None else None
                ),
                terminal_wait_seconds=_SUBAGENT_TERMINAL_WAIT_SECONDS,
            ) if pending_queue is not None else None
            hook = build_agent_turn_hook(AgentTurnHookSpec(
                events=events,
                streaming=streaming,
                channel=request_ctx.channel,
                chat_id=request_ctx.chat_id,
                message_id=request_ctx.message_id,
                metadata=request_metadata,
                attributes=dict(request_ctx.attributes),
                session_key=active_session_key,
                workspace=effective_scope.project_path,
                registered_hook_factories=self._hook_factories,
                turn_hook_factories=list(hook_factories or []),
                registered_hooks=self._extra_hooks,
                turn_hooks=list(hooks or []),
                ephemeral=ephemeral,
                run_extra_hooks_for_ephemeral=run_extra_hooks_for_ephemeral,
                log_content=request_ctx.log_content,
            ))
            result = await self.runner.run(AgentRunSpec(
                initial_messages=None,
                tools=effective_tools,
                runtime=runtime,
                max_iterations=self.max_iterations,
                max_tool_result_chars=self.max_tool_result_chars,
                transcript_input=transcript_input,
                transcript_builder=transcript_builder,
                hook=hook,
                concurrent_tools=True,
                # Temporary turns use the governor's bounded in-memory results;
                # never create durable spill files, even before discard/cancellation.
                workspace=None if ephemeral else effective_scope.project_path,
                session_key=session.key if session else None,
                provider_retry_mode=self.provider_retry_mode,
                checkpoint_callback=(
                    partial(self._checkpoint_turn, session)
                    if session is not None and retain_session_state else None
                ),
                consolidate_history=partial(
                    self.consolidator.summarize_transcript,
                    runtime=runtime,
                    session_key=consolidation_session_key,
                    tools=effective_tools.get_definitions(),
                    persist=session is not None and not ephemeral and not is_dream_turn,
                    session_metadata=session.metadata if session is not None else None,
                    session_generation=(
                        session.generation
                        if session is not None and not ephemeral and not is_dream_turn
                        else None
                    ),
                    source_ids_resolver=(
                        session.conversation.source_ids_for_messages
                        if session is not None and session.conversation is not None
                        else None
                    ),
                ),
                consolidate_provider_compaction=partial(
                    self.consolidator.summarize_provider_compaction,
                    runtime=runtime,
                    session_key=consolidation_session_key,
                    tools=effective_tools.get_definitions(),
                    persist=session is not None and not ephemeral and not is_dream_turn,
                    session_metadata=session.metadata if session is not None else None,
                    session_generation=(
                        session.generation
                        if session is not None and not ephemeral and not is_dream_turn
                        else None
                    ),
                    source_ids_resolver=(
                        session.conversation.source_ids_for_messages
                        if session is not None and session.conversation is not None
                        else None
                    ),
                ),
                injection_callback=pending_inputs.drain if pending_inputs is not None else None,
                terminal_injection_callback=(
                    pending_inputs.wait_at_terminal if pending_inputs is not None else None
                ),
                continuation_callback=(
                    execution_scope.continuation_prompt if execution_scope is not None else None
                ),
                provider_state=provider_state,
                llm_usage_source=source_from_request(
                    active_session_key,
                    channel=request_ctx.channel,
                    metadata=request_metadata,
                ),
                events=events,
            ))
        if session is not None and retain_session_state:
            session.provider_state = result.provider_state
        if result.stop_reason == "max_iterations":
            logger.warning("Max iterations ({}) reached", self.max_iterations)
        if result.stop_reason == "max_iterations" or result.pending_stream_content is not None:
            # Push final content through stream so streaming channels (e.g. Feishu)
            # update the card instead of leaving it empty.
            if events.publish is not None and streaming:
                stream_content = (
                    result.pending_stream_content
                    if result.pending_stream_content is not None
                    else result.final_content or ""
                )
                await events.publish(StreamDeltaEvent(content=stream_content))
                await events.publish(StreamEndEvent())
        elif result.stop_reason == "error":
            logger.error(
                "LLM returned error: {}",
                (result.final_content or "")[:200] if request_ctx.log_content else "[content hidden]",
            )
        return result

    def _idle_compact_check_due(self, now: float) -> bool:
        return (
            self.auto_compact.enabled
            and not self.bus.admission.paused
            and not self._idle_compact_check_running
            and now >= self._next_idle_compact_check_at
        )

    async def _check_expired_sessions_if_due(self) -> None:
        now = time.monotonic()
        if not self._idle_compact_check_due(now):
            return
        self._next_idle_compact_check_at = now + self._idle_compact_check_interval_s
        self._idle_compact_check_running = True
        try:
            with self.bus.admission.activity():
                await self.auto_compact.check_expired(
                    self.schedule_background,
                    self.runtime_for_session,
                    active_session_keys=self._pending_queues.keys(),
                )
        except SessionOperationQueueFullError:
            logger.debug("Skipping idle archival while session storage is busy")
        finally:
            self._idle_compact_check_running = False

    async def run(self) -> None:
        """Run the agent loop, dispatching messages as tasks to stay responsive to /stop."""
        self._running = True
        try:
            logger.info("Agent loop started")

            while self._running:
                try:
                    # Keep dequeue and admission in this task. wait_for would
                    # dequeue in another task, leaving a false-idle handoff gap.
                    async with asyncio.timeout(1.0):
                        msg = await self.bus.consume_inbound()
                except asyncio.TimeoutError:
                    # Storage may wait behind a turn that /stop needs to cancel.
                    if self._idle_compact_check_due(time.monotonic()):
                        self.schedule_background(self._check_expired_sessions_if_due())
                    continue
                except asyncio.CancelledError:
                    # Preserve real task cancellation so shutdown can complete cleanly.
                    # Only ignore non-task CancelledError signals that may leak from integrations.
                    if not self._running or task_is_cancelling():
                        raise
                    logger.warning(
                        "Ignoring leaked CancelledError while consuming inbound messages"
                    )
                    continue
                except Exception as e:
                    logger.warning("Error consuming inbound message: {}, continuing...", e)
                    continue

                with self.bus.admission.activity():
                    try:
                        await self._dispatch_inbound(msg)
                    except SessionExecutionClosedError:
                        break
                    except (SessionOperationQueueFullError, SessionConflictError, ExecutionControlError) as exc:
                        key = msg.session_key
                        logger.warning("Session input rejected for {}: {}", key, exc)
                        if msg.is_user_input:
                            delivery = self.turn_delivery_factory.unrouted(msg, key)
                            await delivery.fail(publish_completion=key not in self._pending_queues)
        finally:
            await self.aclose()

    async def _dispatch_inbound(self, msg: InboundMessage) -> None:
        raw = command_text(msg)
        key = msg.session_key
        if msg.metadata.get(INBOUND_META_RUNTIME_CONTROL) == RUNTIME_CONTROL_SESSION_DISCARD:
            await self.discard_session(key)
            return
        if (
            msg.require_existing_session
            and await self.sessions.state.read_metadata(key) is None
        ):
            return
        if msg.is_user_input:
            await self.runtime_event_publisher.user_input_accepted(msg, key)
        if msg.channel != "system" and self.commands.is_priority(raw):
            await self._dispatch_command_inline(msg, raw, self.commands.dispatch_priority)
            return
        # Mid-turn injection bypasses _dispatch_one. Admit before joining an
        # active queue; admission may cancel its worker and release the queue.
        if (
            key in self._pending_queues
            and self._recovery_admission is not None
            and not await self._recovery_admission.admit(msg)
        ):
            return
        if (
            key in self._pending_queues
            and msg.channel != "system"
            and self.commands.is_dispatchable_command(raw)
        ):
            await self._dispatch_command_inline(msg, raw, self.commands.dispatch)
            return
        await self._enqueue_session_message(msg)

    def maintenance(self) -> AbstractContextManager[None]:
        """Close task intake only when this runtime's accepted work is finished.

        The gateway shares the bus gate with cron and local trigger intake.
        This does not stop other processes or channel/configuration writes;
        those must be shut down before an updater takes a data backup.
        """
        return self.bus.admission.pause_if_idle(self._has_pending_work)

    def has_foreground_work(self) -> bool:
        """Return whether chat input is waiting or a session turn is running."""
        return bool(self.bus.inbound_size or self._pending_queues or self._active_tasks)

    def _has_pending_work(self) -> bool:
        return bool(
            self.bus.inbound_size or self._pending_queues
            or self.bus.has_pending_events or self._active_tasks or self._background_tasks
            or self._close_lock.locked()
            or self.subagents.has_pending_work or self._exec_session_manager.has_pending_work
        )

    def preserve_inflight_turns_on_shutdown(self) -> None:
        """Keep durable checkpoints when the owning gateway exits.

        Normal cancellation intentionally materializes partial output so a
        user-stopped turn leaves a readable conversation.  Gateway lifecycle
        shutdown is different: RecoveryCoordinator needs the checkpoint intact
        to safely offer the unfinished turn for explicit continuation later.
        """
        self._preserve_inflight_turns_on_shutdown = True

    async def _journal_pending_message(
        self,
        session_key: str,
        msg: InboundMessage,
    ) -> InboundMessage:
        if not self._can_inject_message(msg):
            return msg
        followup_id = await self.sessions.state.queue_followup(session_key, msg)
        if followup_id is None:
            return msg
        pending_msg = dataclasses.replace(
            msg,
            metadata={
                **msg.metadata,
                PENDING_FOLLOWUP_ID_KEY: followup_id,
            },
        )
        return pending_msg

    async def _enqueue_session_message(self, msg: InboundMessage) -> None:
        self._pending_queues.check_admission()
        self.bus.admission.check()
        session_key = msg.session_key
        if not self.subagents.accepts_result(msg, session_key):
            return

        pending = self._pending_queues.get(session_key)
        if pending is not None:
            if any(coordinator.should_defer(msg) for coordinator in self._automation_turn_coordinators):
                pending.defer(msg)
                return
            msg = await self._journal_pending_message(session_key, msg)
            self._pending_queues.check_admission()
            pending = self._pending_queues.get(session_key)
        if pending is not None:
            pending.put_nowait(msg)
            return

        new_pending = SessionInbox()
        new_pending.put_nowait(msg)
        self._pending_queues.install(session_key, new_pending)
        task = asyncio.create_task(self._run_session_queue(session_key, new_pending))
        self._track_active_task(session_key, task)

    async def _run_session_queue(
        self,
        session_key: str,
        pending: SessionInbox,
    ) -> None:
        try:
            await self._pending_queues.wait_for_controls(session_key)
            while self._pending_queues.get(session_key) is pending:
                item = pending.next_turn()
                if item is None:
                    break
                session = self.sessions.state.peek_header(session_key)
                log_content = session is None or (
                    session.policy.persist and session.policy.log_content
                )
                try:
                    await self._dispatch_one(item, pending)
                except asyncio.CancelledError as exc:
                    for coordinator in self._automation_turn_coordinators:
                        coordinator.complete(item, error=exc)
                    raise
                except Exception:
                    logger.opt(exception=log_content).error(
                        "Session worker failed one message for {}; continuing FIFO",
                        session_key,
                    )
        except asyncio.CancelledError as exc:
            await self._cancel_pending_messages(session_key, pending, exc)
            raise
        finally:
            self._pending_queues.detach(session_key, pending)

    async def _cancel_pending_messages(
        self,
        session_key: str,
        pending: SessionInbox,
        error: asyncio.CancelledError,
    ) -> None:
        # End admission before publishing any cancellation notifications. Those
        # callbacks can yield to another submitter for the same session key.
        self._pending_queues.detach(session_key, pending)
        for item in pending.drain():
            for coordinator in self._automation_turn_coordinators:
                coordinator.complete(item, error=error)
            if item.channel != "system" and self.commands.requires_session_queue(command_text(item)):
                delivery = self.turn_delivery_factory.unrouted(item, session_key)
                await delivery.complete(None, publish_completion=True)

    async def _dispatch_one(
        self,
        msg: InboundMessage,
        pending: asyncio.Queue[InboundMessage],
    ) -> None:
        session_key = msg.session_key
        # The request context is reset before errors reach this boundary, and
        # discard may evict the session while a turn is still unwinding.
        session = self.sessions.state.peek_header(session_key)
        log_content = session is None or (
            session.policy.persist and session.policy.log_content
        )
        recovery_task_registered = False
        recovery_admission = self._recovery_admission
        current_task: asyncio.Task[Any] | None = None
        lock = self._get_session_lock(session_key)
        gate = self._concurrency_gate or nullcontext()

        delivery = self.turn_delivery_factory.unrouted(msg, session_key)
        processing = False
        skip_idle = False
        try:
            async with AsyncExitStack() as execution:
                try:
                    if recovery_admission is not None:
                        recovery_id = msg.metadata.get(RECOVERY_INBOUND_METADATA_KEY)
                        if isinstance(recovery_id, str) and recovery_id:
                            current_task = asyncio.current_task()
                            if current_task is not None:
                                recovery_admission.register_recovery_task(session_key, current_task)
                                recovery_task_registered = True
                        if not await recovery_admission.admit(msg):
                            logger.info("Skipped stale recovery for session {}", session_key)
                            return
                    await execution.enter_async_context(lock)
                    await execution.enter_async_context(gate)
                    processing = True
                    await self.sessions.state.read(session_key)
                    delivery = self.turn_delivery_factory.create(
                        msg,
                        session_key,
                        enable_stream=True,
                    )
                    response = await self._process_message(
                        msg,
                        pending_queue=pending,
                        delivery=delivery,
                    )
                    await delivery.complete(response, publish_completion=True)
                    for coordinator in self._automation_turn_coordinators:
                        coordinator.complete(msg, response=response)
                except asyncio.CancelledError as exc:
                    logger.info("Task cancelled for session {}", session_key)
                    if not processing:
                        if self.commands.requires_session_queue(command_text(msg)):
                            await delivery.complete(None, publish_completion=True)
                        raise
                    if delivery.completed:
                        raise exc
                    try:
                        await delivery.abort_stream()
                    except Exception:
                        logger.opt(exception=log_content).debug(
                            "Could not close stream for cancelled session {}",
                            session_key,
                        )
                    # An explicit turn stop materializes partial context so
                    # the next prompt can see completed tool results.  Gateway
                    # shutdown keeps the durable checkpoint untouched instead,
                    # allowing RecoveryCoordinator to offer Continue safely.
                    if (
                        self._pending_queues.is_discarding(session_key)
                        or self._preserve_inflight_turns_on_shutdown
                    ):
                        raise exc
                    generation = delivery.delivery_message.session_generation
                    try:
                        session = await self.sessions.state.read(session_key)
                        if session is None or (generation is not None and session.generation != generation):
                            self.runtime_event_publisher.clear_turn(session_key, run_id=delivery.run_id)
                            skip_idle = True
                            raise exc
                        restore_runtime_checkpoint(session)
                        await self.sessions.state.finish_turn(session)
                        logger.info("Saved cancelled turn for session {}", session_key)
                    except SessionConflictError:
                        current = await self.sessions.state.read_header(session_key)
                        if current is None or (generation is not None and current.generation != generation):
                            self.runtime_event_publisher.clear_turn(session_key, run_id=delivery.run_id)
                            skip_idle = True
                            raise asyncio.CancelledError() from None
                        logger.opt(exception=log_content).debug(
                            "Could not finalize cancelled turn for session {}", session_key,
                        )
                    except Exception:
                        logger.opt(exception=log_content).debug(
                            "Could not finalize cancelled turn for session {}",
                            session_key,
                        )
                    await delivery.cancelled()
                    raise exc
                except Exception as exc:
                    if isinstance(exc, SessionConflictError):
                        current = await self.sessions.state.read_header(session_key)
                        generation = delivery.delivery_message.session_generation
                        if current is None or (generation is not None and current.generation != generation):
                            self.runtime_event_publisher.clear_turn(session_key, run_id=delivery.run_id)
                            skip_idle = True
                            return
                    logger.opt(exception=log_content).error(
                        "Error processing message for session {}", session_key,
                    )
                    await delivery.fail(publish_completion=True)
                    for coordinator in self._automation_turn_coordinators:
                        coordinator.complete(msg, error=exc)
                finally:
                    if (processing or delivery.completed) and not skip_idle:
                        await delivery.idle()
        finally:
            if (
                recovery_task_registered
                and current_task is not None
                and recovery_admission is not None
            ):
                recovery_admission.unregister_recovery_task(session_key, current_task)

    async def aclose(self) -> None:
        """Stop active work, then close resources owned by the agent loop.

        Resource teardown must still run if cancellation interrupts task draining.
        Gateway shutdown deliberately bounds this coroutine, so keeping the cleanup
        phase in ``finally`` prevents a timed-out background task from leaving
        subprocess transports alive after the event loop closes.
        """
        # The loop closes itself from ``run()`` while application shutdown also
        # performs a guaranteed final close. Serialize those owners so they cannot
        # tear down the same resources concurrently.
        close_lock = getattr(self, "_close_lock", None)
        if close_lock is None:
            close_lock = self._close_lock = asyncio.Lock()
        async with close_lock:
            await self._aclose_unlocked()

    async def _aclose_unlocked(self) -> None:
        self._pending_queues.close_admission()
        self._running = False
        errors: list[BaseException] = []
        active_task_groups = getattr(self, "_active_tasks", {})
        current_task = asyncio.current_task()
        pending_queues = {
            key: self._pending_queues[key]
            for key, tasks in active_task_groups.items()
            if key in self._pending_queues and any(task is not current_task for task in tasks)
        }
        active_tasks = tuple({task for tasks in active_task_groups.values() for task in tasks})
        active_tasks = tuple(task for task in active_tasks if task is not current_task)
        self._request_worker_cancellation(active_tasks)
        try:
            if active_tasks:
                await asyncio.shield(asyncio.gather(*active_tasks, return_exceptions=True))
            for key, tasks in tuple(active_task_groups.items()):
                for task in tuple(tasks):
                    if task.done():
                        self._active_task_done(key, tasks, task)
            for key, pending in pending_queues.items():
                if self._pending_queues.get(key) is pending:
                    await self._cancel_pending_messages(key, pending, asyncio.CancelledError())
            await self._pending_queues.join_controls()
            # A scan can schedule archival while shutdown waits for it.
            while self._background_tasks:
                tasks = tuple(self._background_tasks)
                await asyncio.gather(*tasks, return_exceptions=True)
                # Already-complete tasks may return before their done callbacks run.
                self._background_tasks.difference_update(tasks)
        except BaseException as exc:
            errors.append(exc)
        finally:
            self._background_tasks.clear()

        cleanup_steps = (
            self.subagents.close,
            self._exec_session_manager.close_all,
            self.runtime_resolver.aclose,
            self.sessions.state.aclose,
        )
        for cleanup in cleanup_steps:
            try:
                await cleanup()
            except BaseException as exc:
                errors.append(exc)
        if len(errors) == 1:
            raise errors[0]
        if errors:
            raise BaseExceptionGroup("failed to close agent resources", errors)

    def _background_task_done(self, task: asyncio.Task[Any]) -> None:
        self._background_tasks.discard(task)
        if task.cancelled():
            return
        exception = task.exception()
        if exception is not None:
            logger.opt(exception=exception).error(
                "Background task '{}' failed",
                task.get_name(),
            )

    def schedule_background(self, coro: Coroutine[Any, Any, Any]) -> None:
        """Schedule a coroutine as a tracked background task (drained on shutdown)."""
        try:
            self.bus.admission.check()
        except RuntimeMaintenanceError:
            coro.close()
            raise
        task = asyncio.create_task(coro)
        self._background_tasks.add(task)
        task.add_done_callback(self._background_task_done)

    def stop(self) -> None:
        """Stop the agent loop."""
        self._running = False
        logger.info("Agent loop stopping")

    async def _process_message(
        self,
        msg: InboundMessage,
        session_key: str | None = None,
        on_progress: Callable[..., Awaitable[None]] | None = None,
        on_stream: Callable[[str], Awaitable[None]] | None = None,
        on_stream_end: Callable[..., Awaitable[None]] | None = None,
        pending_queue: asyncio.Queue[InboundMessage] | None = None,
        ephemeral: bool = False,
        run_extra_hooks_for_ephemeral: bool = False,
        hooks: list[AgentHook] | None = None,
        hook_factories: list[AgentTurnHookFactory] | None = None,
        tools: ToolRegistry | None = None,
        runtime: LLMRuntime | None = None,
        delivery: TurnDelivery | None = None,
        on_runtime_admitted: Callable[[LLMRuntime], Awaitable[None]] | None = None,
        attributes: Mapping[str, Any] | None = None,
        session: Session | None = None,
    ) -> OutboundMessage | None:
        kind = TurnKind.USER if msg.is_user_input else TurnKind.SYSTEM
        if kind is TurnKind.SYSTEM:
            destination = (
                msg.chat_id.split(":", 1) if ":" in msg.chat_id else ("cli", msg.chat_id)
            )
            key = session_key or msg.session_key_override or f"{destination[0]}:{destination[1]}"
        else:
            key = session_key or msg.session_key
        if not self.subagents.accepts_result(msg, key):
            return None
        commit_session = session is None or session.policy.persist
        if session is None:
            session = (await self.sessions.state.read(key)
                       if msg.require_existing_session or msg.session_generation is not None
                       else await self.sessions.state.get(key))
        if msg.require_existing_session and session is None:
            raise RuntimeError("required session is not active")
        if msg.session_generation is not None and (
            session is None or session.generation != msg.session_generation
        ):
            raise RuntimeError("required session generation was replaced")
        if delivery is None:
            delivery = self.turn_delivery_factory.create(msg, key)
        elif delivery.session_key != key:
            raise ValueError("turn delivery session does not match the processing session")
        t0 = time.time()
        ctx = TurnContext(
            msg=msg,
            session=session,
            session_key=key,
            turn_id=f"{key}:{time.time_ns()}",
            runtime=runtime,
            kind=kind,
            delivery=delivery,
            original_user_text=(
                None
                if kind is TurnKind.SYSTEM
                or turn_continuation.internal_continuation_inbound(msg.metadata)
                else msg.content
            ),
            turn_wall_started_at=t0,
            events=output_events(
                default=delivery.events,
                on_progress=on_progress,
                on_stream=on_stream,
                on_stream_end=on_stream_end,
            ),
            streaming=on_stream is not None or delivery.streaming,
            on_runtime_admitted=on_runtime_admitted,
            pending_queue=pending_queue,
            ephemeral=ephemeral,
            commit_session=commit_session,
            run_extra_hooks_for_ephemeral=run_extra_hooks_for_ephemeral,
            hooks=list(hooks or []),
            hook_factories=list(hook_factories or []),
            tools=tools,
            attributes=dict(attributes or {}),
        )
        # A streaming callback may be present even when the final text comes from a
        # non-streaming recovery. Only the last completed segment can suppress the
        # regular outbound message.
        if ctx.streaming:
            publish = ctx.events.publish
            segment_streamed_content = False

            async def track_output(event: AgentEvent) -> None:
                nonlocal segment_streamed_content
                if isinstance(event, StreamDeltaEvent) and event.content:
                    segment_streamed_content = True
                elif isinstance(event, StreamEndEvent):
                    ctx.streamed_content = segment_streamed_content
                    segment_streamed_content = False
                if publish is not None:
                    await publish(event)

            ctx.events = EventSink(track_output, ctx.events.accepts)

        with logger.contextualize(turn_id=ctx.turn_id, session_key=ctx.session_key):
            await self._run_turn_stage(ctx, "restore", self._restore_turn)
            await self._run_turn_stage(ctx, "compact", self._compact_session)
            if await self._run_turn_stage(ctx, "command", self._dispatch_command):
                self._log_turn_completion(ctx, outcome="command")
                return ctx.outbound
            await self._run_turn_stage(ctx, "build", self._build_turn)
            await self._run_turn_stage(ctx, "run", self._run_turn)
            await self._run_turn_stage(ctx, "save", self._persist_turn)
            await self._run_turn_stage(ctx, "respond", self._prepare_outbound)
            self._log_turn_completion(ctx)
            return ctx.outbound

    async def _run_turn_stage(
        self,
        ctx: TurnContext,
        name: str,
        handler: Callable[[TurnContext], Awaitable[_T]],
    ) -> _T:
        started_at = time.perf_counter()
        try:
            result = await handler(ctx)
        except Exception:
            duration_ms = (time.perf_counter() - started_at) * 1000
            log_content = not ctx.ephemeral and (
                ctx.session is None
                or (ctx.session.policy.persist and ctx.session.policy.log_content)
            )
            logger.opt(exception=log_content).bind(
                event="turn_stage",
                stage=name,
                outcome="error",
                duration_ms=round(duration_ms, 1),
            ).error(
                "Stage {} failed after {:.1f}ms",
                name,
                duration_ms,
            )
            raise
        duration_ms = (time.perf_counter() - started_at) * 1000
        logger.bind(
            event="turn_stage",
            stage=name,
            outcome="success",
            duration_ms=round(duration_ms, 1),
        ).debug(
            "Stage {} completed in {:.1f}ms",
            name,
            duration_ms,
        )
        return result

    def _log_turn_completion(self, ctx: TurnContext, *, outcome: str | None = None) -> None:
        duration_ms = ctx.turn_latency_ms
        if duration_ms is None:
            duration_ms = max(0, round((time.time() - ctx.turn_wall_started_at) * 1000))
        runtime = ctx.runtime
        provider = runtime.provider.provider_name if runtime is not None else None
        model = runtime.model if runtime is not None else None
        response_preview = "[content hidden]"
        if (
            ctx.kind is TurnKind.USER
            and ctx.session is not None
            and not ctx.ephemeral
            and ctx.session.policy.persist
            and ctx.session.policy.log_content
            and ctx.final_content is not None
        ):
            response_preview = (
                f"{ctx.final_content[:120]}..."
                if len(ctx.final_content) > 120
                else ctx.final_content
            )
        final_outcome = outcome or ctx.stop_reason or "completed"
        logger.bind(
            event="turn_completed",
            outcome=final_outcome,
            duration_ms=duration_ms,
            provider=provider,
            model=model,
            channel=ctx.msg.channel,
            chat_id=ctx.msg.chat_id,
        ).info(
            "Turn completed channel={} chat_id={} outcome={} duration_ms={} "
            "provider={} model={} response={}",
            ctx.msg.channel,
            ctx.msg.chat_id,
            final_outcome,
            duration_ms,
            provider or "-",
            model or "-",
            response_preview,
        )

    def _assemble_outbound(
        self,
        msg: InboundMessage,
        final_content: str,
        stop_reason: str,
        streamed_content: bool,
        *,
        turn_latency_ms: int | None = None,
    ) -> OutboundMessage | None:
        event = None
        meta = dict(msg.metadata or {})
        if streamed_content and stop_reason not in {"error", "tool_error"}:
            event = StreamedResponseEvent()
        if turn_latency_ms is not None:
            meta["latency_ms"] = int(turn_latency_ms)

        return OutboundMessage(
            channel=msg.channel,
            chat_id=msg.chat_id,
            content=final_content,
            event=event,
            metadata=meta,
        )

    async def _restore_turn(self, ctx: TurnContext) -> None:
        msg = ctx.msg

        if ctx.kind is TurnKind.USER and msg.media:
            new_content, image_paths = reference_non_image_attachments(
                msg.content,
                msg.media,
            )
            ctx.msg = dataclasses.replace(msg, content=new_content, media=image_paths)
            msg = ctx.msg

        if ctx.session is None:
            if msg.require_existing_session or msg.session_generation is not None:
                ctx.session = await self.sessions.state.read(ctx.session_key)
                if ctx.session is None:
                    raise RuntimeError("required session is not active")
                if (
                    msg.session_generation is not None
                    and ctx.session.generation != msg.session_generation
                ):
                    raise RuntimeError("required session generation was replaced")
            else:
                ctx.session = await self.sessions.state.get(ctx.session_key)
        session = ctx.session
        await ctx.delivery.bind_session_generation(session.generation)
        ctx.ephemeral = ctx.ephemeral or not session.policy.persist
        if self.bot_runtime is not None:
            ctx.bot = self._capture_bot_binding(
                session=session,
                msg=msg,
                session_key=ctx.session_key,
                ephemeral=ctx.ephemeral,
            )
            assert ctx.bot is not None
            external = self.bot_runtime.session_is_external(msg.channel)
            previous_bot_id = bot_id_from_metadata(session.metadata) or self.bot_runtime.default_bot_id
            if (
                external
                and previous_bot_id != ctx.bot.bot_id
                and session.policy.persist
                and not ctx.ephemeral
                and session.last_archived < len(session.messages)
            ):
                # 改写头部前完成旧身份的归档边界；原聊天、会话 key 和记忆游标均保留。
                # 使用原文检查点，不为渠道改绑额外调用模型。
                archive_end = len(session.messages)
                summary = await self.consolidator.archiver.archive_session(
                    session,
                    archive_end=archive_end,
                    runtime=self.runtime_resolver.admit(),
                    input_token_budget=0,
                )
                if summary:
                    await self.sessions.state.commit_summary(
                        session, summary, archive_end=archive_end,
                    )
                    ctx.session = session = await self.sessions.state.get(ctx.session_key)
            await self._persist_bot_header(
                session=session,
                binding=ctx.bot,
                channel=msg.channel,
                external=external,
            )
        tools = ctx.tools if ctx.tools is not None else self.tools
        if session.policy.disabled_tools:
            restricted = ToolRegistry()
            for name in tools.tool_names:
                tool = tools.get(name)
                if name not in session.policy.disabled_tools and tool:
                    restricted.register(tool)
            tools = restricted
        ctx.tools = tools

        if ctx.kind is TurnKind.SYSTEM:
            logger.info("Processing system message from {}", msg.sender_id)
        elif session.policy.log_content and not ctx.ephemeral:
            preview = msg.content[:80] + "..." if len(msg.content) > 80 else msg.content
            logger.info("Processing message from {}:{}: {}", msg.channel, msg.sender_id, preview)
        else:
            logger.info("Processing message from {}:{}: [content hidden]", msg.channel, msg.sender_id)

        self._remember_session_route(
            session,
            msg,
            delivery=ctx.delivery,
            is_user_turn=ctx.original_user_text is not None,
        )
        await ctx.delivery.started()
        if ctx.kind is TurnKind.USER and self.bot_runtime is None:
            self.workspace_scopes.persist_message_scope(session, msg)

        if restore_runtime_checkpoint(session) and ctx.commit_session:
            await self.sessions.state.restore_interruption(session)
        if (
            RECOVERY_INBOUND_METADATA_KEY not in msg.metadata
            and restore_pending_interruption(session)
            and ctx.commit_session
        ):
            await self.sessions.state.restore_interruption(session)

    async def _compact_session(self, ctx: TurnContext) -> None:
        if not ctx.commit_session:
            return
        session = ctx.require_session()
        ctx.session, pending = await self.auto_compact.prepare_session(
            session,
            ctx.session_key,
        )
        ctx.pending_summary = pending

    async def _dispatch_command(self, ctx: TurnContext) -> bool:
        if ctx.kind is TurnKind.SYSTEM or ctx.msg.channel == "system":
            return False
        session = ctx.require_session()
        raw = command_text(ctx.msg)
        _, automation_metadata = automation_history_overrides(ctx.msg.metadata)
        is_user_turn = (
            ctx.original_user_text is not None
            and not automation_metadata
            and ctx.msg.channel != "system"
            and ctx.msg.sender_id != "subagent"
        )
        cmd_ctx = CommandContext(
            msg=ctx.msg,
            session=session,
            key=ctx.session_key,
            raw=raw,
            loop=self,
            runtime=ctx.runtime,
            is_user_turn=is_user_turn,
            bot=ctx.bot,
        )
        command_matched = self.commands.command_name(raw) is not None
        result = await self.commands.dispatch(cmd_ctx)
        if isinstance(result, CommandExpansion):
            result = await self._prepare_command_expansion(cmd_ctx, result)
        if isinstance(result, InboundMessage):
            ctx.msg = result
            result = None
            command_matched = False
        if result is not None:
            ctx.outbound = result
            if cmd_ctx.raw.lower() == "/new":
                current = await self.sessions.state.get_header(ctx.session_key)
                await ctx.delivery.bind_session_generation(current.generation)
            # Shortcut commands skip BUILD and SAVE, so we must persist the
            # turn here so WebUI history hydration after turn_end sees the
            # message.  Mark messages with _command so get_history can filter
            # them out of LLM context.  /new is excluded because it
            # intentionally clears the session.
            if cmd_ctx.raw.lower() != "/new" and ctx.commit_session:
                ctx.input_persisted_early = await self._persist_user_message_early(
                    ctx.msg, session, bot=ctx.bot, _command=True
                )
                session.add_message(
                    "assistant", result.content, _command=True
                )
                self._clear_pending_user_turn(session)
                await self.sessions.state.prepare_input(session)
                if not ctx.ephemeral:
                    await self.runtime_event_publisher.session_turn_persisted(
                        ctx.msg,
                        ctx.session_key,
                        turn_id=ctx.turn_id,
                        attributes=ctx.attributes,
                    )
            return True
        return command_matched

    async def _build_turn(self, ctx: TurnContext) -> None:
        session = ctx.require_session()
        runtime = ctx.runtime
        request_descriptor = ctx.msg.metadata.get(CONVERSATION_REQUEST_DESCRIPTOR_META)
        if (
            ctx.kind is TurnKind.USER
            and CONVERSATION_OPERATION_META in ctx.msg.metadata
            and isinstance(request_descriptor, Mapping)
            and request_descriptor
        ):
            descriptor_data = cast(Mapping[str, Any], request_descriptor)
            descriptor_bot_id = descriptor_data.get("bot_id")
            if (
                ctx.bot is not None
                and isinstance(descriptor_bot_id, str)
                and descriptor_bot_id
                and descriptor_bot_id != ctx.bot.bot_id
            ):
                raise BotLockedError(
                    f"saved request belongs to Bot {descriptor_bot_id!r}, "
                    f"not {ctx.bot.bot_id!r}"
                )
            runtime = await self.runtime_for_descriptor(
                session, descriptor_data,
            )
        elif runtime is None:
            runtime = await self.runtime_for_session(
                session,
                input_metadata=ctx.msg.metadata if ctx.kind is TurnKind.USER else None,
                bot=ctx.bot,
            )
        ctx.runtime = runtime
        if ctx.session_key.startswith("dream:"):
            logger.info(
                "Dream run using model={} (preset={})",
                runtime.model,
                runtime.model_preset or "default",
            )
        if ctx.on_runtime_admitted is not None:
            await ctx.on_runtime_admitted(runtime)
        is_subagent = ctx.kind is TurnKind.SYSTEM and ctx.msg.sender_id == "subagent"

        is_branch_replay = CONVERSATION_OPERATION_META in ctx.msg.metadata
        replay_node = ctx.msg.metadata.get(CONVERSATION_REPLAY_NODE_META)
        history_provider = session.get_history
        if is_branch_replay and session.conversation is not None:
            path_records = []
            checkpoint = None
            if isinstance(replay_node, str) and replay_node:
                path_records = session.conversation.project_records(replay_node)
                checkpoint = session.conversation.summary_for_path(replay_node)
            last_archived = 0
            if checkpoint is not None:
                insertion = len(checkpoint.covered_record_ids)
                if checkpoint.summary:
                    marker = {
                        "role": "user",
                        "content": SUMMARY_CONTINUATION_TEXT,
                        HIDDEN_HISTORY_META: True,
                    }
                    path_records.insert(insertion, marker)
                last_archived = insertion
            history_session = dataclasses.replace(
                session,
                messages=path_records,
                last_consolidated=last_archived,
                conversation=None,
            )
            history_provider = history_session.get_history
        ctx.history = await self.runner.prepare_prompt(
            history_provider, extend_to_user=is_subagent,
        )
        stored_state = None if is_branch_replay else session.provider_state
        if is_branch_replay:
            # A branch replay starts a fresh provider conversation.  The old
            # opaque continuation describes a different path and must not be
            # sent to the model.
            session.provider_state = None
        subagent_followup_persisted = False
        if is_subagent:
            # Keep the durable internal delivery as an assistant record, but
            # present this completion to the model as fresh follow-up input.
            # Providers without assistant-prefill support drop trailing
            # assistant messages, so using the persisted record as the current
            # prompt would hide an independently dispatched subagent result.
            subagent_followup_persisted = self._persist_subagent_followup(
                session,
                ctx.msg,
            )
            if subagent_followup_persisted:
                logger.debug("Subagent result persisted for session {}", ctx.session_key)
                # Establish a durable, replay-safe baseline before any fallible
                # provider compatibility or prompt assembly work. A compatible
                # staged state replaces this in a second atomic save below.
                session.provider_state = None
                await self.sessions.state.prepare_input(session)
            ctx.input_persisted_early = True
        await ctx.delivery.runtime_admitted(runtime)

        ctx.request_context = await self._request_context_for_turn(ctx)
        if ctx.kind is TurnKind.USER and ctx.commit_session:
            descriptor: dict[str, Any] = {
                "provider": getattr(runtime.provider, "provider_name", None),
                "model": runtime.model,
                "preset": runtime.model_preset,
                "model_options": runtime.model_options.to_dict(),
                "generation": dataclasses.asdict(runtime.generation),
                "context_window": runtime.context_window_tokens,
                "channel": ctx.delivery.route.channel,
                "entry_point": ctx.msg.metadata.get("entry_point"),
                "intent": ctx.msg.metadata.get("intent"),
                "quoted_context": ctx.msg.metadata.get("quoted_context"),
                "cli_apps": ctx.msg.metadata.get("cli_apps"),
                "mcp_presets": ctx.msg.metadata.get("mcp_presets"),
                "session_mentions": ctx.msg.metadata.get("session_mentions"),
                "skills": ctx.msg.metadata.get("skills"),
                "bot_id": ctx.bot.bot_id if ctx.bot is not None else None,
                "bot_name_snapshot": ctx.bot.bot_name if ctx.bot is not None else None,
                "workspace_scope": (
                    ctx.bot.workspace_scope.metadata()
                    if ctx.bot is not None
                    else None
                ),
            }
            if isinstance(request_descriptor, Mapping):
                descriptor = {
                    **descriptor,
                    **dict(cast(Mapping[str, Any], request_descriptor)),
                }
            session.pending_request_descriptor = sanitize_request_descriptor(descriptor)
        if ctx.kind is TurnKind.USER:
            ctx.runtime_context_blocks = await self._resolve_runtime_context_for_turn(ctx)
        staged_provider_state = False
        if stored_state is not None and runtime.provider.can_resume_conversation_state(
            stored_state,
            runtime.model,
        ):
            prompt_context = self._context_for_bot(ctx)
            current_provider_message = await self.runner.prepare_prompt(
                prompt_context.build_current_message, ctx.msg.content,
                media=ctx.msg.media if ctx.kind is TurnKind.USER else None,
                runtime_context_blocks=ctx.runtime_context_blocks,
                include_memory=(
                    session.effective_include_memory
                    and (ctx.bot is None or ctx.bot.include_memory)
                ),
                has_cron=(ctx.tools if ctx.tools is not None else self.tools).has("cron"),
            )
            task_id = ctx.msg.metadata.get("subagent_task_id") if is_subagent else None
            already_staged = False
            if isinstance(task_id, str) and task_id:
                internal_meta = current_provider_message.get("_meta")
                current_provider_message["_meta"] = {
                    **(
                        cast(dict[str, Any], internal_meta)
                        if isinstance(internal_meta, dict)
                        else {}
                    ),
                    _SUBAGENT_PROVIDER_TASK_META: task_id,
                }
                already_staged = any(
                    isinstance(message.get("_meta"), dict)
                    and cast(dict[str, Any], message["_meta"]).get(
                        _SUBAGENT_PROVIDER_TASK_META
                    )
                    == task_id
                    for message in stored_state.pending_messages
                )
            ctx.provider_state = (
                stored_state
                if already_staged
                else stored_state.with_pending_messages([
                    *stored_state.pending_messages,
                    current_provider_message,
                ])
            )
            if (
                (not ctx.ephemeral or not session.policy.persist)
                and (ctx.kind is TurnKind.USER or subagent_followup_persisted)
            ):
                session.provider_state = ctx.provider_state
                staged_provider_state = True
        elif stored_state is not None:
            session.provider_state = None
        if ctx.kind is TurnKind.USER and ctx.commit_session:
            ctx.input_persisted_early = await self._persist_user_message_early(
                ctx.msg,
                session,
                runtime_context_blocks=ctx.runtime_context_blocks,
                bot=ctx.bot,
            )
            if staged_provider_state and not ctx.input_persisted_early:
                session.provider_state = stored_state
        elif subagent_followup_persisted and staged_provider_state:
            # Upgrade the replay-safe baseline to the resumable state before
            # prompt assembly and the first model checkpoint.
            await self.sessions.state.prepare_input(session)
        if not session.persisted and ctx.commit_session:
            await self.sessions.state.prepare_input(session)
        ctx.transcript_input = self._build_transcript_input(ctx)


    async def _run_turn(self, ctx: TurnContext) -> None:
        runtime = ctx.require_runtime()
        ctx.run_started_at = time.time()
        await ctx.delivery.running(started_at=ctx.run_started_at)
        assert ctx.transcript_input is not None
        with capture_message_deliveries() as message_sends:
            result = await self._run_agent_loop(
                ctx.transcript_input,
                runtime=runtime,
                streaming=ctx.streaming,
                session=ctx.session,
                pending_queue=ctx.pending_queue,
                ephemeral=ctx.ephemeral,
                run_extra_hooks_for_ephemeral=ctx.run_extra_hooks_for_ephemeral,
                hooks=ctx.hooks,
                hook_factories=ctx.hook_factories,
                tools=ctx.tools,
                request_context=ctx.request_context,
                provider_state=ctx.provider_state,
                initial_message=ctx.msg,
                events=ctx.events,
                commit_session=ctx.commit_session,
                bot=ctx.bot,
            )
        ctx.final_content = result.final_content
        ctx.all_messages = result.messages
        ctx.summary_checkpoint = result.summary_checkpoint
        ctx.provider_compaction_applied = result.provider_compaction_applied
        ctx.stop_reason = result.stop_reason
        ctx.failure_error_kind = result.failure_error_kind
        if (
            ctx.kind is TurnKind.USER
            and (ctx.delivery.route.channel, ctx.delivery.route.chat_id) in message_sends
            and (not result.had_injections or result.stop_reason == "empty_final_response")
        ):
            ctx.suppress_response = True
        ctx.usage = result.usage
        ctx.delivery.record_usage(result.round_usages)

    async def _persist_turn(self, ctx: TurnContext) -> None:
        session = ctx.require_session()

        if (
            ctx.kind is TurnKind.USER
            and (ctx.final_content is None or not ctx.final_content.strip())
            and not ctx.suppress_response
        ):
            ctx.final_content = EMPTY_FINAL_RESPONSE_MESSAGE

        latency_started_at = (
            ctx.run_started_at
            if ctx.kind is TurnKind.SYSTEM or turn_continuation.internal_continuation_inbound(ctx.msg.metadata)
            else ctx.turn_wall_started_at
        )
        ctx.turn_latency_ms = max(0, int((time.time() - latency_started_at) * 1000))
        ctx.delivery.record_latency(ctx.turn_latency_ms)
        assert ctx.transcript_input is not None
        ctx.save_skip = turn_continuation.save_skip_for_turn(
            message_metadata=ctx.msg.metadata,
            initial_message_count=ctx.transcript_input.message_count,
            input_persisted_early=ctx.input_persisted_early,
        )
        if ctx.usage is not None and not ctx.ephemeral:
            session.metadata["_last_usage"] = ctx.usage.to_dict()
        if ctx.kind is TurnKind.USER and not ctx.ephemeral:
            turn_continuation.record_iteration_limit(
                session.metadata, ctx.stop_reason,
            )
        await shield_and_drain(asyncio.to_thread(
            self._save_turn, session, ctx.all_messages, ctx.save_skip,
            turn_latency_ms=ctx.turn_latency_ms,
            summary_checkpoint=None if ctx.ephemeral else ctx.summary_checkpoint,
            input_persisted_early=ctx.input_persisted_early,
            store_images=ctx.commit_session,
        ))
        if (
            not ctx.ephemeral
            and ctx.provider_compaction_applied
            and ctx.summary_checkpoint is not None
        ):
            # The next request must rebuild from the portable checkpoint;
            # the opaque continuation predates that transcript rewrite.
            session.provider_state = None
        self._clear_pending_user_turn(session)
        self._clear_runtime_checkpoint(session)
        if ctx.commit_session:
            await self.sessions.state.finish_turn(session)
        if not ctx.ephemeral:
            await self.runtime_event_publisher.session_turn_persisted(
                ctx.msg,
                ctx.session_key,
                turn_id=ctx.turn_id,
                attributes=ctx.attributes,
            )

    async def _prepare_outbound(self, ctx: TurnContext) -> None:
        ctx.delivery.record_stop_reason(
            ctx.stop_reason,
            failure_error_kind=ctx.failure_error_kind,
        )
        if ctx.suppress_response:
            ctx.outbound = None
            return
        if ctx.kind is TurnKind.SYSTEM:
            ctx.outbound = ctx.delivery.background_response(
                ctx.final_content,
                stop_reason=ctx.stop_reason,
                streamed=ctx.streamed_content,
                latency_ms=ctx.turn_latency_ms,
            )
            return
        ctx.outbound = self._assemble_outbound(
            ctx.delivery.delivery_message,
            cast(str, ctx.final_content),
            ctx.stop_reason,
            ctx.streamed_content,
            turn_latency_ms=ctx.turn_latency_ms,
        )
        if ctx.ephemeral and ctx.outbound is not None:
            ctx.outbound.metadata["_stop_reason"] = ctx.stop_reason

    def _redact_persisted_tool_images(
        self,
        content: list[object],
    ) -> list[object]:
        filtered: list[object] = []
        for block in content:
            if not isinstance(block, dict):
                filtered.append(block)
                continue

            block_data = cast(dict[str, Any], block)
            image_url = cast(dict[str, Any], block_data.get("image_url", {}))
            if block_data.get("type") == "image_url" and str(
                image_url.get("url", "")
            ).startswith("data:image/"):
                internal_meta = cast(dict[str, Any], block_data.get("_meta") or {})
                path = cast(str, internal_meta.get("path", ""))
                reference = {"type": "text", "text": image_placeholder_text(path)}
                if not filtered or filtered[-1] != reference:
                    filtered.append(reference)
                continue

            filtered.append(block_data)

        return filtered

    @staticmethod
    def _validated_checkpoint_boundary(
        checkpoint: SessionSummaryCheckpoint | None,
        *,
        skip: int,
        message_count: int,
        session_key: str,
    ) -> int | None:
        """Return a checkpoint boundary only when it belongs to this turn."""
        if checkpoint is None:
            return None
        boundary = checkpoint.transcript_boundary
        if skip - 1 <= boundary <= message_count:
            return boundary
        logger.warning(
            "Ignoring invalid summary boundary {} outside [{}, {}] for {}",
            boundary,
            skip - 1,
            message_count,
            session_key,
        )
        return None

    def _save_turn(
        self,
        session: Session,
        messages: list[dict[str, Any]],
        skip: int,
        *,
        turn_latency_ms: int | None = None,
        summary_checkpoint: SessionSummaryCheckpoint | None = None,
        input_persisted_early: bool = False,
        store_images: bool = True,
    ) -> None:
        declared_tool_call_ids = {
            str(tc["id"])
            for m in session.messages
            if m.get("role") == "assistant"
            for tc_value in cast(Iterable[object], m.get("tool_calls") or [])
            if isinstance(tc_value, dict)
            for tc in (cast(dict[str, Any], tc_value),)
            if tc.get("id")
        }
        fulfilled_tool_call_ids = {
            str(m["tool_call_id"])
            for m in session.messages
            if m.get("role") == "tool" and m.get("tool_call_id")
        }
        last_assistant_idx: int | None = None
        saved_followup_ids: set[str] = set()
        checkpoint_boundary = self._validated_checkpoint_boundary(
            summary_checkpoint,
            skip=skip,
            message_count=len(messages),
            session_key=session.key,
        )

        # The trigger input may already be the session tail while still being
        # the first message after the replacement checkpoint.
        if summary_checkpoint is not None and checkpoint_boundary == skip - 1:
            insert_at = len(session.messages) - (1 if input_persisted_early else 0)
            session.commit_summary_checkpoint(
                summary_checkpoint.summary,
                insert_at=insert_at,
            )

        for message_index, message in enumerate(messages[skip:], start=skip):
            # Insert against the raw transcript index before filtering the
            # message so persistence cleanup cannot shift the H/Δ boundary.
            if summary_checkpoint is not None and checkpoint_boundary == message_index:
                session.commit_summary_checkpoint(summary_checkpoint.summary)

            entry = persisted_message(message)
            followup_id = entry.pop(PENDING_FOLLOWUP_ID_KEY, None)
            role, content = entry.get("role"), entry.get("content")
            if role == "assistant" and not content and not entry.get("tool_calls"):
                continue  # skip empty assistant messages — they poison session context
            if role == "tool":
                tool_call_id = entry.get("tool_call_id")
                tool_call_id_str = str(tool_call_id) if tool_call_id else ""
                if (
                    not tool_call_id_str
                    or tool_call_id_str not in declared_tool_call_ids
                    or tool_call_id_str in fulfilled_tool_call_ids
                ):
                    # Undeclared tool results corrupt future provider requests.
                    logger.warning(
                        "Dropping invalid tool result {} from session {} during persistence",
                        tool_call_id_str or "(missing id)",
                        session.key,
                    )
                    continue
                fulfilled_tool_call_ids.add(tool_call_id_str)
                # Preserve model-visible text for replay; redact only inline images.
                if isinstance(content, list):
                    filtered = self._redact_persisted_tool_images(
                        cast(list[object], content),
                    )
                    if not filtered:
                        # Preserve the tool_call/result pair after block filtering.
                        filtered = [
                            {"type": "text", "text": "[tool result omitted during persistence]"}
                        ]
                    entry["content"] = filtered
            elif role == "user" and isinstance(content, list):
                if not content:
                    continue
                if store_images and session.policy.persist:
                    entry["content"] = persist_user_image_blocks(
                        cast(list[object], content),
                        session_key=session.key,
                        attachment_service=self.attachment_service,
                    )
            entry.setdefault("timestamp", datetime.now().isoformat())
            session.messages.append(entry)
            if role == "user" and isinstance(followup_id, str) and followup_id:
                saved_followup_ids.add(followup_id)
            if role == "assistant":
                last_assistant_idx = len(session.messages) - 1
                declared_tool_call_ids.update(
                    str(tc["id"])
                    for tc_value in cast(
                        Iterable[object],
                        entry.get("tool_calls") or [],
                    )
                    if isinstance(tc_value, dict)
                    for tc in (cast(dict[str, Any], tc_value),)
                    if tc.get("id")
                )
        if summary_checkpoint is not None and checkpoint_boundary == len(messages):
            session.commit_summary_checkpoint(summary_checkpoint.summary)
        if turn_latency_ms is not None and last_assistant_idx is not None:
            session.messages[last_assistant_idx]["latency_ms"] = int(turn_latency_ms)
        session.consumed_followup_ids |= saved_followup_ids
        session.updated_at = datetime.now()

    def _persist_subagent_followup(self, session: Session, msg: InboundMessage) -> bool:
        if not msg.content:
            return False
        metadata_value = cast(object, msg.metadata)
        task_id = (
            msg.metadata.get("subagent_task_id")
            if isinstance(metadata_value, dict)
            else None
        )
        if task_id and any(
            m.get("injected_event") == "subagent_result" and m.get("subagent_task_id") == task_id
            for m in session.messages
        ):
            return False
        session.add_message(
            "assistant",
            msg.content,
            sender_id=msg.sender_id,
            injected_event="subagent_result",
            subagent_task_id=task_id,
        )
        return True

    async def _set_runtime_checkpoint(
        self,
        session: Session,
        payload: dict[str, Any],
    ) -> None:
        await self.sessions.state.checkpoint_view(session, payload)

    def _mark_pending_user_turn(self, session: Session) -> None:
        session.metadata[self._PENDING_USER_TURN_KEY] = True

    def _clear_pending_user_turn(self, session: Session) -> None:
        session.metadata.pop(self._PENDING_USER_TURN_KEY, None)

    def _clear_runtime_checkpoint(self, session: Session) -> None:
        if self._RUNTIME_CHECKPOINT_KEY in session.metadata:
            session.metadata.pop(self._RUNTIME_CHECKPOINT_KEY, None)

    async def process_direct(
        self,
        content: str,
        session_key: str = "cli:direct",
        channel: str = "cli",
        chat_id: str = "direct",
        sender_id: str = "user",
        media: list[str] | None = None,
        on_progress: Callable[..., Awaitable[None]] | None = None,
        on_stream: Callable[[str], Awaitable[None]] | None = None,
        on_stream_end: Callable[..., Awaitable[None]] | None = None,
        ephemeral: bool = False,
        _run_extra_hooks_for_ephemeral: bool = False,
        hooks: list[AgentHook] | None = None,
        hook_factories: list[AgentTurnHookFactory] | None = None,
        tools: ToolRegistry | None = None,
        runtime: LLMRuntime | None = None,
        on_runtime_admitted: Callable[[LLMRuntime], Awaitable[None]] | None = None,
        attributes: Mapping[str, Any] | None = None,
        _session_policy: SessionPolicy | None = None,
        bot_id: str | None = None,
    ) -> OutboundMessage | None:
        """Process an external message directly and return the outbound payload.

        ``ephemeral`` skips Memory journaling and extra hooks. SDK temporary
        turns also supply a non-persistent policy for a detached session.
        """
        if channel == "system":
            raise ValueError("channel 'system' is reserved for internal messages")
        metadata: dict[str, Any] = {}
        if bot_id:
            mark_trusted_bot_id(metadata, bot_id)
        msg = InboundMessage(
            channel=channel, sender_id=sender_id, chat_id=chat_id,
            content=content, media=media or [],
            metadata=metadata,
        )
        # Share the dispatch lock so direct calls serialize with bus turns.
        lock = self._get_session_lock(session_key)
        with self.bus.admission.activity():
            temporary_parent = False
            delivery: TurnDelivery | None = None
            try:
                async with lock:
                    kwargs: dict[str, Any] = {
                        "session_key": session_key,
                        "on_progress": on_progress,
                        "on_stream": on_stream,
                        "on_stream_end": on_stream_end,
                        "ephemeral": ephemeral,
                    }
                    if _session_policy is not None:
                        # Isolate per-run state before any early save or checkpoint;
                        # the cached conversation must survive a temporary SDK turn.
                        session = (await self.sessions.state.read(session_key) or Session(key=session_key)
                                   if not _session_policy.persist
                                   else await self.sessions.state.get(session_key))
                        temporary_parent = not _session_policy.persist and not session.persisted
                        session.policy = SessionPolicy(
                            persist=session.policy.persist and _session_policy.persist,
                            log_content=session.policy.log_content and _session_policy.log_content,
                            disabled_tools=session.policy.disabled_tools | _session_policy.disabled_tools,
                            allow_memory=_session_policy.allow_memory,
                            include_persona=(
                                session.policy.include_persona
                                and _session_policy.include_persona
                            ),
                        )
                        kwargs["session"] = session
                    if _run_extra_hooks_for_ephemeral:
                        kwargs["run_extra_hooks_for_ephemeral"] = True
                    if hooks is not None:
                        kwargs["hooks"] = hooks
                    if hook_factories is not None:
                        kwargs["hook_factories"] = hook_factories
                    if tools is not None:
                        kwargs["tools"] = tools
                    if runtime is not None:
                        kwargs["runtime"] = runtime
                    if on_runtime_admitted is not None:
                        kwargs["on_runtime_admitted"] = on_runtime_admitted
                    if attributes is not None:
                        kwargs["attributes"] = dict(attributes)
                    delivery = self.turn_delivery_factory.create(msg, session_key)
                    kwargs["delivery"] = delivery
                    try:
                        return await self._process_message(msg, **kwargs)
                    finally:
                        if temporary_parent:
                            parent = self.sessions.state.peek_header(session_key)
                            if parent is not None and not parent.policy.persist:
                                await self.sessions.state.delete(session_key, expected_generation=parent.generation)
            finally:
                await self.runtime_event_publisher.run_status_changed(msg, session_key, "idle")
                if delivery is not None:
                    self.runtime_event_publisher.clear_turn(session_key, run_id=delivery.run_id)

    def _get_session_lock(self, session_key: str) -> asyncio.Lock:
        lock = self._session_locks.get(session_key)
        if lock is None:
            lock = asyncio.Lock()
            self._session_locks[session_key] = lock
        return lock
