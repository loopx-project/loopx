"""Voiding a quota spend must follow the spend instant, not one ISO spelling."""

from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from loopx.control_plane.quota.decision_summary import compact_quota_decision
from loopx.control_plane.quota.slot_accounting import (
    build_quota_slot_void_preview_for_decision,
    commit_quota_slot_void,
)
from loopx.quota import goal_quota_with_spend_ledger


GOAL_ID = "quota-void-instant"
AGENT_ID = "codex-main-control"
STORED_AT = "2026-08-31T09:00:00+08:00"
UTC_Z = "2026-08-31T01:00:00Z"
UTC_OFFSET = "2026-08-31T01:00:00+00:00"
OTHER_AT = "2026-08-31T10:00:00+08:00"


def _decision(spent_slots: int) -> dict[str, Any]:
    return {
        "should_run": True,
        "normal_delivery_allowed": True,
        "recovery_delivery_allowed": False,
        "effective_action": "advance",
        "self_repair_allowed": False,
        "capability_repair_allowed": False,
        "workspace_repair_allowed": False,
        "state": "eligible",
        "safe_bypass_allowed": False,
        "safe_bypass_kind": None,
        "blocked_action_scope": None,
        "agent_identity": {"agent_id": AGENT_ID},
        "quota": {
            "compute": 1.0,
            "window_hours": 24,
            "slot_minutes": 1,
            "spent_slots": spent_slots,
            "allowed_slots": 1440,
        },
    }


