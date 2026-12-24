from __future__ import annotations

import json
from pathlib import Path

import pytest

from loopx.control_plane.todos import provider_projection


SOURCE = """# Goal

Human-owned introduction.

## User Todo / Owner Review Reading Queue

## Agent Todo

## Completed Work Archive

## Next Action

Keep working.
"""


def _registry(tmp_path: Path) -> tuple[Path, Path, Path]:
    runtime_root = tmp_path / "runtime"
    project = tmp_path / "project"
    state_file = project / ".codex/goals/goal-a/ACTIVE_GOAL_STATE.md"
    state_file.parent.mkdir(parents=True)
    state_file.write_text(SOURCE, encoding="utf-8")
    registry = tmp_path / "registry.json"
    registry.write_text(json.dumps({
        "schema_version": 1,
        "common_runtime_root": str(runtime_root),
        "goals": [{
            "id": "goal-a", "status": "active", "repo": str(project),
            "state_file": ".codex/goals/goal-a/ACTIVE_GOAL_STATE.md",
        }],
    }), encoding="utf-8")
    return registry, runtime_root, state_file


def _authority_read(**kwargs) -> dict[str, object]:
    result = {
        "status": "loaded",
        "source_authority": "file_v0",
        "provider_revision": "file:7:abc",
        "todos": [
            {
                "schema_version": "todo_domain_record_v0",
                "todo_id": "todo_activective",
                "role": "agent",
                "status": "open",
                "done": False,
                "text": "Render native provider work.",
                "archive_state": "active",
                "task_class": "advancement_task",
            },
            {
                "schema_version": "todo_domain_record_v0",
                "todo_id": "todo_activerchive",
                "role": "user",
                "status": "done",
                "done": True,
                "text": "Preserve archived source ownership.",
                "archive_state": "archive",
                "task_class": "user_action",
            },
        ],
    }

    if "projection_readback" in kwargs:
        witness = kwargs["projection_readback"]
        result["projection_readback"] = {
            "provider_revision": witness["provider_revision"],
            "observed_provider_revision": result["provider_revision"],
            "status": "delivered" if witness["changed"] else "current",
        "next_action": "finish",
        }
    if kwargs.get("omit_confirmed_todos"):
        assert "projection_readback" in kwargs
        result["todos"] = []
    return result


