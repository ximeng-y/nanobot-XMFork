"""启动迁移租约、更新交接和 CLI Bot 会话的离线回归。"""

import asyncio
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock
from uuid import uuid4

import pytest
from typer.testing import CliRunner

from nanobot.agent.bot_runtime import BotLockedError, migrate_bot_workspace
from nanobot.bots import BotRegistry
from nanobot.bots.migration import prepare_legacy_workspace_migration
from nanobot.cli import agent as cli_agent
from nanobot.cli import gateway_runtime
from nanobot.cli import webui as cli_webui
from nanobot.cli.commands import app
from nanobot.config.schema import Config
from nanobot.data_access import data_access, profile_data_access, profile_data_paths
from nanobot.gateway.runtime import GatewayInstance
from nanobot.installation_lock import InstallationBusyError
from nanobot.providers.base import GenerationSettings, LLMProvider, LLMResponse
from nanobot.providers.factory import ProviderSnapshot
from nanobot.session.manager import SessionManager
from nanobot.update_profiles import _profile_id


@pytest.fixture
def startup_scope(tmp_path, monkeypatch):
    private_home = tmp_path / "private-home"
    private_home.mkdir()
    monkeypatch.setenv("HOME", str(private_home))
    monkeypatch.setenv("USERPROFILE", str(private_home))
    home = private_home / ".nanobot"
    config_path = home / "config.json"
    monkeypatch.setattr("nanobot.config.home._home_path", home)
    monkeypatch.setattr("nanobot.config.loader._current_config_path", config_path)
    config = Config.model_validate({
        "agents": {"defaults": {
            "workspace": str(tmp_path / "workspace"),
            "dream": {"enabled": False},
        }},
        "gateway": {"heartbeat": {"enabled": False}},
    })
    config.bind_source_path(config_path)
    monkeypatch.setattr(cli_agent, "_load_runtime_config", lambda *_args: config)
    config.workspace_path.mkdir()
    (config.workspace_path / "SOUL.md").write_text("Legacy test persona.\n", encoding="utf-8")
    provider = MagicMock(spec=LLMProvider)
    provider.provider_name = "offline-test"
    provider.generation = GenerationSettings()
    provider.get_default_model.return_value = "offline-test"
    provider.estimate_prompt_tokens = MagicMock(return_value=(100, "test"))
    provider.chat_stream_with_retry = AsyncMock(return_value=LLMResponse(content="offline reply"))
    provider.aclose = AsyncMock()
    monkeypatch.setattr("nanobot.providers.factory.make_provider", lambda *_args: provider)
    monkeypatch.setattr(cli_agent, "consume_restart_notice_from_env", lambda: None)
    return config, dict(home=home, data_dir=home, config=config_path,
                        workspace=config.workspace_path), provider


def _invoke_classic(*options):
    return CliRunner().invoke(app, ["agent", "--classic", "-m", "hello", *options])


@pytest.mark.parametrize("entrypoint", ["gateway", "classic"])
@pytest.mark.parametrize("store", ["SOUL.md", ".agents", "default", "prompts"])
def test_startup_migrates_only_after_inventory_lease(startup_scope, monkeypatch, entrypoint, store):
    config, selectors, _provider = startup_scope
    workspace = config.workspace_path
    paths_before = profile_data_paths(**selectors)
    migrate = MagicMock(wraps=migrate_bot_workspace)
    monkeypatch.setattr("nanobot.agent.bot_runtime.migrate_bot_workspace", migrate)
    initialized = []

    def claimed(_config, **_kwargs):
        assert not (workspace / "SOUL.md").exists()
        assert (workspace / "default/AGENTS.md").is_file()
        assert profile_data_paths(**selectors) == paths_before
        with pytest.raises(InstallationBusyError):
            with data_access([workspace / store], updating=True):
                pytest.fail("初始化结束前释放了迁移租约")
        initialized.append(True)

    monkeypatch.setattr(gateway_runtime, "_run_claimed_gateway", claimed)
    with data_access([workspace / store], updating=True):
        if entrypoint == "gateway":
            with pytest.raises(InstallationBusyError):
                gateway_runtime._run_gateway(config)
        else:
            result = _invoke_classic()
            assert isinstance(result.exception, InstallationBusyError)
    assert (workspace / "SOUL.md").read_text(encoding="utf-8") == "Legacy test persona.\n"
    assert not (workspace / ".agents").exists()
    assert not (workspace / "default").exists()
    assert not initialized
    migrate.assert_not_called()

    if entrypoint == "gateway":
        gateway_runtime._run_gateway(config)
        assert initialized == [True]
    else:
        result = _invoke_classic()
        assert result.exit_code == 0, result.output
    migrate.assert_called_once()
    assert (workspace / ".agents/migration-backup/persona/SOUL.md").read_text(
        encoding="utf-8",
    ) == "Legacy test persona.\n"
    assert profile_data_paths(**selectors) == paths_before
    with data_access(paths_before, updating=True):
        pass


