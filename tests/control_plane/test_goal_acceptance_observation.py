from __future__ import annotations

import copy
import json
from datetime import datetime, timezone
from pathlib import Path

import pytest

from loopx.control_plane.goals.acceptance_observation import (
    build_goal_acceptance_observation,
)
from loopx.control_plane.runtime.public_safety import validate_public_safe_value
from loopx.status import collect_status


def vision_run(
    agent: str = "agent-a",
    *,
    state: str = "active",
    acceptance: str = "Independent verification report",
) -> dict:
    return {
        "run_id": "run-evidence-1",
        "goal_id": "acceptance-demo",
        "generated_at": "2026-09-01T00:00:00+00:00",
        "classification": "state_refreshed",
        "lifecycle_flags": ["refreshed", "operator_approved"],
        "agent_id": agent,
        "agent_vision": {
            "schema_version": "agent_vision_v0",
            "agent_id": agent,
            "state": state,
            "vision_patch": {
                "acceptance_summary": acceptance,
                "replan_trigger_summary": "Verification evidence is still missing",
            },
        },
    }


def test_completed_tasks_and_historical_approval_do_not_certify_acceptance():
    goal = {"id": "acceptance-demo", "latest_runs": [vision_run()]}
    item = {
        "goal_id": goal["id"],
        "agent_todos": {"done_count": 10, "open_count": 0},
        "user_todos": {
            "items": [
                {
                    "todo_id": "todo_approval",
                    "task_class": "user_gate",
                    "done": False,
                    "status": "open",
                    "text": "Review the verification report",
                    "blocks_agent": "agent-a",
                    "claimed_by": "agent-a",
                    "decision_scope": {
                        "kind": "public_claim",
                        "granularity": "goal",
                        "scope_key": "acceptance-demo",
                    },
                }
            ]
        },
    }
    before = copy.deepcopy((goal, item))
    result = build_goal_acceptance_observation(goal, item)
    assert result["acceptance_assessed"] is False
    assert (
        result["acceptance_gaps"][0]["evidence_required"]
        == "Independent verification report"
    )
    assert result["guards"][0]["blocks_agent"] == "agent-a"
    assert result["guards"][0]["decision_scope"] == "public_claim:goal:acceptance-demo"
    assert result["guards"][0]["owner"] is None  # routing is not human authority
    assert result["historical_progress"][0]["evidence_refs"] == ["run-evidence-1"]
    assert (goal, item) == before


def test_latest_vision_is_per_agent_and_closed_lane_does_not_hide_other_lane():
    goal = {
        "id": "acceptance-demo",
        "latest_runs": [
            vision_run("agent-a", state="closed"),
            vision_run("agent-b"),
            vision_run("agent-a"),
        ],
    }
    result = build_goal_acceptance_observation(goal, {})
    assert [gap["owner"] for gap in result["acceptance_gaps"]] == ["agent-b"]


@pytest.mark.parametrize("mode,expected", [
    ("retained", [("agent-a", "Current acceptance evidence")]),
    ("replaced", [("agent-a", "Current acceptance evidence")]),
    ("retired", []),
    ("absent", []),
    ("misattributed", []),
    ("private", [("agent-a", None)]),
])
def test_acceptance_uses_the_current_semantic_lane(mode, expected):
    stale = vision_run(acceptance="Obsolete acceptance evidence")
    current = vision_run(acceptance="Current acceptance evidence")
    current.update(run_id="current-vision", generated_at="2026-09-02T00:00:00Z")
    foreign = {**vision_run("foreign-agent"), "goal_id": "another-goal"}
    context = {"agent_id": "agent-a", "latest_agent_vision_run": current}
    if mode == "retired":
        context = {"agent_id": "agent-a", "vision_retired_at": "2026-09-02T00:00:00Z"}
    elif mode == "misattributed":
        context["latest_agent_vision_run"] = vision_run("agent-b")
    elif mode == "private":
        current["agent_vision"]["vision_patch"]["acceptance_summary"] = "x" * 500 + " /Users/private/report.json"
    goal = {
        "id": "acceptance-demo",
        "latest_runs": [foreign] + ([] if mode in {"retained", "private"} else [stale]),
        "semantic_history": {"agents": [] if mode == "absent" else [context]},
    }
    before = copy.deepcopy(goal)
    result = build_goal_acceptance_observation(goal, None)
    assert [(gap["owner"], gap["evidence_required"]) for gap in result["acceptance_gaps"]] == expected
    assert result["acceptance_assessed"] is False
    assert result["coverage"] == "partial"
    validate_public_safe_value(result)
    assert goal == before


def test_unattributed_legacy_vision_is_not_assigned_to_a_retained_peer():
    goal = {
        "id": "acceptance-demo", "latest_runs": [vision_run("")],
        "semantic_history": {"agents": [{
            "agent_id": "agent-b", "latest_agent_vision_run": vision_run("agent-b"),
        }]},
    }
    result = build_goal_acceptance_observation(goal, {})
    assert [gap["owner"] for gap in result["acceptance_gaps"]] == [None, "agent-b"]


@pytest.mark.parametrize("provider", ["file", "sqlite"])
@pytest.mark.parametrize("retired", [False, True])
def test_status_keeps_current_acceptance_when_recent_history_changes(tmp_path, provider, retired):
    from tests.control_plane.canonical_authority_fixture import promoted_create_fixture
    from loopx.state_refresh import refresh_state_run

    registry, runtime, state = promoted_create_fixture(
        tmp_path, provider=provider, goal_id="acceptance-demo", registered_agents=["agent-a", "agent-b"],
    )
    configuration = json.loads(registry.read_text(encoding="utf-8"))
    configuration["goals"][0].update(domain="software", adapter={"kind": "read_only_project_map_v0"})
    registry.write_text(json.dumps(configuration), encoding="utf-8")
    produced = refresh_state_run(
        registry_path=registry, runtime_root_override=str(runtime), goal_id="acceptance-demo",
        project=tmp_path / "project", state_file=state, classification="state_refreshed",
        recommended_action="Verify the accepted outcome.", agent_id="agent-a",
        agent_vision_packet={"vision_patch": {
            "vision_summary": "Deliver the independently verified outcome.",
            **vision_run()["agent_vision"]["vision_patch"],
        }}, dry_run=False, sync_global=False,
    )
    assert produced["ok"] is True, produced
    runs = runtime / "goals" / "acceptance-demo" / "runs"
    index = runs / "index.jsonl"
    source_paths = [registry, state, index, Path(produced["json_path"])]
    with index.open("a", encoding="utf-8") as stream:
        for number in range(1 if retired else 30):
            run_path = runs / f"observation-{number}.json"
            record = {
                "goal_id": "acceptance-demo", "agent_id": "agent-a" if retired else "agent-b",
                "generated_at": datetime.now(timezone.utc).isoformat(),
                "classification": "state_refreshed" if retired else "monitor_poll",
                "json_path": str(run_path),
            }
            if retired:
                record["vision_checkpoint"] = {"satisfied": True, "decision": "retired_or_superseded"}
            run_path.write_text(json.dumps(record), encoding="utf-8")
            stream.write(json.dumps(record) + "\n")
            source_paths.append(run_path)
    before = {path: path.read_bytes() for path in source_paths}
    for display_limit in (0, 5):
        payload = collect_status(
            registry_path=registry, runtime_root_override=str(runtime), limit=display_limit,
        )
        assert payload["ok"] is True, payload.get("contract")
        goal = payload["run_history"]["goals"][0]
        assert len(goal["latest_runs"]) <= display_limit
        observation = goal["acceptance_observation"]
        assert [gap["owner"] for gap in observation["acceptance_gaps"]] == ([] if retired else ["agent-a"])
        assert observation["acceptance_assessed"] is False
        validate_public_safe_value(observation)
    assert {path: path.read_bytes() for path in source_paths} == before


