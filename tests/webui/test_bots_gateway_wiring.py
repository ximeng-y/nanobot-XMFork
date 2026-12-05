from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace

import pytest
from websockets.datastructures import Headers
from websockets.http11 import Request

from nanobot.agent.bot_runtime import make_bot_runtime_resolver
from nanobot.bots import BotRegistry
from nanobot.bus.events import OutboundMessage
from nanobot.bus.queue import MessageBus
from nanobot.channels.base import BaseChannel
from nanobot.channels.bot_binding import write_channel_bot_binding
from nanobot.channels.contracts import ChannelManagementSpec
from nanobot.channels.manager import ChannelManager
from nanobot.channels.plugin import ChannelPlugin, load_channel_package
from nanobot.config.loader import save_config
from nanobot.config.schema import Config
from nanobot.session.manager import SessionManager
from nanobot.webui.bots_api import BotsGatewayService
from nanobot.webui.transcript import session_display_facts


class _QQChannel(BaseChannel):
    name = "qq"
    display_name = "QQ"

    @classmethod
    def default_config(cls) -> dict[str, object]:
        return {"enabled": False}

    async def start(self) -> None:
        pass

    async def stop(self) -> None:
        pass

    async def send(self, msg: OutboundMessage) -> None:
        pass


_QQ_PLUGIN = ChannelPlugin(
    name=_QQChannel.name,
    display_name=_QQChannel.display_name,
    runtime=f"{__name__}:_QQChannel",
    management=ChannelManagementSpec(default_config=_QQChannel.default_config),
)


def _stub_plugins(monkeypatch: pytest.MonkeyPatch) -> None:
    websocket = load_channel_package("websocket")
    assert websocket is not None
    plugins = {"websocket": websocket, "qq": _QQ_PLUGIN}

    def discover(enabled_names: set[str] | None = None) -> dict[str, ChannelPlugin]:
        if enabled_names is None:
            return dict(plugins)
        return {
            name: plugin
            for name, plugin in plugins.items()
            if name in enabled_names
        }

    monkeypatch.setattr("nanobot.channels.registry.discover_plugins", discover)


def _build_manager(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    *,
    qq_enabled: bool,
    qq_bot_id: str | None = None,
) -> SimpleNamespace:
    monkeypatch.setattr("nanobot.config.paths.get_data_dir", lambda: tmp_path / "data")
    _stub_plugins(monkeypatch)
    workspace = tmp_path / "workspace"
    workspace.mkdir(parents=True)
    qq_config: dict[str, object] = {"enabled": qq_enabled}
    if qq_bot_id is not None:
        qq_config["bot_id"] = qq_bot_id
    config = Config.model_validate({
        "agents": {"defaults": {"workspace": str(workspace)}},
        "channels": {
            "websocket": {
                "enabled": True,
                "host": "127.0.0.1",
                "allowFrom": ["*"],
            },
            "qq": qq_config,
        },
    })
    config_path = tmp_path / "config.json"
    save_config(config, config_path)
    registry = BotRegistry(workspace)
    registry.ensure_default()
    sessions = SessionManager(workspace)
    runtime = make_bot_runtime_resolver(workspace, registry=registry)
    agent = SimpleNamespace(model_presets={"default": object()})
    manager = ChannelManager(
        config,
        MessageBus(),
        session_manager=sessions,
        webui_static_dist=False,
        config_path=config_path,
        bot_runtime=runtime,
        agent_loop=agent,
    )
    return SimpleNamespace(
        agent=agent,
        config_path=config_path,
        manager=manager,
        registry=registry,
        runtime=runtime,
        sessions=sessions,
        workspace=workspace,
    )


def _save_session(sessions: SessionManager, key: str) -> None:
    session = sessions.get_or_create(key)
    session.add_message("user", f"message for {key}")
    sessions.save(session)
    sessions.append_history(key, session_display_facts(session))


async def _api_json(services, path: str) -> dict[str, object]:
    token = services.tokens.issue_api_token(60)
    response = await services.http.dispatch(
        SimpleNamespace(remote_address=("127.0.0.1", 12345)),
        Request(path, Headers({
            "Host": "127.0.0.1:8765",
            "Authorization": f"Bearer {token}",
        })),
    )
    assert response.status_code == 200
    return json.loads(response.body)


