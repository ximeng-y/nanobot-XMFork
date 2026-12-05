from __future__ import annotations

HEARTBEAT_SESSION_KEY = "heartbeat"


def is_dream_session(key: str) -> bool:
    """Identify the per-run session namespace owned by Dream."""
    return key.startswith("dream:")


def is_internal_session(key: str) -> bool:
    """Identify maintenance sessions whose context is not a user conversation."""
    return key == HEARTBEAT_SESSION_KEY or is_dream_session(key)


def channel_base_name(channel: str | None) -> str | None:
    """Return the configured channel name from a runtime or session selector.

    Channel instances use ``<channel>.<instance>`` runtime names, while session
    keys append their own colon-delimited identity after the channel name.
    """
    if not channel:
        return None
    name = channel.strip()
    if not name:
        return None
    return name.split(":", 1)[0].split(".", 1)[0]
