"""Account-scoped leases for nanobot stores and workspace migration sources.

Runtimes share leases; backup/install maintenance requires exclusive access. Two
lease namespaces cover overlapping store roots in both directions. This coordinates
participating runtimes, not uncoordinated processes, other accounts or external
databases.
Each process must acquire its own lease; a parent's exit must not unlock a pip child.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
from collections.abc import Generator, Iterable
from contextlib import ExitStack, contextmanager
from dataclasses import dataclass, field
from pathlib import Path
from typing import cast
from uuid import UUID

from nanobot.installation_lock import FileLease, InstallationBusyError, file_access
from nanobot.utils.atomic_file import atomic_write_lines, read_atomic_bytes

_XM5_DATA_STORES = (
    "sessions", "webui", "media", "auth", "pairing.json", "cron", "delivery",
    "llm_usage.sqlite3", "llm_usage.sqlite3-wal", "llm_usage.sqlite3-shm",
    "whatsapp-auth", "weixin", "matrix-store", "linear", "mochat", "cli-apps/installed.json",
)
_XM5_VERSION = "0.4.2+xm.5"
_XM5_WORKSPACE_STORES = (
    ".nanobot", "memory", "skills", "sessions", "cron", "triggers",
    "AGENTS.md", "TOOLS.md", "SOUL.md", "USER.md", "HEARTBEAT.md",
)
_BOT_LAYOUT_STORES = (".agents", "default", "prompts")
_MAX_RESERVATION_BYTES = 16 * 1024 * 1024


def _stored_roots(raw: object) -> tuple[str, ...]:
    if not isinstance(raw, list):
        raise ValueError("Invalid data maintenance scope")
    values = cast(list[object], raw)
    if not 1 <= len(values) <= 40_000 or any(
        not isinstance(root, str) or len(root) > 4096 or "\0" in root or not Path(root).is_absolute()
        for root in values
    ):
        raise ValueError("Invalid data maintenance scope")
    return tuple(cast(list[str], values))


def _covered(requested: tuple[str, ...], reserved: tuple[str, ...]) -> bool:
    allowed = set(map(Path, reserved))
    return all(any(parent in allowed for parent in (path, *path.parents)) for path in map(Path, requested))


@dataclass(frozen=True)
class _Reservation:
    job_id: str
    roots: tuple[str, ...]
    grants: dict[str, tuple[str, tuple[str, ...]]] = field(default_factory=dict)

    def save(self, path: Path) -> None:
        encoded = json.dumps({
            "schema_version": 1, "job_id": self.job_id, "roots": self.roots,
            "grants": {participant: {"token_sha256": digest, "roots": scope}
                       for participant, (digest, scope) in self.grants.items()},
        })
        if len(encoded.encode("utf-8")) + 1 > _MAX_RESERVATION_BYTES:
            raise ValueError("Data maintenance reservation is too large")
        atomic_write_lines(path, [encoded])
        path.chmod(0o600)


def _reservation(path: Path) -> _Reservation | None:
    if path.is_symlink():
        raise ValueError("Invalid data maintenance reservation")
    try:
        encoded = read_atomic_bytes(path, max_bytes=_MAX_RESERVATION_BYTES + 1)
    except FileNotFoundError:
        return None
    if len(encoded) > _MAX_RESERVATION_BYTES:
        raise ValueError("Data maintenance reservation is too large")
    raw: object = json.loads(encoded)
    if raw is None:
        return None
    if not isinstance(raw, dict):
        raise ValueError("Invalid data maintenance reservation")
    record = cast(dict[str, object], raw)
    owner, roots = record.get("job_id"), record.get("roots")
    if (record.get("schema_version") != 1 or not isinstance(owner, str)
            or str(UUID(owner)) != owner):
        raise ValueError("Invalid data maintenance reservation")
    scope = _stored_roots(roots)
    raw_grants = record.get("grants", {})
    if not isinstance(raw_grants, dict):
        raise ValueError("Invalid maintenance startup grants")
    grant_values = cast(dict[object, object], raw_grants)
    if len(grant_values) > 1024:
        raise ValueError("Invalid maintenance startup grants")
    grants: dict[str, tuple[str, tuple[str, ...]]] = {}
    for participant, raw_grant in grant_values.items():
        if not isinstance(participant, str) or not re.fullmatch(r"[0-9a-f]{64}", participant) or not isinstance(raw_grant, dict):
            raise ValueError("Invalid maintenance startup participant")
        grant = cast(dict[str, object], raw_grant)
        digest = grant.get("token_sha256")
        if not isinstance(digest, str) or not re.fullmatch(r"[0-9a-f]{64}", digest):
            raise ValueError("Invalid maintenance startup grant")
        granted_scope = _stored_roots(grant.get("roots"))
        if not _covered(granted_scope, scope):
            raise ValueError("Maintenance startup scope exceeds the reserved data")
        grants[participant] = digest, granted_scope
    return _Reservation(owner, scope, grants)


@dataclass(frozen=True)
class DataStartupGrant:
    """Process-local bearer for one reviewed participant, not task admission.

    The lifecycle owner must pass it only to the intended verified startup and
    keep agent/tool/scheduler admission closed. This coordinates cooperating
    runtimes; it is not an OS security boundary against the same account.
    """

    job_id: str
    participant: str
    token: str = field(repr=False)

    def __post_init__(self) -> None:
        if (str(UUID(self.job_id)) != self.job_id or not re.fullmatch(r"[0-9a-f]{64}", self.participant)
                or not re.fullmatch(r"[0-9a-f]{64}", self.token)):
            raise ValueError("Invalid maintenance startup grant")

    @property
    def digest(self) -> str:
        return hashlib.sha256(self.token.encode()).hexdigest()


@dataclass(frozen=True)
class DataLease:
    """Reservation operations are valid only inside the owning data_access context."""

    roots: tuple[str, ...]
    reservation_path: Path
    job_id: str | None
    exclusive: bool
    _files: tuple[FileLease, ...] = field(default=(), repr=False, compare=False)

    @contextmanager
    def inherit_for_exec(self) -> Generator[None]:
        """Retain all store leases in a dedicated POSIX installer's exec handoff."""
        with ExitStack() as stack:
            for lease in self._files:
                stack.enter_context(lease.inherit_for_exec())
            yield

    def reserve(self) -> None:
        """Keep participating writers out through handoff, crash and repair."""
        if self.job_id is None or not self.exclusive:
            raise ValueError("Only an update job may reserve data maintenance")
        # Starting another package mutation revokes every old startup grant.
        _Reservation(self.job_id, self.roots).save(self.reservation_path)

    def grant_startup(self, participant: str, paths: Iterable[str | Path]) -> DataStartupGrant:
        """Authorize one runtime during a shared, job-owned post-install handoff.

        Must be called inside data_access(paths, job_id=...) after installation
        verification. No exclusive data locks are held while the child starts.
        A live participant retains its own OS lease and cannot be reauthorized.
        """
        if self.job_id is None or self.exclusive:
            raise ValueError("Startup grants require a shared maintenance handoff")
        grant = DataStartupGrant(self.job_id, participant, os.urandom(32).hex())
        scope = _canonical_roots(paths)
        if not scope or not _covered(scope, self.roots):
            raise ValueError("Startup grant exceeds the reviewed data scope")
        current = _reservation(self.reservation_path)
        if current is None or (current.job_id, current.roots) != (self.job_id, self.roots):
            raise ValueError("Data maintenance belongs to a different job or scope")
        if participant not in current.grants and len(current.grants) >= 1024:
            raise ValueError("Too many maintenance startup participants")
        try:
            with file_access(self.reservation_path.parent / f"startup-{participant}.lock", exclusive=True):
                current.grants[participant] = grant.digest, scope
                current.save(self.reservation_path)
        except BlockingIOError as exc:
            raise InstallationBusyError("This maintenance startup participant is still running") from exc
        return grant

    def release_reservation(self) -> None:
        """Clear only this job's reservation after verification or safe cancellation."""
        if self.job_id is None:
            raise ValueError("Only an update job may release data maintenance")
        current = _reservation(self.reservation_path)
        if current is None:
            return
        if (current.job_id, current.roots) != (self.job_id, self.roots):
            raise ValueError("Data maintenance belongs to a different job or scope")
        # Atomic replacement also flushes the directory; a crash cannot lose an
        # unsynced unlink and resurrect an apparently cleared reservation.
        atomic_write_lines(self.reservation_path, ["null"])

    def grant_profile_startup(self, participant: str, *, home: Path, data_dir: Path,
                              config: Path, workspace: Path,
                              previous_version: str | None = None) -> DataStartupGrant:
        """按已备份的清单授权，兼容上一版的固定范围。"""
        if self.job_id is None:
            raise ValueError("Only an update job may grant profile startup")
        paths = profile_data_paths(home=home, data_dir=data_dir, config=config, workspace=workspace)
        delivery = (data_dir / "delivery").absolute()
        if not _covered(_canonical_roots((delivery,)), self.roots):
            paths = tuple(path for path in paths if path != delivery)
        if previous_version == _XM5_VERSION and not _covered(_canonical_roots(paths), self.roots):
            legacy = _xm5_profile_data_paths(home, data_dir, config, workspace)
            if _covered(_canonical_roots(legacy), self.roots) and _is_xm5_reservation(workspace, self.roots):
                _require_legacy_handoff_extras(
                    workspace,
                    _additional_paths(paths, legacy),
                    job_id=self.job_id,
                    participant=participant,
                )
                return self.grant_startup(participant, legacy)
        return self.grant_startup(participant, paths)


