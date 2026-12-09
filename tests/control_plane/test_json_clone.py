"""Unit tests for fast JSON-shaped defensive cloning."""
from __future__ import annotations

from copy import deepcopy
from pathlib import Path
from types import MappingProxyType

from loopx.control_plane.runtime.json_clone import clone_json_mapping, clone_json_value
from loopx.control_plane.todos.summary_item import _CanonicalTodoSummary


def test_clone_json_value_isolates_nested_containers_and_preserves_atoms() -> None:
    payload = {
        "name": "goal-a",
        "count": 3,
        "ratio": 0.5,
        "active": True,
        "missing": None,
        "raw": b"abc",
        "items": [{"id": "todo_1", "tags": ["a", "b"]}, ("x", [1, 2])],
    }
    cloned = clone_json_value(payload)
    assert cloned == payload
    assert cloned is not payload
    assert cloned["items"] is not payload["items"]
    assert cloned["items"][0] is not payload["items"][0]
    assert cloned["items"][1][1] is not payload["items"][1][1]
    cloned["items"][0]["tags"].append("mutated")
    cloned["items"][1][1].append(99)
    assert payload["items"][0]["tags"] == ["a", "b"]
    assert payload["items"][1][1] == [1, 2]


def test_clone_json_value_preserves_subclasses_and_canonical_todo_summary() -> None:
    summary = _CanonicalTodoSummary(
        {"items": [{"todo_id": "todo_1", "status": "open"}]},
        read={"todos": [{"todo_id": "todo_1"}]},
        expected={"count": 1},
        field="agent_todos",
        digest="sha256:abc",
        basis=b"{}",
        request_identity="req-1",
        evaluations={"ok": True},
        source_row_fields=("todo_id",),
        handoff_gates_evaluated=True,
        rollout_log_stat={"size": 42},
    )
    wrapper = {"_todo_fields": {"agent_todos": summary}, "path": Path("/tmp/demo")}

    cloned = clone_json_value(wrapper)
    cloned_summary = cloned["_todo_fields"]["agent_todos"]
    assert isinstance(cloned_summary, _CanonicalTodoSummary)
    assert cloned_summary is not summary
    assert cloned_summary == summary
    assert cloned_summary.field == "agent_todos"
    assert cloned_summary.digest == "sha256:abc"
    assert cloned_summary.handoff_gates_evaluated is True
    assert cloned["path"] == Path("/tmp/demo")

    cloned_summary["items"][0]["status"] = "done"
    cloned_summary.read["todos"][0]["todo_id"] = "mutated"
    cloned_summary.rollout_log_stat["size"] = 999
    assert summary["items"][0]["status"] == "open"
    assert summary.read["todos"][0]["todo_id"] == "todo_1"
    assert summary.rollout_log_stat["size"] == 42


def test_clone_json_value_handles_cyclic_containers_via_deepcopy_fallback() -> None:
    cyclic: dict[str, object] = {"a": [1]}
    cyclic["self"] = cyclic
    cloned = clone_json_value(cyclic)
    assert cloned is not cyclic
    assert cloned["self"] is cloned
    assert cloned["a"] == [1] and cloned["a"] is not cyclic["a"]


def test_clone_json_mapping_returns_isolated_plain_dict_from_readonly_mapping() -> None:
    inner = {"enabled": True, "nested": [1, 2]}
    readonly = MappingProxyType({"goal_id": "g1", "control_plane": inner})
    cloned = clone_json_mapping(readonly)
    assert type(cloned) is dict
    assert cloned == {"goal_id": "g1", "control_plane": {"enabled": True, "nested": [1, 2]}}
    cloned["control_plane"]["nested"].append(3)
    assert inner["nested"] == [1, 2]


def test_canonical_todo_summary_deepcopy_preserves_shared_evaluation_alias_via_memo() -> None:
    shared_eval = {
        "schema_version": "todo_succession_evaluation_v0",
        "successor_todo_ids": ["todo_next"],
        "handoff_state": None,
    }
    summary = _CanonicalTodoSummary(
        {"items": [{"todo_id": "todo_1", "succession_evaluation": shared_eval}]},
        read={"todos": [{"todo_id": "todo_1"}]},
        expected={"count": 1},
        field="agent_todos",
        digest="sha256:abc",
        basis=b"{}",
        request_identity="req-1",
        evaluations=[shared_eval],
        source_row_fields=("todo_id",),
        handoff_gates_evaluated=True,
        rollout_log_stat={"size": 42},
    )

    cloned = deepcopy(summary)
    assert isinstance(cloned, _CanonicalTodoSummary)
    assert cloned is not summary
    assert cloned.evaluations[0] is not shared_eval
    assert cloned["items"][0]["succession_evaluation"] is cloned.evaluations[0]

    cloned.evaluations[0]["successor_todo_ids"].append("todo_extra")
    assert shared_eval["successor_todo_ids"] == ["todo_next"]
    assert cloned["items"][0]["succession_evaluation"]["successor_todo_ids"] == ["todo_next", "todo_extra"]


def test_clone_json_value_with_explicit_memo_preserves_shared_aliases() -> None:
    shared_node = {"tags": ["a", "b"]}
    payload = {"first": shared_node, "second": shared_node}
    cloned = clone_json_value(payload, memo={})
    assert cloned["first"] is not shared_node
    assert cloned["first"] is cloned["second"]
    cloned["first"]["tags"].append("c")
    assert shared_node["tags"] == ["a", "b"]
