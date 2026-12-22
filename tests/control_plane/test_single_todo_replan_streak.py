"""End-to-end File and SQLite tests for multi-window single-Todo periodic streaks (#11955)."""
from __future__ import annotations

import json
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

from tests.control_plane.canonical_authority_fixture import (
    managed_module_sqlite_runtime,
)
from tests.control_plane.test_quota_settlement_cli import (
    AGENT_ID,
    GOAL_ID,
    TODO_ID,
    _classification_count,
    _initialize_fixture_authority,
    _initialize_git_checkout,
    _run_cli,
    _write_fixture,
)


@pytest.fixture(scope="module", autouse=True)
def _module_sqlite_runtime(tmp_path_factory: pytest.TempPathFactory) -> Iterator[None]:
    with managed_module_sqlite_runtime(tmp_path_factory, "single-todo-replan-streak-runtime"):
        yield


def _setup_streak_fixture(tmp_path: Path, provider: str) -> tuple[Path, Path, Path]:
    project, runtime, registry = _write_fixture(tmp_path)
    _initialize_git_checkout(project)
    data = json.loads(registry.read_text())
    data["goals"][0]["quota"]["allowed_slots"] = 20
    registry.write_text(json.dumps(data))
    _initialize_fixture_authority(project, runtime, provider=provider, handoff_mode="soft_claim")
    rc, configured = _run_cli(
        registry,
        runtime,
        "configure-goal",
        "--goal-id",
        GOAL_ID,
        "--execution-replan-after-turns",
        "2",
        "--execute",
    )
    assert rc == 0, configured
    return project, runtime, registry


