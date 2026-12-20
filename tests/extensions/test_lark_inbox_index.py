"""Regression and fail-closed validation tests for Lark inbox stat-validated indexing."""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from loopx.extensions.lark import event_inbox
from loopx.extensions.lark.inbox_index import INBOX_INDEX_FILENAME


def _write_config(project: Path, *, inbox_dir: str, config_rel: str) -> Path:
    config_path = project / config_rel
    config_path.parent.mkdir(parents=True, exist_ok=True)
    config_path.write_text(
        json.dumps(
            {
                "schema_version": "lark_event_inbox_config_v0",
                "enabled": True,
                "inbox_dir": inbox_dir,
                "capture_scope": "configured_chat_all",
                "reply": {
                    "enabled": False,
                    "bot_display_name": "Demo Bot",
                    "placement_policy": "source_thread",
                    "editorial_style": "concise",
                },
                "material_review": {"enabled": True, "drain_limit": 20},
            }
        ),
        encoding="utf-8",
    )
    return config_path


def _event_payload(index: int, *, content: str = "ordinary update") -> dict[str, object]:
    return {
        "schema_version": "lark_event_inbox_event_v0",
        "event_id": f"evt_{index:06d}",
        "message_id": f"om_{index:06d}",
        "create_time": f"{1796000000000 + index}",
        "content": content,
        "sender_type": "user",
        "sender_id": "ou_sender_1",
        "mentions": [],
        "thread_context": {
            "root_message_id": f"om_{index:06d}",
            "conversation_id": "oc_demo_chat",
            "thread_id": f"omt_{index:06d}",
            "messages": [
                {
                    "message_id": f"om_{index:06d}",
                    "conversation_id": "oc_demo_chat",
                    "thread_id": f"omt_{index:06d}",
                    "position": 0,
                    "content": f"thread body {index}",
                    "sender": {"id": "ou_sender_1", "kind": "user"},
                    "created_at": "2026-12-19 00:00",
                }
            ],
            "truncated": False,
        },
    }


