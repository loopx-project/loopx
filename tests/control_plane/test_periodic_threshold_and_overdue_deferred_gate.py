"""File + SQLite tests for unified periodic threshold=6 and overdue deferred Todo gate."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from tests.control_plane.canonical_authority_fixture import managed_module_sqlite_runtime
from loopx.control_plane.goals.goal_vision_policy import (
    DEFAULT_EFFECTIVE_TURN_REPLAN_THRESHOLD,
)
from loopx.control_plane.status.autonomous_replan_projection import (
    AUTONOMOUS_REPLAN_PERIODIC_RUN_THRESHOLD,
    derive_open_replan_obligation_inventory,
)
from loopx.control_plane.todos.quota_selection import decode_wire_backlog_hygiene
from loopx.control_plane.work_items.autonomous_replan_ack import (
    AUTONOMOUS_REPLAN_ACK_MATERIAL_RUN_WINDOW,
    latest_autonomous_replan_ack_for_projection,
)
from loopx.control_plane.work_items.replan_history_codec import project_replan_history
from loopx.control_plane.work_items.semantic_replan_writeback import (
    _unaccounted_overdue_ready_deferred_todo_ids,
)
from tests.control_plane.test_quota_settlement_cli import (
    AGENT_ID,
    GOAL_ID,
    TODO_ID,
    _initialize_fixture_authority,
    _run_cli,
    _write_fixture,
)


@pytest.fixture(scope="module", autouse=True)
def _module_sqlite_runtime(tmp_path_factory: pytest.TempPathFactory):
    with managed_module_sqlite_runtime(
        tmp_path_factory,
        "periodic-threshold-overdue-deferred-runtime",
        inprocess_settlement_cli=True,
    ):
        yield


def _run_record(
    index: int,
    *,
    turn_instance_id: str | None = None,
    goal_ref: dict[str, str] | None = None,
) -> dict[str, Any]:
    record: dict[str, Any] = {
        "goal_id": GOAL_ID,
        "agent_id": AGENT_ID,
        "classification": f"bounded_delivery_{index:02d}",
        "generated_at": f"2026-10-01T00:00:{index:02d}Z",
    }
    if turn_instance_id is not None:
        record["turn_instance_id"] = turn_instance_id
    if goal_ref is not None:
        record["goal_ref"] = goal_ref
    return record


def _settle_open_todo_turn(
    project: Path,
    registry: Path,
    runtime: Path,
    *,
    turn_instance_id: str,
) -> None:
    rc, guard = _run_cli(
        registry,
        runtime,
        "quota",
        "should-run",
        "--codex-app",
        "--goal-id",
        GOAL_ID,
        "--agent-id",
        AGENT_ID,
        "--todo-id",
        TODO_ID,
        "--turn-instance-id",
        turn_instance_id,
    )
    assert rc == 0 and guard["should_run"] is True, guard

    rc, refreshed = _run_cli(
        registry,
        runtime,
        "refresh-state",
        "--goal-id",
        GOAL_ID,
        "--agent-id",
        AGENT_ID,
        "--todo-id",
        TODO_ID,
        "--turn-instance-id",
        turn_instance_id,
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
        cwd=project,
    )
    assert rc == 0 and refreshed["appended"] is True, refreshed

    rc, spent = _run_cli(
        registry,
        runtime,
        "quota",
        "spend-slot",
        "--goal-id",
        GOAL_ID,
        "--agent-id",
        AGENT_ID,
        "--todo-id",
        TODO_ID,
        "--turn-instance-id",
        turn_instance_id,
        "--slots",
        "1",
        "--source",
        "heartbeat",
        "--execute",
    )
    assert rc == 0, spent


def test_default_periodic_threshold_is_unified_at_six() -> None:
    assert DEFAULT_EFFECTIVE_TURN_REPLAN_THRESHOLD == 6
    assert AUTONOMOUS_REPLAN_ACK_MATERIAL_RUN_WINDOW == 6
    assert AUTONOMOUS_REPLAN_PERIODIC_RUN_THRESHOLD == 6

    ack_run = {
        "goal_id": GOAL_ID,
        "agent_id": AGENT_ID,
        "classification": "bounded_replan_progress",
        "generated_at": "2026-10-01T00:00:00Z",
        "autonomous_replan_ack": {
            "schema_version": "autonomous_replan_ack_v0",
            "recorded": True,
            "source": "refresh_state_semantic_delta",
            "semantic_delta": {
                "schema_version": "replan_semantic_delta_v0",
                "accepted": True,
                "outcomes": ["new_surface"],
                "satisfying_outcomes": ["new_surface"],
                "obligation_id": "replan-0123456789abcdef",
            },
        },
    }
    five_newer = [_run_record(index, turn_instance_id=f"t-{index}") for index in range(5, 0, -1)]
    six_newer = [_run_record(index, turn_instance_id=f"t-{index}") for index in range(6, 0, -1)]

    assert (
        latest_autonomous_replan_ack_for_projection(
            [*five_newer, ack_run],
            neutral_classifications={"quota_slot_spent"},
        )
        is not None
    )
    assert (
        latest_autonomous_replan_ack_for_projection(
            [*six_newer, ack_run],
            neutral_classifications={"quota_slot_spent"},
        )
        is None
    )

    assert project_replan_history(five_newer, operation="periodic", agent_id=AGENT_ID) is None
    trigger = project_replan_history(six_newer, operation="periodic", agent_id=AGENT_ID)
    assert trigger is not None
    assert trigger["kind"] == "periodic_review_due"
    assert trigger["threshold"] == 6
    assert trigger["run_count"] == 6


@pytest.mark.parametrize("provider", ["file", "sqlite"])
def test_status_derivation_forwards_effective_turn_cadence_for_completed_todo_and_open_todo_modes(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    provider: str,
) -> None:
    # Mode 1: explicit replan_after_completed_todos preserves completed-Todo mode
    # (effective_turn_cadence=None) and derives periodic_review_due at 6 durable runs.
    completed_root = tmp_path / "completed_mode"
    project_c, runtime_c, registry_c = _write_fixture(completed_root, provider=provider)
    rc, cfg_c = _run_cli(
        registry_c,
        runtime_c,
        "configure-goal",
        "--goal-id",
        GOAL_ID,
        "--execution-replan-after-todos",
        "5",
        "--execute",
    )
    assert rc == 0, cfg_c
    goal_c = json.loads(registry_c.read_text(encoding="utf-8"))["goals"][0]
    runs_path_c = runtime_c / "goals" / GOAL_ID / "runs" / "index.jsonl"
    runs_path_c.parent.mkdir(parents=True, exist_ok=True)

    runs_path_c.write_text(
        "".join(
            json.dumps(_run_record(index, turn_instance_id=f"c-turn-{index}")) + "\n"
            for index in range(1, 6)
        ),
        encoding="utf-8",
    )
    assert (
        derive_open_replan_obligation_inventory(
            runtime_root=runtime_c,
            goal_id=GOAL_ID,
            goal=goal_c,
            registry_path=registry_c,
        )
        == {}
    )

    runs_path_c.write_text(
        "".join(
            json.dumps(_run_record(index, turn_instance_id=f"c-turn-{index}")) + "\n"
            for index in range(1, 7)
        ),
        encoding="utf-8",
    )
    derived_c = derive_open_replan_obligation_inventory(
        runtime_root=runtime_c,
        goal_id=GOAL_ID,
        goal=goal_c,
        registry_path=registry_c,
    )
    for key in ("autonomous_replan_obligation",):
        assert derived_c[key]["triggers"][0]["kind"] == "periodic_review_due"
        assert derived_c[key]["triggers"][0]["threshold"] == 6
    assert (
        derived_c["autonomous_replan_obligations_by_agent"][AGENT_ID]["triggers"][0][
            "threshold"
        ]
        == 6
    )

    # Mode 2: permanent open Todo mode (no replan_after_completed_todos) forwards
    # effective_turn_cadence with default threshold 6 and counts settled work Turns.
    open_root = tmp_path / "open_todo_mode"
    project_o, runtime_o, registry_o = _write_fixture(open_root, provider=provider)
    registry_data = json.loads(registry_o.read_text(encoding="utf-8"))
    registry_data["goals"][0]["quota"]["allowed_slots"] = 10
    registry_data["goals"][0]["execution_profile"] = {}
    registry_o.write_text(json.dumps(registry_data), encoding="utf-8")
    goal_o = json.loads(registry_o.read_text(encoding="utf-8"))["goals"][0]

    for index in range(1, 6):
        _settle_open_todo_turn(
            project_o,
            registry_o,
            runtime_o,
            turn_instance_id=f"open-turn-{index}",
        )

    assert (
        derive_open_replan_obligation_inventory(
            runtime_root=runtime_o,
            goal_id=GOAL_ID,
            goal=goal_o,
            registry_path=registry_o,
        )
        == {}
    )

    _settle_open_todo_turn(
        project_o,
        registry_o,
        runtime_o,
        turn_instance_id="open-turn-6",
    )
    derived_o = derive_open_replan_obligation_inventory(
        runtime_root=runtime_o,
        goal_id=GOAL_ID,
        goal=goal_o,
        registry_path=registry_o,
    )
    agent_ob = derived_o["autonomous_replan_obligations_by_agent"][AGENT_ID]
    goal_ob = derived_o["autonomous_replan_obligation"]
    for obligation in (agent_ob, goal_ob):
        assert obligation["triggers"][0]["kind"] == "periodic_review_due"
        assert obligation["triggers"][0]["threshold"] == 6
        assert obligation["triggers"][0]["run_count"] == 6


@pytest.mark.parametrize("provider", ["file", "sqlite"])
@pytest.mark.parametrize("resolution_mode", ["cite_todo_delta", "resolve_in_storage"])
def test_periodic_replan_rejects_unaccounted_overdue_deferred_todo_and_accepts_after_accounting(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    provider: str,
    resolution_mode: str,
) -> None:
    project, runtime, registry = _write_fixture(tmp_path, provider=provider)
    registry_data = json.loads(registry.read_text(encoding="utf-8"))
    registry_data["goals"][0]["quota"]["allowed_slots"] = 10
    registry_data["goals"][0]["execution_profile"] = {}
    registry.write_text(json.dumps(registry_data), encoding="utf-8")

    # Create a current-agent deferred Todo whose resume_at window is already overdue.
    rc, added = _run_cli(
        registry,
        runtime,
        "todo",
        "add",
        "--goal-id",
        GOAL_ID,
        "--role",
        "agent",
        "--claimed-by",
        AGENT_ID,
        "--task-class",
        "advancement_task",
        "--action-kind",
        "validate",
        "--priority",
        "P2",
        "--text",
        "[P2] Follow up overdue deferred validation slice",
    )
    assert rc == 0, added
    overdue_todo_id = added["todo_id"]

    rc, deferred = _run_cli(
        registry,
        runtime,
        "todo",
        "update",
        "--goal-id",
        GOAL_ID,
        "--todo-id",
        overdue_todo_id,
        "--agent-id",
        AGENT_ID,
        "--status",
        "deferred",
        "--reason",
        "Waiting for scheduled window",
        "--resume-when",
        "resume_at:2020-01-01T00:00:00Z",
    )
    assert rc == 0, deferred

    for index in range(1, 7):
        _settle_open_todo_turn(
            project,
            registry,
            runtime,
            turn_instance_id=f"turn-{index}",
        )

    replan_turn = "periodic-replan-turn"
    rc, guard = _run_cli(
        registry,
        runtime,
        "quota",
        "should-run",
        "--codex-app",
        "--goal-id",
        GOAL_ID,
        "--agent-id",
        AGENT_ID,
        "--turn-instance-id",
        replan_turn,
    )
    assert rc == 0 and guard["should_run"] is True, guard
    obligation = guard["autonomous_replan_obligation"]
    assert obligation["triggers"][0]["kind"] == "periodic_review_due"
    hygiene = guard.get("todo_backlog_hygiene") or {}
    assert any(
        finding.get("finding_code") == "current_agent_overdue_ready_deferred"
        and finding.get("todo_id") == overdue_todo_id
        for finding in hygiene.get("findings", [])
    )

    stride_control = guard["replan_action_packet"]["stride_control"]
    stride_decision = dict(stride_control["minimal_example"])
    stride_decision["action"] = "verify"
    stride_decision["basis"] = "supported_progress"

    # Bind the Turn's settlement receipt via the retained open Todo; the guard
    # attaches the open periodic replan obligation to that Turn receipt.
    rc, bound_guard = _run_cli(
        registry,
        runtime,
        "quota",
        "should-run",
        "--codex-app",
        "--goal-id",
        GOAL_ID,
        "--agent-id",
        AGENT_ID,
        "--todo-id",
        TODO_ID,
        "--turn-instance-id",
        replan_turn,
    )
    assert rc == 0 and bound_guard["should_run"] is True, bound_guard
    assert (
        bound_guard["heartbeat_receipt"]["semantic_replan_obligation_id"]
        == obligation["obligation_id"]
    )
    vision_path = tmp_path / "vision.json"

    base_vision: dict[str, Any] = {
        "schema_version": "goal_vision_replan_contract_v0",
        "agent_id": AGENT_ID,
        "state": "active",
        "vision_patch": {
            "acceptance_summary": "Reviewed periodic progress across active and deferred Todos.",
        },
        "path_delta": {
            "schema_version": "goal_path_delta_v0",
            "outcome": "continue",
            "prior_assumption": "Current route stays bounded.",
            "observed_reality": "Periodic review inspected current backlog.",
            "retained": ["Retain active delivery route."],
            "evidence_refs": ["evidence:periodic-review-6"],
        },
        "stride_decision": stride_decision,
        "todo_delta": [f"retain:{TODO_ID}"],
    }
    vision_path.write_text(json.dumps(base_vision), encoding="utf-8")

    refresh_args = (
        "refresh-state",
        "--goal-id",
        GOAL_ID,
        "--agent-id",
        AGENT_ID,
        "--todo-id",
        TODO_ID,
        "--turn-instance-id",
        replan_turn,
        "--agent-vision-json",
        str(vision_path),
        "--classification",
        "bounded_replan_progress",
        "--delivery-batch-scale",
        "implementation",
        "--delivery-outcome",
        "outcome_progress",
        "--no-global-sync",
        "--suppress-external-sinks",
    )

    rc, rejected = _run_cli(registry, runtime, *refresh_args, cwd=project)
    assert rc == 1, rejected
    assert rejected["appended"] is False, rejected
    assert "replan_transition" in rejected, f"error={rejected.get('error')!r} payload={rejected}"
    assert (
        rejected["replan_transition"]["reason_code"]
        == "overdue_ready_deferred_todos_unaccounted"
    ), rejected
    assert overdue_todo_id in rejected["replan_transition"]["unaccounted_overdue_todo_ids"]
    assert overdue_todo_id in rejected["error"]

    if resolution_mode == "cite_todo_delta":
        accounted_vision = {
            **base_vision,
            "todo_delta": [f"retain:{TODO_ID}", f"retain:{overdue_todo_id}"],
        }
        vision_path.write_text(json.dumps(accounted_vision), encoding="utf-8")
    else:
        rc, reopened = _run_cli(
            registry,
            runtime,
            "todo",
            "update",
            "--goal-id",
            GOAL_ID,
            "--todo-id",
            overdue_todo_id,
            "--agent-id",
            AGENT_ID,
            "--status",
            "open",
            "--clear-resume-when",
        )
        assert rc == 0, reopened
        # Resolving the Todo in canonical storage updates backlog hygiene and
        # therefore rotates the current replan_context id; reread the same-Turn
        # guard basis before retrying refresh-state.
        rc, refreshed_guard = _run_cli(
            registry,
            runtime,
            "quota",
            "should-run",
            "--codex-app",
            "--goal-id",
            GOAL_ID,
            "--agent-id",
            AGENT_ID,
            "--todo-id",
            TODO_ID,
            "--turn-instance-id",
            replan_turn,
        )
        assert rc == 0, refreshed_guard
        updated_vision = {
            **base_vision,
            "stride_decision": {
                **stride_decision,
                "reference_context_id": refreshed_guard["replan_action_packet"][
                    "stride_control"
                ]["reference_context_id"],
            },
        }
        vision_path.write_text(json.dumps(updated_vision), encoding="utf-8")

    rc, accepted = _run_cli(registry, runtime, *refresh_args, cwd=project)
    assert rc == 0, accepted
    assert accepted["appended"] is True
    assert accepted["autonomous_replan_ack"]["semantic_delta"]["accepted"] is True


def test_overdue_deferred_extractors_fail_closed_when_count_exceeds_extracted_ids() -> None:
    truncated_without_field = {
        "counts_by_finding": {"current_agent_overdue_ready_deferred": 1},
        "findings": [],
    }
    with pytest.raises(RuntimeError, match="incomplete todo backlog hygiene"):
        _unaccounted_overdue_ready_deferred_todo_ids(
            truncated_without_field,
            agent_vision={"todo_delta": []},
        )

    partial_id_list = {
        "counts_by_finding": {"current_agent_overdue_ready_deferred": 2},
        "current_agent_overdue_ready_deferred_todo_ids": ["todo_only_one"],
        "findings": [],
    }
    with pytest.raises(RuntimeError, match="incomplete todo backlog hygiene"):
        _unaccounted_overdue_ready_deferred_todo_ids(
            partial_id_list,
            agent_vision={"todo_delta": ["retain:todo_only_one"]},
        )

    with pytest.raises(RuntimeError, match="incomplete prepared quota todo backlog hygiene"):
        decode_wire_backlog_hygiene(
            {"todo_backlog_hygiene": partial_id_list},
            {},
        )


@pytest.mark.parametrize("provider", ["file", "sqlite"])
def test_periodic_replan_enforces_overdue_deferred_gate_with_512_older_other_agent_deferred_todos(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    provider: str,
) -> None:
    peer_agent = "codex-peer-backlog"
    overdue_todo_id = "todo_self_overdue_513"
    project, runtime, registry = _write_fixture(tmp_path, provider=None)

    registry_data = json.loads(registry.read_text(encoding="utf-8"))
    registry_data["goals"][0]["coordination"]["registered_agents"] = [AGENT_ID, peer_agent]
    registry_data["goals"][0]["quota"]["allowed_slots"] = 10
    registry_data["goals"][0]["execution_profile"] = {}
    registry.write_text(json.dumps(registry_data, indent=2, sort_keys=True) + "\n", encoding="utf-8")

    state_path = project / f".codex/goals/{GOAL_ID}/ACTIVE_GOAL_STATE.md"
    extra_lines: list[str] = []
    for index in range(1, 513):
        peer_todo_id = f"todo_peer_overdue_{index:03d}"
        extra_lines.append(
            f"- [ ] [P2] Older peer overdue deferred task {index:03d}.\n"
            f"  <!-- loopx:todo todo_id={peer_todo_id} status=deferred "
            f"claimed_by={peer_agent} task_class=advancement_task action_kind=validate "
            f"resume_when=resume_at:2019-01-01T00:00:00Z -->\n"
        )
    extra_lines.append(
        "- [ ] [P2] Current agent overdue ready deferred task 513.\n"
        f"  <!-- loopx:todo todo_id={overdue_todo_id} status=deferred "
        f"claimed_by={AGENT_ID} task_class=advancement_task action_kind=validate "
        "resume_when=resume_at:2020-01-01T00:00:00Z -->\n"
    )
    state_path.write_text(
        state_path.read_text(encoding="utf-8") + "".join(extra_lines),
        encoding="utf-8",
    )
    _initialize_fixture_authority(project, runtime, provider=provider)

    for index in range(1, 7):
        _settle_open_todo_turn(
            project,
            registry,
            runtime,
            turn_instance_id=f"mixed-512-turn-{index}",
        )

    replan_turn = "mixed-512-periodic-replan-turn"
    rc, guard = _run_cli(
        registry,
        runtime,
        "quota",
        "should-run",
        "--codex-app",
        "--goal-id",
        GOAL_ID,
        "--agent-id",
        AGENT_ID,
        "--turn-instance-id",
        replan_turn,
    )
    assert rc == 0 and guard["should_run"] is True, guard
    obligation = guard["autonomous_replan_obligation"]
    assert obligation["triggers"][0]["kind"] == "periodic_review_due"
    hygiene = guard.get("todo_backlog_hygiene") or {}
    # Display findings stay bounded and saturated by older other-agent overdue items,
    # while the untruncated current-agent overdue IDs field retains todo_self_overdue_513.
    assert hygiene["counts_by_finding"]["orphaned_other_agent_ready_deferred"] == 512
    assert hygiene["counts_by_finding"]["current_agent_overdue_ready_deferred"] == 1
    assert all(
        finding.get("todo_id") != overdue_todo_id
        for finding in hygiene.get("findings", [])
    )
    assert hygiene["current_agent_overdue_ready_deferred_todo_ids"] == [overdue_todo_id]

    stride_control = guard["replan_action_packet"]["stride_control"]
    stride_decision = dict(stride_control["minimal_example"])
    stride_decision["action"] = "verify"
    stride_decision["basis"] = "supported_progress"

    rc, bound_guard = _run_cli(
        registry,
        runtime,
        "quota",
        "should-run",
        "--codex-app",
        "--goal-id",
        GOAL_ID,
        "--agent-id",
        AGENT_ID,
        "--todo-id",
        TODO_ID,
        "--turn-instance-id",
        replan_turn,
    )
    assert rc == 0 and bound_guard["should_run"] is True, bound_guard
    assert (
        bound_guard["heartbeat_receipt"]["semantic_replan_obligation_id"]
        == obligation["obligation_id"]
    )

    vision_path = tmp_path / "vision_mixed_512.json"
    base_vision: dict[str, Any] = {
        "schema_version": "goal_vision_replan_contract_v0",
        "agent_id": AGENT_ID,
        "state": "active",
        "vision_patch": {
            "acceptance_summary": "Reviewed periodic progress across mixed multi-agent backlog.",
        },
        "path_delta": {
            "schema_version": "goal_path_delta_v0",
            "outcome": "continue",
            "prior_assumption": "Current route stays bounded.",
            "observed_reality": "Periodic review inspected mixed 512+1 backlog.",
            "retained": ["Retain active delivery route."],
            "evidence_refs": ["evidence:periodic-review-mixed-512"],
        },
        "stride_decision": stride_decision,
        "todo_delta": [f"retain:{TODO_ID}"],
    }
    vision_path.write_text(json.dumps(base_vision), encoding="utf-8")

    refresh_args = (
        "refresh-state",
        "--goal-id",
        GOAL_ID,
        "--agent-id",
        AGENT_ID,
        "--todo-id",
        TODO_ID,
        "--turn-instance-id",
        replan_turn,
        "--agent-vision-json",
        str(vision_path),
        "--classification",
        "bounded_replan_progress",
        "--delivery-batch-scale",
        "implementation",
        "--delivery-outcome",
        "outcome_progress",
        "--no-global-sync",
        "--suppress-external-sinks",
    )

    rc, rejected = _run_cli(registry, runtime, *refresh_args, cwd=project)
    assert rc == 1, rejected
    assert rejected["appended"] is False, rejected
    assert (
        rejected["replan_transition"]["reason_code"]
        == "overdue_ready_deferred_todos_unaccounted"
    ), rejected
    assert rejected["replan_transition"]["unaccounted_overdue_todo_ids"] == [overdue_todo_id]

    accounted_vision = {
        **base_vision,
        "todo_delta": [f"retain:{TODO_ID}", f"retain:{overdue_todo_id}"],
    }
    vision_path.write_text(json.dumps(accounted_vision), encoding="utf-8")

    rc, accepted = _run_cli(registry, runtime, *refresh_args, cwd=project)
    assert rc == 0, accepted
    assert accepted["appended"] is True
    assert accepted["autonomous_replan_ack"]["semantic_delta"]["accepted"] is True
