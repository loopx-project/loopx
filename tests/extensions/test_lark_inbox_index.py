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


def test_full_pending_scan_reads_cold_captures_once_and_preserves_thread(tmp_path, monkeypatch):
    config = _write_config(tmp_path, inbox_dir=".loopx/inbox", config_rel=".loopx/inbox/inbox.json")
    args = dict(project=tmp_path, config_path=config)
    for i in (1, 2, 3):
        (config.parent / f"om_{i:06d}.json").write_text(json.dumps(_event_payload(i)))
    (config.parent / "00-legacy.json").write_text(json.dumps(_event_payload(2, content="obsolete")))
    event_inbox.acknowledge_lark_event_inbox(**args, message_ids=["om_000001"], execute=True)
    reads = []
    load = event_inbox._event_from_file

    def observe(path, *, include_thread_context=True):
        reads.append((path.name, include_thread_context))
        return load(path, include_thread_context=include_thread_context)

    monkeypatch.setattr(event_inbox, "_event_from_file", observe)
    result = event_inbox.inspect_lark_event_inbox(**args, limit=0)
    assert [item["message_id"] for item in result["items"]] == ["om_000002", "om_000003"]
    assert result["items"][0]["content"] == "ordinary update"
    assert result["items"][0]["thread_context"]["messages"][0]["content"] == "thread body 2"
    assert reads == [
        ("00-legacy.json", False), ("om_000001.json", False),
        ("om_000002.json", True), ("om_000003.json", True),
    ]
    assert not (config.parent / ".state" / INBOX_INDEX_FILENAME).exists()
    reads.clear()
    event_inbox.inspect_lark_event_inbox(**args, limit=1)
    assert [name for name, full in reads if full] == ["om_000002.json"]


@pytest.mark.parametrize("change", ["replace", "remove", "different_id"])
def test_full_pending_scan_rechecks_canonical_source_before_return(tmp_path, monkeypatch, change):
    import os

    config = _write_config(tmp_path, inbox_dir=".loopx/inbox", config_rel=".loopx/inbox/inbox.json")
    path = config.parent / "om_000001.json"
    path.write_text(json.dumps(_event_payload(1, content="old")))
    scan = event_inbox._captured_files

    def concurrent_scan(*args, **kwargs):
        result = scan(*args, **kwargs)
        if change == "remove":
            path.unlink()
        else:
            updated = path.with_suffix(".new")
            updated.write_text(json.dumps(_event_payload(2 if change == "different_id" else 1, content="new")))
            st = path.stat()
            os.utime(updated, ns=(st.st_atime_ns, st.st_mtime_ns))
            updated.replace(path)
        return result

    monkeypatch.setattr(event_inbox, "_captured_files", concurrent_scan)
    result = event_inbox.inspect_lark_event_inbox(project=tmp_path, config_path=config, limit=0)
    assert [item["content"] for item in result["items"]] == (["new"] if change == "replace" else [])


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


def _urgency_config(project):
    path = _write_config(project, inbox_dir=".loopx/inbox/demo", config_rel=".loopx/inbox/demo/inbox.json")
    payload = json.loads(path.read_text())
    payload["reply"].update(enabled=True, sender_profile="demo-bot", sender_identity="bot", chat_id="oc_demo_1")
    path.write_text(json.dumps(payload))
    return dict(project=project, config_path=path)