def test_inspect_uses_validated_sidecar_and_hydrates_only_returned_slice(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    config_path = _write_config(
        tmp_path,
        inbox_dir=".loopx/inbox/demo",
        config_rel=".loopx/inbox/demo/inbox.json",
    )
    events = [_event_payload(index) for index in range(120)]
    ingest = event_inbox.ingest_lark_event_inbox(
        project=tmp_path,
        config_path=config_path,
        events=events,
        execute=True,
    )
    assert ingest["accepted_count"] == 120

    sidecar_file = tmp_path / ".loopx/inbox/demo/.state" / INBOX_INDEX_FILENAME
    assert sidecar_file.is_file()
    sidecar_text = sidecar_file.read_text(encoding="utf-8")
    # Content-free invariant: raw private message/thread bodies must never enter the index.
    assert "ordinary update" not in sidecar_text
    assert "thread body 0" not in sidecar_text
    assert "ou_sender_1" not in sidecar_text
    assert "addressed_to_bot" not in sidecar_text
    assert sidecar_file.stat().st_mode & 0o077 == 0

    # Each scan starts cold. Count actual event file reads.
    read_paths: list[str] = []
    original_loader = event_inbox._event_from_file

    def _counting_loader(path: Path, *, include_thread_context: bool = True):
        read_paths.append(path.name)
        return original_loader(path, include_thread_context=include_thread_context)

    monkeypatch.setattr(event_inbox, "_event_from_file", _counting_loader)
    result = event_inbox.inspect_lark_event_inbox(
        project=tmp_path,
        config_path=config_path,
        limit=5,
    )
    assert result["pending_count"] == 120
    assert result["captured_count"] == 120
    assert result["invalid_count"] == 0  # inbox.json co-located in inbox_dir is not miscounted
    assert result["returned_count"] == 5
    assert [item["message_id"] for item in result["items"]] == [f"om_{i:06d}" for i in range(5)]
    assert result["items"][0]["thread_context"]["messages"][0]["content"] == "thread body 0"
    # Only the 5 returned items were read from disk, not all 120 files.
    assert len(read_paths) == 5


def test_inspect_stays_read_only_and_revalidates_modified_or_added_files(
    tmp_path: Path,
) -> None:
    config_path = _write_config(
        tmp_path,
        inbox_dir=".loopx/inbox/ro",
        config_rel=".loopx/config/ro.json",
    )
    inbox_dir = tmp_path / ".loopx/inbox/ro"
    inbox_dir.mkdir(parents=True, exist_ok=True)
    first_path = inbox_dir / "om_000001.json"
    first_path.write_text(json.dumps(_event_payload(1, content="initial")), encoding="utf-8")

    # Read-only inspect must never create a sidecar file when absent.
    result = event_inbox.inspect_lark_event_inbox(project=tmp_path, config_path=config_path, limit=10)
    assert result["pending_count"] == 1
    assert result["items"][0]["content"] == "initial"
    assert not (inbox_dir / ".state" / INBOX_INDEX_FILENAME).exists()

    # Mutating an existing file or adding a new file invalidates cached stat keys immediately.
    first_path.write_text(json.dumps(_event_payload(1, content="updated body text")), encoding="utf-8")
    second_path = inbox_dir / "om_000002.json"
    second_path.write_text(json.dumps(_event_payload(2, content="brand new")), encoding="utf-8")
    updated = event_inbox.inspect_lark_event_inbox(project=tmp_path, config_path=config_path, limit=10)
    assert updated["pending_count"] == 2
    assert [item["content"] for item in updated["items"]] == ["updated body text", "brand new"]


def test_material_only_honors_legacy_text_mention_without_mentions_field(
    tmp_path: Path,
) -> None:
    config_path = _write_config(
        tmp_path,
        inbox_dir=".loopx/inbox/legacy",
        config_rel=".loopx/config/legacy.json",
    )
    inbox_dir = tmp_path / ".loopx/inbox/legacy"
    inbox_dir.mkdir(parents=True, exist_ok=True)
    legacy_mention = {
        "schema_version": "lark_event_inbox_event_v0",
        "event_id": "evt_legacy_1",
        "message_id": "om_legacy_1",
        "create_time": "1796000000001",
        "content": "Hi @Demo Bot please review this",
        "sender_type": "user",
        "sender_id": "ou_sender_1",
    }
    plain_note = _event_payload(2, content="background note")
    (inbox_dir / "om_legacy_1.json").write_text(json.dumps(legacy_mention), encoding="utf-8")
    (inbox_dir / "om_000002.json").write_text(json.dumps(plain_note), encoding="utf-8")

    result = event_inbox.inspect_lark_event_inbox(
        project=tmp_path,
        config_path=config_path,
        limit=10,
        material_only=True,
    )
    assert result["pending_count"] == 2
    assert [item["message_id"] for item in result["items"]] == ["om_000002"]


def test_recover_history_parent_ingest_reads_only_matching_ids_and_updates_sidecar(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    config_path = _write_config(
        tmp_path,
        inbox_dir=".loopx/inbox/history",
        config_rel=".loopx/inbox/history/inbox.json",
    )
    initial = [_event_payload(index) for index in range(80)]
    first = event_inbox.ingest_lark_event_inbox(
        project=tmp_path,
        config_path=config_path,
        events=initial,
        execute=True,
        recover_history_parent=True,
    )
    assert first["accepted_count"] == 80
    sidecar_file = tmp_path / ".loopx/inbox/history/.state" / INBOX_INDEX_FILENAME
    assert sidecar_file.is_file()

    # Simulate a cold CLI turn_start_sync with 1 duplicate + 1 new event.
    read_paths: list[str] = []
    original_loader = event_inbox._event_from_file

    def _counting_loader(path: Path, *, include_thread_context: bool = True):
        read_paths.append(path.name)
        return original_loader(path, include_thread_context=include_thread_context)

    monkeypatch.setattr(event_inbox, "_event_from_file", _counting_loader)
    second = event_inbox.ingest_lark_event_inbox(
        project=tmp_path,
        config_path=config_path,
        events=[_event_payload(0), _event_payload(80)],
        execute=True,
        recover_history_parent=True,
    )
    assert second["duplicate_count"] == 1
    assert second["accepted_count"] == 1
    # Only the matching duplicate + newly written event are read from disk, not all 80 historical files.
    assert len(read_paths) <= 4


def test_preserved_mtime_cannot_revive_an_acknowledged_message(tmp_path):
    import os

    config = _write_config(tmp_path, inbox_dir=".loopx/inbox", config_rel=".loopx/inbox/inbox.json")
    inbox = config.parent
    args = dict(project=tmp_path, config_path=config)
    event_inbox.ingest_lark_event_inbox(**args, events=[_event_payload(1), _event_payload(2)], execute=True)
    event_inbox.acknowledge_lark_event_inbox(**args, message_ids=["om_000002"], execute=True)
    original = inbox / "om_000001.json"
    stamp = original.stat()
    replacement = original.with_suffix(".new")
    replacement.write_bytes(original.read_bytes().replace(b"om_000001", b"om_000002"))
    os.utime(replacement, ns=(stamp.st_atime_ns, stamp.st_mtime_ns))
    replacement.replace(original)
    assert original.stat().st_size == stamp.st_size and original.stat().st_mtime_ns == stamp.st_mtime_ns

    seen = event_inbox.inspect_lark_event_inbox(**args)
    assert (seen["captured_count"], seen["pending_count"], seen["items"]) == (1, 0, [])
    preview = event_inbox.ingest_lark_event_inbox(**args, events=[_event_payload(1)], execute=False)
    assert preview["accepted_count"] == 1 and preview["duplicate_count"] == 0


def test_legacy_copy_cannot_override_the_topic_selected_by_reply(tmp_path):
    config = _write_config(tmp_path, inbox_dir=".loopx/inbox", config_rel=".loopx/inbox/inbox.json")
    entry = _event_payload(1)
    (config.parent / "00-legacy.json").write_text(json.dumps(entry))
    canonical = {**entry, "thread_id": "omt_canonical"}
    (config.parent / "om_000001.json").write_text(json.dumps(canonical))
    result = event_inbox.inspect_lark_event_inbox(project=tmp_path, config_path=config)
    assert result["captured_count"] == result["pending_count"] == 1
    assert result["items"][0].get("thread_id") == "omt_canonical"


def test_unreadable_event_can_be_retried_without_a_metadata_change(tmp_path, monkeypatch):
    config = _write_config(tmp_path, inbox_dir=".loopx/inbox", config_rel=".loopx/inbox/inbox.json")
    args = dict(project=tmp_path, config_path=config)
    path = config.parent / "om_000001.json"
    path.write_text(json.dumps(_event_payload(1)))
    original = Path.read_text

    def temporarily_unavailable(self, *a, **kw):
        if self.name == path.name:
            raise OSError("temporary read failure")
        return original(self, *a, **kw)

    with monkeypatch.context() as mp:
        mp.setattr(Path, "read_text", temporarily_unavailable)
        first = event_inbox.inspect_lark_event_inbox(**args)
        assert first["pending_count"] == 0 and first["invalid_count"] == 1
    retry = event_inbox.inspect_lark_event_inbox(**args)
    assert retry["pending_count"] == 1 and retry["invalid_count"] == 0


def test_disposable_index_rebuilds_on_ingest_and_never_on_read(tmp_path):
    config = _write_config(tmp_path, inbox_dir=".loopx/inbox", config_rel=".loopx/inbox/inbox.json")
    args = dict(project=tmp_path, config_path=config)
    event_inbox.ingest_lark_event_inbox(**args, events=[_event_payload(1)], execute=True)
    cache = config.parent / ".state" / INBOX_INDEX_FILENAME
    cache.write_bytes(b"{")
    assert event_inbox.inspect_lark_event_inbox(**args)["returned_count"] == 1
    assert cache.read_bytes() == b"{"
    event_inbox.ingest_lark_event_inbox(**args, events=[_event_payload(2)], execute=True)
    assert set(json.loads(cache.read_text())) == {"om_000001", "om_000002"}
    (config.parent / "om_000001.json").unlink()
    remaining = event_inbox.inspect_lark_event_inbox(**args, limit=0)
    assert [item["message_id"] for item in remaining["items"]] == ["om_000002"]
