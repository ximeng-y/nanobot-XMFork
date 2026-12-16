"""Pure message-tree types and path operations for persisted conversations."""

from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
from copy import deepcopy
from dataclasses import dataclass, field, replace
from datetime import datetime
from typing import Any, Literal, cast
from uuid import uuid4

from nanobot.runtime_context import public_history_message
from nanobot.session.history_visibility import HIDDEN_HISTORY_META, is_hidden_history_message
from nanobot.session.message_content import message_text
from nanobot.session.summary import SUMMARY_CONTINUATION_TEXT, is_summary_checkpoint

ConversationRole = Literal["user", "assistant", "delivery", "internal"]

CONVERSATION_REPLAY_NODE_META = "_conversation_replay_node_id"
CONVERSATION_REQUEST_DESCRIPTOR_META = "_conversation_request_descriptor"
CONVERSATION_OPERATION_META = "_conversation_operation"
CONVERSATION_NODE_META = "_conversation_node_id"

# Request descriptors are deliberately allowlisted. Provider objects and
# request headers contain credentials and must never enter conversation state.
_REQUEST_KEYS = frozenset({
    "provider",
    "model",
    "preset",
    "model_options",
    "generation",
    "context_window",
    "entry_point",
    "intent",
    "quoted_context",
    "channel",
    "cli_apps",
    "skills",
    "mcp_servers",
    "mcp_presets",
    "session_mentions",
    "bot_id",
    "bot_name_snapshot",
    "workspace_scope",
})
_SECRET_KEY_MARKERS = frozenset({
    "authorization",
    "api_key",
    "credential",
    "password",
    "secret",
    "signature",
    "token",
})
_GENERATION_KEYS = frozenset({"temperature", "max_tokens", "reasoning_effort"})


def new_conversation_id() -> str:
    return uuid4().hex


def sanitize_request_descriptor(values: Mapping[str, Any] | None) -> dict[str, Any]:
    """Keep only non-secret request choices needed to reproduce an original turn."""
    if not values:
        return {}
    return {
        key: (
            {
                name: values[key][name]
                for name in _GENERATION_KEYS
                if name in values[key]
                and isinstance(values[key][name], (bool, int, float, str, type(None)))
            }
            if key == "generation" and isinstance(values[key], Mapping)
            else _sanitize_descriptor_value(values[key])
        )
        for key in _REQUEST_KEYS
        if key in values and values[key] is not None
    }


def _sanitize_descriptor_value(value: object) -> object:
    """Keep plain JSON-like option data without carrying credentials or provider objects."""
    if value is None or isinstance(value, (bool, int, float, str)):
        return value
    if isinstance(value, Mapping):
        return {
            str(key): _sanitize_descriptor_value(cast(object, item))
            for key, item in cast(Mapping[object, object], value).items()
            if isinstance(key, str)
            and not any(marker in key.lower() for marker in _SECRET_KEY_MARKERS)
            and isinstance(item, (bool, int, float, str, Mapping, list, tuple))
        }
    if isinstance(value, (list, tuple)):
        return [
            _sanitize_descriptor_value(cast(object, item))
            for item in cast(Sequence[object], value)
            if isinstance(item, (bool, int, float, str, Mapping, list, tuple))
        ]
    return ""


def _message_input_id(message: Mapping[str, Any]) -> str | None:
    value = message.get("input_id")
    if isinstance(value, str) and value:
        return value
    meta = message.get("_meta")
    if isinstance(meta, Mapping):
        value = cast(Mapping[str, Any], meta).get("input_id")
        if isinstance(value, str) and value:
            return value
    return None


_REQUEST_SEMANTICS_KEYS = (
    "content", "tool_calls", "reasoning_content", "thinking_blocks", "name",
)


def _request_semantics(message: Mapping[str, Any]) -> tuple[Any, ...]:
    """请求语义字段；用于判断一条回答是否被实际改写。"""
    return tuple(message.get(key) for key in _REQUEST_SEMANTICS_KEYS)


def _message_matches_record(
    record: Mapping[str, Any],
    message: Mapping[str, Any],
) -> bool:
    role = record.get("role")
    if role == "delivery":
        role = "assistant"
    if role != message.get("role"):
        return False
    record_input_id = _message_input_id(record)
    incoming_input_id = _message_input_id(message)
    if record_input_id is not None and incoming_input_id is not None:
        return record_input_id == incoming_input_id
    if record.get("tool_call_id") is not None:
        return record.get("tool_call_id") == message.get("tool_call_id")
    record_calls = record.get("tool_calls")
    incoming_calls = message.get("tool_calls")
    if isinstance(record_calls, list) and isinstance(incoming_calls, list):
        record_ids = [
            cast(Mapping[str, Any], item).get("id")
            for item in cast(list[object], record_calls)
            if isinstance(item, Mapping)
            and isinstance(cast(Mapping[str, Any], item).get("id"), str)
        ]
        incoming_ids = [
            cast(Mapping[str, Any], item).get("id")
            for item in cast(list[object], incoming_calls)
            if isinstance(item, Mapping)
            and isinstance(cast(Mapping[str, Any], item).get("id"), str)
        ]
        if record_ids or incoming_ids:
            return record_ids == incoming_ids
    record_text = message_text(record.get("content", ""))
    incoming_text = message_text(message.get("content", ""))
    if not record_text and not incoming_text:
        return True
    return (
        bool(record_text)
        and bool(incoming_text)
        and (record_text in incoming_text or incoming_text in record_text)
    )


def _attachment_ids(message: Mapping[str, Any]) -> tuple[str, ...]:
    """Collect managed attachment references without copying file contents."""
    found: list[str] = []
    media = message.get("media")
    if isinstance(media, list):
        for item in cast(list[object], media):
            if isinstance(item, str):
                found.append(item)
    session_message = message.get("session_message")
    if isinstance(session_message, dict):
        attachments = cast(dict[str, Any], session_message).get("attachments")
        if isinstance(attachments, list):
            for item in cast(list[object], attachments):
                if not isinstance(item, dict):
                    continue
                attachment = cast(dict[str, Any], item)
                managed_id = attachment.get("managed_id")
                if isinstance(managed_id, str) and managed_id:
                    found.append(managed_id)
    return tuple(dict.fromkeys(found))


