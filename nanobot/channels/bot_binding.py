from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any, cast

from nanobot.agent.bot_runtime import BotRuntimeError
from nanobot.utils.atomic_file import atomic_write_text

_CHANNEL_RE = re.compile(r"^[a-z0-9_-]{1,64}$")
_BOT_ID_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{0,63}$")


class ChannelBotBindingError(ValueError):
    """Raised when a channel Bot binding cannot be read or written safely."""


def _normalise_channel(channel: str) -> str:
    value = channel.strip().lower()
    if not _CHANNEL_RE.fullmatch(value):
        raise ChannelBotBindingError(f"invalid channel name: {channel!r}")
    return value


def _read_raw_config(config_path: Path) -> dict[str, Any]:
    try:
        raw = json.loads(config_path.read_text(encoding="utf-8"))
    except FileNotFoundError as exc:
        raise ChannelBotBindingError(f"config file does not exist: {config_path}") from exc
    except (OSError, UnicodeError, json.JSONDecodeError) as exc:
        raise ChannelBotBindingError(f"could not read config file: {config_path}") from exc
    if not isinstance(raw, dict):
        raise ChannelBotBindingError("config root must be a JSON object")
    return cast(dict[str, Any], raw)


def read_channel_bot_binding(config_path: Path, channel: str) -> str | None:
    """Read the raw channel binding without resolving ``${VAR}`` placeholders."""
    channel = _normalise_channel(channel)
    raw = _read_raw_config(config_path)
    channels = raw.get("channels")
    if not isinstance(channels, dict):
        return None
    section = cast(dict[str, Any], channels).get(channel)
    if not isinstance(section, dict):
        return None
    value = cast(dict[str, Any], section).get("bot_id")
    if isinstance(value, str) and value.strip():
        return value.strip()
    return None


def write_channel_bot_binding(
    config_path: Path,
    channel: str,
    bot_id: str,
) -> None:
    """Update only ``channels.<channel>.bot_id`` in the raw JSON document."""
    channel = _normalise_channel(channel)
    bot_id = bot_id.strip()
    if not _BOT_ID_RE.fullmatch(bot_id):
        raise ChannelBotBindingError(f"invalid bot_id: {bot_id!r}")
    raw = _read_raw_config(config_path)
    channels = raw.setdefault("channels", {})
    if not isinstance(channels, dict):
        raise ChannelBotBindingError("config channels must be an object")
    section = cast(dict[str, Any], channels).setdefault(channel, {})
    if not isinstance(section, dict):
        raise ChannelBotBindingError(f"config channels.{channel} must be an object")
    cast(dict[str, Any], section)["bot_id"] = bot_id
    atomic_write_text(
        config_path,
        json.dumps(raw, ensure_ascii=False, indent=2) + "\n",
    )


def ensure_channel_bot_binding(
    config_path: Path,
    channel: str,
    runtime: Any,
    *,
    enabled: bool = True,
    **ensure_kwargs: Any,
) -> str | None:
    """Ensure one actually-enabled channel points at an active Bot.

    Missing or deleted bindings are repaired to the stable automatic Bot and
    written back to raw config.  The helper never serializes a resolved config
    model, so secrets and environment placeholders remain untouched.
    """
    base = _normalise_channel(channel)
    if not enabled:
        return None
    if getattr(runtime, "registry", None) is None:
        # Legacy runtime mode keeps the old shared-workspace behavior until
        # the Bot foundation is installed.
        return None
    current = read_channel_bot_binding(config_path, base)
    if current:
        try:
            profile = runtime.get_profile(current)
        except BotRuntimeError:
            profile = None
        if profile is not None:
            return current
    profile = runtime.ensure_channel(base, **ensure_kwargs)
    write_channel_bot_binding(config_path, base, profile.bot_id)
    return profile.bot_id


__all__ = [
    "ChannelBotBindingError",
    "ensure_channel_bot_binding",
    "read_channel_bot_binding",
    "write_channel_bot_binding",
]
