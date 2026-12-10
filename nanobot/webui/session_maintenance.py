"""Automatic WebUI session archiving and user-confirmed expiry cleanup.

The gateway owns every write in this module. Automatic archival only adds
``auto`` archive records; expiry offers candidates for review and deletes only
the keys the user confirmed after revalidating them inside the session owner's
transaction.
"""

from __future__ import annotations

import asyncio
import threading
import time
from collections import deque
from collections.abc import Awaitable, Callable, Mapping, Sequence
from contextlib import AbstractContextManager, nullcontext
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import TYPE_CHECKING, Any, cast

from loguru import logger

from nanobot.session.automation_turns import is_automation_history_message
from nanobot.session.conversation import ConversationTree, MessageNode
from nanobot.session.display_history import HistoryReader
from nanobot.session.history_visibility import is_hidden_history_message
from nanobot.session.manager import message_preview_text
from nanobot.session.sqlite_store import (
    ARCHIVE_SOURCE_AUTO,
    ArchiveExpectation,
    SessionConflictError,
)
from nanobot.session.summary import is_summary_checkpoint
from nanobot.session.webui_turns import latest_live_websocket_turn
from nanobot.webui.session_identity import (
    WEBUI_SESSION_STORAGE_PREFIX,
    is_valid_webui_chat_id,
    is_webui_session_key,
    webui_chat_id,
    webui_session_key,
)
from nanobot.webui.sidebar_state import (
    WebUISidebarState,
    ensure_webui_archives_imported,
    read_webui_sidebar_state,
)

if TYPE_CHECKING:
    from nanobot.agent.subagent import SubagentManager
    from nanobot.attachments.service import AttachmentService
    from nanobot.config.schema import SessionMaintenanceConfig
    from nanobot.session.manager import SessionManager
    from nanobot.webui.automation_routes import WebUIAutomationRoutes
    from nanobot.webui.settings_services import WebUISettingsServices

CLEANUP_STORAGE_KEY = "session_cleanup_batch"
CHECK_INTERVAL_SECONDS = 15 * 60
PREVIEW_TURNS = 3
PREVIEW_CHARS = 400
MAX_VIEW_PANES = 4
_INVALID_COMPLETION_OUTCOMES = frozenset({
    "failed", "error", "cancelled", "canceled", "interrupted",
})


def maintenance_batch_id(now: datetime | None = None) -> str:
    """Return the UTC Monday that identifies this cleanup batch."""
    current = now.astimezone(timezone.utc) if now is not None else datetime.now(timezone.utc)
    monday = current - timedelta(days=current.weekday())
    return monday.date().isoformat()


def _timestamp(value: object) -> float:
    if not isinstance(value, str) or not value:
        return 0.0
    try:
        return datetime.fromisoformat(value).timestamp()
    except (ValueError, OverflowError, OSError):
        return 0.0


class WebUISessionViews:
    """The union of chat views each authenticated connection currently shows."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._views: dict[object, tuple[str, ...]] = {}

    def replace(self, owner: object, chat_ids: Sequence[str]) -> None:
        cleaned = list(dict.fromkeys(chat_ids))
        if len(cleaned) > MAX_VIEW_PANES:
            raise ValueError("too many open chat views")
        if any(not is_valid_webui_chat_id(chat_id) for chat_id in cleaned):
            raise ValueError("invalid chat view")
        with self._lock:
            if cleaned:
                self._views[owner] = tuple(cleaned)
            else:
                self._views.pop(owner, None)

    def release(self, owner: object) -> None:
        with self._lock:
            self._views.pop(owner, None)

    def open_chat_ids(self) -> frozenset[str]:
        with self._lock:
            return frozenset(chat_id for view in self._views.values() for chat_id in view)

    def open_session_keys(self) -> frozenset[str]:
        return frozenset(webui_session_key(chat_id) for chat_id in self.open_chat_ids())


@dataclass(frozen=True)
class _SessionRow:
    key: str
    chat_id: str
    title: str
    metadata: Mapping[str, Any]
    activity_at: float
    unarchived_at: float
    # Raw activity and unarchive inputs, compared again when an automatic
    # archive writes so a session that just became active is skipped.
    visible_updated_at: str | None
    updated_at: str | None
    history_updated_at_ms: int
    unarchived_raw: str | None


@dataclass(frozen=True)
class CleanupCandidate:
    key: str
    chat_id: str
    title: str
    turns: int
    activity_at: float
    archived_at: float
    archived_at_iso: str
    generation: str
    history_revision: int
    archive: tuple[str, str]


@dataclass(frozen=True)
class ProjectedTurn:
    question: str
    answer: str
    attachments: bool
    truncated: bool


def _activity_at(row: Mapping[str, Any]) -> float:
    """Mirror the sidebar list's visible-activity algorithm."""
    visible = _timestamp(row.get("visible_updated_at"))
    raw_history = row.get("history_updated_at_ms")
    history = (
        float(raw_history) / 1000
        if isinstance(raw_history, (int, float)) and not isinstance(raw_history, bool) and raw_history > 0
        else 0.0
    )
    candidates = [value for value in (visible, history) if value > 0]
    return max(candidates) if candidates else _timestamp(row.get("updated_at"))


