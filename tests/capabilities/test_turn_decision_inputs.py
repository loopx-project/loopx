"""The same Goal evidence must reach previews without conferring execution authority."""

from types import SimpleNamespace

import pytest

from loopx.capabilities.native_chat.managed_goal_continuation import _bound_continuation_decision
from loopx.capabilities.native_chat.steward_managed_mode import ManagedSessionTurn
from loopx.chat.store import ChatSessionStore
from loopx.control_plane.quota import live_decision
from tests.capabilities.test_research_composition_gate import AGENT, GOAL, activate, fixture as research_fixture

fixture = research_fixture


@pytest.mark.parametrize("composition", [False, True])
def test_attached_and_managed_selection_read_the_same_current_gap(fixture, composition, monkeypatch):
    cli, _, runtime, registry, _ = fixture
    if composition:
        activate(cli)
    task = cli("todo", "add", "--goal-id", GOAL, "--role", "agent", "--claimed-by", AGENT,
               "--task-class", "advancement_task", "--action-kind", "validate",
               "--text", "Check an independent item.", "--execute")["todo_id"]
    turn = "fixture-selection"
    scope = ["--goal-id", GOAL, "--agent-id", AGENT, "--turn-instance-id", turn, "--todo-id", task]
    controller = SimpleNamespace(
        registry_path=registry, coordination_runtime_root=runtime, store=ChatSessionStore(runtime),
    )
    actor = {"goal_id": GOAL, "agent_id": AGENT, "workspace_path": str(registry.parent),
             "session_id": "new-session"}
    # The creation check exposes a boolean. Observe its real decision before the
    # native entry reduces it, without replacing any providers or admission.
    created = []
    decide = live_decision.build_live_quota_should_run_decision

    def observe(*args, **kwargs):
        result = decide(*args, **kwargs)
        created.append(result)
        return result

    with monkeypatch.context() as patch:
        patch.setattr(live_decision, "build_live_quota_should_run_decision", observe)
        assert ManagedSessionTurn(controller)._creation_allowance({
            "actor": actor, "todo_id": task, "turn_instance_id": turn, "host": "codex-app-server",
        })
    initial, = created
    continuing = _bound_continuation_decision(
        controller, actor=actor, session={}, todo_id=task, turn_instance_id=turn, allowed_reply_routes=(),
    )
    plan = cli("turn", "plan", *scope, "--host", "generic-cli", "--include-transaction-detail")
    # A real attached call can issue the receipt. Read it after the previews.
    attached = cli("quota", "should-run", *scope, "--runtime-profile", "antigravity_app")
    for decision in (initial, continuing, attached):
        assert decision["should_run"] and decision["selected_todo"]["todo_id"] == task
    inputs = (attached, plan["work_contract"], continuing, initial)
    frontiers = [item.get("bounded_research_frontier") or {} for item in inputs]
    if not composition:
        assert all(not f.get("selected_gap") and not f.get("grants_execution_authority") for f in frontiers)
        return
    assert all(frontier["grants_execution_authority"] is False for frontier in frontiers)
    gaps = [frontier["selected_gap"] for frontier in frontiers]
    assert gaps[0]["gap_id"] and gaps[0]["frontier_revision"]
    assert all(gap == gaps[0] for gap in gaps)


@pytest.mark.parametrize("provider", ["file", "sqlite"])
def test_managed_preview_preserves_pending_report_without_consuming_it(tmp_path, monkeypatch, provider):
    import json

    from tests.capabilities.test_periodic_report_pending_intent import AGENT_ID, GOAL_ID, _fixture
    from tests.control_plane.canonical_authority_fixture import isolate_sqlite_runtime

    isolate_sqlite_runtime(tmp_path, monkeypatch)
    registry, runtime = _fixture(tmp_path, provider=provider)
    controller = SimpleNamespace(registry_path=registry, coordination_runtime_root=runtime, store=None)
    actor = {"goal_id": GOAL_ID, "agent_id": AGENT_ID, "workspace_path": str(registry.parent)}
    sidecar, = (runtime / "goals" / GOAL_ID / "post_writeback_hooks").glob("*.json")
    original = sidecar.read_bytes()

    def preview():
        return _bound_continuation_decision(
            controller, actor=actor, session={}, todo_id="todo_finished",
            turn_instance_id="preview-report", allowed_reply_routes=(),
        )

    first = preview()
    assert first["pending_capability_intent"]["state"] == "pending"
    assert not first["normal_delivery_allowed"]
    assert preview()["pending_capability_intent"] == first["pending_capability_intent"]
    assert sidecar.read_bytes() == original
    # The same actor loses this projection as soon as the subscription is disabled.
    config = json.loads(registry.read_text())
    config["goals"][0]["control_plane"]["periodic_report"]["enabled"] = False
    registry.write_text(json.dumps(config))
    assert not preview().get("pending_capability_intent")
    assert sidecar.read_bytes() == original
