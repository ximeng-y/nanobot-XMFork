from __future__ import annotations

import asyncio
import base64
import json
from dataclasses import asdict, dataclass, replace
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock
from urllib.parse import quote

import pytest
from websockets.datastructures import Headers
from websockets.http11 import Request

from nanobot.bus.queue import MessageBus
from nanobot.bus.runtime_events import RuntimeEventContext, SessionTurnPersisted
from nanobot.channels.websocket.runtime import WebSocketChannel, WebSocketConfig
from nanobot.config.loader import save_config
from nanobot.config.schema import Config
from nanobot.session.manager import SessionManager
from nanobot.webui.bots_api import BotsGatewayService
from nanobot.webui.gateway_services import GatewayServices, build_gateway_services
from nanobot.webui.outbound_delivery import WebUIOutboundDelivery
from nanobot.webui.transcript import session_display_facts


class BotNotFoundError(Exception):
    pass


class BotConflictError(Exception):
    pass


class BotProtectedError(Exception):
    pass


@dataclass
class FakeProfile:
    id: str
    name: str
    kind: str
    channel_origin: str | None
    avatar: dict[str, object]
    default_model_preset: str | None
    access_mode: str
    memory: dict[str, bool]
    created_at: str = "2026-12-05T00:00:00"
    updated_at: str = "2026-12-05T00:00:00"
    deleted_at: str | None = None

    def to_dict(self) -> dict[str, object]:
        return asdict(self)