def test_gateway_reuses_migrated_registry_before_store_construction(startup_scope, monkeypatch):
    config, _selectors, _provider = startup_scope
    migrate = MagicMock(wraps=migrate_bot_workspace)
    monkeypatch.setattr("nanobot.agent.bot_runtime.migrate_bot_workspace", migrate)
    monkeypatch.setattr(gateway_runtime, "_prepare_webui_bundle_for_gateway",
                        lambda *_args, **_kwargs: None)
    monkeypatch.setattr(gateway_runtime, "warmup_token_encoding", lambda: None)
    monkeypatch.setattr(gateway_runtime, "_webui_endpoint_reachable", lambda *_args: False)
    sessions = MagicMock()
    channels = MagicMock()
    monkeypatch.setattr("nanobot.session.manager.SessionManager", sessions)
    monkeypatch.setattr("nanobot.channels.manager.ChannelManager", channels)

    def resolve(workspace, *, registry, **_kwargs):
        assert workspace == config.workspace_path
        assert registry.get("default") is not None
        migrate.assert_called_once()
        assert not (workspace / "SOUL.md").exists()
        raise RuntimeError("stop before store construction")

    monkeypatch.setattr("nanobot.agent.bot_runtime.make_bot_runtime_resolver", resolve)
    with pytest.raises(RuntimeError, match="stop before store construction"):
        gateway_runtime._run_gateway(config, health_server_enabled=False, webui_static_dist=False)
    sessions.assert_not_called()
    channels.assert_not_called()


@pytest.mark.parametrize("legacy_delivery", [False, True])
def test_gateway_handoff_keeps_pre_migration_grant_scope(startup_scope, monkeypatch, legacy_delivery):
    config, selectors, _provider = startup_scope
    paths = profile_data_paths(**selectors)
    if legacy_delivery:
        paths = tuple(path for path in paths if path != selectors["data_dir"] / "delivery")
    job_id = str(uuid4())
    instance = GatewayInstance.resolve(config_path=selectors["config"])
    participant = _profile_id(str(instance.paths.state_path.resolve()))
    with data_access(paths, updating=True, job_id=job_id) as owner:
        owner.reserve()

    with data_access(paths, job_id=job_id) as handoff:
        grant = handoff.grant_profile_startup(participant, **selectors)
        validated = []

        def validate_profile(profile):
            assert profile.id == participant
            assert (config.workspace_path / "SOUL.md").exists()
            validated.append("profile")

        startup = SimpleNamespace(
            grant=grant,
            validate_installation=lambda: validated.append("installation"),
            validate_profile=validate_profile,
        )

        def claimed(_config, **_kwargs):
            assert validated == ["installation", "profile"]
            assert not (config.workspace_path / "SOUL.md").exists()
            # 迁移不改变启动者已经获准的 inventory。
            current = profile_data_paths(**selectors)
            if legacy_delivery:
                current = tuple(path for path in current if path != selectors["data_dir"] / "delivery")
            assert current == paths

        monkeypatch.setattr(gateway_runtime, "_run_claimed_gateway", claimed)
        gateway_runtime._run_gateway(config, gateway_instance=instance, update_startup=startup)
        with profile_data_access(**selectors, grant=grant):
            assert BotRegistry(config.workspace_path).get("default") is not None
        handoff.release_reservation()


