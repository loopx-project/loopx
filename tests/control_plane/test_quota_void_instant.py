"""Voiding a quota spend must follow the spend instant, not one ISO spelling."""

from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import pytest

from loopx.control_plane.quota.decision_summary import compact_quota_decision
from loopx.control_plane.quota.slot_accounting import (
    build_quota_slot_void_preview_for_decision,
    commit_quota_slot_void,
)
from loopx.control_plane.quota.usage_summary import build_usage_summary
from loopx.control_plane.runtime.time import parse_timestamp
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


def test_void_preview_treats_equivalent_index_rows_as_one_debit(tmp_path: Path) -> None:
    runtime_root = tmp_path / "runtime"
    _write_spend(runtime_root, STORED_AT)
    runs_dir = runtime_root / "goals" / GOAL_ID / "runs"
    index_path = runs_dir / "index.jsonl"
    first = json.loads(index_path.read_text(encoding="utf-8").splitlines()[0])
    duplicate = {**first, "generated_at": UTC_Z}
    index_path.write_text(
        json.dumps(first) + "\n" + json.dumps(duplicate) + "\n",
        encoding="utf-8",
    )

    preview = build_quota_slot_void_preview_for_decision(
        {"runtime_root": str(runtime_root)},
        goal_id=GOAL_ID,
        voided_run_generated_at=UTC_OFFSET,
        before=_decision(2),
    )
    assert preview["ok"] is True, preview
    assert preview["slots"] == 2

    from loopx.history import load_index_snapshot

    snapshot = load_index_snapshot(index_path, runs_dir=runs_dir, goal_id=GOAL_ID)
    ledger = goal_quota_with_spend_ledger(
        {"id": GOAL_ID, "quota": {"compute": 1.0, "window_hours": 24, "slot_minutes": 1}},
        snapshot.records,
        runs_dir=runs_dir,
        now=datetime(2026, 8, 31, 2, 0, tzinfo=timezone.utc),
    )
    assert ledger["spent_slots"] == 2
    assert ledger.get("unreadable_event_count", 0) == 0


@pytest.mark.parametrize("alias_first", [True, False])
def test_executed_void_ignores_equivalent_index_row_order(
    tmp_path: Path, alias_first: bool,
) -> None:
    runtime_root = tmp_path / "runtime"
    _write_spend(runtime_root, STORED_AT, slots=2, name="first")
    _write_spend(runtime_root, UTC_OFFSET, slots=3, name="second")
    runs_dir = runtime_root / "goals" / GOAL_ID / "runs"
    index_path = runs_dir / "index.jsonl"
    rows = [json.loads(line) for line in index_path.read_text(encoding="utf-8").splitlines()]
    first = next(row for row in rows if row["generated_at"] == STORED_AT)
    second = next(row for row in rows if row["generated_at"] == UTC_OFFSET)
    alias = {**first, "generated_at": UTC_Z}
    ordered = [alias, first, second] if alias_first else [first, alias, second]
    index_path.write_text("".join(json.dumps(row) + "\n" for row in ordered), encoding="utf-8")

    committed = commit_quota_slot_void(
        {"runtime_root": str(runtime_root)},
        goal_id=GOAL_ID,
        voided_run_generated_at=STORED_AT,
        before=_decision(5),
        execute=True,
        source="heartbeat",
        reason_summary="void one debit despite an equivalent index alias",
    )
    assert committed["ok"] is True, committed
    assert committed["appended"] is True

    from loopx.history import load_index_snapshot

    snapshot = load_index_snapshot(index_path, runs_dir=runs_dir, goal_id=GOAL_ID)
    ledger = goal_quota_with_spend_ledger(
        {"id": GOAL_ID, "quota": {"compute": 1.0, "window_hours": 24, "slot_minutes": 1}},
        snapshot.records,
        runs_dir=runs_dir,
        now=datetime(2026, 8, 31, 2, 0, tzinfo=timezone.utc),
    )
    assert ledger["spent_slots"] == 3
    assert ledger.get("unreadable_event_count", 0) == 0

    summary = build_usage_summary(
        {"runs": snapshot.records},
        parse_timestamp=parse_timestamp,
        now=datetime(2026, 8, 31, 2, 0, tzinfo=timezone.utc),
        runtime_root=runtime_root,
    )
    assert summary["goals"][0]["quota_spend_slots_24h"] == 3
    assert summary["goals"][0]["quota_spend_slots_7d"] == 3