class FakeRegistry:
    def __init__(self, root: Path):
        self.root = root
        self.profiles: dict[str, FakeProfile] = {}
        self.personas: dict[str, str] = {}
        self._counter = 0
        self.upsert(
            FakeProfile(
                id="default",
                name="Nanobot",
                kind="default",
                channel_origin=None,
                avatar={"type": "svg", "file": "avatar.svg", "seed": "default", "version": "v1"},
                default_model_preset=None,
                access_mode="restricted",
                memory={"use_global": True, "contribute_global": False, "enable_local": False},
            ),
            "Default persona text.",
        )

    def upsert(self, profile: FakeProfile, persona: str) -> FakeProfile:
        self.profiles[profile.id] = profile
        self.personas[profile.id] = persona
        self.bot_dir(profile.id).mkdir(parents=True, exist_ok=True)
        return profile

    def get(self, bot_id: str, *, include_deleted: bool = False) -> FakeProfile | None:
        profile = self.profiles.get(bot_id)
        if profile is None or (profile.deleted_at is not None and not include_deleted):
            return None
        return profile

    def list(self, *, include_deleted: bool = False) -> list[FakeProfile]:
        profiles = [
            profile
            for profile in self.profiles.values()
            if include_deleted or profile.deleted_at is None
        ]
        return sorted(profiles, key=lambda profile: 0 if profile.kind == "default" else 1)

    def bot_dir(self, bot_id: str) -> Path:
        return self.root / bot_id

    def create(
        self,
        name: str,
        *,
        agents_md: str | None = None,
        avatar: dict[str, object] | None = None,
        default_model_preset: str | None = None,
        access_mode: str | None = None,
        memory: dict[str, object] | None = None,
    ) -> FakeProfile:
        self._counter += 1
        bot_id = f"custom-{self._counter}"
        profile = FakeProfile(
            id=bot_id,
            name=name,
            kind="custom",
            channel_origin=None,
            avatar=avatar or {
                "type": "svg",
                "file": "avatar.svg",
                "seed": name,
                "version": "v1",
            },
            default_model_preset=default_model_preset,
            access_mode=access_mode or "restricted",
            memory=dict(memory or {
                "use_global": True,
                "contribute_global": False,
                "enable_local": False,
            }),
        )
        return self.upsert(profile, agents_md or "Default persona text.")

    def update(
        self,
        bot_id: str,
        *,
        name: str | None = None,
        agents_md: str | None = None,
        avatar: dict[str, object] | None = None,
        default_model_preset: str | None | object = ...,
        access_mode: str | None = None,
        memory: dict[str, object] | None = None,
    ) -> FakeProfile:
        profile = self.get(bot_id)
        if profile is None:
            raise BotNotFoundError(bot_id)
        changes: dict[str, object] = {}
        if name is not None:
            changes["name"] = name
        if avatar is not None:
            changes["avatar"] = avatar
        if default_model_preset is not ...:
            changes["default_model_preset"] = default_model_preset
        if access_mode is not None:
            changes["access_mode"] = access_mode
        if memory is not None:
            changes["memory"] = dict(memory)
        updated = replace(profile, **changes)
        self.profiles[bot_id] = updated
        if agents_md is not None:
            self.personas[bot_id] = agents_md
        return updated

    def duplicate(self, source_bot_id: str, *, name: str | None = None) -> FakeProfile:
        source = self.get(source_bot_id)
        if source is None:
            raise BotNotFoundError(source_bot_id)
        return self.create(
            name or f"{source.name} copy",
            agents_md=self.read_persona(source_bot_id),
            default_model_preset=source.default_model_preset,
            access_mode=source.access_mode,
            memory=source.memory,
        )

    def delete(
        self,
        bot_id: str,
        *,
        delete_workspace_dir: bool = False,
        active_channels: tuple[str, ...] = (),
    ) -> FakeProfile:
        profile = self.get(bot_id, include_deleted=True)
        if profile is None:
            raise BotNotFoundError(bot_id)
        if profile.kind == "default":
            raise BotProtectedError("default")
        if profile.channel_origin in active_channels:
            raise BotProtectedError("active channel")
        deleted = replace(profile, deleted_at="2026-12-05T01:00:00")
        self.profiles[bot_id] = deleted
        return deleted

    def read_avatar(self, bot_id: str) -> SimpleNamespace:
        profile = self.get(bot_id, include_deleted=True)
        if profile is None:
            raise BotNotFoundError(bot_id)
        return SimpleNamespace(
            avatar=SimpleNamespace(version=profile.avatar["version"]),
            content=b"<svg xmlns='http://www.w3.org/2000/svg'></svg>",
            content_type="image/svg+xml",
        )

    def read_persona(self, bot_id: str) -> str:
        if bot_id not in self.personas:
            raise BotNotFoundError(bot_id)
        return self.personas[bot_id]

    def ensure_channel(self, channel_name: str, **_: object) -> FakeProfile:
        bot_id = f"channel_{channel_name}"
        existing = self.get(bot_id)
        if existing is not None:
            return existing
        self._counter += 1
        profile = FakeProfile(
            id=bot_id,
            name=channel_name,
            kind="channel",
            channel_origin=channel_name,
            avatar={"type": "svg", "file": "avatar.svg", "seed": channel_name, "version": "v1"},
            default_model_preset=None,
            access_mode="restricted",
            memory={"use_global": True, "contribute_global": False, "enable_local": False},
        )
        return self.upsert(profile, "Channel persona.")


def build_services(
    tmp_path: Path,
    registry: FakeRegistry,
    *,
    session_manager: SessionManager | None = None,
    source_channel=None,
    channel_bot_id=None,
    channel_bot_changed=None,
    active_channels=None,
    sync_memory=None,
) -> GatewayServices:
    workspace = tmp_path / "workspace"
    workspace.mkdir(parents=True, exist_ok=True)
    config = Config.model_validate({"agents": {"defaults": {"workspace": str(workspace)}}})
    config_path = tmp_path / "config.json"
    save_config(config, config_path)
    bots = BotsGatewayService(
        registry,
        session_manager=session_manager,
        default_persona=lambda: "Default persona text.",
        channel_bot_id=channel_bot_id,
        channel_bot_changed=channel_bot_changed,
        active_channels=active_channels,
        sync_memory=sync_memory,
        source_channel=source_channel,
        has_local_memory=lambda bot_id: bot_id == "custom-1",
        model_preset_exists=lambda preset: preset != "missing",
    )
    return build_gateway_services(
        config=WebSocketConfig(host="127.0.0.1", allow_from=["*"]),
        bus=MessageBus(),
        session_manager=session_manager,
        static_dist_path=None,
        workspace_path=workspace,
        default_restrict_to_workspace=True,
        config_path=config_path,
        runtime_model_name=None,
        runtime_surface="gateway",
        runtime_capabilities_overrides=None,
        bots=bots,
    )