def test_xm5_handoff_stages_prompts_then_finalizes_after_activation(startup_scope, monkeypatch):
    config, selectors, _provider = startup_scope
    workspace = config.workspace_path
    home = selectors["home"]
    data_dir = selectors["data_dir"]
    (workspace / "USER.md").write_text("Legacy user.\n", encoding="utf-8")
    (workspace / "memory").mkdir()
    (workspace / "memory/MEMORY.md").write_text("Legacy memory.\n", encoding="utf-8")
    (workspace / "prompts").mkdir()
    (workspace / "prompts/README.md").write_text("Legacy prompt.\n", encoding="utf-8")
    (workspace / "notes.txt").write_text("Legacy note.\n", encoding="utf-8")
    legacy_paths = (
        selectors["config"],
        home / "history/cli_history",
        home / "sessions",
        *(data_dir / name for name in (
            "sessions", "webui", "media", "auth", "pairing.json", "cron", "delivery",
            "llm_usage.sqlite3", "llm_usage.sqlite3-wal", "llm_usage.sqlite3-shm",
            "whatsapp-auth", "weixin", "matrix-store", "linear", "mochat", "cli-apps/installed.json",
        )),
        *(workspace / name for name in (
            ".nanobot", "memory", "skills", "sessions", "cron", "triggers",
            "AGENTS.md", "TOOLS.md", "SOUL.md", "USER.md", "HEARTBEAT.md",
        )),
    )
    job_id = str(uuid4())
    instance = GatewayInstance.resolve(config_path=selectors["config"])
    participant = _profile_id(str(instance.paths.state_path.resolve()))
    migrate = MagicMock(wraps=migrate_bot_workspace)
    monkeypatch.setattr("nanobot.agent.bot_runtime.migrate_bot_workspace", migrate)
    with data_access(legacy_paths, updating=True, job_id=job_id) as owner:
        owner.reserve()
    with data_access(legacy_paths, job_id=job_id) as handoff:
        grant = handoff.grant_profile_startup(
            participant,
            **selectors,
            previous_version="0.4.2+xm.5",
        )
        previous = SimpleNamespace(
            home=str(home),
            data_dir=str(data_dir),
            config=str(selectors["config"]),
            workspace=str(workspace),
            version="0.4.2+xm.5",
        )
        validated = []
        startup = SimpleNamespace(
            grant=grant,
            previous=previous,
            validate_installation=lambda: validated.append("installation"),
            validate_profile=lambda profile: (
                validated.append("profile")
                if (workspace / "SOUL.md").exists()
                else pytest.fail("preactivation profile lost its legacy workspace")
            ),
        )

        def claimed(_config, **kwargs):
            assert validated == ["installation", "profile"]
            assert (workspace / "SOUL.md").read_text(encoding="utf-8") == "Legacy test persona.\n"
            assert (workspace / "prompts/README.md").read_text(encoding="utf-8") == "Legacy prompt.\n"
            assert (workspace / "memory/MEMORY.md").read_text(encoding="utf-8") == "Legacy memory.\n"
            assert not (workspace / ".agents/state.json").exists()
            assert (workspace / "default/prompts/README.md").read_text(encoding="utf-8") == "Legacy prompt.\n"
            finalize = kwargs["finalize_workspace_migration"]
            assert finalize is not None
            finalize()
            assert not (workspace / "prompts").exists()
            assert not (workspace / "memory").exists()
            assert not (workspace / "notes.txt").exists()
            assert (workspace / "default/notes.txt").read_text(encoding="utf-8") == "Legacy note.\n"
            assert json.loads(
                (workspace / ".agents/state.json").read_text(encoding="utf-8")
            )["layout_version"] == 2

        monkeypatch.setattr(gateway_runtime, "_run_claimed_gateway", claimed)
        gateway_runtime._run_gateway(config, gateway_instance=instance, update_startup=startup)
        migrate.assert_not_called()
        handoff.release_reservation()


