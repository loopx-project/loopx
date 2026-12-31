"""A periodic reviewer can see work that an identical next action would hide."""
from __future__ import annotations

import json

import pytest

from loopx.control_plane.work_items.replan_context_codec import project_replan_context
from replan_comparison_fixture import GOAL_ID, comparison_review as _review


def test_middle_repairs_survive_duplicate_status_without_republishing_history(tmp_path):
    review, args = _review(tmp_path)
    examples = review["work_comparison"]["examples"]
    assert len(examples) == 6
    assert all("agent_report" not in row for row in review["evidence"])
    assert len({x["evidence_ref"] for x in examples}) == 6
    for item, i in zip(examples, [5, 0, 4, 3, 2, 1], strict=True):
        report = item["agent_report"]
        assert report["work_evidence"][1] == f"Added exception {i} for short edits."
        assert report["validation_evidence"] == [f"Replayed case {i}."]
        read = project_replan_context(**args, evidence_ref=item["evidence_ref"])["evidence"]
        assert read["agent_report"] == {**report, "summary": f"Reviewed change {i}."}
        assert "turn_journal_key" not in read and "_source_facts" not in read


def test_bounds_keep_whole_items_and_the_exact_reader(tmp_path):
    def change(i, work, journal):
        journal["host_result"]["work_evidence"] = ["修" * 200, "复" * 200 + "未验收"]
        journal["host_result"].pop("validation_evidence")
    review, args = _review(tmp_path, change=change, count=25)
    examples = review["work_comparison"]["examples"]
    assert len(examples) == 6
    assert examples[0]["agent_report"] == {"work_evidence": ["修" * 200], "work_evidence_omitted": 1}
    full = project_replan_context(**args, evidence_ref=examples[0]["evidence_ref"])["evidence"]["agent_report"]
    assert full["work_evidence"][1].endswith("未验收")
    # An older sample must not displace a repair in the current six Turns.
    assert project_replan_context(**args, evidence_ref=examples[1]["evidence_ref"])[
        "evidence"]["agent_report"]["summary"] == "Reviewed change 19."
    assert "validation_evidence" not in full


def test_unavailable_and_mismatched_journals_cannot_lend_another_result(tmp_path):
    def change(i, work, journal):
        if i == 0:
            work.pop("turn_journal_key")
        elif i == 1:
            work["turn_journal_key"] = "sha256:" + "0" * 64
        elif i == 2:
            journal["status"] = "in_progress"
        elif i == 3:
            journal["task_validation"]["status"] = "failed"
        elif i == 4:
            journal["receipt"]["settlement_effect_id"] = "wrong"
        elif i == 5:
            journal["host_result"]["work_evidence"] = [123]
    review, args = _review(tmp_path, change=change)
    examples = review["work_comparison"]["examples"]
    assert len(examples) == 6
    for item in examples:
        assert set(item) == {"todo_id", "evidence_ref"}
        assert "agent_report" not in project_replan_context(**args, evidence_ref=item["evidence_ref"])["evidence"]


def test_recreated_goal_cannot_read_a_prior_lifetime_report(tmp_path):
    review, args = _review(tmp_path)
    registry = tmp_path / "registry.json"
    registry.write_text(json.dumps({"goals": [{"id": GOAL_ID, "goal_instance_id": "ginst_" + "b" * 32}]}))
    item = review["work_comparison"]["examples"][0]
    assert "agent_report" in item
    with pytest.raises(ValueError, match="evidence reference is unavailable"):
        project_replan_context(**args, evidence_ref=item["evidence_ref"])


def test_review_keeps_all_work_but_defers_extra_validation_to_exact_read(tmp_path):
    def change(i, work, journal):
        journal["host_result"]["validation_evidence"] = ["One observation.", "Additional detail."]
    review, args = _review(tmp_path, change=change)
    item = review["work_comparison"]["examples"][0]
    report = item["agent_report"]
    assert len(report["work_evidence"]) == 2
    assert report["validation_evidence"] == ["One observation."]
    assert report["validation_evidence_omitted"] == 1
    full = project_replan_context(**args, evidence_ref=item["evidence_ref"])["evidence"]["agent_report"]
    assert full["validation_evidence"] == ["One observation.", "Additional detail."]


