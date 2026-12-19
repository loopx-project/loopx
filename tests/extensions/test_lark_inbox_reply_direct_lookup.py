"""Regression tests for O(1) direct source-event lookup in Lark inbox reply."""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from loopx.extensions.lark import inbox_reply


def _event(message_id: str, index: int) -> dict[str, object]:
    return {
        "schema_version": "lark_event_inbox_event_v0",
        "event_id": f"evt_{index:06d}",
        "message_id": message_id,
        "create_time": f"{1796000000000 + index}",
        "content": f"message body {index}",
        "sender_type": "user",
        "sender_id": "ou_sender_1",
        "mentions": [],
    }


def test_captured_source_event_uses_direct_file_lookup_without_scanning_inbox(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    inbox = tmp_path / "inbox"
    inbox.mkdir()
    for index in range(150):
        mid = f"om_{index:06d}"
        (inbox / f"{mid}.json").write_text(json.dumps(_event(mid, index)), encoding="utf-8")

    read_names: list[str] = []
    original = inbox_reply._event_from_file

    def _counting_reader(path: Path):
        read_names.append(path.name)
        return original(path)

    monkeypatch.setattr(inbox_reply, "_event_from_file", _counting_reader)
    found = inbox_reply._captured_source_event({"inbox_path": inbox}, "om_000149")
    assert found is not None
    assert found["message_id"] == "om_000149"
    assert read_names == ["om_000149.json"]


def test_captured_source_event_falls_back_for_non_canonical_filename_and_rejects_traversal(
    tmp_path: Path,
) -> None:
    inbox = tmp_path / "inbox"
    inbox.mkdir()
    outside = tmp_path / "outside.json"
    outside.write_text(json.dumps(_event("om_outside", 999)), encoding="utf-8")
    (inbox / "legacy_capture.json").write_text(
        json.dumps(_event("om_legacy_42", 42)),
        encoding="utf-8",
    )

    found = inbox_reply._captured_source_event({"inbox_path": inbox}, "om_legacy_42")
    assert found is not None
    assert found["message_id"] == "om_legacy_42"

    assert inbox_reply._captured_source_event({"inbox_path": inbox}, "../outside") is None