def test_missing_history_and_empty_observations_are_never_complete():
    result = build_goal_acceptance_observation(
        {"id": "acceptance-demo", "lifecycle_flags": [{}, "connected"]}, None
    )
    assert result["coverage"] == "unavailable"
    assert result["acceptance_assessed"] is False
    partial = build_goal_acceptance_observation(
        {"id": "acceptance-demo", "latest_runs": [vision_run(state="closed")]},
        {"goal_id": "acceptance-demo"},
    )
    assert partial["coverage"] == "partial"
    assert partial["acceptance_gaps"] == []
    assert partial["acceptance_assessed"] is False


def test_deferred_and_completed_gates_are_not_current_pending_gates():
    gates = [
        {
            "task_class": "user_gate",
            "todo_id": f"todo_{state}",
            "status": state,
            "done": state == "done",
            "blocks_agent": "agent-a",
        }
        for state in ["open", "blocked", "deferred", "done", "superseded"]
    ]
    result = build_goal_acceptance_observation(
        {"id": "acceptance-demo"}, {"user_todos": {"items": gates}}
    )
    assert [gate["todo_id"] for gate in result["guards"]] == [
        "todo_open",
        "todo_blocked",
    ]


def test_redaction_precedes_truncation_and_bounded_output():
    run = vision_run(acceptance="x" * 500 + " /Users/private/evidence.json")
    run["raw_log"] = "private payload"
    run["agent_vision"]["vision_patch"].pop("replan_trigger_summary")
    result = build_goal_acceptance_observation(
        {"id": "acceptance-demo", "latest_runs": [run]},
        {"recommended_action": "=".join(("token", "synthetic" * 4))},
    )
    assert result["acceptance_gaps"][0]["evidence_required"] is None
    assert result["next_action"] is None
    assert "raw_log" not in json.dumps(result)
    validate_public_safe_value(result)
    many = build_goal_acceptance_observation(
        {
            "id": "acceptance-demo",
            "latest_runs": [vision_run(f"agent-{n}") for n in range(15)],
        },
        {},
    )
    assert many["truncated"] and len(many["acceptance_gaps"]) == 12


def collect_fixture(
    root: Path,
    *,
    missing_claim: bool = False,
    display_limit: int = 0,
    delivery_outcome: str | None = None,
) -> dict:
    project, runtime = root / "project", root / "runtime"
    project.mkdir(parents=True)
    state = project / "ACTIVE_GOAL_STATE.md"
    state.write_text(
        "---\nstatus: active\n---\n\n# Acceptance\n\n## Agent Todo\n\n- [x] Implement the change\n  <!-- loopx:todo todo_id=todo_implemented status=done task_class=advancement_task claimed_by=agent-a -->\n\n## User Todo\n\n- [ ] Review verification\n  <!-- loopx:todo todo_id=todo_review status=open task_class=user_gate blocks_agent=agent-a -->\n"
    )
    registry = project / "registry.json"
    registry.write_text(
        json.dumps(
            {
                "schema_version": 1,
                "common_runtime_root": str(runtime),
                "goals": [
                    {
                        "id": "acceptance-demo",
                        "status": "active",
                        "domain": "software",
                        "repo": str(project),
                        "state_file": state.name,
                        "adapter": {
                            "kind": "harness_self_improvement",
                            "status": "connected-read-only",
                        },
                    }
                ],
            }
        )
    )
    from loopx.state_refresh import refresh_state_run
    from tests.control_plane.canonical_authority_fixture import initialize_canonical_source_fixture

    initialize_canonical_source_fixture(runtime, "acceptance-demo", state_path=state, provider="sqlite")
    refresh_state_run(
        registry_path=registry,
        runtime_root_override=str(runtime),
        goal_id="acceptance-demo",
        project=project,
        state_file=state,
        classification="state_refreshed",
        delivery_outcome=delivery_outcome,
        recommended_action=None,
        agent_id="agent-a",
        agent_vision_packet={
            "vision_patch": vision_run()["agent_vision"]["vision_patch"]
        },
        dry_run=False,
        sync_global=False,
    )
    if missing_claim:
        refresh_state_run(
            registry_path=registry, runtime_root_override=str(runtime),
            goal_id="acceptance-demo", project=project, state_file=state,
            classification="bounded_outcome_progress", recommended_action=None,
            agent_id="agent-b", delivery_outcome="outcome_progress",
            delivery_batch_scale="multi_surface",
            agent_vision_packet={
                "state": "active",
                "vision_patch": {"vision_summary": "Verify the final outcome."},
                "path_delta": {
                    "outcome": "continue", "prior_assumption": "The selected path is suitable.",
                    "observed_reality": "The milestone evidence supports continuing.",
                    "retained": ["Continue the selected path."],
                    "evidence_refs": ["result:verified-milestone"],
                },
            },
            dry_run=False, sync_global=False,
        )
    return collect_status(
        registry_path=registry,
        runtime_root_override=str(runtime),
        limit=display_limit,
    )


