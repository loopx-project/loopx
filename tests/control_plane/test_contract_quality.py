from __future__ import annotations

from datetime import datetime
from typing import get_type_hints

import pytest

from loopx.control_plane import compact_control_plane_policy
from loopx.control_plane.scheduler.time import parse_scheduler_timestamp
from loopx.control_plane.todos.contract import format_todo_metadata_line
from loopx.control_plane.work_items.lifecycle import ordered_lifecycle_flags
from loopx.extensions.lark.presentation import kanban, sync_receipt


def test_scheduler_timestamp_return_annotation_resolves() -> None:
    hints = get_type_hints(parse_scheduler_timestamp)

    assert hints["return"] == datetime | None


def test_control_plane_policy_ignores_non_mapping_self_repair() -> None:
    assert compact_control_plane_policy({"self_repair": None}) == {}


def test_lifecycle_flags_are_deduplicated_before_priority_sort() -> None:
    assert ordered_lifecycle_flags(
        ["unknown", "waiting", "running", "waiting", "", "unknown"],
        lifecycle_priority=("running", "waiting"),
    ) == ["running", "waiting", "unknown"]


def test_invalid_removed_continuation_policy_reports_allowed_values() -> None:
    with pytest.raises(
        ValueError,
        match=(
            "removed_continuation_policy must be one of: primary_review, review_handoff"
        ),
    ):
        format_todo_metadata_line(
            todo_id="todo_contract_quality",
            removed_continuation_policy="invalid_policy",
        )


def test_lark_kanban_preserves_sync_receipt_compatibility_exports() -> None:
    assert (
        kanban.compact_lark_kanban_sync_receipt
        is sync_receipt.compact_lark_kanban_sync_receipt
    )
    assert (
        kanban.render_lark_kanban_markdown is sync_receipt.render_lark_kanban_markdown
    )


def test_commit_project_session_operation_pins_request_runtime_revision(
    tmp_path, monkeypatch
) -> None:
    from contextlib import nullcontext
    from types import SimpleNamespace
    from loopx.control_plane import effect_runtime
    from loopx.control_plane.goals import source_session_binding

    revisions = []

    def spy_effect_runtime_result(name, payload, **kwargs):
        revisions.append(effect_runtime._REQUEST_RUNTIME_REVISION.get())
        return {
            "kind": "replay",
            "receipt": {
                "goal_ref": {"goal_id": "g1", "goal_instance_id": f"ginst_{'0' * 32}"},
                "changed": False,
            },
            "project_id": "proj-1",
        }

    monkeypatch.setattr(
        source_session_binding,
        "exclusive_cross_runtime_file_lock",
        lambda *_args, **_kwargs: nullcontext(),
    )
    monkeypatch.setattr(
        source_session_binding,
        "source_session_registry_transaction",
        lambda *_args, **_kwargs: nullcontext(
            SimpleNamespace(
                payload_copy=lambda: {
                    "profile_id": "prof",
                    "bindings": [],
                    "receipts": [],
                }
            )
        ),
    )
    monkeypatch.setattr(
        source_session_binding,
        "current_goal_ref",
        lambda *_args, **_kwargs: (
            {"goal_id": "g1", "goal_instance_id": f"ginst_{'0' * 32}"},
            {"project_id": "proj-1"},
        ),
    )
    monkeypatch.setattr(
        source_session_binding, "session_binding_records", lambda *_args, **_kwargs: []
    )
    monkeypatch.setattr(
        source_session_binding, "required_list", lambda *_args, **_kwargs: []
    )
    monkeypatch.setattr(
        source_session_binding, "prior_operation_receipt", lambda *_args, **_kwargs: None
    )
    monkeypatch.setattr(
        source_session_binding, "effect_runtime_result", spy_effect_runtime_result
    )

    assert effect_runtime._REQUEST_RUNTIME_REVISION.get() is None
    req = source_session_binding.SessionBindingRequest(
        registry_path=tmp_path / "registry.json",
        session_id="sess-1",
        goal_id="g1",
        goal_instance_id=f"ginst_{'0' * 32}",
        operation_id="op-1",
    )
    res = source_session_binding._commit_project_session_operation(req, operation="bind")
    assert res["replayed"] is True
    assert len(revisions) == 1 and revisions[0] is not None
    assert effect_runtime._REQUEST_RUNTIME_REVISION.get() is None