def api_request(path: str, token: str) -> Request:
    return Request(path, Headers({
        "Host": "127.0.0.1:8765",
        "Authorization": f"Bearer {token}",
    }))


def webui_connection(services: GatewayServices, channel: WebSocketChannel):
    connection = MagicMock()
    connection.remote_address = ("127.0.0.1", 12345)
    connection.send = AsyncMock()
    connection.request = Request("/", Headers())
    token = services.tokens.issue_token(60, audience="webui")
    assert channel._authorize_websocket_handshake(connection, {"token": [token]}) is None
    return connection


def sent_events(connection: MagicMock) -> list[dict[str, object]]:
    return [json.loads(call.args[0]) for call in connection.send.await_args_list]


def save_external_session(manager: SessionManager, key: str, **metadata: object) -> None:
    session = manager.get_or_create(key)
    session.metadata.update(metadata)
    session.add_message("user", f"message for {key}")
    manager.save(session)
    manager.append_history(key, session_display_facts(session))


@pytest.mark.asyncio
async def test_bot_http_routes_and_authenticated_mutations(tmp_path, monkeypatch):
    monkeypatch.setattr("nanobot.config.paths.get_data_dir", lambda: tmp_path / "data")
    registry = FakeRegistry(tmp_path / "bots")
    services = build_services(tmp_path, registry)
    connection = SimpleNamespace(remote_address=("127.0.0.1", 12345))
    token = services.tokens.issue_api_token(60)

    unauthorized = await services.http.dispatch(
        connection,
        Request("/api/bots", Headers({"Host": "127.0.0.1:8765"})),
    )
    listing = await services.http.dispatch(connection, api_request("/api/bots", token))
    detail = await services.http.dispatch(connection, api_request("/api/bots/default", token))
    avatar = await services.http.dispatch(
        connection,
        api_request("/api/bots/default/avatar?v=v1", token),
    )
    stale_avatar = await services.http.dispatch(
        connection,
        api_request("/api/bots/default/avatar?v=stale", token),
    )

    assert unauthorized.status_code == 401
    assert listing.status_code == 200
    assert listing.headers["Cache-Control"] == "no-store"
    payload = json.loads(listing.body)
    assert payload["default_bot_id"] == "default"
    assert payload["bots"][0]["id"] == "default"
    assert payload["bots"][0]["default_model_missing"] is False
    assert json.loads(detail.body)["agents_md"] == "Default persona text."
    assert avatar.status_code == 200
    assert avatar.headers["Content-Type"].startswith("image/svg+xml")
    assert avatar.headers["X-Content-Type-Options"] == "nosniff"
    assert avatar.headers["Content-Security-Policy"] == "sandbox"
    assert avatar.headers["Cache-Control"].startswith("private, max-age")
    assert avatar.headers["ETag"] == '"v1"'
    assert stale_avatar.status_code == 200
    assert stale_avatar.headers["Cache-Control"] == "no-store"
    assert "ETag" not in stale_avatar.headers

    created = await services.http.dispatch_webui_mutation(
        connection,
        "bots.create",
        {
            "name": "Research",
            "agents_md": "Research persona.",
            "avatar": {"type": "svg", "seed": "research"},
            "default_model_preset": "missing",
            "access_mode": "restricted",
            "memory": {"use_global": True, "contribute_global": True, "enable_local": True},
        },
    )
    assert created.status_code == 200
    created_bot = created.result["bot"]
    assert created_bot["id"] == "custom-1"
    assert created_bot["persona_summary"] == "Research persona."
    assert created_bot["default_model_missing"] is True
    assert created_bot["has_local_memory"] is True

    rejected = await services.http.dispatch_webui_mutation(
        connection,
        "bots.update",
        {"bot_id": "custom-1", "unexpected": True},
    )
    assert rejected.status_code == 400
    assert rejected.kind is None

    duplicated = await services.http.dispatch_webui_mutation(
        connection,
        "bots.duplicate",
        {"source_bot_id": "custom-1"},
    )
    assert duplicated.status_code == 200
    assert duplicated.result["bot"]["kind"] == "custom"

    deleted = await services.http.dispatch_webui_mutation(
        connection,
        "bots.delete",
        {"bot_id": "custom-1", "delete_workspace_dir": False},
    )
    assert deleted.status_code == 200
    assert deleted.result["bot"]["deleted_at"] is not None

    protected = await services.http.dispatch_webui_mutation(
        connection,
        "bots.delete",
        {"bot_id": "default", "delete_workspace_dir": False},
    )
    assert protected.status_code == 409