def test_real_collection_preserves_acceptance_before_display_run_trimming(tmp_path):
    result = collect_fixture(tmp_path)
    goal = result["run_history"]["goals"][0]
    assert goal["latest_runs"] == []
    projection = goal["acceptance_observation"]
    assert projection["schema_version"] == "goal_acceptance_observation_projection_v0"
    # The full lifecycle contract now ships beside this one. They stay distinct
    # projections under distinct keys and schema versions: this observation is
    # bounded historical evidence, never the lifecycle's phase/milestone answer.
    lifecycle = goal["artifact_lifecycle"]
    assert lifecycle["schema_version"] == "goal_artifact_lifecycle_projection_v0"
    assert lifecycle["schema_version"] != projection["schema_version"]
    # Only the lifecycle projection answers phase, milestones and transitions.
    assert {"lifecycle_phase", "milestones", "next_transitions"} <= set(lifecycle)
    assert {"lifecycle_phase", "milestones", "next_transitions"}.isdisjoint(projection)
    assert (
        projection["acceptance_gaps"][0]["evidence_required"]
        == "Independent verification report"
    )
    assert projection["acceptance_gaps"][0]["owner"] == "agent-a"
    assert projection["guards"][0]["blocks_agent"] == "agent-a"
    validate_public_safe_value(projection)
    assert lifecycle["lifecycle_phase"] == "waiting_owner"
    assert {(g["id"], g["kind"]) for g in lifecycle["guards"]} == {
        ("todo_review", "owner_decision"), ("vision_acceptance_gap", "evidence_precondition"),
    }
    validate_public_safe_value(lifecycle)
    from loopx.presentation.renderers.goal_artifact_lifecycle_markdown import append_goal_artifact_lifecycle_markdown
    lines = []
    append_goal_artifact_lifecycle_markdown(lines, goal)
    assert "phase=waiting_owner" in "\n".join(lines)
    assert "vision_acceptance_gap" in "\n".join(lines)


def test_closed_stage_retains_canonical_successor_requirement():
    result = build_goal_acceptance_observation(
        {
            "id": "acceptance-demo",
            "status": "active",
            "latest_runs": [vision_run(state="vision_closed")],
        },
        {},
    )
    gap = result["acceptance_gaps"][0]
    assert gap["kind"] == "vision_successor_required"
    assert "establish a successor vision" in gap["reason"]
    assert gap["reason"] != "Verification evidence is still missing"
    assert "next bounded agent vision" in gap["evidence_required"]


def test_other_goal_run_cannot_supply_acceptance_or_historical_progress():
    result = build_goal_acceptance_observation(
        {"id": "other-goal", "latest_runs": [vision_run()]}, {}
    )
    assert result["acceptance_gaps"] == []
    assert result["historical_progress"] == []


def test_status_markdown_surfaces_gap_and_unknown_owner_without_completion_claim():
    from loopx.presentation.renderers.status_markdown import append_run_history_markdown

    goal = {"id": "acceptance-demo", "latest_runs": [vision_run("")]}
    goal["acceptance_observation"] = build_goal_acceptance_observation(goal, {})
    lines = []
    append_run_history_markdown(lines, {"goals": [goal]})
    rendered = "\n".join(lines)
    assert "acceptance observations (partial; not completion proof)" in rendered
    assert "owner=unknown: Independent verification report" in rendered
    assert "gaps=1" in rendered


def test_markdown_rejects_the_distinct_full_lifecycle_contract():
    from loopx.presentation.renderers.goal_acceptance_observation_markdown import (
        append_goal_acceptance_observation_markdown,
    )

    observation = build_goal_acceptance_observation(
        {"id": "acceptance-demo", "latest_runs": [vision_run()]}, {}
    )
    broad = {**observation, "schema_version": "goal_artifact_lifecycle_projection_v0"}
    for goal in ({"artifact_lifecycle": broad}, {"acceptance_observation": broad}):
        lines = []
        append_goal_acceptance_observation_markdown(lines, goal)
        assert lines == []
    lines = []
    append_goal_acceptance_observation_markdown(
        lines, {"acceptance_observation": observation}
    )
    assert "Independent verification report" in "\n".join(lines)


def test_lifecycle_evidence_survives_real_display_trimming(tmp_path):
    for limit in (0, 5):
        result = collect_fixture(tmp_path / str(limit), display_limit=limit, delivery_outcome="outcome_progress")
        goal = result["run_history"]["goals"][0]
        if limit == 0:
            assert goal["latest_runs"] == []
        milestones = goal["artifact_lifecycle"]["milestones"]
        assert [m["id"] for m in milestones] == ["outcome_progress"]
        assert milestones[0]["reached_evidence_refs"]


def test_lifecycle_cannot_close_over_canonical_mandatory_lane():
    from loopx.control_plane.goals.artifact_lifecycle import build_goal_artifact_lifecycle_projection
    from loopx.control_plane.work_items.work_lane import (
        lark_inbox_reply_due_work_lane_contract, observe_work_lane,
    )
    lane = lark_inbox_reply_due_work_lane_contract(
        {"capabilities": {"lark_event_inbox": {"urgency": {"reply_due": True}}}},
        current_contract=None,
    )
    projection = build_goal_artifact_lifecycle_projection(
        goal_id="demo", goal={"status": "active"},
        agent_todo_summary={"open_count": 0},
        run_history={"latest_runs": [{"delivery_outcome": "primary_goal_outcome", "run_id": "run-evidence"}]},
        work_observation=observe_work_lane(lane),
    )
    assert projection["lifecycle_phase"] == "qualifying"
    assert projection["next_transitions"][0]["target_phase"] == "qualifying"
    assert projection["next_transitions"][0]["precondition"] == lane["obligation"]


def test_lifecycle_public_safety_covers_all_emitted_text():
    from loopx.control_plane.goals.artifact_lifecycle import build_goal_artifact_lifecycle_projection
    unsafe_values = [
        "C:" + chr(92) + "Users" + chr(92) + "fixture" + chr(92) + "evidence.txt",
        "/" + "etc/service/config.json", "/" + "workspace/fixture/result.json",
        "access_key=" + "synthetic" * 4, "token:" + "synthetic" * 4,
        "x" * 500 + " access_key=" + "synthetic" * 4,
        "~/evidence.txt", "path:/srv/evidence.txt",
        "file:///tmp/evidence.txt", "FILE://server/share/evidence.txt",
        "x" * 500 + " ~/evidence.txt",
    ]
    for value in unsafe_values:
        projection = build_goal_artifact_lifecycle_projection(
            goal_id="demo", goal={},
            agent_id=value, acceptance_gaps=[{"kind": "gap"}],
            run_history={"latest_runs": [{"delivery_outcome": "outcome_progress", "recommended_action": value, "evidence_ref": value}]},
        )
        validate_public_safe_value(projection)
        # An unsafe label and locator are both dropped, so the marker falls
        # back to its canonical outcome id and publishes no evidence ref.
        evidence = projection["milestones"][0]
        assert evidence["label"] == "outcome_progress"
        assert evidence["reached_evidence_refs"] == []
        assert projection["guards"][0]["agent_id"] is None
    safe = build_goal_artifact_lifecycle_projection(
        goal_id="demo", goal={}, run_history={"latest_runs": [{
            "delivery_outcome": "outcome_progress", "recommended_action": "Review evidence",
            "evidence_ref": "https://example.org/evidence/42",
        }]},
    )
    assert safe["milestones"][0]["label"] == "Review evidence"
    assert safe["milestones"][0]["reached_evidence_refs"] == ["https://example.org/evidence/42"]
    validate_public_safe_value(safe)


