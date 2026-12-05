from __future__ import annotations

import base64
import hashlib
import json
import os
from dataclasses import replace
from pathlib import Path

import pytest

from nanobot.bots import (
    BotConflictError,
    BotMemorySettings,
    BotNotFoundError,
    BotProfile,
    BotProtectedError,
    BotRegistry,
    BotRegistryError,
    avatar_placeholder,
    default_persona,
    prepare_avatar,
)

_PNG = b"\x89PNG\r\n\x1a\nsynthetic-avatar"


def _registry(tmp_path: Path, *, access_mode: str = "restricted") -> BotRegistry:
    return BotRegistry(tmp_path / "workspace", default_access_mode=access_mode)  # type: ignore[arg-type]


def test_ensure_default_creates_expected_layout_and_is_idempotent(tmp_path: Path) -> None:
    registry = _registry(tmp_path, access_mode="full")

    first = registry.ensure_default()
    registry_path = registry.root / ".agents" / "bots.json"
    first_bytes = registry_path.read_bytes()
    second = registry.ensure_default()

    assert second == first
    assert registry_path.read_bytes() == first_bytes
    assert first.id == "default"
    assert first.kind == "default"
    assert first.name == "Nanobot"
    assert first.access_mode == "full"
    assert first.memory == BotMemorySettings(
        use_global=True,
        contribute_global=True,
        enable_local=False,
    )
    bot_dir = registry.bot_dir("default")
    assert (bot_dir / "AGENTS.md").read_text(encoding="utf-8") == default_persona()
    assert (bot_dir / ".agents" / "avatar.svg").is_file()
    assert (bot_dir / ".agents" / "memory").is_dir()
    assert registry.read_persona("default") == default_persona()

    payload = json.loads(registry_path.read_text(encoding="utf-8"))
    assert payload["schema_version"] == 1
    assert [bot["id"] for bot in payload["bots"]] == ["default"]


def test_ensure_default_preserves_preexisting_persona_and_avatar(tmp_path: Path) -> None:
    root = tmp_path / "workspace"
    default_dir = root / "default"
    default_dir.mkdir(parents=True)
    (default_dir / "AGENTS.md").write_text("# Existing persona\n", encoding="utf-8")
    prepared = prepare_avatar({"type": "svg", "seed": "existing-avatar"})
    avatar_path = default_dir / ".agents" / "avatar.svg"
    avatar_path.parent.mkdir()
    avatar_path.write_bytes(prepared.content)

    profile = BotRegistry(root).ensure_default()

    assert (default_dir / "AGENTS.md").read_text(encoding="utf-8") == "# Existing persona\n"
    assert avatar_path.read_bytes() == prepared.content
    assert profile.avatar.version == prepared.avatar.version


def test_create_update_and_duplicate_keep_identity_and_isolate_local_data(
    tmp_path: Path,
) -> None:
    registry = _registry(tmp_path)
    registry.ensure_default()
    memory = BotMemorySettings(
        use_global=False,
        contribute_global=True,
        enable_local=True,
    )

    created = registry.create(
        "  我的 Bot  ",
        agents_md="# Custom persona\n",
        default_model_preset="deepseek-v4.1-flash",
        access_mode="full",
        memory=memory,
    )
    assert created.id.startswith("bot_")
    assert len(created.id) == 12
    assert created.name == "我的 Bot"
    assert created.memory == memory
    assert registry.read_persona(created.id) == "# Custom persona\n"

    bot_dir = registry.bot_dir(created.id)
    (bot_dir / ".agents" / "memory" / "MEMORY.md").write_text(
        "private local memory\n",
        encoding="utf-8",
    )
    renamed = registry.update(
        created.id,
        name="重命名后",
        default_model_preset=None,
        access_mode="restricted",
    )
    assert renamed.id == created.id
    assert registry.bot_dir(renamed.id).name == created.id
    assert renamed.name == "重命名后"
    assert renamed.default_model_preset is None
    assert renamed.access_mode == "restricted"

    duplicate = registry.duplicate(created.id)
    assert duplicate.id != created.id
    assert duplicate.name == "重命名后 副本"
    assert duplicate.memory == created.memory
    assert duplicate.default_model_preset is None
    assert duplicate.access_mode == "restricted"
    assert registry.read_persona(duplicate.id) == "# Custom persona\n"
    assert not (
        registry.bot_dir(duplicate.id) / ".agents" / "memory" / "MEMORY.md"
    ).exists()

    assert [profile.id for profile in registry.list()] == [
        "default",
        created.id,
        duplicate.id,
    ]