@pytest.mark.asyncio
async def test_bot_memory_sync_validates_mode_and_awaits_service(tmp_path, monkeypatch):
    monkeypatch.setattr("nanobot.config.paths.get_data_dir", lambda: tmp_path / "data")
    registry = FakeRegistry(tmp_path / "bots")
    registry.create("Research")
    calls: list[tuple[str, str]] = []

    async def sync_memory(bot_id: str, mode: str) -> dict[str, object]:
        calls.append((bot_id, mode))
        return {"status": "ok", "summary": "merged", "commit_sha": "abc123"}

    services = build_services(tmp_path, registry, sync_memory=sync_memory)
    connection = SimpleNamespace(remote_address=("127.0.0.1", 12345))

    synced = await services.http.dispatch_webui_mutation(
        connection,
        "bots.sync_memory_to_global",
        {"bot_id": "custom-1", "mode": "merge"},
    )
    rejected = await services.http.dispatch_webui_mutation(
        connection,
        "bots.sync_memory_to_global",
        {"bot_id": "custom-1", "mode": "invalid"},
    )

    assert synced.status_code == 200
    assert synced.result == {
        "status": "ok",
        "summary": "merged",
        "commit_sha": "abc123",
    }
    assert rejected.status_code == 400
    assert calls == [("custom-1", "merge")]


@pytest.mark.asyncio
async def test_memory_scopes_filter_files_and_isolate_imports(tmp_path, monkeypatch):
    monkeypatch.setattr("nanobot.config.paths.get_data_dir", lambda: tmp_path / "data")
    registry = FakeRegistry(tmp_path / "bots")
    registry.create("Research", memory={"enable_local": True})
    global_root = tmp_path / "workspace"
    bot_root = registry.bot_dir("custom-1")
    for root, files in (
        (
            global_root,
            {
                "SOUL.md": "global soul",
                "AGENTS.md": "global agents must stay hidden",
                "USER.md": "global user",
                "memory/MEMORY.md": "global memory",
                "memory/wiki/global.md": "global wiki",
            },
        ),
        (
            bot_root,
            {
                "SOUL.md": "bot soul must stay hidden",
                "AGENTS.md": "bot agents",
                "USER.md": "bot user",
                "memory/MEMORY.md": "bot memory",
                "memory/wiki/bot.md": "bot wiki",
            },
        ),
    ):
        for relative, content in files.items():
            path = root / relative
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(content, encoding="utf-8")

    services = build_services(tmp_path, registry)
    connection = SimpleNamespace(remote_address=("127.0.0.1", 12345))
    token = services.tokens.issue_api_token(60)

    global_response = await services.http.dispatch(
        connection,
        api_request("/api/memory?scope=global", token),
    )
    bot_response = await services.http.dispatch(
        connection,
        api_request("/api/memory?scope=bot%3Acustom-1", token),
    )
    assert global_response.status_code == 200
    assert bot_response.status_code == 200
    assert [item["path"] for item in json.loads(global_response.body)["documents"]] == [
        "SOUL.md",
        "USER.md",
        "memory/MEMORY.md",
        "memory/wiki/global.md",
    ]
    assert [item["path"] for item in json.loads(bot_response.body)["documents"]] == [
        "AGENTS.md",
        "USER.md",
        "memory/MEMORY.md",
        "memory/wiki/bot.md",
    ]

    global_agents = await services.http.dispatch(
        connection,
        api_request("/api/memory/document?path=AGENTS.md&scope=global", token),
    )
    bot_agents = await services.http.dispatch(
        connection,
        api_request(
            "/api/memory/document?path=AGENTS.md&scope=bot%3Acustom-1",
            token,
        ),
    )
    assert global_agents.status_code == 404
    assert bot_agents.status_code == 200
    assert json.loads(bot_agents.body)["content"] == "bot agents"

    bot_import = await services.http.dispatch_webui_mutation(
        connection,
        "memory.import",
        {
            "name": "bot-source.md",
            "content_base64": base64.b64encode(b"bot source").decode(),
            "scope": "bot:custom-1",
        },
    )
    global_import = await services.http.dispatch_webui_mutation(
        connection,
        "memory.import",
        {
            "name": "global-source.md",
            "content_base64": base64.b64encode(b"global source").decode(),
            "scope": "global",
        },
    )
    assert bot_import.status_code == 200
    assert global_import.status_code == 200

    bot_imports = json.loads(bot_response.body)["imports"]
    global_imports = json.loads(global_response.body)["imports"]
    assert [item["name"] for item in bot_imports] == []
    assert [item["name"] for item in global_imports] == []

    bot_listing = await services.http.dispatch(
        connection,
        api_request("/api/memory?scope=bot%3Acustom-1", token),
    )
    global_listing = await services.http.dispatch(
        connection,
        api_request("/api/memory?scope=global", token),
    )
    assert [item["name"] for item in json.loads(bot_listing.body)["imports"]] == [
        "bot-source.md",
    ]
    assert [item["name"] for item in json.loads(global_listing.body)["imports"]] == [
        "global-source.md",
    ]

    registry.profiles["custom-1"] = replace(
        registry.profiles["custom-1"],
        deleted_at="2026-12-05T01:00:00",
    )
    deleted_scope = await services.http.dispatch(
        connection,
        api_request("/api/memory?scope=bot%3Acustom-1", token),
    )
    assert deleted_scope.status_code == 404