def test_lifecycle_filters_foreign_runs_and_inactive_gates():
    from loopx.control_plane.goals.artifact_lifecycle import build_goal_artifact_lifecycle_projection
    projection = build_goal_artifact_lifecycle_projection(
        goal_id="demo", goal={},
        user_todo_summary={"items": [
            {"todo_id": "gate-" + status, "task_class": "user_gate", "status": status}
            for status in ("open", "deferred", "done", "superseded")
        ]},
        run_history={"latest_runs": [{"goal_id": "other", "delivery_outcome": "outcome_progress"}]},
    )
    assert projection["milestones"] == []
    assert [g["id"] for g in projection["guards"]] == ["gate-open"]


def test_lifecycle_retains_controller_gate_without_a_todo():
    from loopx.control_plane.goals.artifact_lifecycle import attach_goal_artifact_lifecycle_projections
    payload = {
        "run_history": {"goals": [{"id": "demo"}]},
        "attention_queue": {"items": [{
            "goal_id": "demo", "waiting_on": "controller",
            "operator_question": "Approve release", "agent_todos": {"open_count": 0},
        }]},
    }
    history = {"goals": [{"id": "demo", "status": "active", "latest_runs": [
        {"delivery_outcome": "outcome_progress", "run_id": "proof"},
    ]}]}
    attach_goal_artifact_lifecycle_projections(payload, history=history)
    projection = payload["run_history"]["goals"][0]["artifact_lifecycle"]
    assert projection["lifecycle_phase"] == "waiting_owner"
    assert projection["guards"][0]["owner"] == "controller"
    assert projection["next_transitions"][0]["reason_codes"] == ["guard_open"]


def test_lifecycle_uses_evidence_retained_beyond_recent_run_window():
    from loopx.control_plane.goals.artifact_lifecycle import attach_goal_artifact_lifecycle_projections
    from loopx.control_plane.runtime.run_context_retention import goal_semantic_history_from_runs, latest_runs_with_agent_context
    proof = {"goal_id": "demo", "agent_id": "agent-a", "classification": "state_refreshed",
             "delivery_outcome": "outcome_progress", "run_id": "retained-proof"}
    runs = [{"goal_id": "demo", "agent_id": "agent-a", "classification": "monitor_poll"}
            for _ in range(20)] + [proof]
    source = {"id": "demo", "status": "active",
              "latest_runs": latest_runs_with_agent_context(runs, limit=20),
              "semantic_history": goal_semantic_history_from_runs(runs)}
    assert proof not in source["latest_runs"]
    payload = {"run_history": {"goals": [{"id": "demo", "latest_runs": []}]}}
    attach_goal_artifact_lifecycle_projections(payload, history={"goals": [source]})
    projection = payload["run_history"]["goals"][0]["artifact_lifecycle"]
    assert [m["id"] for m in projection["milestones"]] == ["outcome_progress"]
    assert projection["milestones"][0]["reached_evidence_refs"] == ["retained-proof"]
    assert projection["lifecycle_phase"] != "closing"  # missing Todo source is not zero work


def test_shared_public_safety_preserves_public_uris_and_relative_paths():
    from loopx.control_plane.runtime.public_safety import public_safe_compact_text
    for value in ("https://example.org/data/report", "docs/evidence.md", "owner authorization", "access key rotation guide"):
        validate_public_safe_value(value)
        assert public_safe_compact_text(value) == value


def test_lifecycle_gap_only_evidence_never_reads_as_closing():
    from loopx.control_plane.goals.artifact_lifecycle import build_goal_artifact_lifecycle_projection
    projection = build_goal_artifact_lifecycle_projection(
        goal_id="demo", goal={"status": "active"},
        user_todo_summary={"gate_open_items": []},
        agent_todo_summary={"open_count": 0},
        run_history={"latest_runs": [{"delivery_outcome": "outcome_gap"}]},
    )
    # `outcome_gap` is material history, not a progress outcome: it stays a
    # visible unreached marker and never satisfies the closeout reading.
    assert [(m["id"], m["reached"]) for m in projection["milestones"]] == [("outcome_gap", False)]
    assert projection["lifecycle_phase"] == "qualifying"
    assert projection["next_transitions"][0]["reason_codes"] == ["milestone_unreached"]


def test_lifecycle_closeout_names_unobserved_acceptance_sources():
    from loopx.control_plane.goals.artifact_lifecycle import build_goal_artifact_lifecycle_projection
    projection = build_goal_artifact_lifecycle_projection(
        goal_id="demo", goal={"status": "active"},
        user_todo_summary={"gate_open_items": []},
        agent_todo_summary={"open_count": 0},
        run_history={"latest_runs": [{"delivery_outcome": "outcome_progress"}]},
    )
    # Closing is the todo-completion reading. Without an acceptance verdict the
    # step stays inside closing and names what was not observed, rather than
    # recommending the terminal outcome with a caveat attached.
    assert projection["lifecycle_phase"] == "closing"
    transition = projection["next_transitions"][0]
    assert transition["target_phase"] == "closing"
    assert transition["reason_codes"] == ["no_open_agent_work", "acceptance_unverified"]
    assert transition["precondition"].endswith("this readout could not observe agent_vision")


