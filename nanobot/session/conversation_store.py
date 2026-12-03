"""SQLite persistence helpers for normalized conversation message trees."""

from __future__ import annotations

import json
import sqlite3
from dataclasses import asdict
from typing import Any, cast

from nanobot.session.conversation import (
    ConversationRole,
    ConversationTree,
    MessageNode,
    MessageRecord,
    SummaryCheckpoint,
)


def create_schema(db: sqlite3.Connection) -> None:
    db.execute("""CREATE TABLE conversation_records (
        session_key TEXT NOT NULL REFERENCES sessions(key) ON DELETE CASCADE,
        record_id TEXT NOT NULL,
        record TEXT NOT NULL,
        PRIMARY KEY (session_key, record_id)
    )""")
    db.execute("""CREATE TABLE conversation_nodes (
        session_key TEXT NOT NULL REFERENCES sessions(key) ON DELETE CASCADE,
        node_id TEXT NOT NULL,
        parent_id TEXT,
        version_group_id TEXT NOT NULL,
        role TEXT NOT NULL,
        position INTEGER NOT NULL,
        record_ids TEXT NOT NULL,
        text TEXT NOT NULL,
        attachment_ids TEXT NOT NULL,
        trigger_input_id TEXT,
        turn_id TEXT,
        request_descriptor TEXT NOT NULL,
        response_input_ids TEXT NOT NULL,
        selected_child_id TEXT,
        created_at TEXT NOT NULL,
        visible INTEGER NOT NULL,
        PRIMARY KEY (session_key, node_id)
    )""")
    db.execute("""CREATE TABLE conversation_state (
        session_key TEXT PRIMARY KEY REFERENCES sessions(key) ON DELETE CASCADE,
        root_node_id TEXT,
        active_leaf_id TEXT,
        checkpoints TEXT NOT NULL,
        archived_record_ids TEXT NOT NULL
    )""")
    db.execute("""CREATE INDEX conversation_nodes_group
        ON conversation_nodes(session_key, version_group_id, created_at)""")


def _json(value: object) -> str:
    return json.dumps(value, ensure_ascii=False, allow_nan=False, separators=(",", ":"))


def _load_json(value: str) -> object:
    return json.loads(value)


def _string_tuple(value: object) -> tuple[str, ...]:
    if not isinstance(value, list):
        raise ValueError("conversation field must be a list")
    return tuple(item for item in cast(list[object], value) if isinstance(item, str))


def _object(value: object) -> dict[str, Any]:
    if not isinstance(value, dict):
        raise ValueError("conversation field must be an object")
    return cast(dict[str, Any], value)


def has_tree(db: sqlite3.Connection, session_key: str) -> bool:
    return db.execute(
        "SELECT 1 FROM conversation_state WHERE session_key=?", (session_key,)
    ).fetchone() is not None


def load_tree(db: sqlite3.Connection, session_key: str) -> ConversationTree | None:
    state = db.execute(
        """SELECT root_node_id, active_leaf_id, checkpoints, archived_record_ids
           FROM conversation_state WHERE session_key=?""",
        (session_key,),
    ).fetchone()
    if state is None:
        return None
    records = {
        row[0]: MessageRecord(row[0], _object(_load_json(row[1])))
        for row in db.execute(
            """SELECT record_id, record FROM conversation_records
               WHERE session_key=? ORDER BY record_id""",
            (session_key,),
        )
    }
    nodes: dict[str, MessageNode] = {}
    for row in db.execute(
        """SELECT node_id, parent_id, version_group_id, role, position,
                  record_ids, text, attachment_ids, trigger_input_id,
                  turn_id, request_descriptor, response_input_ids, selected_child_id,
                  created_at, visible
           FROM conversation_nodes WHERE session_key=? ORDER BY rowid""",
        (session_key,),
    ):
        role = str(row[3])
        if role not in {"user", "assistant", "delivery", "internal"}:
            raise ValueError("invalid stored conversation role")
        node = MessageNode(
            id=str(row[0]),
            parent_id=str(row[1]) if row[1] is not None else None,
            version_group_id=str(row[2]),
            role=cast(ConversationRole, role),
            position=int(row[4]),
            record_ids=_string_tuple(_load_json(row[5])),
            text=str(row[6]),
            attachment_ids=_string_tuple(_load_json(row[7])),
            trigger_input_id=str(row[8]) if row[8] is not None else None,
            turn_id=str(row[9]) if row[9] is not None else None,
            request_descriptor=_object(_load_json(row[10])),
            response_input_ids=_string_tuple(_load_json(row[11])),
            selected_child_id=str(row[12]) if row[12] is not None else None,
            created_at=str(row[13]),
            visible=bool(row[14]),
        )
        nodes[node.id] = node
    checkpoints_raw = _load_json(state[2])
    if not isinstance(checkpoints_raw, list):
        raise ValueError("conversation checkpoints must be a list")
    checkpoints: list[SummaryCheckpoint] = []
    for item in cast(list[object], checkpoints_raw):
        payload = _object(item)
        checkpoints.append(SummaryCheckpoint(
            summary=str(payload.get("summary", "")),
            source_node_ids=_string_tuple(payload.get("source_node_ids")),
            source_record_ids=_string_tuple(payload.get("source_record_ids")),
            covered_record_ids=_string_tuple(
                payload.get("covered_record_ids", payload.get("source_record_ids"))
            ),
            covered_node_ids=_string_tuple(payload.get("covered_node_ids")),
            boundary_node_id=(
                str(payload["boundary_node_id"])
                if isinstance(payload.get("boundary_node_id"), str)
                else None
            ),
            readonly_through=int(payload.get("readonly_through", -1)),
            last_active=str(payload.get("last_active", "")),
            created_at=str(payload.get("created_at", "")),
        ))
    tree = ConversationTree(
        nodes=nodes,
        records=records,
        root_node_id=str(state[0]) if state[0] is not None else None,
        active_leaf_id=str(state[1]) if state[1] is not None else None,
        checkpoints=tuple(checkpoints),
        archived_record_ids=_string_tuple(_load_json(state[3])),
    )
    tree.selected_path()
    return tree


