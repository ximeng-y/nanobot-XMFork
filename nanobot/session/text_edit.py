"""原位修改助手文本，保留消息身份、附件和版本树。"""

from __future__ import annotations

from collections.abc import Callable
from copy import deepcopy
from dataclasses import replace
from typing import Any, cast

from nanobot.session.conversation import MessageNode
from nanobot.session.manager import Session
from nanobot.session.message_content import message_text


def assistant_text_target(
    session: Session, *, node_id: str | None, turn_id: str | None, record_id: str | None = None,
) -> tuple[MessageNode | None, str | int, str]:
    tree = session.conversation
    if tree is not None:
        node = tree.nodes.get(node_id) if node_id else next((
            item for item in reversed(tree.visible_nodes())
            if item.role in {"assistant", "delivery"} and item.turn_id == turn_id
        ), None)
        if node is None or node.role not in {"assistant", "delivery"}:
            raise ValueError("assistant_message_not_found")
        if turn_id is not None and node.turn_id != turn_id:
            raise ValueError("assistant_message_not_found")
        if tree.is_readonly(node.id):
            raise ValueError("readonly_message")
        for key in reversed(node.record_ids):
            if record_id is not None and key != record_id:
                continue
            record = tree.record(key)
            if record.get("role") in {"assistant", "delivery"} and not record.get("tool_calls"):
                return node, key, message_text(record.get("content"))
        raise ValueError("assistant_message_not_found")
    if node_id:
        raise ValueError("assistant_message_not_found")
    for position in range(len(session.messages) - 1, -1, -1):
        record = session.messages[position]
        raw_metadata = record.get("_meta")
        metadata = cast(dict[str, Any], raw_metadata) if isinstance(raw_metadata, dict) else {}
        if (
            record.get("role") == "assistant" and not record.get("tool_calls")
            and (record.get("webui_turn_id") or record.get("turn_id") or metadata.get("turn_id") or metadata.get("webui_turn_id")) == turn_id
        ):
            if position < session.last_archived:
                raise ValueError("readonly_message")
            return None, position, message_text(record.get("content"))
    raise ValueError("assistant_message_not_found")


def text_change_range(old: str, new: str) -> tuple[int, int, str]:
    start = 0
    while start < min(len(old), len(new)) and old[start] == new[start]:
        start += 1
    suffix = 0
    while suffix < min(len(old), len(new)) - start and old[-1 - suffix] == new[-1 - suffix]:
        suffix += 1
    return start, len(old) - suffix, new[start:len(new) - suffix if suffix else len(new)]


def with_message_text(record: dict[str, Any], text: str) -> dict[str, Any]:
    result = deepcopy(record)
    original_text = message_text(record.get("content"))
    content = result.get("content")
    if isinstance(content, list):
        blocks = cast(list[object], content)
        indices = [
            index for index, value in enumerate(blocks)
            if isinstance(value, dict) and cast(dict[str, object], value).get("type") == "text"
            and isinstance(cast(dict[str, object], value).get("text"), str)
        ]
        old = message_text(blocks)
        start, end, replacement = text_change_range(old, text)
        offset = 0
        for index in indices:
            block = cast(dict[str, Any], blocks[index])
            value = str(block["text"])
            if offset <= start <= end <= offset + len(value):
                block["text"] = value[:start - offset] + replacement + value[end - offset:]
                if text != original_text:
                    # 正文真的变了，旧原生载荷不再描述这条消息。
                    result.pop("provider_replay", None)
                return result
            offset += len(value) + 1
        raise ValueError("assistant_text_projection_mismatch")
    result["content"] = text
    if text != original_text:
        result.pop("provider_replay", None)
    return result


def edit_assistant_text(
    session: Session, *, node_id: str | None, turn_id: str | None, transform: Callable[[str], str],
    record_id: str | None = None,
) -> tuple[MessageNode | None, str, str]:
    node, target_id, old = assistant_text_target(session, node_id=node_id, turn_id=turn_id, record_id=record_id)
    new = transform(old)
    tree = session.conversation
    if node is not None and tree is not None:
        assert isinstance(target_id, str)
        records = dict(tree.records)
        records[target_id] = replace(records[target_id], message=with_message_text(records[target_id].message, new))
        nodes = dict(tree.nodes)
        # 节点的展示文本由它持有的助手记录组成，不产生新版本。
        texts = [
            message_text(records[key].message.get("content"))
            for key in node.record_ids
            if records[key].message.get("role") in {"assistant", "delivery"}
        ]
        nodes[node.id] = replace(node, text="\n".join(value for value in texts if value))
        session.conversation = replace(tree, nodes=nodes, records=records)
        session.project_conversation()
    else:
        assert isinstance(target_id, int)
        session.messages[target_id] = with_message_text(session.messages[target_id], new)
    return node, old, new