def _write_spend(runtime_root: Path, generated_at: str, *, slots: int = 2, name: str = "spend") -> None:
    runs_dir = runtime_root / "goals" / GOAL_ID / "runs"
    runs_dir.mkdir(parents=True, exist_ok=True)
    target_path = runs_dir / f"{name}-quota-slot-spent.json"
    target = {
        "generated_at": generated_at,
        "goal_id": GOAL_ID,
        "classification": "quota_slot_spent",
        "agent_id": AGENT_ID,
        "quota_event": {
            "event_type": "quota_slot_spent",
            "source": "heartbeat",
            "slots": slots,
            "reason_summary": "fixture spend",
            "agent_id": AGENT_ID,
            "before": compact_quota_decision(_decision(0)),
            "after": compact_quota_decision(_decision(slots)),
        },
    }
    target_path.write_text(json.dumps(target, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    index_path = runs_dir / "index.jsonl"
    existing = index_path.read_text(encoding="utf-8") if index_path.exists() else ""
    index_record = {
        "generated_at": generated_at,
        "goal_id": GOAL_ID,
        "classification": "quota_slot_spent",
        "agent_id": AGENT_ID,
        "json_path": str(target_path),
        "markdown_path": str(target_path.with_suffix(".md")),
        "quota_event": target["quota_event"],
    }
    index_path.write_text(existing + json.dumps(index_record) + "\n", encoding="utf-8")


def test_void_preview_accepts_equivalent_utc_spellings(tmp_path: Path) -> None:
    runtime_root = tmp_path / "runtime"
    _write_spend(runtime_root, STORED_AT)
    status = {"runtime_root": str(runtime_root)}

    exact = build_quota_slot_void_preview_for_decision(
        status, goal_id=GOAL_ID, voided_run_generated_at=STORED_AT, before=_decision(2),
    )
    utc_z = build_quota_slot_void_preview_for_decision(
        status, goal_id=GOAL_ID, voided_run_generated_at=UTC_Z, before=_decision(2),
    )
    utc_offset = build_quota_slot_void_preview_for_decision(
        status, goal_id=GOAL_ID, voided_run_generated_at=UTC_OFFSET, before=_decision(2),
    )

    assert exact["ok"] is True
    assert utc_z["ok"] is True, utc_z
    assert utc_offset["ok"] is True, utc_offset
    assert utc_z["voided_run_generated_at"] == STORED_AT
    assert utc_offset["slots"] == 2


def test_void_preview_still_rejects_a_different_instant(tmp_path: Path) -> None:
    runtime_root = tmp_path / "runtime"
    _write_spend(runtime_root, STORED_AT)
    preview = build_quota_slot_void_preview_for_decision(
        {"runtime_root": str(runtime_root)},
        goal_id=GOAL_ID,
        voided_run_generated_at=OTHER_AT,
        before=_decision(2),
    )
    assert preview["ok"] is False
    assert "not found" in str(preview["reason"])


def test_void_preview_distinguishes_spends_within_one_millisecond(tmp_path: Path) -> None:
    runtime_root = tmp_path / "runtime"
    stored = "2026-08-31T09:00:00.123456+08:00"
    _write_spend(runtime_root, stored)
    status = {"runtime_root": str(runtime_root)}
    target = "2026-08-31T01:00:00.123457Z"
    missing = build_quota_slot_void_preview_for_decision(
        status, goal_id=GOAL_ID, voided_run_generated_at=target, before=_decision(2),
    )
    assert missing["ok"] is False
    assert "not found" in missing["reason"]

    _write_spend(runtime_root, target, name="later")
    match = build_quota_slot_void_preview_for_decision(
        status, goal_id=GOAL_ID, voided_run_generated_at="2026-08-31T01:00:00.123456Z", before=_decision(4),
    )
    assert match["ok"] is True
    assert match["voided_run_generated_at"] == stored


def test_void_preview_refuses_ambiguous_equivalent_spends(tmp_path: Path) -> None:
    runtime_root = tmp_path / "runtime"
    _write_spend(runtime_root, STORED_AT, name="offset")
    _write_spend(runtime_root, UTC_Z, name="utc")
    preview = build_quota_slot_void_preview_for_decision(
        {"runtime_root": str(runtime_root)},
        goal_id=GOAL_ID,
        voided_run_generated_at=UTC_OFFSET,
        before=_decision(4),
    )
    assert preview["ok"] is False
    assert "exact stored generated_at" in str(preview["reason"])

    exact = build_quota_slot_void_preview_for_decision(
        {"runtime_root": str(runtime_root)},
        goal_id=GOAL_ID,
        voided_run_generated_at=STORED_AT,
        before=_decision(4),
    )
    assert exact["ok"] is True
    assert exact["voided_run_generated_at"] == STORED_AT


def test_executed_void_with_utc_spelling_clears_the_rolling_spend(tmp_path: Path) -> None:
    runtime_root = tmp_path / "runtime"
    _write_spend(runtime_root, STORED_AT)
    written = commit_quota_slot_void(
        {"runtime_root": str(runtime_root)},
        goal_id=GOAL_ID,
        voided_run_generated_at=UTC_Z,
        before=_decision(2),
        execute=True,
        source="heartbeat",
        reason_summary="void equivalent spelling",
        generated_at="2026-08-31T09:05:00+08:00",
        effect_id="quota-void:instant-spelling",
    )
    assert written["ok"] is True, written
    assert written["appended"] is True
    assert written["quota_event"]["voided_run_generated_at"] == STORED_AT

    runs = []
    index_path = runtime_root / "goals" / GOAL_ID / "runs" / "index.jsonl"
    for line in index_path.read_text(encoding="utf-8").splitlines():
        runs.append(json.loads(line))
    ledger = goal_quota_with_spend_ledger(
        {"id": GOAL_ID, "quota": {"compute": 1.0, "window_hours": 24, "slot_minutes": 1}},
        runs,
        now=datetime(2026, 8, 31, 2, 0, tzinfo=timezone.utc),
        runs_dir=runtime_root / "goals" / GOAL_ID / "runs",
    )
    assert ledger["spent_slots"] == 0


def test_ledger_cancels_a_void_whose_target_spelling_differs() -> None:
    goal = {"id": GOAL_ID, "quota": {"compute": 1.0, "window_hours": 24, "slot_minutes": 1, "allowed_slots": 60}}
    spend = {
        "generated_at": STORED_AT,
        "goal_id": GOAL_ID,
        "classification": "quota_slot_spent",
        "quota_event": {"event_type": "quota_slot_spent", "slots": 2},
    }
    void = {
        "generated_at": "2026-08-31T09:05:00+08:00",
        "goal_id": GOAL_ID,
        "classification": "quota_slot_voided",
        "quota_event": {
            "event_type": "quota_slot_voided",
            "slots": 2,
            "voided_run_generated_at": UTC_Z,
        },
    }
    now = datetime(2026, 8, 31, 2, 0, tzinfo=timezone.utc)
    assert goal_quota_with_spend_ledger(goal, [spend], now=now)["spent_slots"] == 2
    assert goal_quota_with_spend_ledger(goal, [spend, void], now=now)["spent_slots"] == 0
