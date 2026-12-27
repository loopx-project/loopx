"""Shared disposable history for staged review and the discovery workload."""
from __future__ import annotations

import json
from pathlib import Path
import sys

from loopx.control_plane.work_items.progress_observation import build_replan_action_packet
from loopx.control_plane.work_items.replan_context_codec import project_replan_context
from test_replan_context_evidence import _settled_pair
from test_replan_host_context_projection import _quota_payload
from test_replan_staged_read import _views
from test_turn_journal_observed_capabilities import AGENT_ID, GOAL_ID, TODO_ID, TURN_ID, TURN_KEY, _journal, _write_journal


def comparison_review(tmp_path, *, change=None, count=6):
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


def replay(root: Path, notes: list[str], missing: int | None):
    def change(i, work, journal):
        journal["host_result"]["work_evidence"] = [notes[i]]
        if i == missing:
            work["turn_journal_key"] = "sha256:" + "f" * 64

    review, args = comparison_review(root, change=change, count=len(notes))
    comparison = review.get("work_comparison", {})
    reads, positions = {}, {}
    for item in comparison.get("examples", []):
        ref = item["evidence_ref"]
        record = project_replan_context(**args, evidence_ref=ref)["evidence"]
        assert record["agent_id"] == AGENT_ID and record["todo_id"] == TODO_ID
        positions[ref] = int(record["generated_at"][17:19])
        reads[ref] = record.get("agent_report")
    return {"examples": comparison.get("examples", []), "reads": reads, "positions": positions}


if __name__ == "__main__":
    print(json.dumps(replay(Path(sys.argv[1]), **json.load(sys.stdin))))
