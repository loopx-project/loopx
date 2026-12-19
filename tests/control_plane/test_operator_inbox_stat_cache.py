"""Regression and fail-closed stat-validation tests for operator_inbox urgency projection."""
from __future__ import annotations

import json
from pathlib import Path
import re

import pytest

from loopx.control_plane.work_items import operator_inbox
from loopx.control_plane.work_items.operator_inbox import (
    OperatorInboxSourceContract,
    clear_operator_inbox_event_cache,
    project_operator_inbox_urgency,
)


def _contract() -> OperatorInboxSourceContract:
    return OperatorInboxSourceContract(
        config_schema_version="demo_inbox_config_v0",
        event_schema_version="demo_inbox_event_v0",
        processed_schema_version="demo_inbox_processed_v0",
        message_id_pattern=re.compile(r"^om_[A-Za-z0-9_-]{1,64}$"),
        event_id_pattern=re.compile(r"^evt_[A-Za-z0-9_-]{1,64}$"),
        sender_profile_pattern=re.compile(r"^[A-Za-z0-9_-]{1,64}$"),
        required_sender_identity="bot",
        reply_flag_field="reply_to_bot",
        operator_display_name_field="bot_display_name",
        destination_field="chat_id",
        destination_pattern=re.compile(r"^oc_[A-Za-z0-9_-]{1,64}$"),
        attachment_count_field="attachment_count",
        addressed_flag_field="addressed_to_bot",
        sidecar_index_schema_version="demo_inbox_index_v1",
    )


def _write_config(project: Path, *, inbox_dir: str, config_rel: str) -> Path:
    cfg = project / config_rel
    cfg.parent.mkdir(parents=True, exist_ok=True)
    cfg.write_text(
        json.dumps(
            {
                "schema_version": "demo_inbox_config_v0",
                "enabled": True,
                "inbox_dir": inbox_dir,
                "capture_scope": "configured_chat_all",
                "reply": {
                    "enabled": False,
                    "bot_display_name": "Demo Bot",
                    "sender_profile": "demo-bot",
                    "sender_identity": "bot",
                    "chat_id": "oc_demo_1",
                },
                "material_review": {"enabled": True, "drain_limit": 20},
            }
        ),
        encoding="utf-8",
    )
    return cfg


def test_operator_inbox_reuses_stat_validated_sidecar_for_unaddressed_and_reads_addressed_from_disk(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    clear_operator_inbox_event_cache()
    cfg = _write_config(
        tmp_path,
        inbox_dir=".loopx/inbox/demo",
        config_rel=".loopx/inbox/demo/inbox.json",
    )
    inbox = tmp_path / ".loopx/inbox/demo"
    sidecar_entries: dict[str, list[object]] = {}
    for index in range(30):
        addressed = index == 29
        name = f"om_{index:04d}.json"
        path = inbox / name
        payload = {
            "schema_version": "demo_inbox_event_v0",
            "event_id": f"evt_{index:04d}",
            "message_id": f"om_{index:04d}",
            "create_time": f"{1796000000000 + index}",
            "content": "Can you check this?" if addressed else "ordinary ambient message",
            "attachment_count": 0,
            "reply_context_verified": True,
            "reply_to_bot": False,
            "addressed_to_bot": addressed,
        }
        path.write_text(json.dumps(payload), encoding="utf-8")
        st = path.stat()
        sidecar_entries[name] = [
            st.st_mtime_ns,
            st.st_size,
            True,
            {
                "event_id": f"evt_{index:04d}",
                "message_id": f"om_{index:04d}",
                "create_time": f"{1796000000000 + index}",
                "attachment_count": 0,
                "reply_context_verified": True,
                "reply_to_bot": False,
                "addressed_to_bot": addressed,
            },
        ]
    state_dir = inbox / ".state"
    state_dir.mkdir(parents=True, exist_ok=True)
    (state_dir / "event-index.v1.cache").write_text(
        json.dumps({"schema_version": "demo_inbox_index_v1", "entries": sidecar_entries}),
        encoding="utf-8",
    )

    parsed_files: list[str] = []
    original_parse = operator_inbox._parse_event_file

    def _counting_parse(path: Path, *, source_contract: OperatorInboxSourceContract):
        parsed_files.append(path.name)
        return original_parse(path, source_contract=source_contract)

    monkeypatch.setattr(operator_inbox, "_parse_event_file", _counting_parse)
    res = project_operator_inbox_urgency(
        project=tmp_path,
        config_path=cfg,
        source_contract=_contract(),
    )
    assert res["pending_count"] == 30
    assert res["direct_question_count"] == 1
    assert res["attention_required_count"] == 1
    assert res["material_review_count"] == 29
    # Only the 1 addressed event was parsed from disk; all 29 unaddressed events used the validated sidecar.
    assert parsed_files == ["om_0029.json"]

    # Second call in-process hits memory cache with zero file parses.
    parsed_files.clear()
    res2 = project_operator_inbox_urgency(
        project=tmp_path,
        config_path=cfg,
        source_contract=_contract(),
    )
    assert res2 == res
    assert parsed_files == []

    # Mutating an unaddressed file to become an addressed question invalidates stat immediately.
    mutated = inbox / "om_0000.json"
    mutated.write_text(
        json.dumps(
            {
                "schema_version": "demo_inbox_event_v0",
                "event_id": "evt_0000",
                "message_id": "om_0000",
                "create_time": "1796000000000",
                "content": "Wait, why did this happen?",
                "attachment_count": 0,
                "reply_context_verified": True,
                "reply_to_bot": False,
                "addressed_to_bot": True,
            }
        ),
        encoding="utf-8",
    )
    res3 = project_operator_inbox_urgency(
        project=tmp_path,
        config_path=cfg,
        source_contract=_contract(),
    )
    assert res3["direct_question_count"] == 2
    assert parsed_files == ["om_0000.json"]
