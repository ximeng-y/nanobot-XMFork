from __future__ import annotations

import mimetypes
import os
import stat
from typing import TYPE_CHECKING, Any, Literal, TypedDict, cast

from nanobot.channels.websocket.attachment_policy import (
    AttachmentIngressLimits,
    validate_attachment_batch,
)
from nanobot.security.workspace_access import WorkspaceScope
from nanobot.webui.file_preview import WebUIFilePreviewError, resolve_file_path

if TYPE_CHECKING:
    from nanobot.config.schema import Config


class LocalAttachment(TypedDict):
    path: str
    name: str
    size: int
    mime: str
    kind: Literal["image", "video", "file"]


# Match the upload ingress formats even on hosts with different MIME registries.
_MIME_BY_SUFFIX = {
    ".md": "text/markdown", ".log": "text/plain", ".txt": "text/plain",
    ".ini": "text/plain", ".cfg": "text/plain", ".csv": "text/csv",
    ".yaml": "application/yaml", ".yml": "application/yaml", ".toml": "application/toml",
    ".mp4": "video/mp4", ".webm": "video/webm", ".mov": "video/quicktime",
}


def inspect_local_attachment(
    path: str, *, scope: WorkspaceScope, limits: AttachmentIngressLimits,
) -> LocalAttachment:
    """Check accessibility and metadata without reading or copying the file body."""
    resolved = resolve_file_path(path, scope=scope, literal=True)
    try:
        fd = os.open(resolved, os.O_RDONLY | getattr(os, "O_NONBLOCK", 0))
        try:
            info = os.fstat(fd)
            if not stat.S_ISREG(info.st_mode):
                raise WebUIFilePreviewError(400, "attachment must be a regular file")
        finally:
            os.close(fd)
    except PermissionError as exc:
        raise WebUIFilePreviewError(403, "file is not readable") from exc
    except OSError as exc:
        raise WebUIFilePreviewError(404, "file is unavailable") from exc
    if info.st_size == 0:
        raise WebUIFilePreviewError(400, "Empty files cannot be attached")
    mime = _MIME_BY_SUFFIX.get(resolved.suffix.lower()) or mimetypes.guess_type(resolved.name)[0] or "application/octet-stream"
    try:
        validate_attachment_batch([mime], limits=limits)
    except ValueError as exc:
        raise WebUIFilePreviewError(400, str(exc)) from exc
    kind = "video" if mime.startswith("video/") else "image" if mime.startswith("image/") else "file"
    return {"path": str(resolved), "name": resolved.name, "size": info.st_size, "mime": mime, "kind": kind}


def _websocket_section(config: Config) -> dict[str, Any]:
    """Return a mutable copy of the stored WebSocket channel settings."""
    current = getattr(config.channels, "websocket", None)
    if not isinstance(current, dict):
        return {}
    return dict(cast("dict[str, Any]", current))


def upload_limits_payload(config: Config) -> dict[str, int]:
    """Return the effective WebSocket upload limits in snake-case form."""
    from nanobot.channels.websocket.runtime import UploadConfig

    raw = _websocket_section(config).get("uploads")
    return UploadConfig.model_validate(raw or {}).model_dump()


def update_upload_limits(config: Config, values: dict[str, Any]) -> dict[str, int]:
    """Persist partial WebSocket upload limits without rewriting other settings."""
    from nanobot.channels.websocket.runtime import UploadConfig

    section = _websocket_section(config)
    raw = section.get("uploads")
    stored = UploadConfig.model_validate(raw or {}).model_dump(exclude_unset=True)
    parsed = UploadConfig.model_validate({**stored, **values})
    section["uploads"] = parsed.model_dump(by_alias=True, exclude_unset=True)
    setattr(config.channels, "websocket", section)
    return parsed.model_dump()