def test_urgency_reuses_ingested_ambient_files_and_checks_live_attention(tmp_path, monkeypatch):
    args = _urgency_config(tmp_path)
    inbox = args["config_path"].parent
    events = [dict(_event_payload(i), attachment_count=i % 3) for i in range(30)]
    events[-1].update(content="Can you check this?", mentions=[{"name": "Demo Bot"}])
    events[-2].update(parent_id="om_parent", reply_context_verified=True, reply_to_bot=True)
    event_inbox.ingest_lark_event_inbox(**args, events=events, execute=True)
    cache = inbox / ".state" / INBOX_INDEX_FILENAME
    before = cache.read_bytes()
    reads = []
    original = Path.read_text

    def observe(path, *a, **kw):
        if path.parent == inbox.resolve() and path.stem.startswith("om_"):
            reads.append(path.name)
        return original(path, *a, **kw)

    monkeypatch.setattr(Path, "read_text", observe)
    for _ in range(2):
        reads.clear()
        result = event_inbox.project_lark_event_inbox_urgency(**args)
        assert result["pending_count"] == 30
        assert result["direct_question_count"] == result["reply_to_bot_count"] == 1
        assert result["reply_due"] and result["attention_required_count"] == 2
        assert result["material_review_count"] == 28
        assert result["material_attachment_count"] == sum(i % 3 for i in range(28))
        assert not result["local_private_content_returned"]
        assert sorted(reads) == ["om_000028.json", "om_000029.json"]

    event_inbox.acknowledge_lark_event_inbox(**args, message_ids=["om_000028", "om_000029"], execute=True)
    reads.clear()
    after = event_inbox.project_lark_event_inbox_urgency(**args)
    assert after["pending_count"] == 28 and not after["reply_due"]
    assert reads == [] and cache.read_bytes() == before


def test_urgency_rechecks_replaced_files_and_uses_the_same_source_as_drain(tmp_path):
    import os

    args = _urgency_config(tmp_path)
    inbox = args["config_path"].parent
    event_inbox.ingest_lark_event_inbox(**args, events=[_event_payload(1, content="Is this ready?")], execute=True)
    assert not event_inbox.project_lark_event_inbox_urgency(**args)["reply_due"]
    path = inbox / "om_000001.json"
    old = json.loads(path.read_text())
    alternate = path.with_suffix(".new")
    alternate.write_text(json.dumps({**old, "addressed_to_bot": True}, separators=(",", ":")))
    stamp = path.stat()
    assert alternate.stat().st_size <= stamp.st_size
    with alternate.open("ab") as stream:
        stream.write(b" " * (stamp.st_size - alternate.stat().st_size))
    os.utime(alternate, ns=(stamp.st_atime_ns, stamp.st_mtime_ns))
    alternate.replace(path)
    assert path.stat().st_size == stamp.st_size and path.stat().st_mtime_ns == stamp.st_mtime_ns
    assert event_inbox.project_lark_event_inbox_urgency(**args)["reply_due"]
    (inbox / "00-legacy.json").write_text(json.dumps(old))
    assert event_inbox.inspect_lark_event_inbox(**args)["items"][0]["addressed_to_bot"]
    assert event_inbox.project_lark_event_inbox_urgency(**args)["direct_question_count"] == 1


def test_urgency_retries_failed_reads_and_respects_addressed_only(tmp_path, monkeypatch):
    args = _urgency_config(tmp_path)
    config = args["config_path"]
    inbox = config.parent
    event_inbox.ingest_lark_event_inbox(**args, events=[_event_payload(1, content="Ready?")], execute=True)
    assert not event_inbox.project_lark_event_inbox_urgency(**args)["reply_due"]
    obj = json.loads(config.read_text())
    obj.update(capture_scope="addressed_only", material_review={"enabled": False})
    config.write_text(json.dumps(obj))
    cache = inbox / ".state" / INBOX_INDEX_FILENAME
    cache.write_text("{")
    original = Path.read_text

    def unavailable(path, *a, **kw):
        if path.name == "om_000001.json":
            raise OSError("transient")
        return original(path, *a, **kw)

    with monkeypatch.context() as patch:
        patch.setattr(Path, "read_text", unavailable)
        assert event_inbox.project_lark_event_inbox_urgency(**args)["pending_count"] == 0
    assert event_inbox.project_lark_event_inbox_urgency(**args)["direct_question_count"] == 1
    assert cache.read_text() == "{"


@pytest.mark.parametrize("flag", ["historical_context_only", "worker_co_addressed", "bot_loop_guarded"])
def test_context_only_question_cannot_wake_reply_even_on_addressed_routes(tmp_path, flag):
    args = _urgency_config(tmp_path)
    config = args["config_path"]
    obj = json.loads(config.read_text())
    obj.update(capture_scope="addressed_only", material_review={"enabled": False})
    config.write_text(json.dumps(obj))
    event = dict(_event_payload(1, content="Reply?"), parent_id="om_parent",
                 reply_context_verified=True, reply_to_bot=True, addressed_to_bot=True)
    event[flag] = True
    (config.parent / "om_000001.json").write_text(json.dumps(event))
    result = event_inbox.project_lark_event_inbox_urgency(**args)
    assert not result["reply_due"] and not result["attention_required_count"]
    assert result["material_review_count"] == result["pending_count"] == 1


