from __future__ import annotations

from pathlib import Path

import pytest

import nanobot.attachments.service as service_module
from nanobot.attachments.references import (
    AttachmentReferenceScan,
    SessionAttachmentReferences,
)
from nanobot.attachments.service import AttachmentService
from nanobot.attachments.store import AttachmentFileSpec


def _service(tmp_path: Path) -> AttachmentService:
    return AttachmentService(
        data_dir=tmp_path / "data",
        sessions_root=tmp_path / "sessions",
    )


def _write_file(path: Path) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"fixture")
    return path


def _scan(sessions: dict[str, SessionAttachmentReferences]) -> AttachmentReferenceScan:
    return AttachmentReferenceScan(sessions=sessions)


def _reference_keys(service: AttachmentService, attachment_id: str) -> set[tuple[str, str]]:
    return {
        (reference.key, reference.title)
        for reference in service.store.get(attachment_id).references
    }


def test_reconcile_indexes_shared_paths_and_managed_ids_with_linear_canonical_calls(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    service = _service(tmp_path)
    attachment_paths = [
        _write_file(service.data_dir / "media" / "fixtures" / f"attachment-{index}.bin")
        for index in range(12)
    ]
    records = [
        service.store.register(
            name=path.name,
            kind="file",
            source="upload",
            files=[AttachmentFileSpec(path)],
            attachment_id=f"att_{index:02d}",
        )
        for index, path in enumerate(attachment_paths)
    ]
    shared_external_paths = [
        str(tmp_path / "workspace" / f"shared-{index}.png")
        for index in range(12)
    ]
    sessions: dict[str, SessionAttachmentReferences] = {}
    for index in range(8):
        key = f"websocket:perf-{index}"
        sessions[key] = SessionAttachmentReferences(
            key=key,
            title=f"perf {index}",
            paths=frozenset({
                shared_external_paths[index],
                shared_external_paths[(index + 4) % len(shared_external_paths)],
                shared_external_paths[(index + 8) % len(shared_external_paths)],
                str(attachment_paths[0]),
                str(attachment_paths[index]),
            }),
            managed_ids=frozenset({
                records[index].id,
                records[(index + 4) % len(records)].id,
                records[(index + 8) % len(records)].id,
            }),
        )
    scan = _scan(sessions)
    unique_paths = {path for session in sessions.values() for path in session.paths}
    expected = {
        record.id: {
            (session.key, session.title)
            for session in sessions.values()
            if str(path) in session.paths or record.id in session.managed_ids
        }
        for record, path in zip(records, attachment_paths, strict=True)
    }

    real_canonical_path = service_module._canonical_path
    canonical_calls = 0

    def counting_canonical_path(value: str | Path) -> str:
        nonlocal canonical_calls
        canonical_calls += 1
        return real_canonical_path(value)

    monkeypatch.setattr(service_module, "_canonical_path", counting_canonical_path)
    monkeypatch.setattr(
        service_module,
        "scan_session_references",
        lambda *args, **kwargs: scan,
    )

    assert service.reconcile() is scan
    assert {
        record.id: _reference_keys(service, record.id)
        for record in records
    } == expected
    linear_bound = 4 * (len(unique_paths) + len(attachment_paths) + len(records))
    assert canonical_calls <= linear_bound


def test_reconcile_rebuilds_session_references_between_scans(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    service = _service(tmp_path)
    path = _write_file(service.data_dir / "media" / "fixtures" / "rotating.bin")
    record = service.store.register(
        name=path.name,
        kind="file",
        source="upload",
        files=[AttachmentFileSpec(path)],
    )
    old_scan = _scan({
        "websocket:old": SessionAttachmentReferences(
            key="websocket:old",
            title="Old",
            paths=frozenset({str(path)}),
        ),
    })
    new_scan = _scan({
        "websocket:new": SessionAttachmentReferences(
            key="websocket:new",
            title="New",
            managed_ids=frozenset({record.id}),
        ),
    })
    current_scan = old_scan
    monkeypatch.setattr(
        service_module,
        "scan_session_references",
        lambda *args, **kwargs: current_scan,
    )

    service.reconcile()
    assert _reference_keys(service, record.id) == {("websocket:old", "Old")}

    current_scan = new_scan
    service.reconcile()
    assert _reference_keys(service, record.id) == {("websocket:new", "New")}


def test_reconcile_preserves_source_path_and_generated_source_references(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    service = _service(tmp_path)
    snapshot_source = _write_file(tmp_path / "workspace" / "source.png")
    snapshot_path = _write_file(service.data_dir / "session-images" / ("a" * 64))
    source_path = _write_file(service.data_dir / "media" / "generated" / "source-image.bin")
    generated_path = _write_file(service.data_dir / "media" / "generated" / "output-image.bin")

    snapshot = service.store.register(
        name=snapshot_path.name,
        kind="image",
        source="image_snapshot",
        files=[AttachmentFileSpec(snapshot_path)],
        metadata={"source_path": str(snapshot_source)},
        attachment_id="snap_source_path",
    )
    generated_source = service.store.register(
        name=source_path.name,
        kind="image",
        source="upload",
        files=[AttachmentFileSpec(source_path)],
        attachment_id="att_generated_source",
    )
    generated = service.store.register(
        name=generated_path.name,
        kind="image",
        source="generated",
        files=[AttachmentFileSpec(generated_path)],
        metadata={"source_images": [str(source_path)]},
        attachment_id="gen_source_images",
    )
    scan = _scan({
        "websocket:snapshot": SessionAttachmentReferences(
            key="websocket:snapshot",
            title="Snapshot",
            paths=frozenset({str(snapshot_source)}),
        ),
        "websocket:generated": SessionAttachmentReferences(
            key="websocket:generated",
            title="Generated",
            managed_ids=frozenset({generated.id}),
        ),
    })
    monkeypatch.setattr(
        service_module,
        "scan_session_references",
        lambda *args, **kwargs: scan,
    )

    service.reconcile()

    assert _reference_keys(service, snapshot.id) == {
        ("websocket:snapshot", "Snapshot"),
    }
    assert _reference_keys(service, generated.id) == {
        ("websocket:generated", "Generated"),
    }
    assert _reference_keys(service, generated_source.id) == {
        ("websocket:generated", "Generated"),
    }
