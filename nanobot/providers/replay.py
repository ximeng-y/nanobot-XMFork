"""消息级原生重放载荷。

这里只定义数据约定和判断，不处理 HTTP、存储或路由逻辑；因此可以被
`providers.base`、`utils.helpers` 和适配器共同引用而不产生导入环。
"""

from __future__ import annotations

from copy import deepcopy
from dataclasses import dataclass, field
from typing import Any, Mapping, cast

GEMINI_GENERATE_CONTENT = "gemini_generate_content"


@dataclass(frozen=True)
class ProviderReplay:
    """One provider-native assistant response kept for exact replay.

    ``content`` is the upstream native content object (role plus ordered
    parts). It intentionally keeps unknown fields: signatures and part
    ordering are opaque and must round-trip unchanged.
    """

    protocol: str
    provider: str
    model: str
    content: dict[str, Any] = field(repr=False)

    def matches(self, *, protocol: str, provider: str, model: str) -> bool:
        """Whether this envelope belongs to the same protocol, connection and model."""
        return (
            self.protocol == protocol
            and self.provider == provider
            and self.model == model
        )

    def to_record(self) -> dict[str, Any]:
        """Serialize for the canonical assistant message and session storage."""
        return {
            "protocol": self.protocol,
            "provider": self.provider,
            "model": self.model,
            "content": deepcopy(self.content),
        }

    @classmethod
    def from_record(cls, value: object) -> ProviderReplay | None:
        """Read a stored envelope without trusting its shape."""
        if not isinstance(value, Mapping):
            return None
        data = cast(Mapping[str, Any], value)
        protocol = data.get("protocol")
        provider = data.get("provider")
        model = data.get("model")
        content = data.get("content")
        if (
            not isinstance(protocol, str) or not protocol
            or not isinstance(provider, str) or not provider
            or not isinstance(model, str) or not model
            or not isinstance(content, Mapping)
        ):
            return None
        return cls(
            protocol=protocol,
            provider=provider,
            model=model,
            content=deepcopy(dict(cast(Mapping[str, Any], content))),
        )


def _native_parts(content: Mapping[str, Any]) -> list[dict[str, Any]] | None:
    parts = content.get("parts")
    if not isinstance(parts, list):
        return None
    typed = [
        cast(dict[str, Any], part)
        for part in cast(list[object], parts)
        if isinstance(part, dict)
    ]
    return typed or None


def content_parts(content: Mapping[str, Any]) -> list[dict[str, Any]]:
    """Return a raw native content object's ordered parts."""
    return _native_parts(content) or []


def _part_is_empty(part: Mapping[str, Any]) -> bool:
    """A signature-only or blank text block carries no answer of its own."""
    if isinstance(part.get("functionCall"), Mapping):
        return False
    if isinstance(part.get("inlineData"), Mapping):
        return False
    text = part.get("text")
    return not isinstance(text, str) or not text.strip()


def replay_has_payload(value: object) -> bool:
    """Whether a stored replay envelope carries a non-empty native answer.

    Only the protocol this project produced is accepted: an arbitrary truthy
    mapping must not make an otherwise empty final reply look successful.
    Signature-only trailing blocks stay stored but do not qualify.
    """
    replay = ProviderReplay.from_record(value)
    if replay is None or replay.protocol != GEMINI_GENERATE_CONTENT:
        return False
    parts = _native_parts(replay.content)
    return parts is not None and any(not _part_is_empty(part) for part in parts)


def message_has_replay(message: Mapping[str, Any]) -> bool:
    """Whether a canonical message carries a usable native replay payload."""
    return replay_has_payload(message.get("provider_replay"))
