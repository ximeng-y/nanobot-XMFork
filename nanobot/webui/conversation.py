"""WebUI-owned message-version operations built on SessionState."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from copy import deepcopy
from dataclasses import dataclass
from datetime import datetime
from typing import Any, cast

from nanobot.attachments.service import AttachmentService
from nanobot.providers.base import ProviderConversationState
from nanobot.runtime_context import public_history_message
from nanobot.session.conversation import ConversationTree, MessageNode
from nanobot.session.manager import Session, SessionManager
from nanobot.session.message_content import message_text
from nanobot.webui.session_identity import webui_session_key


class WebUIConversationError(ValueError):
    def __init__(self, status: int, message: str) -> None:
        super().__init__(message)
        self.status = status


@dataclass(frozen=True)
class ConversationNodeView:
    node_id: str
    role: str
    text: str
    version_group_id: str
    version_index: int
    version_count: int
    version_ids: tuple[str, ...]
    readonly: bool
    can_retry: bool
    trigger_input_id: str | None
    turn_id: str | None
    attachment_refs: tuple[dict[str, Any], ...]


@dataclass(frozen=True)
class ConversationRestore:
    tree: ConversationTree
    messages: tuple[dict[str, Any], ...]
    metadata: dict[str, Any]
    provider_state: ProviderConversationState | None


@dataclass(frozen=True)
class PreparedDispatch:
    operation: str
    session: Session
    node: ConversationNodeView
    trigger: MessageNode
    pending_node_id: str | None
    content: str
    media: tuple[str, ...]
    replay_node_id: str | None
    path: tuple[ConversationNodeView, ...]
    restore: ConversationRestore | None = None


def conversation_attachment_refs(
    tree: ConversationTree,
    node: MessageNode,
    attachments: AttachmentService,
) -> tuple[dict[str, Any], ...]:
    if node.role != "user" or not node.record_ids:
        return ()
    message = tree.record(node.record_ids[0])
    refs: list[dict[str, Any]] = []
    known_managed_paths: set[str] = set()
    session_message = message.get("session_message")
    if isinstance(session_message, dict):
        values = cast(dict[str, Any], session_message).get("attachments")
        if isinstance(values, list):
            for item in cast(list[object], values):
                if not isinstance(item, dict):
                    continue
                data = cast(dict[str, Any], item)
                managed_id = data.get("managed_id")
                if isinstance(managed_id, str) and managed_id:
                    try:
                        record = attachments.store.get(managed_id)
                    except KeyError:
                        continue
                    known_managed_paths.update(
                        str(attachments.store.resolve_relative(file.relative_path))
                        for file in record.files
                    )
                    if record.status == "deleted":
                        continue
                    primary = next(
                        (file for file in record.files if file.role == "primary"),
                        record.files[0] if record.files else None,
                    )
                    if primary is None:
                        continue
                    refs.append({
                        "token": f"managed:{managed_id}",
                        "managed_id": managed_id,
                        "name": record.name,
                        "kind": record.kind,
                        "path": str(attachments.store.resolve_relative(primary.relative_path)),
                    })
    media = message.get("media")
    if isinstance(media, list):
        for value in cast(list[object], media):
            if isinstance(value, str) and value not in known_managed_paths:
                refs.append({
                    "token": f"path:{value}",
                    "path": value,
                    "name": value.rsplit("/", 1)[-1].rsplit("\\", 1)[-1],
                    "kind": "file",
                })
    unique: dict[str, dict[str, Any]] = {}
    for ref in refs:
        token = ref.get("token")
        if isinstance(token, str) and token:
            unique.setdefault(token, ref)
    return tuple(unique.values())


class WebUIConversationService:
    """Validate and commit branch operations without constructing model history."""

    def __init__(
        self,
        sessions: SessionManager | None,
        attachments: AttachmentService,
    ) -> None:
        self.sessions = sessions
        self.attachments = attachments

    @property
    def state(self):
        if self.sessions is None:
            raise WebUIConversationError(503, "session service is unavailable")
        return self.sessions.state

    def _tree(self, session: Session) -> ConversationTree:
        if session.conversation is None:
            raise WebUIConversationError(409, "message versions are not enabled for this chat")
        return session.conversation

    async def session(self, chat_id: str) -> Session:
        session = await self.state.get(webui_session_key(chat_id))
        return session

    async def select_version(
        self,
        chat_id: str,
        node_id: str,
        *,
        expected_revision: int,
    ) -> tuple[Session, ConversationNodeView, tuple[ConversationNodeView, ...]]:
        def change(session: Session, tree: ConversationTree):
            node = tree.node(node_id)
            selected = tree.select(node.id)
            return selected, node.id

        session, selected_id = await self.state.mutate_conversation(
            webui_session_key(chat_id),
            change,
            expected_revision=expected_revision,
        )
        return session, self.node_view(session, selected_id), self.path_views(session)

    async def prepare_user_edit(
        self,
        chat_id: str,
        node_id: str,
        *,
        content: str,
        media_paths: Sequence[str],
        retained_refs: Sequence[str],
        attachment_metadata: Sequence[Mapping[str, Any]],
        expected_revision: int,
        turn_id: str,
    ) -> PreparedDispatch:
        loaded = await self.session(chat_id)
        tree = self._tree(loaded)
        target = tree.node(node_id)
        if target.role != "user":
            raise WebUIConversationError(400, "target is not a user message")
        if tree.is_readonly(target.id):
            raise WebUIConversationError(409, "compressed messages are readonly; fork to edit")
        record = self._user_record(
            tree,
            target,
            content=content,
            media_paths=media_paths,
            retained_refs=retained_refs,
            attachment_metadata=attachment_metadata,
            turn_id=turn_id,
        )
        restore = ConversationRestore(
            tree=tree,
            messages=tuple(deepcopy(loaded.messages)),
            metadata=deepcopy(loaded.metadata),
            provider_state=deepcopy(loaded.provider_state),
        )

        def change(session: Session, current: ConversationTree):
            updated, node = current.edit_user(
                target.id,
                record,
                request_descriptor=target.request_descriptor,
            )
            return updated, node

        try:
            session, new_node = await self.state.mutate_conversation(
                webui_session_key(chat_id),
                change,
                expected_revision=expected_revision,
            )
        except ValueError as exc:
            raise WebUIConversationError(409, str(exc)) from exc
        pending_node_id = (
            session.conversation.active_leaf_id
            if session.conversation is not None
            else None
        )
        parent_id = new_node.parent_id
        media = tuple(
            value for value in cast(list[object], record.get("media", []))
            if isinstance(value, str)
        )
        return PreparedDispatch(
            operation="conversation.edit_user",
            session=session,
            node=self.node_view(session, new_node.id),
            trigger=new_node,
            pending_node_id=pending_node_id,
            content=content,
            media=media,
            replay_node_id=parent_id,
            path=self.path_views(session),
            restore=restore,
        )

    async def save_assistant_edit(
        self,
        chat_id: str,
        node_id: str,
        *,
        content: str,
        expected_revision: int,
    ) -> tuple[Session, ConversationNodeView, tuple[ConversationNodeView, ...]]:
        loaded = await self.session(chat_id)
        tree = self._tree(loaded)
        target = tree.node(node_id)
        if target.role not in {"assistant", "delivery"}:
            raise WebUIConversationError(400, "target is not an assistant message")
        if tree.is_readonly(target.id):
            raise WebUIConversationError(409, "compressed messages are readonly; fork to edit")
        replacements, reused = self._assistant_edit_records(tree, target, content)

        def change(session: Session, current: ConversationTree):
            updated, node = current.add_assistant_version(
                target.id,
                replacements,
                text=content,
                request_descriptor=target.request_descriptor,
                reuse_record_ids=reused,
            )
            return updated, node

        try:
            session, new_node = await self.state.mutate_conversation(
                webui_session_key(chat_id),
                change,
                expected_revision=expected_revision,
            )
        except ValueError as exc:
            raise WebUIConversationError(409, str(exc)) from exc
        return session, self.node_view(session, new_node.id), self.path_views(session)

    async def prepare_retry(
        self,
        chat_id: str,
        node_id: str,
        *,
        expected_revision: int,
        turn_id: str,
    ) -> PreparedDispatch:
        loaded = await self.session(chat_id)
        tree = self._tree(loaded)
        target = tree.node(node_id)
        if target.role not in {"assistant", "delivery"}:
            raise WebUIConversationError(400, "retry target is not an assistant message")
        if target.parent_id is None:
            raise WebUIConversationError(409, "assistant message has no triggering input")
        trigger = tree.node(target.parent_id)
        if trigger.role != "user":
            raise WebUIConversationError(409, "retry target has no user input")
        if tree.is_readonly(trigger.id) or tree.is_readonly(target.id):
            raise WebUIConversationError(409, "compressed messages are readonly; fork to retry")
        trigger_record = tree.record(trigger.record_ids[0])
        restore = ConversationRestore(
            tree=tree,
            messages=tuple(deepcopy(loaded.messages)),
            metadata=deepcopy(loaded.metadata),
            provider_state=deepcopy(loaded.provider_state),
        )

        def change(session: Session, current: ConversationTree):
            updated, node = current.add_assistant_version(
                target.id,
                [],
                text="",
                request_descriptor=trigger.request_descriptor,
                visible=False,
                turn_id=turn_id,
            )
            return updated, node

        try:
            session, pending = await self.state.mutate_conversation(
                webui_session_key(chat_id),
                change,
                expected_revision=expected_revision,
            )
        except ValueError as exc:
            raise WebUIConversationError(409, str(exc)) from exc
        pending_node_id = (
            session.conversation.active_leaf_id
            if session.conversation is not None
            else None
        )
        content = message_text(public_history_message(trigger_record).get("content", ""))
        media = tuple(
            value
            for value in cast(list[object], trigger_record.get("media", []))
            if isinstance(value, str)
        )
        return PreparedDispatch(
            operation="conversation.retry",
            session=session,
            node=self.node_view(session, pending.id),
            trigger=trigger,
            pending_node_id=pending_node_id,
            content=content,
            media=media,
            replay_node_id=trigger.parent_id,
            path=self.path_views(session),
            restore=restore,
        )

    async def rollback_prepared(self, prepared: PreparedDispatch) -> None:
        """Undo a committed edit/retry when the admitted dispatch is rejected."""
        restore = prepared.restore
        if restore is None:
            return
        await self.state.restore_conversation(
            prepared.session.key,
            conversation=restore.tree,
            messages=restore.messages,
            metadata=restore.metadata,
            provider_state=restore.provider_state,
            expected_revision=prepared.session.revision,
        )

    def node_view(self, session: Session, node_id: str) -> ConversationNodeView:
        tree = self._tree(session)
        node = tree.node(node_id)
        versions = tree.version_nodes(node_id)
        index, count = tree.version_position(node_id)
        refs = self.attachment_refs(session, node)
        return ConversationNodeView(
            node_id=node.id,
            role=node.role,
            text=(
                message_text(public_history_message(tree.record(node.record_ids[0])).get("content", ""))
                if node.role == "user" and node.record_ids else node.text
            ),
            version_group_id=node.version_group_id,
            version_index=index,
            version_count=count,
            version_ids=tuple(item.id for item in versions),
            readonly=tree.is_readonly(node.id),
            can_retry=(
                node.role in {"assistant", "delivery"}
                and bool(node.record_ids)
                and node.parent_id is not None
                and tree.node(node.parent_id).role == "user"
                and not tree.is_readonly(node.parent_id)
                and not tree.is_readonly(node.id)
            ),
            trigger_input_id=node.trigger_input_id,
            turn_id=node.turn_id,
            attachment_refs=refs,
        )

    def path_views(self, session: Session) -> tuple[ConversationNodeView, ...]:
        tree = self._tree(session)
        return tuple(
            self.node_view(session, node.id)
            for node in tree.visible_nodes()
        )

    def attachment_refs(self, session: Session, node: MessageNode) -> tuple[dict[str, Any], ...]:
        return conversation_attachment_refs(self._tree(session), node, self.attachments)

    def _user_record(
        self,
        tree: ConversationTree,
        target: MessageNode,
        *,
        content: str,
        media_paths: Sequence[str],
        retained_refs: Sequence[str],
        attachment_metadata: Sequence[Mapping[str, Any]],
        turn_id: str,
    ) -> dict[str, Any]:
        allowed = self.attachment_refs_by_token(tree, target)
        selected: list[dict[str, Any]] = []
        selected_paths: list[str] = list(media_paths)
        for token in retained_refs:
            ref = allowed.get(token)
            if ref is None:
                raise WebUIConversationError(409, "attachment is not part of this message version")
            selected.append(dict(ref))
            path = ref.get("path")
            if isinstance(path, str):
                selected_paths.append(path)
        selected_paths = list(dict.fromkeys(selected_paths))
        input_id = f"user:{turn_id}"
        record: dict[str, Any] = {
            "role": "user",
            "content": content,
            "timestamp": datetime.now().isoformat(),
            "input_id": input_id,
            "webui_turn_id": turn_id,
            "media": selected_paths,
        }
        if selected or attachment_metadata:
            attachments: list[dict[str, Any]] = []
            for ref in selected:
                managed_id = ref.get("managed_id")
                attachments.append({
                    key: value for key, value in {
                        "managed_id": managed_id,
                        "name": ref.get("name"),
                        "kind": ref.get("kind"),
                    }.items() if value is not None
                })
            attachments.extend(deepcopy(dict(item)) for item in attachment_metadata)
            if attachments:
                record["session_message"] = {
                    "message_id": input_id,
                    "created_at_ms": int(datetime.now().timestamp() * 1000),
                    "attachments": attachments,
                }
        return record

    def attachment_refs_by_token(
        self,
        tree: ConversationTree,
        node: MessageNode,
    ) -> dict[str, dict[str, Any]]:
        session = Session(key="", conversation=tree)
        return {ref["token"]: ref for ref in self.attachment_refs(session, node)}

    @staticmethod
    def _assistant_edit_records(
        tree: ConversationTree,
        target: MessageNode,
        content: str,
    ) -> tuple[list[dict[str, Any]], tuple[str, ...]]:
        records = [(record_id, tree.record(record_id)) for record_id in target.record_ids]
        answer_indexes = [
            index
            for index, (_, record) in enumerate(records)
            if record.get("role") in {"assistant", "delivery"}
            and not record.get("tool_calls")
            and message_text(record.get("content", "")).strip()
        ]
        if not answer_indexes:
            raise WebUIConversationError(409, "assistant version has no editable answer text")
        answer_index = answer_indexes[-1]
        original = records[answer_index][1]
        replacement = {
            key: deepcopy(value)
            for key, value in original.items()
            if key not in {
                "tool_calls", "tool_call_id", "reasoning_content", "thinking_blocks",
                "provider_replay",
            }
        }
        replacement["content"] = content
        replacement["timestamp"] = datetime.now().isoformat()
        reused = tuple(
            record_id
            for index, (record_id, _) in enumerate(records)
            if index != answer_index
        )
        return [replacement], reused
