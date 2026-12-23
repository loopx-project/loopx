"""A periodic reviewer can see work that an identical next action would hide."""
from __future__ import annotations

import json

import pytest

from loopx.control_plane.work_items.progress_observation import build_replan_action_packet
from loopx.control_plane.work_items.replan_context_codec import project_replan_context
from test_replan_context_evidence import _settled_pair
from test_replan_host_context_projection import _quota_payload
from test_replan_staged_read import _views
from test_turn_journal_observed_capabilities import AGENT_ID, GOAL_ID, TODO_ID, TURN_ID, TURN_KEY, _journal, _write_journal


def _review(tmp_path, *, change=None, count=6):
    registry = tmp_path / "registry.json"
    registry.write_text(json.dumps({"goals": [{"id": GOAL_ID, "objective": "Keep edits in the right document."}]}))
    source = _quota_payload()
    source.update(goal_id=GOAL_ID, agent_identity={"agent_id": AGENT_ID})
    obligation = source["autonomous_replan_obligation"]
    rows = []
    for i in range(count):
        key = "sha256:" + f"{i:064x}"
        turn = f"patch-{i}"
        work, spend = _settled_pair(goal_id=GOAL_ID, agent_id=AGENT_ID, todo_id=TODO_ID, turn_instance_id=turn)
        work.pop("progress_observation")
        work.update(generated_at=f"2026-08-18T01:00:{i:02}Z", delivery_outcome="outcome_progress",
                    health_check="Checks passed.", recommended_action="Wait for review.", turn_journal_key=key)
        journal = json.loads(json.dumps(_journal()).replace(TURN_KEY, key).replace(TURN_ID, turn))
        journal.update(receipt={"turn_key": key, "settlement_effect_id": work["settlement_identity"]["effect_id"]},
                       task_validation={"status": "passed"}, host_result={
                           "turn_key": key, "summary": f"Reviewed change {i}.", "delivery_outcome": "outcome_progress",
                           "work_evidence": ["Checked open changes.", f"Added exception {i} for short edits."],
                           "validation_evidence": [f"Replayed case {i}."],
                       })
        if change:
            change(i, work, journal)
        _write_journal(tmp_path, journal, digest=key[7:])
        rows.extend([work, {**spend, "generated_at": work["generated_at"].replace("Z", ".500Z"), "recommended_action": work["recommended_action"]}])
    index = tmp_path / "goals" / GOAL_ID / "runs/index.jsonl"
    index.parent.mkdir()
    index.write_text("".join(json.dumps(row) + "\n" for row in rows))
    obligation["triggers"] = [{"kind": "periodic_review_due", "agent_id": AGENT_ID,
        "oldest_counted_generated_at": rows[0]["generated_at"], "latest_generated_at": rows[-1]["generated_at"]}]
    args = dict(goal_id=GOAL_ID, agent_id=AGENT_ID, runs=(), source_status={
        "registry": str(registry), "runtime_root": str(tmp_path), "run_history": {"goals": []}})
    context = project_replan_context(**args, obligation=obligation)
    obligation["replan_context"] = context
    source["replan_action_packet"] = build_replan_action_packet(obligation, goal_id=GOAL_ID, agent_id=AGENT_ID)
    source["replan_read_path"] = "/synthetic/decision.json"
    _, review, _ = _views(source)
    return review, args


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
