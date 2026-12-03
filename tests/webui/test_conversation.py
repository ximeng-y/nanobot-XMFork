from nanobot.attachments.service import AttachmentService
from nanobot.runtime_context import (
    RUNTIME_CONTEXT_HISTORY_META,
    RuntimeContextBlock,
    append_runtime_context,
)
from nanobot.session.manager import SessionManager
from nanobot.webui.conversation import WebUIConversationService


async def test_retry_and_editor_use_public_input_and_keep_original_suffix(tmp_path):
    manager = SessionManager(tmp_path)
    service = WebUIConversationService(
        manager,
        AttachmentService(data_dir=tmp_path / "data", sessions_root=manager.sessions_dir),
    )
    content, marker = append_runtime_context(
        "question", [RuntimeContextBlock(source="quote", content="hidden quote")],
    )
    media = str(tmp_path / "attachment.txt")
    draft = await manager.state.get("websocket:versions")
    draft.pending_request_descriptor = {"generation": {"max_tokens": 123}}
    draft.messages = [
        {
            "role": "user", "content": content, RUNTIME_CONTEXT_HISTORY_META: marker,
            "input_id": "input-1", "webui_turn_id": "turn-1", "media": [media],
        },
        {"role": "assistant", "content": "answer", "webui_turn_id": "turn-1"},
        {"role": "user", "content": "follow-up"},
        {"role": "assistant", "content": "follow-up answer"},
    ]
    await manager.state.finish_turn(draft)
    original = service.path_views(draft)
    assert original[0].text == "question"
    prepared = await service.prepare_retry(
        "versions", original[1].node_id, expected_revision=draft.revision, turn_id="retry-1",
    )
    assert prepared.content == "question"
    assert prepared.media == (media,)
    assert prepared.trigger.request_descriptor["generation"]["max_tokens"] == 123
    retry = prepared.session
    retry.add_message("assistant", "retry answer", webui_turn_id="retry-1")
    await manager.state.finish_turn(retry)
    restored, _, _ = await service.select_version(
        "versions", original[0].node_id, expected_revision=retry.revision,
    )
    assert [node.text for node in service.path_views(restored)] == ["question", "retry answer"]
    restored, _, _ = await service.select_version(
        "versions", original[1].node_id, expected_revision=restored.revision,
    )
    assert [node.text for node in service.path_views(restored)] == [
        "question", "answer", "follow-up", "follow-up answer",
    ]
    edited = await service.prepare_user_edit(
        "versions", original[0].node_id, content="edited question", media_paths=(),
        retained_refs=(f"path:{media}",), attachment_metadata=(),
        expected_revision=restored.revision, turn_id="edit-1",
    )
    assert edited.media == (media,)
    edited.session.add_message("assistant", "edited answer", webui_turn_id="edit-1")
    await manager.state.finish_turn(edited.session)
    fork = await manager.state.fork(
        edited.session.key, "websocket:fork", node_id=edited.node.node_id, include_target=True,
    )
    assert [row["content"] for row in fork.messages] == ["edited question"]
    assert service.path_views(fork)[0].attachment_refs[0]["path"] == media
    restored, _, _ = await service.select_version(
        "versions", original[0].node_id, expected_revision=edited.session.revision,
    )
    assert [node.text for node in service.path_views(restored)] == [
        "question", "answer", "follow-up", "follow-up answer",
    ]
    saved, _, _ = await service.save_assistant_edit(
        "versions", original[1].node_id, content="manually corrected",
        expected_revision=restored.revision,
    )
    assert [node.text for node in service.path_views(saved)] == ["question", "manually corrected"]
    await manager.state.aclose()
