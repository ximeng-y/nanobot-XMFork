from copy import deepcopy
from dataclasses import replace

import pytest

from nanobot.session.conversation import ConversationTree, sanitize_request_descriptor
from nanobot.session.history_visibility import HIDDEN_HISTORY_META
from nanobot.session.manager import Session, SessionManager
from nanobot.session.summary import SUMMARY_CONTINUATION_TEXT, is_summary_checkpoint


@pytest.mark.parametrize("temporary", [False, True])
async def test_normal_turn_preserves_appends_and_reopens(tmp_path, temporary):
    manager = SessionManager(tmp_path)
    state = manager.state
    key = "websocket:normal"
    draft = (
        await state.register_transient(key) if temporary else await state.get(key)
    )
    draft.add_message("user", "question", input_id="input-1", webui_turn_id="turn-1")
    await state.prepare_input(draft)
    draft.add_message("assistant", "answer", webui_turn_id="turn-1")
    assert replace(draft).messages[-1]["content"] == "answer"
    await state.finish_turn(draft)
    assert [row["content"] for row in (await state.get(key)).messages] == [
        "question", "answer",
    ]
    await state.aclose()
    reopened = SessionManager(tmp_path).read_session_snapshot(key)
    if temporary:
        assert reopened is None
    else:
        assert [row["content"] for row in reopened.messages] == ["question", "answer"]
        assert [node.text for node in reopened.conversation.visible_nodes()] == [
            "question", "answer",
        ]


def test_checkpoint_commits_record_ids_and_locks_all_versions():
    tree = ConversationTree.from_messages([
        {"role": "user", "content": "original"},
        {"role": "assistant", "content": "original answer"},
    ])
    original = tree.visible_nodes()
    tree, edited = tree.edit_user(
        original[0].id, {"role": "user", "content": "edited"},
    )
    tree = tree.sync_session_messages([
        *tree.project_records(), {"role": "assistant", "content": "edited answer"},
    ])
    session = Session(key="websocket:compact", conversation=tree)
    session.project_conversation()
    invalid = deepcopy(session.messages)
    invalid[0]["content"] = "wrong prefix"
    with pytest.raises(ValueError, match="history is not a prefix"):
        tree.commit_checkpoint_for_messages(
            invalid, archive_end=2, summary="summary", last_active="now",
        )
    assert not tree.is_readonly(edited.id)
    session.commit_summary_checkpoint("summary", insert_at=2)
    checkpoint = session.conversation.checkpoints[-1]
    assert all(isinstance(record_id, str) for record_id in checkpoint.covered_record_ids)
    assert session.last_archived == 2
    assert session.metadata["_last_summary"]["text"] == "summary"
    assert all(session.conversation.is_readonly(node.id) for node in original)
    assert all(session.conversation.is_readonly(node.id) for node in tree.visible_nodes())
    session.commit_summary_checkpoint("updated summary", insert_at=len(session.messages))
    assert session.metadata["_last_summary"]["text"] == "updated summary"


def test_request_descriptor_retains_generation_choices_only():
    descriptor = sanitize_request_descriptor({
        "generation": {
            "max_tokens": 123, "temperature": 0.2, "reasoning_effort": None,
            "api_key": "fixture-secret", "access_token": "fixture-secret",
        },
        "snapshot_signature": "fixture-secret",
        "model_options": {"reasoning_effort": "high", "authorization": "fixture-secret"},
    })
    assert descriptor == {
        "generation": {"max_tokens": 123, "temperature": 0.2, "reasoning_effort": None},
        "model_options": {"reasoning_effort": "high"},
    }


def test_administrative_edit_preserves_original_version_and_descendants(tmp_path):
    manager = SessionManager(tmp_path)
    session = manager.get_or_create("websocket:admin")
    session.messages = [
        {"role": "user", "content": "original"},
        {"role": "assistant", "content": "answer"},
    ]
    manager.save(session)
    original = session.conversation.visible_nodes()[0]
    session.messages[0]["content"] = "edited"
    manager.save(session)
    assert session.conversation.node(original.id).text == "original"
    assert [row["content"] for row in session.conversation.select(original.id).project_records()] == [
        "original", "answer",
    ]
    assert session.conversation.version_position(session.conversation.visible_nodes()[0].id)[1] == 2