@dataclass(frozen=True)
class MessageRecord:
    """One immutable model-visible record owned by a message node."""

    id: str
    message: dict[str, Any]


@dataclass(frozen=True)
class MessageNode:
    """A user-visible version and the complete record run it owns."""

    id: str
    parent_id: str | None
    version_group_id: str
    role: ConversationRole
    position: int
    record_ids: tuple[str, ...]
    text: str = ""
    attachment_ids: tuple[str, ...] = ()
    trigger_input_id: str | None = None
    turn_id: str | None = None
    request_descriptor: dict[str, Any] = field(default_factory=dict)
    response_input_ids: tuple[str, ...] = ()
    selected_child_id: str | None = None
    created_at: str = field(default_factory=lambda: datetime.now().isoformat())
    visible: bool = True


@dataclass(frozen=True)
class SummaryCheckpoint:
    """A path-specific context compression boundary.

    An empty summary records a migrated legacy replay offset.  It keeps that
    boundary local to the source path without pretending the global archive
    deduplication set describes every branch.
    """

    summary: str
    source_node_ids: tuple[str, ...]
    source_record_ids: tuple[str, ...]
    covered_record_ids: tuple[str, ...]
    covered_node_ids: tuple[str, ...]
    boundary_node_id: str | None
    readonly_through: int
    last_active: str
    created_at: str = field(default_factory=lambda: datetime.now().isoformat())