@pytest.mark.asyncio
async def test_active_channel_bot_cannot_be_deleted(tmp_path, monkeypatch):
    monkeypatch.setattr("nanobot.config.paths.get_data_dir", lambda: tmp_path / "data")
    registry = FakeRegistry(tmp_path / "bots")
    registry.ensure_channel("qq")
    services = build_services(
        tmp_path,
        registry,
        active_channels=lambda bot_id: ("qq",) if bot_id == "channel_qq" else (),
    )
    connection = SimpleNamespace(remote_address=("127.0.0.1", 12345))

    deleted = await services.http.dispatch_webui_mutation(
        connection,
        "bots.delete",
        {"bot_id": "channel_qq", "delete_workspace_dir": False},
    )

    assert deleted.status_code == 409
    assert registry.get("channel_qq") is not None


@pytest.mark.asyncio
async def test_channel_rebind_updates_runtime_binding_and_broadcasts_refresh(
    tmp_path,
    monkeypatch,
):
    monkeypatch.setattr("nanobot.config.paths.get_data_dir", lambda: tmp_path / "data")
    bindings: dict[tuple[str, str], str | None] = {}
    registry = FakeRegistry(tmp_path / "bots")
    services = build_services(
        tmp_path,
        registry,
        channel_bot_id=lambda channel, instance_id: bindings.get(
            (channel, instance_id)
        ),
        channel_bot_changed=lambda channel, instance_id, bot_id: bindings.__setitem__(
            (channel, instance_id),
            bot_id,
        ),
    )
    channel = WebSocketChannel(
        WebSocketConfig(host="127.0.0.1", allow_from=["*"]),
        services.http.bus,
        gateway=services,
    )
    connection = webui_connection(services, channel)
    try:
        await channel._dispatch_envelope(
            connection,
            "webui",
            {
                "type": "webui_request",
                "request_id": "configure-channel-bot",
                "action": "settings.channel.configure",
                "payload": {
                    "name": "discord",
                    "values": {},
                    "bot_id": "default",
                },
            },
        )
        await asyncio.gather(*tuple(channel._commands.request_tasks.values()))
        events = sent_events(connection)
        response = next(
            event
            for event in events
            if event.get("event") == "webui_response"
        )
        assert response["ok"] is True
        assert response["result"]["bot_id"] == "default"
        assert any(event.get("event") == "bots_updated" for event in events)
        assert bindings[("discord", "default")] == "default"
        config = json.loads((tmp_path / "config.json").read_text(encoding="utf-8"))
        assert config["channels"]["discord"]["bot_id"] == "default"
    finally:
        await channel._commands.close()


