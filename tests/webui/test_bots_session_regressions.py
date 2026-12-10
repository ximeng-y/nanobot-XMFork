from __future__ import annotations

import asyncio
import json
from dataclasses import dataclass
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock
from urllib.parse import quote

import pytest
from websockets.datastructures import Headers
from websockets.http11 import Request

from nanobot.bots import BotRegistry
from nanobot.bus.queue import MessageBus
from nanobot.channels.websocket.runtime import WebSocketChannel, WebSocketConfig
from nanobot.config.loader import save_config
from nanobot.config.schema import Config
from nanobot.security.workspace_access import WorkspaceScopeError, build_workspace_scope
from nanobot.session.manager import SessionManager
from nanobot.webui.bots_api import BotsGatewayService
from nanobot.webui.gateway_services import GatewayServices, build_gateway_services
from nanobot.webui.settings_contracts import MutationParams
from nanobot.webui.transcript import session_display_facts


@dataclass
class GatewayFixture:
    root: Path
    registry: BotRegistry
    sessions: SessionManager
    bots: BotsGatewayService
    services: GatewayServices
    channel: WebSocketChannel
    connection: MagicMock
    bindings: list[str]
    custom_id: str

    def request(self, path: str) -> Request:
        return Request(path, Headers({
            "Host": "127.0.0.1:8765",
            "Authorization": f"Bearer {self.services.tokens.issue_api_token(60)}",
        }))

    async def get(self, path: str):
        return await self.services.http.dispatch(
            SimpleNamespace(remote_address=("127.0.0.1", 12345)),
            self.request(path),
        )

    async def envelope(self, **payload):
        await self.channel._dispatch_envelope(self.connection, "webui", payload)
        tasks = tuple(self.channel._commands.request_tasks.values())
        if tasks:
            await asyncio.gather(*tasks)

    def events(self):
        return [json.loads(call.args[0]) for call in self.connection.send.await_args_list]

    def save(self, key: str, *, metadata=None, facts=False, compact=False):
        session = self.sessions.get_or_create(key)
        session.metadata.update(metadata or {})
        for index in range(4):
            session.add_message("user", f"question {index} for {key}")
            session.add_message("assistant", f"answer {index} for {key}")
            if compact and index == 1:
                session.commit_summary_checkpoint("Summary of the first two turns")
        self.sessions.save(session)
        if facts:
            self.sessions.append_history(key, session_display_facts(session))
        return session


@pytest.fixture
async def gateway(tmp_path, monkeypatch):
    # 所有配置、数据库和历史迁移路径都指向本次隔离目录。
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setattr("nanobot.config.home._home_path", home)
    monkeypatch.setattr("nanobot.config.paths.get_data_dir", lambda: tmp_path / "data")
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    registry = BotRegistry(workspace)
    registry.ensure_default()
    custom = registry.create("Research")
    sessions = SessionManager(workspace)
    bindings: list[str] = []
    bots = BotsGatewayService(
        registry,
        session_manager=sessions,
        active_channels=lambda bot_id: bindings if bot_id == custom.id else (),
        channel_bot_id=lambda channel: custom.id if channel in {"qq", "email", "matrix", "feishu"} else None,
    )
    config_path = home / "config.json"
    save_config(Config.model_validate({
        "agents": {"defaults": {"workspace": str(workspace)}},
    }), config_path)
    config = WebSocketConfig(host="127.0.0.1", allow_from=["*"])
    services = build_gateway_services(
        config=config,
        bus=MessageBus(),
        session_manager=sessions,
        static_dist_path=None,
        workspace_path=workspace,
        default_restrict_to_workspace=True,
        config_path=config_path,
        runtime_model_name=None,
        runtime_surface="gateway",
        runtime_capabilities_overrides=None,
        bots=bots,
    )
    channel = WebSocketChannel(config, services.http.bus, gateway=services)
    connection = MagicMock()
    connection.remote_address = ("127.0.0.1", 12345)
    connection.send = AsyncMock()
    connection.request = Request("/", Headers())
    assert channel._authorize_websocket_handshake(
        connection, {"token": [services.tokens.issue_token(60, audience="webui")]},
    ) is None
    yield GatewayFixture(
        tmp_path, registry, sessions, bots, services, channel, connection, bindings, custom.id,
    )
    await channel._commands.close()
    await sessions.state.aclose()