def test_lifecycle_fully_observed_goal_still_needs_an_acceptance_verdict():
    """An empty `missing_sources` is not an acceptance verdict.

    With an attention item and agent vision both present the observation has
    nothing left to name, but it still reports `acceptance_assessed=False` and
    a `partial` coverage. Reading "nothing missing" as "acceptance verified"
    would recommend the terminal outcome with no acceptance behind it and no
    disclosure attached.
    """

    from loopx.control_plane.goals.acceptance_observation import (
        build_goal_acceptance_observation,
    )
    from loopx.control_plane.goals.artifact_lifecycle import (
        build_goal_artifact_lifecycle_projection,
    )

    runs = [{
        "delivery_outcome": "outcome_progress",
        "agent_id": "agent-a",
        "agent_vision": {"agent_id": "agent-a", "acceptance_met": True},
    }]
    attention = {
        "goal_id": "demo",
        "user_todos": {"gate_open_items": []},
        "agent_todos": {"open_count": 0},
    }
    observation = build_goal_acceptance_observation(
        {"id": "demo", "status": "active", "latest_runs": runs}, attention
    )
    assert observation["missing_sources"] == []
    assert observation["acceptance_assessed"] is False
    assert observation["coverage"] != "complete"

    projection = build_goal_artifact_lifecycle_projection(
        goal_id="demo", goal={"id": "demo", "status": "active"},
        user_todo_summary={"gate_open_items": []},
        agent_todo_summary={"open_count": 0},
        run_history={"latest_runs": runs},
        attention_item=attention,
    )
    transition = projection["next_transitions"][0]
    assert transition["target_phase"] == "closing"
    assert transition["reason_codes"] == ["no_open_agent_work", "acceptance_unverified"]
    assert "could not observe" not in transition["precondition"]