@pytest.mark.asyncio
async def test_websocket_manager_assembles_bot_gateway_from_shared_runtime(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fixture = _build_manager(tmp_path, monkeypatch, qq_enabled=True)
    bot_id = "channel_qq"
    fixture.registry.update(bot_id, default_model_preset="missing")
    memory_file = fixture.workspace / bot_id / ".agents" / "memory" / "MEMORY.md"
    memory_file.parent.mkdir(parents=True, exist_ok=True)
    memory_file.write_text("custom durable memory\n", encoding="utf-8")
    external_key = "qq:group:12345.example"
    _save_session(fixture.sessions, external_key)

    services = fixture.manager.channels["websocket"].gateway
    assert services.bots is not None
    assert fixture.registry.get("channel_websocket") is None

    bots_payload = await _api_json(services, "/api/bots")
    bots = {bot["id"]: bot for bot in bots_payload["bots"]}
    assert bots[bot_id]["bound_channels"] == ["qq"]
    assert bots[bot_id]["has_local_memory"] is True
    assert bots[bot_id]["default_model_missing"] is True

    sessions_payload = await _api_json(services, "/api/sessions")
    sessions = {row["key"]: row for row in sessions_payload["sessions"]}
    assert external_key in sessions
    assert sessions[external_key]["bot_id"] == bot_id
    assert sessions[external_key]["source_channel"] == "qq"
    assert sessions[external_key]["read_only"] is True

    calls: list[dict[str, object]] = []

    async def fake_sync(loop, **kwargs):
        calls.append({"loop": loop, **kwargs})
        return {
            "status": "ok",
            "summary": "merged",
            "commit_sha": "abc123",
        }

    monkeypatch.setattr("nanobot.agent.memory_sync.sync_memory_to_global", fake_sync)
    for mode in ("merge", "overwrite"):
        result = await services.bots.sync_memory_to_global(bot_id, mode)
        assert result == {
            "status": "ok",
            "summary": "merged",
            "commit_sha": "abc123",
        }
    assert calls[0]["loop"] is fixture.agent
    assert calls[0]["bot_name"] == "qq"
    assert [call["mode"] for call in calls] == ["merge", "overwrite"]
    assert calls[0]["source"] is fixture.runtime.local_store(bot_id)
    assert calls[0]["destination"] is fixture.runtime.global_store()


def test_bot_gateway_resolves_runtime_binding_by_base_channel(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fixture = _build_manager(tmp_path, monkeypatch, qq_enabled=True)
    bots = BotsGatewayService(
        fixture.registry,
        channel_bot_id=fixture.runtime.channel_binding,
    )

    assert bots.channel_bot_id("qq") == "channel_qq"
    assert bots.channel_bot_id("qq", "secondary") == "channel_qq"
    writer = fixture.registry.create("Writer")
    fixture.runtime.bind_channel("qq", writer.id)
    assert bots.resolve_channel_bot("qq", "secondary", None, True) == writer.id


def test_channel_rebind_refreshes_runtime_without_writing_config_twice(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fixture = _build_manager(tmp_path / "enabled", monkeypatch, qq_enabled=True)
    writer = fixture.registry.create("Writer")
    write_channel_bot_binding(fixture.config_path, "qq", writer.id)
    monkeypatch.setattr(
        "nanobot.channels.manager.write_channel_bot_binding",
        lambda *args, **kwargs: pytest.fail("rebind callback must not write config"),
    )

    services = fixture.manager.channels["websocket"].gateway
    assert services.bots is not None
    services.bots.notify_channel_bot_changed("qq", "default", writer.id)

    assert fixture.runtime.channel_binding("qq") == writer.id
    assert services.bots.channel_bot_id("qq") == writer.id


def test_disabled_channel_does_not_precreate_bot(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fixture = _build_manager(
        tmp_path / "disabled",
        monkeypatch,
        qq_enabled=False,
        qq_bot_id="default",
    )

    assert "websocket" in fixture.manager.channels
    assert "qq" not in fixture.manager.channels
    assert fixture.registry.get("channel_qq") is None
    assert fixture.registry.get("channel_websocket") is None
    services = fixture.manager.channels["websocket"].gateway
    assert services.bots is not None
    assert services.bots.channel_bot_id("qq") is None