def test_disabled_dream_cursor_waits_for_legacy_handoff_finalize(
    startup_scope, monkeypatch, tmp_path,
):
    config, selectors, provider = startup_scope
    workspace = config.workspace_path
    legacy_memory = workspace / "memory"
    legacy_memory.mkdir()
    (legacy_memory / "history.jsonl").write_text(
        '{"cursor": 1, "content": "processed"}\n'
        '{"cursor": 2, "content": "pending"}\n',
        encoding="utf-8",
    )
    old_cursor = legacy_memory / ".dream_cursor"
    old_cursor.write_text("1", encoding="utf-8")
    (legacy_memory / "MEMORY.md").write_text("Legacy memory.\n", encoding="utf-8")

    instance = GatewayInstance.resolve(config_path=selectors["config"])
    registry, finalize = prepare_legacy_workspace_migration(
        workspace,
        job_id=str(uuid4()),
        participant=_profile_id(str(instance.paths.state_path.resolve())),
        default_access_mode="full",
    )
    staged_cursor = workspace / ".agents/memory/.dream_cursor"
    assert old_cursor.read_text(encoding="utf-8") == "1"
    assert staged_cursor.read_text(encoding="utf-8") == "1"

    activation_waited = []
    finalize_attempted = tmp_path / "finalize-attempted"

    async def wait_for_activation(_identity):
        activation_waited.append(True)

    def check_and_finalize():
        try:
            assert activation_waited == [True]
            assert old_cursor.read_text(encoding="utf-8") == "1"
            assert staged_cursor.read_text(encoding="utf-8") == "1"
            finalize()
        finally:
            finalize_attempted.write_text("done", encoding="utf-8")

    async def stop_after_activation(shutdown_event):
        deadline = asyncio.get_running_loop().time() + 10
        while asyncio.get_running_loop().time() < deadline:
            state = workspace / ".agents/state.json"
            if finalize_attempted.exists():
                if state.exists() and json.loads(
                    state.read_text(encoding="utf-8")
                ).get("layout_version") == 2:
                    if staged_cursor.read_text(encoding="utf-8") == "2":
                        shutdown_event.set()
                        return
                elif not state.exists():
                    shutdown_event.set()
                    return
            await asyncio.sleep(0.01)
        shutdown_event.set()

    async def start_without_channels(_self):
        pass

    runtime = gateway_runtime.GatewayRuntime(paths=instance.paths)
    monkeypatch.setattr(runtime, "wait_for_shutdown_request", stop_after_activation)
    monkeypatch.setattr(
        "nanobot.channels.manager.ChannelManager.start_all",
        start_without_channels,
    )
    monkeypatch.setattr(gateway_runtime, "_webui_channel_enabled", lambda _config: False)
    monkeypatch.setattr(
        gateway_runtime,
        "_prepare_webui_bundle_for_gateway",
        lambda *_args, **_kwargs: None,
    )
    monkeypatch.setattr(gateway_runtime, "warmup_token_encoding", lambda: None)
    monkeypatch.setattr(
        "nanobot.providers.factory.build_provider_snapshot",
        lambda _config, **_kwargs: ProviderSnapshot(
            provider=provider,
            model="offline-test",
            context_window_tokens=config.agents.defaults.context_window_tokens,
            signature=("offline-test",),
            generation=provider.generation,
        ),
    )

    gateway_runtime._run_claimed_gateway(
        config,
        port=config.gateway.port,
        bot_registry=registry,
        gateway_instance=instance,
        gateway_runtime=runtime,
        health_identity=object(),
        open_browser_url=None,
        open_browser_ready_url=None,
        webui_static_dist=False,
        webui_bundle_mode="warn",
        webui_runtime_surface="browser",
        webui_runtime_capabilities=None,
        health_server_enabled=False,
        unconfigured_provider_error=None,
        webui_dev_server=None,
        update_startup=SimpleNamespace(wait_for_activation=wait_for_activation),
        finalize_workspace_migration=check_and_finalize,
    )

    assert activation_waited == [True]
    assert json.loads(
        (workspace / ".agents/state.json").read_text(encoding="utf-8")
    )["layout_version"] == 2
    assert staged_cursor.read_text(encoding="utf-8") == "2"