def test_avatar_update_replaces_old_extension_and_missing_file_uses_placeholder(
    tmp_path: Path,
) -> None:
    registry = _registry(tmp_path)
    bot = registry.create("Avatar Bot")
    payload = {
        "type": "image",
        "filename": "portrait.png",
        "content_base64": base64.b64encode(_PNG).decode("ascii"),
    }

    updated = registry.update(bot.id, avatar=payload)
    avatar = registry.read_avatar(bot.id)

    assert updated.avatar.file == "avatar.png"
    assert avatar.avatar == updated.avatar
    assert avatar.content == _PNG
    assert avatar.content_type == "image/png"
    assert not (registry.bot_dir(bot.id) / ".agents" / "avatar.svg").exists()

    (registry.bot_dir(bot.id) / ".agents" / "avatar.png").unlink()
    assert registry.read_avatar(bot.id).avatar.seed == "nanobot-avatar-placeholder-v1"


@pytest.mark.parametrize("same_extension", [False, True])
def test_avatar_update_rolls_back_if_registry_save_fails(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, same_extension: bool,
) -> None:
    registry = _registry(tmp_path)
    original = prepare_avatar({"type": "svg", "seed": "old"})
    bot = registry.create("Avatar Bot", avatar=original)
    prepared = (
        prepare_avatar({"type": "svg", "seed": "new"})
        if same_extension
        else prepare_avatar(
            {"type": "image", "filename": "avatar.png",
             "content_base64": base64.b64encode(_PNG).decode("ascii")}
        )
    )
    avatar_dir = registry.bot_dir(bot.id) / ".agents"
    registry_bytes = registry.registry_path.read_bytes()
    target = avatar_dir / prepared.avatar.file

    def fail_save(_profiles: list[BotProfile]) -> None:
        backups = list(avatar_dir.glob(".*.backup"))
        assert len(backups) == 1
        assert backups[0].read_bytes() == original.content
        if original.avatar.file != prepared.avatar.file:
            assert not (avatar_dir / original.avatar.file).exists()
        assert target.read_bytes() == prepared.content
        raise PermissionError("fixture: registry sharing violation")

    with monkeypatch.context() as patch:
        patch.setattr(registry, "_save_unlocked", fail_save)
        with pytest.raises(PermissionError, match="sharing violation"):
            registry.update(bot.id, avatar=prepared)

    assert registry.registry_path.read_bytes() == registry_bytes
    assert registry.read_avatar(bot.id) == original
    assert (avatar_dir / original.avatar.file).read_bytes() == original.content
    assert not list(avatar_dir.glob(".*.backup"))
    assert not (avatar_dir / "avatar.png").exists()
    updated = registry.update(bot.id, avatar=prepared)
    assert registry.read_avatar(bot.id).avatar == updated.avatar
    if not same_extension:
        assert not (avatar_dir / original.avatar.file).exists()


