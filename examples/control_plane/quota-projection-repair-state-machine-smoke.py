#!/usr/bin/env python3
"""Canary the quota state projection repair."""

from __future__ import annotations

import sys
from pathlib import Path
from typing import Any


REPO_ROOT = Path(__file__).resolve().parents[2]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from loopx.control_plane.quota.projection_repair import (  # noqa: E402
    build_state_projection_gap,
    build_state_projection_gap_repair_hint,
)


def state_gap(evidence: list[dict[str, Any]]) -> dict[str, Any]:
    return {
        "schema_version": "state_projection_gap_v0",
        "kind": "state_projection_gap",
        "severity": "warning",
        "requires_todo_expansion": True,
        "target_roles": sorted(
            {
                str(item.get("target_role") or "").strip()
                for item in evidence
                if str(item.get("target_role") or "").strip()
            }
        ),
        "evidence_count": len(evidence),
        "first_evidence": evidence,
    }


def assert_state_gap_revalidation_drops_stale_user_waits() -> None:
    stale_user_only = state_gap(
        [
            {
                "kind": "next_action_waits_without_user_todo",
                "target_role": "user",
                "section": "Next Action",
                "text": "Extract the quota projection-repair helper.",
            }
        ]
    )
    assert build_state_projection_gap({"state_projection_gap": stale_user_only}, {}) is None

    retained_agent = {
        "kind": "next_action_requires_agent_todo",
        "target_role": "agent",
        "section": "Next Action",
        "text": "Extract the quota projection-repair helper.",
    }
    mixed = state_gap([stale_user_only["first_evidence"][0], retained_agent])
    revised = build_state_projection_gap({}, {"state_projection_gap": mixed})
    assert revised is not None, mixed
    assert revised["target_roles"] == ["agent"], revised
    assert revised["evidence_count"] == 1, revised
    assert revised["first_evidence"] == [retained_agent], revised


def assert_state_gap_repair_requires_empty_todo_projection_or_must_attempt() -> None:
    gap = state_gap(
        [
            {
                "kind": "next_action_requires_agent_todo",
                "target_role": "agent",
                "section": "Next Action",
                "text": "Create the missing agent todo.",
            }
        ]
    )
    repair = build_state_projection_gap_repair_hint(
        gap,
        candidate_should_run=True,
        user_todo_summary={"open_count": 0},
        agent_todo_summary={"open_count": 0},
        work_lane_contract=None,
    )
    assert repair is not None, gap
    assert repair["effective_action"] == "state_projection_gap_repair", repair
    assert build_state_projection_gap_repair_hint(
        gap,
        candidate_should_run=True,
        user_todo_summary={"open_count": 1},
        agent_todo_summary={"open_count": 0},
        work_lane_contract=None,
    ) is None
    must_attempt_repair = build_state_projection_gap_repair_hint(
        gap,
        candidate_should_run=False,
        user_todo_summary={"open_count": 0},
        agent_todo_summary={"open_count": 0},
        work_lane_contract={"must_attempt_work": True},
    )
    assert must_attempt_repair is not None, gap


def main() -> int:
    assert_state_gap_revalidation_drops_stale_user_waits()
    assert_state_gap_repair_requires_empty_todo_projection_or_must_attempt()
    print("quota-projection-repair-state-machine-smoke ok")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