def test_gateway_rejects_incomplete_handoff_before_migration(startup_scope, monkeypatch):
    config, selectors, _provider = startup_scope
    paths = profile_data_paths(**selectors)
    incomplete = tuple(path for path in paths if path != config.workspace_path / "default")
    job_id = str(uuid4())
    instance = GatewayInstance.resolve(config_path=selectors["config"])
    participant = _profile_id(str(instance.paths.state_path.resolve()))
    with data_access(paths, updating=True, job_id=job_id) as owner:
        owner.reserve()
    with data_access(paths, job_id=job_id) as handoff:
        grant = handoff.grant_startup(participant, incomplete)
        startup = SimpleNamespace(
            grant=grant,
            validate_installation=lambda: None,
            validate_profile=lambda _profile: pytest.fail("不完整 grant 获准了"),
        )
        monkeypatch.setattr(gateway_runtime, "_run_claimed_gateway",
                            lambda *_args, **_kwargs: pytest.fail("不完整 grant 启动了"))
        with pytest.raises(InstallationBusyError):
            gateway_runtime._run_gateway(config, gateway_instance=instance, update_startup=startup)
        assert (config.workspace_path / "SOUL.md").read_text(
            encoding="utf-8",
        ) == "Legacy test persona.\n"
        assert not (config.workspace_path / "default").exists()
        handoff.release_reservation()


@pytest.mark.parametrize("ready", [False, True])
def test_webui_leaves_migration_to_the_gateway(startup_scope, monkeypatch, ready):
    from nanobot import gateway

    config, selectors, _provider = startup_scope
    config_path = selectors["config"]
    config_path.parent.mkdir()
    config_path.write_text("{}", encoding="utf-8")
    monkeypatch.setattr(cli_webui, "_load_webui_setup_config", lambda *_args: config)
    monkeypatch.setattr(cli_webui, "_provider_setup_error", lambda *_args: None)
    monkeypatch.setattr(cli_webui, "_ensure_local_webui_channel", lambda *_a, **_kw: False)
    monkeypatch.setattr(cli_webui, "_prepare_webui_bundle_for_gateway", lambda *_a, **_kw: None)
    monkeypatch.setattr(cli_webui, "_gateway_health_ready", lambda *_args: ready)
    monkeypatch.setattr(cli_webui, "_tcp_endpoint_reachable", lambda *_args: False)
    monkeypatch.setattr(cli_webui, "_webui_endpoint_reachable", lambda *_args: ready)
    monkeypatch.setattr(cli_webui, "_print_webui_ready", MagicMock())
    migrate = MagicMock(wraps=migrate_bot_workspace)
    monkeypatch.setattr("nanobot.agent.bot_runtime.migrate_bot_workspace", migrate)
    client = MagicMock()
    monkeypatch.setattr(gateway, "GatewayClientLease", lambda *_a, **_kw: client)
    monkeypatch.setattr(gateway, "GatewayRuntime", lambda **kw: SimpleNamespace(
        paths=kw["paths"], status=lambda: SimpleNamespace(running=False),
    ))
    started = MagicMock(side_effect=lambda _options: gateway_runtime._run_gateway(config))
    client.ensure_on_demand_gateway = started
    monkeypatch.setattr(gateway_runtime, "_run_claimed_gateway",
                        lambda *_a, **_kw: pytest.fail("维护期间不应进入运行时"))

    with data_access([config.workspace_path / "SOUL.md"], updating=True):
        result = CliRunner().invoke(app, ["webui", "--config", str(config_path), "--yes", "--no-open"])
    if ready:
        assert result.exit_code == 0, repr(result.exception)
        started.assert_not_called()
    else:
        assert isinstance(result.exception, InstallationBusyError)
        started.assert_called_once()
    migrate.assert_not_called()
    assert (config.workspace_path / "SOUL.md").read_text(encoding="utf-8") == "Legacy test persona.\n"
    assert not (config.workspace_path / ".agents").exists()
    assert not (config.workspace_path / "default").exists()