@pytest.mark.asyncio
async def test_enable_and_connect_create_missing_channel_bots(
    tmp_path,
    monkeypatch,
):
    monkeypatch.setattr("nanobot.config.paths.get_data_dir", lambda: tmp_path / "data")

    def fake_feature_action(
        action: str,
        query: dict[str, list[str]],
        *,
        allow_install: bool = True,
        config_path: Path | None = None,
    ) -> dict[str, object]:
        assert action == "enable"
        raw_name = (
            query.get("name")
            if isinstance(query, dict)
            else query.values.get("name")
        )
        name = raw_name[0] if isinstance(raw_name, list) else raw_name
        assert isinstance(name, str)
        return {
            "features": [{
                "name": name,
                "display_name": name,
                "type": "channel",
                "instance_id": "default",
                "enabled": True,
                "installed": True,
                "ready": True,
                "status": "enabled",
            }],
            "enabled_count": 1,
            "requires_restart": True,
            "last_action": {
                "ok": True,
                "message": f"Enabled channel '{name}'",
                "enabled": True,
            },
        }

    monkeypatch.setattr(
        "nanobot.webui.settings_routes.nanobot_features_action",
        fake_feature_action,
    )
    connector = SimpleNamespace(
        handle=AsyncMock(return_value={
            "status": "succeeded",
            "instance_id": "default",
        }),
    )
    monkeypatch.setattr(
        "nanobot.channels.plugin.ChannelPlugin.load_connector",
        lambda self: connector,
    )

    bindings: dict[tuple[str, str], str | None] = {}
    registry = FakeRegistry(tmp_path / "bots")
    services = build_services(
        tmp_path,
        registry,
        channel_bot_id=lambda channel, instance_id: bindings.get(
            (channel, instance_id)
        ),
        channel_bot_changed=lambda channel, instance_id, bot_id: bindings.__setitem__(
            (channel, instance_id),
            bot_id,
        ),
    )
    connection = SimpleNamespace(remote_address=("127.0.0.1", 12345))

    enabled = await services.http.dispatch_webui_mutation(
        connection,
        "settings.feature.enable",
        {"name": "qq"},
    )
    connected = await services.http.dispatch_webui_mutation(
        connection,
        "settings.channel.connect.start",
        {"channel": "discord", "instance_id": "default"},
    )

    assert enabled.status_code == 200
    enabled_feature = next(
        feature
        for feature in enabled.result["features"]
        if feature["name"] == "qq"
    )
    assert enabled_feature["bot_id"] == "channel_qq"
    assert connected.status_code == 200
    assert connected.result["bot_id"] == "channel_discord"
    assert registry.get("channel_qq") is not None
    assert registry.get("channel_discord") is not None
    config = json.loads((tmp_path / "config.json").read_text(encoding="utf-8"))
    assert config["channels"]["qq"]["bot_id"] == "channel_qq"
    assert config["channels"]["discord"]["bot_id"] == "channel_discord"