def test_urgency_handles_old_and_invalid_index_entries_without_writing(tmp_path):
    args = _urgency_config(tmp_path)
    inbox = args["config_path"].parent
    event = dict(_event_payload(1, content="Please check?"), mentions=[{"name": "Demo Bot"}])
    event_inbox.ingest_lark_event_inbox(**args, events=[event], execute=True)
    cache = inbox / ".state" / INBOX_INDEX_FILENAME
    original = json.loads(cache.read_text())["om_000001"]
    for entry in (original[:2], [*original[:2], True], [*original[:2], -1], [*original[:2], 51]):
        cache.write_text(json.dumps({"om_000001": entry}))
        before = cache.read_bytes()
        assert event_inbox.project_lark_event_inbox_urgency(**args)["reply_due"]
        assert cache.read_bytes() == before
    (inbox / "processed.json").write_text(json.dumps({
        "schema_version": event_inbox.PROCESSED_SCHEMA_VERSION, "message_ids": "om_000001",
    }))
    with pytest.raises(ValueError, match="processed-state"):
        event_inbox.project_lark_event_inbox_urgency(**args)


@pytest.mark.parametrize("corruption", ["truncated", "null_entry"])
def test_unreadable_reply_receipt_cannot_be_treated_as_a_new_material(tmp_path: Path, corruption: str) -> None:
    from loopx.extensions.lark.inbox_reply import read_verified_reply_receipt, record_verified_reply_receipt
    from loopx.extensions.lark.routed_inbox import (
        material_review_page,
        material_review_page_existing_receipts,
        verify_material_review_page,
    )

    config = _write_config(tmp_path, inbox_dir=".loopx/inbox/demo", config_rel=".loopx/config/demo.json")
    scope = {"project": tmp_path, "config_path": config}
    event_inbox.ingest_lark_event_inbox(**scope, events=[_event_payload(1)], execute=True)
    page = material_review_page(**scope, limit=1)
    source = event_inbox.load_lark_event_inbox_config(**scope)
    event = page["items"][0]
    assert record_verified_reply_receipt(
        source, event["message_id"], event_id=event["event_id"],
        provider_receipt="sha256:" + "1" * 64, reply_message_id="om_reply_000001",
    )
    ledger = source["inbox_path"] / "replies/receipts.json"
    valid = ledger.read_bytes()
    damaged = json.loads(valid)
    damaged["receipts"][event["message_id"]] = None
    ledger.write_bytes(b"{" if corruption == "truncated" else json.dumps(damaged).encode())
    assert read_verified_reply_receipt(source, event["message_id"])["status"] == "readback_unavailable"
    with pytest.raises(ValueError, match="receipt"):
        material_review_page_existing_receipts(**scope, page=page)
    assert not verify_material_review_page(**scope, page=page, expected=page["material_review_page_ref"])["ok"]
    ledger.write_bytes(valid)
    assert material_review_page_existing_receipts(**scope, page=page) == [
        {"message_id": event["message_id"], "receipt_kind": "reply", "acknowledged": False}
    ]


