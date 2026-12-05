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
    finalize_legacy_workspace_migration,
    migrate_workspace,
    prepare_legacy_workspace_migration,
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
    "finalize_legacy_workspace_migration",
    "migrate_workspace",
    "prepare_avatar",
    "prepare_legacy_workspace_migration",
]
