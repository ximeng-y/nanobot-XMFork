from __future__ import annotations

import base64
import json
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from urllib.parse import quote

import pytest
from websockets.datastructures import Headers
from websockets.http11 import Request

from nanobot.agent.bot_runtime import make_bot_runtime_resolver
from nanobot.bots import BotRegistry
from nanobot.bus.events import OutboundMessage
from nanobot.bus.queue import MessageBus
from nanobot.channels.base import BaseChannel
from nanobot.channels.bot_binding import write_channel_bot_binding
from nanobot.channels.contracts import ChannelManagementSpec, channel_instance_specs
from nanobot.channels.manager import ChannelManager
from nanobot.channels.plugin import ChannelPlugin, load_channel_package
from nanobot.config.loader import load_config, save_config
from nanobot.config.schema import Config
from nanobot.session.manager import SessionManager
from nanobot.webui.bots_api import BotsGatewayService
from nanobot.webui.memory import MemoryAPIError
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


class _FeishuChannel(_QQChannel):
    name = "feishu"
    display_name = "Feishu"


_QQ_PLUGIN = ChannelPlugin(
    name=_QQChannel.name,
    display_name=_QQChannel.display_name,
    runtime=f"{__name__}:_QQChannel",
    management=ChannelManagementSpec(default_config=_QQChannel.default_config),
)


def _stub_plugins(monkeypatch: pytest.MonkeyPatch, *, with_feishu: bool = False) -> None:
    websocket = load_channel_package("websocket")
    assert websocket is not None
    plugins = {"websocket": websocket, "qq": _QQ_PLUGIN}
    if with_feishu:
        feishu = load_channel_package("feishu")
        assert feishu is not None
        plugins["feishu"] = replace(
            feishu, runtime=f"{__name__}:_FeishuChannel", dependencies=(),
        )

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
    feishu_section: dict[str, object] | None = None,
) -> SimpleNamespace:
    monkeypatch.setattr("nanobot.config.paths.get_data_dir", lambda: tmp_path / "data")
    _stub_plugins(monkeypatch, with_feishu=feishu_section is not None)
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
    if feishu_section is not None:
        config.channels.feishu = feishu_section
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


