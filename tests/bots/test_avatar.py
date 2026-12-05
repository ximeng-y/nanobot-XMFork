from __future__ import annotations

import base64
import hashlib
from dataclasses import FrozenInstanceError
from xml.etree import ElementTree

import pytest

from nanobot.bots.avatar import (
    Avatar,
    PreparedAvatar,
    avatar_placeholder,
    prepare_avatar,
)

_PNG_MAGIC = b"\x89PNG\r\n\x1a\n"
_JPEG_MAGIC = b"\xff\xd8\xff"


def _base64(data: bytes) -> str:
    return base64.b64encode(data).decode("ascii")


def _find(*, filename: str, content: bytes) -> PreparedAvatar:
    return prepare_avatar(
        {
            "type": "image",
            "filename": filename,
            "content_base64": _base64(content),
        }
    )


def test_svg_avatar_is_deterministic_and_geometry_is_safe() -> None:
    first = prepare_avatar({"type": "svg", "seed": "same-seed"})
    second = prepare_avatar({"type": "svg", "seed": "same-seed"})

    assert first == second
    assert first.avatar == Avatar(
        type="svg",
        file="avatar.svg",
        seed="same-seed",
        version=hashlib.sha256(first.content).hexdigest()[:12],
    )
    assert first.content_type == "image/svg+xml"

    root = ElementTree.fromstring(first.content)
    tags = {element.tag.rsplit("}", 1)[-1] for element in root.iter()}
    assert root.attrib["viewBox"] == "0 0 64 64"
    assert root.attrib["width"] == "64"
    assert root.attrib["height"] == "64"
    assert tags <= {"svg", "rect", "circle", "path"}


def test_svg_seed_is_not_embedded_in_content() -> None:
    seed = "</svg><script>alert(1)</script>"
    result = prepare_avatar({"type": "svg", "seed": seed})

    assert seed not in result.content.decode("utf-8")
    assert b"<script" not in result.content


def test_random_svg_seed_can_reproduce_the_avatar(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("nanobot.bots.avatar.secrets.token_hex", lambda size: "0123456789abcdef")

    generated = prepare_avatar()
    replayed = prepare_avatar({"type": "svg", "seed": generated.avatar.seed})

    assert generated.avatar.seed == "0123456789abcdef"
    assert generated == replayed


@pytest.mark.parametrize(
    ("filename", "content", "expected_file", "expected_type"),
    (
        ("portrait.png", _PNG_MAGIC + b"png-body", "avatar.png", "image/png"),
        ("portrait.jpg", _JPEG_MAGIC + b"jpeg-body", "avatar.jpg", "image/jpeg"),
        ("portrait.JPEG", _JPEG_MAGIC + b"jpeg-body", "avatar.jpg", "image/jpeg"),
    ),
)
def test_image_avatar_uses_detected_format(
    filename: str,
    content: bytes,
    expected_file: str,
    expected_type: str,
) -> None:
    result = _find(filename=filename, content=content)

    assert result.content == content
    assert result.content_type == expected_type
    assert result.avatar.type == "image"
    assert result.avatar.file == expected_file
    assert result.avatar.seed is None
    assert result.avatar.version == hashlib.sha256(content).hexdigest()[:12]


@pytest.mark.parametrize(
    ("filename", "content"),
    (
        ("portrait.jpg", _PNG_MAGIC + b"body"),
        ("portrait.png", _JPEG_MAGIC + b"body"),
        ("portrait.gif", _PNG_MAGIC + b"body"),
        ("portrait.png", b"GIF89a"),
        ("portrait.png", b"<svg></svg>"),
    ),
)
def test_image_avatar_rejects_unsupported_or_mismatched_formats(
    filename: str, content: bytes
) -> None:
    with pytest.raises(ValueError):
        _find(filename=filename, content=content)


@pytest.mark.parametrize(
    "payload",
    (
        {},
        {"type": "video"},
        {"type": "svg"},
        {"type": "svg", "seed": ""},
        {"type": "svg", "seed": "x" * 129},
        {"type": "svg", "seed": "valid", "extra": True},
        {"type": "image", "filename": "avatar.png"},
        {
            "type": "image",
            "filename": "avatar.png",
            "content_base64": "not base64!",
        },
        {
            "type": "image",
            "filename": "../avatar.png",
            "content_base64": _base64(_PNG_MAGIC),
        },
    ),
)
def test_invalid_payloads_raise_value_error(payload: object) -> None:
    with pytest.raises(ValueError):
        prepare_avatar(payload)  # type: ignore[arg-type]


def test_image_avatar_accepts_exactly_two_mib_and_rejects_more() -> None:
    max_bytes = 2 * 1024 * 1024
    exact = _PNG_MAGIC + b"\x00" * (max_bytes - len(_PNG_MAGIC))

    accepted = _find(filename="avatar.png", content=exact)
    assert len(accepted.content) == max_bytes

    with pytest.raises(ValueError):
        _find(filename="avatar.png", content=exact + b"\x00")


def test_avatar_placeholder_is_fixed() -> None:
    first = avatar_placeholder()
    second = avatar_placeholder()

    assert first == second
    assert first.avatar.file == "avatar.svg"
    assert first.avatar.seed == "nanobot-avatar-placeholder-v1"


def test_avatar_dataclass_is_frozen() -> None:
    avatar = prepare_avatar({"type": "svg", "seed": "fixed"}).avatar

    with pytest.raises(FrozenInstanceError):
        setattr(avatar, "seed", "changed")
