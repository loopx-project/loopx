from __future__ import annotations

from copy import deepcopy

import pytest

from loopx.control_plane.coordination.coordination_state_contract import (
    CoordinationStateContractError,
    TODO_CANONICAL_READ_RECORD_FIELDS,
    TODO_CANONICAL_REQUIRED_READ_FIELDS,
    TODO_ITEM_SCHEMA_VERSION,
    canonical_record_fields,
)
from loopx.control_plane.hook_runtime.request_scope import _clone_json_dict
from loopx.control_plane.quota.monitor_poll_lease_transport import (
    _reload_status_after_monitor_writeback,
    _status_with_monitor_poll,
)
from loopx.control_plane.todos.todo_summary import (
    _compact_todo_item_record,
    canonical_todo_read_record,
)


def _sample_todo() -> dict[str, object]:
    return {
        "schema_version": TODO_ITEM_SCHEMA_VERSION,
        "todo_id": "todo_000000000000000000000001",
        "role": "agent",
        "status": "open",
        "done": False,
        "archive_state": "active",
        "source_section": "agent_todos",
        "index": 0,
        "text": "[P1] Verify fast-path record projection",
        "title": "Verify fast-path record projection",
        "priority": "P1",
        "task_class": "advancement_task",
        "claimed_by": "agent-alpha",
    }


def test_canonical_record_fields_validates_contracts_and_preserves_field_order() -> None:
    item = _sample_todo()
    item["resume_when"] = None
    projected = canonical_record_fields(
        item,
        fields=TODO_CANONICAL_READ_RECORD_FIELDS,
        required_fields=TODO_CANONICAL_REQUIRED_READ_FIELDS,
        label="canonical Todo read record",
        reject_unknown=True,
    )
    assert "resume_when" not in projected
    assert list(projected.keys()) == [
        field for field in TODO_CANONICAL_READ_RECORD_FIELDS
        if field in item and item[field] is not None
    ]

    with pytest.raises(CoordinationStateContractError, match="unversioned fields: unexpected_key"):
        canonical_record_fields(
            {**item, "unexpected_key": 1},
            fields=TODO_CANONICAL_READ_RECORD_FIELDS,
            required_fields=TODO_CANONICAL_REQUIRED_READ_FIELDS,
            label="canonical Todo read record",
            reject_unknown=True,
        )

    missing_required = dict(item)
    del missing_required["text"]
    with pytest.raises(CoordinationStateContractError, match="omits required fields: text"):
        canonical_record_fields(
            missing_required,
            fields=TODO_CANONICAL_READ_RECORD_FIELDS,
            required_fields=TODO_CANONICAL_REQUIRED_READ_FIELDS,
            label="canonical Todo read record",
            reject_unknown=True,
        )

    with pytest.raises(CoordinationStateContractError, match="required fields are absent from fields: ghost"):
        canonical_record_fields(
            {"a": 1},
            fields=("a",),
            required_fields=("a", "ghost"),
            label="custom record",
            reject_unknown=True,
        )


def test_compact_and_canonical_todo_read_record_handle_optional_and_excluded_fields() -> None:
    base = _sample_todo()
    with_eval = {
        **base,
        "succession_evaluation": {"state": "ignored"},
        "content_revision": "rev-1",
        "goal_acceptance_guard": {"allowed": True},
    }
    compact = _compact_todo_item_record(with_eval)
    assert compact["index"] == 0
    assert compact["done"] is False
    assert compact["text"] == base["text"]
    assert compact["content_revision"] == "rev-1"
    assert compact["goal_acceptance_guard"] == {"allowed": True}
    assert "succession_evaluation" not in compact

    read_clean = canonical_todo_read_record(base, reject_unknown=True)
    read_filtered = canonical_todo_read_record(
        {**base, "succession_evaluation": {"state": "ignored"}},
        reject_unknown=True,
    )
    assert read_clean == read_filtered
    assert "succession_evaluation" not in read_filtered


def test_json_clone_consolidation_isolates_request_scope_and_monitor_status() -> None:
    original_reg: dict[str, object] = {
        "goals": [{"id": "g1", "tags": ["a", "b"]}],
        "meta": {"nested": {"count": 1}},
    }
    cloned_reg = _clone_json_dict(original_reg)
    assert cloned_reg == original_reg
    cloned_reg["goals"][0]["tags"].append("c")  # type: ignore[index]
    assert original_reg["goals"][0]["tags"] == ["a", "b"]  # type: ignore[index]

    status: dict[str, object] = {
        "run_history": {
            "goals": [{"id": "g1", "latest_runs": [], "runs": []}],
            "recent_runs": [],
        },
    }
    snapshot = deepcopy(status)
    updated = _status_with_monitor_poll(
        status,
        goal_id="g1",
        index_record={"run_id": "run-1"},
    )
    assert status == snapshot
    assert status["run_history"]["goals"][0]["latest_runs"] == []  # type: ignore[index]
    assert status["run_history"]["goals"][0]["runs"] == []  # type: ignore[index]
    updated_history = updated["run_history"]
    updated_goal = updated_history["goals"][0]  # type: ignore[index]
    assert updated_history["recent_runs"] == [{"run_id": "run-1"}]  # type: ignore[index]
    assert updated_goal["latest_runs"] == [{"run_id": "run-1"}]
    assert updated_goal["runs"] == [{"run_id": "run-1"}]

    reloaded, warning = _reload_status_after_monitor_writeback(status, status_reloader=None)
    assert warning is None
    assert reloaded == status
    reloaded["run_history"]["recent_runs"].append({"run_id": "mutated"})  # type: ignore[index]
    reloaded_goal = reloaded["run_history"]["goals"][0]  # type: ignore[index]
    reloaded_goal["latest_runs"].append({"run_id": "mutated"})
    reloaded_goal["runs"].append({"run_id": "mutated"})
    assert status == snapshot