def test_avatar_update_keeps_state_when_old_file_rename_fails_and_can_retry(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    registry = _registry(tmp_path)
    original = prepare_avatar({"type": "svg", "seed": "old"})
    bot = registry.create("Avatar Bot", avatar=original)
    prepared = prepare_avatar(
        {"type": "image", "filename": "portrait.png",
         "content_base64": base64.b64encode(_PNG).decode("ascii")}
    )
    avatar_dir = registry.bot_dir(bot.id) / ".agents"
    old_path = avatar_dir / original.avatar.file
    target = avatar_dir / prepared.avatar.file
    registry_bytes = registry.registry_path.read_bytes()
    replace = os.replace

    def fail_avatar_rename(source: str | Path, destination: str | Path) -> None:
        if Path(source) == old_path and Path(destination).name.endswith(".backup"):
            raise PermissionError("fixture: avatar file is open")
        replace(source, destination)

    with monkeypatch.context() as patch:
        patch.setattr("nanobot.bots.registry.os.replace", fail_avatar_rename)
        with pytest.raises(PermissionError, match="avatar file is open"):
            registry.update(bot.id, avatar=prepared)

    assert registry.registry_path.read_bytes() == registry_bytes
    assert registry.read_avatar(bot.id) == original
    assert old_path.read_bytes() == original.content
    assert not target.exists()
    assert not list(avatar_dir.glob(".*.backup"))

    retried = registry.update(bot.id, avatar=prepared)
    assert registry.read_avatar(bot.id).avatar == retried.avatar
    assert target.read_bytes() == prepared.content
    assert not old_path.exists()
    assert [path.name for path in avatar_dir.iterdir() if path.is_file()] == [
        prepared.avatar.file
    ]


@pytest.mark.parametrize(
    "body",
    [
        b"<text>Not an avatar element</text>",
        b'<rect width="5" height="5" style="fill:none"/>',
        b'<rect width="5" height="5" fill="url(#color)"/>',
    ],
)
def test_existing_svg_outside_allowlist_is_kept_but_never_adopted_or_served(
    tmp_path: Path, body: bytes,
) -> None:
    registry = _registry(tmp_path)
    avatar_dir = registry.bot_dir("default") / ".agents"
    avatar_dir.mkdir(parents=True)
    original = b'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 64 64">' + body + b"</svg>"
    svg = avatar_dir / "avatar.svg"
    svg.write_bytes(original)

    profile = registry.ensure_default()

    assert profile.avatar == avatar_placeholder().avatar
    assert registry.read_avatar(profile.id) == avatar_placeholder()
    assert svg.read_bytes() == original

    # 旧版注册表可能已经记录过不合规文件的哈希，读取时仍须重新检查。
    forged = replace(profile, avatar=replace(
        profile.avatar, version=hashlib.sha256(original).hexdigest()[:12],
    ))
    registry.registry_path.write_text(
        json.dumps({"schema_version": 1, "bots": [forged.to_dict()]}), encoding="utf-8",
    )
    assert registry.read_avatar(profile.id) == avatar_placeholder()
    assert svg.read_bytes() == original

    replacement = prepare_avatar(
        {"type": "image", "filename": "avatar.png",
         "content_base64": base64.b64encode(_PNG).decode("ascii")}
    )
    registry.update(profile.id, avatar=replacement)
    assert registry.read_avatar(profile.id).content == _PNG
    assert svg.read_bytes() == original

    registry_bytes = registry.registry_path.read_bytes()
    with pytest.raises(BotConflictError, match="unmanaged Bot avatar"):
        registry.update(profile.id, avatar=prepare_avatar({"type": "svg", "seed": "new"}))

    assert svg.read_bytes() == original
    assert (avatar_dir / replacement.avatar.file).read_bytes() == replacement.content
    assert registry.registry_path.read_bytes() == registry_bytes


def test_delete_protects_default_and_active_channels_then_soft_deletes(
    tmp_path: Path,
) -> None:
    registry = _registry(tmp_path)
    registry.ensure_default()
    channel = registry.ensure_channel("Weixin")

    with pytest.raises(BotProtectedError):
        registry.delete("default")
    with pytest.raises(BotProtectedError):
        registry.delete(channel.id, active_channels={"weixin"})

    deleted = registry.delete(channel.id)
    assert deleted.deleted_at is not None
    assert registry.get(channel.id) is None
    assert registry.get(channel.id, include_deleted=True) == deleted
    assert registry.bot_dir(channel.id).is_dir()

    registry.delete(channel.id, delete_workspace_dir=True)
    assert not registry.bot_dir(channel.id).exists()
    assert registry.get(channel.id, include_deleted=True) == deleted


def test_unknown_and_linked_personas_are_rejected(
    tmp_path: Path,
) -> None:
    registry = _registry(tmp_path)
    registry.ensure_default()

    with pytest.raises(BotNotFoundError):
        registry.read_persona("bot_missing")

    persona_path = registry.bot_dir("default") / "AGENTS.md"
    outside = tmp_path / "outside-persona.md"
    outside.write_text("outside\n", encoding="utf-8")
    persona_path.unlink()
    try:
        persona_path.symlink_to(outside)
    except OSError as exc:
        pytest.skip(f"symlinks unavailable: {exc}")

    with pytest.raises(BotRegistryError, match="unsafe"):
        registry.read_persona("default")


@pytest.mark.parametrize(
    "bot_id",
    ("../escape", "skills", "con", "UPPER", "bad.name", "x" * 65),
)
def test_bot_paths_reject_unsafe_ids(tmp_path: Path, bot_id: str) -> None:
    registry = _registry(tmp_path)

    with pytest.raises(ValueError):
        registry.bot_dir(bot_id)


def test_bot_paths_reject_non_directory_entries(tmp_path: Path) -> None:
    registry = _registry(tmp_path)
    registry.root.mkdir(parents=True)
    (registry.root / "plain").write_text("not a directory", encoding="utf-8")

    with pytest.raises(BotRegistryError, match="not a directory"):
        registry.bot_dir("plain")