def test_historical_surface_diversity_does_not_starve_recent_journaled_work_reports(tmp_path):
    def change(i, work, journal):
        if i < 28:
            work.pop("turn_journal_key", None)
            work["todo_id"] = f"todo_hist_{i:02d}"
            work["settlement_identity"]["todo_id"] = work["todo_id"]
            work["settlement_identity"]["effect_id"] = (
                f"{GOAL_ID}:{work['agent_id']}:{work['todo_id']}:patch-{i}"
            )
            work["health_check"] = f"Historical surface check {i}."
            work["progress_observation"] = {
                "schema_version": "typed_progress_observation_v0",
                "result_class": "advanced",
                "surface_id": f"surface_{i:02d}",
                "work_item_id": work["todo_id"],
                "fingerprint": f"{i:016x}",
            }

    review, args = _review(tmp_path, change=change, count=30)
    examples = review["work_comparison"]["examples"]
    assert len(review["evidence"]) == 24
    recent_items = [item for item in examples if "agent_report" in item]
    assert [item["agent_report"]["work_evidence"][1] for item in recent_items] == [
        "Added exception 29 for short edits.",
        "Added exception 28 for short edits.",
    ]
    for item in recent_items:
        read = project_replan_context(**args, evidence_ref=item["evidence_ref"])["evidence"]
        assert read["agent_report"]["work_evidence"] == item["agent_report"]["work_evidence"]


def test_pre_window_leads_only_fill_remaining_slots_without_displacing_in_window_repairs(tmp_path):
    def change(i, work, journal):
        if i == 1:
            work["todo_id"] = "todo_pre_other"
            work["settlement_identity"]["todo_id"] = "todo_pre_other"
            work["settlement_identity"]["effect_id"] = (
                f"{GOAL_ID}:{work['agent_id']}:todo_pre_other:patch-{i}"
            )
            work.pop("turn_journal_key", None)
        elif i == 3:
            work["classification"] = "quota_monitor_poll"
            work.pop("turn_journal_key", None)

    review, args = _review(tmp_path, change=change, count=8)
    # Re-project with the last 6 runs (i=2..7) as the active periodic window so i=0 (same Todo)
    # and i=1 (other Todo) are pre-window while i=2,4,5,6,7 are 5 in-window journaled repairs.
    from loopx.control_plane.work_items.replan_context_codec import project_replan_context as _project
    obligation = {
        "schema_version": "autonomous_replan_obligation_v0",
        "obligation_id": "replan-" + "b" * 16,
        "triggers": [{
            "kind": "periodic_review_due",
            "agent_id": args["agent_id"],
            "oldest_counted_generated_at": "2026-08-18T01:00:02Z",
            "latest_generated_at": "2026-08-18T01:00:07.500Z",
        }],
    }
    ctx = _project(**args, obligation=obligation)
    examples = ctx["work_comparison"]["examples"]
    assert len(examples) == 6
    shown_refs = {row["evidence_ref"] for row in ctx["evidence"]}
    for item in examples:
        assert item["evidence_ref"] in shown_refs
    journaled_notes = {
        item["agent_report"]["work_evidence"][1]
        for item in examples
        if "agent_report" in item
    }
    expected_in_window = {
        f"Added exception {idx} for short edits."
        for idx in (2, 4, 5, 6, 7)
    }
    assert expected_in_window.issubset(journaled_notes), journaled_notes