@pytest.mark.parametrize("delete_workspace_dir", [False, True])
async def test_enabled_bindings_protect_custom_bot_before_registry_delete(gateway, delete_workspace_dir):
    gateway.bindings.extend(["qq", "feishu.second", "qq"])
    original = gateway.registry.get(gateway.custom_id)
    result = await gateway.services.http.dispatch_webui_mutation(
        gateway.connection,
        "bots.delete",
        {"bot_id": gateway.custom_id, "delete_workspace_dir": delete_workspace_dir},
    )
    assert result.status_code == 409
    assert "feishu.second, qq" in result.message
    assert gateway.registry.get(gateway.custom_id) == original
    assert gateway.registry.bot_dir(gateway.custom_id).is_dir()
    gateway.bindings.clear()
    deleted = await gateway.services.http.dispatch_webui_mutation(
        gateway.connection, "bots.delete", {"bot_id": gateway.custom_id},
    )
    assert deleted.status_code == 200


@pytest.mark.parametrize("key", [
    "qq:alice",
    "email:person+notes@example.org",
    "matrix:!room:example.org",
    "feishu.second:oc_123",
])
@pytest.mark.parametrize("action", ["session.delete", "conversation.edit_user"])
async def test_external_history_mutations_stop_before_cleanup(gateway, monkeypatch, key, action):
    gateway.save(key)
    cleanup = AsyncMock()
    reclaim = MagicMock()
    monkeypatch.setattr(gateway.services.http, "discard_session", cleanup)
    monkeypatch.setattr(gateway.services.attachments, "reclaim_deleted_sessions", reclaim)
    payload = {"key": key} if action == "session.delete" else {
        "chat_id": key, "node_id": "legacy-node:0", "expected_revision": 0, "content": "edited",
    }
    before = gateway.sessions.read_session_file(key)
    result = await gateway.services.http.dispatch_webui_mutation(gateway.connection, action, payload)
    assert (result.status_code, result.kind) == (409, "session_read_only")
    await gateway.envelope(type="webui_request", request_id="external-mutation", action=action, payload=payload)
    response = gateway.events()[-1]
    assert response["error"]["status"] == 409
    assert response["error"]["kind"] == "session_read_only"
    # HTTP 删除处理器也必须在任何清理前拦截完整外部键。
    deleted = await gateway.services.http._handle_session_delete(key, MutationParams({}))
    assert (deleted.status_code, deleted.kind) == (409, "session_read_only")
    assert gateway.sessions.read_session_file(key) == before
    cleanup.assert_not_awaited()
    reclaim.assert_not_called()


@pytest.mark.parametrize("key", [
    "qq:alice",
    "email:person+notes@example.org",
    "matrix:!room:example.org",
    "feishu.second:oc_123",
    "email:" + "long-address-" * 9 + "@example.org",
])
async def test_canonical_external_history_paginates_original_messages_and_summary(gateway, key):
    gateway.save(key, compact=True, metadata={"bot_id": "default"})
    assert gateway.sessions.project_history(key, lambda history: history.turn_count) == 0
    listed = await gateway.get("/api/sessions")
    rows = {row["key"]: row for row in json.loads(listed.body)["sessions"]}
    assert rows[key]["read_only"] is True
    assert rows[key]["bot_id"] == gateway.custom_id
    route = f"/api/sessions/{quote(key, safe='')}"
    response = await gateway.get(route + "/webui-thread?limit=2")
    assert response.status_code == 200
    data = json.loads(response.body)
    assert data["sessionKey"] == key
    assert data["source_channel"] == key.split(":", 1)[0].split(".", 1)[0]
    assert data["read_only"] is True
    assert data["active_turn_id"] is None
    seen = [event["text"] for event in data["events"] if event["event"] in {"user_message", "message"}]
    while data["page"]["has_more_before"]:
        response = await gateway.get(
            route + "/webui-thread?limit=2&before=" + quote(data["page"]["before_cursor"], safe=""),
        )
        assert response.status_code == 200
        data = json.loads(response.body)
        seen[:0] = [event["text"] for event in data["events"] if event["event"] in {"user_message", "message"}]
    assert seen == [
        text for index in range(4)
        for text in (f"question {index} for {key}", f"answer {index} for {key}")
    ]
    context = await gateway.get(route + "/context")
    assert context.status_code == 200
    assert json.loads(context.body)["archived_summary"] == "Summary of the first two turns"
    assert gateway.sessions.project_history(key, lambda history: history.turn_count) == 0


async def test_public_history_contract_keeps_private_and_internal_sessions_out(gateway):
    gateway.save("qq:public")
    gateway.save("qq:private", metadata={"session_type": "private"})
    gateway.save("dream:private")
    gateway.save("subagent:private")
    listed = await gateway.get("/api/sessions")
    assert {row["key"] for row in json.loads(listed.body)["sessions"]} == {"qq:public"}
    for key in ("qq:private", "dream:private", "subagent:private"):
        for endpoint in ("webui-thread", "context", "webui-thread/prompts"):
            response = await gateway.get(f"/api/sessions/{quote(key, safe='')}/{endpoint}")
            assert response.status_code == 404


