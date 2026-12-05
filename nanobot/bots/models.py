from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import datetime
from typing import Literal, Mapping, cast

from nanobot.bots.avatar import Avatar

BotKind = Literal["default", "custom", "channel"]
AccessMode = Literal["restricted", "full"]

_BOT_ID_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{0,63}$")
_CUSTOM_ID_RE = re.compile(r"^bot_[a-z0-9]{8}$")
_CHANNEL_NAME_RE = re.compile(r"^[a-z0-9_-]{1,55}$")
_RESERVED_BOT_IDS = {
    ".agents",
    ".nanobot",
    "skills",
    "cron",
    "triggers",
    "memory",
    "prompts",
}
_WINDOWS_DEVICE_NAMES = {
    "con",
    "prn",
    "aux",
    "nul",
    *(f"com{index}" for index in range(1, 10)),
    *(f"lpt{index}" for index in range(1, 10)),
}
_AVATAR_FILES = {"avatar.svg", "avatar.png", "avatar.jpg"}
_ACCESS_MODES = {"restricted", "full"}
_BOT_KINDS = {"default", "custom", "channel"}


def validate_bot_id(bot_id: object) -> str:
    """Validate an external Bot ID before it can become a directory name."""
    if not isinstance(bot_id, str) or not _BOT_ID_RE.fullmatch(bot_id):
        raise ValueError(
            "bot_id must match ^[a-z0-9][a-z0-9_-]{0,63}$"
        )
    if bot_id in _RESERVED_BOT_IDS or bot_id in _WINDOWS_DEVICE_NAMES:
        raise ValueError(f"bot_id is reserved: {bot_id}")
    return bot_id


def normalize_channel_name(channel_name: object) -> str:
    """Normalize one channel selector for the fixed channel Bot namespace."""
    if not isinstance(channel_name, str):
        raise ValueError("channel_name must be text")
    normalized = channel_name.strip().lower()
    if not _CHANNEL_NAME_RE.fullmatch(normalized):
        raise ValueError("channel_name must match [a-z0-9_-]{1,55}")
    validate_bot_id(f"channel_{normalized}")
    return normalized


def validate_display_name(name: object) -> str:
    """Return a normalized display name without using it as a path."""
    if not isinstance(name, str):
        raise ValueError("Bot name must be text")
    normalized = name.strip()
    if not 1 <= len(normalized) <= 64:
        raise ValueError("Bot name must contain 1 to 64 characters after trimming")
    if any(ord(character) < 32 for character in normalized):
        raise ValueError("Bot name must not contain control characters")
    return normalized


def validate_access_mode(value: object) -> AccessMode:
    if value not in _ACCESS_MODES:
        raise ValueError("access_mode must be 'restricted' or 'full'")
    return cast(AccessMode, value)


def validate_model_preset(value: object) -> str | None:
    if value is None:
        return None
    if not isinstance(value, str):
        raise ValueError("default_model_preset must be text or null")
    normalized = value.strip()
    if not normalized or len(normalized) > 128 or any(ord(character) < 32 for character in normalized):
        raise ValueError("default_model_preset must be a bounded non-empty string")
    return normalized


@dataclass(frozen=True, slots=True)
class BotMemorySettings:
    use_global: bool
    contribute_global: bool
    enable_local: bool

    def __post_init__(self) -> None:
        if any(
            type(value) is not bool
            for value in (self.use_global, self.contribute_global, self.enable_local)
        ):
            raise ValueError("Bot memory switches must be booleans")

    def to_dict(self) -> dict[str, bool]:
        return {
            "use_global": self.use_global,
            "contribute_global": self.contribute_global,
            "enable_local": self.enable_local,
        }


def default_memory_settings(kind: BotKind) -> BotMemorySettings:
    if kind == "default":
        return BotMemorySettings(
            use_global=True,
            contribute_global=True,
            enable_local=False,
        )
    return BotMemorySettings(
        use_global=True,
        contribute_global=False,
        enable_local=True,
    )