def _is_real_user_input(record: Mapping[str, Any]) -> bool:
    if record.get("side_channel") is True:
        return False
    if isinstance(record.get("session_message"), Mapping):
        # Session-to-session delivery is an internal input, not a user turn.
        return False
    if is_automation_history_message(record):
        return False
    return not (
        record.get("_command")
        or is_hidden_history_message(dict(record))
        or is_summary_checkpoint(dict(record))
    )


def _final_answer(
    tree: ConversationTree, nodes: Sequence[MessageNode],
) -> tuple[str, bool, str | None] | None:
    """Return the visible selected answer, its media flag, and its turn ID.

    A retried reply is a new version node with its own ``turn_id``; completion
    facts belong to that selected version, not to the original user turn.
    """
    for node in reversed(nodes):
        if not node.visible or node.role not in {"assistant", "delivery"}:
            continue
        for record_id in reversed(node.record_ids):
            record = tree.record(record_id)
            if record.get("role") not in {"assistant", "delivery"}:
                continue
            if record.get("tool_calls"):
                continue
            text = message_preview_text(record).strip()
            media = record.get("media")
            has_media = isinstance(media, list) and len(cast(list[object], media)) > 0
            if text or has_media:
                return text, has_media, node.turn_id
    return None


def _preview_text(text: str) -> tuple[str, bool]:
    if len(text) <= PREVIEW_CHARS:
        return text, False
    return text[:PREVIEW_CHARS].rstrip() + "…", True


def _project_completed_turns(
    reader: HistoryReader,
    tree: ConversationTree,
    *,
    max_count: int | None,
    preview_turns: int = PREVIEW_TURNS,
) -> tuple[int, list[ProjectedTurn]]:
    """Count real user turns with a finished answer on the selected path."""
    completions = reader.completion_states()
    tail_open = bool(reader.open_tail_sequences())

    groups: list[tuple[MessageNode, list[MessageNode]]] = []
    for node in tree.selected_path():
        if node.role == "user" and node.visible:
            groups.append((node, []))
        elif groups:
            groups[-1][1].append(node)

    count = 0
    recent: deque[ProjectedTurn] = deque(maxlen=max(1, preview_turns))
    for index, (user_node, answer_nodes) in enumerate(groups):
        if max_count is not None and count >= max_count:
            break
        record = tree.record(user_node.record_ids[0]) if user_node.record_ids else {}
        if not _is_real_user_input(record):
            continue
        answer = _final_answer(tree, answer_nodes)
        if answer is None:
            continue
        answer_text, answer_media, turn_id = answer
        if turn_id is not None and turn_id in completions:
            if not completions[turn_id]:
                continue
        elif tail_open and index == len(groups) - 1:
            # No decision marker for the unfinished tail: never infer a legacy success.
            continue
        count += 1
        if preview_turns:
            question_text, question_cut = _preview_text(message_preview_text(record).strip())
            answer_preview, answer_cut = _preview_text(answer_text)
            recent.append(ProjectedTurn(
                question=question_text,
                answer=answer_preview,
                attachments=bool(user_node.attachment_ids) or answer_media or bool(record.get("media")),
                truncated=question_cut or answer_cut,
            ))
    return count, list(recent)


