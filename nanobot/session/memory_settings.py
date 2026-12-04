"""Typed session-level memory controls stored in session metadata."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, replace
from typing import cast

SESSION_MEMORY_METADATA_KEY = "session_memory"

_SETTING_KEYS = (
    "use_memory",
    "generate_memory",
    "started",
    "contributed",
)
_PREFERENCE_KEYS = frozenset({"use_memory", "generate_memory"})


def _strict_bool(value: object, *, field: str) -> bool:
    if not isinstance(value, bool):
        raise ValueError(f"{field} must be a boolean")
    return value


@dataclass(frozen=True, slots=True)
class SessionMemorySettings:
    """Durable preferences and server-owned lifecycle facts for one session."""

    use_memory: bool = True
    generate_memory: bool = True
    started: bool = False
    contributed: bool = False

    @property
    def use_memory_locked(self) -> bool:
        return self.started

    @property
    def generate_memory_locked(self) -> bool:
        return self.contributed

    def public_state(self) -> dict[str, bool]:
        """Return the four booleans exposed to WebUI clients."""
        return {
            "use_memory": self.use_memory,
            "generate_memory": self.generate_memory,
            "use_memory_locked": self.use_memory_locked,
            "generate_memory_locked": self.generate_memory_locked,
        }

    def metadata_value(self) -> dict[str, bool]:
        """Return the complete value persisted under the session metadata key."""
        return {
            "use_memory": self.use_memory,
            "generate_memory": self.generate_memory,
            "started": self.started,
            "contributed": self.contributed,
        }

    def with_preferences(self, updates: Mapping[str, object]) -> SessionMemorySettings:
        """Apply client-owned preferences, rejecting changes after their lock."""
        validated = parse_preference_updates(updates)
        use_memory = validated.get("use_memory", self.use_memory)
        generate_memory = validated.get("generate_memory", self.generate_memory)
        if self.started and use_memory != self.use_memory:
            raise ValueError("use_memory is locked after the first accepted message")
        if self.contributed and generate_memory != self.generate_memory:
            raise ValueError("generate_memory is locked after the first memory contribution")
        return replace(
            self,
            use_memory=use_memory,
            generate_memory=generate_memory,
        )

    def mark_started(self) -> SessionMemorySettings:
        """Record server-confirmed first-message admission; not client input."""
        return replace(self, started=True)

    def mark_contributed(self) -> SessionMemorySettings:
        """Record the first successful global memory contribution; not client input."""
        return replace(self, contributed=True)


def parse_session_memory_settings(
    metadata: Mapping[str, object] | None,
) -> SessionMemorySettings:
    """Strictly parse the persisted settings, defaulting only when absent."""
    if not metadata:
        return SessionMemorySettings()
    raw = metadata.get(SESSION_MEMORY_METADATA_KEY)
    if raw is None:
        return SessionMemorySettings()
    if not isinstance(raw, Mapping):
        raise ValueError(f"{SESSION_MEMORY_METADATA_KEY} must be an object")
    raw_mapping = cast(Mapping[object, object], raw)
    values: dict[str, object] = {
        str(key): value for key, value in raw_mapping.items() if isinstance(key, str)
    }
    if len(values) != len(raw_mapping) or set(values) - set(_SETTING_KEYS):
        raise ValueError(f"{SESSION_MEMORY_METADATA_KEY} contains unsupported fields")
    return SessionMemorySettings(
        use_memory=_strict_bool(
            values.get("use_memory", True),
            field=f"{SESSION_MEMORY_METADATA_KEY}.use_memory",
        ),
        generate_memory=_strict_bool(
            values.get("generate_memory", True),
            field=f"{SESSION_MEMORY_METADATA_KEY}.generate_memory",
        ),
        started=_strict_bool(
            values.get("started", False),
            field=f"{SESSION_MEMORY_METADATA_KEY}.started",
        ),
        contributed=_strict_bool(
            values.get("contributed", False),
            field=f"{SESSION_MEMORY_METADATA_KEY}.contributed",
        ),
    )


def parse_preference_updates(updates: Mapping[str, object]) -> dict[str, bool]:
    """Validate the only preference fields a client may submit."""
    if not isinstance(updates, Mapping):
        raise ValueError("memory control updates must be an object")
    values = {str(key): value for key, value in updates.items() if isinstance(key, str)}
    if len(values) != len(updates) or not values:
        raise ValueError("memory control updates must contain supported fields")
    unsupported = set(values) - _PREFERENCE_KEYS
    if unsupported:
        raise ValueError(
            "memory control updates cannot change server-owned fields: "
            + ", ".join(sorted(unsupported))
        )
    return {
        key: _strict_bool(value, field=f"memory control {key}")
        for key, value in values.items()
    }