@pytest.mark.parametrize("transport", ["http", "websocket"])
async def test_deleted_bot_webui_history_can_still_be_archived_and_deleted(gateway, transport):
    key = "websocket:archived"
    gateway.save(key, metadata={
        "bot_id": gateway.custom_id, "bot_name_snapshot": "Research",
        "workspace_scope": build_workspace_scope(
            gateway.registry.bot_dir(gateway.custom_id), "restricted", source_channel="websocket",
        ).metadata(),
    }, facts=True)
    gateway.registry.delete(gateway.custom_id)
    thread = await gateway.get(f"/api/sessions/{quote(key, safe='')}/webui-thread")
    assert thread.status_code == 200
    assert json.loads(thread.body)["bot_deleted"] is True
    if transport == "http":
        archived = await gateway.services.http.dispatch_webui_mutation(
            gateway.connection, "sidebar.update",
            {"state": {}, "archive_changes": {"add": [key], "remove": []}},
        )
        assert archived.status_code == 200
        assert archived.result["archived_keys"] == [key]
        deleted = await gateway.services.http.dispatch_webui_mutation(
            gateway.connection, "session.delete", {"key": key},
        )
        assert deleted.status_code == 200
        assert deleted.result["deleted"] is True
    else:
        await gateway.envelope(
            type="webui_request", request_id="archive", action="sidebar.update",
            payload={"state": {}, "archive_changes": {"add": [key], "remove": []}},
        )
        assert gateway.events()[-1]["result"]["archived_keys"] == [key]
        await gateway.envelope(
            type="webui_request", request_id="delete", action="session.delete", payload={"key": key},
        )
        assert gateway.events()[-1]["result"]["deleted"] is True
    assert gateway.sessions.read_session_file(key) is None


@pytest.mark.parametrize("old_scope", [False, True])
async def test_legacy_first_message_atomically_binds_default_bot_and_scope(gateway, old_scope):
    metadata = {}
    if old_scope:
        metadata["workspace_scope"] = build_workspace_scope(
            gateway.registry.root, "restricted", source_channel="websocket",
        ).metadata()
    original = gateway.save("websocket:legacy", metadata=metadata)
    before_messages = list(original.messages)
    await gateway.envelope(
        type="message", chat_id="legacy", content="continue", webui=True, turn_id="legacy-turn",
    )
    snapshot = await gateway.sessions.state.read_metadata("websocket:legacy")
    assert gateway.sessions.read_session_version("websocket:legacy")[0] == original.generation
    assert snapshot["metadata"]["bot_id"] == "default"
    assert snapshot["metadata"]["bot_name_snapshot"] == "Nanobot"
    assert snapshot["metadata"]["workspace_scope"]["project_path"] == str(
        gateway.registry.bot_dir("default"),
    )
    assert gateway.sessions.read_session_file("websocket:legacy")["messages"] == before_messages
    assert gateway.events()[-1]["event"] == "message_accepted"
    await gateway.envelope(type="set_bot", chat_id="legacy", bot_id=gateway.custom_id)
    assert gateway.events()[-1]["kind"] == "bot_locked"


async def test_existing_bot_project_lock_is_preserved(gateway):
    scope = build_workspace_scope(
        gateway.registry.bot_dir(gateway.custom_id), "restricted", source_channel="websocket",
    )
    original = gateway.save("websocket:locked", metadata={
        "bot_id": gateway.custom_id, "workspace_scope": scope.metadata(),
    })
    before = gateway.sessions.read_session_file(original.key)
    with pytest.raises(WorkspaceScopeError, match="project_locked"):
        await gateway.services.workspaces.persist_scope(
            "locked",
            build_workspace_scope(
                gateway.registry.bot_dir("default"), "restricted", source_channel="websocket",
            ),
            metadata={"bot_id": "default"},
        )
    assert gateway.sessions.read_session_file(original.key) == before


async def test_custom_temporary_chat_uses_owned_draft_on_first_and_followup_messages(gateway):
    await gateway.envelope(type="new_temporary_chat", bot_id=gateway.custom_id)
    attached = next(event for event in gateway.events() if event["event"] == "attached")
    chat_id = attached["chat_id"]
    assert attached["bot_id"] == gateway.custom_id
    for index in range(2):
        await gateway.envelope(
            type="message", chat_id=chat_id, content=f"temporary {index}", webui=True,
            turn_id=f"temporary-turn-{index}",
        )
        assert gateway.events()[-1]["event"] == "message_accepted"
        policy = gateway.services.temporary_chats.message_policy(gateway.connection, chat_id, "")
        assert policy.bot_id == gateway.custom_id
        assert policy.workspace_scope.project_path == gateway.registry.bot_dir(gateway.custom_id)
        assert gateway.sessions.read_session_file(f"websocket:{chat_id}") is None
    await gateway.envelope(type="set_bot", chat_id=chat_id, bot_id="default")
    assert gateway.events()[-1]["bot_id"] == "default"
    await gateway.envelope(
        type="message", chat_id=chat_id, content="after switch", webui=True, turn_id="after-switch",
    )
    assert gateway.events()[-1]["event"] == "message_accepted"