def _canonical_roots(paths: Iterable[str | Path]) -> tuple[str, ...]:
    roots: set[str] = set()
    for raw in paths:
        path = Path(raw)
        if not path.is_absolute():
            raise ValueError("Data stores must use absolute paths")
        roots.add(str(path.resolve()).casefold())
    return tuple(sorted(roots))


def _bot_workspace_paths(workspace: Path) -> tuple[Path, ...]:
    """列出 Bot 存储和本次迁移会移动的额外来源。"""
    try:
        from nanobot.bots import BotRegistry
        from nanobot.bots.migration import workspace_migration_sources
    except ModuleNotFoundError as exc:
        if exc.name == "nanobot.bots":
            return ()
        raise
    migration_sources = workspace_migration_sources(workspace)
    registry = BotRegistry(workspace)
    return tuple(
        registry.bot_dir(profile.id)
        for profile in registry.list(include_deleted=True)
    ) + migration_sources


def _xm5_profile_data_paths(home: Path, data_dir: Path, config: Path, workspace: Path) -> tuple[Path, ...]:
    """v0.4.2-xm.5 已发布 updater 的精确清单，包含 delivery。"""
    return tuple(path.absolute() for path in (
        config, home / "history" / "cli_history", home / "sessions",
        *(data_dir / name for name in _XM5_DATA_STORES),
        *(workspace / name for name in _XM5_WORKSPACE_STORES),
    ))