def test_tree_guidance_observations_preserve_budget_dispositions_and_noise_abba():
    from loopx.control_plane.goals.acceptance_observation import (
        build_goal_acceptance_observation,
    )

    def _observe(turn_guidance: dict[str, object]) -> dict[str, object]:
        return build_goal_acceptance_observation(
            {"id": "quant-demo", "status": "active", "latest_runs": []},
            {
                "goal_id": "quant-demo",
                "goal_acceptance_contract": {
                    "acceptance_tree": {
                        "schema_version": "loopx_goal_acceptance_tree_v0",
                        "turn_guidance": turn_guidance,
                    }
                },
            },
        )

    # 1. Ample budget (probe_then_decide -> probe_counterfactual_mechanism_before_switching):
    # recommends reversible diagnostic probe before full switch, with zero legacy "<1.5%" wording.
    ample_obs = _observe(
        {
            "schema_version": "acceptance_tree_turn_guidance_v0",
            "kind": "stalled_l4_branching",
            "recommended_action": "probe_counterfactual_mechanism_before_switching",
            "failing_gates": [],
            "stalled_metrics": [
                {
                    "id": "metric.score",
                    "metric": "score",
                    "unit": "pts",
                    "best_value": 265.0,
                    "best_candidate_ref": "cand-burn-2",
                    "consecutive_stall_count": 2,
                    "plateau_reason": "token_roi_collapsed",
                    "dead_end_exclusions": ["cand-dead-regress", "cand-burn-1"],
                    "budget_feasibility": {
                        "status": "feasible",
                        "remaining_work_window_minutes": 40,
                        "switch_mechanism_disposition": "probe_then_decide",
                        "bounded_probe_status": "feasible",
                        "bounded_probe_disposition": "probe_then_decide",
                        "reversible_probe_feasible": True,
                        "recommended_action": "probe_counterfactual_mechanism_before_switching",
                    },
                }
            ],
            "pending_owner_gate": None,
        }
    )
    ample_gap = ample_obs["acceptance_gaps"][0]
    assert ample_gap["kind"] == "acceptance_tree_l4_stall"
    assert ample_gap["reason_code"] == "l4_bounded_probe_recommended"
    assert "Token-ROI" in ample_gap["reason"]
    assert "1.5%" not in ample_gap["reason"]
    assert "reversible diagnostic probe from verified checkpoint cand-burn-2" in ample_gap["resolution_hint"]
    assert "cand-dead-regress, cand-burn-1" in ample_gap["resolution_hint"]
    assert "budget feasibility: feasible" in ample_gap["resolution_hint"]

    # 2. Tight infeasible budget (6m wall, 5m eval -> 1m work window, deadline_infeasible, probe=False):
    # preserves L4 plateau evidence AND stops unconfirmable mechanism branching (even if a legacy
    # caller serialized recommended_action="branch_counterfactual_architecture_from_best_checkpoint").
    for rec_action in (
        "retain_verified_checkpoint_budget_exhausted",
        "branch_counterfactual_architecture_from_best_checkpoint",
    ):
        tight_obs = _observe(
            {
                "schema_version": "acceptance_tree_turn_guidance_v0",
                "kind": "stalled_l4_branching",
                "recommended_action": rec_action,
                "failing_gates": [],
                "stalled_metrics": [
                    {
                        "id": "metric.score",
                        "metric": "score",
                        "unit": "pts",
                        "best_value": 265.0,
                        "best_candidate_ref": "cand-burn-2",
                        "consecutive_stall_count": 2,
                        "plateau_reason": "step_decay_or_non_advancing",
                        "dead_end_exclusions": ["cand-dead-regress", "cand-burn-1"],
                        "budget_feasibility": {
                            "status": "deadline_infeasible",
                            "remaining_work_window_minutes": 1,
                            "switch_mechanism_disposition": "reject_infeasible",
                            "bounded_probe_status": "deadline_infeasible",
                            "bounded_probe_disposition": "reject_infeasible",
                            "reversible_probe_feasible": False,
                            "recommended_action": "retain_verified_checkpoint_budget_exhausted",
                        },
                    }
                ],
                "pending_owner_gate": None,
            }
        )
        tight_gap = tight_obs["acceptance_gaps"][0]
        assert tight_gap["kind"] == "acceptance_tree_l4_stall"
        assert tight_gap["reason_code"] == "l4_branching_budget_infeasible"
        assert "Retain verified checkpoint cand-burn-2" in tight_gap["resolution_hint"]
        assert "deadline_infeasible" in tight_gap["resolution_hint"]
        assert "remaining work window: 1m" in tight_gap["resolution_hint"]
        assert "Branch a counterfactual" not in tight_gap["resolution_hint"]

    # 3. Unknown budget bounds: recommends standard counterfactual architecture branching without budget noise.
    unknown_obs = _observe(
        {
            "schema_version": "acceptance_tree_turn_guidance_v0",
            "kind": "stalled_l4_branching",
            "recommended_action": "branch_counterfactual_architecture_from_best_checkpoint",
            "failing_gates": [],
            "stalled_metrics": [
                {
                    "id": "metric.tps",
                    "metric": "throughput",
                    "unit": "ops/s",
                    "best_value": 1200.0,
                    "best_candidate_ref": "cand-best",
                    "consecutive_stall_count": 2,
                    "dead_end_exclusions": ["cand-flat-1"],
                    "budget_feasibility": {
                        "status": "unknown_budget_bounds",
                        "remaining_work_window_minutes": None,
                        "switch_mechanism_disposition": None,
                        "bounded_probe_status": "unknown_budget_bounds",
                        "bounded_probe_disposition": None,
                        "reversible_probe_feasible": None,
                        "recommended_action": "branch_counterfactual_architecture_from_best_checkpoint",
                    },
                }
            ],
            "pending_owner_gate": None,
        }
    )
    unknown_gap = unknown_obs["acceptance_gaps"][0]
    assert unknown_gap["reason_code"] == "l4_counterfactual_branching_recommended"
    assert "Branch a counterfactual architecture family from verified checkpoint cand-best" in unknown_gap["resolution_hint"]
    assert "unknown_budget_bounds" not in unknown_gap["resolution_hint"]

    # 4. Noise-limited micro-gain: recommends paired_abba repeat verification without L4 stall.
    noise_obs = _observe(
        {
            "schema_version": "acceptance_tree_turn_guidance_v0",
            "kind": "noise_limited_micro_gains",
            "recommended_action": "verify_micro_gain_with_paired_abba",
            "failing_gates": [],
            "stalled_metrics": [],
            "noise_limited_metrics": [
                {
                    "id": "metric.tps",
                    "metric": "throughput",
                    "unit": "ops/s",
                    "incumbent_value": 120.0,
                    "incumbent_candidate_ref": "cand-n1",
                    "probe_candidate_ref": "cand-n2",
                    "runner_strategy": "paired_abba",
                }
            ],
            "pending_owner_gate": None,
        }
    )
    noise_gap = noise_obs["acceptance_gaps"][0]
    assert noise_gap["kind"] == "acceptance_tree_noise_limited_gain"
    assert noise_gap["reason_code"] == "paired_abba_repeat_verification_recommended"
    assert "cand-n2" in noise_gap["reason"]
    assert "paired_abba" in noise_gap["resolution_hint"]

    # 5. Multi-metric L4-ROUTE-SCOPE permutation control ([A, B] vs [B, A]):
    # Metric A (sample-1) has token_infeasible + bounded_probe reject_infeasible, while Metric B (sample-2)
    # has a feasible probe. Regardless of stalled_metrics ordering, observation MUST bind sample-2 (never sample-1)!
    metric_a = {
        "id": "metric.a",
        "metric": "heavy_eval_score",
        "unit": "pts",
        "primary": True,
        "best_value": 200.0,
        "best_candidate_ref": "sample-1",
        "consecutive_stall_count": 2,
        "dead_end_exclusions": ["a-flat-1", "a-flat-2"],
        "budget_feasibility": {
            "status": "token_infeasible",
            "remaining_work_window_minutes": 40,
            "switch_mechanism_disposition": "reject_infeasible",
            "bounded_probe_status": "token_infeasible",
            "bounded_probe_disposition": "reject_infeasible",
            "reversible_probe_feasible": False,
            "recommended_action": "retain_verified_checkpoint_budget_exhausted",
        },
    }
    metric_b = {
        "id": "metric.b",
        "metric": "light_eval_score",
        "unit": "pts",
        "primary": False,
        "best_value": 200.0,
        "best_candidate_ref": "sample-2",
        "consecutive_stall_count": 2,
        "dead_end_exclusions": ["b-flat-1", "b-flat-2"],
        "budget_feasibility": {
            "status": "feasible",
            "remaining_work_window_minutes": 40,
            "switch_mechanism_disposition": "probe_then_decide",
            "bounded_probe_status": "feasible",
            "bounded_probe_disposition": "probe_then_decide",
            "reversible_probe_feasible": True,
            "recommended_action": "probe_counterfactual_mechanism_before_switching",
        },
    }
    for rows in ([metric_a, metric_b], [metric_b, metric_a]):
        mixed_obs = _observe(
            {
                "schema_version": "acceptance_tree_turn_guidance_v0",
                "kind": "stalled_l4_branching",
                "recommended_action": "probe_counterfactual_mechanism_before_switching",
                "failing_gates": [],
                "stalled_metrics": rows,
                "pending_owner_gate": None,
            }
        )
        mixed_gap = mixed_obs["acceptance_gaps"][0]
        assert mixed_gap["reason_code"] == "l4_bounded_probe_recommended"
        assert "sample-2" in mixed_gap["resolution_hint"]
        assert "b-flat-1, b-flat-2" in mixed_gap["resolution_hint"]
        assert "sample-1" not in mixed_gap["resolution_hint"]

    # The selected checkpoint remains authoritative even when a different
    # metric has a more ambitious action. Never combine their exclusions.
    guidance = {"kind": "stalled_l4_branching", "stalled_metrics": [metric_b, metric_a],
                "selected_metric_id": "metric.a", "recommended_action": "retain_verified_checkpoint_budget_exhausted"}
    selected = _observe(guidance)["acceptance_gaps"][0]
    assert selected["reason_code"] == "l4_branching_budget_infeasible"
    assert "sample-1" in selected["resolution_hint"] and "sample-2" not in selected["resolution_hint"]
    legacy = {key: value for key, value in guidance.items() if key != "selected_metric_id"}
    for packet in (
        {**guidance, "selected_metric_id": "absent"},
        {**guidance, "selected_metric_id": None},
        {**guidance, "recommended_action": "probe_counterfactual_mechanism_before_switching"},
        {**guidance, "stalled_metrics": [metric_a, metric_a]},
        {**legacy, "stalled_metrics": [metric_a, dict(metric_a, id="other")]},
    ):
        gap = _observe(packet)["acceptance_gaps"][0]
        assert gap["kind"] == "acceptance_tree_l4_stall"
        assert "inspect" in gap["resolution_hint"] and "sample-" not in gap["resolution_hint"]