def save_tree(db: sqlite3.Connection, session_key: str, tree: ConversationTree) -> None:
    """Upsert only new or changed records and nodes; old versions are never deleted."""
    tree.selected_path()
    db.executemany(
        """INSERT INTO conversation_records (session_key, record_id, record)
           VALUES (?, ?, ?)
           ON CONFLICT(session_key, record_id) DO UPDATE SET record=excluded.record
           WHERE conversation_records.record != excluded.record""",
        [
            (session_key, record.id, _json(record.message))
            for record in tree.records.values()
        ],
    )
    db.executemany(
        """INSERT INTO conversation_nodes (
               session_key, node_id, parent_id, version_group_id, role, position,
               record_ids, text, attachment_ids, trigger_input_id, turn_id, request_descriptor,
               response_input_ids, selected_child_id, created_at, visible
           ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
           ON CONFLICT(session_key, node_id) DO UPDATE SET
               parent_id=excluded.parent_id,
               version_group_id=excluded.version_group_id,
               role=excluded.role,
               position=excluded.position,
               record_ids=excluded.record_ids,
               text=excluded.text,
               attachment_ids=excluded.attachment_ids,
               trigger_input_id=excluded.trigger_input_id,
               turn_id=excluded.turn_id,
               request_descriptor=excluded.request_descriptor,
               response_input_ids=excluded.response_input_ids,
               selected_child_id=excluded.selected_child_id,
               visible=excluded.visible""",
        [
            (
                session_key,
                node.id,
                node.parent_id,
                node.version_group_id,
                node.role,
                node.position,
                _json(list(node.record_ids)),
                node.text,
                _json(list(node.attachment_ids)),
                node.trigger_input_id,
                node.turn_id,
                _json(node.request_descriptor),
                _json(list(node.response_input_ids)),
                node.selected_child_id,
                node.created_at,
                int(node.visible),
            )
            for node in tree.nodes.values()
        ],
    )
    db.execute(
        """INSERT INTO conversation_state (
               session_key, root_node_id, active_leaf_id, checkpoints,
               archived_record_ids
           ) VALUES (?, ?, ?, ?, ?)
           ON CONFLICT(session_key) DO UPDATE SET
               root_node_id=excluded.root_node_id,
               active_leaf_id=excluded.active_leaf_id,
               checkpoints=excluded.checkpoints,
               archived_record_ids=excluded.archived_record_ids""",
        (
            session_key,
            tree.root_node_id,
            tree.active_leaf_id,
            _json([asdict(checkpoint) for checkpoint in tree.checkpoints]),
            _json(list(tree.archived_record_ids)),
        ),
    )


def delete_tree(db: sqlite3.Connection, session_key: str) -> None:
    """Remove a rejected prepared mutation before restoring its previous tree."""
    db.execute("DELETE FROM conversation_state WHERE session_key=?", (session_key,))
    db.execute("DELETE FROM conversation_nodes WHERE session_key=?", (session_key,))
    db.execute("DELETE FROM conversation_records WHERE session_key=?", (session_key,))