def _additional_paths(paths: tuple[Path, ...], grant_paths: tuple[Path, ...]) -> tuple[Path, ...]:
    return tuple(path for path in paths if path not in grant_paths)


def _is_xm5_reservation(workspace: Path, roots: tuple[str, ...]) -> bool:
    # 新版如果已备份这些路径，不能把不完整的新版 grant 当成旧清单使用。
    return not any(
        _covered((path,), roots)
        for path in _canonical_roots((workspace / name).absolute() for name in _BOT_LAYOUT_STORES)
    )


def startup_grant_requires_legacy_workspace(
    grant: DataStartupGrant,
    *,
    home: Path,
    data_dir: Path,
    config: Path,
    workspace: Path,
    previous_version: str | None = None,
) -> bool:
    """Recognize the exact xm.5 frozen scope without extending that grant."""
    if previous_version != _XM5_VERSION:
        return False
    paths = profile_data_paths(home=home, data_dir=data_dir, config=config, workspace=workspace)
    legacy = _xm5_profile_data_paths(home, data_dir, config, workspace)
    pending = _reservation(Path.home() / ".nanobot/updates/data-locks/maintenance.json")
    if pending is None or pending.job_id != grant.job_id:
        return False
    if _covered(_canonical_roots(paths), pending.roots):
        return False
    authorized = pending.grants.get(grant.participant)
    return (
        authorized == (grant.digest, _canonical_roots(legacy))
        and _covered(_canonical_roots(legacy), pending.roots)
        and _is_xm5_reservation(workspace, pending.roots)
    )