@pytest.mark.parametrize(
    ("change", "expected_mode"),
    [
        ({"type": "set_bot", "bot_id": "default"}, "restricted"),
        ({"type": "set_workspace_scope", "workspace_scope": {"access_mode": "full"}}, "full"),
    ],
    ids=["bot", "workspace-scope"],
)
async def test_temporary_chat_changes_require_owning_connection(gateway, change, expected_mode):
    await gateway.envelope(
        type="new_temporary_chat", bot_id=gateway.custom_id, access_mode="restricted",
    )
    chat_id = next(event["chat_id"] for event in gateway.events() if event["event"] == "attached")
    before_draft = await gateway.bots.identity_for_chat(chat_id)
    temporary = gateway.services.temporary_chats
    before_policy = temporary.message_policy(gateway.connection, chat_id, "")
    owner_event_count = len(gateway.events())

    other = MagicMock()
    other.remote_address = ("127.0.0.1", 12346)
    other.send = AsyncMock()
    other.request = Request("/", Headers())
    assert gateway.channel._authorize_websocket_handshake(
        other, {"token": [gateway.services.tokens.issue_token(60, audience="webui")]},
    ) is None
    await gateway.channel._dispatch_envelope(other, "webui", {"type": "new_temporary_chat"})
    other_chat_id = json.loads(other.send.await_args.args[0])["chat_id"]
    assert temporary.owns(other, other_chat_id)

    await gateway.channel._dispatch_envelope(other, "webui", {**change, "chat_id": chat_id})
    rejected = json.loads(other.send.await_args.args[0])
    assert rejected["event"] == "error"
    assert rejected["detail"] == "temporary_chat_unavailable"
    assert len(gateway.events()) == owner_event_count
    assert await gateway.bots.identity_for_chat(chat_id) == before_draft
    assert temporary.message_policy(gateway.connection, chat_id, "") == before_policy

    await gateway.envelope(
        type="message", chat_id=chat_id, webui=True, content="continue", turn_id="owner-turn",
    )
    assert gateway.events()[-1]["event"] == "message_accepted"

    await gateway.envelope(chat_id=chat_id, **change)
    updated = gateway.events()[-1]
    assert updated["event"] == "session_updated"
    assert updated["bot_id"] == change.get("bot_id", gateway.custom_id)
    assert updated["workspace_scope"]["access_mode"] == expected_mode
    draft = await gateway.bots.identity_for_chat(chat_id)
    policy = temporary.message_policy(gateway.connection, chat_id, "")
    assert draft.bot_id == policy.bot_id == updated["bot_id"]
    assert draft.workspace_scope == policy.workspace_scope


async def test_authenticated_avatar_query_keeps_version_cache_and_security_headers(gateway):
    avatar = gateway.bots.avatar_payload(gateway.custom_id)
    route = f"/api/bots/{gateway.custom_id}/avatar?v={quote(avatar.version, safe='')}"
    bearer = await gateway.get(route)
    request = Request(
        route + "&token=" + quote(gateway.services.tokens.issue_api_token(60), safe=""),
        Headers({"Host": "127.0.0.1:8765"}),
    )
    query = await gateway.services.http.dispatch(gateway.connection, request)
    for response in (bearer, query):
        assert response.status_code == 200
        assert response.body == avatar.content
        assert response.headers["Cache-Control"] == "private, max-age=31536000, immutable"
        assert response.headers["ETag"] == f'"{avatar.version}"'
        assert response.headers["X-Content-Type-Options"] == "nosniff"
        assert response.headers["Content-Security-Policy"] == "sandbox"
    unversioned = await gateway.get(f"/api/bots/{gateway.custom_id}/avatar")
    assert unversioned.headers["Cache-Control"] == "no-store"


@pytest.mark.parametrize("action", ["memory.archive.delete", "memory.delete_archived"])
async def test_memory_archive_delete_alias_uses_same_handler(gateway, monkeypatch, action):
    deleted = MagicMock(return_value={"deleted": ["import-1"]})
    monkeypatch.setattr(gateway.services.memory, "delete_archived", deleted)
    result = await gateway.services.http.dispatch_webui_mutation(
        gateway.connection, action, {"ids": ["import-1"], "scope": "global"},
    )
    assert result.status_code == 200
    assert result.result == {"deleted": ["import-1"]}
    deleted.assert_called_once_with(["import-1"], "global")
