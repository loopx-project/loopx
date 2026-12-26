"""Regression coverage ensuring PR-merge waits and self-owned blocked prerequisites trigger Goal replanning instead of idle agent_scope_wait spins."""

from __future__ import annotations

import json
from pathlib import Path
import pytest

from canonical_authority_fixture import initialize_canonical_source_fixture
from tests.control_plane.test_dated_vision_wait_cli import (
    AGENT,
    GOAL,
    TODO,
    cli,
    fixture,
)


@pytest.mark.parametrize("provider", ["file", "sqlite"], ids=["file", "sqlite"])
@pytest.mark.parametrize("advancement_policy", [None, "repeat_until_closed", "as_needed"])
def test_cli_pr_merged_wait_triggers_vision_replan_instead_of_idle_spin(
    tmp_path: Path,
    provider: str,
    advancement_policy: str | None,
) -> None:
    registry, runtime, state = fixture(
        tmp_path,
        resume="pr_merged:loopx-project/loopx#9549",
    )
    _assert_vision_replan(
        registry, runtime, state, provider, advancement_policy, f"pr-wait-replan-{provider}-{advancement_policy}",
    )


@pytest.mark.parametrize("provider", ["file", "sqlite"], ids=["file", "sqlite"])
def test_cli_same_agent_blocked_prerequisite_does_not_park_ongoing_vision_via_successor(
    tmp_path: Path,
    provider: str,
) -> None:
    registry, runtime, state = fixture(tmp_path)
    prefix = state.read_text(encoding="utf-8").split("## Agent Todo")[0]
    state.write_text(
        prefix
        + "## Agent Todo\n\n"
        + "- [ ] [P1] Blocked prerequisite awaiting external check input.\n"
        + f"  <!-- loopx:todo todo_id=todo_blocked_prereq status=blocked claimed_by={AGENT} "
        + "task_class=advancement_task action_kind=validate reason=awaiting_oracle "
        + f"successor_todo_ids={TODO} -->\n"
        + "- [ ] [P1] Deliver downstream L1 slice once prerequisite completes.\n"
        + f"  <!-- loopx:todo todo_id={TODO} status=open claimed_by={AGENT} "
        + "task_class=advancement_task action_kind=implement "
        + "resume_when=todo_done:todo_blocked_prereq -->\n",
        encoding="utf-8",
    )
    guard = _assert_vision_replan(
        registry, runtime, state, provider, "repeat_until_closed", f"self-blocked-prereq-{provider}",
    )
    assert guard.get("agent_scope_frontier", {}).get("blocked_successor_wait_candidates", []) == []


def _assert_vision_replan(
    registry: Path, runtime: Path, state: Path, provider: str, advancement_policy: str | None, turn: str,
) -> dict:
    runs = runtime / f"goals/{GOAL}/runs"
    saved_vision = runs / "vision.json"
    run = json.loads(saved_vision.read_text(encoding="utf-8"))
    patch = run["agent_vision"]["vision_patch"]
    if advancement_policy is None:
        patch.pop("advancement_policy", None)
    else:
        patch["advancement_policy"] = advancement_policy
    saved_vision.write_text(json.dumps(run), encoding="utf-8")
    (runs / "index.jsonl").write_text(
        json.dumps({**run, "json_path": str(saved_vision)}) + "\n",
        encoding="utf-8",
    )
    initialize_canonical_source_fixture(runtime, GOAL, state_path=state, provider=provider)

    rc, guard = cli(
        registry, runtime, "quota", "should-run", "--codex-app", "--goal-id", GOAL,
        "--agent-id", AGENT, "--turn-instance-id", turn,
    )
    assert rc == 0, guard
    assert guard["effective_action"] == "autonomous_replan_required"
    assert guard["should_run"] is True
    assert guard["interaction_contract"]["agent_channel"]["must_attempt"] is True
    frontier = guard["goal_frontier_projection"]
    assert "vision_wait_state" not in frontier
    gap, = frontier["acceptance_gaps"]
    assert gap["replan_trigger_source"] == "explicit_vision_trigger"
    obligation = guard["autonomous_replan_obligation"]
    trigger = obligation["triggers"][0]
    assert trigger["kind"] == "vision_acceptance_gap"
    assert trigger["agent_id"] == AGENT
    assert trigger["vision_todo_ids"] == [TODO]
    assert trigger.get("advancement_policy") == advancement_policy
    assert guard["heartbeat_receipt"]["settlement_identity"]["replan_obligation_id"] == obligation["obligation_id"]
    return guard
