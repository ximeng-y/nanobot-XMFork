from __future__ import annotations

import asyncio
import hashlib
import json
import re
import time
import uuid
from collections.abc import Awaitable, Callable, Mapping
from copy import deepcopy
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any, Literal, Protocol, cast

from loguru import logger
from websockets.asyncio.server import ServerConnection

from nanobot.bus.events import (
    INBOUND_META_LOCAL_MEDIA,
    INBOUND_META_MODEL_OPTIONS,
    INBOUND_META_USER_SHELL,
)
from nanobot.channels.websocket.attachment_policy import validate_attachment_batch
from nanobot.channels.websocket.attachment_store import AttachmentUploadError
from nanobot.command.application import builtin_command_starts_agent_turn
from nanobot.command.builtin import USER_SHELL_COMMAND
from nanobot.providers.model_options import ModelOptions, ModelOptionsPayload
from nanobot.runtime_admission import RuntimeMaintenanceError
from nanobot.runtime_context import (
    RUNTIME_CONTEXT_INPUT_META,
    WEBUI_QUOTE_METADATA,
    RuntimeContextBlock,
    webui_quote_runtime_context,
)
from nanobot.security.workspace_access import (
    WORKSPACE_SCOPE_METADATA_KEY,
    WorkspaceScopeError,
)
from nanobot.session.conversation import (
    CONVERSATION_NODE_META,
    CONVERSATION_OPERATION_META,
    CONVERSATION_REPLAY_NODE_META,
    CONVERSATION_REQUEST_DESCRIPTOR_META,
)
from nanobot.session.display_history import HISTORY_GENERATION_METADATA_KEY, HistoryReader
from nanobot.session.manager import Session
from nanobot.session.memory_settings import SESSION_MEMORY_METADATA_KEY, parse_preference_updates
from nanobot.session.sqlite_store import SessionConflictError
from nanobot.session.turn_continuation import SKIP_USER_PERSIST_META
from nanobot.session.webui_turns import (
    clear_websocket_turn_if_current,
    clear_websocket_turns,
    latest_live_websocket_turn,
    live_websocket_turns,
    register_queued_websocket_turn_if_idle,
)
from nanobot.utils.cancellation import shield_and_drain
from nanobot.utils.helpers import detect_image_mime, safe_filename
from nanobot.utils.prompt_templates import render_template
from nanobot.webui.attachments import inspect_local_attachment
from nanobot.webui.bots_api import BotsAPIError, WebUIChatBotIdentity
from nanobot.webui.cli_apps_api import normalize_cli_app_mentions
from nanobot.webui.conversation import (
    ConversationNodeView,
    PreparedDispatch,
    WebUIConversationError,
    WebUIConversationService,
)
from nanobot.webui.file_preview import (
    WebUIFilePreviewError,
    file_preview_availability_payload,
    file_preview_payload,
    file_reference_payload,
)
from nanobot.webui.forking import handle_webui_fork_chat
from nanobot.webui.gateway_services import GatewayServices
from nanobot.webui.interactive_ui import MAX_AUTO_REPAIR_ATTEMPTS, InteractiveUIError
from nanobot.webui.mcp_presets_api import normalize_mcp_preset_mentions
from nanobot.webui.metadata import (
    WEBSOCKET_TURN_OWNER_METADATA_KEY,
    WEBUI_RESTART_CONTROL_METADATA_KEY,
    WEBUI_SYSTEM_COMMAND_TURN_PREFIX,
)
from nanobot.webui.session_access import (
    SessionMention,
    WebuiSessionAccess,
    session_mentions_runtime_context,
)
from nanobot.webui.session_identity import is_valid_webui_chat_id, webui_session_key
from nanobot.webui.session_memory import (
    admit_session_memory,
    has_user_chat_activity,
    read_session_memory_settings,
)
from nanobot.webui.temporary_chats import TemporaryChatError
from nanobot.webui.transcript import build_conversation_thread_response
from nanobot.webui.transcription_ws import webui_transcription_event

if TYPE_CHECKING:
    from nanobot.webui.outbound_delivery import WebUIOutboundDelivery

_WEBUI_REQUEST_CACHE_TTL_S = 5 * 60.0
_WEBUI_REQUEST_CACHE_MAX = 256
_WEBUI_REQUEST_ID_RE = re.compile(r"[A-Za-z0-9._:-]{1,128}")
_CONVERSATION_ACTIONS = {
    "conversation.select_version",
    "conversation.edit_user",
    "conversation.edit_assistant",
    "conversation.retry",
}


@dataclass(frozen=True)
class WebUIRequestResult:
    result: Any = None
    status: int | None = None
    message: str | None = None
    kind: str | None = None


@dataclass
class WebUIRequestOperation:
    action: str
    payload_digest: bytes
    task: asyncio.Task[WebUIRequestResult]
    completed_at: float | None = None


@dataclass(frozen=True)
class _ConversationAttachments:
    media_paths: tuple[str, ...]
    metadata: tuple[dict[str, Any], ...]
    managed_ids: tuple[str, ...]
    temporary_owner: object | None = None
    temporary_chat_id: str | None = None
    temporary_paths: tuple[str, ...] = ()


class WebUICommandTransport(Protocol):
    """Typed transport capabilities consumed by WebUI command orchestration."""

    def is_allowed(self, sender_id: str) -> bool: ...

    def webui_subscribers(self, chat_id: str) -> tuple[ServerConnection, ...]: ...

    def webui_connection_chats(self, connection: ServerConnection) -> tuple[str, ...]: ...

    def webui_attach(self, connection: ServerConnection, chat_id: str) -> None: ...

    def webui_detach(self, connection: ServerConnection, chat_id: str) -> None: ...

    def webui_clear_connection_default(self, connection: ServerConnection) -> None: ...

    async def webui_send_event(
        self,
        connection: ServerConnection,
        event: str,
        **fields: Any,
    ) -> None: ...

    async def webui_send_raw(
        self,
        connection: ServerConnection,
        raw: str,
        *,
        label: str = "",
    ) -> None: ...

    async def webui_dispatch_message(
        self,
        *,
        sender_id: str,
        chat_id: str,
        content: str,
        media: list[str] | None,
        metadata: dict[str, Any],
        is_dm: bool,
        require_existing_session: bool,
        session_generation: str | None,
    ) -> None: ...