def test_material_receipts_share_private_reads_only_within_a_page(tmp_path, monkeypatch):
    from collections import Counter

    from loopx.extensions.lark.inbox_reply import record_verified_reply_receipt
    from loopx.extensions.lark.routed_inbox import material_review_page, material_review_page_existing_receipts

    config = _write_config(tmp_path, inbox_dir=".loopx/inbox/demo", config_rel=".loopx/config/demo.json")
    scope = {"project": tmp_path, "config_path": config}
    event_inbox.ingest_lark_event_inbox(**scope, events=[_event_payload(i) for i in range(4)], execute=True)
    page = material_review_page(**scope, limit=4)
    first, second, third, fourth = page["items"]
    source = event_inbox.load_lark_event_inbox_config(**scope)
    event_inbox.settle_lark_event_inbox_material_review(
        **scope, message_id=first["message_id"], no_follow_up_reason="already covered", execute=True,
    )
    assert record_verified_reply_receipt(
        source, second["message_id"], event_id=second["event_id"],
        provider_receipt="sha256:" + "2" * 64, reply_message_id="om_reply_000002",
    )
    inbox = source["inbox_path"]
    paths = [inbox / name for name in ("processed.json", "material-review/receipts.json", "replies/receipts.json")]
    paths.extend(inbox / (item["message_id"] + ".json") for item in page["items"])
    counts = Counter()
    read = Path.read_text

    def observe(path, *args, **kwargs):
        counts[path] += 1
        return read(path, *args, **kwargs)

    monkeypatch.setattr(Path, "read_text", observe)
    receipts = material_review_page_existing_receipts(**scope, page=page)
    assert receipts == [
        {"message_id": first["message_id"], "receipt_kind": "material_review", "acknowledged": True},
        {"message_id": second["message_id"], "receipt_kind": "reply", "acknowledged": False},
    ]
    assert [counts[path] for path in paths] == [1] * len(paths)
    event_inbox.acknowledge_lark_event_inbox(**scope, message_ids=[second["message_id"]], execute=True)
    receipts[1]["acknowledged"] = True
    assert material_review_page_existing_receipts(**scope, page=page) == receipts
    (inbox / (fourth["message_id"] + ".json")).write_text(json.dumps(dict(third)))
    with pytest.raises(ValueError, match="receipt"):
        material_review_page_existing_receipts(**scope, page=page)


@pytest.mark.parametrize("change", ["receipt", "capture"])
def test_changed_evidence_during_page_read_cannot_be_returned_as_pending(tmp_path, monkeypatch, change):
    from loopx.extensions.lark import routed_inbox
    from loopx.extensions.lark.inbox_reply import record_verified_reply_receipt

    config = _write_config(tmp_path, inbox_dir=".loopx/inbox/demo", config_rel=".loopx/config/demo.json")
    scope = {"project": tmp_path, "config_path": config}
    event_inbox.ingest_lark_event_inbox(**scope, events=[_event_payload(1)], execute=True)
    source = event_inbox.load_lark_event_inbox_config(**scope)
    page = routed_inbox.material_review_page(**scope, limit=1)
    event = page["items"][0]
    call = routed_inbox.invoke_ts_module_export

    def settle_during_read(*args):
        if change == "capture":
            entry = source["inbox_path"] / (event["message_id"] + ".json")
            entry.write_text(json.dumps({**event, "content": "changed during projection"}))
            return call(*args)
        assert record_verified_reply_receipt(
            source, event["message_id"], event_id=event["event_id"],
            provider_receipt="sha256:" + "3" * 64, reply_message_id="om_reply_000003",
        )
        return call(*args)

    with monkeypatch.context() as patch:
        patch.setattr(routed_inbox, "invoke_ts_module_export", settle_during_read)
        with pytest.raises(ValueError, match="receipt state changed"):
            routed_inbox.material_review_page_existing_receipts(**scope, page=page)
    if change == "capture":
        with pytest.raises(ValueError, match="receipt"):
            routed_inbox.material_review_page_existing_receipts(**scope, page=page)
        return
    assert routed_inbox.material_review_page_existing_receipts(**scope, page=page) == [
        {"message_id": event["message_id"], "receipt_kind": "reply", "acknowledged": False}
    ]


@pytest.mark.parametrize("invalid", ["om_000001", ["om_000001", None], None])
def test_broken_processed_state_cannot_replay_or_overwrite_acknowledgements(tmp_path: Path, invalid) -> None:
    config = _write_config(tmp_path, inbox_dir=".loopx/inbox/demo", config_rel=".loopx/config/demo.json")
    args = {"project": tmp_path, "config_path": config}
    event_inbox.ingest_lark_event_inbox(**args, events=[_event_payload(1), _event_payload(2)], execute=True)
    ack = tmp_path / ".loopx/inbox/demo/processed.json"
    original = json.dumps({"schema_version": event_inbox.PROCESSED_SCHEMA_VERSION, "message_ids": invalid})
    ack.write_text(original, encoding="utf-8")
    with pytest.raises(ValueError, match="processed-state"):
        event_inbox.acknowledge_lark_event_inbox(**args, message_ids=["om_000002"], execute=True)
    assert ack.read_text(encoding="utf-8") == original
    with pytest.raises(ValueError, match="processed-state"):
        event_inbox.inspect_lark_event_inbox(**args)
    with pytest.raises(ValueError, match="processed-state"):
        event_inbox.is_lark_event_inbox_processed(**args, message_id="om_000001")
    ack.write_text(json.dumps({
        "schema_version": event_inbox.PROCESSED_SCHEMA_VERSION, "message_ids": ["om_000001"],
    }), encoding="utf-8")
    assert event_inbox.inspect_lark_event_inbox(**args)["pending_count"] == 1
    event_inbox.acknowledge_lark_event_inbox(**args, message_ids=["om_000002"], execute=True)
    assert json.loads(ack.read_text())["message_ids"] == ["om_000001", "om_000002"]