@pytest.mark.parametrize("alias_first", [True, False])
def test_repeated_void_of_one_spend_keeps_the_other_debit(
    tmp_path: Path, alias_first: bool,
) -> None:
    runtime_root = tmp_path / "runtime"
    _write_spend(runtime_root, STORED_AT, slots=2, name="first")
    _write_spend(runtime_root, UTC_OFFSET, slots=3, name="second")
    runs_dir = runtime_root / "goals" / GOAL_ID / "runs"
    index_path = runs_dir / "index.jsonl"
    rows = [json.loads(line) for line in index_path.read_text(encoding="utf-8").splitlines()]
    first = next(row for row in rows if row["generated_at"] == STORED_AT)
    second = next(row for row in rows if row["generated_at"] == UTC_OFFSET)
    alias = {**first, "generated_at": UTC_OFFSET}
    ordered = [alias, first, second] if alias_first else [first, alias, second]
    index_path.write_text("".join(json.dumps(row) + "\n" for row in ordered), encoding="utf-8")

    for minute, effect_id in ((5, "void-first-a"), (6, "void-first-a-again")):
        committed = commit_quota_slot_void(
            {"runtime_root": str(runtime_root)},
            goal_id=GOAL_ID,
            voided_run_generated_at=STORED_AT,
            before=_decision(5),
            execute=True,
            source="heartbeat",
            reason_summary="repeat void of the first debit",
            effect_id=effect_id,
            generated_at=f"2026-08-31T09:0{minute}:00+08:00",
        )
        assert committed["ok"] is True, committed
        assert committed["appended"] is True

    from loopx.history import load_index_snapshot

    snapshot = load_index_snapshot(index_path, runs_dir=runs_dir, goal_id=GOAL_ID)
    ledger = goal_quota_with_spend_ledger(
        {"id": GOAL_ID, "quota": {"compute": 1.0, "window_hours": 24, "slot_minutes": 1}},
        snapshot.records,
        runs_dir=runs_dir,
        now=datetime(2026, 8, 31, 2, 0, tzinfo=timezone.utc),
    )
    assert ledger["spent_slots"] == 3
    assert ledger.get("unreadable_event_count", 0) == 0

    summary = build_usage_summary(
        {"runs": snapshot.records},
        parse_timestamp=parse_timestamp,
        now=datetime(2026, 8, 31, 2, 0, tzinfo=timezone.utc),
        runtime_root=runtime_root,
    )
    assert summary["goals"][0]["quota_spend_slots_24h"] == 3
    assert summary["goals"][0]["quota_spend_slots_7d"] == 3