class WebUICommandRouter:
    """Own WebUI command semantics while a transport host owns raw connections."""

    def __init__(
        self, transport: WebUICommandTransport, gateway: GatewayServices, *, outbound: WebUIOutboundDelivery,
    ) -> None:
        self._transport = transport
        self._outbound = outbound
        self.gateway = gateway
        self._http_router = gateway.http
        self._media = gateway.media
        self._uploads = gateway.uploads
        self._attachments = gateway.attachments
        self._ingress = gateway.ingress
        self._transcripts = gateway.transcripts
        self._workspaces = gateway.workspaces
        self._temporary_chats = gateway.temporary_chats
        self._bots = gateway.bots
        self._session_projection = gateway.session_projection
        self._webui_connections = gateway.endpoint.webui_connections
        self._conversation = WebUIConversationService(
            gateway.session_manager,
            gateway.attachments,
        )
        self._outbound.set_conversation_path_publisher(self.publish_conversation_path)
        self._session_access = (
            WebuiSessionAccess(gateway.session_manager)
            if gateway.session_manager is not None
            else None
        )
        self.request_tasks: dict[
            tuple[ServerConnection, str],
            asyncio.Task[None],
        ] = {}
        self.request_operations: dict[str, WebUIRequestOperation] = {}
        self.request_locks: dict[ServerConnection, asyncio.Lock] = {}
        self._background_lock = asyncio.Lock()
        self._accepted_messages: dict[tuple[str, str], float] = {}
        self._message_locks: dict[tuple[str, str], tuple[asyncio.Lock, int]] = {}

    def workspace_project_selection_available(self, connection: ServerConnection) -> bool:
        return self._bots is None and connection in self._webui_connections

    @staticmethod
    def _bot_identity_fields(identity: WebUIChatBotIdentity) -> dict[str, Any]:
        return identity.public_fields()

    def _is_external_session_reference(self, value: object) -> bool:
        """Treat a raw channel session key as foreign to WebUI command scope."""
        return (
            self._bots is not None
            and isinstance(value, str)
            and self._bots.is_external_session_key(value)
        )

    def _external_session_field(self, payload: Mapping[str, Any]) -> str | None:
        for field in ("session_key", "key", "chat_id", "source_chat_id"):
            if self._is_external_session_reference(payload.get(field)):
                return field
        return None

    async def _send_bot_error(
        self,
        connection: ServerConnection,
        error: BotsAPIError,
        *,
        chat_id: str | None = None,
        request_id: str | None = None,
        detail: str | None = None,
    ) -> None:
        fields: dict[str, Any] = {
            "detail": detail or error.kind or "bot_request_rejected",
            "reason": error.message,
            "status": error.status,
        }
        if error.kind is not None:
            fields["kind"] = error.kind
        if chat_id is not None:
            fields["chat_id"] = chat_id
        if request_id is not None:
            fields["request_id"] = request_id
        await self._transport.webui_send_event(connection, "error", **fields)

    async def _identity_for_chat(
        self, chat_id: str, *, temporary: bool = False,
    ) -> WebUIChatBotIdentity | None:
        if self._bots is None:
            return None
        identity = await self._bots.identity_for_chat(chat_id)
        if identity is None and not temporary:
            identity = await self._bots.stage_new_chat(chat_id)
        return identity

    @staticmethod
    def _validate_bot_scope_request(
        identity: WebUIChatBotIdentity,
        envelope: Mapping[str, Any],
    ) -> None:
        raw_scope = envelope.get(WORKSPACE_SCOPE_METADATA_KEY)
        if raw_scope is None:
            return
        if not isinstance(raw_scope, Mapping):
            raise WorkspaceScopeError("invalid workspace scope", status=400)
        scope = cast(Mapping[str, object], raw_scope)
        raw_path = scope.get("project_path") or scope.get("path")
        if raw_path is not None:
            if not isinstance(raw_path, str) or not raw_path:
                raise WorkspaceScopeError("invalid project path", status=400)
            requested_path = Path(raw_path).expanduser().resolve(strict=False)
            if requested_path != identity.workspace_scope.project_path:
                raise WorkspaceScopeError("project_locked", status=409)
        raw_mode = scope.get("access_mode")
        if raw_mode not in (None, "", "default") and raw_mode != identity.access_mode:
            raise WorkspaceScopeError("bot_access_mode_mismatch", status=409)

    @staticmethod
    def _bot_scope_update_mode(envelope: Mapping[str, Any]) -> str:
        raw_scope = envelope.get(WORKSPACE_SCOPE_METADATA_KEY)
        if not isinstance(raw_scope, Mapping):
            raise WorkspaceScopeError("workspace_scope is required", status=400)
        scope = cast(Mapping[str, object], raw_scope)
        extra = set(scope) - {"access_mode"}
        if extra:
            raise WorkspaceScopeError("project_locked", status=409)
        access_mode = scope.get("access_mode")
        if access_mode not in {"restricted", "full"}:
            raise WorkspaceScopeError(
                "access_mode must be 'restricted' or 'full'",
                status=400,
            )
        return cast(str, access_mode)

    async def send_webui_protocol_error(
        self,
        connection: ServerConnection,
        detail: str,
        *,
        request_id: str | None = None,
    ) -> None:
        await self._transport.webui_send_event(
            connection, "error", detail=detail,
            **({"request_id": request_id} if request_id is not None else {}),
        )

    async def attach_webui_fork(
        self,
        connection: ServerConnection,
        *,
        fork_id: str,
        fork_key: str,
        request_id: str | None = None,
    ) -> None:
        scope = await self._workspaces.async_scope_for_session_key(fork_key)
        identity = await self._identity_for_chat(fork_id) if self._bots is not None else None
        bot_fields = self._bot_identity_fields(identity) if identity is not None else {}
        attached_fields = await self._session_projection.attach_fields(fork_key)
        if identity is not None:
            attached_fields["model_preset_explicit"] = (
                attached_fields.get("model_preset") is not None
            )
        self._transport.webui_attach(connection, fork_id)
        await self._transport.webui_send_event(
            connection,
            "attached",
            chat_id=fork_id,
            **({"request_id": request_id} if request_id is not None else {}),
            **bot_fields,
            **attached_fields,
        )
        await self._transport.webui_send_event(
            connection,
            "session_updated",
            chat_id=fork_id,
            scope="metadata",
            **(
                {"workspace_scope": scope.payload()}
                if identity is None
                else {}
            ),
            **bot_fields,
        )
        await self._outbound.hydrate(fork_id)

    async def discard_owned_chat(
        self,
        connection: ServerConnection,
        chat_id: str,
    ) -> None:
        await self._temporary_chats.discard(connection, chat_id)
        if self._bots is not None:
            self._bots.discard_draft(chat_id)
        self._transport.webui_detach(connection, chat_id)
        clear_websocket_turns(chat_id)
        self._outbound.discard(chat_id)

    async def cleanup_connection(self, connection: ServerConnection) -> None:
        """Release command-owned state associated with one transport connection."""
        chat_ids = self._transport.webui_connection_chats(connection)
        for chat_id in chat_ids:
            if self._temporary_chats.owns(connection, chat_id):
                await self.discard_owned_chat(connection, chat_id)
            else:
                self._transport.webui_detach(connection, chat_id)
        for chat_id in self._temporary_chats.chat_ids_for_owner(connection):
            await self.discard_owned_chat(connection, chat_id)
        if self._bots is not None:
            self._bots.clear_drafts(chat_ids)
        self._transport.webui_clear_connection_default(connection)
        self.gateway.endpoint.discard_connection(connection)
        self._http_router.session_views.release(connection)
        self.discard_request_lock_if_idle(connection)

    async def broadcast_webui_event(self, event: str, **fields: Any) -> None:
        for connection in tuple(self._webui_connections):
            await self._transport.webui_send_event(connection, event, **fields)

    async def broadcast_user_message(
        self,
        origin: ServerConnection,
        chat_id: str,
        text: str,
        *,
        turn_id: str | None,
        starts_turn: bool,
        waiting_for_model: bool,
        media: list[dict[str, Any]],
        cli_apps: list[dict[str, Any]],
        mcp_presets: list[dict[str, Any]],
        session_mentions: list[SessionMention],
    ) -> None:
        body: dict[str, Any] = {
            "event": "user_message",
            "chat_id": chat_id,
            "text": text,
            "starts_turn": starts_turn,
        }
        if turn_id is not None:
            body["turn_id"] = turn_id
            body["input_id"] = f"user:{turn_id}"
        if waiting_for_model:
            body["waiting_for_model"] = True
        if media:
            body["media_urls"] = media
        if cli_apps:
            body["cli_apps"] = cli_apps
        if mcp_presets:
            body["mcp_presets"] = mcp_presets
        if session_mentions:
            body["session_mentions"] = session_mentions
        live_turn = latest_live_websocket_turn(chat_id)
        if live_turn is not None and live_turn[1] is not None:
            body["started_at"], body["active_turn_id"] = live_turn
        raw = json.dumps(body, ensure_ascii=False)
        for connection in self._transport.webui_subscribers(chat_id):
            if connection is not origin:
                await self._transport.webui_send_raw(connection, raw, label=" user_message ")

    async def workspace_scope_or_error(
        self,
        connection: ServerConnection,
        resolver: Callable[[], Awaitable[Any]],
        *,
        chat_id: str | None = None,
        turn_id: str | None = None,
        request_id: str | None = None,
    ) -> Any | None:
        try:
            return await resolver()
        except WorkspaceScopeError as exc:
            await self._transport.webui_send_event(
                connection,
                "error",
                detail="workspace_scope_rejected",
                reason=exc.message,
                **({"request_id": request_id} if request_id is not None else {}),
                **({"chat_id": chat_id} if chat_id else {}),
                **({"turn_id": turn_id} if turn_id else {}),
            )
            return None

    async def dispatch_legacy_message(
        self,
        connection: ServerConnection,
        client_id: str,
        chat_id: str,
        content: str,
    ) -> None:
        """Authorize legacy text frames through the same workspace boundary."""
        if self._is_external_session_reference(chat_id):
            await self._transport.webui_send_event(
                connection,
                "error",
                detail="session_read_only",
                kind="session_read_only",
                status=409,
                chat_id=chat_id,
            )
            return
        identity: WebUIChatBotIdentity | None = None
        if self._bots is not None:
            try:
                identity = await self._identity_for_chat(chat_id)
            except BotsAPIError as exc:
                await self._send_bot_error(connection, exc, chat_id=chat_id)
                return
            if identity is None:
                await self._transport.webui_send_event(
                    connection,
                    "error",
                    detail="bot_binding_unavailable",
                    chat_id=chat_id,
                )
                return
            if identity.deleted:
                await self._transport.webui_send_event(
                    connection,
                    "error",
                    detail="session_read_only",
                    kind="session_read_only",
                    status=409,
                    chat_id=chat_id,
                )
                return
            scope = identity.workspace_scope
        else:
            scope = await self.workspace_scope_or_error(
                connection,
                lambda: self._workspaces.scope_for_message(
                    {}, chat_id=chat_id, chat_running=False,
                    can_change_project=self.workspace_project_selection_available(connection),
                ),
                chat_id=chat_id,
            )
        if scope is None:
            return
        metadata: dict[str, Any] = {
            "remote": getattr(connection, "remote_address", None),
            WORKSPACE_SCOPE_METADATA_KEY: scope.metadata(),
        }
        if identity is not None:
            metadata.update(identity.metadata())
        await self._transport.webui_dispatch_message(
            sender_id=client_id, chat_id=chat_id, content=content,
            media=None,
            metadata=metadata,
            is_dm=False,
            require_existing_session=False,
            session_generation=None,
        )

    async def dispatch(
        self,
        connection: ServerConnection,
        client_id: str,
        envelope: dict[str, Any],
    ) -> None:
        """Execute one typed WebUI command."""
        command_type = envelope.get("type")
        if command_type == "webui_request":
            await self.start_webui_request(connection, envelope, client_id=client_id)
            return
        request_id: str | None = None
        if command_type in ("new_chat", "new_temporary_chat", "fork_chat") and "request_id" in envelope:
            raw_request_id = envelope["request_id"]
            if not isinstance(raw_request_id, str) or _WEBUI_REQUEST_ID_RE.fullmatch(raw_request_id) is None:
                await self.send_webui_protocol_error(connection, "invalid chat request_id")
                return
            request_id = raw_request_id
        request_fields = {"request_id": request_id} if request_id is not None else {}
        if command_type == "new_chat":
            new_id = str(uuid.uuid4())
            identity: WebUIChatBotIdentity | None = None
            if self._bots is not None:
                if (
                    connection not in self._webui_connections
                    and ("bot_id" in envelope or "access_mode" in envelope)
                ):
                    await self._transport.webui_send_event(
                        connection,
                        "error",
                        detail="access_denied",
                        **request_fields,
                    )
                    return
                try:
                    identity = await self._bots.stage_new_chat(
                        new_id,
                        bot_id=envelope.get("bot_id", "default"),
                        access_mode=envelope.get("access_mode"),
                    )
                except BotsAPIError as exc:
                    await self._send_bot_error(
                        connection,
                        exc,
                        request_id=request_id,
                    )
                    return
                scope = identity.workspace_scope
            else:
                scope = await self.workspace_scope_or_error(
                    connection,
                    lambda: self._workspaces.scope_for_new_chat(
                        envelope,
                        can_change_project=self.workspace_project_selection_available(connection),
                    ),
                    request_id=request_id,
                )
            if scope is None:
                return
            if await self.workspace_scope_or_error(
                connection,
                lambda: self._workspaces.stage_scope(new_id, scope),
                request_id=request_id,
            ) is None:
                if self._bots is not None:
                    self._bots.discard_draft(new_id)
                return
            self._transport.webui_attach(connection, new_id)
            await self._transport.webui_send_event(
                connection,
                "attached",
                chat_id=new_id,
                **request_fields,
                **(self._bot_identity_fields(identity) if identity is not None else {}),
                **(await self._session_projection.attach_fields(webui_session_key(new_id))),
                **(
                    {"model_preset_explicit": False}
                    if identity is not None
                    else {}
                ),
            )
            await self._transport.webui_send_event(
                connection,
                "session_updated",
                chat_id=new_id,
                scope="metadata",
                **(
                    {"workspace_scope": scope.payload()}
                    if identity is None
                    else {}
                ),
                **(self._bot_identity_fields(identity) if identity is not None else {}),
            )
            await self._outbound.hydrate(new_id)
            return
        if command_type == "new_temporary_chat":
            new_id = str(uuid.uuid4())
            identity = None
            try:
                if self._bots is not None:
                    identity = await self._bots.stage_new_chat(
                        new_id,
                        bot_id=envelope.get("bot_id", "default"),
                        access_mode=envelope.get("access_mode"),
                    )
                new_id = await self._temporary_chats.create(
                    connection,
                    trusted_webui=connection in self._webui_connections,
                    chat_id=new_id,
                    workspace_scope=(
                        identity.workspace_scope if identity is not None else None
                    ),
                    bot_id=identity.bot_id if identity is not None else None,
                    bot_name=identity.bot_name if identity is not None else None,
                )
            except TemporaryChatError as exc:
                if self._bots is not None:
                    self._bots.discard_draft(new_id)
                await self._transport.webui_send_event(
                    connection, "error", detail=exc.detail, **request_fields,
                )
                return
            except BotsAPIError as exc:
                if self._bots is not None:
                    self._bots.discard_draft(new_id)
                await self._send_bot_error(
                    connection,
                    exc,
                    request_id=request_id,
                )
                return
            self._transport.webui_attach(connection, new_id)
            await self._transport.webui_send_event(
                connection,
                "attached",
                chat_id=new_id,
                temporary=True,
                **request_fields,
                **(self._bot_identity_fields(identity) if identity is not None else {}),
                **(
                    {"model_preset_explicit": False}
                    if identity is not None
                    else {}
                ),
            )
            return
        if command_type == "fork_chat":
            if self._bots is not None:
                source_chat_id = envelope.get("source_chat_id")
                if self._is_external_session_reference(source_chat_id):
                    await self._transport.webui_send_event(
                        connection,
                        "error",
                        detail="session_read_only",
                        kind="session_read_only",
                        status=409,
                        chat_id=source_chat_id,
                        **request_fields,
                    )
                    return
                if is_valid_webui_chat_id(source_chat_id):
                    try:
                        identity = await self._identity_for_chat(source_chat_id)
                    except BotsAPIError as exc:
                        await self._send_bot_error(
                            connection,
                            exc,
                            chat_id=source_chat_id,
                            request_id=request_id,
                        )
                        return
                    if identity is not None and identity.deleted:
                        await self._transport.webui_send_event(
                            connection,
                            "error",
                            detail="session_read_only",
                            kind="session_read_only",
                            status=409,
                            chat_id=source_chat_id,
                            **request_fields,
                        )
                        return
            await handle_webui_fork_chat(self, connection, envelope, **request_fields)
            return
        if command_type == "discard_temporary_chat":
            chat_id = envelope.get("chat_id")
            if not is_valid_webui_chat_id(chat_id):
                await self._transport.webui_send_event(
                    connection,
                    "error",
                    detail="invalid temporary chat_id",
                )
                return
            try:
                await self.discard_owned_chat(connection, chat_id)
            except TemporaryChatError as exc:
                await self._transport.webui_send_event(
                    connection,
                    "error",
                    detail=exc.detail,
                    chat_id=chat_id,
                )
            return
        if command_type == "attach":
            chat_id = envelope.get("chat_id")
            if not is_valid_webui_chat_id(chat_id):
                await self._transport.webui_send_event(
                    connection,
                    "error",
                    detail="invalid chat_id",
                )
                return
            if self._is_external_session_reference(chat_id):
                await self._transport.webui_send_event(
                    connection,
                    "error",
                    detail="session_read_only",
                    kind="session_read_only",
                    status=409,
                    chat_id=chat_id,
                )
                return
            try:
                self._temporary_chats.validate_attach(chat_id)
            except TemporaryChatError as exc:
                await self._transport.webui_send_event(
                    connection,
                    "error",
                    detail=exc.detail,
                    chat_id=chat_id,
                )
                return
            self._transport.webui_attach(connection, chat_id)
            fields = await self._session_projection.attach_fields(webui_session_key(chat_id))
            if self._bots is not None:
                try:
                    identity = await self._identity_for_chat(chat_id)
                except BotsAPIError as exc:
                    await self._send_bot_error(connection, exc, chat_id=chat_id)
                    return
                if identity is not None:
                    fields.update(self._bot_identity_fields(identity))
                    fields["model_preset_explicit"] = fields.get("model_preset") is not None
            if connection in self._webui_connections:
                # Sample after the metadata read and enqueue without another yield.
                fields["live_turn_ids"] = [
                    turn_id for _, turn_id in live_websocket_turns(chat_id) if turn_id is not None
                ]
            await self._transport.webui_send_event(connection, "attached", chat_id=chat_id, **fields)
            await self._outbound.hydrate(chat_id)
            return
        if command_type == "session_view":
            raw_chat_ids = envelope.get("chat_ids")
            chat_ids = cast(list[object], raw_chat_ids) if isinstance(raw_chat_ids, list) else None
            if chat_ids is None or any(
                not is_valid_webui_chat_id(chat_id) for chat_id in chat_ids
            ):
                await self._transport.webui_send_event(
                    connection,
                    "error",
                    detail="invalid_session_view",
                )
                return
            try:
                self._http_router.session_views.replace(
                    connection, cast(list[str], chat_ids),
                )
            except ValueError:
                await self._transport.webui_send_event(
                    connection,
                    "error",
                    detail="invalid_session_view",
                )
            return
        if command_type == "set_sidebar_state":
            if connection not in self._webui_connections:
                await self._transport.webui_send_event(connection, "error", detail="access_denied")
                return
            state = envelope.get("state")
            if not isinstance(state, dict):
                await self._transport.webui_send_event(
                    connection,
                    "error",
                    detail="invalid_sidebar_state",
                )
                return
            try:
                from nanobot.webui.sidebar_state import clean_archive_changes

                changes = clean_archive_changes(envelope.get("archive_changes"))
                saved_state = await self._http_router.sidebar_state.write(
                    cast(dict[str, Any], state), archive_changes=changes,
                )
            except (OSError, ValueError):
                await self._transport.webui_send_event(
                    connection,
                    "error",
                    detail="invalid_sidebar_state",
                )
                return
            await self.broadcast_webui_event("sidebar_state_updated", state=saved_state)
            return
        if command_type == "set_bot":
            if self._bots is None:
                await self._transport.webui_send_event(
                    connection,
                    "error",
                    detail="bot_binding_unavailable",
                )
                return
            if connection not in self._webui_connections:
                await self._transport.webui_send_event(
                    connection,
                    "error",
                    detail="access_denied",
                )
                return
            chat_id = envelope.get("chat_id")
            if not is_valid_webui_chat_id(chat_id):
                await self._transport.webui_send_event(
                    connection,
                    "error",
                    detail="invalid chat_id",
                )
                return
            if self._is_external_session_reference(chat_id):
                await self._transport.webui_send_event(
                    connection,
                    "error",
                    detail="session_read_only",
                    kind="session_read_only",
                    status=409,
                    chat_id=chat_id,
                )
                return
            try:
                temporary_policy = self._temporary_chats.message_policy(connection, chat_id, "")
                identity = await self._bots.set_chat_bot(
                    chat_id,
                    envelope.get("bot_id"),
                    envelope.get("access_mode"),
                )
                if temporary_policy is not None:
                    self._temporary_chats.set_identity(
                        connection,
                        chat_id,
                        workspace_scope=identity.workspace_scope,
                        bot_id=identity.bot_id,
                        bot_name=identity.bot_name,
                    )
                elif await self.workspace_scope_or_error(
                    connection,
                    lambda: self._workspaces.stage_scope(
                        chat_id,
                        identity.workspace_scope,
                    ),
                    chat_id=chat_id,
                ) is None:
                    return
            except BotsAPIError as exc:
                await self._send_bot_error(connection, exc, chat_id=chat_id)
                return
            except TemporaryChatError as exc:
                await self._transport.webui_send_event(
                    connection,
                    "error",
                    detail=exc.detail,
                    chat_id=chat_id,
                )
                return
            fields = self._bot_identity_fields(identity)
            await self._outbound.session_updated(chat_id, scope="metadata")
            await self._transport.webui_send_event(
                connection,
                "session_updated",
                chat_id=chat_id,
                scope="metadata",
                **fields,
            )
            return
        if command_type == "set_workspace_scope":
            chat_id = envelope.get("chat_id")
            if not is_valid_webui_chat_id(chat_id):
                await self._transport.webui_send_event(
                    connection,
                    "error",
                    detail="invalid chat_id",
                )
                return
            if self._is_external_session_reference(chat_id):
                await self._transport.webui_send_event(
                    connection,
                    "error",
                    detail="session_read_only",
                    kind="session_read_only",
                    status=409,
                    chat_id=chat_id,
                )
                return
            if self._bots is not None:
                try:
                    temporary_policy = self._temporary_chats.message_policy(connection, chat_id, "")
                    identity = await self._identity_for_chat(chat_id)
                except TemporaryChatError as exc:
                    await self._transport.webui_send_event(
                        connection, "error", detail=exc.detail, chat_id=chat_id,
                    )
                    return
                except BotsAPIError as exc:
                    await self._send_bot_error(connection, exc, chat_id=chat_id)
                    return
                if identity is None:
                    await self._transport.webui_send_event(
                        connection,
                        "error",
                        detail="workspace_scope_rejected",
                        reason="Bot is unavailable for this chat",
                        chat_id=chat_id,
                    )
                    return
                if identity.deleted:
                    await self._transport.webui_send_event(
                        connection,
                        "error",
                        detail="session_read_only",
                        kind="session_read_only",
                        status=409,
                        chat_id=chat_id,
                    )
                    return
                try:
                    access_mode = self._bot_scope_update_mode(envelope)
                except WorkspaceScopeError as exc:
                    await self._transport.webui_send_event(
                        connection,
                        "error",
                        detail="workspace_scope_rejected",
                        reason=exc.message,
                        chat_id=chat_id,
                    )
                    return
                try:
                    identity = await self._bots.set_chat_bot(
                        chat_id,
                        identity.bot_id,
                        access_mode,
                    )
                except BotsAPIError as exc:
                    await self._send_bot_error(connection, exc, chat_id=chat_id)
                    return
                try:
                    if temporary_policy is not None:
                        self._temporary_chats.set_identity(
                            connection,
                            chat_id,
                            workspace_scope=identity.workspace_scope,
                            bot_id=identity.bot_id,
                            bot_name=identity.bot_name,
                        )
                    elif await self.workspace_scope_or_error(
                        connection,
                        lambda: self._workspaces.stage_scope(
                            chat_id,
                            identity.workspace_scope,
                        ),
                        chat_id=chat_id,
                    ) is None:
                        return
                except TemporaryChatError as exc:
                    await self._transport.webui_send_event(
                        connection,
                        "error",
                        detail=exc.detail,
                        chat_id=chat_id,
                    )
                    return
                fields = self._bot_identity_fields(identity)
                await self._outbound.session_updated(chat_id, scope="metadata")
                await self._transport.webui_send_event(
                    connection,
                    "session_updated",
                    chat_id=chat_id,
                    scope="metadata",
                    **fields,
                )
                return
            try:
                self._temporary_chats.validate_workspace_update(chat_id)
            except TemporaryChatError as exc:
                await self._transport.webui_send_event(
                    connection,
                    "error",
                    detail=exc.detail,
                    chat_id=chat_id,
                )
                return
            scope = await self.workspace_scope_or_error(
                connection,
                lambda: self._workspaces.scope_for_set_request(
                    envelope,
                    chat_id=chat_id,
                    chat_running=latest_live_websocket_turn(chat_id) is not None,
                    can_change_project=self.workspace_project_selection_available(connection),
                ),
                chat_id=chat_id,
            )
            if scope is None:
                return
            if await self.workspace_scope_or_error(
                connection, lambda: self._workspaces.stage_scope(chat_id, scope), chat_id=chat_id,
            ) is None:
                return
            await self._outbound.session_updated(chat_id, scope="metadata")
            await self._transport.webui_send_event(
                connection,
                "session_updated",
                chat_id=chat_id,
                scope="metadata",
                workspace_scope=scope.payload(),
            )
            return
        if command_type == "transcribe_audio":
            event, payload = await webui_transcription_event(
                envelope,
                config_path=self.gateway.settings.config.path,
            )
            await self._transport.webui_send_event(connection, event, **payload)
            return
        if command_type == "message":
            await self._dispatch_message(connection, client_id, envelope)
            return
        await self._transport.webui_send_event(
            connection,
            "error",
            detail=f"unknown type: {command_type!r}",
        )

    async def _dispatch_message(
        self,
        connection: ServerConnection,
        client_id: str,
        envelope: dict[str, Any],
    ) -> None:
        chat_id, turn_id = envelope.get("chat_id"), envelope.get("turn_id")
        if not isinstance(chat_id, str) or not isinstance(turn_id, str) or not turn_id:
            await self._dispatch_message_once(connection, client_id, envelope)
            return
        key = (chat_id, turn_id)
        lock, users = self._message_locks.get(key, (asyncio.Lock(), 0))
        self._message_locks[key] = (lock, users + 1)
        try:
            async with lock:
                await self._dispatch_message_once(connection, client_id, envelope)
        finally:
            _, users = self._message_locks[key]
            if users == 1:
                del self._message_locks[key]
            else:
                self._message_locks[key] = (lock, users - 1)

    def _parse_inbound_attachments(
        self,
        raw_media: Any,
    ) -> tuple[list[str], list[str], list[str | None], list[tuple[bool, int]]]:
        if not isinstance(raw_media, list):
            raise AttachmentUploadError("malformed")
        attachments = cast(list[Any], raw_media)
        limits = self._uploads.store.limits
        if len(attachments) > limits.max_attachments:
            raise AttachmentUploadError(
                f"Too many attachments (maximum {limits.max_attachments})"
            )
        references: list[str] = []
        local_paths: list[str] = []
        media_names: list[str | None] = []
        attachment_order: list[tuple[bool, int]] = []
        for item in attachments:
            if not isinstance(item, dict):
                raise AttachmentUploadError("malformed")
            attachment = cast(dict[str, Any], item)
            reference = attachment.get("reference")
            path = attachment.get("path")
            if "data_url" in attachment or (reference is None) == (path is None):
                raise AttachmentUploadError("Expected an upload reference or local path")
            if path is not None:
                if not isinstance(path, str) or not path or len(path) > 4096:
                    raise AttachmentUploadError("Invalid local attachment path")
                attachment_order.append((True, len(local_paths)))
                local_paths.append(path)
            else:
                if not isinstance(reference, str) or len(reference) > 64:
                    raise AttachmentUploadError("Invalid upload reference")
                attachment_order.append((False, len(references)))
                references.append(reference)
            name = attachment.get("name")
            media_names.append((safe_filename(name) or None) if isinstance(name, str) else None)
        return references, local_paths, media_names, attachment_order

    @staticmethod
    def _model_options_for_message(
        envelope: dict[str, Any], content: str, *, trusted_webui: bool, is_user_shell: bool,
    ) -> ModelOptionsPayload | None:
        if "model_options" not in envelope:
            return None
        if not trusted_webui:
            raise ValueError("model_options requires a trusted WebUI message")
        if is_user_shell or not builtin_command_starts_agent_turn(content):
            return None
        return ModelOptions.parse(envelope["model_options"]).to_dict()

    @staticmethod
    def _message_context_blocks(
        envelope: dict[str, Any], session_mentions: list[SessionMention], *, is_user_shell: bool,
    ) -> list[RuntimeContextBlock]:
        blocks: list[RuntimeContextBlock] = []
        if not is_user_shell and envelope.get("intent") == "create_automation":
            blocks.append(RuntimeContextBlock(
                source="webui_automation_creation",
                content=render_template("agent/automation_creation.md", strip=True),
            ))
        quote = webui_quote_runtime_context({WEBUI_QUOTE_METADATA: envelope.get("quoted_context")})
        if quote is not None:
            blocks.append(quote)
        session_context = session_mentions_runtime_context(session_mentions)
        if session_context is not None:
            blocks.append(session_context)
        return blocks

    async def _dispatch_message_once(
        self,
        connection: ServerConnection,
        client_id: str,
        envelope: dict[str, Any],
        *,
        prepared_dispatch: PreparedDispatch | None = None,
    ) -> bool:
        chat_id = envelope.get("chat_id")
        content = (
            prepared_dispatch.content
            if prepared_dispatch is not None
            else envelope.get("content")
        )
        if not is_valid_webui_chat_id(chat_id):
            await self._transport.webui_send_event(connection, "error", detail="invalid chat_id")
            return False
        if self._is_external_session_reference(chat_id):
            await self._transport.webui_send_event(
                connection,
                "error",
                detail="session_read_only",
                kind="session_read_only",
                status=409,
                chat_id=chat_id,
            )
            return False
        raw_turn_id = envelope.get("turn_id")
        turn_id = raw_turn_id if isinstance(raw_turn_id, str) and raw_turn_id else None
        rejection_fields = {
            "chat_id": chat_id,
            **({"turn_id": turn_id} if turn_id else {}),
        }
        if not self._transport.is_allowed(client_id):
            await self._transport.webui_send_event(
                connection,
                "error",
                detail="access_denied",
                **rejection_fields,
            )
            return False
        if not isinstance(content, str):
            await self._transport.webui_send_event(
                connection,
                "error",
                detail="missing content",
                **rejection_fields,
            )
            return False
        message_rejection = self._ingress.validate_text(content)
        if message_rejection is not None:
            await self._transport.webui_send_event(
                connection,
                "error",
                detail="message_rejected",
                reason=message_rejection,
                **rejection_fields,
            )
            return False

        memory_patch: dict[str, bool] | None = None
        if "session_memory" in envelope:
            try:
                memory_patch = parse_preference_updates(
                    cast(Mapping[str, object], envelope["session_memory"]),
                )
            except ValueError as exc:
                await self._transport.webui_send_event(
                    connection,
                    "error",
                    detail="invalid_session_memory",
                    reason=str(exc),
                    **rejection_fields,
                )
                return False

        # A client may retry the same turn after an ACK was lost. Check before
        # resolving already-committed refs; never dispatch that turn twice.
        now = time.monotonic()
        self._accepted_messages = {
            key: expires for key, expires in self._accepted_messages.items() if expires > now
        }
        if turn_id and (chat_id, turn_id) in self._accepted_messages:
            await self._transport.webui_send_event(
                connection, "message_accepted", chat_id=chat_id, turn_id=turn_id,
                starts_turn=False,
            )
            return True

        try:
            temporary_policy = self._temporary_chats.message_policy(
                connection,
                chat_id,
                content,
            )
        except TemporaryChatError as exc:
            await self._transport.webui_send_event(
                connection,
                "error",
                detail=exc.detail,
                **rejection_fields,
            )
            return False

        identity: WebUIChatBotIdentity | None = None
        if self._bots is not None:
            try:
                identity = await self._identity_for_chat(
                    chat_id, temporary=temporary_policy is not None,
                )
            except BotsAPIError as exc:
                await self._send_bot_error(connection, exc, chat_id=chat_id)
                return False
            if identity is None:
                await self._transport.webui_send_event(
                    connection,
                    "error",
                    detail="bot_binding_unavailable",
                    **rejection_fields,
                )
                return False
            if identity.deleted:
                await self._transport.webui_send_event(
                    connection,
                    "error",
                    detail="session_read_only",
                    kind="session_read_only",
                    status=409,
                    **rejection_fields,
                )
                return False
            if (
                temporary_policy is not None
                and temporary_policy.bot_id is not None
                and temporary_policy.bot_id != identity.bot_id
            ):
                await self._transport.webui_send_event(
                    connection,
                    "error",
                    detail="bot_locked",
                    kind="bot_locked",
                    status=409,
                    **rejection_fields,
                )
                return False
            requested_bot_id = envelope.get("bot_id")
            if requested_bot_id is not None and requested_bot_id != identity.bot_id:
                await self._transport.webui_send_event(
                    connection,
                    "error",
                    detail="bot_locked",
                    kind="bot_locked",
                    status=409,
                    **rejection_fields,
                )
                return False
        if temporary_policy is not None and "session_memory" in envelope:
            await self._transport.webui_send_event(
                connection,
                "error",
                detail="session_memory_unavailable",
                **rejection_fields,
            )
            return False

        raw_media = envelope.get("media", [])
        media_paths: list[str] = []
        upload_owner = self._uploads.owner(connection) if raw_media else ""
        try:
            if prepared_dispatch is None:
                references, local_paths, media_names, attachment_order = (
                    self._parse_inbound_attachments(raw_media)
                )
            else:
                references, local_paths, media_names, attachment_order = [], [], [], []
        except AttachmentUploadError as exc:
            await self._transport.webui_send_event(
                connection, "error", detail="attachment_rejected", reason=str(exc),
                **rejection_fields,
            )
            return False

        if not content.strip() and not attachment_order:
            if prepared_dispatch is None or not prepared_dispatch.media:
                await self._transport.webui_send_event(
                    connection,
                    "error",
                    detail="missing content",
                    **rejection_fields,
                )
                return False
        self._transport.webui_attach(connection, chat_id)
        if temporary_policy is None:
            await self._outbound.hydrate(chat_id)

        if identity is not None:
            async def resolve_bot_scope() -> Any:
                self._validate_bot_scope_request(identity, envelope)
                return identity.workspace_scope

            scope = await self.workspace_scope_or_error(
                connection,
                resolve_bot_scope,
                chat_id=chat_id,
                turn_id=turn_id,
            )
        elif temporary_policy is not None:
            scope = temporary_policy.workspace_scope
        else:
            scope = await self.workspace_scope_or_error(
                connection,
                lambda: self._workspaces.scope_for_message(
                    envelope,
                    chat_id=chat_id,
                    chat_running=latest_live_websocket_turn(chat_id) is not None,
                    can_change_project=self.workspace_project_selection_available(connection),
                ),
                chat_id=chat_id,
                turn_id=turn_id,
            )
        if scope is None:
            return False

        # Re-check after awaiting scope resolution in case allowlist access was revoked mid-flight.
        if not self._transport.is_allowed(client_id):
            await self._transport.webui_send_event(
                connection,
                "error",
                detail="access_denied",
                **rejection_fields,
            )
            return False

        metadata: dict[str, Any] = {
            "remote": getattr(connection, "remote_address", None)
        }
        if identity is not None:
            metadata.update(identity.metadata())
        request_descriptor: dict[str, Any] = {}
        if envelope.get("webui") is True:
            metadata["webui"] = True
            metadata.update(self._transcripts.client_turn_metadata(envelope.get("turn_id")))
            if prepared_dispatch is not None:
                request_descriptor = prepared_dispatch.trigger.request_descriptor
                metadata[CONVERSATION_OPERATION_META] = prepared_dispatch.operation
                metadata[SKIP_USER_PERSIST_META] = True
                if prepared_dispatch.replay_node_id is not None:
                    metadata[CONVERSATION_REPLAY_NODE_META] = prepared_dispatch.replay_node_id
                if prepared_dispatch.pending_node_id is not None:
                    metadata[CONVERSATION_NODE_META] = prepared_dispatch.pending_node_id
                metadata[CONVERSATION_REQUEST_DESCRIPTOR_META] = deepcopy(
                    request_descriptor
                )
            else:
                metadata[CONVERSATION_REQUEST_DESCRIPTOR_META] = {
                    key: deepcopy(envelope[key])
                    for key in ("intent", "quoted_context")
                    if key in envelope
                }
        trusted_webui = metadata.get("webui") is True and connection in self._webui_connections
        # The settings Restart button uses the existing silent command protocol.
        # Its routing chat ID is not a new conversation or a workspace update.
        restart_control = (
            trusted_webui
            and turn_id is not None
            and turn_id.startswith(WEBUI_SYSTEM_COMMAND_TURN_PREFIX)
            and content.strip().lower() == "/restart"
            and not attachment_order
        )
        if restart_control:
            metadata[WEBUI_RESTART_CONTROL_METADATA_KEY] = True
        is_user_shell = (
            trusted_webui
            and envelope.get("user_shell") is True
            and content.startswith("!")
        )
        if is_user_shell:
            metadata[INBOUND_META_USER_SHELL] = True
        if "session_memory" in envelope and not trusted_webui:
            await self._transport.webui_send_event(
                connection,
                "error",
                detail="session_memory_requires_trusted_webui",
                **rejection_fields,
            )
            return False
        counts_as_chat = prepared_dispatch is not None or (
            not is_user_shell and builtin_command_starts_agent_turn(content)
        )
        try:
            options = self._model_options_for_message(
                envelope,
                content,
                trusted_webui=trusted_webui,
                is_user_shell=is_user_shell,
            )
        except ValueError as exc:
            await self._transport.webui_send_event(
                connection, "error", detail=str(exc), **rejection_fields,
            )
            return False
        if options is not None:
            metadata[INBOUND_META_MODEL_OPTIONS] = options
        dispatch_content = (
            f"{USER_SHELL_COMMAND} {content[1:].lstrip()}" if is_user_shell else content
        )
        raw_cli_apps = (
            request_descriptor.get("cli_apps")
            if prepared_dispatch is not None
            else envelope.get("cli_apps")
        )
        cli_apps = normalize_cli_app_mentions(raw_cli_apps)
        if cli_apps:
            metadata["cli_apps"] = cli_apps
        raw_mcp_presets = (
            request_descriptor.get("mcp_presets")
            if prepared_dispatch is not None
            else envelope.get("mcp_presets")
        )
        mcp_presets = (
            await asyncio.to_thread(
                normalize_mcp_preset_mentions,
                raw_mcp_presets,
                config_path=self.gateway.settings.config.path,
            )
            if raw_mcp_presets
            else []
        )
        if mcp_presets:
            metadata["mcp_presets"] = mcp_presets
        session_mentions: list[SessionMention] = []
        if trusted_webui and self._session_access is not None:
            raw_session_mentions = (
                request_descriptor.get("session_mentions")
                if prepared_dispatch is not None
                else envelope.get("session_mentions")
            )
            session_mentions = await self._session_access.normalize_mentions(
                raw_session_mentions,
                exclude_session_key=webui_session_key(chat_id),
            )
            if session_mentions:
                metadata["session_mentions"] = session_mentions
        metadata[WORKSPACE_SCOPE_METADATA_KEY] = scope.metadata()
        # Revalidate after all asynchronous scope/hydration work. Commit before
        # persisting paths, with no intervening await, so expiry cannot remove
        # files referenced by the canonical transcript.
        committed_uploads = []
        managed_ids: list[str] = []
        registered_upload_paths: set[str] = set()
        try:
            if prepared_dispatch is not None:
                media_paths = list(prepared_dispatch.media)
                local = []
                uploaded = []
                attachment_order = []
            else:
                local = [
                    await asyncio.to_thread(
                        inspect_local_attachment, path, scope=scope, limits=self._uploads.store.limits,
                    )
                    for path in local_paths
                ]
                uploaded = self._uploads.store.inspect(references, owner=upload_owner) if references else []
                validate_attachment_batch(
                    [item["mime"] for item in local] + [item.mime for item in uploaded],
                    limits=self._uploads.store.limits,
                )
            if prepared_dispatch is None:
                media_paths = [
                    local[index]["path"] if is_local else str(uploaded[index].path)
                    for is_local, index in attachment_order
                ]
                if len(set(media_paths)) != len(media_paths):
                    raise AttachmentUploadError("Duplicate attachment reference")
            if references:
                committed_uploads = self._uploads.store.commit_managed(
                    references, owner=upload_owner,
                )
            session_key = webui_session_key(chat_id)
            if temporary_policy is None:
                for entry in committed_uploads:
                    record = self._attachments.register_upload(
                        entry.path,
                        name=entry.path.name,
                        mime=entry.mime,
                        session_key=session_key,
                        reservation=entry.managed_reservation,
                    )
                    managed_ids.append(record.id)
                    registered_upload_paths.add(str(entry.path))
                    if entry.mime.startswith("image/"):
                        with entry.path.open("rb") as handle:
                            if detect_image_mime(handle.read(12)) is None:
                                if entry.snapshot_reservation is not None:
                                    entry.snapshot_reservation.release()
                                continue
                        snapshot = self._attachments.ensure_image_snapshot(
                            entry.path,
                            None,
                            session_key=session_key,
                            source_attachment_id=record.id,
                            reservation=entry.snapshot_reservation,
                        )
                        managed_ids.append(snapshot.id)
                for item in local:
                    if not item["mime"].startswith("image/"):
                        continue
                    reservation = self._attachments.reserve_image_snapshot(
                        item["mime"], item["size"],
                    )
                    snapshot = self._attachments.ensure_image_snapshot(
                        Path(item["path"]),
                        None,
                        session_key=session_key,
                        reservation=reservation,
                    )
                    managed_ids.append(snapshot.id)
            else:
                for entry in committed_uploads:
                    if entry.managed_reservation is not None:
                        entry.managed_reservation.release()
                    if entry.snapshot_reservation is not None:
                        entry.snapshot_reservation.release()
        except (ValueError, WebUIFilePreviewError) as exc:
            for entry in committed_uploads:
                if entry.managed_reservation is not None:
                    entry.managed_reservation.release()
                if entry.snapshot_reservation is not None:
                    entry.snapshot_reservation.release()
                if str(entry.path) not in registered_upload_paths:
                    entry.path.unlink(missing_ok=True)
            if managed_ids:
                await asyncio.to_thread(self._attachments.delete, managed_ids)
            await self._transport.webui_send_event(
                connection, "error", detail="attachment_rejected", reason=str(exc),
                **rejection_fields,
            )
            return False
        self._attachments.protect_borrowed_sources([Path(item["path"]) for item in local])
        if local:
            metadata[INBOUND_META_LOCAL_MEDIA] = [item["path"] for item in local]
        if temporary_policy is not None:
            self._temporary_chats.register_media(connection, chat_id, [str(item.path) for item in uploaded])
        is_webui = metadata.get("webui") is True
        queued_owner = None
        if (
            is_webui
            and not is_user_shell
            and (builtin_command_starts_agent_turn(content) or prepared_dispatch is not None)
        ):
            queued_owner = register_queued_websocket_turn_if_idle(chat_id, turn_id)
            if queued_owner is not None:
                metadata[WEBSOCKET_TURN_OWNER_METADATA_KEY] = queued_owner

        # Live presentation only: a follow-up accepted while another turn owns the chat.
        waiting_for_model = (
            is_webui and temporary_policy is None and turn_id is not None
            and not restart_control and not is_user_shell and not content.lstrip().startswith("/")
            and queued_owner is None and latest_live_websocket_turn(chat_id) is not None
        )
        accepted = False
        session_generation: str | None = None
        session_created = False
        session_memory_updated = False
        try:
            if temporary_policy is not None:
                session_generation = temporary_policy.session_generation
            elif not restart_control:
                admission = await self.workspace_scope_or_error(
                    connection,
                    lambda: self._workspaces.persist_scope(
                        chat_id,
                        scope,
                        metadata=(
                            identity.metadata()
                            if identity is not None
                            else None
                        ),
                    ),
                    chat_id=chat_id,
                    turn_id=turn_id,
                )
                if admission is None:
                    return False
                session_generation, session_created = admission
            if session_generation is not None:
                metadata[HISTORY_GENERATION_METADATA_KEY] = session_generation
            if (
                is_webui
                and trusted_webui
                and not restart_control
                and temporary_policy is None
                and session_generation is not None
            ):
                session_memory_updated = await self._admit_session_memory(
                    chat_id=chat_id,
                    session_generation=session_generation,
                    session_created=session_created,
                    updates=memory_patch,
                    counts_as_chat=counts_as_chat,
                )
            if (
                is_webui
                and not restart_control
                and temporary_policy is None
                and prepared_dispatch is None
            ):
                await self._transcripts.append_user_message(
                    chat_id,
                    content,
                    metadata=metadata,
                    media_paths=media_paths or None,
                    cli_apps=cli_apps or None,
                    mcp_presets=mcp_presets or None,
                    session_mentions=session_mentions or None,
                )
            if trusted_webui:
                context_envelope = envelope
                if prepared_dispatch is not None:
                    context_envelope = {
                        **envelope,
                        **{
                            key: request_descriptor[key]
                            for key in ("intent", "quoted_context")
                            if key in request_descriptor
                        },
                    }
                context_blocks = self._message_context_blocks(
                    context_envelope, session_mentions, is_user_shell=is_user_shell,
                )
                if context_blocks:
                    metadata[RUNTIME_CONTEXT_INPUT_META] = context_blocks
            if prepared_dispatch is not None and isinstance(
                request_descriptor.get("skills"), list
            ):
                metadata["skills"] = deepcopy(request_descriptor["skills"])
            await self._transport.webui_dispatch_message(
                sender_id=client_id,
                chat_id=chat_id,
                content=dispatch_content,
                media=media_paths or None,
                metadata=metadata,
                is_dm=False,
                require_existing_session=temporary_policy is not None,
                session_generation=session_generation,
            )
            accepted = True
            if self._bots is not None and temporary_policy is None:
                self._bots.confirm_persisted(chat_id)
            if turn_id:
                self._accepted_messages[(chat_id, turn_id)] = time.monotonic() + 600
                if len(self._accepted_messages) > 1024:
                    del self._accepted_messages[next(iter(self._accepted_messages))]
        except BaseException:
            if managed_ids:
                await asyncio.to_thread(self._attachments.delete, managed_ids)
            await self._workspaces.rollback_scope_admission(
                chat_id,
                session_generation,
                created=session_created,
            )
            raise
        finally:
            if not accepted and queued_owner is not None:
                clear_websocket_turn_if_current(chat_id, queued_owner)

        media = self._media.augment_transcript_user_media(
            media_paths, local_paths=[item["path"] for item in local],
            session_key=webui_session_key(chat_id),
        ) if is_webui else []
        for attachment, name in zip(media, media_names, strict=False):
            if name:
                attachment["name"] = name
        if is_webui and not restart_control and prepared_dispatch is None:
            if session_created or session_memory_updated:
                await self._outbound.session_updated(chat_id, scope="metadata")
            await self.broadcast_user_message(
                connection,
                chat_id,
                content,
                turn_id=turn_id,
                starts_turn=queued_owner is not None,
                waiting_for_model=waiting_for_model,
                media=media,
                cli_apps=cli_apps,
                mcp_presets=mcp_presets,
                session_mentions=session_mentions,
            )
        if is_webui and turn_id:
            started_at, active_turn_id = latest_live_websocket_turn(chat_id) or (None, None)
            await self._transport.webui_send_event(
                connection,
                "message_accepted",
                chat_id=chat_id,
                turn_id=turn_id,
                starts_turn=queued_owner is not None,
                **({"waiting_for_model": True} if waiting_for_model else {}),
                **({"media_urls": media} if media else {}),
                **(
                    {"active_turn_id": active_turn_id}
                    if active_turn_id is not None
                    else {}
                ),
                **(
                    {"started_at": started_at}
                    if active_turn_id is not None and started_at is not None
                    else {}
                ),
            )
        return True

    async def _prepare_conversation_attachments(
        self,
        connection: ServerConnection,
        chat_id: str,
        raw_media: object,
    ) -> _ConversationAttachments:
        """Resolve edit attachments without re-uploading files already in the session."""
        if raw_media is None:
            return _ConversationAttachments((), (), ())
        try:
            references, local_paths, _, attachment_order = (
                self._parse_inbound_attachments(raw_media)
            )
        except AttachmentUploadError as exc:
            raise WebUIConversationError(400, str(exc)) from exc
        if not references and not local_paths:
            return _ConversationAttachments((), (), ())

        temporary_policy = None
        try:
            temporary_policy = self._temporary_chats.message_policy(
                connection,
                chat_id,
                "",
            )
        except TemporaryChatError as exc:
            raise WebUIConversationError(
                getattr(exc, "status", 403),
                str(exc),
            ) from exc
        if temporary_policy is None:
            identity = await self._identity_for_chat(chat_id) if self._bots is not None else None
            if identity is not None:
                scope = identity.workspace_scope
            else:
                try:
                    scope = await self._workspaces.scope_for_message(
                        {},
                        chat_id=chat_id,
                        chat_running=False,
                        can_change_project=self.workspace_project_selection_available(connection),
                    )
                except WorkspaceScopeError as exc:
                    raise WebUIConversationError(
                        getattr(exc, "status", 403),
                        str(exc),
                    ) from exc
        else:
            scope = temporary_policy.workspace_scope

        upload_owner = self._uploads.owner(connection) if references else ""
        committed = []
        managed_ids: list[str] = []
        metadata: list[dict[str, Any]] = []
        temporary_registered_paths: tuple[str, ...] = ()
        try:
            local = [
                await asyncio.to_thread(
                    inspect_local_attachment,
                    path,
                    scope=scope,
                    limits=self._uploads.store.limits,
                )
                for path in local_paths
            ]
            uploaded = (
                self._uploads.store.inspect(references, owner=upload_owner)
                if references
                else []
            )
            validate_attachment_batch(
                [item["mime"] for item in local]
                + [item.mime for item in uploaded],
                limits=self._uploads.store.limits,
            )
            media_paths = [
                local[index]["path"] if is_local else str(uploaded[index].path)
                for is_local, index in attachment_order
            ]
            if len(set(media_paths)) != len(media_paths):
                raise AttachmentUploadError("Duplicate attachment reference")
            if references:
                committed = self._uploads.store.commit_managed(
                    references,
                    owner=upload_owner,
                )
            session_key = webui_session_key(chat_id)
            if temporary_policy is not None:
                temporary_registered_paths = tuple(
                    str(entry.path) for entry in committed
                )
                self._temporary_chats.register_media(
                    connection,
                    chat_id,
                    list(temporary_registered_paths),
                )
                for entry in committed:
                    if entry.managed_reservation is not None:
                        entry.managed_reservation.release()
                    if entry.snapshot_reservation is not None:
                        entry.snapshot_reservation.release()
            else:
                for entry in committed:
                    record = self._attachments.register_upload(
                        entry.path,
                        name=entry.path.name,
                        mime=entry.mime,
                        session_key=session_key,
                        reservation=entry.managed_reservation,
                    )
                    managed_ids.append(record.id)
                    metadata.append({
                        "managed_id": record.id,
                        "name": record.name,
                        "kind": record.kind,
                    })
                    if entry.mime.startswith("image/"):
                        snapshot = self._attachments.ensure_image_snapshot(
                            entry.path,
                            None,
                            session_key=session_key,
                            source_attachment_id=record.id,
                            reservation=entry.snapshot_reservation,
                        )
                        managed_ids.append(snapshot.id)
            self._attachments.protect_borrowed_sources(
                [Path(item["path"]) for item in local]
            )
            return _ConversationAttachments(
                tuple(media_paths),
                tuple(metadata),
                tuple(managed_ids),
                (
                    connection
                    if temporary_policy is not None and temporary_registered_paths
                    else None
                ),
                (
                    chat_id
                    if temporary_policy is not None and temporary_registered_paths
                    else None
                ),
                temporary_registered_paths,
            )
        except (ValueError, OSError, WebUIFilePreviewError) as exc:
            if temporary_registered_paths:
                self._temporary_chats.release_media(
                    connection,
                    chat_id,
                    list(temporary_registered_paths),
                )
            for entry in committed:
                if entry.managed_reservation is not None:
                    entry.managed_reservation.release()
                if entry.snapshot_reservation is not None:
                    entry.snapshot_reservation.release()
                entry.path.unlink(missing_ok=True)
            if managed_ids:
                await asyncio.to_thread(self._attachments.delete, managed_ids)
            raise WebUIConversationError(400, str(exc)) from exc

    async def _release_conversation_attachments(
        self,
        attachments: _ConversationAttachments,
    ) -> None:
        if attachments.managed_ids:
            await asyncio.to_thread(
                self._attachments.delete,
                list(attachments.managed_ids),
            )
        if (
            attachments.temporary_owner is not None
            and attachments.temporary_chat_id is not None
            and attachments.temporary_paths
        ):
            await asyncio.to_thread(
                self._temporary_chats.release_media,
                attachments.temporary_owner,
                attachments.temporary_chat_id,
                list(attachments.temporary_paths),
            )

    async def _broadcast_conversation_path(
        self,
        chat_id: str,
        session: Session,
        node: ConversationNodeView | None,
        path: tuple[ConversationNodeView, ...],
    ) -> dict[str, Any]:
        self._outbound.discard(chat_id)
        thread = None
        conversation = session.conversation
        if conversation is not None:
            scope = await self._workspaces.async_scope_for_session_key(session.key)
            raw_generation = session.metadata.get(HISTORY_GENERATION_METADATA_KEY)
            history_generation = raw_generation if isinstance(raw_generation, str) else None
            active_turn_started_at, active_turn_id = (
                latest_live_websocket_turn(chat_id) or (None, None)
            )
            def project(history: HistoryReader | None) -> dict[str, Any] | None:
                return build_conversation_thread_response(
                    session_key=session.key,
                    conversation=conversation,
                    history=history,
                    include_model_requests=True,
                    paginate=session.policy.persist,
                    augment_user_media=lambda paths, local: self._media.augment_transcript_user_media(
                        paths,
                        local,
                        session_key=session.key,
                    ),
                    augment_assistant_media=lambda paths: self._media.augment_transcript_media(
                        paths,
                        session_key=session.key,
                    ),
                    augment_assistant_text=lambda text: self._media.augment_transcript_assistant_text(
                        text,
                        workspace_path=scope.project_path,
                        session_key=session.key,
                    ),
                    attachment_refs_for_node=lambda _tree, node: self._conversation.attachment_refs(
                        session, node
                    ),
                    active_turn_started_at=active_turn_started_at,
                    active_turn_id=active_turn_id,
                    path_revision=session.revision,
                    history_generation=history_generation,
                )

            thread = (
                await self._conversation.state.project_history(session.key, project)
                if session.policy.persist else project(None)
            )
        payload = {
            "path_revision": session.revision,
            "active_leaf_id": (
                session.conversation.active_leaf_id
                if session.conversation is not None
                else None
            ),
            "path": [self._conversation_node_payload(item) for item in path],
            **(
                {"node": self._conversation_node_payload(node)}
                if node is not None
                else {}
            ),
            "thread": thread,
        }
        for connection in self._transport.webui_subscribers(chat_id):
            await self._transport.webui_send_event(
                connection,
                "conversation_path_updated",
                chat_id=chat_id,
                **payload,
            )
        return payload

    async def publish_conversation_path(self, chat_id: str) -> None:
        sessions = self._conversation.sessions
        if sessions is None:
            return
        persistent = self._temporary_chats.should_persist_transcript(chat_id)
        recipients = tuple(
            connection for connection in self._transport.webui_subscribers(chat_id)
            if connection in self._webui_connections
            and (persistent or self._temporary_chats.owns(connection, chat_id))
        )
        if not recipients:
            return
        session = sessions.state.peek(webui_session_key(chat_id))
        if session is None or session.conversation is None:
            return
        path = [
            self._conversation_node_payload(node)
            for node in self._conversation.path_views(session)
        ]
        for connection in recipients:
            await self._transport.webui_send_event(
                connection,
                "conversation_path_updated",
                chat_id=chat_id,
                path_revision=session.revision,
                active_leaf_id=session.conversation.active_leaf_id,
                path=path,
                thread=None,
            )

    @staticmethod
    def _conversation_node_payload(
        node: ConversationNodeView,
    ) -> dict[str, Any]:
        return {
            "node_id": node.node_id,
            "role": node.role,
            "text": node.text,
            "version_group_id": node.version_group_id,
            "version_index": node.version_index,
            "version_count": node.version_count,
            "version_ids": list(node.version_ids),
            "readonly": node.readonly,
            "can_retry": node.can_retry,
            "trigger_input_id": node.trigger_input_id,
            "turn_id": node.turn_id,
            "attachment_refs": [dict(item) for item in node.attachment_refs],
        }

    async def _execute_session_memory_request(
        self,
        connection: ServerConnection,
        payload: dict[str, Any],
    ) -> WebUIRequestResult:
        chat_id = payload.get("chat_id")
        if not is_valid_webui_chat_id(chat_id):
            return WebUIRequestResult(status=400, message="invalid chat_id")
        if chat_id not in self._transport.webui_connection_chats(connection):
            return WebUIRequestResult(status=403, message="chat is not attached")
        response = await self._http_router.dispatch_webui_mutation(
            connection,
            "session.memory",
            payload,
        )
        if 200 <= response.status_code < 300:
            await self._outbound.session_updated(chat_id, scope="metadata")
            return WebUIRequestResult(result=response.result)
        return WebUIRequestResult(
            status=response.status_code,
            message=response.message,
        )

    async def _legacy_session_user_activity(
        self,
        session_key: str,
        metadata: Mapping[str, object],
    ) -> bool:
        if SESSION_MEMORY_METADATA_KEY in metadata or metadata.get("_last_summary"):
            return False
        manager = self.gateway.session_manager
        if manager is None:
            return False
        try:
            snapshot = await asyncio.to_thread(manager.read_session_snapshot, session_key)
        except Exception:
            logger.exception("Could not inspect legacy session memory state for {}", session_key)
            return False
        raw_messages = getattr(snapshot, "messages", None)
        if not isinstance(raw_messages, list):
            return False
        messages = cast(list[object], raw_messages)
        return has_user_chat_activity(messages)

    async def _admit_session_memory(
        self,
        *,
        chat_id: str,
        session_generation: str,
        session_created: bool,
        updates: Mapping[str, object] | None,
        counts_as_chat: bool,
    ) -> bool:
        manager = self.gateway.session_manager
        if manager is None:
            return False
        session_key = webui_session_key(chat_id)
        snapshot = await manager.state.read_metadata(session_key)
        raw_metadata = snapshot.get("metadata") if snapshot is not None else None
        if not isinstance(raw_metadata, dict):
            return False
        metadata = cast(dict[str, Any], raw_metadata)
        has_user_activity = (
            False
            if session_created
            else await self._legacy_session_user_activity(session_key, metadata)
        )
        settings = read_session_memory_settings(
            metadata,
            has_user_activity=has_user_activity,
        )
        if SESSION_MEMORY_METADATA_KEY in metadata and (
            settings.started or updates is None and not counts_as_chat
        ):
            return False

        def change(current: dict[str, Any]) -> None:
            admit_session_memory(
                current,
                updates,
                has_user_activity=has_user_activity,
                counts_as_chat=counts_as_chat,
            )

        await manager.state.mutate_metadata(
            session_key,
            change,
            expected_generation=session_generation,
        )
        return True

    async def _execute_conversation_request(
        self,
        connection: ServerConnection,
        action: str,
        payload: dict[str, Any],
        *,
        client_id: str,
    ) -> WebUIRequestResult:
        chat_id = payload.get("chat_id")
        node_id = payload.get("node_id")
        if not is_valid_webui_chat_id(chat_id):
            return WebUIRequestResult(status=400, message="invalid chat_id")
        if self._is_external_session_reference(chat_id):
            return WebUIRequestResult(
                status=409,
                message="session_read_only",
                kind="session_read_only",
            )
        if not isinstance(node_id, str) or not node_id:
            return WebUIRequestResult(status=400, message="invalid node_id")
        if chat_id not in self._transport.webui_connection_chats(connection):
            return WebUIRequestResult(status=403, message="chat is not attached")
        if self._bots is not None:
            try:
                identity = await self._identity_for_chat(chat_id)
            except BotsAPIError as exc:
                return WebUIRequestResult(
                    status=exc.status,
                    message=exc.message,
                    kind=exc.kind,
                )
            if identity is not None and identity.deleted:
                return WebUIRequestResult(
                    status=409,
                    message="session_read_only",
                    kind="session_read_only",
                )
        if latest_live_websocket_turn(chat_id) is not None:
            return WebUIRequestResult(
                status=409,
                message="message version operations are unavailable while the agent is running",
            )
        raw_revision = payload.get("expected_revision")
        if not isinstance(raw_revision, int) or isinstance(raw_revision, bool) or raw_revision < 0:
            return WebUIRequestResult(status=400, message="invalid expected_revision")
        try:
            if action == "conversation.select_version":
                changed, node, path = await self._conversation.select_version(
                    chat_id,
                    node_id,
                    expected_revision=raw_revision,
                )
                path_update = await self._broadcast_conversation_path(
                    chat_id,
                    changed,
                    node,
                    path,
                )
                return WebUIRequestResult(result={
                    "action": action,
                    **path_update,
                })
            if action == "conversation.edit_assistant":
                content = payload.get("content")
                if not isinstance(content, str) or not content.strip():
                    return WebUIRequestResult(status=400, message="missing content")
                changed, node, path = await self._conversation.save_assistant_edit(
                    chat_id,
                    node_id,
                    content=content,
                    expected_revision=raw_revision,
                )
                path_update = await self._broadcast_conversation_path(
                    chat_id,
                    changed,
                    node,
                    path,
                )
                return WebUIRequestResult(result={
                    "action": action,
                    **path_update,
                })

            content = payload.get("content")
            retained: list[str] = []
            if action == "conversation.edit_user":
                if not isinstance(content, str):
                    return WebUIRequestResult(status=400, message="missing content")
                raw_retained = payload.get("retained_refs", [])
                if not isinstance(raw_retained, list) or not all(
                    isinstance(item, str) for item in cast(list[object], raw_retained)
                ):
                    return WebUIRequestResult(status=400, message="invalid retained_refs")
                retained = cast(list[str], raw_retained)
                batch = await self._prepare_conversation_attachments(
                    connection,
                    chat_id,
                    payload.get("media"),
                )
            else:
                batch = _ConversationAttachments((), (), ())

            turn_id = payload.get("turn_id")
            if not isinstance(turn_id, str) or not _WEBUI_REQUEST_ID_RE.fullmatch(turn_id):
                turn_id = uuid.uuid4().hex
            try:
                if action == "conversation.edit_user":
                    prepared = await self._conversation.prepare_user_edit(
                        chat_id,
                        node_id,
                        content=cast(str, content),
                        media_paths=batch.media_paths,
                        retained_refs=retained,
                        attachment_metadata=batch.metadata,
                        expected_revision=raw_revision,
                        turn_id=turn_id,
                    )
                else:
                    prepared = await self._conversation.prepare_retry(
                        chat_id,
                        node_id,
                        expected_revision=raw_revision,
                        turn_id=turn_id,
                    )
            except BaseException:
                await self._release_conversation_attachments(batch)
                raise

            envelope = {
                "type": "message",
                "chat_id": chat_id,
                "content": prepared.content,
                "turn_id": turn_id,
                "webui": True,
            }
            try:
                accepted = await self._dispatch_message_once(
                    connection,
                    client_id,
                    envelope,
                    prepared_dispatch=prepared,
                )
            except BaseException:
                await self._conversation.rollback_prepared(prepared)
                await self._release_conversation_attachments(batch)
                raise
            if not accepted:
                await self._conversation.rollback_prepared(prepared)
                await self._release_conversation_attachments(batch)
                return WebUIRequestResult(
                    status=409,
                    message="message version dispatch was not accepted",
                )
            path_update = await self._broadcast_conversation_path(
                chat_id,
                prepared.session,
                prepared.node,
                prepared.path,
            )
            return WebUIRequestResult(result={
                "action": action,
                "turn_id": turn_id,
                **path_update,
            })
        except (WebUIConversationError, SessionConflictError) as exc:
            return WebUIRequestResult(
                status=getattr(exc, "status", 409),
                message=str(exc),
            )

    async def start_webui_request(
        self,
        connection: ServerConnection,
        envelope: dict[str, Any],
        *,
        client_id: str = "webui",
    ) -> None:
        request_id = envelope.get("request_id")
        if not isinstance(request_id, str) or _WEBUI_REQUEST_ID_RE.fullmatch(request_id) is None:
            await self._transport.webui_send_event(
                connection,
                "error",
                detail="invalid webui request_id",
            )
            return
        if connection not in self._webui_connections:
            await self.send_webui_response(
                connection,
                request_id,
                status=403,
                message="access_denied",
            )
            return

        action = envelope.get("action")
        payload = envelope.get("payload")
        if not isinstance(action, str) or re.fullmatch(
            r"[a-z][a-z0-9_.]{0,127}",
            action,
        ) is None:
            await self.send_webui_response(
                connection,
                request_id,
                status=400,
                message="invalid WebUI mutation action",
            )
            return
        if not isinstance(payload, dict):
            await self.send_webui_response(
                connection,
                request_id,
                status=400,
                message="WebUI mutation payload must be an object",
            )
            return

        payload = cast(dict[str, Any], payload)
        if self._external_session_field(payload) is not None:
            await self.send_webui_response(
                connection,
                request_id,
                status=409,
                message="session_read_only",
                kind="session_read_only",
            )
            return
        if action == "attachment.inspect":
            # Read-only and connection-scoped: never retain filesystem results in
            # the mutation replay cache. Send admission always checks again.
            chat_id, path = payload.get("chat_id"), payload.get("path")
            if (chat_id is not None and not is_valid_webui_chat_id(chat_id)) or not isinstance(path, str):
                await self.send_webui_response(
                    connection, request_id, status=400, message="invalid attachment request",
                )
                return
            try:
                if chat_id is None:
                    scope = await self._workspaces.scope_for_new_chat(
                        payload, can_change_project=self.workspace_project_selection_available(connection),
                    )
                else:
                    policy = self._temporary_chats.message_policy(connection, chat_id, "")
                    scope = policy.workspace_scope if policy is not None else (
                        await self._workspaces.scope_for_message(
                            payload, chat_id=chat_id,
                            chat_running=latest_live_websocket_turn(chat_id) is not None,
                            can_change_project=self.workspace_project_selection_available(connection),
                        )
                    )
                result = await asyncio.to_thread(
                    inspect_local_attachment, path, scope=scope, limits=self._uploads.store.limits,
                )
            except (TemporaryChatError, WorkspaceScopeError, WebUIFilePreviewError) as exc:
                await self.send_webui_response(
                    connection, request_id, status=getattr(exc, "status", 404), message=str(exc),
                )
            else:
                await self.send_webui_response(
                    connection, request_id,
                    result={**result, "url": self._media.local_attachment_url(
                        result["path"], session_key=webui_session_key(chat_id),
                    ) if chat_id is not None else ""},
                )
            return

        if action == "temporary_chat.file_preview":
            # Connection-owned, read-only, and deliberately outside the mutation
            # replay cache: private paths/content must not outlive this request.
            preview_payload = cast(dict[str, object], payload)
            chat_id = preview_payload.get("chat_id")
            path = preview_payload.get("path")
            probe = preview_payload.get("probe") is True
            metadata_only = preview_payload.get("metadata") is True
            if not isinstance(chat_id, str) or not isinstance(path, str):
                await self.send_webui_response(
                    connection, request_id, status=400, message="invalid preview request",
                )
                return
            try:
                policy = self._temporary_chats.message_policy(connection, chat_id, "")
                if policy is None:
                    raise TemporaryChatError("temporary_chat_unavailable")
                if metadata_only:
                    result = await asyncio.to_thread(
                        file_reference_payload, path, scope=policy.workspace_scope,
                    )
                elif probe:
                    result = await asyncio.to_thread(
                        file_preview_availability_payload, path, scope=policy.workspace_scope,
                    )
                else:
                    result = await asyncio.to_thread(
                        file_preview_payload, path, scope=policy.workspace_scope,
                    )
            except TemporaryChatError as exc:
                await self.send_webui_response(
                    connection, request_id, status=404, message=exc.detail,
                )
            except WebUIFilePreviewError as exc:
                if probe and not metadata_only and exc.status in {400, 403, 404, 413, 415}:
                    await self.send_webui_response(
                        connection, request_id, result={"available": False},
                    )
                else:
                    await self.send_webui_response(
                        connection, request_id, status=exc.status, message=exc.message,
                    )
            else:
                await self.send_webui_response(connection, request_id, result=result)
            return

        payload_digest = hashlib.sha256(
            json.dumps(
                payload,
                ensure_ascii=False,
                sort_keys=True,
                separators=(",", ":"),
            ).encode("utf-8")
        ).digest()
        self.prune_request_operations()
        operation = self.request_operations.get(request_id)
        is_replay = operation is not None
        if operation is not None and (
            operation.action != action or operation.payload_digest != payload_digest
        ):
            await self.send_webui_response(
                connection,
                request_id,
                status=409,
                message="request_id was already used for a different WebUI mutation",
            )
            return
        if operation is None:
            operation_task = asyncio.create_task(
                self.execute_webui_request(
                    connection,
                    action,
                    payload,
                    client_id=client_id,
                )
            )
            new_operation = WebUIRequestOperation(
                action=action,
                payload_digest=payload_digest,
                task=operation_task,
            )
            operation = new_operation
            self.request_operations[request_id] = new_operation

            def mark_complete(_task: asyncio.Task[WebUIRequestResult]) -> None:
                current = self.request_operations.get(request_id)
                if current is not new_operation:
                    return
                new_operation.completed_at = time.monotonic()
                self.prune_request_operations()

            operation_task.add_done_callback(mark_complete)

        key = (connection, request_id)
        if key in self.request_tasks:
            return
        delivery_task = asyncio.create_task(
            self.deliver_webui_request(
                connection,
                request_id,
                operation.task,
                # 独立卡片修复的重放也不占连接锁，普通变更仍按原有顺序投递。
                sequence=is_replay and action != "interactive_ui.repair",
            )
        )
        self.request_tasks[key] = delivery_task

    def prune_request_operations(self) -> None:
        now = time.monotonic()
        for request_id, operation in tuple(self.request_operations.items()):
            if (
                operation.completed_at is not None
                and now - operation.completed_at >= _WEBUI_REQUEST_CACHE_TTL_S
            ):
                self.request_operations.pop(request_id, None)

        completed = sorted(
            (
                (operation.completed_at, request_id)
                for request_id, operation in self.request_operations.items()
                if operation.completed_at is not None
            ),
            key=lambda item: item[0],
        )
        for _, request_id in completed[:-_WEBUI_REQUEST_CACHE_MAX]:
            self.request_operations.pop(request_id, None)

    def discard_request_lock_if_idle(self, connection: ServerConnection) -> None:
        if connection in self._webui_connections:
            return
        if any(task_connection is connection for task_connection, _ in self.request_tasks):
            return
        self.request_locks.pop(connection, None)

    async def deliver_webui_request(
        self,
        connection: ServerConnection,
        request_id: str,
        operation_task: asyncio.Task[WebUIRequestResult],
        *,
        sequence: bool = False,
    ) -> None:
        try:
            if sequence:
                lock = self.request_locks.setdefault(connection, asyncio.Lock())
                async with lock:
                    result = await asyncio.shield(operation_task)
                    await self.send_webui_response(
                        connection,
                        request_id,
                        result=result.result,
                        status=result.status,
                        message=result.message,
                        kind=result.kind,
                    )
                return
            result = await asyncio.shield(operation_task)
            await self.send_webui_response(
                connection,
                request_id,
                result=result.result,
                status=result.status,
                message=result.message,
                kind=result.kind,
            )
        finally:
            self.request_tasks.pop((connection, request_id), None)
            self.discard_request_lock_if_idle(connection)

    async def execute_webui_request(
        self,
        connection: ServerConnection,
        action: str,
        payload: dict[str, Any],
        *,
        client_id: str | None = None,
    ) -> WebUIRequestResult:
        try:
            # 独立模型调用不持有连接锁；普通消息与其他变更可继续处理。
            if action == "interactive_ui.repair":
                return await self._execute_interactive_ui_repair(connection, payload)
            lock = self.request_locks.setdefault(connection, asyncio.Lock())
            async with lock:
                if action in _CONVERSATION_ACTIONS:
                    return await self._execute_conversation_request(
                        connection,
                        action,
                        payload,
                        client_id=client_id or "webui",
                    )
                if action == "session.memory":
                    return await self._execute_session_memory_request(connection, payload)
                if action in {"background.update", "background.delete", "background.style"}:
                    from nanobot.webui.background import (
                        MAX_BYTES,
                        save_background,
                        save_background_style,
                    )

                    async def mutate_background() -> WebUIRequestResult:
                        try:
                            with self._http_router.bus.admission.activity():
                                directory = self._http_router.settings.config.path.parent / "webui"
                                if action == "background.delete":
                                    await asyncio.to_thread((directory / "background.png").unlink, missing_ok=True)
                                elif action == "background.style":
                                    try:
                                        await asyncio.to_thread(save_background_style, directory, payload.get("blur"), payload.get("veil"))
                                    except ValueError as exc:
                                        return WebUIRequestResult(status=400, message=str(exc))
                                else:
                                    reference = payload.get("reference")
                                    if not isinstance(reference, str):
                                        return WebUIRequestResult(status=400, message="Invalid attachment reference")
                                    owner = self._uploads.owner(connection)
                                    try:
                                        entry = self._uploads.store.inspect_single(reference, owner=owner)
                                        # Claim before yielding so disconnect cleanup cannot unlink the worker's source.
                                        self._uploads.store.commit_single(reference, owner=owner)

                                        def persist_staged_background() -> None:
                                            try:
                                                with entry.path.open("rb") as source:
                                                    data = source.read(MAX_BYTES + 1)
                                                save_background(directory, data, entry.mime)
                                            finally:
                                                entry.path.unlink(missing_ok=True)

                                        await asyncio.to_thread(persist_staged_background)
                                    except (AttachmentUploadError, ValueError) as exc:
                                        return WebUIRequestResult(status=400, message=str(exc))
                                return WebUIRequestResult(result={"ok": True})
                        except RuntimeMaintenanceError:
                            return WebUIRequestResult(status=503, message="Gateway update is being verified. Retry shortly.")
                        except Exception:
                            # shield_and_drain gives cancellation precedence; retain an
                            # observable failure even when its caller was cancelled.
                            logger.exception("Background mutation '{}' failed", action)
                            raise

                    async with self._background_lock:
                        return await shield_and_drain(mutate_background())
                response = await self._http_router.dispatch_webui_mutation(
                    connection,
                    action,
                    payload,
                )
                if 200 <= response.status_code < 300:
                    if action == "sidebar.update":
                        await self.broadcast_webui_event("sidebar_state_updated", state=response.result)
                    if action.startswith("session_cleanup."):
                        result = response.result if isinstance(response.result, Mapping) else {}
                        await self.broadcast_webui_event(
                            "session_cleanup_updated",
                            batch_id=result.get("batch_id"),
                            candidate_count=result.get("candidate_count", 0),
                            deleted=list(result.get("deleted") or []),
                        )
                    if (
                        action in {
                            "bots.create",
                            "bots.update",
                            "bots.duplicate",
                            "bots.delete",
                            "bots.avatar.update",
                            "settings.channel.configure",
                            "settings.feature.enable",
                        }
                        or (
                            action.startswith("settings.channel.connect.")
                            and isinstance(response.result, Mapping)
                            and response.result.get("status") == "succeeded"
                        )
                    ):
                        await self.broadcast_webui_event("bots_updated")
                    return WebUIRequestResult(result=response.result)
                return WebUIRequestResult(
                    status=response.status_code,
                    message=response.message,
                    kind=response.kind,
                )
        except asyncio.CancelledError:
            raise
        except Exception:
            logger.exception("WebUI mutation '{}' failed", action)
            return WebUIRequestResult(
                status=500,
                message="WebUI mutation failed",
            )

    async def _execute_interactive_ui_repair(
        self, connection: ServerConnection, payload: dict[str, Any],
    ) -> WebUIRequestResult:
        if connection not in self._webui_connections:
            return WebUIRequestResult(status=403, message="access_denied")
        chat_id, index = payload.get("chat_id"), payload.get("block_index")
        source_hash, error = payload.get("source_hash"), payload.get("error_summary")
        turn_id, node_id = payload.get("turn_id"), payload.get("node_id")
        mode, attempt = payload.get("mode"), payload.get("attempt")
        prior = payload.get("prior_attempts", [])
        if (
            not isinstance(chat_id, str) or type(index) is not int or index < 0
            or not isinstance(source_hash, str) or re.fullmatch(r"[0-9a-f]{8}", source_hash) is None
            or not isinstance(error, str) or not error.strip() or len(error) > 2000
            or (turn_id is not None and not isinstance(turn_id, str))
            or (node_id is not None and not isinstance(node_id, str))
            or not isinstance(mode, str) or mode not in {"auto", "manual"} or type(attempt) is not int
            or not 1 <= attempt <= (MAX_AUTO_REPAIR_ATTEMPTS if mode == "auto" else 1)
            or not isinstance(prior, list) or len(cast(list[object], prior)) > 3 or "original_html" in payload
        ):
            return WebUIRequestResult(status=400, message="Invalid card repair payload.")
        previous: list[dict[str, str]] = []
        for item in cast(list[object], prior):
            if not isinstance(item, dict) or set(cast(dict[object, object], item)) != {"error"}:
                return WebUIRequestResult(status=400, message="Invalid repair attempt summary.")
            reason = cast(dict[str, object], item).get("error")
            if not isinstance(reason, str) or len(reason) > 500:
                return WebUIRequestResult(status=400, message="Invalid repair attempt summary.")
            previous.append({"error": reason})
        try:
            with self._http_router.bus.admission.activity():
                result = await self.gateway.interactive_ui_repair.repair_card(
                    chat_id=chat_id, owner=connection, turn_id=turn_id, node_id=node_id,
                    block_index=index, source_hash=source_hash, error_summary=error,
                    prior_attempts=previous, mode=cast(Literal["auto", "manual"], mode), attempt=attempt,
                )
            return WebUIRequestResult(result={
                "html": result.html, "content": result.content, "persisted": result.persisted,
                "attempts_used": result.attempts_used, "model_name": result.model_name,
                "static_issues": [asdict(issue) for issue in result.remaining_static_issues],
                "failure_reason": result.failure_reason,
            })
        except InteractiveUIError as exc:
            return WebUIRequestResult(status=exc.status, message=str(exc))
        except ValueError as exc:
            status = 409 if str(exc) in {
                "interactive_ui_block_mismatch", "readonly_message", "stale_session_generation",
                "assistant_text_projection_mismatch",
            } else 400
            return WebUIRequestResult(status=status, message=str(exc))
        except RuntimeMaintenanceError:
            return WebUIRequestResult(status=503, message="Gateway is busy with maintenance.")

    async def send_webui_response(
        self,
        connection: ServerConnection,
        request_id: str,
        *,
        result: Any = None,
        status: int | None = None,
        message: str | None = None,
        kind: str | None = None,
    ) -> None:
        if status is None:
            await self._transport.webui_send_event(
                connection,
                "webui_response",
                request_id=request_id,
                ok=True,
                result=result,
            )
            return
        error: dict[str, Any] = {
            "status": status,
            "message": message or "WebUI mutation failed",
        }
        if kind is not None:
            error["kind"] = kind
        await self._transport.webui_send_event(
            connection,
            "webui_response",
            request_id=request_id,
            ok=False,
            error=error,
        )

    async def close(self) -> None:
        """Cancel command work and release application-owned gateway state."""
        delivery_tasks = tuple(self.request_tasks.values())
        operation_tasks = tuple(operation.task for operation in self.request_operations.values())
        for task in (*delivery_tasks, *operation_tasks):
            task.cancel()
        if delivery_tasks:
            await asyncio.gather(*delivery_tasks, return_exceptions=True)
        if operation_tasks:
            await asyncio.gather(*operation_tasks, return_exceptions=True)
        self.request_tasks.clear()
        self.request_locks.clear()
        self.request_operations.clear()
        await self._http_router.settings_routes.close()
        self.gateway.tokens.clear()
        self.gateway.endpoint.clear()
        self._temporary_chats.close()
