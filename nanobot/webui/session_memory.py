"""WebUI projections and admission rules for per-session memory controls."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from nanobot.session.memory_settings import (
    SESSION_MEMORY_METADATA_KEY,
    SessionMemorySettings,
    parse_preference_updates,
    read_session_memory_settings,
)
from nanobot.session.memory_settings import (
    has_user_chat_activity as has_user_chat_activity,
)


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