def test_work_lane_committed_journals_join_periodic_comparison_and_exact_read(tmp_path):
    from test_turn_journal_observed_capabilities import AGENT_ID, TRANSACTION_PHASES, _write_journal
    from tests.control_plane.test_turn_work_lane_lineage import _work_lane_decision
    from loopx.control_plane.quota.effect_program import build_turn_scoped_cli_settlement_plan
    from loopx.control_plane.quota.turn_envelope import compose_turn_decision, work_lane_obligation_id_for_decision
    from loopx.control_plane.turn_driver.driver import build_loopx_turn_plan

    registry = tmp_path / "registry.json"
    registry.write_text(json.dumps({"goals": [{"id": GOAL_ID, "objective": "Keep edits in the right document."}]}))
    rows = []
    lane_ids = []
    for i, lane_hex in enumerate(("a", "b", "c")):
        turn = f"triage-{i}"
        decision = _work_lane_decision(
            effective_action="operator_inbox_material_review_due",
            turn_instance_id=turn,
            material_review_page_ref="sha256:" + lane_hex * 64,
            with_settlement_plan=False,
        )
        decision["goal_id"] = GOAL_ID
        decision["goal_source"]["goal_id"] = GOAL_ID
        decision["agent_identity"]["agent_id"] = AGENT_ID
        lane_id = work_lane_obligation_id_for_decision(decision)
        assert lane_id is not None
        lane_ids.append(lane_id)
        decision["interaction_contract"]["cli_channel"]["settlement_plan"] = (
            build_turn_scoped_cli_settlement_plan(
                goal_id=GOAL_ID,
                agent_id=AGENT_ID,
                work_lane_obligation_id=lane_id,
                turn_instance_id=turn,
                scoped_cli_args="",
                lifecycle_actor_args="",
            ).as_dict()
        )
        plan = build_loopx_turn_plan(
            compose_turn_decision(decision),
            host="codex-cli",
            execution_mode="isolated-headless",
            turn_instance_id=turn,
        )
        key = plan["transaction"]["turn_key"]
        identity = dict(plan["transaction"]["settlement_plan"]["identity"])
        work = {
            "goal_id": GOAL_ID,
            "agent_id": AGENT_ID,
            "generated_at": f"2026-08-18T02:00:0{i}Z",
            "classification": "triage_settled",
            "delivery_outcome": "outcome_progress",
            "health_check": "Triage settled.",
            "recommended_action": "Continue queue.",
            "turn_instance_id": turn,
            "work_lane_obligation_id": lane_id,
            "turn_journal_key": key,
            "settlement_identity": identity,
        }
        journal = {
            "schema_version": "loopx_turn_journal_v0",
            "turn_key": key,
            "goal_id": GOAL_ID,
            "status": "committed",
            "completed_phases": list(TRANSACTION_PHASES),
            "plan": plan,
            "receipt": {"turn_key": key, "settlement_effect_id": identity["effect_id"]},
            "task_validation": {"status": "passed" if i != 2 else "failed"},
            "host_result": {
                "turn_key": key,
                "summary": f"Triaged lane {i}.",
                "delivery_outcome": "outcome_progress",
                "work_evidence": [f"Inspected recurring mismatch {i}."],
                "validation_evidence": [f"Checked trace {i}."],
            },
        }
        _write_journal(tmp_path, journal, digest=key[7:])
        rows.append(work)
    index = tmp_path / "goals" / GOAL_ID / "runs" / "index.jsonl"
    index.parent.mkdir(parents=True)
    index.write_text("".join(json.dumps(row) + "\n" for row in rows))
    obligation = {
        "schema_version": "autonomous_replan_obligation_v0",
        "obligation_id": "replan-" + "c" * 16,
        "triggers": [{
            "kind": "periodic_review_due",
            "agent_id": AGENT_ID,
            "oldest_counted_generated_at": "2026-08-18T02:00:00Z",
            "latest_generated_at": "2026-08-18T02:00:05Z",
        }],
    }
    args = dict(
        goal_id=GOAL_ID,
        agent_id=AGENT_ID,
        runs=(),
        source_status={"registry": str(registry), "runtime_root": str(tmp_path), "run_history": {"goals": []}},
    )
    ctx = project_replan_context(**args, obligation=obligation)
    examples = ctx["work_comparison"]["examples"]
    assert [item["work_lane_obligation_id"] for item in examples] == [lane_ids[2], lane_ids[1], lane_ids[0]]
    # Failed task_validation (lane c) must not attach agent_report; passed lanes (b, a) must.
    assert "agent_report" not in examples[0]
    assert examples[1]["agent_report"]["work_evidence"] == ["Inspected recurring mismatch 1."]
    assert examples[2]["agent_report"]["work_evidence"] == ["Inspected recurring mismatch 0."]
    full = project_replan_context(**args, evidence_ref=examples[1]["evidence_ref"])["evidence"]
    assert full["work_lane_obligation_id"] == lane_ids[1]
    assert full["agent_report"] == {
        "work_evidence": ["Inspected recurring mismatch 1."],
        "validation_evidence": ["Checked trace 1."],
        "summary": "Triaged lane 1.",
    }
    assert "turn_journal_key" not in full and "_source_facts" not in full
    # Recreated Goal lifetime must fail closed on exact work_lane read.
    registry.write_text(json.dumps({"goals": [{"id": GOAL_ID, "goal_instance_id": "ginst_" + "d" * 32}]}))
    with pytest.raises(ValueError, match="evidence reference is unavailable"):
        project_replan_context(**args, evidence_ref=examples[1]["evidence_ref"])