def test_stalled_work_window_midpoint_rounding_matches_python_general_format():
    """Exact IEEE-754 midpoints match Python `{value:g}` banker's rounding and preserve lifecycle semantics."""
    from loopx.control_plane.goals.artifact_lifecycle import build_goal_artifact_lifecycle_projection

    expected_cases = [
        (10.03125, "10.0312m"),
        (100.0625, "100.062m"),
        (100.1875, "100.188m"),
        (1.5, "1.5m"),
        (999999.5, "1e+06m"),
        (0.00009999995, "0.0001m"),
    ]
    for window_minutes, expected_suffix in expected_cases:
        assert f"{window_minutes:g}m" == expected_suffix
        guidance = {
            "kind": "stalled_l4_branching",
            "selected_metric_id": "metric.a",
            "recommended_action": "retain_verified_checkpoint_budget_exhausted",
            "stalled_metrics": [
                {
                    "id": "metric.a",
                    "primary": True,
                    "best_candidate_ref": "ckpt-verified-1",
                    "plateau_reason": "step_decay_or_non_advancing",
                    "dead_end_exclusions": ["dead-end-1"],
                    "budget_feasibility": {
                        "status": "deadline_infeasible",
                        "remaining_work_window_minutes": window_minutes,
                        "recommended_action": "retain_verified_checkpoint_budget_exhausted",
                    },
                }
            ],
        }
        goal = {"id": "demo", "status": "active", "latest_runs": []}
        item = {
            "goal_id": "demo",
            "goal_acceptance_contract": {"acceptance_tree": {"turn_guidance": guidance}},
        }
        obs = build_goal_acceptance_observation(goal, item)
        gap = obs["acceptance_gaps"][0]
        assert gap["kind"] == "acceptance_tree_l4_stall"
        assert gap["reason_code"] == "l4_branching_budget_infeasible"
        assert f"remaining work window: {expected_suffix}" in gap["resolution_hint"]
        assert "ckpt-verified-1" in gap["resolution_hint"]

        lifecycle = build_goal_artifact_lifecycle_projection(
            goal_id="demo",
            goal=goal,
            user_todo_summary={"gate_open_items": []},
            agent_todo_summary={"open_count": 0},
            run_history={"latest_runs": [{"run_id": "run-1", "delivery_outcome": "outcome_progress"}]},
            attention_item=item,
        )
        assert obs["read_only"] is True
        assert obs["acceptance_assessed"] is False
        assert lifecycle["lifecycle_phase"] == "qualifying"
        assert lifecycle["goal_id"] == "demo"


def test_attach_goal_projections_use_o1_batch_rpc_across_many_goals(monkeypatch):
    from loopx.control_plane.goals import acceptance_observation, artifact_lifecycle

    obs_calls: list[tuple[str, str, int]] = []
    lc_calls: list[tuple[str, str, int]] = []
    real_obs_rpc = acceptance_observation.effect_runtime_projection_result
    real_lc_rpc = artifact_lifecycle.effect_runtime_projection_result

    def spy_obs_rpc(method: str, params: dict) -> object:
        obs_calls.append(
            (method, str(params.get("operation")), len(params.get("goals", [])))
        )
        return real_obs_rpc(method, params)

    def spy_lc_rpc(method: str, params: dict) -> object:
        lc_calls.append(
            (method, str(params.get("operation")), len(params.get("goals", [])))
        )
        return real_lc_rpc(method, params)

    monkeypatch.setattr(
        acceptance_observation, "effect_runtime_projection_result", spy_obs_rpc
    )
    monkeypatch.setattr(
        artifact_lifecycle, "effect_runtime_projection_result", spy_lc_rpc
    )

    for goal_count in (1, 12):
        obs_calls.clear()
        lc_calls.clear()
        goals = [
            {
                "id": f"goal-{index}",
                "status": "active",
                "latest_runs": [
                    {
                        **vision_run(f"agent-{index}"),
                        "goal_id": f"goal-{index}",
                        "delivery_outcome": "outcome_progress",
                    }
                ],
            }
            for index in range(goal_count)
        ]
        payload = {
            "run_history": {"goals": [{"id": g["id"], "latest_runs": []} for g in goals]},
            "attention_queue": {
                "items": [
                    {
                        "goal_id": g["id"],
                        "agent_todos": {"open_count": 0},
                        "user_todos": {"gate_open_items": []},
                    }
                    for g in goals
                ]
            },
        }
        history = {"goals": goals}

        acceptance_observation.attach_goal_acceptance_observations(
            payload, history=history
        )
        assert obs_calls == [
            ("goal.acceptance_observation.project", "project_batch", goal_count)
        ]
        assert lc_calls == []

        obs_calls.clear()
        artifact_lifecycle.attach_goal_artifact_lifecycle_projections(
            payload, history=history
        )
        # Artifact lifecycle composes acceptance observation in-process inside TS.
        assert obs_calls == []
        assert lc_calls == [
            ("goal.artifact_lifecycle.project", "project_batch", goal_count)
        ]
        for index, projected in enumerate(payload["run_history"]["goals"]):
            assert projected["acceptance_observation"]["goal_id"] == f"goal-{index}"
            assert projected["artifact_lifecycle"]["goal_id"] == f"goal-{index}"
            assert projected["artifact_lifecycle"]["lifecycle_phase"] == "qualifying"


def test_lifecycle_projection_delivery_outcome_enum_and_string_parity():
    from loopx.control_plane.goals.artifact_lifecycle import (
        attach_goal_artifact_lifecycle_projections,
        build_goal_artifact_lifecycle_projection,
    )
    from loopx.control_plane.work_items.delivery_outcome import DeliveryOutcome

    expected_phase = {
        DeliveryOutcome.SURFACE_ONLY: "starting",
        DeliveryOutcome.OUTCOME_GAP: "qualifying",
        DeliveryOutcome.OUTCOME_PROGRESS: "closing",
        DeliveryOutcome.PRIMARY_GOAL_OUTCOME: "closing",
    }

    for member in DeliveryOutcome:
        single_enum = build_goal_artifact_lifecycle_projection(
            goal_id="demo",
            goal={"status": "active"},
            user_todo_summary={"gate_open_items": []},
            agent_todo_summary={"open_count": 0},
            run_history={"latest_runs": [{"run_id": "run-1", "delivery_outcome": member}]},
        )
        single_str = build_goal_artifact_lifecycle_projection(
            goal_id="demo",
            goal={"status": "active"},
            user_todo_summary={"gate_open_items": []},
            agent_todo_summary={"open_count": 0},
            run_history={"latest_runs": [{"run_id": "run-1", "delivery_outcome": member.value}]},
        )
        assert single_enum == single_str
        assert single_enum["lifecycle_phase"] == expected_phase[member]

    # Batch parity across every DeliveryOutcome member vs its string value.
    enum_payload = {
        "run_history": {"goals": [{"id": f"g-{m.value}", "latest_runs": []} for m in DeliveryOutcome]},
        "attention_queue": {
            "items": [
                {"goal_id": f"g-{m.value}", "agent_todos": {"open_count": 0}, "user_todos": {"gate_open_items": []}}
                for m in DeliveryOutcome
            ]
        },
    }
    str_payload = copy.deepcopy(enum_payload)
    enum_history = {
        "goals": [
            {"id": f"g-{m.value}", "status": "active", "latest_runs": [{"run_id": "run-1", "delivery_outcome": m}]}
            for m in DeliveryOutcome
        ]
    }
    str_history = {
        "goals": [
            {"id": f"g-{m.value}", "status": "active", "latest_runs": [{"run_id": "run-1", "delivery_outcome": m.value}]}
            for m in DeliveryOutcome
        ]
    }
    attach_goal_artifact_lifecycle_projections(enum_payload, history=enum_history)
    attach_goal_artifact_lifecycle_projections(str_payload, history=str_history)
    assert enum_payload == str_payload
    for member, projected in zip(DeliveryOutcome, enum_payload["run_history"]["goals"], strict=True):
        assert projected["artifact_lifecycle"]["lifecycle_phase"] == expected_phase[member]


