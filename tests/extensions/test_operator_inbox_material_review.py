from __future__ import annotations

import json
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from concurrent.futures import TimeoutError as FutureTimeout
from pathlib import Path
from threading import Event

import pytest

from loopx.control_plane.work_items.work_lane import (
    lark_inbox_reply_due_work_lane_contract,
    operator_inbox_material_review_due_work_lane_contract,
    work_lane_contract_is_lark_inbox_reply_due,
    work_lane_contract_is_operator_inbox_material_review_due,
)
from loopx.extensions.external_connector_runtime import EFFECT_RECEIPT_SCHEMA_VERSION
from loopx.extensions.lark import event_inbox as event_inbox_module
from loopx.extensions.lark.event_inbox import (
    acknowledge_lark_event_inbox,
    ingest_lark_event_inbox,
    inspect_lark_event_inbox,
    project_lark_event_inbox_urgency,
    settle_lark_event_inbox_material_review,
)


def _config(project: Path) -> Path:
    config = project / ".loopx" / "config" / "lark" / "event-inbox.json"
    config.parent.mkdir(parents=True)
    config.write_text(
        json.dumps(
            {
                "schema_version": "lark_event_inbox_config_v0",
                "enabled": True,
                "inbox_dir": ".loopx/inbox/lark/material-review",
                "capture_scope": "configured_chat_all",
                "reply": {
                    "enabled": True,
                    "sender_profile": "fixture-bot",
                    "sender_identity": "bot",
                    "bot_display_name": "Context Bot",
                    "chat_id": "oc_public_fixture",
                },
                "material_review": {"enabled": True, "drain_limit": 3},
            }
        ),
        encoding="utf-8",
    )
    return config


def _ingest(project: Path, config: Path) -> None:
    result = ingest_lark_event_inbox(
        project=project,
        config_path=config,
        events=[
            {
                "schema_version": "lark_event_inbox_event_v0",
                "event_id": "evt_material_text",
                "message_id": "om_material_text",
                "create_time": "2026-08-26T00:00:00Z",
                "content": "Iteration 42 is now planned.",
            },
            {
                "schema_version": "lark_event_inbox_event_v0",
                "event_id": "evt_material_attachment",
                "message_id": "om_material_attachment",
                "create_time": "2026-08-26T00:01:00Z",
                "content": "",
                "attachment_count": 1,
            },
            {
                "schema_version": "lark_event_inbox_event_v0",
                "event_id": "evt_direct",
                "message_id": "om_direct",
                "create_time": "2026-08-26T00:02:00Z",
                "content": "@Context Bot can you confirm?",
                "mentions": [{"name": "Context Bot"}],
            },
        ],
        execute=True,
    )
    assert result["accepted_count"] == 3


def _boundary(urgency: dict[str, object]) -> dict[str, object]:
    return {
        "capabilities": {
            "lark_event_inbox": {
                "urgency": urgency,
                "drain_command": "loopx lark-inbox drain --goal-id fixture",
            }
        }
    }


def test_material_review_projection_is_separate_from_reply_due(tmp_path: Path) -> None:
    config = _config(tmp_path)
    _ingest(tmp_path, config)

    urgency = project_lark_event_inbox_urgency(
        project=tmp_path,
        config_path=config,
    )

    assert urgency["pending_count"] == 3
    assert urgency["attention_required_count"] == 1
    assert urgency["reply_due"] is True
    assert urgency["material_review_count"] == 2
    assert urgency["material_attachment_count"] == 1
    assert urgency["material_review_due"] is True
    assert urgency["material_review_drain_limit"] == 3
    assert urgency["local_private_content_returned"] is False

    material = operator_inbox_material_review_due_work_lane_contract(
        _boundary(urgency),
        current_contract={"lane": "advancement_task"},
    )
    assert work_lane_contract_is_operator_inbox_material_review_due(material)
    assert material["drain_limit"] == 3
    assert str(material["drain_command"]).endswith("--limit 3")
    assert material["semantic_triage_required"] is True
    assert material["allowed_dispositions"] == [
        "steer_current_turn",
        "replan_goal",
        "record_context",
        "continue_current_work",
        "no_follow_up",
    ]
    assert "before ordinary work" in str(material["action"])
    assert "decide autonomously" in str(material["action"])
    assert "do not send a reply" not in str(material["action"])
    drained = inspect_lark_event_inbox(project=tmp_path, config_path=config, limit=10)
    assert "Decide autonomously" in drained["instruction"]

    reply = lark_inbox_reply_due_work_lane_contract(
        _boundary(urgency),
        current_contract=material,
    )
    assert work_lane_contract_is_lark_inbox_reply_due(reply)
    assert reply["next_lane"] == "operator_inbox_material_review"
    assert reply["semantic_triage_required"] is True
    assert reply["allowed_dispositions"] == [
        "steer_current_turn",
        "replan_goal",
        "record_context",
        "continue_current_work",
    ]
    assert "before ordinary work" in str(reply["action"])


def test_configured_chat_reply_due_requires_typed_bot_addressing(
    tmp_path: Path,
) -> None:
    config = _config(tmp_path)
    result = ingest_lark_event_inbox(
        project=tmp_path,
        config_path=config,
        events=[
            {
                "schema_version": "lark_event_inbox_event_v0",
                "event_id": "evt_other_mention",
                "message_id": "om_other_mention",
                "create_time": "2026-08-26T00:00:00Z",
                "content": "@Alice can LoopX handle this?",
                "mentions": [{"name": "Alice"}],
                "mentioned": False,
            },
            {
                "schema_version": "lark_event_inbox_event_v0",
                "event_id": "evt_bot_prose",
                "message_id": "om_bot_prose",
                "create_time": "2026-08-26T00:01:00Z",
                "content": "Context Bot is part of the LoopX discussion.",
                "mentions": [],
                "mentioned": False,
            },
            {
                "schema_version": "lark_event_inbox_event_v0",
                "event_id": "evt_verified_mention",
                "message_id": "om_verified_mention",
                "create_time": "2026-08-26T00:02:00Z",
                "content": "@Context Bot can you confirm?",
                "mentions": [{"name": "Context Bot"}],
            },
        ],
        execute=True,
    )

    urgency = project_lark_event_inbox_urgency(
        project=tmp_path,
        config_path=config,
    )
    inbox = tmp_path / ".loopx" / "inbox" / "lark" / "material-review"
    other = json.loads((inbox / "om_other_mention.json").read_text(encoding="utf-8"))
    direct = json.loads(
        (inbox / "om_verified_mention.json").read_text(encoding="utf-8")
    )

    assert result["accepted_count"] == 3
    assert urgency["pending_count"] == 3
    assert urgency["direct_question_count"] == 1
    assert urgency["direct_mention_count"] == 0
    assert urgency["attention_required_count"] == 1
    assert urgency["material_review_count"] == 2
    assert urgency["reply_due"] is True
    assert other["addressed_to_bot"] is False
    assert direct["addressed_to_bot"] is True
    assert "mentions" not in direct
    assert "mentioned" not in direct