def _path_key(path: Path) -> str:
    return os.path.normcase(str(Path(path).absolute()))


def legacy_handoff_previous_job_restored(
    workspace: Path,
    *,
    job_id: str,
    participant: str,
) -> bool:
    """Prove that the prior migration owner terminally restored the original service."""
    from nanobot.installation_lock import installation_state_dir
    from nanobot.update_plan import UpdatePlan
    from nanobot.update_worker import JobStatus, Phase, WorkerSpec, read_record

    try:
        directory = installation_state_dir() / "jobs" / job_id
        status = JobStatus.read(directory)
        if status.phase is not Phase.RESTORED or not status.mutation_started:
            return False
        restoration = read_record(directory / "restoration.json")
        if restoration != {"plan_id": job_id, "state": "restarting"}:
            return False
        spec = WorkerSpec.read(directory)
        plan = UpdatePlan.model_validate_json((directory / "plan.json").read_bytes())
        if (plan.id != job_id
                or tuple(plan.restart_profiles) != spec.restart_profiles
                or participant not in spec.restart_profiles):
            return False
        selected = next(
            (item.receipt for item in plan.profiles if item.receipt.id == participant),
            None,
        )
        if selected is None:
            return False
        activation = read_record(directory / "activation.json")
        identity = activation.get(participant)
        if (activation.get("plan_id") != spec.plan_id
                or not isinstance(identity, dict)
                or identity.get("instance_id") != selected.id
                or identity.get("version") != selected.version
                or selected.version != spec.baseline.app_version
                or not isinstance(identity.get("run_id"), str)
                or not identity["run_id"]):
            return False
        return (
            Path(selected.workspace).resolve(strict=False)
            == Path(workspace).resolve(strict=False)
        )
    except (KeyError, OSError, ValueError):
        return False


def _require_legacy_handoff_extras(
    workspace: Path,
    paths: Iterable[Path],
    *,
    job_id: str,
    participant: str,
) -> None:
    """Allow old migration sources and staging owned by this handoff or a restored predecessor."""
    from nanobot.bots.migration import (
        BotMigrationError,
        legacy_handoff_marker_state,
        workspace_migration_sources,
    )

    agents_dir = workspace / ".agents"
    default_dir = workspace / "default"
    marker_state: str | None = None
    if os.path.lexists(agents_dir) or os.path.lexists(default_dir):
        try:
            marker_state = legacy_handoff_marker_state(
                workspace, job_id=job_id, participant=participant,
            )
        except BotMigrationError as exc:
            raise InstallationBusyError(str(exc)) from exc
        if marker_state is None:
            raise InstallationBusyError(
                "The previous updater did not back up an existing .agents or default workspace; "
                "it was not created by this handoff. "
                "review it before upgrading."
            )

    source_paths = {
        _path_key(path)
        for path in (*workspace_migration_sources(workspace), workspace / "prompts")
    }
    layout_paths = {_path_key(agents_dir), _path_key(default_dir)}
    for path in paths:
        key = _path_key(path)
        if key in source_paths or key in layout_paths:
            continue
        raise InstallationBusyError(
            "The previous updater left a workspace path outside this handoff's reviewed migration sources; "
            "review it before upgrading."
        )


