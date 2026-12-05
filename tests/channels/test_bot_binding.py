from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from nanobot.agent.bot_runtime import BotRuntimeError
from nanobot.channels.bot_binding import (
    ensure_channel_bot_binding,
    read_channel_bot_binding,
    write_channel_bot_binding,
)
from nanobot.channels.manager import ChannelManager


class _Runtime:
    def __init__(self) -> None:
        self.registry = object()
        self.bindings: dict[str, str] = {}
        self.ensure_calls: list[str] = []

    def get_profile(self, bot_id: str) -> Any:
        if bot_id in {"writer", "reviewer"}:
            return SimpleNamespace(bot_id=bot_id)
        raise BotRuntimeError(f"invalid Bot: {bot_id}")

    def ensure_channel(self, channel: str, **_kwargs: Any) -> Any:
        self.ensure_calls.append(channel)
        return SimpleNamespace(bot_id=f"channel_{channel}")

    def bind_channel(self, channel: str, bot_id: str) -> None:
        self.bindings[channel] = bot_id

    def unbind_channel(self, channel: str) -> None:
        self.bindings.pop(channel, None)

    def channel_binding(self, channel: str) -> str | None:
        return self.bindings.get(channel)


def _write_config(path: Path, *, bot_id: str | None = None) -> None:
    feishu: dict[str, Any] = {
        "enabled": True,
        "app_id": "cli_123",
        "app_secret": "${FEISHU_APP_SECRET}",
        "verification_token": "literal-token",
    }
    if bot_id is not None:
        feishu["bot_id"] = bot_id
    path.write_text(
        json.dumps(
            {
                "agents": {"api_key": "${NANOBOT_API_KEY}"},
                "channels": {"feishu": feishu},
            },
            ensure_ascii=False,
            indent=2,
        )
        + "\n",
        encoding="utf-8",
    )


def test_channel_binding_rewrites_only_bot_id_and_preserves_env_refs(tmp_path: Path) -> None:
    config = tmp_path / "config.json"
    _write_config(config)

    write_channel_bot_binding(config, "feishu", "writer")

    raw = json.loads(config.read_text(encoding="utf-8"))
    assert raw["agents"]["api_key"] == "${NANOBOT_API_KEY}"
    assert raw["channels"]["feishu"]["app_secret"] == "${FEISHU_APP_SECRET}"
    assert raw["channels"]["feishu"]["verification_token"] == "literal-token"
    assert read_channel_bot_binding(config, "feishu") == "writer"


def test_disabled_channel_does_not_create_or_repair_a_bot(tmp_path: Path) -> None:
    config = tmp_path / "config.json"
    _write_config(config)
    before = config.read_text(encoding="utf-8")
    runtime = _Runtime()

    result = ensure_channel_bot_binding(
        config,
        "feishu",
        runtime,
        enabled=False,
    )

    assert result is None
    assert config.read_text(encoding="utf-8") == before
    assert runtime.bindings == {}


def test_websocket_never_creates_a_channel_bot(tmp_path: Path) -> None:
    manager = object.__new__(ChannelManager)
    manager._config_path = tmp_path / "config.json"
    runtime = _Runtime()
    manager.bot_runtime = runtime

    assert manager._ensure_channel_bot("websocket") is None
    assert manager.refresh_channel_bot_binding("websocket") is None
    assert runtime.ensure_calls == []
    assert runtime.bindings == {}


def test_invalid_channel_bot_reference_self_heals_to_stable_channel_bot(
    tmp_path: Path,
) -> None:
    config = tmp_path / "config.json"
    _write_config(config, bot_id="deleted")
    runtime = _Runtime()

    result = ensure_channel_bot_binding(
        config,
        "feishu",
        runtime,
        enabled=True,
    )

    assert result == "channel_feishu"
    assert read_channel_bot_binding(config, "feishu") == "channel_feishu"
    assert json.loads(config.read_text(encoding="utf-8"))["channels"]["feishu"][
        "app_secret"
    ] == "${FEISHU_APP_SECRET}"


def test_live_rebind_updates_runtime_without_touching_channel_instance(
    tmp_path: Path,
) -> None:
    config = tmp_path / "config.json"
    _write_config(config, bot_id="writer")
    runtime = _Runtime()
    manager = object.__new__(ChannelManager)
    manager._config_path = config
    manager.bot_runtime = runtime
    sentinel = object()
    manager.channels = {"feishu.office": sentinel}

    manager.set_channel_bot_binding("feishu.office", "reviewer")

    assert runtime.bindings == {"feishu": "reviewer"}
    assert manager.channels["feishu.office"] is sentinel
    assert read_channel_bot_binding(config, "feishu") == "reviewer"


def test_channel_status_reports_bot_for_each_runtime_instance() -> None:
    runtime = _Runtime()
    runtime.bindings["feishu"] = "writer"
    manager = object.__new__(ChannelManager)
    manager.bot_runtime = runtime
    manager.channels = {
        "feishu.office": SimpleNamespace(is_running=True),
        "feishu.group": SimpleNamespace(is_running=False),
    }
    manager._channel_owners = {
        "feishu.office": "feishu",
        "feishu.group": "feishu",
    }
    manager._channel_runtime_specs = {
        "feishu.office": ("feishu", "office"),
        "feishu.group": ("feishu", "group"),
    }
    manager._channel_tasks = {}
    manager._channel_errors = {}

    status = manager.get_status()

    assert status["feishu.office"]["owner"] == "feishu"
    assert status["feishu.office"]["instance_id"] == "office"
    assert status["feishu.office"]["bot_id"] == "writer"
    assert status["feishu.group"]["instance_id"] == "group"
    assert status["feishu.group"]["bot_id"] == "writer"
