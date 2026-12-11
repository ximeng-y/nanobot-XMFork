from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any, Callable

from loguru import logger as default_logger

from nanobot.attachments.runtime import get_attachment_service
from nanobot.attachments.service import AttachmentService
from nanobot.channels.websocket.attachment_http import AttachmentHTTP
from nanobot.channels.websocket.attachment_policy import AttachmentIngressLimits
from nanobot.channels.websocket.attachment_store import AttachmentStore
from nanobot.config.loader import get_config_path
from nanobot.webui.automation_routes import WebUIAutomationRoutes
from nanobot.webui.bots_api import BotsGatewayService
from nanobot.webui.gateway_endpoint import WebUIGatewayEndpoint
from nanobot.webui.gateway_tokens import GatewayTokenStore
from nanobot.webui.ingress_policy import WebUIIngressPolicy
from nanobot.webui.interactive_ui import InteractiveUIRepairService
from nanobot.webui.media_gateway import WebUIMediaGateway
from nanobot.webui.memory import WebUIMemoryService
from nanobot.webui.session_projection import WebUISessionProjection
from nanobot.webui.settings_services import WebUISettingsServices
from nanobot.webui.temporary_chats import WebUITemporaryChats
from nanobot.webui.transcript import WebUITranscriptRecorder
from nanobot.webui.workspaces import WebUIWorkspaceController
from nanobot.webui.ws_http import GatewayHTTPHandler

if TYPE_CHECKING:
    from nanobot.agent.memory import MemoryStore
    from nanobot.agent.subagent import SubagentManager
    from nanobot.bus.queue import MessageBus
    from nanobot.channels.websocket.runtime import WebSocketConfig
    from nanobot.cron.service import CronService
    from nanobot.session.manager import Session, SessionManager
    from nanobot.triggers.local_store import LocalTriggerStore
    from nanobot.utils.llm_runtime import LLMRuntime


@dataclass(frozen=True)
class GatewayServices:
    """Explicit dependencies shared by WebSocket transport and HTTP routes."""

    http: GatewayHTTPHandler
    endpoint: WebUIGatewayEndpoint
    settings: WebUISettingsServices
    tokens: GatewayTokenStore
    media: WebUIMediaGateway
    memory: WebUIMemoryService
    uploads: AttachmentHTTP
    attachments: AttachmentService
    ingress: WebUIIngressPolicy
    transcripts: WebUITranscriptRecorder
    workspaces: WebUIWorkspaceController
    temporary_chats: WebUITemporaryChats
    interactive_ui_repair: InteractiveUIRepairService
    session_projection: WebUISessionProjection
    bots: BotsGatewayService | None
    session_manager: SessionManager | None
    cron_service: CronService | None
    local_trigger_store: LocalTriggerStore | None
    cron_pending_job_ids: Callable[[str], set[str]] | None
    local_trigger_pending_ids: Callable[[str], set[str]] | None


