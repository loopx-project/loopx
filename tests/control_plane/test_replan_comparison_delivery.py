"""Observable inputs to the next decision, independent of the agent's conclusion."""
from __future__ import annotations

import json

import pytest

from loopx.control_plane.work_items.progress_observation import build_replan_action_packet
from loopx.control_plane.work_items.replan_context_codec import project_replan_context
from test_replan_context_evidence import _settled_pair
from test_replan_host_context_projection import AGENT_ID, GOAL_ID, _quota_payload
from test_replan_staged_read import _views


def comparison_review(notes, *, distractors=0, older=0):
    source = _quota_payload()
    obligation = source["autonomous_replan_obligation"]
    rows = []
    for i, note in enumerate(notes):
        work, _ = _settled_pair(goal_id=GOAL_ID, agent_id=AGENT_ID,
            todo_id=f"item-{i % 2}", turn_instance_id=f"patch-{i}")
        work.pop("progress_observation")
        work.pop("recommended_action")
        work.update(generated_at=f"2026-08-18T01:00:0{i}Z", delivery_outcome="outcome_progress",
                    health_check=note)
        rows.append(work)
    trigger = {"kind": "periodic_review_due", "agent_id": AGENT_ID,
               "oldest_counted_generated_at": rows[0]["generated_at"],
               "latest_generated_at": rows[-1]["generated_at"]}
    obligation["triggers"] = [trigger]
    rows.extend(dict(goal_id=GOAL_ID, agent_id=AGENT_ID, generated_at="2026-08-18T01:01:00Z",
                     classification="quota_monitor_poll", health_check=f"poll-{i}") for i in range(distractors))
    rows[:0] = [dict(goal_id=GOAL_ID, agent_id=AGENT_ID, generated_at="2026-08-17T01:01:00Z",
                     classification="bounded_probe", health_check=f"earlier-{i}") for i in range(older)]
    context = project_replan_context(goal_id=GOAL_ID, agent_id=AGENT_ID, obligation=obligation,
                                     runs=rows, history_newest_first=False)
    obligation["replan_context"] = context
    source["replan_action_packet"] = build_replan_action_packet(obligation, goal_id=GOAL_ID, agent_id=AGENT_ID)
    source["replan_read_path"] = "/synthetic/decision.json"
    _, review, _ = _views(source)
    return context, review, rows


@pytest.mark.parametrize("distractors", [0, 13])
def test_staged_comparison_exposes_the_selected_work_only(distractors):
    notes = ["Fixed the blank ticket after reopening.", "Fixed the stale attachment.", "Fixed the wrong queue."]
    context, review, _ = comparison_review(notes, distractors=distractors)
    examples = review["work_comparison"]["examples"]
    assert [item.get("summary") for item in examples] == notes[::-1]
    assert all("summary" not in item for item in review["evidence"])
    assert all("summary" not in item for item in context["work_comparison"]["examples"])
    for item in examples:
        assert next(row["summary"] for row in context["evidence"]
                    if row["evidence_ref"] == item["evidence_ref"]) == item["summary"]


def test_long_or_escaped_summary_keeps_exact_reader_instead_of_a_misleading_prefix():
    short = "修" * 170
    context, review, rows = comparison_review(["\n".join(["x"] * 180), short, short + "未验收"])
    examples = review["work_comparison"]["examples"]
    assert [item.get("summary") for item in examples] == [None, short, None]
    assert "{evidence_ref}" in review["evidence_read_action_template"]
    assert [row["evidence_ref"] for row in examples] == [row["evidence_ref"] for row in context["evidence"]]
    assert len(json.dumps(examples, ensure_ascii=False).encode()) < 1024
    original = project_replan_context(goal_id=GOAL_ID, agent_id=AGENT_ID, runs=rows,
                                      evidence_ref=examples[0]["evidence_ref"])
    assert original["evidence"]["health_check"] == short + "未验收"


def test_poll_pressure_cannot_promote_a_different_record_to_fill_the_comparison():
    _, review, _ = comparison_review(["first", "second", "third"], distractors=30)
    assert "work_comparison" not in review
    assert "summary" not in review["evidence"][0]


def test_more_history_does_not_expand_the_comparison_or_change_its_reader():
    notes = ["Updated the default tray.", "Corrected the label.", "Released the print lock."]
    _, small, _ = comparison_review(notes)
    _, large, _ = comparison_review(notes, older=1000)
    assert (small["evidence_count"], large["evidence_count"]) == (3, 1003)
    assert large["work_comparison"] == small["work_comparison"]
    assert large["evidence_read_action_template"] == small["evidence_read_action_template"]
