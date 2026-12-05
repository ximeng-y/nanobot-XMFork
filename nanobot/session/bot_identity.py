from __future__ import annotations

from collections.abc import Mapping
from typing import Any, cast

BOT_ID_METADATA_KEY = "bot_id"
BOT_NAME_SNAPSHOT_METADATA_KEY = "bot_name_snapshot"
BOT_LOCKED_METADATA_KEY = "_nanobot_bot_locked"
BOT_LAST_CHANNEL_METADATA_KEY = "_nanobot_bot_channel"
BOT_ID_TRUSTED_METADATA_KEY = "_nanobot_bot_id_trusted"


def bot_id_from_metadata(metadata: object) -> str | None:
    """Return a bot id from persisted or inbound metadata, if present."""
    if not isinstance(metadata, Mapping):
        return None
    value = cast(Mapping[object, object], metadata).get(BOT_ID_METADATA_KEY)
    if not isinstance(value, str) or not value.strip():
        return None
    return value.strip()


def bot_name_from_metadata(metadata: object) -> str | None:
    if not isinstance(metadata, Mapping):
        return None
    value = cast(Mapping[object, object], metadata).get(BOT_NAME_SNAPSHOT_METADATA_KEY)
    if not isinstance(value, str) or not value.strip():
        return None
    return value.strip()


def trusted_bot_id_from_metadata(metadata: object) -> str | None:
    """Return an inbound Bot id only when the server marked it as trusted."""
    if not isinstance(metadata, Mapping):
        return None
    typed_metadata = cast(Mapping[object, object], metadata)
    if typed_metadata.get(BOT_ID_TRUSTED_METADATA_KEY) is not True:
        return None
    return bot_id_from_metadata(typed_metadata)


def mark_trusted_bot_id(metadata: dict[str, Any], bot_id: str) -> None:
    """Attach a server-resolved Bot selection to one inbound message."""
    value = bot_id.strip()
    if not value:
        raise ValueError("bot_id must not be empty")
    metadata[BOT_ID_METADATA_KEY] = value
    metadata[BOT_ID_TRUSTED_METADATA_KEY] = True


def bot_identity_is_locked(metadata: object, messages: object = None) -> bool:
    """Return whether this session must keep its current bot identity.

    A persisted header without a user message is still a draft.  The first
    user message is the lock boundary; external channel sessions deliberately
    stay unlocked because their binding remains authoritative.
    """
    if isinstance(metadata, Mapping) and cast(Mapping[object, object], metadata).get(
        BOT_LOCKED_METADATA_KEY
    ) is True:
        return True
    if isinstance(messages, (list, tuple)):
        return any(
            isinstance(message, Mapping)
            and cast(Mapping[object, object], message).get("role") == "user"
            for message in cast(list[object] | tuple[object, ...], messages)
        )
    return False


def bot_identity_matches(
    metadata: object,
    bot_id: str | None,
) -> bool:
    current = bot_id_from_metadata(metadata)
    return current is not None and current == bot_id


def apply_bot_identity(
    metadata: dict[str, Any],
    *,
    bot_id: str,
    bot_name: str,
    workspace_scope: Mapping[str, Any],
    locked: bool,
    channel: str | None = None,
) -> None:
    """Write one immutable identity snapshot into session metadata."""
    metadata[BOT_ID_METADATA_KEY] = bot_id
    metadata[BOT_NAME_SNAPSHOT_METADATA_KEY] = bot_name
    metadata["workspace_scope"] = dict(workspace_scope)
    if locked:
        metadata[BOT_LOCKED_METADATA_KEY] = True
    else:
        metadata.pop(BOT_LOCKED_METADATA_KEY, None)
    if channel:
        metadata[BOT_LAST_CHANNEL_METADATA_KEY] = channel


def preserve_bot_identity_on_reset(metadata: Mapping[str, Any]) -> dict[str, Any]:
    """Return the identity fields that survive ``/new`` transcript reset."""
    return {
        key: metadata[key]
        for key in (
            BOT_ID_METADATA_KEY,
            BOT_NAME_SNAPSHOT_METADATA_KEY,
            "workspace_scope",
            BOT_LOCKED_METADATA_KEY,
        )
        if key in metadata
    }