@pytest.mark.asyncio
async def test_external_sessions_are_listed_read_only_and_private_keys_hidden(tmp_path, monkeypatch):
    monkeypatch.setattr("nanobot.config.paths.get_data_dir", lambda: tmp_path / "data")
    registry = FakeRegistry(tmp_path / "bots")
    registry.create("Channel Bot", access_mode="restricted")
    manager = SessionManager(tmp_path / "workspace")
    save_external_session(manager, "websocket:local", bot_id="default")
    save_external_session(manager, "qq:alice", bot_id="default")
    save_external_session(manager, "dream:private", bot_id="default")
    save_external_session(manager, "subagent:private", bot_id="default")
    save_external_session(manager, "unknown:private", bot_id="default")
    services = build_services(
        tmp_path,
        registry,
        session_manager=manager,
        source_channel=lambda key: "qq" if key.startswith("qq:") else None,
        channel_bot_id=lambda channel, instance_id: (
            "custom-1" if channel == "qq" and instance_id == "default" else None
        ),
    )
    connection = SimpleNamespace(remote_address=("127.0.0.1", 12345))
    channel = WebSocketChannel(
        WebSocketConfig(host="127.0.0.1", allow_from=["*"]),
        services.http.bus,
        gateway=services,
    )
    ws_connection = webui_connection(services, channel)
    try:
        await channel._dispatch_envelope(
            ws_connection,
            "webui",
            {
                "type": "message",
                "chat_id": "qq:alice",
                "content": "must stay external",
                "webui": True,
            },
        )
        blocked_message = sent_events(ws_connection)[-1]
        assert blocked_message["event"] == "error"
        assert blocked_message["detail"] == "session_read_only"
        assert blocked_message["kind"] == "session_read_only"
    finally:
        await channel._commands.close()
    token = services.tokens.issue_api_token(60)

    response = await services.http.dispatch(
        connection,
        api_request("/api/sessions", token),
    )
    assert response.status_code == 200
    rows = {row["key"]: row for row in json.loads(response.body)["sessions"]}
    assert set(rows) == {"websocket:local", "qq:alice"}
    assert rows["websocket:local"]["read_only"] is False
    assert rows["websocket:local"]["source_channel"] == "websocket"
    assert rows["qq:alice"]["bot_id"] == "custom-1"
    assert rows["qq:alice"]["bot_name"] == "Channel Bot"
    assert rows["qq:alice"]["bot_deleted"] is False
    assert rows["qq:alice"]["bot_locked"] is True
    assert rows["qq:alice"]["source_channel"] == "qq"
    assert rows["qq:alice"]["read_only"] is True

    blocked = await services.http.dispatch_webui_mutation(
        connection,
        "conversation.edit_user",
        {
            "chat_id": "qq:alice",
            "node_id": "node-1",
            "expected_revision": 0,
            "content": "cannot write",
        },
    )
    assert blocked.status_code == 409
    assert blocked.kind == "session_read_only"

    thread_response = await services.http.dispatch(
        connection,
        api_request(
            f"/api/sessions/{quote('qq:alice', safe='')}/webui-thread",
            token,
        ),
    )
    assert thread_response.status_code == 200
    thread = json.loads(thread_response.body)
    assert thread["bot_id"] == "custom-1"
    assert thread["read_only"] is True
    assert thread["source_channel"] == "qq"

    deleted = await services.http.dispatch_webui_mutation(
        connection,
        "session.delete",
        {"key": "qq:alice"},
    )
    assert deleted.status_code == 200
    assert deleted.result["deleted"] is True
    assert manager.read_session_metadata("qq:alice") is None
    await manager.state.aclose()


def test_deleted_bot_session_projection_uses_name_snapshot(tmp_path, monkeypatch):
    monkeypatch.setattr("nanobot.config.paths.get_data_dir", lambda: tmp_path / "data")
    registry = FakeRegistry(tmp_path / "bots")
    registry.create("Original name")
    registry.profiles["custom-1"] = replace(
        registry.profiles["custom-1"],
        name="Renamed before deletion",
        deleted_at="2026-12-05T01:00:00",
    )
    services = build_services(tmp_path, registry)

    projected = services.bots.project_sessions([{
        "key": "websocket:11111111-1111-4111-8111-111111111111",
        "metadata": {
            "bot_id": "custom-1",
            "bot_name_snapshot": "Original name",
        },
    }])

    access = projected["websocket:11111111-1111-4111-8111-111111111111"]
    assert access.bot_deleted is True
    assert access.bot_name == "Original name"
    assert access.read_only is True