def test_project_current_canonical_todos_is_durable_and_idempotent(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    registry, runtime_root, state_file = _registry(tmp_path)
    monkeypatch.setattr(
        provider_projection,
        "read_canonical_todos_if_promoted",
        _authority_read,
    )

    delivered = provider_projection.project_current_canonical_todos(
        registry_path=registry,
        runtime_root=runtime_root,
        goal_id="goal-a",
    )
    rendered = state_file.read_text(encoding="utf-8")

    assert delivered["status"] == "delivered"
    assert delivered["source"] == "committed_authority_journal"
    assert "Render native provider work." in rendered
    assert "Preserve archived source ownership." in rendered
    assert "role=user" in rendered
    assert "Human-owned introduction." in rendered
    assert "Keep working." in rendered

    replay = provider_projection.project_current_canonical_todos(
        registry_path=registry,
        runtime_root=runtime_root,
        goal_id="goal-a",
    )
    assert replay["status"] == "current"
    assert replay["changed"] is False
    assert state_file.read_text(encoding="utf-8") == rendered


def test_settlement_preserves_commit_and_replays_after_projection_failure(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    registry, runtime_root, state_file = _registry(tmp_path)
    monkeypatch.setattr(
        provider_projection,
        "read_canonical_todos_if_promoted",
        _authority_read,
    )
    real_write = provider_projection.atomic_write_state_text
    monkeypatch.setattr(
        provider_projection,
        "atomic_write_state_text",
        lambda *_args, **_kwargs: (_ for _ in ()).throw(OSError("crash")),
    )

    committed = provider_projection.settle_canonical_todo_projection(
        {"status": "applied", "changed": True},
        registry_path=registry,
        runtime_root=runtime_root,
        goal_id="goal-a",
    )

    assert committed["status"] == "applied"
    assert committed["changed"] is True
    assert committed["projection_delivery"] == "pending"
    outbox = dict(committed["projection_outbox"])
    recommendation = outbox.pop("recommended_action")
    assert "todo list" in recommendation
    assert "todo project-markdown" in recommendation
    assert outbox.pop("retry_business_mutation") is False
    assert outbox == {
        "schema_version": "loopx_todo_projection_delivery_v0",
        "status": "pending",
        "source": "committed_authority_journal",
        "reason_code": "todo_projection_write_unavailable",
        "error_class": "OSError",
        "retryable": True,
    }
    assert state_file.read_text(encoding="utf-8") == SOURCE

    monkeypatch.setattr(provider_projection, "atomic_write_state_text", real_write)
    replay = provider_projection.settle_canonical_todo_projection(
        {"status": "replayed", "changed": False},
        registry_path=registry,
        runtime_root=runtime_root,
        goal_id="goal-a",
    )
    assert replay["projection_delivery"] == "delivered"
    assert "Render native provider work." in state_file.read_text(encoding="utf-8")


def test_explicit_projection_fences_requested_revision(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    registry, runtime_root, state_file = _registry(tmp_path)
    monkeypatch.setattr(
        provider_projection,
        "read_canonical_todos_if_promoted",
        _authority_read,
    )

    with pytest.raises(ValueError, match="does not match"):
        provider_projection.project_current_canonical_todos(
            registry_path=registry,
            runtime_root=runtime_root,
            goal_id="goal-a",
            expected_provider_revision="file:6:stale",
        )

    assert state_file.read_text(encoding="utf-8") == SOURCE


def test_projection_delivery_status_contract_is_strict():
    assert provider_projection.parse_projection_delivery("delivered") is provider_projection.ProjectionDeliveryStatus.DELIVERED
    assert provider_projection.projection_delivery_requires_ack("current") is True
    assert provider_projection.projection_delivery_requires_ack("pending") is False
    with pytest.raises(ValueError, match="unsupported projection_delivery"):
        provider_projection.parse_projection_delivery("completed")


def test_projection_delivery_composition_fixture_matches_provider_semantics():
    fixture_path = Path(__file__).parents[1] / "fixtures" / "control_plane" / "projection_delivery_composition_v0.json"
    fixture = json.loads(fixture_path.read_text(encoding="utf-8"))
    for case in fixture["cases"]:
        status = (
            provider_projection.parse_projection_delivery(case["readback"]).value
            if "readback" in case
            else provider_projection.projection_delivery_for_mutation(case.get("changed", False)).value
        )
        assert status == case["expected"], case["name"]
        assert provider_projection.projection_delivery_requires_ack(status) is case["requires_ack"], case["name"]


def test_projection_delivery_e2e_fixture_preserves_causal_states():
    fixture_path = Path(__file__).parents[1] / "fixtures" / "control_plane" / "projection_delivery_e2e_v1.json"
    fixture = json.loads(fixture_path.read_text(encoding="utf-8"))
    observed = []
    for transition in fixture["transitions"]:
        if "readback" in transition:
            status = provider_projection.parse_projection_delivery(transition["readback"]).value
        else:
            status = provider_projection.projection_delivery_for_mutation(transition["changed"]).value
        observed.append(status)
        assert status == transition["delivery"], transition["step"]
        assert provider_projection.projection_delivery_requires_ack(status) is transition["ack"], transition["step"]
    assert observed == ["pending", "delivered", "current", "not_required", "pending"]


def test_canonical_todo_multi_rpc_wrappers_share_effect_runtime_request_scope_and_unwind(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import loopx.control_plane.coordination.legacy_writer_fence as legacy_writer_fence
    import loopx.control_plane.coordination.local_authority as local_authority
    import loopx.control_plane.effect_runtime as effect_runtime
    from loopx.control_plane.todos import (
        provider_handoff_mode,
        provider_terminal_lifecycle,
        provider_update,
    )
    from tests.control_plane.canonical_authority_fixture import single_snapshot_page

    registry, runtime_root, _ = _registry(tmp_path)
    runtime_root.mkdir()
    fingerprint_calls = 0

    def counting_fingerprint() -> str:
        nonlocal fingerprint_calls
        fingerprint_calls += 1
        return "fp-todo-scoped"

    monkeypatch.setattr(effect_runtime, "_runtime_fingerprint", counting_fingerprint)
    monkeypatch.setattr(
        legacy_writer_fence,
        "require_registry_source_write_allowed",
        lambda **_kwargs: None,
    )

    sample_todos = [
        {
            "schema_version": "todo_domain_record_v0",
            "todo_id": "todo_active",
            "role": "agent",
            "status": "open",
            "done": False,
            "text": "Render native provider work.",
            "archive_state": "active",
            "task_class": "advancement_task",
        }
    ]
    revision_counter = 0

    def fake_effect_runtime_result(method: str, params: dict, *, timeout: float = 0.0, **_kwargs):
        nonlocal revision_counter
        assert timeout >= 0.0
        assert effect_runtime._runtime_fingerprint_for_request() == "fp-todo-scoped"
        if "snapshot" in method or "todo_list" in method or "todo_read" in method:
            projection_readback = None
            if params.get("projection_readback"):
                witness = params["projection_readback"]
                projection_readback = {
                    "provider_revision": witness["provider_revision"],
                    "observed_provider_revision": f"sqlite:{revision_counter}",
                    "status": "delivered" if witness.get("changed") else "current",
                    "next_action": "finish",
                }
            read_payload = {
                "schema_version": "loopx_local_coordination_todo_list_result_v0",
                "status": "loaded",
                "handoff_mode": "soft_claim",
                "source_authority": "sqlite_v0",
                "provider_revision": f"sqlite:{revision_counter}",
                "cursor": "cur-1",
                "decision_read_from_provider": True,
                "legacy_fallback_used": False,
                "todo_read_model": {
                    "schema_version": "loopx_todo_canonical_read_record_v0",
                    "todo_count": len(sample_todos),
                },
                "todos": sample_todos,
                **({"projection_readback": projection_readback} if projection_readback else {}),
            }
            if params.get("omit_confirmed_todos"):
                assert projection_readback is not None
                read_payload["todos"] = []
            if "snapshot" in method:
                return single_snapshot_page(read_payload, goal_id="goal-a")
            if method == "coordination.local_authority.todo_read":
                return {**read_payload, "schema_version": "loopx_local_coordination_todo_read_result_v0",
                        "status": "found", "todo_id": "todo_active", "todo": sample_todos[0]}
            return read_payload
        if method in {
            "coordination.local_authority.todo_terminal",
            "coordination.local_authority.todo_update",
            "coordination.local_authority.todo_archive",
        }:
            revision_counter += 1
            return {
                "status": "applied",
                "source_authority": "sqlite_v0",
                "provider_revision": f"sqlite:{revision_counter}",
                "cursor": f"cur-{revision_counter}",
                "decision_read_from_provider": True,
                "legacy_fallback_used": False,
                "moved_count": 1,
                "operation_id": "op-archive-1",
                "todo": {"todo_id": "todo_active", "status": "done", "text": "Render native provider work."},
            }
        if method == "coordination.local_authority.todo_archive_ack":
            return {"status": "acknowledged", "ok": True}
        if method == "coordination.local_authority.handoff_mode_migrate":
            raise RuntimeError("synthetic migrate failure")
        raise AssertionError(f"unexpected method: {method}")

    for target_mod in (
        effect_runtime,
        local_authority,
        provider_terminal_lifecycle,
        provider_update,
        provider_handoff_mode,
    ):
        monkeypatch.setattr(target_mod, "effect_runtime_result", fake_effect_runtime_result)

    terminal_res = provider_terminal_lifecycle.terminal_canonical_todo_if_promoted(
        registry_path=registry,
        runtime_root=runtime_root,
        goal_id="goal-a",
        command="complete",
        todo_id="todo_active",
        role="agent",
        actor_agent_id="agent-a",
        authority_reason=None,
        decision_outcome=None,
        evidence="verified",
        completion_result_file=None,
        note=None,
        reason=None,
        completion_turn_key=None,
        completion_identity_source=None,
        completion_delivery_workspace=None,
        completion_validation_workspace_path=None,
        claim_operation_id=None,
        task_lease_idempotency_key=None,
        task_lease_expected_version=None,
        no_followup=False,
        successor_todo_ids=[],
        claimed_by=None,
        clear_claim=False,
        next_agent_todo=None,
        next_user_todo=None,
        next_user_task_class=None,
        next_claimed_by=None,
        next_task_class=None,
        next_action_kind=None,
        next_task_repository=None,
        next_required_capabilities=None,
        next_continuation_policy=None,
        next_excluded_agents=None,
        self_merged=False,
        dry_run=False,
    )
    assert terminal_res is not None and terminal_res["ok"] is True
    assert fingerprint_calls == 1

    archive_res = provider_terminal_lifecycle.archive_canonical_todos_if_promoted(
        registry_path=registry,
        runtime_root=runtime_root,
        goal_id="goal-a",
        role="agent",
        max_active_done=0,
        dry_run=False,
    )
    assert archive_res is not None and archive_res["archive_delivery_ack"]["status"] == "acknowledged"
    assert fingerprint_calls == 2

    update_res = provider_update.update_canonical_todo_if_promoted(
        registry_path=registry,
        runtime_root=runtime_root,
        goal_id="goal-a",
        todo_id="todo_active",
        actor_agent_id="agent-a",
        role="agent",
        text=None,
        note=None,
        dry_run=False,
        planning_intent={"status": "done"},
    )
    assert update_res["ok"] is True
    assert fingerprint_calls == 3
    assert effect_runtime._REQUEST_RUNTIME_REVISION.get() is None

    direct_projection = provider_projection.project_current_canonical_todos(
        registry_path=registry,
        runtime_root=runtime_root,
        goal_id="goal-a",
        execute=True,
    )
    assert direct_projection["status"] in {"delivered", "current"}
    assert fingerprint_calls == 4
    assert effect_runtime._REQUEST_RUNTIME_REVISION.get() is None

    with pytest.raises(ValueError, match="provider revision does not match"):
        provider_projection.project_current_canonical_todos(
            registry_path=registry,
            runtime_root=runtime_root,
            goal_id="goal-a",
            expected_provider_revision="sqlite:stale",
            execute=True,
        )
    assert fingerprint_calls == 5
    assert effect_runtime._REQUEST_RUNTIME_REVISION.get() is None

    plan_path = tmp_path / "plan.json"
    plan_path.write_text("{}", encoding="utf-8")
    with pytest.raises(RuntimeError, match="synthetic migrate failure"):
        provider_handoff_mode.migrate_registered_handoff_mode(
            registry_path=registry,
            runtime_root=runtime_root,
            goal_id="goal-a",
            action="apply",
            plan=plan_path,
        )
    assert fingerprint_calls == 6
    assert effect_runtime._REQUEST_RUNTIME_REVISION.get() is None