def test_whole_tree_python_whitespace_and_stalled_selection_parity():
    from loopx.control_plane.goals.artifact_lifecycle import (
        attach_goal_artifact_lifecycle_projections,
        build_goal_artifact_lifecycle_projection,
    )

    # 1. BOM (U+FEFF) prefix must NOT strip as whitespace in Python str.strip();
    #    NEL (U+0085) and ASCII separators (U+001C..U+001F) MUST strip.
    bom_outcome = build_goal_artifact_lifecycle_projection(
        goal_id="g-bom-outcome",
        goal={"status": "active"},
        user_todo_summary={"gate_open_items": []},
        agent_todo_summary={"open_count": 1},
        run_history={"latest_runs": [{"run_id": "r1", "delivery_outcome": "\ufeffprimary_goal_outcome"}]},
    )
    assert bom_outcome["milestones"] == []
    assert bom_outcome["lifecycle_phase"] == "qualifying"

    for ws in ("\u0085", "\u001c", "\u001d", "\u001e", "\u001f"):
        ws_outcome = build_goal_artifact_lifecycle_projection(
            goal_id="g-ws-outcome",
            goal={"status": "active"},
            user_todo_summary={"gate_open_items": []},
            agent_todo_summary={"open_count": 1},
            run_history={"latest_runs": [{"run_id": "r1", "delivery_outcome": f"{ws}primary_goal_outcome{ws}"}]},
        )
        assert len(ws_outcome["milestones"]) == 1
        assert ws_outcome["milestones"][0]["id"] == "primary_goal_outcome"
        assert ws_outcome["milestones"][0]["reached"] is True
        assert ws_outcome["milestones"][0]["reached_evidence_refs"] == ["r1"]

    # 2. Terminal goal status: U+FEFF-prefixed "closed" stays qualifying; U+0085/U+001F close.
    bom_closed = build_goal_artifact_lifecycle_projection(
        goal_id="g-bom-closed",
        goal={"status": "\ufeffclosed"},
        user_todo_summary={"gate_open_items": []},
        agent_todo_summary={"open_count": 1},
        run_history={"latest_runs": []},
    )
    assert bom_closed["lifecycle_phase"] == "qualifying"

    for ws in ("\u0085", "\u001f"):
        ws_closed = build_goal_artifact_lifecycle_projection(
            goal_id="g-ws-closed",
            goal={"status": f"{ws}closed{ws}"},
            user_todo_summary={"gate_open_items": []},
            agent_todo_summary={"open_count": 1},
            run_history={"latest_runs": []},
        )
        assert ws_closed["lifecycle_phase"] == "closed"

    # 3. Single vs batch facade parity across all whitespace edge cases.
    cases = [
        ("g-bom-outcome", "active", [{"run_id": "r1", "delivery_outcome": "\ufeffprimary_goal_outcome"}]),
        ("g-nel-outcome", "active", [{"run_id": "r1", "delivery_outcome": "\u0085primary_goal_outcome"}]),
        ("g-bom-closed", "\ufeffclosed", []),
        ("g-nel-closed", "\u0085closed", []),
    ]
    payload = {
        "run_history": {"goals": [{"id": gid, "latest_runs": []} for gid, _, _ in cases]},
        "attention_queue": {
            "items": [
                {"goal_id": gid, "agent_todos": {"open_count": 1}, "user_todos": {"gate_open_items": []}}
                for gid, _, _ in cases
            ]
        },
    }
    history = {
        "goals": [{"id": gid, "status": st, "latest_runs": runs} for gid, st, runs in cases]
    }
    attach_goal_artifact_lifecycle_projections(payload, history=history)
    for (gid, st, runs), projected in zip(cases, payload["run_history"]["goals"], strict=True):
        expected = build_goal_artifact_lifecycle_projection(
            goal_id=gid,
            goal={"status": st},
            user_todo_summary={"gate_open_items": []},
            agent_todo_summary={"open_count": 1},
            run_history={"latest_runs": runs},
        )
        assert projected["artifact_lifecycle"] == expected

    # 4. Acceptance observation stalled_l4_branching: U+FEFF vs U+0085 vs padded selected_metric_id
    #    plus exact :g round-half-to-even midpoint formatting through the Python facade.
    def _stalled_obs(selected_id: str, row_id: str, window_minutes: float = 10.03125) -> dict:
        return build_goal_acceptance_observation(
            {"id": "g-stalled", "latest_runs": []},
            {
                "goal_id": "g-stalled",
                "goal_acceptance_contract": {
                    "acceptance_tree": {
                        "turn_guidance": {
                            "kind": "stalled_l4_branching",
                            "selected_metric_id": selected_id,
                            "recommended_action": "retain_verified_checkpoint_budget_exhausted",
                            "stalled_metrics": [
                                {
                                    "id": row_id,
                                    "best_candidate_ref": "cand-1",
                                    "budget_feasibility": {
                                        "status": "deadline_infeasible",
                                        "recommended_action": "retain_verified_checkpoint_budget_exhausted",
                                        "remaining_work_window_minutes": window_minutes,
                                    },
                                }
                            ],
                        }
                    }
                },
            },
        )

    bom_stalled = _stalled_obs("\ufeff", "\ufeff", 10.03125)
    assert bom_stalled["acceptance_gaps"][0]["reason_code"] == "l4_branching_budget_infeasible"
    assert "10.0312m" in bom_stalled["acceptance_gaps"][0]["resolution_hint"]

    midpoint_100 = _stalled_obs("m1", "m1", 100.0625)
    assert "100.062m" in midpoint_100["acceptance_gaps"][0]["resolution_hint"]

    nel_stalled = _stalled_obs("\u0085", "\u0085")
    assert nel_stalled["acceptance_gaps"][0]["reason_code"] == "stalled_metric_selection_unavailable"

    padded_stalled = _stalled_obs(" m1 ", "m1")
    assert padded_stalled["acceptance_gaps"][0]["reason_code"] == "stalled_metric_selection_unavailable"
