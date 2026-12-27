#!/usr/bin/env python3
"""Smoke-test the Review Packet project-agent handoff context read model."""

from __future__ import annotations

import sys
from pathlib import Path


REPO_ROOT = Path(__file__).resolve().parents[2]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from loopx.control_plane.handoff.project_agent_context import assemble_project_agent_context  # noqa: E402


GOAL_ID = "review-packet-handoff-context"
AGENT_ID = "codex-product-capability"


def build_project_asset_item() -> dict:
    return {
        "goal_id": GOAL_ID,
        "summary": "legacy summary should not become source authority",
        "project_asset": {
            "agent_lane_next_action": {
                "text": "[P1] Continue the active project-agent implementation lane.",
                "claimed_by": AGENT_ID,
            },
            "agent_member": {
                "agent_id": AGENT_ID,
                "role": "product-capability",
                "scope_summary": "handoff contracts",
                "worktree_policy": "clean-worktree",
                "current_claims": ["rp-context", "canary"],
                "handoff_agent": "codex-product-capability",
            },
            "agent_todos": {
                "items": [
                    {
                        "index": 0,
                        "text": "[P0] Monitor owner readiness before broad delivery.",
                        "task_class": "continuous_monitor",
                        "claimed_by": "codex-monitor",
                    },
                    {
                        "index": 1,
                        "text": "[P2] Move handoff context into the handoff bounded context.",
                        "task_class": "advancement_task",
                        "claimed_by": AGENT_ID,
                    },
                    {
                        "index": 2,
                        "text": "[P1] Watch readiness while waiting.",
                    },
                ]
            },
            "user_todos": {
                "next": "Approve the public-safe handoff packet if the owner gate changes."
            },
        },
    }


def assert_project_asset_source_contract(item: dict) -> None:
    def read(row):
        return assemble_project_agent_context({
            "attention_queue": {"items": [row]},
            "run_history": {"goals": [{"id": GOAL_ID, "latest_runs": []}]},
        }, goal_id=GOAL_ID)

    packet = read(item)
    payload = packet.handoff
    assert payload["project_asset_source"] == "project_asset"
    assert "attention_queue.project_asset" in packet.asset_source_line
    legacy = read({"goal_id": GOAL_ID})
    assert legacy.handoff["project_asset_source"] == "legacy_raw_fallback"
    assert "legacy/raw fallback" in legacy.asset_source_line
    assert packet.user_todo_text == "Approve the public-safe handoff packet if the owner gate changes."
    todos = payload["agent_todo_items"]
    assert todos[0] == (
        "[P1] Continue the active project-agent implementation lane. "
        f"claimed_by={AGENT_ID}"
    ), todos
    assert "Move handoff context" in todos[1], todos
    assert "claimed_by=codex-product-capability" in todos[1], todos
    assert "Monitor owner readiness" in todos[2], todos
    assert "Monitor owner readiness" not in todos[1], todos


    member = payload["agent_member"]
    assert member and member["agent_id"] == AGENT_ID, member
    summary = payload["agent_member_summary"]
    assert summary is not None, item
    assert "authority=advisory_projection" in summary, summary
    assert "worktree_policy=clean-worktree" in summary, summary
    assert "claims=rp-context,canary" in summary, summary

    context = payload["replan_context"]
    assert context["schema_version"] == "replan_context_v0", context
    assert context["goal_id"] == GOAL_ID, context
    assert context["agent_id"] == AGENT_ID, context
    assert context["evidence"] == [], context


def main() -> None:
    item = build_project_asset_item()
    assert_project_asset_source_contract(item)
if __name__ == "__main__":
    main()
