"""WebUI projections and admission rules for per-session memory controls."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any

from nanobot.command.application import builtin_command_starts_agent_turn
from nanobot.session.memory_settings import (
    SESSION_MEMORY_METADATA_KEY,
    SessionMemorySettings,
    parse_preference_updates,
    parse_session_memory_settings,
)
from nanobot.session.message_content import message_text


def _legacy_settings(
    metadata: Mapping[str, object] | None,
    *,
    has_user_activity: bool,
) -> SessionMemorySettings:
    """Conservatively classify sessions created before explicit controls."""
    has_summary = bool(metadata and metadata.get("_last_summary"))
    return SessionMemorySettings(
        started=has_summary or has_user_activity,
        contributed=has_summary,
    )


def read_session_memory_settings(
    metadata: Mapping[str, object] | None,
    *,
    has_user_activity: bool = False,
) -> SessionMemorySettings:
    """Read explicit controls, or infer only the legacy locked facts."""
    if metadata is None or SESSION_MEMORY_METADATA_KEY not in metadata:
        return _legacy_settings(metadata, has_user_activity=has_user_activity)
    return parse_session_memory_settings(metadata)


def project_session_memory(
    metadata: Mapping[str, object] | None,
    *,
    has_user_activity: bool = False,
) -> dict[str, bool]:
    """Return the four-field WebUI wire value."""
    try:
        settings = read_session_memory_settings(
            metadata,
            has_user_activity=has_user_activity,
        )
    except ValueError:
        # Invalid legacy metadata must not make session browsing unavailable.
        settings = SessionMemorySettings(started=True, contributed=True)
    return settings.metadata_value()


def has_user_chat_activity(messages: Sequence[Mapping[str, object]]) -> bool:
    """Return whether stored user history contains a real chat message."""
    for message in messages:
        if message.get("role") != "user":
            continue
        content = message.get("content")
        text = message_text(content).strip()
        if text and builtin_command_starts_agent_turn(text):
            return True
        if message.get("media_paths") or message.get("media"):
            return True
        if isinstance(content, list) and any(
            isinstance(block, Mapping) and block.get("type") != "text"
            for block in content
        ):
            return True
    return False


def admit_session_memory(
    metadata: dict[str, Any],
    updates: Mapping[str, object] | None,
    *,
    has_user_activity: bool,
    counts_as_chat: bool,
) -> SessionMemorySettings:
    """Apply first-message controls and server-owned started state."""
    settings = read_session_memory_settings(
        metadata,
        has_user_activity=has_user_activity,
    )
    if not settings.started and updates is not None:
        settings = settings.with_preferences(updates)
    if counts_as_chat:
        settings = settings.mark_started()
    metadata[SESSION_MEMORY_METADATA_KEY] = settings.metadata_value()
    return settings


def update_session_memory(
    metadata: dict[str, Any],
    updates: Mapping[str, object],
    *,
    has_user_activity: bool,
) -> SessionMemorySettings:
    """Apply an authenticated preference mutation or raise on a locked value."""
    validated = parse_preference_updates(updates)
    settings = read_session_memory_settings(
        metadata,
        has_user_activity=has_user_activity,
    )
    settings = settings.with_preferences(validated)
    metadata[SESSION_MEMORY_METADATA_KEY] = settings.metadata_value()
    return settings