@pytest.mark.parametrize("rewritten_at", [UTC_OFFSET, UTC_Z])
def test_voided_spend_stays_cancelled_after_index_timestamp_rewrite(
    tmp_path: Path, rewritten_at: str,
) -> None:
    runtime_root = tmp_path / "runtime"
    _write_spend(runtime_root, STORED_AT, slots=2, name="first")
    committed = commit_quota_slot_void(
        {"runtime_root": str(runtime_root)},
        goal_id=GOAL_ID,
        voided_run_generated_at=STORED_AT,
        before=_decision(2),
        execute=True,
        source="heartbeat",
        reason_summary="void the only debit before rewriting its index stamp",
    )
    assert committed["ok"] is True, committed
    assert committed["appended"] is True

    from loopx.history import load_index_snapshot

    runs_dir = runtime_root / "goals" / GOAL_ID / "runs"
    index_path = runs_dir / "index.jsonl"
    snapshot = load_index_snapshot(index_path, runs_dir=runs_dir, goal_id=GOAL_ID)
    goal = {"id": GOAL_ID, "quota": {"compute": 1.0, "window_hours": 24, "slot_minutes": 1}}
    now = datetime(2026, 8, 31, 2, 0, tzinfo=timezone.utc)
    ledger = goal_quota_with_spend_ledger(
        goal, snapshot.records, runs_dir=runs_dir, now=now,
    )
    assert ledger["spent_slots"] == 0

    rows = [json.loads(line) for line in index_path.read_text(encoding="utf-8").splitlines()]
    rewritten = 0
    for row in rows:
        if row.get("classification") == "quota_slot_spent" and row.get("generated_at") == STORED_AT:
            row["generated_at"] = rewritten_at
            rewritten += 1
    assert rewritten == 1
    index_path.write_text("".join(json.dumps(row) + "\n" for row in rows), encoding="utf-8")

    snapshot = load_index_snapshot(index_path, runs_dir=runs_dir, goal_id=GOAL_ID)
    ledger = goal_quota_with_spend_ledger(
        goal, snapshot.records, runs_dir=runs_dir, now=now,
    )
    assert ledger["spent_slots"] == 0
    assert ledger.get("unreadable_event_count", 0) == 0

    summary = build_usage_summary(
        {"runs": snapshot.records},
        parse_timestamp=parse_timestamp,
        now=now,
        runtime_root=runtime_root,
    )
    assert summary["goals"][0]["quota_spend_slots_24h"] == 0
    assert summary["goals"][0]["quota_spend_slots_7d"] == 0


@pytest.mark.parametrize("reverse", [False, True])
def test_index_rewrite_cannot_transfer_a_void_to_a_sibling(tmp_path: Path, reverse: bool) -> None:
    from loopx.history import load_index_snapshot

    root = tmp_path / "runtime"
    _write_spend(root, STORED_AT, slots=2, name="first")
    _write_spend(root, UTC_OFFSET, slots=1, name="second")
    runs_dir = root / "goals" / GOAL_ID / "runs"
    index = runs_dir / "index.jsonl"
    rows = [json.loads(line) for line in index.read_text().splitlines()]
    for row in rows:
        del row["quota_event"]  # historical rows refer to the original external records
    index.write_text("".join(json.dumps(row) + "\n" for row in rows))
    result = commit_quota_slot_void(
        {"runtime_root": str(root)}, goal_id=GOAL_ID, voided_run_generated_at=STORED_AT,
        before=_decision(3), execute=True, source="heartbeat", reason_summary="void the first debit",
        generated_at=OTHER_AT,
    )
    assert result["ok"] and result["appended"]
    first, second, correction = [json.loads(line) for line in index.read_text().splitlines()]
    first["generated_at"], second["generated_at"] = UTC_Z, STORED_AT
    ordered = [second, first] if reverse else [first, second]
    index.write_text("".join(json.dumps(row) + "\n" for row in [*ordered, correction]))
    records = load_index_snapshot(index, runs_dir=runs_dir, goal_id=GOAL_ID).records
    now = datetime(2026, 8, 31, 2, 1, tzinfo=timezone.utc)
    goal = {"id": GOAL_ID, "quota": {"compute": 1.0, "window_hours": 24, "slot_minutes": 1}}
    ledger = goal_quota_with_spend_ledger(goal, records, runs_dir=runs_dir, now=now)
    assert ledger.get("unreadable_event_count", 0) == 0
    assert ledger["spent_slots"] == 1
    summary = build_usage_summary({"runs": records}, parse_timestamp=parse_timestamp, now=now, runtime_root=root)
    for window in ("24h", "7d"):
        assert summary["goals"][0][f"quota_spend_slots_{window}"] == 1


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
    summary = build_usage_summary(
        {"runs": [spend, void]},
        parse_timestamp=parse_timestamp,
        now=now,
    )
    assert summary["totals"]["quota_spend_slots_24h"] == 0
    assert summary["totals"]["quota_spend_slots_7d"] == 0
    assert summary["goals"][0]["quota_spend_slots_24h"] == 0


