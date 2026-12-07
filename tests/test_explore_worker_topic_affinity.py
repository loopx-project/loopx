from __future__ import annotations

import pytest

from loopx.capabilities.explore.result_log import (
    build_explore_node_event,
    build_explore_result_projection,
)
from loopx.capabilities.explore.todo_branch_plan import build_explore_todo_branch_plan
from loopx.capabilities.explore.worker_branch_plan import build_explore_worker_branch_plan


ORCHESTRATION = {"allowed": True, "max_children": 2, "explore_harness": {"enabled": True}}
GOAL_ID = "explore-affinity"
TODO = {
    "todo_id": "todo_affinity",
    "status": "open",
    "priority": "P1",
    "task_class": "advancement_task",
}
DESCRIPTIONS = ("Verify cache replay node_cache", "验证缓存重放")


def _selected_todo(text, projection=None, **fields):
    return build_explore_todo_branch_plan(
        goal_id=GOAL_ID,
        todos=[{**TODO, "text": text, **fields}],
        projection=projection,
        orchestration=ORCHESTRATION,
    )["selected_branches"][0]


def _selected_worker(text, projection=None, **fields):
    return build_explore_worker_branch_plan(
        goal_id=GOAL_ID,
        todos=[{**TODO, "text": text, **fields}],
        projection=projection,
        orchestration=ORCHESTRATION,
    )["selected_worker_branches"][0]


@pytest.mark.parametrize(
    ("fields", "expected"),
    [
        ({}, "topic:general"),
        ({"task_repository": "git:github.com/example/loopx"}, "repo:git:github.com/example/loopx"),
        ({"action_kind": "inspect", "task_repository": "git:github.com/example/loopx"}, "action:inspect"),
        ({"task_domain": "runtime", "action_kind": "inspect"}, "domain:runtime"),
        ({"capability_binding_ref": "explore:replay", "task_domain": "runtime"}, "binding:explore:replay"),
        ({"target_key": "Cache:Replay", "capability_binding_ref": "explore:replay"}, "target:Cache:Replay"),
        ({"required_capabilities": ["analysis"], "target_key": "Cache:Replay"}, "capability:analysis"),
        (
            {
                "required_write_scopes": ["loopx/capabilities/explore/**"],
                "required_capabilities": ["analysis"],
            },
            "scope:loopx/capabilities",
        ),
    ],
)
def test_worker_affinity_uses_structured_todo_fields(fields, expected):
    for text in DESCRIPTIONS:
        branch = _selected_worker(text, **fields)
        assert branch["affinity_key"] == expected
        assert branch["objective_slice"] == expected.partition(":")[2]


@pytest.mark.parametrize("select", [_selected_todo, _selected_worker])
def test_only_exact_links_to_active_explore_nodes_increase_score(select):
    projection = build_explore_result_projection(
        [
            build_explore_node_event(
                goal_id=GOAL_ID, node_id="node_cache", title="Cache replay", status="exploring",
                summary="Verify cache replay", tags=["cache"],
            ),
            build_explore_node_event(
                goal_id=GOAL_ID, node_id="node_stuck", title="Stuck replay", status="blocked",
                blocked_reason="Missing replay input",
            ),
            build_explore_node_event(
                goal_id=GOAL_ID, node_id="node_dead", title="Abandoned replay", status="dead_end",
            ),
        ],
        goal_id=GOAL_ID,
    )
    baseline = select(DESCRIPTIONS[1])["score"]
    for text in DESCRIPTIONS:
        assert select(text, projection)["score"] == baseline
        for ref in ("node_Cache", "node_missing", "node_dead"):
            assert select(text, projection, explore_result_node_refs=[ref])["score"] == baseline
        assert select(
            text, projection, explore_result_node_refs=["node_cache", "node_cache"]
        )["score"] == baseline + 2.5
        assert select(
            text, projection, explore_result_node_refs=["node_cache", "node_stuck"]
        )["score"] == baseline + 5
