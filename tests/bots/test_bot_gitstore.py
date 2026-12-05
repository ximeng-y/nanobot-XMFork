from __future__ import annotations

import subprocess
from collections.abc import Callable
from pathlib import Path

import pytest

from nanobot.utils.gitstore import GitStore, GitStoreDirtyError, GitStoreError


def test_global_bot_memory_store_uses_agents_memory_worktree(tmp_path: Path) -> None:
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    workspace.joinpath("MEMORY.md").write_text("workspace root memory\n", encoding="utf-8")
    workspace.joinpath(".agents", "memory").mkdir(parents=True)
    workspace.joinpath(".agents", "memory", "MEMORY.md").write_text(
        "global bot memory\n",
        encoding="utf-8",
    )
    workspace.joinpath(".agents", "memory", "USER.md").write_text(
        "global user\n",
        encoding="utf-8",
    )
    workspace.joinpath(".agents", "memory", "wiki").mkdir()
    workspace.joinpath(".agents", "memory", "wiki", "page.md").write_text(
        "wiki page\n",
        encoding="utf-8",
    )

    store = GitStore.for_bot_memory(workspace)
    assert store.init() is True

    assert store._workspace == workspace / ".agents" / "memory"
    assert (store._workspace / ".git").is_dir()
    assert store._content_files == ["MEMORY.md", "USER.md"]
    assert store._tracked_dirs == ["wiki"]
    assert store._state_files == (".dream_cursor",)
    assert (workspace / "MEMORY.md").read_text(encoding="utf-8") == "workspace root memory\n"
    assert store.log()[0].sha


def test_local_bot_memory_store_is_explicitly_nested_and_tracks_bot_files(
    tmp_path: Path,
) -> None:
    parent = tmp_path / "user-repo"
    parent.mkdir()
    (parent / ".git").mkdir()
    bot_dir = parent / "bot_12345678"
    bot_dir.mkdir()
    bot_dir.joinpath("AGENTS.md").write_text("# Persona\n", encoding="utf-8")

    store = GitStore.for_bot_memory(bot_dir, local=True)
    assert store.init() is True

    assert store._workspace == bot_dir
    assert (bot_dir / ".git").is_dir()
    assert not (parent / ".git" / "index").exists()
    assert store._content_files == [
        "AGENTS.md",
        ".agents/memory/MEMORY.md",
        ".agents/memory/USER.md",
    ]
    assert store._tracked_dirs == [".agents/memory/wiki"]
    assert store._state_files == (".agents/memory/.dream_cursor",)