@pytest.mark.parametrize("provider", ["file", "sqlite"])
def test_multi_window_single_todo_streak_enforces_review_and_resets_on_sibling(
    tmp_path: Path, provider: str
) -> None:
    project, runtime, registry = _setup_streak_fixture(tmp_path, provider)

    def cli(*args: str) -> tuple[int, dict[str, Any]]:
        return _run_cli(registry, runtime, *args, cwd=project)

    rc, added = cli(
        "todo",
        "add",
        "--goal-id",
        GOAL_ID,
        "--role",
        "agent",
        "--claimed-by",
        AGENT_ID,
        "--text",
        "Verify independent sibling task",
        "--task-class",
        "advancement_task",
        "--action-kind",
        "validate",
        "--target-key",
        "sibling-check",
    )
    assert rc == 0, added
    sibling_id = added["todo_id"]

    def settle_ordinary(turn_id: str, todo_id: str) -> None:
        binding = ("--goal-id", GOAL_ID, "--agent-id", AGENT_ID, "--todo-id", todo_id, "--turn-instance-id", turn_id)
        rc_g, guard = cli("quota", "should-run", "--codex-app", *binding)
        assert rc_g == 0 and guard["normal_delivery_allowed"], guard
        assert not guard.get("replan_action_packet"), guard
        rc_r, res = cli(
            "refresh-state",
            *binding,
            "--classification",
            "validated_progress",
            "--delivery-batch-scale",
            "implementation",
            "--delivery-outcome",
            "outcome_progress",
            "--delivery-boundary",
            "in_flight_continuation",
            "--no-global-sync",
            "--suppress-external-sinks",
            "--settle-turn",
            "--settlement-receipt",
        )
        assert rc_r == 0, res

    # Window 1: 2 consecutive settled turns on TODO_ID -> triggers periodic_review_due (single window only).
    settle_ordinary("win1-t1", TODO_ID)
    settle_ordinary("win1-t2", TODO_ID)

    win1_binding = ("--goal-id", GOAL_ID, "--agent-id", AGENT_ID, "--todo-id", TODO_ID, "--turn-instance-id", "win1-replan")
    rc, win1_guard = cli("quota", "should-run", "--codex-app", *win1_binding)
    assert rc == 0 and win1_guard["normal_delivery_allowed"], win1_guard
    win1_trigger = win1_guard["autonomous_replan_obligation"]["triggers"][0]
    assert win1_trigger["kind"] == "periodic_review_due"
    assert win1_trigger.get("single_todo_id") == TODO_ID
    assert "single_todo_consecutive_turns" not in win1_trigger
    assert "single_todo_review_windows" not in win1_trigger
    assert "single_todo_streak" not in win1_guard["replan_action_packet"]["writeback_contract"]

    # Window 1 permits periodic_review=false (with descriptive todo_delta text).
    win1_offer = win1_guard["replan_action_packet"]["writeback_contract"]["periodic_review"]
    vision_path = tmp_path / "vision.json"
    vision_w1 = {
        "schema_version": "goal_vision_replan_contract_v0",
        "state": "active",
        "vision_patch": {"acceptance_summary": "Complete batch 1 checks."},
        "todo_delta": [f"retain:{TODO_ID}", "Batch 1 descriptive note."],
        "path_delta": {
            "outcome": "continue",
            "prior_assumption": "Inputs are ready.",
            "observed_reality": "Batch 1 verified.",
            "retained": ["Continue bounded work."],
            "evidence_refs": ["artifact:batch-1"],
        },
        "periodic_review": {
            "reference_context_id": win1_offer["reference_context_id"],
            "reference_obligation_id": win1_offer["reference_obligation_id"],
            "review": False,
        },
    }
    vision_path.write_text(json.dumps(vision_w1))
    rc, win1_settled = cli(
        "refresh-state",
        *win1_binding,
        "--classification",
        "validated_progress",
        "--delivery-batch-scale",
        "implementation",
        "--delivery-outcome",
        "outcome_progress",
        "--delivery-boundary",
        "semantic_closeout",
        "--agent-vision-json",
        str(vision_path),
        "--no-global-sync",
        "--suppress-external-sinks",
        "--settle-turn",
        "--settlement-receipt",
    )
    assert rc == 0, win1_settled
    assert _classification_count(runtime, "quota_slot_spent") == 3

    # Window 2: 2 more settled turns on TODO_ID -> 5 consecutive turns across 2 review windows.
    settle_ordinary("win2-t1", TODO_ID)
    settle_ordinary("win2-t2", TODO_ID)
    assert _classification_count(runtime, "quota_slot_spent") == 5

    win2_binding = ("--goal-id", GOAL_ID, "--agent-id", AGENT_ID, "--todo-id", TODO_ID, "--turn-instance-id", "win2-replan")
    rc, win2_guard = cli("quota", "should-run", "--codex-app", *win2_binding)
    assert rc == 0 and win2_guard["normal_delivery_allowed"], win2_guard
    win2_trigger = win2_guard["autonomous_replan_obligation"]["triggers"][0]
    assert win2_trigger["kind"] == "periodic_review_due"
    assert win2_trigger.get("single_todo_id") == TODO_ID
    assert win2_trigger.get("single_todo_consecutive_turns") == 5
    assert win2_trigger.get("single_todo_review_windows") == 2
    streak_contract = win2_guard["replan_action_packet"]["writeback_contract"]["single_todo_streak"]
    assert streak_contract["todo_id"] == TODO_ID
    assert streak_contract["consecutive_turns"] == 5
    assert streak_contract["review_windows"] == 2

    # Trying to bypass review with periodic_review=false + descriptive todo_delta + tweaked vision_patch fails with zero spend.
    win2_offer = win2_guard["replan_action_packet"]["writeback_contract"]["periodic_review"]
    follow = win2_guard["autonomous_replan_obligation"]["replan_context"]["decision_followthrough"]
    subsequent_ref = follow["ordinary_work"]["evidence"][0]["evidence_ref"]
    vision_w2_bypass: dict[str, Any] = {
        "schema_version": "goal_vision_replan_contract_v0",
        "state": "active",
        "vision_patch": {"acceptance_summary": "Complete batch 2 checks."},
        "todo_delta": [f"retain:{TODO_ID}", "Batch 2 descriptive note."],
        "path_delta": {
            "outcome": "continue",
            "prior_assumption": "Inputs are ready.",
            "observed_reality": "Batch 2 verified.",
            "retained": ["Continue bounded work."],
            "evidence_refs": [subsequent_ref],
        },
        "periodic_review": {
            "reference_context_id": win2_offer["reference_context_id"],
            "reference_obligation_id": win2_offer["reference_obligation_id"],
            "review": False,
        },
    }
    vision_path.write_text(json.dumps(vision_w2_bypass))
    rc, refused = cli(
        "refresh-state",
        *win2_binding,
        "--classification",
        "validated_progress",
        "--delivery-batch-scale",
        "implementation",
        "--delivery-outcome",
        "outcome_progress",
        "--delivery-boundary",
        "semantic_closeout",
        "--agent-vision-json",
        str(vision_path),
        "--no-global-sync",
        "--suppress-external-sinks",
        "--settle-turn",
        "--settlement-receipt",
    )
    assert rc == 1 and "5 consecutive work Turns across 2 periodic review windows" in str(refused), refused
    assert _classification_count(runtime, "quota_slot_spent") == 5

    # Continuing TODO_ID WITH review=true and a grounded stride_decision is allowed (no forced task switch).
    stride = win2_guard["replan_action_packet"]["stride_control"]["minimal_example"]
    vision_w2_reviewed: dict[str, Any] = {
        **vision_w2_bypass,
        "periodic_review": {**dict(vision_w2_bypass["periodic_review"]), "review": True},
        "stride_decision": stride,
    }
    vision_path.write_text(json.dumps(vision_w2_reviewed))
    rc, win2_settled = cli(
        "refresh-state",
        *win2_binding,
        "--classification",
        "validated_progress",
        "--delivery-batch-scale",
        "implementation",
        "--delivery-outcome",
        "outcome_progress",
        "--delivery-boundary",
        "semantic_closeout",
        "--agent-vision-json",
        str(vision_path),
        "--no-global-sync",
        "--suppress-external-sinks",
        "--settle-turn",
        "--settlement-receipt",
    )
    assert rc == 0, win2_settled
    assert _classification_count(runtime, "quota_slot_spent") == 6

    # Working on a sibling Todo breaks the consecutive single-Todo streak.
    settle_ordinary("win3-sibling", sibling_id)
    settle_ordinary("win3-t1", TODO_ID)
    win3_binding = ("--goal-id", GOAL_ID, "--agent-id", AGENT_ID, "--todo-id", TODO_ID, "--turn-instance-id", "win3-replan")
    rc, win3_guard = cli("quota", "should-run", "--codex-app", *win3_binding)
    assert rc == 0 and win3_guard["normal_delivery_allowed"], win3_guard
    win3_trigger = win3_guard["autonomous_replan_obligation"]["triggers"][0]
    assert win3_trigger["kind"] == "periodic_review_due"
    assert "single_todo_id" not in win3_trigger
    assert "single_todo_consecutive_turns" not in win3_trigger
    assert "single_todo_review_windows" not in win3_trigger