def test_legacy_checkpoint_anchor_preserves_archive_boundary_and_recompacts(tmp_path):
    manager = SessionManager(tmp_path)
    session = manager.get_or_create("websocket:legacy-anchor")
    session.messages = [
        {"role": "user", "content": "round1"},
        {"role": "assistant", "content": "answer1"},
        {"role": "user", "content": "round2"},
        {"role": "user", "content": SUMMARY_CONTINUATION_TEXT, HIDDEN_HISTORY_META: True},
        {"role": "assistant", "content": "answer2"},
    ]
    session.last_archived = 3
    session.metadata["_last_summary"] = {"text": "round1 and round2"}
    manager.save(session)

    reopened = manager.read_session_snapshot(session.key)
    assert reopened.last_archived == 3
    assert reopened.get_history() == [{"role": "assistant", "content": "answer2"}]
    messages, _, node_ids, record_ids = reopened.conversation.archive_batch_for_projection(
        reopened.messages,
        archive_end=len(reopened.messages),
    )
    assert [message["content"] for message in messages] == ["answer2"]
    assert node_ids and record_ids

    round2 = next(
        node for node in reopened.conversation.visible_nodes()
        if node.role == "user" and node.text == "round2"
    )
    forked = reopened.conversation.fork_tree_at(round2.id, include_target=True)
    assert forked.checkpoints
    assert forked.project_session_messages()[1] == 3

    reopened.commit_summary_checkpoint(
        "updated summary",
        insert_at=len(reopened.messages),
    )
    manager.save(reopened)
    reloaded = manager.read_session_snapshot(session.key)
    assert reloaded.last_archived == 5
    assert reloaded.metadata["_last_summary"]["text"] == "updated summary"
    assert sum(is_summary_checkpoint(message) for message in reloaded.messages) == 1


def test_legacy_archive_boundary_without_summary_survives_reopen(tmp_path):
    manager = SessionManager(tmp_path)
    session = manager.get_or_create("websocket:legacy-empty-summary")
    session.messages = [
        {"role": "user", "content": "already archived"},
        {"role": "assistant", "content": "old answer"},
    ]
    session.last_archived = 2
    manager.save(session)

    reopened = manager.read_session_snapshot(session.key)
    assert reopened.last_archived == 2
    assert "_last_summary" not in reopened.metadata
    assert reopened.get_history() == []

    reopened.add_message("user", "new question")
    manager.save(reopened)
    reloaded = manager.read_session_snapshot(session.key)
    assert reloaded.last_archived == 2
    assert reloaded.get_history() == [{"role": "user", "content": "new question"}]


def test_checkpoint_on_one_reply_version_does_not_truncate_another_version():
    tree = ConversationTree.from_messages([
        {"role": "user", "content": "shared question"},
        {"role": "assistant", "content": "first answer"},
    ])
    first_answer = tree.visible_nodes()[1]
    tree, _ = tree.add_assistant_version(
        first_answer.id,
        [{"role": "assistant", "content": "second answer"}],
        text="second answer",
    )
    session = Session(key="websocket:branch-summary", conversation=tree)
    session.project_conversation()
    session.commit_summary_checkpoint("summary for the second answer")

    reopened_first = session.conversation.select(first_answer.id)
    session.conversation = reopened_first
    session.project_conversation()

    assert session.last_archived == 0
    assert "_last_summary" not in session.metadata
    assert [
        message["content"] for message in session.get_history()
    ] == ["shared question", "first answer"]

    session.add_message("user", "follow-up on the first answer")
    session.synchronize_conversation()
    assert session.last_archived == 0
    assert [
        message["content"] for message in session.get_history()
    ] == [
        "shared question",
        "first answer",
        "follow-up on the first answer",
    ]
