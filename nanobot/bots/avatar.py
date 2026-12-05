from __future__ import annotations

import base64
import binascii
import hashlib
import random
import re
import secrets
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Literal, cast
from xml.etree import ElementTree

__all__ = ["Avatar", "PreparedAvatar", "avatar_placeholder", "prepare_avatar"]

AvatarType = Literal["svg", "image"]

_MAX_IMAGE_BYTES = 2 * 1024 * 1024
_MAX_IMAGE_BASE64_CHARS = 4 * ((_MAX_IMAGE_BYTES + 2) // 3)
_MAX_SEED_CHARS = 128
_MAX_FILENAME_CHARS = 255
_VERSION_CHARS = 12
_PLACEHOLDER_SEED = "nanobot-avatar-placeholder-v1"

_PNG_MAGIC = b"\x89PNG\r\n\x1a\n"
_JPEG_MAGIC = b"\xff\xd8\xff"
_SVG_NAMESPACE = "{http://www.w3.org/2000/svg}"
_SVG_NUMBER = r"-?[0-9]+(?:\.[0-9]+)?"
_SVG_PAINT = r"#[0-9A-Fa-f]{3}(?:[0-9A-Fa-f]{3})?|none"
_SVG_GEOMETRY: dict[str, set[str]] = {
    "svg": {"width", "height"},
    "g": set(),
    "rect": {"x", "y", "width", "height", "rx", "ry"},
    "circle": {"cx", "cy", "r"},
    "path": set(),
}

_PALETTES: tuple[tuple[str, str, str, str], ...] = (
    ("#F7E8D5", "#E9A178", "#263238", "#FFF9F2"),
    ("#DFF3E4", "#78C6A3", "#1E293B", "#F8FFF9"),
    ("#E5EDF9", "#92B4E8", "#1F2937", "#F8FBFF"),
    ("#F6E4EF", "#D6A0C8", "#2F2433", "#FFF8FC"),
    ("#FFF2C7", "#E8BE55", "#27231A", "#FFFDF5"),
    ("#E9E4F7", "#B7A3E4", "#27233A", "#FBF9FF"),
)


@dataclass(frozen=True)
class Avatar:
    type: AvatarType
    file: str
    seed: str | None
    version: str


@dataclass(frozen=True)
class PreparedAvatar:
    avatar: Avatar
    content: bytes
    content_type: str


def prepare_avatar(
    payload: Mapping[str, object] | None = None,
) -> PreparedAvatar:
    """校验头像输入并生成固定文件名、内容和版本。"""
    if payload is None:
        return _prepare_svg(secrets.token_hex(8))
    validated_payload = _validated_payload(payload)

    avatar_type = validated_payload.get("type")
    if avatar_type == "svg":
        _require_keys(validated_payload, {"type", "seed"})
        return _prepare_svg(_validated_seed(validated_payload.get("seed")))
    if avatar_type == "image":
        _require_keys(validated_payload, {"type", "filename", "content_base64"})
        return _prepare_image(
            _validated_filename(validated_payload.get("filename")),
            validated_payload.get("content_base64"),
        )
    raise ValueError("avatar type must be 'svg' or 'image'")


def avatar_placeholder() -> PreparedAvatar:
    """返回头像文件缺失或 Bot 已删除时使用的固定占位头像。"""
    return _prepare_svg(_PLACEHOLDER_SEED)


def is_static_avatar_svg(content: bytes) -> bool:
    """只接受头像使用的静态 SVG 子集，不接受脚本、样式或资源引用。"""
    if not content.isascii() or b"\0" in content or b"<!" in content or b"<?" in content:
        return False
    try:
        root = ElementTree.fromstring(content)
    except (ValueError, ElementTree.ParseError):
        return False
    if root.tag != _SVG_NAMESPACE + "svg" or root.get("viewBox") != "0 0 64 64":
        return False
    if root.get("width") != root.get("height"):
        return False
    for element in root.iter():
        if not element.tag.startswith(_SVG_NAMESPACE):
            return False
        tag = element.tag[len(_SVG_NAMESPACE):]
        geometry = _SVG_GEOMETRY.get(tag)
        if geometry is None or (tag == "svg" and element is not root):
            return False
        if (element.text or "").strip() or (element.tail or "").strip():
            return False
        for attr, value in element.attrib.items():
            if attr in geometry or attr == "stroke-width":
                if re.fullmatch(_SVG_NUMBER, value):
                    continue
            elif attr in {"fill", "stroke"}:
                if re.fullmatch(_SVG_PAINT, value):
                    continue
            elif attr == "d" and tag == "path":
                if re.fullmatch(r"[MmLlHhVvCcSsQqTtAaZz0-9.,+ \t\n-]+", value):
                    continue
            elif attr == "viewBox" and element is root:
                continue
            return False
    return True


def _prepare_svg(seed: str) -> PreparedAvatar:
    content = _render_svg(seed)
    return PreparedAvatar(
        avatar=Avatar(
            type="svg",
            file="avatar.svg",
            seed=seed,
            version=_short_version(content),
        ),
        content=content,
        content_type="image/svg+xml",
    )


def _render_svg(seed: str) -> bytes:
    rng = random.Random(
        int.from_bytes(hashlib.sha256(seed.encode("utf-8")).digest(), "big")
    )
    background, accent, ink, detail = _PALETTES[rng.randrange(len(_PALETTES))]

    corner_size = rng.randint(9, 15)
    face_width = rng.randint(34, 44)
    face_height = rng.randint(30, 36)
    face_x = (64 - face_width) // 2
    face_y = rng.randint(18, 22)
    face_radius = rng.randint(7, 12)
    ear_height = rng.randint(8, 12)
    eye_radius = rng.randint(4, 6)
    eye_offset = rng.randint(7, 10)
    eye_y = face_y + rng.randint(10, 14)
    mouth_width = rng.randint(10, 16)
    mouth_height = rng.randint(3, 4)
    mouth_y = face_y + face_height - rng.randint(8, 11)
    antenna_length = rng.randint(5, 8)

    antenna_y = face_y - antenna_length
    right_face_x = face_x + face_width
    ear_y = face_y + (face_height - ear_height) // 2
    eye_left = 32 - eye_offset
    eye_right = 32 + eye_offset
    mouth_x = (64 - mouth_width) // 2

    return "".join(
        (
            '<svg xmlns="http://www.w3.org/2000/svg" width="64" height="64" '
            'viewBox="0 0 64 64">',
            f'<rect width="64" height="64" fill="{background}"/>',
            f'<path d="M 0 0 H {corner_size} L 0 {corner_size} Z" fill="{accent}"/>',
            (
                f'<path d="M 64 64 H {64 - corner_size} '
                f'L 64 {64 - corner_size} Z" fill="{accent}"/>'
            ),
            (
                f'<rect x="{face_x - 5}" y="{ear_y}" width="6" '
                f'height="{ear_height}" rx="2" fill="{accent}"/>'
            ),
            (
                f'<rect x="{right_face_x - 1}" y="{ear_y}" width="6" '
                f'height="{ear_height}" rx="2" fill="{accent}"/>'
            ),
            (
                f'<path d="M 32 {antenna_y} V {face_y}" stroke="{ink}" '
                'stroke-width="3" fill="none"/>'
            ),
            f'<circle cx="32" cy="{antenna_y}" r="3" fill="{accent}"/>',
            (
                f'<rect x="{face_x}" y="{face_y}" width="{face_width}" '
                f'height="{face_height}" rx="{face_radius}" fill="{ink}"/>'
            ),
            (
                f'<circle cx="{eye_left}" cy="{eye_y}" r="{eye_radius}" '
                f'fill="{detail}"/>'
            ),
            (
                f'<circle cx="{eye_right}" cy="{eye_y}" r="{eye_radius}" '
                f'fill="{detail}"/>'
            ),
            (
                f'<rect x="{mouth_x}" y="{mouth_y}" width="{mouth_width}" '
                f'height="{mouth_height}" rx="2" fill="{accent}"/>'
            ),
            "</svg>",
        )
    ).encode("utf-8")


def _prepare_image(filename: str, content_base64: object) -> PreparedAvatar:
    suffix = filename.rsplit(".", 1)[1].lower() if "." in filename else ""
    if suffix not in {"png", "jpg", "jpeg"}:
        raise ValueError("avatar image must be a PNG or JPEG file")

    content = _decode_image(content_base64)
    if content[:8] == _PNG_MAGIC:
        mime = "image/png"
        actual_suffixes = {"png"}
        output_file = "avatar.png"
    elif content[:3] == _JPEG_MAGIC:
        mime = "image/jpeg"
        actual_suffixes = {"jpg", "jpeg"}
        output_file = "avatar.jpg"
    else:
        raise ValueError("avatar image must contain PNG or JPEG data")

    if suffix not in actual_suffixes:
        raise ValueError("avatar filename extension does not match image data")

    return PreparedAvatar(
        avatar=Avatar(
            type="image",
            file=output_file,
            seed=None,
            version=_short_version(content),
        ),
        content=content,
        content_type=mime,
    )


def _decode_image(content_base64: object) -> bytes:
    if not isinstance(content_base64, str):
        raise ValueError("content_base64 must be Base64 text")
    if len(content_base64) > _MAX_IMAGE_BASE64_CHARS:
        raise ValueError("avatar image exceeds the 2 MiB limit")
    if not content_base64.isascii():
        raise ValueError("content_base64 must contain only ASCII characters")

    try:
        content = base64.b64decode(content_base64, validate=True)
    except (binascii.Error, ValueError) as exc:
        raise ValueError("content_base64 is not valid Base64") from exc
    if len(content) > _MAX_IMAGE_BYTES:
        raise ValueError("avatar image exceeds the 2 MiB limit")
    return content


def _validated_filename(value: object) -> str:
    if (
        not isinstance(value, str)
        or not value
        or len(value) > _MAX_FILENAME_CHARS
        or "/" in value
        or "\\" in value
        or "\x00" in value
        or any(ord(character) < 32 for character in value)
    ):
        raise ValueError("filename must be a bounded basename")
    return value


def _validated_payload(value: object) -> Mapping[str, object]:
    if not isinstance(value, Mapping):
        raise ValueError("avatar payload must be an object")
    return cast(Mapping[str, object], value)


def _validated_seed(value: object) -> str:
    if not isinstance(value, str) or not value or len(value) > _MAX_SEED_CHARS:
        raise ValueError(
            f"seed must be a non-empty string no longer than {_MAX_SEED_CHARS} characters"
        )
    return value


def _require_keys(payload: Mapping[str, object], expected: set[str]) -> None:
    if set(payload) != expected:
        raise ValueError(
            f"avatar payload must contain exactly these keys: {', '.join(sorted(expected))}"
        )


def _short_version(content: bytes) -> str:
    return hashlib.sha256(content).hexdigest()[:_VERSION_CHARS]