def build_gateway_services(
    *,
    config: WebSocketConfig,
    bus: MessageBus,
    session_manager: SessionManager | None,
    static_dist_path: Path | None,
    workspace_path: Path,
    default_restrict_to_workspace: bool,
    config_path: Path | None = None,
    runtime_model_name: Callable[[], str | None] | None,
    turn_runtime_resolver: Callable[[Session, Mapping[str, Any] | None], Awaitable[LLMRuntime | None]] | None = None,
    session_lock: Callable[[str], asyncio.Lock] | None = None,
    refresh_runtime_config: Callable[[], None] | None = None,
    runtime_surface: str,
    runtime_capabilities_overrides: dict[str, Any] | None,
    disabled_skills: set[str] | None = None,
    cron_service: CronService | None = None,
    local_trigger_store: LocalTriggerStore | None = None,
    cron_pending_job_ids: Callable[[str], set[str]] | None = None,
    local_trigger_pending_ids: Callable[[str], set[str]] | None = None,
    bots: BotsGatewayService | None = None,
    global_store: Callable[[], MemoryStore] | None = None,
    local_store: Callable[[str], MemoryStore] | None = None,
    channel_feature_action: Callable[..., Any] | None = None,
    channel_runtime_status: Callable[[], dict[str, Any]] | None = None,
    mcp_runtime_status: Callable[[], Mapping[str, str]] | None = None,
    mcp_reload: Callable[[], Awaitable[dict[str, Any]]] | None = None,
    image_generation_reload: Callable[[], Awaitable[dict[str, Any]]] | None = None,
    skill_state_action: Callable[[set[str]], None] | None = None,
    recovery_action: Callable[[str, dict[str, Any]], Awaitable[dict[str, Any]]] | None = None,
    subagent_manager: SubagentManager | None = None,
    discard_session: Callable[[str], Awaitable[None]] | None = None,
    logger: Any = default_logger,
) -> GatewayServices:
    settings = WebUISettingsServices.create(
        config_path or get_config_path(),
        rename_model_preset=(
            session_manager.rename_model_preset
            if session_manager is not None
            else None
        ),
        refresh_runtime_config=refresh_runtime_config,
    )
    attachment_sessions_root = (
        session_manager.sessions_dir.parent
        if session_manager is not None
        else config_path.parent / "sessions"
        if config_path is not None
        else get_config_path().parent / "sessions"
    )
    attachments = get_attachment_service(
        data_dir=(config_path or settings.config.path).parent,
        sessions_root=attachment_sessions_root,
        config=settings.config.load().attachments,
    )
    tokens = GatewayTokenStore()
    ingress = WebUIIngressPolicy(attachments=AttachmentIngressLimits(
        max_count=config.uploads.max_count,
        max_file_bytes=config.uploads.max_file_bytes,
        max_total_bytes=config.uploads.max_total_bytes,
        max_video_count=config.uploads.max_video_count,
        max_video_bytes=config.uploads.max_video_bytes,
    ))
    minimum_frame_bytes = ingress.minimum_full_policy_frame_bytes()
    if config.max_message_bytes < minimum_frame_bytes:
        logger.warning(
            "WebSocket maxMessageBytes={} is below the WebUI ingress policy capacity={}; "
            "policy-valid messages may still hit the transport frame guard",
            config.max_message_bytes,
            minimum_frame_bytes,
        )
    media = WebUIMediaGateway(
        workspace_path=workspace_path,
        logger=logger,
        attachments=attachments,
    )
    memory = WebUIMemoryService(
        workspace_path,
        bot_workspace=(bots.bot_workspace if bots is not None else None),
        global_store=global_store,
        local_store=local_store,
    )
    uploads = AttachmentHTTP(AttachmentStore(
        attachments.data_dir / "media" / "websocket",
        limits=ingress.attachments,
        max_pending=config.uploads.max_pending,
        max_pending_bytes=config.uploads.max_pending_bytes,
        managed_store=attachments.store,
    ))
    transcripts = WebUITranscriptRecorder(session_manager, log=logger)
    workspaces = WebUIWorkspaceController(
        session_manager=session_manager,
        default_workspace=workspace_path,
        default_restrict_to_workspace=default_restrict_to_workspace,
    )
    temporary_chats = WebUITemporaryChats(
        bus=bus,
        session_manager=session_manager,
        workspaces=workspaces,
        logger=logger,
        retain_attachment_paths=attachments.retain_temporary_paths,
        release_attachment_paths=attachments.release_temporary_paths,
    )
    session_projection = WebUISessionProjection(session_manager, subagent_manager=subagent_manager, log=logger)
    http = GatewayHTTPHandler(
        config=config,
        session_manager=session_manager,
        static_dist_path=static_dist_path,
        runtime_model_name=runtime_model_name,
        runtime_surface=runtime_surface,
        runtime_capabilities_overrides=runtime_capabilities_overrides,
        bus=bus,
        tokens=tokens,
        media=media,
        memory=memory,
        bots=bots,
        attachments=attachments,
        uploads=uploads,
        ingress=ingress,
        workspaces=workspaces,
        settings=settings,
        skills_workspace_path=workspace_path,
        disabled_skills=disabled_skills,
        automation_routes=WebUIAutomationRoutes(
            session_manager=session_manager,
            workspaces=workspaces,
            cron_service=cron_service,
            local_trigger_store=local_trigger_store,
            cron_pending_job_ids=cron_pending_job_ids,
            local_trigger_pending_ids=local_trigger_pending_ids,
            channel_runtime_status=channel_runtime_status,
            log=logger,
        ),
        channel_feature_action=channel_feature_action,
        channel_runtime_status=channel_runtime_status,
        mcp_runtime_status=mcp_runtime_status,
        mcp_reload=mcp_reload,
        image_generation_reload=image_generation_reload,
        skill_state_action=skill_state_action,
        recovery_action=recovery_action,
        subagent_manager=subagent_manager,
        discard_session=discard_session,
        log=logger,
    )
    endpoint = WebUIGatewayEndpoint(config=config, http=http, tokens=tokens)
    return GatewayServices(
        http=http,
        endpoint=endpoint,
        settings=settings,
        tokens=tokens,
        media=media,
        memory=memory,
        uploads=uploads,
        attachments=attachments,
        ingress=ingress,
        transcripts=transcripts,
        workspaces=workspaces,
        temporary_chats=temporary_chats,
        interactive_ui_repair=InteractiveUIRepairService(
            session_manager=session_manager, temporary_chats=temporary_chats,
            turn_runtime_resolver=turn_runtime_resolver,
            session_lock=session_lock,
        ),
        session_projection=session_projection,
        bots=bots,
        session_manager=session_manager,
        cron_service=cron_service,
        local_trigger_store=local_trigger_store,
        cron_pending_job_ids=cron_pending_job_ids,
        local_trigger_pending_ids=local_trigger_pending_ids,
    )
