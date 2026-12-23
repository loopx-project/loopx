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
