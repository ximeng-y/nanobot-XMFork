"""Bot profiles, workspace registry, and legacy workspace migration."""

from nanobot.bots.avatar import (
    Avatar,
    PreparedAvatar,
    avatar_placeholder,
    prepare_avatar,
)
from nanobot.bots.migration import (
    BotMigrationConflictError,
    BotMigrationError,
    migrate_workspace,
)
from nanobot.bots.models import (
    AccessMode,
    BotKind,
    BotMemorySettings,
    BotProfile,
)
from nanobot.bots.registry import (
    BotConflictError,
    BotNotFoundError,
    BotProtectedError,
    BotRegistry,
    BotRegistryError,
    default_persona,
)

__all__ = [
    "AccessMode",
    "Avatar",
    "BotConflictError",
    "BotKind",
    "BotMemorySettings",
    "BotMigrationConflictError",
    "BotMigrationError",
    "BotNotFoundError",
    "BotProfile",
    "BotProtectedError",
    "BotRegistry",
    "BotRegistryError",
    "PreparedAvatar",
    "avatar_placeholder",
    "default_persona",
    "migrate_workspace",
    "prepare_avatar",
]