@dataclass(frozen=True, slots=True)
class BotProfile:
    id: str
    name: str
    kind: BotKind
    channel_origin: str | None
    avatar: Avatar
    default_model_preset: str | None
    access_mode: AccessMode
    memory: BotMemorySettings
    created_at: str
    updated_at: str
    deleted_at: str | None

    def __post_init__(self) -> None:
        validate_bot_id(self.id)
        if self.kind not in _BOT_KINDS:
            raise ValueError(f"unsupported Bot kind: {self.kind}")
        if self.kind == "default":
            if self.id != "default":
                raise ValueError("the default Bot must use id 'default'")
        elif self.id == "default":
            raise ValueError("only the default Bot may use id 'default'")
        elif self.kind == "custom" and not _CUSTOM_ID_RE.fullmatch(self.id):
            raise ValueError("custom Bot ids must match bot_<8 lowercase letters or digits>")
        elif self.kind == "channel":
            if not self.id.startswith("channel_"):
                raise ValueError("channel Bot ids must start with 'channel_'")
            if self.channel_origin is None:
                raise ValueError("channel Bots require channel_origin")
            channel_name = normalize_channel_name(self.channel_origin)
            if self.id != f"channel_{channel_name}":
                raise ValueError("channel Bot id must match channel_origin")

        if self.kind != "channel" and self.channel_origin is not None:
            raise ValueError("only channel Bots may define channel_origin")
        if validate_display_name(self.name) != self.name:
            raise ValueError("Bot name must not contain leading or trailing whitespace")
        if validate_access_mode(self.access_mode) != self.access_mode:
            raise ValueError("invalid access_mode")
        if validate_model_preset(self.default_model_preset) != self.default_model_preset:
            raise ValueError("default_model_preset is not normalized")

        if self.avatar.file not in _AVATAR_FILES:
            raise ValueError("avatar file must be avatar.svg, avatar.png, or avatar.jpg")
        if self.avatar.type not in {"svg", "image"}:
            raise ValueError("unsupported avatar type")
        if self.avatar.type == "svg" and self.avatar.file != "avatar.svg":
            raise ValueError("SVG avatars must use avatar.svg")
        if self.avatar.type == "image" and self.avatar.file not in {"avatar.png", "avatar.jpg"}:
            raise ValueError("image avatars must use avatar.png or avatar.jpg")
        if not self.avatar.version:
            raise ValueError("avatar version is required")
        _validate_timestamp(self.created_at, "created_at")
        _validate_timestamp(self.updated_at, "updated_at")
        if self.deleted_at is not None:
            _validate_timestamp(self.deleted_at, "deleted_at")

    def to_dict(self) -> dict[str, object]:
        return {
            "id": self.id,
            "name": self.name,
            "kind": self.kind,
            "channel_origin": self.channel_origin,
            "avatar": {
                "type": self.avatar.type,
                "file": self.avatar.file,
                "seed": self.avatar.seed,
                "version": self.avatar.version,
            },
            "default_model_preset": self.default_model_preset,
            "access_mode": self.access_mode,
            "memory": self.memory.to_dict(),
            "created_at": self.created_at,
            "updated_at": self.updated_at,
            "deleted_at": self.deleted_at,
        }


def bot_memory_settings_from_mapping(value: object) -> BotMemorySettings:
    if isinstance(value, BotMemorySettings):
        return value
    if not isinstance(value, Mapping):
        raise ValueError("memory must be an object")
    raw = cast(Mapping[str, object], value)
    expected = {"use_global", "contribute_global", "enable_local"}
    if set(raw) != expected:
        raise ValueError("memory must contain exactly use_global, contribute_global, enable_local")
    return BotMemorySettings(
        use_global=_require_bool(raw["use_global"], "use_global"),
        contribute_global=_require_bool(raw["contribute_global"], "contribute_global"),
        enable_local=_require_bool(raw["enable_local"], "enable_local"),
    )


def bot_profile_from_mapping(value: object) -> BotProfile:
    if not isinstance(value, Mapping):
        raise ValueError("Bot registry entry must be an object")
    raw = cast(Mapping[str, object], value)
    avatar_raw = raw.get("avatar")
    if not isinstance(avatar_raw, Mapping):
        raise ValueError("Bot avatar must be an object")
    avatar = cast(Mapping[str, object], avatar_raw)
    profile_id = _require_text(raw.get("id"), "id")
    kind = raw.get("kind")
    if kind not in _BOT_KINDS:
        raise ValueError("Bot kind must be default, custom, or channel")
    typed_kind = cast(BotKind, kind)
    channel_origin_raw = raw.get("channel_origin")
    channel_origin = (
        None
        if channel_origin_raw is None
        else normalize_channel_name(_require_text(channel_origin_raw, "channel_origin"))
    )
    avatar_type = avatar.get("type")
    if avatar_type not in {"svg", "image"}:
        raise ValueError("avatar type must be svg or image")
    seed_raw = avatar.get("seed")
    if seed_raw is not None and not isinstance(seed_raw, str):
        raise ValueError("avatar seed must be text or null")
    return BotProfile(
        id=profile_id,
        name=validate_display_name(_require_text(raw.get("name"), "name")),
        kind=typed_kind,
        channel_origin=channel_origin,
        avatar=Avatar(
            type=cast(Literal["svg", "image"], avatar_type),
            file=_require_text(avatar.get("file"), "avatar.file"),
            seed=seed_raw,
            version=_require_text(avatar.get("version"), "avatar.version"),
        ),
        default_model_preset=validate_model_preset(raw.get("default_model_preset")),
        access_mode=validate_access_mode(raw.get("access_mode")),
        memory=bot_memory_settings_from_mapping(raw.get("memory")),
        created_at=_require_text(raw.get("created_at"), "created_at"),
        updated_at=_require_text(raw.get("updated_at"), "updated_at"),
        deleted_at=(
            None
            if raw.get("deleted_at") is None
            else _require_text(raw.get("deleted_at"), "deleted_at")
        ),
    )


def _require_bool(value: object, field: str) -> bool:
    if type(value) is not bool:
        raise ValueError(f"{field} must be a boolean")
    return value


def _require_text(value: object, field: str) -> str:
    if not isinstance(value, str) or not value:
        raise ValueError(f"{field} must be non-empty text")
    return value


def _validate_timestamp(value: object, field: str) -> None:
    if not isinstance(value, str) or not value:
        raise ValueError(f"{field} must be an ISO-8601 timestamp")
    try:
        datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError as exc:
        raise ValueError(f"{field} must be an ISO-8601 timestamp") from exc