def _quota_run(
    goal_id: str,
    generated_at: str,
    classification: str,
    *,
    slots: int = 2,
    voided_run_generated_at: str | None = None,
) -> dict[str, Any]:
    event: dict[str, Any] = {"event_type": classification, "slots": slots}
    if voided_run_generated_at is not None:
        event["voided_run_generated_at"] = voided_run_generated_at
    return {
        "generated_at": generated_at,
        "goal_id": goal_id,
        "classification": classification,
        "quota_event": event,
    }


def test_usage_summary_matches_ledger_for_equivalent_void_spellings() -> None:
    now = datetime(2026, 8, 31, 2, 0, tzinfo=timezone.utc)
    spend = _quota_run(GOAL_ID, STORED_AT, "quota_slot_spent")
    void = _quota_run(
        GOAL_ID,
        "2026-08-31T09:05:00+08:00",
        "quota_slot_voided",
        voided_run_generated_at=UTC_Z,
    )
    other = _quota_run("quota-void-other", STORED_AT, "quota_slot_spent")
    runs = [spend, void, other]
    summary = build_usage_summary(
        {"runs": runs},
        parse_timestamp=parse_timestamp,
        now=now,
    )
    goals = {row["goal_id"]: row for row in summary["goals"]}

    assert goal_quota_with_spend_ledger(
        {"id": GOAL_ID, "quota": {"compute": 1.0, "window_hours": 24, "slot_minutes": 1}},
        [spend, void],
        now=now,
    )["spent_slots"] == 0
    assert goal_quota_with_spend_ledger(
        {"id": "quota-void-other", "quota": {"compute": 1.0, "window_hours": 24, "slot_minutes": 1}},
        [other],
        now=now,
    )["spent_slots"] == 2
    assert goals[GOAL_ID]["quota_spend_slots_24h"] == 0
    assert goals[GOAL_ID]["quota_spend_slots_7d"] == 0
    assert goals["quota-void-other"]["quota_spend_slots_24h"] == 2
    assert goals["quota-void-other"]["quota_spend_slots_7d"] == 2
    assert summary["totals"]["quota_spend_slots_24h"] == 2
    assert summary["totals"]["quota_spend_slots_7d"] == 2


def test_usage_summary_keeps_ambiguous_and_adjacent_spends_charged() -> None:
    now = datetime(2026, 8, 31, 2, 0, tzinfo=timezone.utc)
    ambiguous_runs = [
        _quota_run(GOAL_ID, STORED_AT, "quota_slot_spent"),
        _quota_run(GOAL_ID, UTC_Z, "quota_slot_spent"),
        _quota_run(
            GOAL_ID,
            "2026-08-31T09:05:00+08:00",
            "quota_slot_voided",
            voided_run_generated_at=UTC_OFFSET,
        ),
    ]
    adjacent_spend = _quota_run(
        GOAL_ID,
        "2026-08-31T09:00:00.123456+08:00",
        "quota_slot_spent",
    )
    adjacent_void = _quota_run(
        GOAL_ID,
        "2026-08-31T09:05:00+08:00",
        "quota_slot_voided",
        voided_run_generated_at="2026-08-31T01:00:00.123457Z",
    )
    goal = {"id": GOAL_ID, "quota": {"compute": 1.0, "window_hours": 24, "slot_minutes": 1}}

    ambiguous = build_usage_summary(
        {"runs": ambiguous_runs},
        parse_timestamp=parse_timestamp,
        now=now,
    )
    adjacent = build_usage_summary(
        {"runs": [adjacent_spend, adjacent_void]},
        parse_timestamp=parse_timestamp,
        now=now,
    )

    assert goal_quota_with_spend_ledger(goal, ambiguous_runs, now=now)["spent_slots"] == 4
    assert ambiguous["totals"]["quota_spend_slots_24h"] == 4
    assert ambiguous["goals"][0]["quota_spend_slots_24h"] == 4
    assert goal_quota_with_spend_ledger(
        goal, [adjacent_spend, adjacent_void], now=now
    )["spent_slots"] == 2
    assert adjacent["totals"]["quota_spend_slots_24h"] == 2
    assert adjacent["goals"][0]["quota_spend_slots_24h"] == 2