def test_legacy_configured_chat_event_without_addressing_evidence_fails_closed(
    tmp_path: Path,
) -> None:
    config = _config(tmp_path)
    inbox = tmp_path / ".loopx" / "inbox" / "lark" / "material-review"
    inbox.mkdir(parents=True)
    (inbox / "om_legacy_text_only.json").write_text(
        json.dumps(
            {
                "schema_version": "lark_event_inbox_event_v0",
                "event_id": "evt_legacy_text_only",
                "message_id": "om_legacy_text_only",
                "create_time": "2026-08-26T00:00:00Z",
                "content": "@Context Bot can you confirm?",
                "reply_context_verified": False,
                "reply_to_bot": False,
            }
        ),
        encoding="utf-8",
    )

    urgency = project_lark_event_inbox_urgency(
        project=tmp_path,
        config_path=config,
    )

    assert urgency["pending_count"] == 1
    assert urgency["attention_required_count"] == 0
    assert urgency["reply_due"] is False
    assert urgency["material_review_count"] == 1
    assert urgency["material_review_due"] is True


def _settle_informational_message(tmp_path, config, *, no_follow_up_reason):
    return settle_lark_event_inbox_material_review(
        project=tmp_path,
        config_path=config,
        message_id="om_material_text",
        no_follow_up_reason=no_follow_up_reason,
        execute=True,
    )


def test_material_review_no_follow_up_settlement_is_idempotent(tmp_path: Path) -> None:
    config = _config(tmp_path)
    _ingest(tmp_path, config)

    preview = settle_lark_event_inbox_material_review(
        project=tmp_path,
        config_path=config,
        message_id="om_material_text",
        no_follow_up_reason="Informational context already captured.",
    )
    assert preview["ok"] is True
    assert preview["status"] == "preview_ready"
    assert preview["receipt_recorded"] is False
    assert preview["write_performed"] is False

    first = _settle_informational_message(tmp_path, config, no_follow_up_reason="Informational context already captured.")
    replay = _settle_informational_message(tmp_path, config, no_follow_up_reason="Informational context already captured.")

    assert first["status"] == "settled"
    assert first["effect_kind"] == "no_follow_up"
    assert first["receipt_recorded"] is True
    assert first["write_performed"] is True
    assert replay["status"] == "already_settled"
    assert replay["write_performed"] is False
    conflict = _settle_informational_message(tmp_path, config, no_follow_up_reason="A conflicting replay rationale.")
    assert conflict["ok"] is False
    assert conflict["status"] == "material_review_receipt_conflict"
    assert inspect_lark_event_inbox(
        project=tmp_path,
        config_path=config,
    )["pending_count"] == 2


def test_material_review_requires_event_bound_effect_and_rejects_reply_items(
    tmp_path: Path,
) -> None:
    config = _config(tmp_path)
    _ingest(tmp_path, config)
    mismatched = {
        "schema_version": EFFECT_RECEIPT_SCHEMA_VERSION,
        "event_id": "evt_other",
        "effect_id": "todo-update-fixture",
        "effect_kind": "todo_update",
        "status": "committed",
    }
    rejected = settle_lark_event_inbox_material_review(
        project=tmp_path,
        config_path=config,
        message_id="om_material_attachment",
        effect_receipt=mismatched,
        execute=True,
    )
    assert rejected["ok"] is False
    assert rejected["status"] == "durable_effect_required"
    assert rejected["write_performed"] is False

    committed = {**mismatched, "event_id": "evt_material_attachment"}
    settled = settle_lark_event_inbox_material_review(
        project=tmp_path,
        config_path=config,
        message_id="om_material_attachment",
        effect_receipt=committed,
        execute=True,
    )
    assert settled["ok"] is True
    assert settled["effect_kind"] == "todo_update"

    with pytest.raises(ValueError, match="reply_due"):
        settle_lark_event_inbox_material_review(
            project=tmp_path,
            config_path=config,
            message_id="om_direct",
            no_follow_up_reason="Not a material review item.",
        )