def profile_data_paths(
    *,
    home: Path,
    data_dir: Path,
    config: Path,
    workspace: Path,
    bot_dirs: Iterable[str | Path] = (),
) -> tuple[Path, ...]:
    """One inventory of stores and pending migration sources for leases and backups.

    Keep store symlinks visible here: backup must reject them, not silently expand
    its read scope. Lease identity alone resolves aliases so runtimes cannot race.
    CLI/config workspace paths may be relative; bind them to this runtime's cwd
    without following symlinks before passing the inventory to strict leases.
    """
    return tuple(dict.fromkeys((
        *_xm5_profile_data_paths(home, data_dir, config, workspace),
        *((workspace / name).absolute() for name in _BOT_LAYOUT_STORES),
        *(path.absolute() for path in _bot_workspace_paths(workspace)),
        *(Path(path).absolute() for path in bot_dirs),
    )))


@contextmanager
def profile_data_access(
    *,
    home: Path,
    data_dir: Path,
    config: Path,
    workspace: Path,
    grant: DataStartupGrant | None = None,
    bot_dirs: Iterable[str | Path] = (),
) -> Generator[None]:
    """旧 grant 保持精确匹配；未备份的新路径只能在额外租约下从零创建。"""
    paths = profile_data_paths(
        home=home,
        data_dir=data_dir,
        config=config,
        workspace=workspace,
        bot_dirs=bot_dirs,
    )
    delivery = (data_dir / "delivery").absolute()
    if grant is not None:
        pending = _reservation(Path.home() / ".nanobot/updates/data-locks/maintenance.json")
        if pending is not None and pending.job_id == grant.job_id:
            authorized = pending.grants.get(grant.participant)
            before_delivery = tuple(path for path in paths if path != delivery)
            if authorized == (grant.digest, _canonical_roots(before_delivery)):
                # delivery 在放行前不打开数据库，仍按原协议单独租用。
                with data_access(before_delivery, grant=grant), data_access((delivery,)):
                    yield
                return
            legacy = _xm5_profile_data_paths(home, data_dir, config, workspace)
            if (authorized == (grant.digest, _canonical_roots(legacy))
                    and _is_xm5_reservation(workspace, pending.roots)):
                extra = _additional_paths(paths, legacy)
                with data_access(legacy, grant=grant), data_access(extra):
                    _require_legacy_handoff_extras(
                        workspace,
                        extra,
                        job_id=grant.job_id,
                        participant=grant.participant,
                    )
                    yield
                return
    with data_access(paths, grant=grant):
        yield


def finish_data_handoff(paths: Iterable[str | Path], *, job_id: str) -> None:
    """Finish cleanup of a durably verified handoff, including after a crash.

    Unlike starting a handoff this can find its reservation already cleared.
    Caller must have persisted verified runtime success. The owner lock and
    exact job/scope check prevent clearing another maintenance reservation;
    running children keep their own data leases throughout this cleanup.
    """
    roots = _canonical_roots(paths)
    if not roots or str(UUID(job_id)) != job_id:
        raise ValueError("Data handoff completion requires its original identity and scope")
    directory = Path.home() / ".nanobot" / "updates" / "data-locks"
    with file_access(directory / "maintenance.lock", exclusive=True):
        DataLease(roots, directory / "maintenance.json", job_id, False).release_reservation()


def require_no_pending_data_update() -> None:
    """Reject a known unfinished transaction before stopping another gateway.

    This is an early check, not a maintenance grant. The worker must still obtain
    exclusive installation/data leases and validate the reservation after shutdown.
    """
    directory = Path.home() / ".nanobot" / "updates" / "data-locks"
    try:
        with file_access(directory / "maintenance.lock", exclusive=True):
            if _reservation(directory / "maintenance.json") is not None:
                raise InstallationBusyError("Another data update is unfinished; recover it before stopping this gateway")
    except BlockingIOError as exc:
        raise InstallationBusyError("Another data update is active; this gateway was not stopped") from exc