@pytest.mark.asyncio
async def test_bot_draft_lock_and_first_message_metadata(tmp_path, monkeypatch):
    monkeypatch.setattr("nanobot.config.paths.get_data_dir", lambda: tmp_path / "data")
    registry = FakeRegistry(tmp_path / "bots")
    registry.create("Research", access_mode="restricted")
    manager = SessionManager(tmp_path / "workspace")
    services = build_services(tmp_path, registry, session_manager=manager)
    channel = WebSocketChannel(
        WebSocketConfig(host="127.0.0.1", allow_from=["*"]),
        services.http.bus,
        gateway=services,
    )
    connection = webui_connection(services, channel)
    try:
        await channel._dispatch_envelope(
            connection,
            "webui",
            {"type": "new_chat", "bot_id": "custom-1"},
        )
        attached = next(event for event in sent_events(connection) if event["event"] == "attached")
        chat_id = attached["chat_id"]
        assert attached["bot_id"] == "custom-1"
        assert attached["bot_locked"] is False
        assert attached["workspace_scope"]["project_path"] == str(tmp_path / "bots" / "custom-1")

        await channel._dispatch_envelope(
            connection,
            "webui",
            {
                "type": "set_workspace_scope",
                "chat_id": chat_id,
                "workspace_scope": {
                    "project_path": str(tmp_path / "outside"),
                    "access_mode": "restricted",
                },
            },
        )
        rejected_scope = sent_events(connection)[-1]
        assert rejected_scope["event"] == "error"
        assert rejected_scope["detail"] == "workspace_scope_rejected"
        assert rejected_scope["reason"] == "project_locked"

        await channel._dispatch_envelope(
            connection,
            "webui",
            {"type": "set_bot", "chat_id": chat_id, "bot_id": "default"},
        )
        updated = next(
            event
            for event in reversed(sent_events(connection))
            if event["event"] == "session_updated"
        )
        assert updated["bot_id"] == "default"
        assert updated["bot_locked"] is False

        await channel._dispatch_envelope(
            connection,
            "webui",
            {
                "type": "message",
                "chat_id": chat_id,
                "content": "hello",
                "webui": True,
                "turn_id": "turn-1",
            },
        )
        metadata = await manager.state.read_metadata(f"websocket:{chat_id}")
        assert metadata is not None
        assert metadata["metadata"]["bot_id"] == "default"
        assert metadata["metadata"]["bot_name_snapshot"] == "Nanobot"
        assert metadata["metadata"]["workspace_scope"]["project_path"] == str(
            tmp_path / "bots" / "default"
        )

        await channel._dispatch_envelope(
            connection,
            "webui",
            {"type": "set_bot", "chat_id": chat_id, "bot_id": "custom-1"},
        )
        locked = sent_events(connection)[-1]
        assert locked["event"] == "error"
        assert locked["kind"] == "bot_locked"
        assert locked["status"] == 409
    finally:
        await channel._commands.close()
        await manager.state.aclose()


@pytest.mark.asyncio
async def test_external_session_update_broadcast_uses_full_session_key(tmp_path):
    registry = FakeRegistry(tmp_path / "bots")
    bots = BotsGatewayService(
        registry,
        source_channel=lambda key: "qq" if key.startswith("qq:") else None,
    )
    bus = MessageBus()
    connection = object()
    transport = SimpleNamespace(
        webui_recipients=lambda audience: (connection,),
        webui_send_raw=AsyncMock(),
    )
    delivery = WebUIOutboundDelivery(
        transport,
        media=MagicMock(),
        transcripts=SimpleNamespace(sessions=None),
        temporary_chats=MagicMock(),
        session_projection=MagicMock(),
    )
    unbind = delivery.bind_external_session_updates(bus, bots=bots)
    try:
        await bus.publish(SessionTurnPersisted(
            context=RuntimeEventContext(
                channel="qq",
                chat_id="alice",
                session_key="qq:alice",
            ),
            turn_id="turn-1",
            sender_id="alice",
        ))
        await bus.publish(SessionTurnPersisted(
            context=RuntimeEventContext(
                channel="websocket",
                chat_id="local",
                session_key="websocket:local",
            ),
            turn_id="turn-2",
            sender_id="webui",
        ))
    finally:
        unbind()

    assert transport.webui_send_raw.await_count == 1
    assert json.loads(transport.webui_send_raw.await_args.args[1]) == {
        "event": "session_updated",
        "session_key": "qq:alice",
    }