def test_dangling_processed_symlink_is_not_a_fresh_inbox(tmp_path: Path) -> None:
    config = _write_config(tmp_path, inbox_dir=".loopx/inbox/demo", config_rel=".loopx/config/demo.json")
    ledger = tmp_path / ".loopx/inbox/demo/processed.json"
    ledger.parent.mkdir(parents=True, exist_ok=True)
    ledger.symlink_to(tmp_path / "missing")
    with pytest.raises(ValueError, match="processed-state"):
        event_inbox.acknowledge_lark_event_inbox(
            project=tmp_path, config_path=config, message_ids=["om_000001"], execute=True,
        )
    assert ledger.is_symlink()


def test_ingest_prunes_oldest_ambient_events_and_preserves_addressed_and_protected(tmp_path: Path) -> None:
    config = _write_config(tmp_path, inbox_dir=".loopx/inbox/demo", config_rel=".loopx/config/demo.json")
    cfg_payload = json.loads(config.read_text(encoding="utf-8"))
    cfg_payload["reply"]["bot_open_id"] = "ou_bot0000000001"
    config.write_text(json.dumps(cfg_payload), encoding="utf-8")
    args = {"project": tmp_path, "config_path": config}
    inbox = tmp_path / ".loopx/inbox/demo"

    with pytest.raises(ValueError, match="max_ambient_events"):
        event_inbox.ingest_lark_event_inbox(**args, events=[], execute=True, max_ambient_events=-1)
    with pytest.raises(ValueError, match="max_ambient_events"):
        event_inbox.ingest_lark_event_inbox(**args, events=[], execute=True, max_ambient_events=True)

    # Seed 4 ambient messages plus 1 @Bot mention and 1 reply-to-bot message.
    seed = [
        _event_payload(1),
        _event_payload(2),
        {
            **_event_payload(3, content="@Demo Bot please check"),
            "mentions": [{"name": "Demo Bot", "id": {"open_id": "ou_bot0000000001"}}],
        },
        {
            **_event_payload(4),
            "parent_id": "om_bot_parent01",
            "reply_to_bot": True,
            "reply_context_verified": True,
        },
        _event_payload(5),
        _event_payload(6),
    ]
    event_inbox.ingest_lark_event_inbox(**args, events=seed, execute=True)

    # Dry-run must never prune files.
    preview = event_inbox.ingest_lark_event_inbox(
        **args, events=[_event_payload(7)], execute=False, max_ambient_events=2,
    )
    assert preview["pruned_ambient_count"] == 0
    assert (inbox / "om_000001.json").is_file()

    # Protect om_000001 (oldest ambient) so om_000002 and om_000005 are pruned first while
    # om_000003 (@Bot), om_000004 (reply_to_bot), om_000001 (protected), om_000006, and om_000007 survive.
    ingested = event_inbox.ingest_lark_event_inbox(
        **args,
        events=[_event_payload(7)],
        execute=True,
        max_ambient_events=3,
        protected_message_ids=("om_000001",),
    )
    assert ingested["accepted_count"] == 1
    assert ingested["pruned_ambient_count"] == 2
    surviving = sorted(
        p.stem for p in inbox.glob("om_*.json")
    )
    assert surviving == ["om_000001", "om_000003", "om_000004", "om_000006", "om_000007"]
    cache = json.loads((inbox / ".state" / "event-index.v1.cache").read_text(encoding="utf-8"))
    assert sorted(cache) == surviving