def test_state_refresh_records_turn_journal_key_for_work_lane_work_record(tmp_path):
    from loopx.control_plane.coordination.runtime_shadow import build_todo_runtime_shadow_projection
    from loopx.control_plane.todos.active_state_todo_parser import parse_todo_source
    from loopx.control_plane.todos.todo_summary import canonical_todo_read_record, structured_todo_item
    from loopx.rollout_event_log import append_rollout_event, build_rollout_event, rollout_event_log_path
    from loopx.state_refresh import refresh_state_run
    from tests.control_plane.canonical_authority_fixture import initialize_canonical_authority

    project = tmp_path / "project"
    runtime = tmp_path / "runtime"
    project.mkdir()
    state = project / "ACTIVE_GOAL_STATE.md"
    agent_id = "codex-lane-agent"
    state.write_text(
        "# Active Goal\n\n## Agent Todo\n\n"
        "- [ ] Keep queue current\n"
        f"  <!-- loopx:todo todo_id=todo_q1 status=open task_class=advancement_task claimed_by={agent_id} -->\n\n"
        "## User Todo\n"
    )
    lane_id = "work_lane-" + "e" * 16
    turn_id = "turn-lane-refresh-1"
    turn_key = "sha256:" + "5" * 64
    effect_id = f"{GOAL_ID}:{agent_id}:work_lane:{lane_id}:{turn_id}"
    registry = project / "registry.json"
    registry.write_text(json.dumps({
        "schema_version": 1,
        "common_runtime_root": str(runtime),
        "goals": [{
            "id": GOAL_ID,
            "display_name": "Lane comparison goal",
            "status": "active",
            "domain": "software",
            "repo": str(project),
            "state_file": state.name,
            "registered_agents": [agent_id],
            "adapter": {"kind": "harness_self_improvement", "status": "connected-read-only"},
        }],
    }))
    groups, _, _ = parse_todo_source(state.read_text())
    records = [
        canonical_todo_read_record(structured_todo_item(item, role=role, source_section=item["source_section"]))
        for role, items in groups.items()
        for item in items
    ]
    initialize_canonical_authority(
        runtime,
        GOAL_ID,
        build_todo_runtime_shadow_projection(goal_id=GOAL_ID, todos=records),
        state_path=state,
    )
    append_rollout_event(
        rollout_event_log_path(runtime, GOAL_ID),
        build_rollout_event(
            goal_id=GOAL_ID,
            event_kind="quota_should_run",
            status="admitted",
            agent_id=agent_id,
            run_id=turn_id,
            details={
                "effective_action": "operator_inbox_material_review_due",
                "decision": "run",
                "should_run": True,
                "work_lane_obligation_id": lane_id,
                "settlement_effect_id": effect_id,
                "closeout_required": True,
            },
        ),
    )
    result = refresh_state_run(
        registry_path=registry,
        runtime_root_override=str(runtime),
        goal_id=GOAL_ID,
        project=project,
        state_file=state,
        classification="triage_settled",
        recommended_action="Continue queue.",
        delivery_batch_scale="single_surface",
        delivery_outcome="outcome_progress",
        progress_scope="goal",
        turn_instance_id=turn_id,
        agent_id=agent_id,
        turn_journal_key=turn_key,
        dry_run=False,
        sync_global=False,
    )
    assert result["ok"] is True, result
    run_json = json.loads((runtime / "goals" / GOAL_ID / "runs" / f"{result['json_path'].split('/')[-1]}").read_text())
    assert run_json["work_lane_obligation_id"] == lane_id
    assert run_json["turn_journal_key"] == turn_key
    index_rows = [
        json.loads(line)
        for line in (runtime / "goals" / GOAL_ID / "runs" / "index.jsonl").read_text().splitlines()
        if line.strip()
    ]
    assert index_rows[-1]["work_lane_obligation_id"] == lane_id
    assert index_rows[-1]["turn_journal_key"] == turn_key

    # Negative control: unbound work record (no todo_id and no work_lane_obligation_id) must not persist turn_journal_key.
    unbound = refresh_state_run(
        registry_path=registry,
        runtime_root_override=str(runtime),
        goal_id=GOAL_ID,
        project=project,
        state_file=state,
        classification="unbound_note",
        recommended_action="Check status.",
        agent_id=agent_id,
        turn_journal_key="sha256:" + "6" * 64,
        dry_run=False,
        sync_global=False,
    )
    assert unbound["ok"] is True, unbound
    unbound_json = json.loads((runtime / "goals" / GOAL_ID / "runs" / f"{unbound['json_path'].split('/')[-1]}").read_text())
    assert "turn_journal_key" not in unbound_json