def test_scoped_init_restores_index_and_can_retry_after_ref_lock(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    from dulwich import porcelain

    store = GitStore.for_bot_memory(tmp_path, local=True)
    commit = porcelain.commit

    def ref_lock_path(repo: Path) -> Path:
        head = (repo / ".git" / "HEAD").read_text(encoding="ascii").strip()
        return repo / ".git" / f"{head.removeprefix('ref: ')}.lock"

    def commit_with_locked_ref(repo: str, *args: object, **kwargs: object) -> bytes:
        lock = ref_lock_path(Path(repo))
        lock.parent.mkdir(parents=True, exist_ok=True)
        lock.write_text("fixture: held ref lock", encoding="ascii")
        return commit(repo, *args, **kwargs)

    with monkeypatch.context() as patch:
        patch.setattr(porcelain, "commit", commit_with_locked_ref)
        with pytest.raises(GitStoreError):
            store.init()
    index_path = tmp_path / ".git" / "index"
    assert not index_path.exists()
    ref_lock_path(tmp_path).unlink()

    subprocess.run(["git", "-C", str(tmp_path), "read-tree", "--empty"], check=True)
    index = index_path.read_bytes()
    with monkeypatch.context() as patch:
        patch.setattr(porcelain, "commit", commit_with_locked_ref)
        with pytest.raises(GitStoreError):
            store.init()
    assert index_path.read_bytes() == index
    ref_lock_path(tmp_path).unlink()

    assert store.init() is True
    assert store.log()


def test_scoped_auto_commit_restores_index_and_can_retry_after_ref_lock(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    from dulwich import porcelain

    store = GitStore.for_bot_memory(tmp_path, local=True)
    assert store.init()
    persona = tmp_path / "AGENTS.md"
    persona.write_text("updated persona", encoding="utf-8")
    index_path = tmp_path / ".git" / "index"
    index = index_path.read_bytes()
    commit = porcelain.commit

    def ref_lock_path(repo: Path) -> Path:
        head = (repo / ".git" / "HEAD").read_text(encoding="ascii").strip()
        return repo / ".git" / f"{head.removeprefix('ref: ')}.lock"

    def commit_with_locked_ref(repo: str, *args: object, **kwargs: object) -> bytes:
        lock = ref_lock_path(Path(repo))
        lock.parent.mkdir(parents=True, exist_ok=True)
        lock.write_text("fixture: held ref lock", encoding="ascii")
        return commit(repo, *args, **kwargs)

    with monkeypatch.context() as patch:
        patch.setattr(porcelain, "commit", commit_with_locked_ref)
        with pytest.raises(GitStoreError):
            store.auto_commit("fixture: locked ref")
    assert index_path.read_bytes() == index
    assert len(store.log()) == 1
    ref_lock_path(tmp_path).unlink()

    committed = store.auto_commit("fixture: retry after lock")
    assert committed
    assert len(store.log()) == 2
    assert persona.read_text(encoding="utf-8") == "updated persona"


@pytest.mark.parametrize("local", [False, True])
def test_scoped_store_refuses_unowned_repository_on_all_write_paths(
    tmp_path: Path, local: bool,
) -> None:
    workspace = tmp_path / "workspace"
    worktree = workspace if local else workspace / ".agents" / "memory"
    worktree.mkdir(parents=True)
    ordinary = GitStore(worktree, ["project.md"], allow_nested_repo=True)
    assert ordinary.init()
    project = worktree / "project.md"
    project.write_text("staged project content", encoding="utf-8")
    git = ["git", "-C", str(worktree)]
    subprocess.run([*git, "add", "project.md"], check=True)
    head = subprocess.check_output([*git, "rev-parse", "HEAD"])
    index = (worktree / ".git" / "index").read_bytes()
    scoped = GitStore.for_bot_memory(workspace, local=local)

    assert not scoped.is_initialized()
    with pytest.raises(GitStoreError, match="unmanaged Bot memory repository"):
        scoped.init()
    with pytest.raises(GitStoreError, match="unmanaged Bot memory repository"):
        scoped.auto_commit("fixture")
    with pytest.raises(GitStoreError, match="unmanaged Bot memory repository"):
        scoped.revert(head[:8].decode("ascii"))

    assert subprocess.check_output([*git, "rev-parse", "HEAD"]) == head
    assert (worktree / ".git" / "index").read_bytes() == index
    assert project.read_text(encoding="utf-8") == "staged project content"


def test_owned_store_refuses_prestaged_files_and_can_commit_after_unstaging(tmp_path: Path) -> None:
    store = GitStore.for_bot_memory(tmp_path, local=True)
    assert store.init()
    persona = tmp_path / "AGENTS.md"
    persona.write_text("managed persona", encoding="utf-8")
    managed_commit = store.auto_commit("fixture: change persona")
    assert managed_commit

    project = tmp_path / "project.md"
    project.write_text("staged project file", encoding="utf-8")
    git = ["git", "-C", str(tmp_path)]
    subprocess.run([*git, "add", "-f", "project.md"], check=True)
    index = (tmp_path / ".git" / "index").read_bytes()
    with pytest.raises(GitStoreDirtyError, match="pre-staged"):
        store.auto_commit("fixture: do not commit project files")
    with pytest.raises(GitStoreDirtyError, match="staged"):
        store.revert(managed_commit)
    assert store.log()[0].sha == managed_commit
    assert (tmp_path / ".git" / "index").read_bytes() == index
    assert persona.read_text(encoding="utf-8") == "managed persona"

    subprocess.run([*git, "reset", "-q", "HEAD", "--", "project.md"], check=True)
    assert store.revert(managed_commit)
    assert persona.read_text(encoding="utf-8") == ""
    assert project.read_text(encoding="utf-8") == "staged project file"
    assert b"project.md" not in subprocess.check_output([*git, "ls-tree", "-r", "--name-only", "HEAD"])


def test_legacy_reads_git_junction_while_scoped_factory_refuses_it(
    tmp_path: Path, make_junction: Callable[[Path, Path], None],
) -> None:
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    fixture = GitStore(workspace, ["SOUL.md"], allow_nested_repo=True)
    assert fixture.init()
    expected = fixture.log()
    git = workspace / ".git"
    relocated = tmp_path / "legacy-git"
    git.rename(relocated)
    make_junction(git, relocated)

    legacy = GitStore.for_memory(workspace)
    assert legacy.is_initialized()
    assert legacy.log() == expected
    scoped = GitStore.for_bot_memory(workspace, local=True)
    assert not scoped.is_initialized()
    with pytest.raises(GitStoreError, match="unmanaged Bot memory repository"):
        scoped.init()
    assert legacy.log() == expected