def test_new_inventory_leases_and_moves_ordinary_root_file(startup_scope, monkeypatch):
    config, selectors, _provider = startup_scope
    workspace = config.workspace_path
    source = workspace / "notes.txt"
    source.write_bytes(b"original user bytes\r\n")
    paths = profile_data_paths(**selectors)
    assert source in paths
    with data_access([source], updating=True):
        with pytest.raises(InstallationBusyError):
            gateway_runtime._run_gateway(config)
    assert source.read_bytes() == b"original user bytes\r\n"
    assert not (workspace / ".agents").exists()

    job_id = str(uuid4())
    instance = GatewayInstance.resolve(config_path=selectors["config"])
    participant = _profile_id(str(instance.paths.state_path.resolve()))
    with data_access(paths, updating=True, job_id=job_id) as owner:
        owner.reserve()
    with data_access(paths, job_id=job_id) as handoff:
        grant = handoff.grant_profile_startup(participant, **selectors)
        startup = SimpleNamespace(
            grant=grant, validate_installation=lambda: None, validate_profile=lambda _profile: None,
        )
        claimed = MagicMock()
        monkeypatch.setattr(gateway_runtime, "_run_claimed_gateway", claimed)
        gateway_runtime._run_gateway(config, gateway_instance=instance, update_startup=startup)
        claimed.assert_called_once()
        assert not source.exists()
        assert (workspace / "default" / source.name).read_bytes() == b"original user bytes\r\n"
        assert source not in profile_data_paths(**selectors)
        handoff.release_reservation()
    source.write_bytes(b"new v2 root file")
    current = profile_data_paths(**selectors)
    assert source not in current
    assert workspace / "default" in current


def test_cli_implicit_sessions_do_not_collide_with_existing_default(startup_scope):
    config, selectors, provider = startup_scope
    first = _invoke_classic()
    assert first.exit_code == 0, first.output
    custom = BotRegistry(config.workspace_path).create("Other Bot")

    for selector in (custom.id, custom.name):
        result = _invoke_classic("--bot", selector)
        assert result.exit_code == 0, result.output
    default = _invoke_classic("--bot", "default")
    assert default.exit_code == 0, default.output
    assert provider.chat_stream_with_retry.await_count == 4
    sessions = SessionManager(config.workspace_path, sessions_root=selectors["data_dir"] / "sessions")
    default_session = sessions.get_or_create("cli:direct")
    other_session = sessions.get_or_create(f"cli:{custom.id}")
    assert default_session.metadata["bot_id"] == "default"
    assert other_session.metadata["bot_id"] == custom.id
    assert len(default_session.messages) == 4
    assert len(other_session.messages) == 4


@pytest.mark.parametrize("session", ["cli:chosen", "cli:direct", "chosen", ""])
def test_cli_explicit_session_retains_name_and_bot_lock(startup_scope, session):
    config, selectors, provider = startup_scope
    first = _invoke_classic("--session", session)
    assert first.exit_code == 0, first.output
    custom = BotRegistry(config.workspace_path).create("Other Bot")
    blocked = _invoke_classic("--session", session, "--bot", custom.id)
    assert isinstance(blocked.exception, BotLockedError)
    assert "session is locked to Bot 'default'" in str(blocked.exception)
    assert provider.chat_stream_with_retry.await_count == 1
    other = _invoke_classic("--session", "cli:other-chosen", "--bot", custom.id)
    assert other.exit_code == 0, other.output
    sessions = SessionManager(config.workspace_path, sessions_root=selectors["data_dir"] / "sessions")
    key = session or "cli:direct"
    assert sessions.get_or_create(key).metadata["bot_id"] == "default"
    assert sessions.get_or_create("cli:other-chosen").metadata["bot_id"] == custom.id


def test_native_tui_bootstrap_does_not_migrate_without_gateway_lease(startup_scope, monkeypatch):
    config, _selectors, _provider = startup_scope
    monkeypatch.setattr("sys.stdin.isatty", lambda: True)
    monkeypatch.setattr("sys.stdout.isatty", lambda: True)
    launch = MagicMock(return_value=0)
    monkeypatch.setattr("nanobot.cli.tui_launcher.launch_tui", launch)
    cli_agent.agent(message=None, session_id=None, bot=None, workspace=None, config=None,
                    markdown=True, logs=False, classic=False, theme="auto")
    launch.assert_called_once()
    assert (config.workspace_path / "SOUL.md").read_text(encoding="utf-8") == "Legacy test persona.\n"
    assert not (config.workspace_path / ".agents").exists()