@dataclass(frozen=True)
class ConversationTree:
    """Normalized conversation versions with one selected path."""

    nodes: dict[str, MessageNode]
    records: dict[str, MessageRecord]
    root_node_id: str | None
    active_leaf_id: str | None
    checkpoints: tuple[SummaryCheckpoint, ...] = ()
    archived_record_ids: tuple[str, ...] = ()

    @classmethod
    def empty(cls) -> ConversationTree:
        return cls(nodes={}, records={}, root_node_id=None, active_leaf_id=None)

    def node(self, node_id: str) -> MessageNode:
        try:
            return self.nodes[node_id]
        except KeyError as exc:
            raise ValueError("unknown conversation node") from exc

    def record(self, record_id: str) -> dict[str, Any]:
        try:
            return deepcopy(self.records[record_id].message)
        except KeyError as exc:
            raise ValueError("unknown conversation record") from exc

    def path_to(self, node_id: str | None = None) -> tuple[MessageNode, ...]:
        """Return the root-to-node ancestry, rejecting corrupt parent links."""
        current = self.active_leaf_id if node_id is None else node_id
        if current is None:
            return ()
        chain: list[MessageNode] = []
        seen: set[str] = set()
        while current is not None:
            if current in seen:
                raise ValueError("conversation tree contains a parent cycle")
            seen.add(current)
            node = self.node(current)
            chain.append(node)
            current = node.parent_id
        chain.reverse()
        return tuple(chain)

    def selected_path_through(self, node_id: str) -> tuple[MessageNode, ...]:
        """Return *node_id* followed by its most recently selected descendants."""
        ancestry = self.path_to(node_id)
        if not ancestry:
            return ()
        chain = list(ancestry)
        current = ancestry[-1]
        seen = {item.id for item in ancestry}
        while current.selected_child_id is not None:
            if current.selected_child_id in seen:
                raise ValueError("conversation selection contains a cycle")
            seen.add(current.selected_child_id)
            current = self.node(current.selected_child_id)
            chain.append(current)
        return tuple(chain)

    def selected_path(self) -> tuple[MessageNode, ...]:
        if self.active_leaf_id is None:
            return ()
        # The active leaf is authoritative; walk its ancestry directly.
        return self.path_to(self.active_leaf_id)

    def project_records(self, node_id: str | None = None) -> list[dict[str, Any]]:
        path = self.path_to(node_id)
        return [
            self.record(record_id)
            for node in path
            for record_id in node.record_ids
        ]

    def _raw_end_for_projection(
        self,
        messages: Sequence[Mapping[str, Any]],
        archive_end: int,
        *,
        error_message: str,
    ) -> tuple[int, list[dict[str, Any]]]:
        """Map a visible projection boundary back to the raw selected-path prefix."""
        if not 0 <= archive_end <= len(messages):
            raise ValueError("invalid summary boundary")
        projected = [
            deepcopy(dict(message))
            for message in messages[:archive_end]
            if not is_summary_checkpoint(message)
        ]
        raw_records = self.project_records()
        visible_raw = [
            (index, record)
            for index, record in enumerate(raw_records)
            if not is_summary_checkpoint(record)
        ]
        if (
            len(projected) > len(visible_raw)
            or [record for _, record in visible_raw[:len(projected)]] != projected
        ):
            raise ValueError(error_message)
        if not projected:
            return 0, raw_records
        return visible_raw[len(projected) - 1][0] + 1, raw_records

    def project_session_messages(self) -> tuple[list[dict[str, Any]], int, str | None]:
        """Project the active path into the legacy linear session representation."""
        messages = self.project_records()
        checkpoint = self.summary_for_path()
        if checkpoint is None:
            return messages, 0, None
        insertion = len(checkpoint.covered_record_ids)
        if not checkpoint.summary:
            return messages, insertion, None
        marker = {
            "role": "user",
            "content": SUMMARY_CONTINUATION_TEXT,
            HIDDEN_HISTORY_META: True,
        }
        if not any(is_summary_checkpoint(message) for message in messages):
            messages.insert(insertion, marker)
        return messages, insertion, checkpoint.summary

    def visible_nodes(self) -> tuple[MessageNode, ...]:
        return tuple(node for node in self.selected_path() if node.visible)

    def children(self, parent_id: str | None) -> tuple[MessageNode, ...]:
        return tuple(
            node
            for node in self.nodes.values()
            if node.parent_id == parent_id
        )

    def version_nodes(self, node_id: str) -> tuple[MessageNode, ...]:
        group_id = self.node(node_id).version_group_id
        return tuple(sorted(
            (node for node in self.nodes.values() if node.version_group_id == group_id),
            key=lambda node: (node.created_at, node.id),
        ))

    def version_position(self, node_id: str) -> tuple[int, int]:
        versions = self.version_nodes(node_id)
        for index, node in enumerate(versions, start=1):
            if node.id == node_id:
                return index, len(versions)
        raise ValueError("conversation node is not in its version group")

    def is_readonly(self, node_id: str) -> bool:
        """Compression locks every version at and before any committed visible scope."""
        node = self.node(node_id)
        return any(
            node.position <= checkpoint.readonly_through
            for checkpoint in self.checkpoints
        )

    def summary_for_path(self, node_id: str | None = None) -> SummaryCheckpoint | None:
        """Return only a checkpoint whose source path is a prefix of this path."""
        path_ids = tuple(node.id for node in self.path_to(node_id))
        if not path_ids:
            return None
        for checkpoint in reversed(self.checkpoints):
            if path_ids[: len(checkpoint.source_node_ids)] == checkpoint.source_node_ids:
                return checkpoint
        return None

    def select(self, node_id: str) -> ConversationTree:
        """Select a version and restore the suffix it selected last."""
        target = self.node(node_id)
        nodes = dict(self.nodes)
        if target.parent_id is not None:
            parent = nodes[target.parent_id]
            nodes[parent.id] = replace(parent, selected_child_id=target.id)
        chain = list(self.path_to(node_id))
        current = changer = nodes[node_id]
        seen = {item.id for item in chain}
        while changer.selected_child_id is not None:
            if changer.selected_child_id in seen:
                raise ValueError("conversation selection contains a cycle")
            seen.add(changer.selected_child_id)
            current = nodes[changer.selected_child_id]
            changer = current
        return replace(self, nodes=nodes, active_leaf_id=current.id)

    def _link_active_parent(
        self, parent_id: str | None, child_id: str, nodes: dict[str, MessageNode]
    ) -> None:
        if parent_id is None:
            return
        parent = nodes[parent_id]
        nodes[parent_id] = replace(parent, selected_child_id=child_id)

    def append_node(
        self,
        *,
        role: ConversationRole,
        parent_id: str | None,
        version_group_id: str,
        position: int,
        record_ids: Sequence[str],
        text: str = "",
        attachment_ids: Sequence[str] = (),
        trigger_input_id: str | None = None,
        turn_id: str | None = None,
        request_descriptor: Mapping[str, Any] | None = None,
        response_input_ids: Sequence[str] = (),
        visible: bool = True,
        node_id: str | None = None,
    ) -> ConversationTree:
        nodes = dict(self.nodes)
        chosen_id = node_id or new_conversation_id()
        if chosen_id in nodes:
            raise ValueError("conversation node already exists")
        node = MessageNode(
            id=chosen_id,
            parent_id=parent_id,
            version_group_id=version_group_id,
            role=role,
            position=position,
            record_ids=tuple(record_ids),
            text=text,
            attachment_ids=tuple(attachment_ids),
            trigger_input_id=trigger_input_id,
            turn_id=turn_id,
            request_descriptor=sanitize_request_descriptor(request_descriptor),
            response_input_ids=tuple(response_input_ids),
            visible=visible,
        )
        nodes[chosen_id] = node
        self._link_active_parent(parent_id, chosen_id, nodes)
        return replace(
            self,
            nodes=nodes,
            root_node_id=self.root_node_id or (chosen_id if parent_id is None else None),
            active_leaf_id=chosen_id,
        )

    def append_message(
        self,
        message: Mapping[str, Any],
        *,
        parent_id: str | None,
        role: ConversationRole | None = None,
        version_group_id: str | None = None,
        position: int | None = None,
        record_id: str | None = None,
        trigger_input_id: str | None = None,
        turn_id: str | None = None,
        request_descriptor: Mapping[str, Any] | None = None,
        response_input_ids: Sequence[str] = (),
        visible: bool | None = None,
    ) -> ConversationTree:
        message_data = deepcopy(dict(message))
        record_id = record_id or new_conversation_id()
        records = dict(self.records)
        if record_id in records and records[record_id].message != message_data:
            raise ValueError("conversation record id is already in use")
        records[record_id] = MessageRecord(record_id, message_data)
        actual_role = role or cast(ConversationRole, message_data.get("role"))
        if actual_role not in {"user", "assistant", "delivery", "internal"}:
            actual_role = "internal"
        parent = parent_id
        parent_position = self.node(parent).position if parent is not None else -1
        actual_position = parent_position + 1 if position is None else position
        is_visible = (
            not is_hidden_history_message(message_data)
            and not is_summary_checkpoint(message_data)
            and not bool(message_data.get("_command"))
            if visible is None
            else visible
        )
        input_id = message_data.get("input_id")
        trigger = trigger_input_id or (
            str(input_id)
            if isinstance(input_id, str) and actual_role == "user"
            else None
        )
        recorded_turn_id = turn_id
        if recorded_turn_id is None:
            raw_turn_id = message_data.get("webui_turn_id")
            recorded_turn_id = raw_turn_id if isinstance(raw_turn_id, str) else None
        updated = self.append_node(
            role=actual_role,
            parent_id=parent,
            version_group_id=version_group_id or new_conversation_id(),
            position=actual_position,
            record_ids=(record_id,),
            text=message_text(public_history_message(message_data).get("content", ""))
            if is_visible else "",
            attachment_ids=_attachment_ids(message_data),
            trigger_input_id=trigger,
            turn_id=recorded_turn_id,
            request_descriptor=request_descriptor,
            response_input_ids=response_input_ids,
            visible=is_visible,
        )
        return replace(updated, records=records)

    def append_records_as_node(
        self,
        records_to_add: Sequence[Mapping[str, Any]],
        *,
        role: ConversationRole,
        parent_id: str | None,
        version_group_id: str | None = None,
        position: int | None = None,
        text: str = "",
        attachment_ids: Sequence[str] = (),
        trigger_input_id: str | None = None,
        turn_id: str | None = None,
        request_descriptor: Mapping[str, Any] | None = None,
        response_input_ids: Sequence[str] = (),
        visible: bool = True,
    ) -> ConversationTree:
        new_records = dict(self.records)
        ids: list[str] = []
        for message in records_to_add:
            record_id = new_conversation_id()
            new_records[record_id] = MessageRecord(record_id, deepcopy(dict(message)))
            ids.append(record_id)
        parent = parent_id
        parent_position = self.node(parent).position if parent is not None else -1
        updated = self.append_node(
            role=role,
            parent_id=parent,
            version_group_id=version_group_id or new_conversation_id(),
            position=parent_position + 1 if position is None else position,
            record_ids=ids,
            text=text,
            attachment_ids=attachment_ids,
            trigger_input_id=trigger_input_id,
            turn_id=turn_id,
            request_descriptor=request_descriptor,
            response_input_ids=response_input_ids,
            visible=visible,
        )
        return replace(updated, records=new_records)

    def edit_user(
        self,
        target_node_id: str,
        record: Mapping[str, Any],
        *,
        request_descriptor: Mapping[str, Any] | None = None,
    ) -> tuple[ConversationTree, MessageNode]:
        target = self.node(target_node_id)
        if target.role != "user":
            raise ValueError("target is not a user message")
        if self.is_readonly(target_node_id):
            raise ValueError("message is readonly")
        message = deepcopy(dict(record))
        record_id = new_conversation_id()
        records = dict(self.records)
        records[record_id] = MessageRecord(record_id, message)
        nodes = dict(self.nodes)
        new_node = MessageNode(
            id=new_conversation_id(),
            parent_id=target.parent_id,
            version_group_id=target.version_group_id,
            role="user",
            position=target.position,
            record_ids=(record_id,),
            text=message_text(public_history_message(message).get("content", "")),
            attachment_ids=_attachment_ids(message),
            trigger_input_id=(
                str(message["input_id"])
                if isinstance(message.get("input_id"), str)
                else target.trigger_input_id
            ),
            turn_id=(
                str(message["webui_turn_id"])
                if isinstance(message.get("webui_turn_id"), str)
                else target.turn_id
            ),
            request_descriptor=sanitize_request_descriptor(
                request_descriptor or target.request_descriptor
            ),
        )
        nodes[new_node.id] = new_node
        self._link_active_parent(new_node.parent_id, new_node.id, nodes)
        pending = MessageNode(
            id=new_conversation_id(),
            parent_id=new_node.id,
            version_group_id=new_conversation_id(),
            role="assistant",
            position=new_node.position + 1,
            record_ids=(),
            trigger_input_id=new_node.trigger_input_id,
            turn_id=new_node.turn_id,
            request_descriptor=new_node.request_descriptor,
            visible=False,
        )
        nodes[new_node.id] = replace(new_node, selected_child_id=pending.id)
        nodes[pending.id] = pending
        return replace(
            self,
            nodes=nodes,
            records=records,
            active_leaf_id=pending.id,
        ), new_node

    def add_assistant_version(
        self,
        target_node_id: str,
        records_to_add: Sequence[Mapping[str, Any]],
        *,
        text: str,
        request_descriptor: Mapping[str, Any] | None = None,
        reuse_record_ids: Sequence[str] = (),
        visible: bool = True,
        turn_id: str | None = None,
    ) -> tuple[ConversationTree, MessageNode]:
        target = self.node(target_node_id)
        if target.role not in {"assistant", "delivery"}:
            raise ValueError("target is not an assistant message")
        if self.is_readonly(target_node_id):
            raise ValueError("message is readonly")
        new_records = dict(self.records)
        ids = list(reuse_record_ids)
        for record_id in ids:
            if record_id not in new_records:
                raise ValueError("reused conversation record does not exist")
        for message in records_to_add:
            record_id = new_conversation_id()
            new_records[record_id] = MessageRecord(record_id, deepcopy(dict(message)))
            ids.append(record_id)
        nodes = dict(self.nodes)
        new_node = MessageNode(
            id=new_conversation_id(),
            parent_id=target.parent_id,
            version_group_id=target.version_group_id,
            role=target.role,
            position=target.position,
            record_ids=tuple(ids),
            text=text,
            trigger_input_id=target.trigger_input_id,
            turn_id=turn_id if turn_id is not None else target.turn_id,
            request_descriptor=sanitize_request_descriptor(
                request_descriptor or target.request_descriptor
            ),
            response_input_ids=target.response_input_ids,
            visible=visible,
        )
        nodes[new_node.id] = new_node
        self._link_active_parent(new_node.parent_id, new_node.id, nodes)
        return replace(self, nodes=nodes, records=new_records, active_leaf_id=new_node.id), new_node

    def commit_checkpoint(
        self,
        summary: str,
        *,
        covered_node_ids: Sequence[str],
        covered_record_ids: Sequence[str],
        boundary_node_id: str | None,
        last_active: str,
    ) -> ConversationTree:
        """Commit a path-specific summary and freeze every covered position."""
        path = self.selected_path()
        path_ids = tuple(node.id for node in path)
        covered = tuple(covered_node_ids)
        if covered and covered != path_ids[: len(covered)]:
            raise ValueError("summary coverage is not a prefix of the selected path")
        all_record_ids = tuple(
            record_id
            for node in path
            for record_id in node.record_ids
        )
        covered_records = tuple(covered_record_ids)
        if covered_records != all_record_ids[: len(covered_records)]:
            raise ValueError("summary records are not a prefix of the selected path")
        boundary = boundary_node_id or (covered[-1] if covered else path_ids[-1])
        if boundary not in path_ids:
            raise ValueError("summary boundary is not on the selected path")
        source_nodes = path_ids[: path_ids.index(boundary) + 1]
        source_records = covered_records
        covered_record_set = set(covered_records)
        readonly_positions = [
            self.node(node_id).position
            for node_id in covered
            if self._node_presentation_covered(
                self.node(node_id),
                covered_record_set,
            )
        ]
        readonly_through = max(readonly_positions, default=-1)
        checkpoint = SummaryCheckpoint(
            summary=summary,
            source_node_ids=source_nodes,
            source_record_ids=source_records,
            covered_record_ids=covered_records,
            covered_node_ids=covered,
            boundary_node_id=boundary,
            readonly_through=readonly_through,
            last_active=last_active,
        )
        archived = tuple(dict.fromkeys((*self.archived_record_ids, *covered_records)))
        return replace(
            self,
            checkpoints=self.checkpoints + (checkpoint,),
            archived_record_ids=archived,
        )

    def _node_presentation_covered(
        self,
        node: MessageNode,
        covered_record_ids: set[str],
    ) -> bool:
        """Return whether the node's visible answer itself was summarized."""
        if not node.visible or not node.record_ids:
            return False
        if node.role == "user":
            return all(record_id in covered_record_ids for record_id in node.record_ids)
        if node.role not in {"assistant", "delivery"}:
            return False
        presentation_ids: list[str] = []
        for record_id in node.record_ids:
            record = self.record(record_id)
            if (
                record.get("role") in {"assistant", "delivery"}
                and (
                    message_text(record.get("content", "")).strip()
                    or record.get("_channel_delivery")
                )
            ):
                presentation_ids.append(record_id)
        return bool(presentation_ids) and all(
            record_id in covered_record_ids for record_id in presentation_ids
        )

    def commit_checkpoint_for_messages(
        self,
        messages: Sequence[Mapping[str, Any]],
        *,
        archive_end: int,
        summary: str,
        last_active: str,
    ) -> ConversationTree:
        """Commit an archive boundary measured on the session message projection."""
        raw_end, _ = self._raw_end_for_projection(
            messages,
            archive_end,
            error_message="summary history is not a prefix of the selected path",
        )
        record_ids = [
            record_id for node in self.selected_path() for record_id in node.record_ids
        ]
        covered_nodes: list[str] = []
        boundary_node_id: str | None = None
        record_offset = 0
        for node in self.selected_path():
            next_offset = record_offset + len(node.record_ids)
            if next_offset <= raw_end:
                covered_nodes.append(node.id)
                record_offset = next_offset
            elif record_offset < raw_end < next_offset:
                boundary_node_id = node.id
                break
            else:
                record_offset = next_offset
        if boundary_node_id is None and covered_nodes:
            boundary_node_id = covered_nodes[-1]
        return self.commit_checkpoint(
            summary,
            covered_node_ids=covered_nodes,
            covered_record_ids=record_ids[:raw_end],
            boundary_node_id=boundary_node_id,
            last_active=last_active,
        )

    def mark_archived(self, record_ids: Iterable[str]) -> ConversationTree:
        values = tuple(dict.fromkeys((*self.archived_record_ids, *record_ids)))
        return replace(self, archived_record_ids=values)

    def unarchived_records(self) -> list[dict[str, Any]]:
        """Return selected-path records not already included in an archive batch."""
        archived = set(self.archived_record_ids)
        return [
            self.record(record_id)
            for node in self.selected_path()
            for record_id in node.record_ids
            if record_id not in archived
        ]

    def selected_unarchived_record_ids(self) -> tuple[str, ...]:
        archived = set(self.archived_record_ids)
        return tuple(
            record_id
            for node in self.selected_path()
            for record_id in node.record_ids
            if record_id not in archived
        )

    def source_ids_for_messages(
        self,
        messages: Sequence[Mapping[str, Any]],
    ) -> tuple[tuple[str, ...], tuple[str, ...]]:
        """Map model-visible history to stable sources, tolerating runtime wrappers."""
        incoming = [
            dict(message)
            for message in messages
            if message.get("role") != "system"
            and not is_summary_checkpoint(message)
        ]
        if not incoming:
            return (), ()
        archived = set(self.archived_record_ids)
        candidates = [
            (node, record_id, self.record(record_id))
            for node in self.selected_path()
            for record_id in node.record_ids
            if record_id not in archived
            and not self.record(record_id).get("_command")
            and not is_summary_checkpoint(self.record(record_id))
        ]
        cursor = 0
        first_match: int | None = None
        last_match: int | None = None
        for message in incoming:
            found: int | None = None
            for index in range(cursor, len(candidates)):
                if _message_matches_record(candidates[index][2], message):
                    found = index
                    break
            if found is None:
                continue
            if first_match is None:
                first_match = found
            last_match = found
            cursor = found + 1
        source_items = (
            candidates[first_match : last_match + 1]
            if first_match is not None and last_match is not None
            else []
        )
        node_ids = [node.id for node, _, _ in source_items]
        record_ids = [record_id for _, record_id, _ in source_items]
        if (
            last_match is None
            and self.active_leaf_id is not None
        ) or (
            last_match is not None
            and not source_items
            and self.active_leaf_id is not None
        ):
            active = self.node(self.active_leaf_id)
            if active.role in {"assistant", "delivery"} and not active.record_ids:
                node_ids.append(active.id)
        return tuple(dict.fromkeys(node_ids)), tuple(dict.fromkeys(record_ids))

    def archive_batch_for_projection(
        self,
        messages: Sequence[Mapping[str, Any]],
        *,
        archive_end: int,
    ) -> tuple[
        list[dict[str, Any]],
        list[dict[str, Any]],
        tuple[str, ...],
        tuple[str, ...],
    ]:
        """Return full branch context and only unarchived records for the journal."""
        raw_end, _ = self._raw_end_for_projection(
            messages,
            archive_end,
            error_message="archive history is not a prefix of the selected path",
        )
        checkpoint = self.summary_for_path()
        branch_covered: set[str] = (
            set(checkpoint.covered_record_ids) if checkpoint else set()
        )
        archived = set(self.archived_record_ids)
        context_records: list[dict[str, Any]] = []
        journal_records: list[dict[str, Any]] = []
        selected_record_ids: list[str] = []
        selected_node_ids: list[str] = []
        offset = 0
        for node in self.selected_path():
            if offset >= raw_end:
                break
            touched = False
            for record_id in node.record_ids:
                if offset >= raw_end:
                    break
                offset += 1
                if record_id in branch_covered:
                    continue
                record = self.record(record_id)
                if record.get("_command") or is_summary_checkpoint(record):
                    continue
                context_records.append(record)
                if record_id in archived:
                    continue
                touched = True
                journal_records.append(record)
                selected_record_ids.append(record_id)
            if touched:
                selected_node_ids.append(node.id)
        return (
            context_records,
            journal_records,
            tuple(dict.fromkeys(selected_node_ids)),
            tuple(selected_record_ids),
        )

    def sync_appended_messages(
        self,
        messages: Sequence[Mapping[str, Any]],
        *,
        request_descriptor: Mapping[str, Any] | None = None,
    ) -> ConversationTree:
        """Record a normal append after early input and final turn persistence."""
        current = self.project_records()
        incoming = [deepcopy(dict(message)) for message in messages]
        common = 0
        limit = min(len(current), len(incoming))
        while common < limit and current[common] == incoming[common]:
            common += 1
        if current != incoming[:common]:
            raise ValueError("session history is not an append to the selected path")

        path = self.selected_path()
        record_end = 0
        for node in path:
            record_end += len(node.record_ids)
        if common != record_end and common != len(current):
            raise ValueError("session append starts inside a message version")
        return self._append_suffix(
            incoming[common:],
            request_descriptor=request_descriptor,
        )

    def _append_suffix(
        self,
        suffix: Sequence[Mapping[str, Any]],
        *,
        request_descriptor: Mapping[str, Any] | None = None,
    ) -> ConversationTree:
        if not suffix:
            return self

        user_indexes = [
            index
            for index, message in enumerate(suffix)
            if message.get("role") == "user"
            and not is_hidden_history_message(message)
            and not is_summary_checkpoint(message)
            and not bool(message.get("_command"))
        ]
        tree: ConversationTree = self
        parent: str | None = tree.active_leaf_id
        cursor = 0

        def chunk_presentation(chunk: Sequence[Mapping[str, Any]]) -> tuple[str, bool]:
            text = "\n".join(
                value
                for message in chunk
                if message.get("role") == "assistant"
                and not is_hidden_history_message(message)
                and not is_summary_checkpoint(message)
                and not bool(message.get("_command"))
                for value in (message_text(message.get("content", "")),)
                if value
            )
            deliveries = any(message.get("_channel_delivery") for message in chunk)
            return text, deliveries

        active = self.node(self.active_leaf_id) if self.active_leaf_id is not None else None
        if (
            active is not None
            and active.role in {"assistant", "delivery"}
            and not active.record_ids
        ):
            text, deliveries = chunk_presentation(suffix)
            records = dict(self.records)
            ids: list[str] = []
            for message in suffix:
                record_id = new_conversation_id()
                records[record_id] = MessageRecord(record_id, deepcopy(dict(message)))
                ids.append(record_id)
            nodes = dict(self.nodes)
            nodes[active.id] = replace(
                active,
                record_ids=tuple(ids),
                text=text,
                visible=bool(text) or deliveries,
                request_descriptor=sanitize_request_descriptor(request_descriptor),
            )
            return replace(
                self,
                nodes=nodes,
                records=records,
                active_leaf_id=active.id,
            )

        def add_internal(upto: int) -> None:
            nonlocal tree, parent, cursor
            if cursor >= upto:
                return
            chunk = suffix[cursor:upto]
            parent_position = tree.node(parent).position if parent is not None else -1
            tree = tree.append_records_as_node(
                chunk,
                role="internal",
                parent_id=parent,
                position=parent_position,
                visible=False,
            )
            parent = tree.active_leaf_id
            cursor = upto

        for user_index in user_indexes:
            add_internal(user_index)
            user_message = suffix[user_index]
            parent_position = tree.node(parent).position if parent is not None else -1
            input_id = user_message.get("input_id")
            raw_turn_id = user_message.get("webui_turn_id")
            turn_id = raw_turn_id if isinstance(raw_turn_id, str) else None
            tree = tree.append_message(
                user_message,
                parent_id=parent,
                role="user",
                position=parent_position + 1,
                trigger_input_id=(
                    str(input_id) if isinstance(input_id, str) else None
                ),
                turn_id=turn_id,
                request_descriptor=request_descriptor,
            )
            parent = tree.active_leaf_id
            assert parent is not None
            cursor = user_index + 1
            next_user = next(
                (index for index in user_indexes if index > user_index),
                len(suffix),
            )
            if cursor < next_user:
                chunk = suffix[cursor:next_user]
                text, deliveries = chunk_presentation(chunk)
                response_input_ids = tuple(
                    str(value)
                    for message in chunk
                    for value in (
                        cast(list[object], message.get("response_input_ids"))
                        if isinstance(message.get("response_input_ids"), list)
                        else ()
                    )
                    if isinstance(value, str)
                )
                parent_position = tree.node(parent).position
                tree = tree.append_records_as_node(
                    chunk,
                    role="delivery" if deliveries else "assistant",
                    parent_id=parent,
                    position=parent_position + 1,
                    text=text,
                    trigger_input_id=(
                        str(input_id) if isinstance(input_id, str) else None
                    ),
                    turn_id=turn_id,
                    request_descriptor=request_descriptor,
                    response_input_ids=response_input_ids,
                    visible=bool(text) or deliveries,
                )
                parent = tree.active_leaf_id
                cursor = next_user

        if not user_indexes:
            text, deliveries = chunk_presentation(suffix)
            parent_position = tree.node(parent).position if parent is not None else -1
            if text or deliveries:
                raw_turn_id = suffix[0].get("webui_turn_id")
                tree = tree.append_records_as_node(
                    suffix,
                    role="delivery" if deliveries else "assistant",
                    parent_id=parent,
                    position=parent_position + 1,
                    text=text,
                    request_descriptor=request_descriptor,
                    turn_id=(
                        raw_turn_id
                        if isinstance(raw_turn_id, str)
                        else tree.node(parent).turn_id if parent is not None else None
                    ),
                    visible=True,
                )
            else:
                add_internal(len(suffix))
        else:
            add_internal(len(suffix))
        return tree

    def sync_session_messages(
        self,
        messages: Sequence[Mapping[str, Any]],
        *,
        request_descriptor: Mapping[str, Any] | None = None,
    ) -> ConversationTree:
        """Synchronize a session projection that may contain a summary marker."""
        projected, _, _ = self.project_session_messages()
        incoming = [deepcopy(dict(message)) for message in messages]
        limit = min(len(projected), len(incoming))
        common = 0
        while common < limit and projected[common] == incoming[common]:
            common += 1
        if projected != incoming[:common]:
            return self._version_changed_messages(incoming)
        return self._append_suffix(
            incoming[common:],
            request_descriptor=request_descriptor,
        )

    def _version_changed_messages(
        self, messages: Sequence[Mapping[str, Any]],
    ) -> ConversationTree:
        """将运行时或管理接口的正文修改保存为新版本，保留旧路径。"""
        incoming = [dict(message) for message in messages if not is_summary_checkpoint(message)]
        current = self.project_records()
        if len(current) != len(incoming) or any(
            before.get("role") != after.get("role")
            for before, after in zip(current, incoming)
        ):
            raise ValueError("session history is not an append to the selected path")
        if all(
            {key: value for key, value in before.items() if key != "timestamp"}
            == {key: value for key, value in after.items() if key != "timestamp"}
            for before, after in zip(current, incoming)
        ):
            record_ids = [
                record_id for node in self.selected_path() for record_id in node.record_ids
            ]
            records = dict(self.records)
            for record_id, message in zip(record_ids, incoming):
                records[record_id] = MessageRecord(record_id, deepcopy(message))
            return replace(self, records=records)
        nodes, records = dict(self.nodes), dict(self.records)
        changed = False
        offset = 0
        parent_id: str | None = None
        root_id = self.root_node_id
        for node in self.selected_path():
            chunk = incoming[offset:offset + len(node.record_ids)]
            before_chunk = current[offset:offset + len(node.record_ids)]
            changed = changed or chunk != before_chunk
            offset += len(node.record_ids)
            if not changed:
                parent_id = node.id
                continue
            if self.is_readonly(node.id):
                raise ValueError("message is readonly")
            ids: list[str] = []
            for message, before in zip(chunk, before_chunk):
                record_id = new_conversation_id()
                copy = deepcopy(message)
                if (
                    copy.get("role") == "assistant"
                    and _request_semantics(copy) != _request_semantics(before)
                ):
                    # 被实际改写的回答不能再重放旧的原生载荷。
                    copy.pop("provider_replay", None)
                records[record_id] = MessageRecord(record_id, copy)
                ids.append(record_id)
            new_id = new_conversation_id()
            text = "\n".join(
                message_text(public_history_message(message).get("content", ""))
                for message in chunk
                if message.get("role") == node.role
            )
            nodes[new_id] = replace(
                node, id=new_id, parent_id=parent_id, record_ids=tuple(ids),
                selected_child_id=None, text=text, created_at=datetime.now().isoformat(),
            )
            if parent_id is None:
                root_id = new_id
            else:
                nodes[parent_id] = replace(nodes[parent_id], selected_child_id=new_id)
            parent_id = new_id
        return replace(
            self, nodes=nodes, records=records, root_node_id=root_id, active_leaf_id=parent_id,
        )

    @classmethod
    def from_messages(
        cls,
        messages: Sequence[Mapping[str, Any]],
        *,
        last_archived: int = 0,
        summary: str = "",
    ) -> ConversationTree:
        """Migrate a legacy linear transcript without dropping any record."""
        records: dict[str, MessageRecord] = {}
        nodes: dict[str, MessageNode] = {}
        active_parent: str | None = None
        position = 0
        node_counter = 0

        def register(index: int, message: Mapping[str, Any]) -> str:
            record_id = f"legacy-record:{index}"
            records[record_id] = MessageRecord(record_id, deepcopy(dict(message)))
            return record_id

        def create_node(
            *,
            role: ConversationRole,
            ids: Sequence[str],
            visible: bool,
            text: str = "",
            attachment_ids: Sequence[str] = (),
            trigger_input_id: str | None = None,
            turn_id: str | None = None,
        ) -> str:
            nonlocal active_parent, position, nodes, node_counter
            node_id = f"legacy-node:{node_counter}"
            version_group_id = f"legacy-group:{node_counter}"
            node_counter += 1
            node = MessageNode(
                id=node_id,
                parent_id=active_parent,
                version_group_id=version_group_id,
                role=role,
                position=position,
                record_ids=tuple(ids),
                text=text,
                attachment_ids=tuple(attachment_ids),
                trigger_input_id=trigger_input_id,
                turn_id=turn_id,
                visible=visible,
            )
            nodes[node_id] = node
            if active_parent is not None:
                parent = nodes[active_parent]
                nodes[active_parent] = replace(parent, selected_child_id=node_id)
            active_parent = node_id
            if visible:
                position += 1
            return node_id

        data = [deepcopy(dict(message)) for message in messages]
        user_indexes = [
            index
            for index, message in enumerate(data)
            if message.get("role") == "user"
            and not is_hidden_history_message(message)
            and not is_summary_checkpoint(message)
            and not bool(message.get("_command"))
        ]
        first_user = user_indexes[0] if user_indexes else len(data)
        prefix_ids = [register(index, message) for index, message in enumerate(data[:first_user])]
        if prefix_ids:
            create_node(role="internal", ids=prefix_ids, visible=False)

        for user_index in user_indexes:
            user_message = data[user_index]
            user_id = register(user_index, user_message)
            input_id = user_message.get("input_id")
            raw_turn_id = user_message.get("webui_turn_id")
            turn_id = raw_turn_id if isinstance(raw_turn_id, str) else None
            user_node_id = create_node(
                role="user",
                ids=(user_id,),
                visible=True,
                text=message_text(public_history_message(user_message).get("content", "")),
                attachment_ids=_attachment_ids(user_message),
                trigger_input_id=str(input_id) if isinstance(input_id, str) else None,
                turn_id=turn_id,
            )
            next_user = next(
                (index for index in user_indexes if index > user_index),
                len(data),
            )
            run_messages = data[user_index + 1 : next_user]
            run_ids = [
                register(user_index + 1 + offset, message)
                for offset, message in enumerate(run_messages)
            ]
            assistant_texts = [
                message_text(message.get("content", ""))
                for message in run_messages
                if message.get("role") == "assistant"
                and not is_hidden_history_message(message)
                and not is_summary_checkpoint(message)
                and not bool(message.get("_command"))
            ]
            deliveries = any(message.get("_channel_delivery") for message in run_messages)
            role: ConversationRole = "delivery" if deliveries else "assistant"
            if run_ids:
                create_node(
                    role=role,
                    ids=run_ids,
                    visible=bool(assistant_texts) or deliveries,
                    text="\n".join(text for text in assistant_texts if text),
                    trigger_input_id=str(input_id) if isinstance(input_id, str) else None,
                    turn_id=turn_id,
                )
            active_parent = active_parent or user_node_id

        tree = cls(
            nodes=nodes,
            records=records,
            root_node_id=next(
                (node_id for node_id, node in nodes.items() if node.parent_id is None),
                None,
            ),
            active_leaf_id=active_parent,
        )
        archive_end = min(max(last_archived, 0), len(data))
        archived_record_ids = tuple(f"legacy-record:{index}" for index in range(archive_end))
        tree = replace(tree, archived_record_ids=archived_record_ids)
        if archive_end > 0:
            archived_path = tree.path_to(tree.active_leaf_id)
            covered: list[str] = []
            boundary: str | None = None
            record_offset = 0
            for node in archived_path:
                next_offset = record_offset + len(node.record_ids)
                if next_offset <= archive_end:
                    covered.append(node.id)
                elif record_offset < archive_end < next_offset:
                    boundary = node.id
                    break
                record_offset = next_offset
            if boundary is None and covered:
                boundary = covered[-1]
            covered_records = archived_record_ids
            if summary and covered_records:
                tree = tree.commit_checkpoint(
                    summary,
                    covered_node_ids=covered,
                    covered_record_ids=covered_records,
                    boundary_node_id=boundary,
                    last_active=datetime.now().isoformat(),
                )
            elif boundary is not None:
                path_ids = tuple(node.id for node in archived_path)
                checkpoint = SummaryCheckpoint(
                    summary="",
                    source_node_ids=path_ids[: path_ids.index(boundary) + 1],
                    source_record_ids=covered_records,
                    covered_record_ids=covered_records,
                    covered_node_ids=tuple(covered),
                    boundary_node_id=boundary,
                    readonly_through=-1,
                    last_active=datetime.now().isoformat(),
                )
                tree = replace(tree, checkpoints=tree.checkpoints + (checkpoint,))
        return tree

    def fork_prefix(self, target_node_id: str, *, include_target: bool = False) -> list[dict[str, Any]]:
        """Return raw records for the selected ancestry at a stable node."""
        path = self.path_to(target_node_id)
        selected = path if include_target else path[:-1]
        return [
            self.record(record_id)
            for node in selected
            for record_id in node.record_ids
        ]

    def fork_tree_at(
        self,
        target_node_id: str,
        *,
        include_target: bool = False,
    ) -> ConversationTree:
        """Copy one selected prefix into an independent tree without sibling choices."""
        path = list(self.path_to(target_node_id))
        if not include_target:
            path = path[:-1]
        if not path:
            return ConversationTree.empty()
        selected_nodes = {node.id for node in path}
        nodes: dict[str, MessageNode] = {}
        for index, node in enumerate(path):
            next_id = path[index + 1].id if index + 1 < len(path) else None
            nodes[node.id] = replace(node, selected_child_id=next_id)
        record_ids = {
            record_id
            for node in path
            for record_id in node.record_ids
        }
        checkpoints = tuple(
            checkpoint
            for checkpoint in self.checkpoints
            if checkpoint.source_node_ids
            and set(checkpoint.source_node_ids) <= selected_nodes
        )
        archived_set = set(self.archived_record_ids)
        leading_archived: list[str] = []
        for node in self.selected_path():
            for record_id in node.record_ids:
                if record_id not in archived_set:
                    break
                leading_archived.append(record_id)
            else:
                continue
            break
        archived = (
            tuple(record_id for record_id in leading_archived if record_id in record_ids)
            if set(leading_archived) <= record_ids
            else ()
        )
        return ConversationTree(
            nodes=nodes,
            records={
                record_id: self.records[record_id]
                for record_id in record_ids
            },
            root_node_id=path[0].id,
            active_leaf_id=path[-1].id,
            checkpoints=checkpoints,
            archived_record_ids=archived,
        )