def test_concurrent_material_settlements_preserve_both_state_rows(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    config = _config(tmp_path)
    _ingest(tmp_path, config)
    writer_entered = Event()
    release_writer = Event()
    original_writer = event_inbox_module._write_material_review_ledger

    def blocked_first_writer(path: Path, payload: object) -> None:
        if not writer_entered.is_set():
            writer_entered.set()
            assert release_writer.wait(timeout=5)
        original_writer(path, payload)  # type: ignore[arg-type]

    monkeypatch.setattr(
        event_inbox_module,
        "_write_material_review_ledger",
        blocked_first_writer,
    )
    with ThreadPoolExecutor(max_workers=2) as pool:
        first = pool.submit(
            settle_lark_event_inbox_material_review,
            project=tmp_path,
            config_path=config,
            message_id="om_material_text",
            no_follow_up_reason="Text reviewed.",
            execute=True,
        )
        assert writer_entered.wait(timeout=5)
        second = pool.submit(
            settle_lark_event_inbox_material_review,
            project=tmp_path,
            config_path=config,
            message_id="om_material_attachment",
            no_follow_up_reason="Attachment reviewed.",
            execute=True,
        )
        with pytest.raises(FutureTimeout):
            second.result(timeout=0.05)
        release_writer.set()
        assert first.result(timeout=5)["status"] == "settled"
        assert second.result(timeout=5)["status"] == "settled"

    inbox = tmp_path / ".loopx" / "inbox" / "lark" / "material-review"
    ledger = json.loads(
        (inbox / "material-review" / "receipts.json").read_text(encoding="utf-8")
    )
    processed = json.loads((inbox / "processed.json").read_text(encoding="utf-8"))
    assert set(ledger["receipts"]) == {
        "om_material_text",
        "om_material_attachment",
    }
    assert set(processed["message_ids"]) == {
        "om_material_text",
        "om_material_attachment",
    }


def test_concurrent_same_message_replay_and_conflict_are_serialized(
    tmp_path: Path,
) -> None:
    config = _config(tmp_path)
    _ingest(tmp_path, config)

    with ThreadPoolExecutor(max_workers=2) as pool:
        same = [
            pool.submit(
                settle_lark_event_inbox_material_review,
                project=tmp_path,
                config_path=config,
                message_id="om_material_text",
                no_follow_up_reason="Reviewed once.",
                execute=True,
            )
            for _ in range(2)
        ]
    assert {future.result()["status"] for future in same} == {
        "settled",
        "already_settled",
    }

    receipts = [
        {
            "schema_version": EFFECT_RECEIPT_SCHEMA_VERSION,
            "event_id": "evt_material_attachment",
            "effect_id": effect_id,
            "effect_kind": "todo_update",
            "status": "committed",
        }
        for effect_id in ("todo-update-one", "todo-update-two")
    ]
    with ThreadPoolExecutor(max_workers=2) as pool:
        conflicting = [
            pool.submit(
                settle_lark_event_inbox_material_review,
                project=tmp_path,
                config_path=config,
                message_id="om_material_attachment",
                effect_receipt=receipt,
                execute=True,
            )
            for receipt in receipts
        ]
    results = [future.result() for future in conflicting]
    assert sum(result["ok"] is True for result in results) == 1
    assert sum(result["status"] == "material_review_receipt_conflict" for result in results) == 1


def test_material_settlement_repairs_ledger_written_ack_missing(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    config = _config(tmp_path)
    _ingest(tmp_path, config)
    original_ack = event_inbox_module._acknowledge_lark_event_inbox_state

    def interrupted_ack(**_kwargs: object) -> dict[str, object]:
        raise RuntimeError("simulated interruption after ledger commit")

    monkeypatch.setattr(
        event_inbox_module,
        "_acknowledge_lark_event_inbox_state",
        interrupted_ack,
    )
    with pytest.raises(RuntimeError, match="simulated interruption"):
        _settle_informational_message(tmp_path, config, no_follow_up_reason="Reviewed before interruption.")
    inbox = tmp_path / ".loopx" / "inbox" / "lark" / "material-review"
    assert (inbox / "material-review" / "receipts.json").is_file()
    assert not (inbox / "processed.json").is_file()

    monkeypatch.setattr(
        event_inbox_module,
        "_acknowledge_lark_event_inbox_state",
        original_ack,
    )
    repaired = _settle_informational_message(tmp_path, config, no_follow_up_reason="Reviewed before interruption.")
    assert repaired["status"] == "settled"
    assert repaired["receipt_recorded"] is True
    assert json.loads((inbox / "processed.json").read_text(encoding="utf-8"))[
        "message_ids"
    ] == ["om_material_text"]


def test_generic_ack_and_material_settlement_share_state_lock(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    config = _config(tmp_path)
    _ingest(tmp_path, config)
    writer_entered = Event()
    release_writer = Event()
    original_writer = event_inbox_module._write_material_review_ledger

    def blocked_writer(path: Path, payload: object) -> None:
        writer_entered.set()
        assert release_writer.wait(timeout=5)
        original_writer(path, payload)  # type: ignore[arg-type]

    monkeypatch.setattr(
        event_inbox_module,
        "_write_material_review_ledger",
        blocked_writer,
    )
    with ThreadPoolExecutor(max_workers=2) as pool:
        material = pool.submit(
            settle_lark_event_inbox_material_review,
            project=tmp_path,
            config_path=config,
            message_id="om_material_text",
            no_follow_up_reason="Material reviewed.",
            execute=True,
        )
        assert writer_entered.wait(timeout=5)
        generic = pool.submit(
            acknowledge_lark_event_inbox,
            project=tmp_path,
            config_path=config,
            message_ids=["om_direct"],
            execute=True,
        )
        with pytest.raises(FutureTimeout):
            generic.result(timeout=0.05)
        release_writer.set()
        assert material.result(timeout=5)["status"] == "settled"
        assert generic.result(timeout=5)["new_count"] == 1

    inbox = tmp_path / ".loopx" / "inbox" / "lark" / "material-review"
    processed = json.loads((inbox / "processed.json").read_text(encoding="utf-8"))
    assert set(processed["message_ids"]) == {"om_material_text", "om_direct"}


def test_processed_state_path_damage_never_reopens_acknowledged_events(
    tmp_path: Path,
) -> None:
    config = _config(tmp_path)
    _ingest(tmp_path, config)
    acknowledge_lark_event_inbox(
        project=tmp_path,
        config_path=config,
        message_ids=["om_direct"],
        execute=True,
    )
    inbox = tmp_path / ".loopx" / "inbox" / "lark" / "material-review"
    processed = inbox / "processed.json"
    processed.unlink()
    processed.mkdir()

    with pytest.raises(IsADirectoryError):
        inspect_lark_event_inbox(project=tmp_path, config_path=config)
    with pytest.raises(IsADirectoryError):
        project_lark_event_inbox_urgency(project=tmp_path, config_path=config)
    with pytest.raises(IsADirectoryError):
        acknowledge_lark_event_inbox(
            project=tmp_path,
            config_path=config,
            message_ids=["om_direct"],
        )


def test_material_review_receipt_path_damage_is_not_an_empty_ledger(
    tmp_path: Path,
) -> None:
    config = _config(tmp_path)
    _ingest(tmp_path, config)
    receipts = (
        tmp_path
        / ".loopx"
        / "inbox"
        / "lark"
        / "material-review"
        / "material-review"
        / "receipts.json"
    )
    receipts.mkdir(parents=True)

    with pytest.raises(IsADirectoryError):
        settle_lark_event_inbox_material_review(
            project=tmp_path,
            config_path=config,
            message_id="om_material_text",
            no_follow_up_reason="Reviewed before ledger damage.",
        )


def test_read_material_disposition_tracks_event_and_never_acknowledges(tmp_path: Path) -> None:
    from loopx.extensions.lark.routed_inbox import read_routed_material_review

    config = _config(tmp_path)
    _ingest(tmp_path, config)
    inbox = tmp_path / ".loopx/inbox/lark/material-review"

    def lookup(message: str) -> dict:
        before = {p: p.read_bytes() for p in inbox.rglob("*") if p.is_file()}
        result = read_routed_material_review(project=tmp_path, config_path=config, message_id=message)
        assert before == {p: p.read_bytes() for p in inbox.rglob("*") if p.is_file()}
        assert result["write_performed"] is False
        return result

    assert lookup("om_material_text")["status"] == "pending"
    assert lookup("om_direct")["status"] == "not_material_review"
    assert lookup("om_missing")["status"] == "not_captured"
    settled = _settle_informational_message(tmp_path, config, no_follow_up_reason="Recorded.")
    receipt_path = inbox / "material-review/receipts.json"
    ledger = json.loads(receipt_path.read_text())
    row = ledger["receipts"]["om_material_text"]
    row["extra"] = "private material"
    receipt_path.write_text(json.dumps(ledger))
    observed = lookup("om_material_text")
    assert observed["status"] == "committed"
    assert observed["receipt"] == {
        "effect_kind": "no_follow_up", "event_ref": settled["event_ref"], "effect_ref": row["effect_ref"]
    }
    processed = (inbox / "processed.json").read_bytes()
    (inbox / "processed.json").unlink()
    assert observed["acknowledged"] is True
    assert lookup("om_material_text") == {**observed, "acknowledged": False}
    (inbox / "processed.json").write_bytes(processed)
    for key, bad in (("event_ref", "wrong"), ("effect_ref", "raw effect id"), ("effect_kind", "unknown"), ("status", "proposed")):
        receipt_path.write_text(json.dumps({**ledger, "receipts": {"om_material_text": {**row, key: bad}}}))
        result = lookup("om_material_text")
        assert result["status"] == "readback_unavailable" and "receipt" not in result
    receipt_path.unlink()
    assert lookup("om_material_text")["status"] == "processed_without_receipt"
    (inbox / "om_material_text.json").write_text("[]")
    assert lookup("om_material_text")["status"] == "readback_unavailable"


def test_read_material_disposition_fails_closed_on_unreadable_ack_or_ledger(
    tmp_path: Path,
) -> None:
    from loopx.extensions.lark.routed_inbox import read_routed_material_review

    config = _config(tmp_path)
    _ingest(tmp_path, config)
    inbox = tmp_path / ".loopx/inbox/lark/material-review"

    def lookup(message: str) -> dict:
        return read_routed_material_review(
            project=tmp_path, config_path=config, message_id=message
        )

    assert lookup("om_material_text")["status"] == "pending"

    settled = _settle_informational_message(tmp_path, config, no_follow_up_reason="Recorded.")
    receipt_path = inbox / "material-review/receipts.json"
    processed_path = inbox / "processed.json"
    receipt_bytes = receipt_path.read_bytes()
    processed_bytes = processed_path.read_bytes()

    # Stage ACK removal (ledger committed before ACK written): still reads original receipt.
    processed_path.unlink()
    committed = lookup("om_material_text")
    assert committed["status"] == "committed"
    assert committed["receipt"]["event_ref"] == settled["event_ref"]
    assert committed["receipt"]["effect_kind"] == "no_follow_up"

    # Point ledger at dangling target while ACK is staged: must fail closed (never pending).
    receipt_path.unlink()
    receipt_path.symlink_to(tmp_path / "missing-receipts-target.json")
    dangling_ledger = lookup("om_material_text")
    assert dangling_ledger["ok"] is False
    assert dangling_ledger["status"] == "readback_unavailable"
    assert "receipt" not in dangling_ledger

    # Restore ACK while ledger remains dangling: must still report readback_unavailable
    # (never processed_without_receipt).
    processed_path.write_bytes(processed_bytes)
    dangling_with_ack = lookup("om_material_text")
    assert dangling_with_ack["ok"] is False
    assert dangling_with_ack["status"] == "readback_unavailable"

    # Non-regular ledger directory also fails closed.
    receipt_path.unlink()
    receipt_path.mkdir()
    assert lookup("om_material_text")["status"] == "readback_unavailable"
    receipt_path.rmdir()

    # Restore original ledger: committed receipt summary is read back intact.
    receipt_path.write_bytes(receipt_bytes)
    assert lookup("om_material_text") == {**committed, "acknowledged": True}

    # Dangling ACK file also fails closed instead of ignoring processed state.
    processed_path.unlink()
    processed_path.symlink_to(tmp_path / "missing-processed-target.json")
    dangling_ack = lookup("om_material_text")
    assert dangling_ack["ok"] is False
    assert dangling_ack["status"] == "readback_unavailable"

    # Restoring ACK brings back committed summary.
    processed_path.unlink()
    processed_path.write_bytes(processed_bytes)
    assert lookup("om_material_text") == {**committed, "acknowledged": True}


def test_read_material_disposition_keeps_not_material_review_after_ordinary_ack(
    tmp_path: Path,
) -> None:
    from loopx.extensions.lark.event_inbox import acknowledge_lark_event_inbox
    from loopx.extensions.lark.routed_inbox import read_routed_material_review

    config = _config(tmp_path)
    _ingest(tmp_path, config)

    def lookup(message: str) -> dict:
        return read_routed_material_review(
            project=tmp_path, config_path=config, message_id=message
        )

    assert lookup("om_direct")["status"] == "not_material_review"
    assert lookup("om_material_text")["status"] == "pending"

    # Settle om_material_attachment first so we can verify receipt priority survives
    # ordinary ACK and toggling material_review.enabled=False.
    settle_lark_event_inbox_material_review(
        project=tmp_path,
        config_path=config,
        message_id="om_material_attachment",
        no_follow_up_reason="Settled.",
        execute=True,
    )
    assert lookup("om_material_attachment")["status"] == "committed"

    acknowledge_lark_event_inbox(
        project=tmp_path,
        config_path=config,
        message_ids=["om_direct", "om_material_text", "om_material_attachment"],
        execute=True,
    )
    assert lookup("om_direct")["status"] == "not_material_review"
    assert lookup("om_material_text")["status"] == "processed_without_receipt"
    assert lookup("om_material_attachment")["status"] == "committed"

    # Settled receipt retains committed priority even if material_review is later disabled.
    cfg_payload = json.loads(config.read_text(encoding="utf-8"))
    cfg_payload["material_review"] = {"enabled": False}
    config.write_text(json.dumps(cfg_payload), encoding="utf-8")
    assert lookup("om_material_attachment")["status"] == "committed"
    assert lookup("om_material_text")["status"] == "not_material_review"


def test_quota_material_drain_binds_the_exact_reviewable_page(tmp_path: Path) -> None:
    from loopx.extensions.lark.routed_inbox import (
        inspect_routed_lark_event_inbox,
        material_review_page,
        project_routed_lark_event_inbox_urgency,
    )

    config = _config(tmp_path)
    raw = json.loads(config.read_text())
    raw["material_review"]["drain_limit"] = 1
    config.write_text(json.dumps(raw))
    _ingest(tmp_path, config)
    args = {"project": tmp_path, "config_path": config}
    # An older addressed item can legitimately remain pending under a separate reply owner.
    inbox = tmp_path / raw["inbox_dir"]
    direct = inbox / "om_direct.json"
    direct_payload = json.loads(direct.read_text())
    direct_payload["create_time"] = "2026-08-25T00:00:00Z"
    direct.write_text(json.dumps(direct_payload))
    assert inspect_routed_lark_event_inbox(**args, limit=1)["items"][0]["message_id"] == "om_direct"
    urgency = project_routed_lark_event_inbox_urgency(**args)
    lane = operator_inbox_material_review_due_work_lane_contract(_boundary(urgency), current_contract=None)
    ref = lane["material_review_page_ref"]
    assert f"--expect-material-page {ref} --limit 1" in lane["drain_command"]
    page = material_review_page(**args, limit=1, expected=ref)
    assert [item["message_id"] for item in page["items"]] == ["om_material_text"]
    assert material_review_page(**args, limit=1, expected=ref) == page
    assert not (inbox / "processed.json").exists()
    event = inbox / "om_material_text.json"
    edited = json.loads(event.read_text())
    edited["content"] = "A revised requirement."
    event.write_text(json.dumps(edited))
    with pytest.raises(ValueError, match="page changed"):
        material_review_page(**args, limit=1, expected=ref)
    updated = project_routed_lark_event_inbox_urgency(**args)
    assert updated["material_review_count"] == urgency["material_review_count"]
    assert updated["material_review_page_ref"] != ref


def test_bound_material_drain_requires_fresh_quota_after_goal_unbind(tmp_path: Path) -> None:
    from loopx.extensions.lark.routed_inbox import project_routed_lark_event_inbox_urgency

    config = _config(tmp_path)
    _ingest(tmp_path, config)
    urgency = project_routed_lark_event_inbox_urgency(project=tmp_path, config_path=config)
    lane = operator_inbox_material_review_due_work_lane_contract(_boundary(urgency), current_contract=None)
    registry = tmp_path / "registry.json"
    goal = {
        "id": "fixture",
        "repo": str(tmp_path),
        "control_plane": {"lark_event_inbox": {"enabled": True, "config_path": str(config)}},
    }
    registry.write_text(json.dumps({"goals": [goal]}))
    cli = [
        sys.executable, "-m", "loopx.entrypoint", "--format", "json", "--registry", str(registry),
        "--runtime-root", str(tmp_path / "runtime"),
    ]

    def run(*args: str) -> tuple[int, dict]:
        result = subprocess.run([*cli, *args], cwd=tmp_path, capture_output=True, text=True, timeout=30)
        return result.returncode, json.loads(result.stdout)

    assert run("extension", "install", "--bundled", "loopx-lark", "--execute")[0] == 0
    drain = ["lark-inbox", "drain", "--goal-id", "fixture"]
    bound = ["--expect-material-page", lane["material_review_page_ref"], "--limit", "3"]
    status, page = run(*drain, *bound)
    assert status == 0 and len(page["items"]) == 2

    goal["control_plane"] = {}
    registry.write_text(json.dumps({"goals": [goal]}))
    status, stale = run(*drain, *bound)
    assert status == 1 and stale["ok"] is False
    assert "read a fresh quota decision" in stale["error"]
    assert "items" not in stale

    status, plain = run(*drain)
    assert status == 0 and plain["configured"] is False and plain["items"] == []
    assert not (tmp_path / ".loopx/inbox/lark/material-review/processed.json").exists()


@pytest.mark.parametrize("disposition", ["no_follow_up", "todo_update"])
def test_promoted_mention_stays_pending_if_material_settlement_races(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, disposition: str,
) -> None:
    from contextlib import contextmanager
    from loopx.extensions.lark import event_inbox

    config = _config(tmp_path)
    message = "om_shared_mention"
    event_id = "evt_shared_mention"
    captured = ingest_lark_event_inbox(
        project=tmp_path, config_path=config, execute=True,
        events=[{"schema_version": "lark_event_inbox_event_v0", "create_time": "2026-08-26T01:00:00Z",
                 "event_id": event_id, "message_id": message,
                 "content": "Please confirm.", "worker_co_addressed": True,
                 "mentions": [{"name": "Context Bot"}]}],
    )
    assert captured["accepted_count"] == 1
    original_lock = event_inbox.exclusive_file_lock
    promotion_locks = []

    @contextmanager
    def promote_before_settlement(path, *, operation):
        if operation == "settle_lark_event_inbox_material_review":
            assert event_inbox.promote_lark_event_inbox_co_addressed_item(
                project=tmp_path, config_path=config, message_id=message,
                observed_event={"message_id": message, "mentions": [{"name": "Context Bot"}]},
            )
        else:
            promotion_locks.append(path)
        with original_lock(path, operation=operation):
            yield

    monkeypatch.setattr(event_inbox, "exclusive_file_lock", promote_before_settlement)
    args = {"no_follow_up_reason": "Already recorded."} if disposition == "no_follow_up" else {
        "effect_receipt": {"schema_version": EFFECT_RECEIPT_SCHEMA_VERSION, "event_id": event_id,
                           "effect_id": "fixture-todo", "effect_kind": disposition, "status": "committed"}
    }
    with pytest.raises(ValueError, match="source changed|reply_due"):
        settle_lark_event_inbox_material_review(
            project=tmp_path, config_path=config, message_id=message, execute=True, **args,
        )
    inbox = tmp_path / ".loopx/inbox/lark/material-review"
    assert promotion_locks == [inbox / ".state/settlement"]
    assert not (inbox / "processed.json").exists()
    assert not (inbox / "material-review/receipts.json").exists()
    urgency = project_lark_event_inbox_urgency(project=tmp_path, config_path=config)
    assert urgency["reply_due"] and urgency["pending_count"] == 1


@pytest.mark.parametrize(("observed_id", "mention", "promoted"), [
    ("om_other", "Context Bot", False),
    ("om_context", "Other Bot", True),
    ("om_context", None, True),
])
def test_promotion_cannot_borrow_another_messages_or_bots_mention(
    tmp_path: Path, observed_id: str, mention: str | None, promoted: bool,
) -> None:
    from loopx.extensions.lark.event_inbox import promote_lark_event_inbox_co_addressed_item

    config = _config(tmp_path)
    args = {"project": tmp_path, "config_path": config}
    message = "om_context"
    recorded = ingest_lark_event_inbox(
        **args, execute=True,
        events=[{"schema_version": "lark_event_inbox_event_v0", "event_id": "evt_context",
                 "message_id": message, "content": "@Context Bot", "worker_co_addressed": True,
                 "mentions": [{"name": "Context Bot"}]}],
    )
    assert recorded["accepted_count"] == 1
    observed = {"message_id": observed_id, "mentions": [{"name": mention}] if mention else []}
    assert promote_lark_event_inbox_co_addressed_item(
        **args, message_id=message, observed_event=observed,
    ) is promoted
    urgency = project_lark_event_inbox_urgency(**args)
    assert urgency["material_review_count"] == 1 and not urgency["reply_due"]


def test_verify_original_material_page_requires_matching_captures_receipts_and_acks(tmp_path: Path) -> None:
    from loopx.extensions.lark.routed_inbox import material_review_page, verify_material_review_page

    config = _config(tmp_path)
    _ingest(tmp_path, config)
    scope = {"project": tmp_path, "config_path": config}
    page = material_review_page(**scope, limit=2)
    reference = page["material_review_page_ref"]
    inbox = tmp_path / json.loads(config.read_text())["inbox_dir"]

    def verify(snapshot=page):
        before = {p: p.read_bytes() for p in inbox.rglob("*") if p.is_file()}
        result = verify_material_review_page(**scope, page=snapshot, expected=reference)
        assert before == {p: p.read_bytes() for p in inbox.rglob("*") if p.is_file()}
        assert "items" not in result
        return result

    assert not verify()["ok"]
    for number, item in enumerate(page["items"], 1):
        assert settle_lark_event_inbox_material_review(
            **scope, message_id=item["message_id"], no_follow_up_reason="Reviewed.", execute=True
        )["ok"]
        result = verify()
        assert result["settled_count"] == number
        assert result["ok"] == (number == len(page["items"]))
    assert verify() == result
    assert material_review_page(**scope, limit=2)["items"] == []
    with pytest.raises(ValueError, match="original material page"):
        verify({**page, "items": page["items"][:1]})
    ack_path = inbox / "processed.json"
    acks = ack_path.read_bytes()
    ack_path.unlink()
    assert verify()["settled_count"] == 0
    ack_path.write_bytes(acks)
    item_path = inbox / (page["items"][0]["message_id"] + ".json")
    captured = json.loads(item_path.read_text())
    item_path.write_text(json.dumps({**captured, "content": "Edited after review."}))
    assert verify()["settled_count"] == 1
    assert not verify()["ok"]


@pytest.mark.parametrize("purpose", ["", "progress"])
def test_material_page_requires_final_answer_evidence_before_and_after_ack(tmp_path, purpose):
    from loopx.extensions.lark.event_inbox import acknowledge_lark_event_inbox, load_lark_event_inbox_config
    from loopx.extensions.lark.inbox_reply import record_verified_reply_receipt
    from loopx.extensions.lark.routed_inbox import (
        material_review_page, material_review_page_existing_receipts, verify_material_review_page,
    )

    config = _config(tmp_path)
    _ingest(tmp_path, config)
    scope = {"project": tmp_path, "config_path": config}
    page = material_review_page(**scope, limit=1)
    item = page["items"][0]
    args = dict(config=load_lark_event_inbox_config(**scope), message_id=item["message_id"], event_id=item["event_id"])
    assert record_verified_reply_receipt(
        **args, provider_receipt="sha256:" + "1" * 64, reply_message_id="om_notice", receipt_purpose=purpose,
    )
    with pytest.raises(ValueError, match="receipt"):
        material_review_page_existing_receipts(**scope, page=page)
    assert acknowledge_lark_event_inbox(**scope, message_ids=[item["message_id"]], execute=True)["ok"]
    proof = dict(**scope, page=page, expected=page["material_review_page_ref"])
    assert not verify_material_review_page(**proof)["ok"]
    assert record_verified_reply_receipt(
        **args, provider_receipt="sha256:" + "2" * 64, reply_message_id="om_answer",
    )
    assert verify_material_review_page(**proof)["ok"]


def test_verify_original_material_page_accepts_verified_reply_receipt_and_ack(tmp_path: Path) -> None:
    from loopx.extensions.lark.event_inbox import acknowledge_lark_event_inbox, load_lark_event_inbox_config
    from loopx.extensions.lark.inbox_reply import record_verified_reply_receipt
    from loopx.extensions.lark.routed_inbox import (
        material_review_page,
        material_review_page_existing_receipts,
        verify_material_review_page,
    )

    config = _config(tmp_path)
    _ingest(tmp_path, config)
    scope = {"project": tmp_path, "config_path": config}
    page = material_review_page(**scope, limit=2)
    reference = page["material_review_page_ref"]
    inbox_cfg = load_lark_event_inbox_config(**scope)

    # Verified reply without ACK is reported for recovery, not yet settled.
    first = page["items"][0]
    assert record_verified_reply_receipt(
        inbox_cfg,
        first["message_id"],
        event_id=first["event_id"],
        provider_receipt="sha256:" + "1" * 64,
        reply_message_id="om_reply_verified_1",
    )
    assert not verify_material_review_page(**scope, page=page, expected=reference)["ok"]
    assert material_review_page_existing_receipts(**scope, page=page) == [
        {"message_id": first["message_id"], "receipt_kind": "reply", "acknowledged": False}
    ]

    # ACK completes reply-branch settlement; second item settles silently via material-review.
    assert acknowledge_lark_event_inbox(**scope, message_ids=[first["message_id"]], execute=True)["ok"]
    partial = verify_material_review_page(**scope, page=page, expected=reference)
    assert partial["settled_count"] == 1 and not partial["ok"]

    second = page["items"][1]
    assert settle_lark_event_inbox_material_review(
        **scope, message_id=second["message_id"], no_follow_up_reason="Noted silently.", execute=True
    )["ok"]
    final = verify_material_review_page(**scope, page=page, expected=reference)
    assert final["settled_count"] == 2 and final["ok"] is True


def test_reply_receipt_persistence_failure_surfaces_unrecorded_status_and_recovers_without_resend(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Provider delivery verified + local receipt OSError must not return ok=True/sent_verified."""
    from test_lark_inbox_reactions import ReplyRunner, _fixture

    from loopx.extensions.lark import inbox_reply as inbox_reply_mod
    from loopx.extensions.lark.event_inbox import acknowledge_lark_event_inbox

    config, _inbox, project = _fixture(tmp_path)
    cfg_doc = json.loads(config.read_text(encoding="utf-8"))
    cfg_doc["material_review"] = {"enabled": True, "drain_limit": 3}
    config.write_text(json.dumps(cfg_doc), encoding="utf-8")
    message_id = "om_reaction_fixture"
    runner = ReplyRunner(readback_text="Verified reply text.")
    attempts: list[dict[str, object]] = []
    orig_record = inbox_reply_mod.record_verified_reply_receipt
    monkeypatch.setattr(
        inbox_reply_mod,
        "record_verified_reply_receipt",
        lambda *_a, **_kw: (_ for _ in ()).throw(OSError("simulated disk full")),
    )

    failed = inbox_reply_mod.reply_lark_event_inbox(
        project=project,
        config_path=config,
        message_id=message_id,
        text="Verified reply text.",
        execute=True,
        runner=runner,
        delivery_attempt_recorder=attempts.append,
    )
    send_calls = [
        args for args in runner.calls
        if ("+messages-reply" in args or "+messages-send" in args) and "--dry-run" not in args
    ]
    assert len(send_calls) == 1
    assert failed["ok"] is False
    assert failed["status"] == "sent_verified_receipt_unrecorded"
    assert failed["reply_verified"] is True
    assert failed["receipt_persisted"] is False
    assert failed["error_code"] == "reply_receipt_persistence_failed"
    assert "do NOT resend" in str(failed.get("error") or "")

    # Recovery via verify_lark_inbox_reply records the missing receipt without re-sending, then ACK settles cleanly.
    monkeypatch.setattr(inbox_reply_mod, "record_verified_reply_receipt", orig_record)
    recovered = inbox_reply_mod.verify_lark_inbox_reply(
        project=project,
        config_path=config,
        message_id=message_id,
        text="Verified reply text.",
        attempt=attempts[0],
        runner=runner,
    )
    assert recovered["ok"] is True
    assert recovered["reply_verified"] is True
    assert recovered["receipt_persisted"] is True
    assert acknowledge_lark_event_inbox(project=project, config_path=config, message_ids=[message_id], execute=True)["ok"]
    send_calls_after = [
        args for args in runner.calls
        if ("+messages-reply" in args or "+messages-send" in args) and "--dry-run" not in args
    ]
    assert len(send_calls_after) == 1


def test_multipart_partial_readback_failure_withholds_event_receipt_until_full_batch_verified(
    tmp_path: Path,
) -> None:
    """If part 2 fails readback, event-level reply receipt must NOT be recorded until full batch recovery."""
    from test_lark_inbox_reactions import _fixture
    from test_lark_rich_parts import RichProvider

    from loopx.extensions.lark.event_inbox import acknowledge_lark_event_inbox, ingest_lark_event_inbox
    from loopx.extensions.lark.inbox_reply import reply_lark_event_inbox, verify_lark_inbox_reply
    from loopx.extensions.lark.routed_inbox import (
        material_review_page,
        material_review_page_existing_receipts,
        verify_material_review_page,
    )

    config, _inbox, project = _fixture(tmp_path)
    cfg_doc = json.loads(config.read_text(encoding="utf-8"))
    cfg_doc["capture_scope"] = "configured_chat_all"
    cfg_doc["material_review"] = {"enabled": True, "drain_limit": 3}
    config.write_text(json.dumps(cfg_doc), encoding="utf-8")
    assert ingest_lark_event_inbox(
        project=project,
        config_path=config,
        events=[{
            "schema_version": "lark_event_inbox_event_v0",
            "event_id": "evt_multipart_mat_1",
            "message_id": "om_multipart_mat_1",
            "chat_id": cfg_doc["reply"]["chat_id"],
            "create_time": "2026-08-26T00:00:00Z",
            "content": "Ordinary group material needing a long multipart reply.",
        }],
        execute=True,
    )["ok"] is True

    scope = {"project": project, "config_path": config}
    page = material_review_page(**scope, limit=2)
    reference = page["material_review_page_ref"]
    item = next(row for row in page["items"] if row["message_id"] == "om_multipart_mat_1")
    message_id = item["message_id"]

    long_markdown = "\n\n".join(f"段落 {idx}：" + ("甲" * 600) for idx in range(30))
    provider = RichProvider()
    provider.unreadable.add("om_part_1")
    attempts: list[dict[str, object]] = []

    partial = reply_lark_event_inbox(
        project=project,
        config_path=config,
        message_id=message_id,
        text=long_markdown,
        content_format="markdown",
        short_message_limit=None,
        execute=True,
        runner=provider,
        delivery_attempt_recorder=attempts.append,
    )
    assert partial["reply_verified"] is False
    assert attempts, "multipart batch attempt must be recorded for recovery"

    # Part 0 succeeded, part 1 failed readback -> NO event-level reply receipt may exist yet.
    existing_before = material_review_page_existing_receipts(**scope, page=page)
    assert not any(row.get("message_id") == message_id for row in existing_before), existing_before

    # Once part 1 readback recovers, verify_lark_inbox_reply commits the event receipt without resending.
    sends_before_recovery = len(provider.sent)
    provider.unreadable.discard("om_part_1")
    recovered = verify_lark_inbox_reply(
        project=project,
        config_path=config,
        message_id=message_id,
        text=long_markdown,
        attempt=attempts[-1],
        runner=provider,
    )
    assert recovered["ok"] is True and recovered["reply_verified"] is True
    assert recovered.get("receipt_persisted") is True
    assert len(provider.sent) == sends_before_recovery

    existing_after = material_review_page_existing_receipts(**scope, page=page)
    assert any(row.get("message_id") == message_id for row in existing_after), existing_after
    assert acknowledge_lark_event_inbox(**scope, message_ids=[message_id], execute=True)["ok"] is True
    verified_page = verify_material_review_page(**scope, page=page, expected=reference)
    assert verified_page["ok"] is True and verified_page["settled_count"] == 1


@pytest.mark.parametrize("corrupt_ledger", [False, True])
@pytest.mark.parametrize("long_reply", [False, True])
def test_direct_reply_skips_material_review_receipt_ledger_when_disabled(
    tmp_path: Path, corrupt_ledger: bool, long_reply: bool,
) -> None:
    """When material_review.enabled=False, direct replies neither create nor fail on replies/receipts.json."""
    from test_lark_inbox_reactions import _fixture
    from test_lark_rich_parts import RichProvider

    from loopx.extensions.lark.inbox_reply import reply_lark_event_inbox

    config, inbox, project = _fixture(tmp_path, lifecycle=False)
    cfg_doc = json.loads(config.read_text(encoding="utf-8"))
    cfg_doc["material_review"] = {"enabled": False}
    config.write_text(json.dumps(cfg_doc), encoding="utf-8")

    ledger_path = inbox / "replies" / "receipts.json"
    if corrupt_ledger:
        ledger_path.parent.mkdir(parents=True, exist_ok=True)
        ledger_path.write_text("{invalid-json", encoding="utf-8")

    text = (
        "\n\n".join(f"段落 {idx}：" + ("甲" * 600) for idx in range(55))
        if long_reply
        else "简短直接回复内容。"
    )
    provider = RichProvider()
    result = reply_lark_event_inbox(
        project=project,
        config_path=config,
        message_id="om_reaction_fixture",
        text=text,
        content_format="markdown",
        short_message_limit=None,
        execute=True,
        runner=provider,
    )
    assert result["ok"] is True, result
    assert result["status"] == "sent_verified", result
    assert result["reply_verified"] is True, result
    if corrupt_ledger:
        assert ledger_path.read_text(encoding="utf-8") == "{invalid-json"
    else:
        assert not ledger_path.exists()


@pytest.mark.parametrize("mr_setting", [None, {"enabled": False}, {"enabled": True}])
def test_drain_instruction_gates_autonomous_group_reply_guidance_on_material_review_enabled(
    tmp_path: Path, mr_setting: dict[str, object] | None,
) -> None:
    """Reply-only routes (disabled or omitted material_review) must not receive autonomous group-reply guidance."""
    from loopx.extensions.lark.event_inbox import inspect_lark_event_inbox

    config = _config(tmp_path)
    cfg_doc = json.loads(config.read_text(encoding="utf-8"))
    if mr_setting is None:
        cfg_doc.pop("material_review", None)
    else:
        cfg_doc["material_review"] = mr_setting
    config.write_text(json.dumps(cfg_doc), encoding="utf-8")
    _ingest(tmp_path, config)

    drained = inspect_lark_event_inbox(project=tmp_path, config_path=config, limit=10)
    instruction = str(drained.get("instruction") or "")
    if mr_setting and mr_setting.get("enabled") is True:
        assert "Decide autonomously" in instruction
    else:
        assert "Decide autonomously" not in instruction
        assert "ordinary unaddressed group messages" not in instruction
        assert "Send and verify any required reply" in instruction


def test_mixed_collector_drain_scopes_autonomous_guidance_to_material_review_routes_only(
    tmp_path: Path,
) -> None:
    """In a mixed collector, ordinary drain scopes autonomous guidance strictly to enabled route_keys."""
    from loopx.extensions.lark.routed_inbox import inspect_routed_lark_event_inbox

    route_mr_cfg = tmp_path / ".loopx" / "config" / "lark" / "route-mr.json"
    route_reply_cfg = tmp_path / ".loopx" / "config" / "lark" / "route-reply.json"
    route_mr_cfg.parent.mkdir(parents=True, exist_ok=True)
    route_mr_cfg.write_text(
        json.dumps({
            "schema_version": "lark_event_inbox_config_v0",
            "enabled": True,
            "inbox_dir": ".loopx/inbox/lark/route-mr",
            "capture_scope": "configured_chat_all",
            "reply": {"enabled": True, "sender_profile": "bot-a", "sender_identity": "bot", "bot_display_name": "Bot", "chat_id": "oc_mr"},
            "material_review": {"enabled": True, "drain_limit": 3},
        }),
        encoding="utf-8",
    )
    route_reply_cfg.write_text(
        json.dumps({
            "schema_version": "lark_event_inbox_config_v0",
            "enabled": True,
            "inbox_dir": ".loopx/inbox/lark/route-reply",
            "capture_scope": "configured_chat_all",
            "reply": {"enabled": True, "sender_profile": "bot-a", "sender_identity": "bot", "bot_display_name": "Bot", "chat_id": "oc_reply"},
            "material_review": {"enabled": False},
        }),
        encoding="utf-8",
    )
    collector_cfg = tmp_path / ".loopx" / "config" / "lark" / "collector.json"
    collector_cfg.write_text(
        json.dumps({
            "schema_version": "lark_event_collector_config_v1",
            "enabled": True,
            "service_name": "loopx-shared-context",
            "event_key": "im.message.receive_v1",
            "identity": "bot",
            "supervisor": "systemd",
            "consume_timeout": "30m",
            "lark_cli_bin": "lark-cli",
            "routes": [
                {"route_key": "route-mr", "chat_id": "oc_mr", "event_inbox_config": ".loopx/config/lark/route-mr.json"},
                {"route_key": "route-reply", "chat_id": "oc_reply", "event_inbox_config": ".loopx/config/lark/route-reply.json"},
            ],
        }),
        encoding="utf-8",
    )
    mixed = inspect_routed_lark_event_inbox(project=tmp_path, config_path=collector_cfg, limit=10)
    inst = str(mixed.get("instruction") or "")
    assert "route-mr" in inst
    assert "route-reply" not in inst
    assert "do not autonomously reply to ordinary unaddressed group messages" in inst