@pytest.mark.asyncio
async def test_memory_api_shares_runtime_scoped_documents_and_imports(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fixture = _build_manager(tmp_path, monkeypatch, qq_enabled=False)
    bot = fixture.registry.create("Writer", agents_md="writer persona")
    services = fixture.manager.channels["websocket"].gateway
    global_store = fixture.runtime.global_store()
    local_store = fixture.runtime.local_store(bot.id)
    binding = fixture.runtime.resolve_for_turn({"bot_id": bot.id}, channel="websocket")
    assert binding.global_store is global_store
    assert binding.local_store is local_store
    assert services.memory.imports is global_store.imports

    for scope, store, label in (
        ("global", global_store, "global"),
        (f"bot:{bot.id}", local_store, "bot"),
    ):
        store.memory_file.write_text(f"{label} resident", encoding="utf-8")
        store.user_file.write_text(f"{label} user", encoding="utf-8")
        (store.wiki_dir / "topic").mkdir(parents=True)
        (store.wiki_dir / "topic" / "note.md").write_text(
            f"{label} wiki", encoding="utf-8",
        )
        store.history_file.write_text("private journal", encoding="utf-8")
        encoded_scope = quote(scope, safe="")
        listing = await _api_json(services, f"/api/memory?scope={encoded_scope}")
        expected = {"USER.md", "memory/MEMORY.md", "memory/wiki/topic/note.md"}
        if scope != "global":
            expected.add("AGENTS.md")
        assert {item["path"] for item in listing["documents"]} == expected
        for path, expected_content in (
            ("memory/MEMORY.md", store.read_memory()),
            ("USER.md", f"{label} user"),
            ("memory/wiki/topic/note.md", f"{label} wiki"),
        ):
            document = await _api_json(
                services,
                f"/api/memory/document?scope={encoded_scope}&path={path}",
            )
            assert document == {"path": path, "content": expected_content}
        imported = await services.http.dispatch_webui_mutation(
            SimpleNamespace(),
            "memory.import",
            {
                "scope": scope,
                "name": f"{label}-source.md",
                "content_base64": base64.b64encode(f"{label} source".encode()).decode(),
            },
        )
        assert imported.status_code == 200
        [entry] = store.imports.list_entries()
        assert entry["name"] == f"{label}-source.md"
        assert services.memory.read_import(entry["id"], scope)["content"] == f"{label} source"
        listing = await _api_json(services, f"/api/memory?scope={encoded_scope}")
        assert listing["imports"] == store.imports.list_entries()
        assert services.memory.delete_archived([entry["id"]], scope) == {
            "deleted": [], "failed": [entry["id"]],
        }
        store.imports.archive(entry["id"])
        assert services.memory.payload(scope)["imports"] == store.imports.list_entries()
        deleted = await services.http.dispatch_webui_mutation(
            SimpleNamespace(), "memory.archive.delete", {"scope": scope, "ids": [entry["id"]]},
        )
        assert deleted.status_code == 200
        assert store.imports.list_entries() == []
        assert not (store.workspace / "memory").exists()

    assert services.memory.read_document("AGENTS.md", f"bot:{bot.id}")["content"] == "writer persona"
    fixture.registry.update(
        bot.id, memory={"use_global": False, "contribute_global": False, "enable_local": False},
    )
    assert services.memory.read_document("memory/MEMORY.md", f"bot:{bot.id}")["content"] == "bot resident"
    disabled_binding = fixture.runtime.resolve_for_turn({"bot_id": bot.id}, channel="websocket")
    assert disabled_binding.include_memory is False
    assert disabled_binding.global_store is None
    assert disabled_binding.local_store is None
    assert fixture.runtime.stores_for_binding(disabled_binding) == {}

    fixture.registry.delete(bot.id)
    token = services.tokens.issue_api_token(60)
    response = await services.http.dispatch(
        SimpleNamespace(remote_address=("127.0.0.1", 12345)),
        Request(f"/api/memory?scope={quote(f'bot:{bot.id}', safe='')}", Headers({
            "Host": "127.0.0.1:8765",
            "Authorization": f"Bearer {token}",
        })),
    )
    assert response.status_code == 404


@pytest.mark.parametrize("linked_directory", [".agents/memory", ".agents/memory/wiki"])
def test_runtime_memory_surface_rejects_linked_scoped_paths(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    create_symlink,
    linked_directory: str,
) -> None:
    fixture = _build_manager(tmp_path, monkeypatch, qq_enabled=False)
    bot = fixture.registry.create("Writer")
    services = fixture.manager.channels["websocket"].gateway
    store = fixture.runtime.local_store(bot.id)
    store.memory_file.write_text("private resident", encoding="utf-8")
    store.wiki_dir.mkdir()
    (store.wiki_dir / "note.md").write_text("private wiki", encoding="utf-8")
    directory = store.workspace / linked_directory
    moved = tmp_path / "outside"
    directory.rename(moved)
    create_symlink(directory, moved, target_is_directory=True)
    scope = f"bot:{bot.id}"
    for path in ("memory/wiki/note.md", ".agents/memory/MEMORY.md", "memory/history.jsonl"):
        with pytest.raises(MemoryAPIError) as error:
            services.memory.read_document(path, scope)
        assert error.value.status == 404
    if linked_directory == ".agents/memory":
        with pytest.raises(MemoryAPIError) as error:
            services.memory.read_document("memory/MEMORY.md", scope)
        assert error.value.status == 404
    paths = {document["path"] for document in services.memory.payload(scope)["documents"]}
    assert "memory/wiki/note.md" not in paths
    assert ("memory/MEMORY.md" in paths) == (linked_directory != ".agents/memory")


@pytest.mark.asyncio
async def test_feishu_second_instance_rebind_saves_once_and_refreshes_live_runtime(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fixture = _build_manager(
        tmp_path,
        monkeypatch,
        qq_enabled=False,
        feishu_section={
            "instances": [
                {
                    "id": "default", "enabled": True, "appId": "fake-first",
                    "appSecret": "fake-first-secret", "domain": "feishu", "name": "First",
                },
                {
                    "id": "secondary", "enabled": True, "appId": "fake-second",
                    "appSecret": "fake-second-secret", "domain": "lark", "name": "Second",
                    "encryptKey": "fake-encryption", "verificationToken": "fake-verification",
                    "allowFrom": ["fake-user"], "groupPolicy": "open", "streaming": False,
                },
            ],
        },
    )
    services = fixture.manager.channels["websocket"].gateway
    assert "feishu.secondary" in fixture.manager.channels
    original = load_config(fixture.config_path).channels.feishu
    feishu = load_channel_package("feishu")
    assert feishu is not None
    original_instances = [
        spec.config
        for spec in channel_instance_specs(feishu, {"instances": original["instances"]})
    ]
    writer = fixture.registry.create("Writer")
    writes: list[Path] = []
    real_save = save_config

    def counted_save(config, path):
        writes.append(path)
        real_save(config, path)

    monkeypatch.setattr("nanobot.webui.settings_services.save_config", counted_save)
    monkeypatch.setattr(
        "nanobot.channels.manager.write_channel_bot_binding",
        lambda *args, **kwargs: pytest.fail("rebind callback must not write config"),
    )
    for values, extra in (
        ({}, {"bot_id": writer.id}),
        ({"name": "Renamed second", "appSecret": ""}, {}),
    ):
        result = await services.http.dispatch_webui_mutation(
            SimpleNamespace(),
            "settings.channel.configure",
            {"name": "feishu", "instance_id": "secondary", "values": values, **extra},
        )
        assert result.status_code == 200
        persisted = load_config(fixture.config_path).channels.feishu
        assert persisted["bot_id"] == writer.id
        assert fixture.runtime.channel_binding("feishu.secondary") == writer.id
        assert fixture.runtime.resolve_for_turn(
            {}, channel="feishu.secondary", session_key="feishu.secondary:fake-chat",
        ).bot_id == writer.id
        assert services.bots.channel_bot_id("feishu", "secondary") == writer.id
        assert persisted["instances"][0] == original_instances[0]
        expected_second = dict(original_instances[1])
        if values:
            expected_second["name"] = "Renamed second"
        assert persisted["instances"][1] == expected_second
    assert writes == [fixture.config_path, fixture.config_path]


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