class SessionMaintenanceService:
    """Gateway-owned candidate calculation, batch state, and confirmed deletion."""

    def __init__(
        self,
        *,
        settings: WebUISettingsServices | None,
        session_manager: SessionManager | None,
        sidebar_state: WebUISidebarState,
        session_views: WebUISessionViews,
        automation_routes: WebUIAutomationRoutes | None,
        attachments: AttachmentService | None = None,
        subagent_manager: SubagentManager | None = None,
        log: Any = logger,
    ) -> None:
        self._settings = settings
        self._manager = session_manager
        self._sidebar = sidebar_state
        self._views = session_views
        self._automations = automation_routes
        self._attachments = attachments
        self._subagents = subagent_manager
        self._log = log
        self._signal: tuple[str, bool, tuple[str, ...]] | None = None
        # Batch skips published for the delete transaction. It runs on the
        # session write thread, after the batch snapshot used to build the
        # request, so the current exclusions must be readable from there.
        self._batch_skips: tuple[str, frozenset[str]] | None = None

    @property
    def _state(self) -> Any:
        assert self._manager is not None
        return self._manager.state

    def _settings_values(self) -> SessionMaintenanceConfig | None:
        if self._settings is None:
            return None
        try:
            return self._settings.config.load().gateway.session_maintenance
        except Exception:
            self._log.warning("session maintenance settings are unavailable")
            return None

    def _require_settings(self) -> SessionMaintenanceConfig:
        settings = self._settings_values()
        if settings is None:
            raise RuntimeError("session maintenance settings are unavailable")
        return settings

    @staticmethod
    def _batch_skipped(record: Mapping[str, Any] | None, batch_id: str) -> set[str]:
        if record is None or record.get("batch_id") != batch_id:
            return set()
        raw = record.get("skipped")
        if not isinstance(raw, list):
            return set()
        return {item for item in cast(list[object], raw) if isinstance(item, str) and item}

    async def _rows(self) -> tuple[list[_SessionRow], dict[str, tuple[str, str]], str | None]:
        snapshot = await self._state.maintenance_snapshot()
        preferences = await asyncio.to_thread(read_webui_sidebar_state)
        titles = preferences.get("title_overrides")
        title_overrides: Mapping[str, object] = (
            cast(Mapping[str, object], titles) if isinstance(titles, dict) else {}
        )
        manager = self._manager
        assert manager is not None
        rows: list[_SessionRow] = []
        for row in cast(list[dict[str, Any]], snapshot["sessions"]):
            key = cast(str, row["key"])
            chat_id = webui_chat_id(key)
            if not is_webui_session_key(key) or chat_id is None:
                continue
            metadata = row.get("metadata")
            if not isinstance(metadata, dict):
                continue
            if not manager.types.public_history(cast(dict[str, Any], metadata)):
                continue
            title = title_overrides.get(key)
            if not isinstance(title, str):
                raw_title = row.get("title")
                title = raw_title if isinstance(raw_title, str) else ""
            visible = row.get("visible_updated_at")
            updated = row.get("updated_at")
            millis = row.get("history_updated_at_ms")
            unarchived = row.get("unarchived_at")
            rows.append(_SessionRow(
                key=key,
                chat_id=chat_id,
                title=title,
                metadata=cast(dict[str, Any], metadata),
                activity_at=_activity_at(row),
                unarchived_at=_timestamp(unarchived),
                visible_updated_at=visible if isinstance(visible, str) else None,
                updated_at=updated if isinstance(updated, str) else None,
                history_updated_at_ms=(
                    millis if isinstance(millis, int) and not isinstance(millis, bool) else 0
                ),
                unarchived_raw=unarchived if isinstance(unarchived, str) else None,
            ))
        return rows, cast(dict[str, tuple[str, str]], snapshot["archives"]), cast(str | None, snapshot["cleanup"])

    async def _protected_keys(self) -> set[str]:
        if self._manager is None:
            return set()
        journaled = await self._state.recovery_candidates(WEBUI_SESSION_STORAGE_PREFIX)
        protected = {key for key, _ in journaled}
        protected.update(self._views.open_session_keys())
        preferences = await asyncio.to_thread(read_webui_sidebar_state)
        pinned = preferences.get("pinned_keys")
        if isinstance(pinned, list):
            protected.update(
                item for item in cast(list[object], pinned) if isinstance(item, str)
            )
        return protected

    def _is_active(self, row: _SessionRow) -> bool:
        if latest_live_websocket_turn(row.chat_id) is not None:
            return True
        if self._subagents is not None and self._subagents.get_running_count_by_session(row.key) > 0:
            return True
        return False

    def _has_automations(self, key: str) -> bool:
        if self._automations is None:
            return False
        cron = self._automations.cron_service
        if cron is not None and cron.list_bound_cron_jobs_for_session(key, include_disabled=True):
            return True
        # 候选扫描不等待触发器文件锁；锁忙时也按受保护处理。
        with self._delete_protection_guard(key) as protected:
            return protected

    async def _delete_blocked(self, key: str) -> bool:
        """Recheck protections the synchronous delete predicate cannot read.

        Journals live in the session store and subagent tasks belong to the
        gateway loop, so they are re-checked here before the loop queues each
        delete. Pane, pin, cron-binding, local-trigger, and live-turn
        protections are re-read inside the delete transaction itself.
        """
        if (
            self._subagents is not None
            and self._subagents.get_running_count_by_session(key) > 0
        ):
            return True
        journaled = await self._state.recovery_candidates(WEBUI_SESSION_STORAGE_PREFIX)
        if any(candidate == key for candidate, _ in journaled):
            return True
        return False

    def _delete_protected(self, key: str) -> bool:
        """Protection predicate the delete transaction evaluates while committing.

        Reading this before queueing the delete left a window in which another
        client could open or pin the session, or bind an automation to it, and
        the delete still committed. The store calls this inside its write
        transaction, so any such change that already reached the gateway wins.
        Cron bindings come from the scheduler's published snapshot: listing jobs
        here would reload and could replace the store job creation is using.
        The trigger guard has already re-read bindings without waiting and
        holds their file lock through commit. Read pinned state next, then
        sample the in-memory protections.
        """
        pinned = read_webui_sidebar_state().get("pinned_keys")
        if isinstance(pinned, list) and key in cast(list[object], pinned):
            return True
        if self._automations is not None and self._automations.has_cron_binding(key):
            return True
        if key in self._views.open_session_keys():
            return True
        chat_id = webui_chat_id(key)
        return chat_id is not None and latest_live_websocket_turn(chat_id) is not None

    def _delete_protection_guard(self, key: str) -> AbstractContextManager[bool]:
        if self._automations is None:
            return nullcontext(False)
        return self._automations.session_delete_protection(key)

    def _archive_protected(self, key: str) -> bool:
        """Recheck pane and live-turn protections while an automatic archive commits."""
        if key in self._views.open_session_keys():
            return True
        chat_id = webui_chat_id(key)
        return chat_id is not None and latest_live_websocket_turn(chat_id) is not None

    async def _evaluate_turns(
        self, key: str, *, max_count: int | None, preview_turns: int = 0,
    ) -> tuple[int, list[ProjectedTurn], str, int] | None:
        def project(reader: HistoryReader, tree: ConversationTree) -> tuple[int, list[ProjectedTurn], str, int]:
            revision = reader.revision
            if revision is None:
                return 0, [], "", -1
            count, preview = _project_completed_turns(
                reader, tree, max_count=max_count, preview_turns=preview_turns,
            )
            return count, preview, revision[0], revision[1]

        return await self._state.project_maintenance_turns(key, project)

    async def archive_due(self) -> list[str]:
        """Archive short sessions idle beyond the configured window."""
        settings = self._settings_values()
        if settings is None or not settings.auto_archive or self._manager is None:
            return []
        rows, archives, _ = await self._rows()
        now = time.time()
        threshold = settings.idle_minutes * 60
        protected = await self._protected_keys()
        scanned: list[tuple[str, str, int]] = []
        for row in rows:
            if row.key in archives or row.key in protected or self._is_active(row):
                continue
            started = max(row.activity_at, row.unarchived_at)
            if not started or now - started <= threshold:
                continue
            evaluated = await self._evaluate_turns(row.key, max_count=settings.max_turns + 1)
            if evaluated is None:
                continue
            turns, _, generation, revision = evaluated
            if not 1 <= turns <= settings.max_turns:
                continue
            scanned.append((row.key, generation, revision))
        if not scanned:
            return []
        # Recheck every scan result against the freshest snapshot right before
        # writing: another session may have gained activity while this pass ran.
        protected = await self._protected_keys()
        latest_rows, latest_archives, _ = await self._rows()
        latest = {row.key: row for row in latest_rows}
        now = time.time()
        targets: dict[str, ArchiveExpectation] = {}
        for key, generation, revision in scanned:
            row = latest.get(key)
            if (
                row is None or key in protected or key in latest_archives
                or self._is_active(row)
            ):
                continue
            started = max(row.activity_at, row.unarchived_at)
            if not started or now - started <= threshold:
                continue
            evaluated = await self._evaluate_turns(key, max_count=settings.max_turns + 1)
            if evaluated is None:
                continue
            turns, _, current_generation, current_revision = evaluated
            if (
                current_generation != generation or current_revision != revision
                or not 1 <= turns <= settings.max_turns
            ):
                continue
            # The write runs after this loop, so carry the reviewed activity and
            # history versions into it: another session's scan or a new reply can
            # still land in between.
            targets[key] = ArchiveExpectation(
                generation=current_generation,
                history_revision=current_revision,
                visible_updated_at=row.visible_updated_at,
                updated_at=row.updated_at,
                history_updated_at_ms=row.history_updated_at_ms,
                unarchived_at=row.unarchived_raw,
            )
        if not targets:
            return []
        # The write still waits for other scans and the sidebar lock, and an
        # opened pane changes nothing the snapshots carry, so re-exclude panes
        # inside the archive transaction as well.
        archived = await self._sidebar.archive_automatically(
            list(targets), expected=targets, protected=self._archive_protected,
        )
        added = [key for key in targets if key in set(archived)]
        return added

    async def _cleanup_candidates(
        self, settings: SessionMaintenanceConfig, batch_id: str,
    ) -> tuple[list[CleanupCandidate], dict[str, Any] | None]:
        if self._manager is None or not (settings.auto_archive and settings.cleanup_notice):
            return [], None
        rows, archives, cleanup_raw = await self._rows()
        record = _decode_batch(cleanup_raw)
        skipped = self._batch_skipped(record, batch_id)
        protected = await self._protected_keys()
        now = time.time()
        threshold = settings.cleanup_after_days * 24 * 60 * 60
        candidates: list[CleanupCandidate] = []
        for row in rows:
            archive = archives.get(row.key)
            if archive is None or archive[1] != ARCHIVE_SOURCE_AUTO:
                continue
            if row.key in skipped or row.key in protected or self._is_active(row):
                continue
            if self._has_automations(row.key):
                continue
            archived_at = _timestamp(archive[0])
            started = max(archived_at, row.activity_at)
            if not started or now - started < threshold:
                continue
            evaluated = await self._evaluate_turns(row.key, max_count=settings.max_turns + 1)
            if evaluated is None:
                continue
            turns = evaluated[0]
            if not 1 <= turns <= settings.max_turns:
                continue
            candidates.append(CleanupCandidate(
                key=row.key,
                chat_id=row.chat_id,
                title=row.title,
                turns=turns,
                activity_at=row.activity_at,
                archived_at=archived_at,
                archived_at_iso=archive[0],
                generation=evaluated[2],
                history_revision=evaluated[3],
                archive=archive,
            ))
        candidates.sort(key=lambda item: item.archived_at)
        return candidates, record

    def _payload(
        self, settings: SessionMaintenanceConfig | None, batch_id: str,
        record: Mapping[str, Any] | None, candidates: Sequence[CleanupCandidate],
    ) -> dict[str, Any]:
        enabled = bool(
            settings is not None and settings.auto_archive and settings.cleanup_notice
        )
        return {
            "enabled": enabled,
            "batch_id": batch_id,
            "notice_claimed": bool(
                record is not None
                and record.get("batch_id") == batch_id
                and record.get("notified") is True
            ),
            "candidate_count": len(candidates),
            "candidates": [
                {
                    "key": item.key,
                    "title": item.title,
                    "turns": item.turns,
                    "activity_at": _iso(item.activity_at),
                    "archived_at": _iso(item.archived_at),
                }
                for item in candidates
            ],
        }

    async def cleanup_payload(self) -> dict[str, Any]:
        settings = self._settings_values()
        batch_id = maintenance_batch_id()
        if settings is None:
            return self._payload(None, batch_id, None, [])
        candidates, record = await self._cleanup_candidates(settings, batch_id)
        return self._payload(settings, batch_id, record, candidates)

    async def cleanup_preview(self, batch_id: str, key: str) -> dict[str, Any] | None:
        settings = self._require_settings()
        if batch_id != maintenance_batch_id():
            raise SessionConflictError("cleanup batch changed")
        candidates, _ = await self._cleanup_candidates(settings, batch_id)
        candidate = next((item for item in candidates if item.key == key), None)
        if candidate is None:
            return None
        evaluated = await self._evaluate_turns(key, max_count=None, preview_turns=PREVIEW_TURNS)
        if evaluated is None:
            return None
        return {
            "key": key,
            "title": candidate.title,
            "batch_id": batch_id,
            "turns": [
                {
                    "question": turn.question,
                    "answer": turn.answer,
                    "attachments": turn.attachments,
                    "truncated": turn.truncated,
                }
                for turn in evaluated[1]
            ],
        }

    async def claim_notice(self, batch_id: str) -> dict[str, Any]:
        settings = self._require_settings()
        if batch_id != maintenance_batch_id():
            raise SessionConflictError("cleanup batch changed")
        candidates, _ = await self._cleanup_candidates(settings, batch_id)
        if not candidates:
            return {"claimed": False, "batch_id": batch_id, "candidate_count": 0}
        claimed = False

        def mutate(current: dict[str, Any] | None) -> dict[str, Any]:
            nonlocal claimed
            if (
                current is not None
                and current.get("batch_id") == batch_id
                and current.get("notified") is True
            ):
                return current
            claimed = True
            return {
                "batch_id": batch_id,
                "notified": True,
                "skipped": sorted(self._batch_skipped(current, batch_id)),
            }

        record = await self._state.mutate_cleanup_batch(
            mutate, storage_key=CLEANUP_STORAGE_KEY,
        )
        return {
            "claimed": claimed,
            "batch_id": batch_id,
            "candidate_count": len(candidates),
            "notice_claimed": bool(record and record.get("notified") is True),
        }

    async def skip(self, batch_id: str, keys: Sequence[str]) -> dict[str, Any]:
        settings = self._require_settings()
        if batch_id != maintenance_batch_id():
            raise SessionConflictError("cleanup batch changed")
        candidates, _ = await self._cleanup_candidates(settings, batch_id)
        available = {item.key for item in candidates}
        requested = [key for key in dict.fromkeys(keys) if key in available]

        def mutate(current: dict[str, Any] | None) -> dict[str, Any]:
            skipped = self._batch_skipped(current, batch_id)
            skipped.update(requested)
            # Publish with the write: a delete transaction queued behind this
            # one must already see the exclusion when it evaluates protections.
            self._batch_skips = (batch_id, frozenset(skipped))
            return {
                "batch_id": batch_id,
                "notified": bool(current and current.get("batch_id") == batch_id and current.get("notified") is True),
                "skipped": sorted(skipped),
            }

        await self._state.mutate_cleanup_batch(mutate, storage_key=CLEANUP_STORAGE_KEY)
        remaining, _ = await self._cleanup_candidates(settings, batch_id)
        return {
            "batch_id": batch_id,
            "skipped": requested,
            "candidate_count": len(remaining),
            "candidates": [
                {
                    "key": item.key,
                    "title": item.title,
                    "turns": item.turns,
                    "activity_at": _iso(item.activity_at),
                    "archived_at": _iso(item.archived_at),
                }
                for item in remaining
            ],
        }

    async def delete(self, batch_id: str, keys: Sequence[str]) -> dict[str, Any]:
        settings = self._require_settings()
        if batch_id != maintenance_batch_id():
            raise SessionConflictError("cleanup batch changed")
        candidates, _ = await self._cleanup_candidates(settings, batch_id)
        by_key = {item.key: item for item in candidates}
        requested = [key for key in dict.fromkeys(keys)]
        deleted: list[str] = []
        skipped: list[str] = []
        failed: list[dict[str, str]] = []
        removed: set[str] = set()

        def protected(key: str) -> bool:
            exclusions = self._batch_skips
            if exclusions is not None and exclusions[0] == batch_id and key in exclusions[1]:
                return True
            return self._delete_protected(key)

        for key in requested:
            candidate = by_key.get(key)
            if candidate is None:
                skipped.append(key)
                continue
            if await self._delete_blocked(key):
                skipped.append(key)
                continue
            try:
                ok, removed_keys = await self._state.delete_with_removed(
                    key,
                    expected_generation=candidate.generation,
                    expected_history_revision=candidate.history_revision,
                    expected_archive=candidate.archive,
                    protected=protected,
                    protection_guard=self._delete_protection_guard,
                )
            except SessionConflictError:
                skipped.append(key)
                continue
            except Exception as exc:
                self._log.exception("Failed to delete archived session {}", key)
                failed.append({"key": key, "message": str(exc)})
                continue
            if ok:
                deleted.append(key)
                removed.update(removed_keys)
            else:
                skipped.append(key)
        attachment_result = None
        if removed and self._attachments is not None:
            try:
                attachment_result = await asyncio.to_thread(
                    self._attachments.reclaim_deleted_sessions, removed,
                )
            except Exception:
                self._log.exception("Failed to reclaim attachments for cleaned sessions")
        remaining, _ = await self._cleanup_candidates(settings, batch_id)
        return {
            "batch_id": batch_id,
            "deleted": deleted,
            "skipped": skipped,
            "failed": failed,
            "candidate_count": len(remaining),
            "attachments": None if attachment_result is None else {
                "deleted": list(attachment_result.deleted),
                "failed": list(attachment_result.failed),
                "freed_bytes": attachment_result.freed_bytes,
            },
        }

    async def dispatch_mutation(self, action: str, payload: Mapping[str, Any]) -> dict[str, Any]:
        batch_id = payload.get("batch_id")
        if not isinstance(batch_id, str) or not batch_id.strip():
            raise ValueError("missing batch_id")
        if action == "session_cleanup.claim_notice":
            return await self.claim_notice(batch_id)
        raw_keys = payload.get("keys")
        if not isinstance(raw_keys, list):
            raise ValueError("invalid cleanup keys")
        raw_list = cast(list[object], raw_keys)
        keys = [
            item.strip() for item in raw_list
            if isinstance(item, str) and item.strip()
        ]
        if len(keys) != len(raw_list):
            raise ValueError("invalid cleanup keys")
        if action == "session_cleanup.skip":
            return await self.skip(batch_id, keys)
        if action == "session_cleanup.delete":
            return await self.delete(batch_id, keys)
        raise ValueError("unknown cleanup action")

    async def run_periodic(
        self,
        stop_event: asyncio.Event,
        broadcast: Callable[..., Awaitable[None]],
    ) -> None:
        """Run once at startup, then every CHECK_INTERVAL_SECONDS until stopped."""
        while not stop_event.is_set():
            try:
                await self._run_check(broadcast)
            except Exception:
                self._log.exception("Session maintenance check failed")
            try:
                await asyncio.wait_for(stop_event.wait(), timeout=CHECK_INTERVAL_SECONDS)
            except TimeoutError:
                pass

    async def _run_check(
        self, broadcast: Callable[..., Awaitable[None]],
    ) -> None:
        settings = self._settings_values()
        if settings is None or self._manager is None:
            return
        if settings.auto_archive:
            await ensure_webui_archives_imported(self._state)
            archived = await self.archive_due()
            if archived:
                try:
                    state = await self._sidebar.read()
                    await broadcast("sidebar_state_updated", state=state)
                except Exception:
                    self._log.exception("Failed to broadcast automatic archives")
        # The signal carries the enabled switches as well: pausing cleanup must
        # reach an open page so it clears its candidates and disables deletion.
        enabled = settings.auto_archive and settings.cleanup_notice
        batch_id = maintenance_batch_id()
        candidates, _ = await self._cleanup_candidates(settings, batch_id)
        # Compare the key set, not just the count: one candidate leaving and
        # another joining keeps the count but still needs a page refresh.
        signal = (batch_id, enabled, tuple(sorted(item.key for item in candidates)))
        if signal != self._signal:
            self._signal = signal
            await broadcast(
                "session_cleanup_updated",
                batch_id=batch_id,
                candidate_count=len(candidates),
            )


def _decode_batch(raw: str | None) -> dict[str, Any] | None:
    if raw is None:
        return None
    import json

    try:
        parsed: object = json.loads(raw)
    except ValueError:
        return None
    return cast(dict[str, Any], parsed) if isinstance(parsed, dict) else None


def _iso(timestamp: float) -> str:
    return datetime.fromtimestamp(timestamp).isoformat() if timestamp > 0 else ""