@contextmanager
def data_access(paths: Iterable[str | Path], *, updating: bool = False,
                job_id: str | None = None, grant: DataStartupGrant | None = None) -> Generator[DataLease]:
    """Refuse overlapping live writers/maintenance without waiting or killing them.

    Writers claim roots in one namespace and ancestors in the other; maintenance
    does the reverse, exclusively. Neither a parent nor a child store can bypass
    the other's lease. Disjoint runtime data stays available; maintenance jobs in
    this account serialize deliberately rather than require a live lock registry.
    Leases are nonblocking, ordered and released together after partial failure.
    An exclusive job may reserve its roots across process handoff. Only that same
    job and exact scope can resume maintenance; a crash does not lift the fence.

    After verifying package files, the owner may use shared access with job_id to
    grant restricted child startup. The owner retains the maintenance lock, while
    each granted child holds its own shared data and exclusive participant leases.
    Only the owner releases the reservation after runtime verification; context
    exit never clears it. A grant permits data initialization, not normal work.
    """
    canonical = _canonical_roots(paths)
    roots = set(map(Path, canonical))
    if job_id is not None and (not roots or str(UUID(job_id)) != job_id):
        raise ValueError("Data maintenance requires a canonical job identity")
    if grant is not None and (updating or job_id is not None):
        raise ValueError("A startup participant cannot act as the maintenance owner")
    leases: set[tuple[str, str]] = set()
    for path in roots:
        requested, ancestors = (path,), (path, *path.parents)
        for namespace, items in (
            ("writers", requested if updating else ancestors),
            ("maintenance", ancestors if updating else requested),
        ):
            for item in items:
                # Conservatively merge case aliases, including on macOS volumes
                # where normcase alone does not normalize path identity.
                leases.add((namespace, str(item).casefold()))
    directory = Path.home() / ".nanobot" / "updates" / "data-locks"
    with ExitStack() as stack:
        held: list[FileLease] = []
        try:
            if updating or job_id is not None:
                # One reservation per account, including Windows stores on
                # different drives that have no shared filesystem ancestor.
                held.append(stack.enter_context(file_access(directory / "maintenance.lock", exclusive=True)))
            if grant is not None:
                held.append(stack.enter_context(file_access(directory / f"startup-{grant.participant}.lock", exclusive=True)))
            for namespace, key in sorted(leases):
                name = hashlib.sha256(os.fsencode(key)).hexdigest()
                held.append(stack.enter_context(file_access(directory / f"{namespace}-{name}.lock", exclusive=updating)))
        except BlockingIOError as exc:
            raise InstallationBusyError(
                "Nanobot data is in use by another runtime or update. Stop its writers "
                "before retrying; no data lease was granted."
            ) from exc
        path = directory / "maintenance.json"
        pending = _reservation(path)
        if pending is None and (grant is not None or (job_id is not None and not updating)):
            raise InstallationBusyError("Data maintenance handoff is no longer reserved")
        if pending is not None:
            owner, reserved = pending.job_id, pending.roots
            if updating or job_id is not None:
                if (job_id, canonical) != (owner, reserved):
                    raise InstallationBusyError("Data maintenance belongs to an unfinished update; resume that job first")
            elif grant is not None:
                if grant.job_id != owner or pending.grants.get(grant.participant) != (grant.digest, canonical):
                    raise InstallationBusyError("Startup grant does not match this participant's reserved data scope")
            else:
                requested = set(map(Path, canonical))
                ancestors = {parent for root in requested for parent in (root, *root.parents)}
                if any(root in ancestors or any(parent in requested for parent in root.parents)
                       for root in map(Path, reserved)):
                    raise InstallationBusyError("Nanobot data is reserved by an unfinished update; check its saved job before restarting")
        yield DataLease(canonical, path, job_id, updating, tuple(held))