def test_nonexact_void_keeps_two_spends_that_share_one_stored_timestamp(
    tmp_path: Path,
) -> None:
    runtime_root = tmp_path / "runtime"
    _write_spend(runtime_root, STORED_AT, name="first")
    _write_spend(runtime_root, STORED_AT, name="second")
    preview = build_quota_slot_void_preview_for_decision(
        {"runtime_root": str(runtime_root)},
        goal_id=GOAL_ID,
        voided_run_generated_at=UTC_Z,
        before=_decision(4),
    )
    assert preview["ok"] is False
    assert "exact stored generated_at" in str(preview["reason"])

    now = datetime(2026, 8, 31, 2, 0, tzinfo=timezone.utc)
    runs = [
        _quota_run(GOAL_ID, STORED_AT, "quota_slot_spent"),
        _quota_run(GOAL_ID, STORED_AT, "quota_slot_spent"),
        _quota_run(
            GOAL_ID,
            "2026-08-31T09:05:00+08:00",
            "quota_slot_voided",
            voided_run_generated_at=UTC_Z,
        ),
    ]
    goal = {"id": GOAL_ID, "quota": {"compute": 1.0, "window_hours": 24, "slot_minutes": 1}}
    summary = build_usage_summary(
        {"runs": runs},
        parse_timestamp=parse_timestamp,
        now=now,
    )

    assert goal_quota_with_spend_ledger(goal, runs[:2], now=now)["spent_slots"] == 4
    assert goal_quota_with_spend_ledger(goal, runs, now=now)["spent_slots"] == 4
    assert summary["totals"]["quota_spend_slots_24h"] == 4
    assert summary["totals"]["quota_spend_slots_7d"] == 4
    assert summary["goals"][0]["quota_spend_slots_24h"] == 4
    assert summary["goals"][0]["quota_spend_slots_7d"] == 4


@pytest.mark.parametrize("reverse", [False, True])
def test_nonexact_void_cannot_choose_between_inline_and_artifact_spends(
    tmp_path: Path, reverse: bool,
) -> None:
    _write_spend(tmp_path, STORED_AT)
    runs_dir = tmp_path / "goals" / GOAL_ID / "runs"
    runs = [
        json.loads((runs_dir / "index.jsonl").read_text()),
        _quota_run(GOAL_ID, UTC_OFFSET, "quota_slot_spent", slots=3),
        _quota_run(GOAL_ID, OTHER_AT, "quota_slot_voided", voided_run_generated_at=UTC_Z),
    ]
    if reverse:
        runs.reverse()
    now = datetime(2026, 8, 31, 3, tzinfo=timezone.utc)
    goal = {"id": GOAL_ID, "quota": {"compute": 1.0, "window_hours": 24, "slot_minutes": 1}}
    ledger = goal_quota_with_spend_ledger(goal, runs, now=now, runs_dir=runs_dir)
    summary = build_usage_summary(
        {"runs": runs}, parse_timestamp=parse_timestamp, now=now, runtime_root=tmp_path,
    )
    assert ledger["spent_slots"] == 5
    assert summary["totals"]["quota_spend_slots_24h"] == 5
    assert summary["totals"]["quota_spend_slots_7d"] == 5
