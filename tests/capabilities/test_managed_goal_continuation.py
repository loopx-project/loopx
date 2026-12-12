import hashlib
from unittest.mock import Mock

from loopx.capabilities.native_chat import managed_goal_continuation as continuation
from loopx.capabilities.native_chat.steward_monitor_turns import advancement_turn_id


def test_progress_admission_uses_the_session_executor_not_the_goal_agent(monkeypatch, tmp_path):
    # Pre-import modules that bind collect_status / build_live_quota_should_run_decision at import time.
    import loopx.cli_commands.turn_decision  # noqa: F401
    from loopx.control_plane.quota import live_decision
    from loopx.control_plane.scheduler import execution_context

    monkeypatch.setattr(continuation, "native_goal_source", lambda *_: (tmp_path / "registry.json", tmp_path))
    monkeypatch.setattr("loopx.status.collect_status", lambda **_: {})
    monkeypatch.setattr(live_decision, "build_live_quota_should_run_decision", lambda _, **facts: facts)
    actor = {"goal_id": "goal", "agent_id": "writer", "session_id": "original"}
    for endpoint, adapter, host in [
        ("codex", "codex_app_server", "codex-app-server"),
        ("pi", "oar_runtime", "oar"), ("opencode", "oar_runtime", "oar"),
        ("agy-cli", "oar_runtime", "oar"), ("ark-managed-agent", "ark_managed_agent", "ark-managed-agent"),
    ]:
        session = {"agent_id": endpoint, "executor_endpoint_id": endpoint, "adapter_kind": adapter}
        facts = continuation._bound_continuation_decision(Mock(), actor=actor, session=session,
            todo_id="original", turn_instance_id="next", allowed_reply_routes=())
        assert facts["scheduler_execution_context"] == execution_context.scheduler_execution_context_for_turn(
            host=host, execution_mode="isolated-headless")


def test_idle_employee_advances_independent_admitted_todo_when_selected_retained(monkeypatch):
    actor = {"schema_version": "loopx_managed_session_actor_v0", "goal_id": "example", "agent_id": "worker", "session_id": "original"}
    primary = {"todo_id": "first", "claimed_by": "worker", "task_class": "advancement_task",
               "status": "open", "priority": "P0", "updated_at": "2030-01-01"}
    independent = {**primary, "todo_id": "second", "priority": "P1"}
    default_guard = {"should_run": True, "effective_action": "normal_run", "selected_todo": primary}
    seen_projectors = []
    seen_argvs = []

    def fake_native_command(_controller, argv, **kwargs):
        seen_projectors.append(kwargs.get("operator_inbox_urgency_projector"))
        seen_argvs.append(list(argv))
        assert "--todo-id" not in argv, "dry-run quota guard must never pass --todo-id"
        return default_guard

    monkeypatch.setattr(continuation, "native_command", fake_native_command)
    service, monitor = Mock(), Mock()
    service.controller.registry_path = None
    service.store.load_session.return_value = {"continue_goal": True, "continuation_reply_route": None}
    monitor.todos.return_value = [primary, {**primary, "claimed_by": "peer", "todo_id": "foreign"},
                                 {**primary, "task_class": "continuous_monitor"}, independent]
    recorded = {"managed." + advancement_turn_id(primary)}
    service.store.turn_for_client.side_effect = lambda sid, key: {} if key in recorded else None
    service.submit.return_value = ({"turn_id": "result"}, True)
    # Default guard still selects `first` (already attempted at its current revision),
    # so continuation advances independent `second` once without ever re-submitting `first`
    # or issuing an invalid `--dry-run --todo-id` guard call.
    assert continuation.advance_idle_session(service, monitor, actor) == {"turn_id": "result"}
    assert callable(seen_projectors[0])
    assert len(seen_argvs) == 1
    key = advancement_turn_id(independent)
    service.submit.assert_called_once_with("original", agent_id="worker", operation_id=key,
                                          todo_id="second", _automatic=True)
    # Once `second` also has a retained attempt at its current revision, neither Todo re-runs.
    recorded.add("managed." + key)
    assert continuation.advance_idle_session(service, monitor, actor) is None
    assert service.submit.call_count == 1
    # Non-normal default guard action still blocks advancement.
    default_guard.update(effective_action="unsettled_host_turn_recovery")
    recorded.clear()
    assert continuation.advance_idle_session(service, monitor, actor) is None
    assert service.submit.call_count == 1


def test_idle_employee_skips_blocked_or_dependent_fallback_todos(monkeypatch):
    actor = {"schema_version": "loopx_managed_session_actor_v0", "goal_id": "example", "agent_id": "worker", "session_id": "original"}
    primary = {"todo_id": "first", "claimed_by": "worker", "task_class": "advancement_task",
               "status": "open", "priority": "P0", "updated_at": "2030-01-01"}
    summary_blocked = {**primary, "todo_id": "second", "priority": "P1"}
    dep_blocked = {**primary, "todo_id": "third", "priority": "P1", "depends_on": ["first"]}

    def fake_native_command(_controller, argv, **_kwargs):
        assert "--todo-id" not in argv
        return {
            "should_run": True,
            "effective_action": "normal_run",
            "selected_todo": primary,
            "agent_todo_summary": {
                "resume_blocked_items": [{"todo_id": "second"}],
            },
        }

    monkeypatch.setattr(continuation, "native_command", fake_native_command)
    service, monitor = Mock(), Mock()
    service.controller.registry_path = None
    service.store.load_session.return_value = {"continue_goal": True, "continuation_reply_route": None}
    monitor.todos.return_value = [primary, summary_blocked, dep_blocked]
    recorded = {"managed." + advancement_turn_id(primary)}
    service.store.turn_for_client.side_effect = lambda sid, key: {} if key in recorded else None

    assert continuation.advance_idle_session(service, monitor, actor) is None
    service.submit.assert_not_called()


def test_replan_is_bound_to_its_original_obligation(monkeypatch):
    guard = {"should_run": True, "effective_action": "autonomous_replan_required",
             "replan_action_packet": {"obligation_id": "revision-one"}}
    monkeypatch.setattr(continuation, "native_command", lambda *args, **kwargs: guard)
    service = Mock()
    service.controller.registry_path = None
    service.store.load_session.return_value = {"continue_goal": True, "continuation_reply_route": None}
    service.store.turn_for_client.return_value = None
    service.submit.return_value = ({"turn_id": "governance"}, True)
    actor = {"schema_version": "loopx_managed_session_actor_v0", "goal_id": "example", "agent_id": "employee", "session_id": "original"}
    assert continuation.advance_idle_session(service, Mock(), actor) == {"turn_id": "governance"}
    assert "todo_id" not in service.submit.call_args.kwargs
    service.store.turn_for_client.return_value = {"status": "completed"}
    assert continuation.advance_idle_session(service, Mock(), actor) is None
    assert service.submit.call_count == 1


def test_reply_due_delivers_idle_mention_or_falls_back_when_already_delivered(monkeypatch):
    from loopx.extensions.lark import managed_inbox_steering

    actor = {"schema_version": "loopx_managed_session_actor_v0", "goal_id": "example", "agent_id": "worker", "session_id": "original"}
    todo = {"todo_id": "todo_goal", "claimed_by": "worker", "task_class": "advancement_task",
            "status": "open", "priority": "P0", "updated_at": "2030-01-01"}
    guards = iter([
        {"should_run": True, "effective_action": "lark_inbox_reply_due"},
        {"should_run": True, "effective_action": "lark_inbox_reply_due"},
        {"should_run": True, "effective_action": "normal_run", "selected_todo": todo},
    ])
    monkeypatch.setattr(continuation, "native_command", lambda *args, **kwargs: next(guards))
    deliveries = iter([{"turn_id": "mention-turn", "origin": "lark"}, None])
    monkeypatch.setattr(managed_inbox_steering, "deliver_idle_mention", lambda service, act, route: next(deliveries))

    service, monitor = Mock(), Mock()
    service.controller.registry_path = None
    service.store.load_session.return_value = {"continue_goal": True, "continuation_reply_route": "group_a"}
    service.store.turn_for_client.return_value = None
    monitor.todos.return_value = [todo]
    service.submit.return_value = ({"turn_id": "goal-turn"}, True)

    assert continuation.advance_idle_session(service, monitor, actor) == {"turn_id": "mention-turn", "origin": "lark"}
    service.submit.assert_not_called()

    # When every enrolled-route mention was already delivered once, fall back to Goal work.
    assert continuation.advance_idle_session(service, monitor, actor) == {"turn_id": "goal-turn"}
    service.submit.assert_called_once_with(
        "original",
        agent_id="worker",
        operation_id=advancement_turn_id(todo),
        todo_id="todo_goal",
        _automatic=True,
    )


from tests.test_native_steward_private import steward as steward  # noqa: E402, F401


def test_real_quota_advances_independent_todo_when_selected_todo_retained(
    steward, tmp_path, monkeypatch
):
    """Real quota should-run (unmocked native_command) advances independent Todo #2 without QUOTA_VALIDATION_FAILED."""
    from loopx.capabilities.native_chat.steward_monitor import StewardMonitor
    from tests.test_native_steward_turn_host import cli, managed_fixture

    service, session, actor, todo1_id, _observation, _capture = managed_fixture(
        steward, tmp_path, monkeypatch, provider="sqlite", validator=False
    )
    _store, runtime, *_ = steward
    # Add an independent open Todo #2 (P1), a blocked Todo #3 (P0), and a future-deferred Todo #4 (P0).
    todo2_id = cli(
        runtime,
        "todo",
        "add",
        "--goal-id",
        actor["goal_id"],
        "--role",
        "agent",
        "--claimed-by",
        actor["agent_id"],
        "--priority",
        "P1",
        "--text",
        "Independent follow-up task two.",
        "--execute",
    )["todo_id"]
    todo3_id = cli(
        runtime,
        "todo",
        "add",
        "--goal-id",
        actor["goal_id"],
        "--role",
        "agent",
        "--claimed-by",
        actor["agent_id"],
        "--priority",
        "P0",
        "--status",
        "blocked",
        "--reason",
        "Waiting on external review signoff.",
        "--text",
        "Blocked task three must never be submitted.",
        "--execute",
    )["todo_id"]
    todo4_id = cli(
        runtime,
        "todo",
        "add",
        "--goal-id",
        actor["goal_id"],
        "--role",
        "agent",
        "--claimed-by",
        actor["agent_id"],
        "--priority",
        "P0",
        "--status",
        "deferred",
        "--resume-when",
        "resume_at:2099-01-01T00:00:00+00:00",
        "--reason",
        "Deferred until future schedule window.",
        "--text",
        "Future-deferred task four must never be submitted.",
        "--execute",
    )["todo_id"]
    service.store.update_session(session["session_id"], continue_goal=True)
    employee_actor = {
        **actor,
        "schema_version": "loopx_managed_session_actor_v0",
        "session_id": session["session_id"],
    }
    monitor = StewardMonitor(runtime)
    todos_by_id = {row["todo_id"]: row for row in monitor.todos(employee_actor)}
    assert {todo1_id, todo2_id, todo3_id, todo4_id}.issubset(todos_by_id)
    # Mark any pre-existing open Todos other than todo1_id/todo2_id as done so the test
    # isolates exactly {todo1_id (retained), todo2_id (independent), todo3_id (blocked), todo4_id (deferred)}.
    for tid, row in todos_by_id.items():
        if tid not in {todo1_id, todo2_id, todo3_id, todo4_id} and row.get("status") == "open":
            cli(runtime, "todo", "done", "--goal-id", actor["goal_id"], "--todo-id", tid, "--execute")

    # Record a retained completed wait attempt for Todo #1 at its current updated_at.
    todo1_op = advancement_turn_id(todos_by_id[todo1_id])
    service.store.accept_managed_turn(
        session["session_id"],
        client_turn_id="managed." + todo1_op,
        message="Prior retained attempt on Todo #1.",
        display_message="Prior retained attempt on Todo #1.",
        origin="native_loopx",
        loopx_execution=True,
        loopx_request={"actor": employee_actor, "todo_id": todo1_id},
    )
    prior_turn = service.store.turn_for_client(session["session_id"], "managed." + todo1_op)
    assert prior_turn is not None
    service.store.update_turn(session["session_id"], prior_turn["turn_id"], status="completed")
    service.store.update_session(session["session_id"], active_turn_id=None)

    submitted: list[dict[str, object]] = []

    def recording_submit(session_id, *, agent_id, operation_id, todo_id=None, _automatic=False):
        submitted.append(
            {
                "session_id": session_id,
                "agent_id": agent_id,
                "operation_id": operation_id,
                "todo_id": todo_id,
                "_automatic": _automatic,
            }
        )
        # Record the submitted turn as retained so the next idle tick observes it.
        accepted = service.store.accept_managed_turn(
            session_id,
            client_turn_id="managed." + operation_id,
            message="Recorded automatic submission.",
            display_message="Recorded automatic submission.",
            origin="native_loopx",
            loopx_execution=True,
            loopx_request={"actor": employee_actor, "todo_id": todo_id},
        )
        service.store.update_turn(session_id, accepted.turn["turn_id"], status="completed")
        service.store.update_session(session_id, active_turn_id=None)
        return accepted.turn, accepted.created

    monkeypatch.setattr(service, "submit", recording_submit)

    # Real unmocked `quota should-run --dry-run` selects Todo #1 (retained), skips
    # blocked Todo #3 and future-deferred Todo #4, and submits independent Todo #2 exactly once!
    first_result = continuation.advance_idle_session(service, monitor, employee_actor)
    assert first_result is not None
    assert [row["todo_id"] for row in submitted] == [todo2_id]
    assert submitted[0]["operation_id"] == advancement_turn_id(todos_by_id[todo2_id])

    # Next idle tick: both Todo #1 and Todo #2 have retained attempts and Todo #3/#4 remain
    # blocked/deferred -> returns None with zero extra submits.
    second_result = continuation.advance_idle_session(service, monitor, employee_actor)
    assert second_result is None
    assert len(submitted) == 1


def test_acquire_steward_task_lease_recovers_from_historical_identity_mismatch(monkeypatch):
    import pytest

    from loopx.capabilities.native_chat import steward_commands

    acquire_keys: list[str] = []

    def fake_native_command(_controller, argv, **_kwargs):
        if argv[:2] == ["task-lease", "inspect"]:
            return {
                "ok": True,
                "active": False,
                "lease": {
                    "version": 14,
                    "idempotency_key": "managed-session.other-turn-in-between",
                    "owner": "worker",
                },
            }
        assert argv[:2] == ["task-lease", "acquire"]
        key = argv[argv.index("--idempotency-key") + 1]
        acquire_keys.append(key)
        if key == "managed-session.advancement.abc":
            raise steward_commands.NativeStewardCommandError(
                {
                    "ok": False,
                    "error_code": "coordination_operation_identity_mismatch",
                    "error": "operation id already names a different coordination request",
                }
            )
        return {"ok": True, "lease": {"version": 15, "idempotency_key": key, "owner": "worker"}}

    monkeypatch.setattr(steward_commands, "native_command", fake_native_command)
    request = {
        "actor": {"goal_id": "g1", "agent_id": "worker"},
        "todo_id": "todo_1",
        "turn_instance_id": "managed-session.advancement.abc",
    }
    lease = steward_commands.acquire_steward_task_lease(
        Mock(),
        request,
        "turn-99",
        recovery=False,
        admission_retry=False,
        claim_args=None,
    )
    assert acquire_keys == [
        "managed-session.advancement.abc",
        "managed-session.advancement.abc.admission-retry.turn-99",
    ]
    assert lease["version"] == 15

    active_keys: list[str] = []

    def fake_active_command(_controller, argv, **_kwargs):
        if argv[:2] == ["task-lease", "inspect"]:
            return {"ok": True, "active": True, "lease": {"version": 15, "idempotency_key": "other", "owner": "peer"}}
        active_keys.append(argv[argv.index("--idempotency-key") + 1])
        raise steward_commands.NativeStewardCommandError(
            {"ok": False, "error_code": "coordination_operation_identity_mismatch", "error": "mismatch"}
        )

    monkeypatch.setattr(steward_commands, "native_command", fake_active_command)
    with pytest.raises(steward_commands.NativeStewardCommandError):
        steward_commands.acquire_steward_task_lease(
            Mock(),
            request,
            "turn-100",
            recovery=False,
            admission_retry=False,
            claim_args=None,
        )
    assert active_keys == ["managed-session.advancement.abc"]


def test_idle_employee_submits_native_material_review_and_deduplicates_page(monkeypatch):
    calls: list[dict[str, object]] = []
    page_ref = "sha256:" + "a" * 64
    expected_op = "material-review." + hashlib.sha256(page_ref.encode()).hexdigest()[:40]

    def fake_guard(_controller, *, goal_id, agent_id, allowed_reply_routes, defer_material_review_preemption=True):
        calls.append(
            {
                "goal_id": goal_id,
                "agent_id": agent_id,
                "allowed_reply_routes": tuple(allowed_reply_routes),
                "defer_material_review_preemption": defer_material_review_preemption,
            }
        )
        if defer_material_review_preemption:
            return {
                "should_run": False,
                "effective_action": "terminal_no_followup",
                "automation_cadence_readback": {"eligibility": {"eligible_now": True}},
            }
        return {
            "should_run": True,
            "effective_action": "operator_inbox_material_review_due",
            "automation_cadence_readback": {"eligibility": {"eligible_now": True}},
            "work_lane_contract": {
                "lane": "operator_inbox_material_review",
                "material_review_page_ref": page_ref,
            },
        }

    monkeypatch.setattr(continuation, "_should_run_guard", fake_guard)
    submitted: list[dict[str, object]] = []
    existing_turns: dict[str, dict[str, object]] = {}

    class _Store:
        def load_session(self, _sid):
            return {"continue_goal": True, "continuation_reply_route": "updates"}

        def turn_for_client(self, _sid, client_id):
            return existing_turns.get(client_id)

    class _Service:
        controller = object()
        store = _Store()

        def submit(self, session_id, **kwargs):
            submitted.append({"session_id": session_id, **kwargs})
            turn = {"turn_id": "t_mat", "operation_id": kwargs["operation_id"]}
            existing_turns["managed." + kwargs["operation_id"]] = turn
            return turn, True

    actor = {"goal_id": "g1", "agent_id": "worker", "session_id": "s1"}
    first = continuation.advance_idle_session(_Service(), Mock(), actor)
    assert first == {"turn_id": "t_mat", "operation_id": expected_op}
    assert submitted == [
        {"session_id": "s1", "agent_id": "worker", "operation_id": expected_op, "_automatic": True}
    ]
    assert calls == [
        {
            "goal_id": "g1",
            "agent_id": "worker",
            "allowed_reply_routes": ("updates",),
            "defer_material_review_preemption": True,
        },
        {
            "goal_id": "g1",
            "agent_id": "worker",
            "allowed_reply_routes": (),
            "defer_material_review_preemption": False,
        },
    ]

    # Unchanged material_review_page_ref is deduplicated via ChatSessionStore.
    second = continuation.advance_idle_session(_Service(), Mock(), actor)
    assert second is None


def test_idle_material_review_runs_when_replan_retained_and_skips_when_ineligible(monkeypatch):
    page_ref = "sha256:" + "b" * 64
    expected_op = "material-review." + hashlib.sha256(page_ref.encode()).hexdigest()[:40]
    obligation_op = "replan." + hashlib.sha256(b"ob_1").hexdigest()[:40]

    def fake_guard(_controller, *, goal_id, agent_id, allowed_reply_routes, defer_material_review_preemption=True):
        if defer_material_review_preemption:
            return {
                "should_run": True,
                "effective_action": "autonomous_replan_required",
                "replan_action_packet": {"obligation_id": "ob_1"},
                "automation_cadence_readback": {"eligibility": {"eligible_now": True}},
            }
        return {
            "should_run": True,
            "effective_action": "operator_inbox_material_review_due",
            "automation_cadence_readback": {"eligibility": {"eligible_now": True}},
            "work_lane_contract": {"material_review_page_ref": page_ref},
        }

    monkeypatch.setattr(continuation, "_should_run_guard", fake_guard)
    submitted: list[str] = []

    class _Store:
        def load_session(self, _sid):
            return {"continue_goal": True}

        def turn_for_client(self, _sid, client_id):
            return {"turn_id": "retained_replan"} if client_id == "managed." + obligation_op else None

    class _Service:
        controller = object()
        store = _Store()

        def submit(self, _sid, **kwargs):
            submitted.append(kwargs["operation_id"])
            return {"turn_id": "t_mat"}, True

    actor = {"goal_id": "g1", "agent_id": "worker", "session_id": "s1"}
    assert continuation.advance_idle_session(_Service(), Mock(), actor) == {"turn_id": "t_mat"}
    assert submitted == [expected_op]

    # Quota-stopped actions (e.g. quota_exhausted) must not fall back to material review.
    guard_calls: list[bool] = []

    def fake_stopped(_controller, *, defer_material_review_preemption=True, **_kwargs):
        guard_calls.append(defer_material_review_preemption)
        return {
            "should_run": False,
            "effective_action": "quota_exhausted",
            "automation_cadence_readback": {"eligibility": {"eligible_now": True}},
        }

    monkeypatch.setattr(continuation, "_should_run_guard", fake_stopped)
    assert continuation.advance_idle_session(_Service(), Mock(), actor) is None
    assert guard_calls == [True]


def test_material_review_bounded_recovery_escalates_after_exhaustion():
    import pytest

    page_ref = "sha256:" + "c" * 64
    base_op = "material-review." + hashlib.sha256(page_ref.encode()).hexdigest()[:40]
    failed_turn = {
        "status": "completed",
        "completed_at": "2020-01-01T00:00:00Z",
        "response": {
            "native_loopx": {
                "status": "failed",
                "effects": {"state_written": False, "quota_spent": False},
            }
        },
    }
    turns: dict[str, dict[str, object]] = {"managed." + base_op: failed_turn}

    class _Store:
        def turn_for_client(self, _sid, cid):
            return turns.get(cid)

    store = _Store()
    assert continuation._resolve_material_review_operation_id(store, "s1", page_ref) == f"{base_op}.recovery"
    turns[f"managed.{base_op}.recovery"] = failed_turn
    assert continuation._resolve_material_review_operation_id(store, "s1", page_ref) == f"{base_op}.recovery.2"
    turns[f"managed.{base_op}.recovery.2"] = failed_turn
    assert continuation._resolve_material_review_operation_id(store, "s1", page_ref) == f"{base_op}.recovery.3"
    turns[f"managed.{base_op}.recovery.3"] = failed_turn
    with pytest.raises(
        continuation.MaterialReviewRecoveryExhaustedError,
        match="exhausted bounded recovery attempts",
    ) as exc_info:
        continuation._resolve_material_review_operation_id(store, "s1", page_ref)
    assert exc_info.value.error_code == continuation.MATERIAL_REVIEW_RECOVERY_EXHAUSTED_ERROR_CODE
    assert exc_info.value.page_ref == page_ref


def _qualified_progress_execution(
    *,
    goal_id: str = "g1",
    agent_id: str = "worker",
    todo_id: str = "todo_1",
    turn_key: str = "sha256:" + "a" * 64,
    effect_id: str = "eff_1",
    result_kind: str = "validated_progress",
    replayed: bool = False,
    include_settlement: bool = True,
    scheduler_completed: bool = True,
) -> dict[str, object]:
    effects = (
        {"host_invoked": False, "state_written": False, "quota_spent": False}
        if replayed
        else {"host_invoked": True, "state_written": True, "quota_spent": True}
    )
    payload: dict[str, object] = {
        "schema_version": "loopx_turn_execution_v0",
        "status": "committed",
        "result_kind": result_kind,
        "dry_run": False,
        "replayed": replayed,
        "quota_slot_spend_count": 1,
        "effects": effects,
        "scheduler": {"completed": scheduler_completed},
        "receipt": {
            "schema_version": "loopx_turn_receipt_validation_v0",
            "ok": True,
            "status": "committed",
            "result_kind": result_kind,
            "turn_key": turn_key,
            "settlement_effect_id": effect_id,
            "lineage": {
                "goal_id": goal_id,
                "agent_id": agent_id,
                "todo_id": todo_id,
            },
        },
    }
    if include_settlement:
        payload["settlement_result"] = {
            "ok": True,
            "receipts": [
                {"step_kind": "validation", "effect_id": effect_id, "status": "committed"},
                {"step_kind": "durable_writeback", "effect_id": effect_id, "status": "committed"},
                {"step_kind": "quota_spend", "effect_id": effect_id, "status": "committed"},
            ]
        }
    return payload


def test_managed_continuation_delegates_validated_progress_chain_to_loop_controller():
    from loopx.capabilities.native_chat.steward_monitor_turns import advancement_turn_id
    from loopx.capabilities.native_chat.steward_turn_common import native_steward_client_id
    from loopx.control_plane.turn_driver.loop_controller import (
        resolve_validated_progress_continuation_step,
    )

    actor = {"goal_id": "g1", "agent_id": "worker", "session_id": "s1"}
    todo = {"todo_id": "todo_1", "updated_at": "2026-01-01T00:00:00Z"}
    base = advancement_turn_id(todo)
    turns: dict[str, dict[str, object]] = {}

    class _Store:
        def turn_for_client(self, _sid, client_id):
            return turns.get(client_id)

    store = _Store()

    # Initial attempt before any recorded Turn uses base operation id.
    assert continuation._resolve_managed_advancement_operation_id(store, actor, todo, max_turns=3) == base

    # After a TS-qualified committed validated_progress Turn, advances to .progress.1.
    turns[native_steward_client_id(actor, base)] = {
        "status": "completed",
        "response": {"native_loopx": _qualified_progress_execution(turn_key="sha256:" + "1" * 64, effect_id="eff_1")},
    }
    assert continuation._resolve_managed_advancement_operation_id(store, actor, todo, max_turns=3) == f"{base}.progress.1"

    # Replay-settled committed validated_progress Turn is also qualified by loop_controller.ts.
    turns[native_steward_client_id(actor, f"{base}.progress.1")] = {
        "status": "completed",
        "response": {
            "native_loopx": _qualified_progress_execution(
                turn_key="sha256:" + "2" * 64, effect_id="eff_2", replayed=True
            )
        },
    }
    assert continuation._resolve_managed_advancement_operation_id(store, actor, todo, max_turns=3) == f"{base}.progress.2"

    # Reaching bounded max_turns stops cleanly (fail-closed).
    turns[native_steward_client_id(actor, f"{base}.progress.2")] = {
        "status": "completed",
        "response": {"native_loopx": _qualified_progress_execution(turn_key="sha256:" + "3" * 64, effect_id="eff_3")},
    }
    assert continuation._resolve_managed_advancement_operation_id(store, actor, todo, max_turns=3) is None

    # Direct control-plane helper enforces TS qualifyExecution invariants (fail-closed).
    lineage = {"goal_id": "g1", "agent_id": "worker", "todo_id": "todo_1"}
    assert (
        resolve_validated_progress_continuation_step(
            prior_executions=[_qualified_progress_execution(include_settlement=False)],
            lineage=lineage,
            max_turns=3,
        )
        is None
    )
    assert (
        resolve_validated_progress_continuation_step(
            prior_executions=[_qualified_progress_execution(scheduler_completed=False)],
            lineage=lineage,
            max_turns=3,
        )
        is None
    )
    assert (
        resolve_validated_progress_continuation_step(
            prior_executions=[_qualified_progress_execution(todo_id="todo_other")],
            lineage=lineage,
            max_turns=3,
        )
        is None
    )
    assert (
        resolve_validated_progress_continuation_step(
            prior_executions=[_qualified_progress_execution(result_kind="wait")],
            lineage=lineage,
            max_turns=3,
        )
        is None
    )

    # Running turn in chain fails closed without launching a duplicate.
    turns[native_steward_client_id(actor, f"{base}.progress.2")] = {"status": "running"}
    assert continuation._resolve_managed_advancement_operation_id(store, actor, todo, max_turns=3) is None


def test_material_review_exhausted_notice_acks_only_verified_receipts_and_omits_ack_when_none(
    monkeypatch, tmp_path
):
    """Mixed pages ACK only verified unacked receipts; zero-receipt pages emit readback only."""
    from loopx.cli_commands import lark_inbox as lark_inbox_mod

    appended: list[dict[str, object]] = []

    class _Store:
        def messages(self, _sid):
            return list(appended)

        def append_message(self, _sid, *, role, text, origin, message_id):
            appended.append({"role": role, "text": text, "origin": origin, "message_id": message_id})

    class _Service:
        store = _Store()
        controller = type("_Ctrl", (), {"registry_path": tmp_path / "registry.json"})()

    monkeypatch.setattr(
        continuation,
        "native_goal_source",
        lambda _ctrl, _gid: (tmp_path / "registry.json", tmp_path / "runtime"),
    )
    monkeypatch.setattr(
        lark_inbox_mod,
        "resolve_goal_lark_inbox_scope",
        lambda **_kw: (tmp_path, tmp_path / "inbox.json"),
    )
    monkeypatch.setattr(
        lark_inbox_mod,
        "material_review_page",
        lambda **_kw: {"items": [{"message_id": "om_verified_1"}, {"message_id": "om_unreviewed_2"}]},
    )

    # Case 1: Mixed page (1 verified receipt + 1 unreviewed message).
    monkeypatch.setattr(
        lark_inbox_mod,
        "material_review_page_existing_receipts",
        lambda **_kw: [{"message_id": "om_verified_1", "receipt_kind": "reply", "acknowledged": False}],
    )
    actor = {"goal_id": "g1", "agent_id": "worker", "session_id": "s1"}
    continuation._record_material_review_recovery_exhausted_notice(
        _Service(), actor, session="s1", page_ref="page-mixed-1"
    )
    mixed_text = str(appended[-1]["text"])
    assert "om_verified_1 (reply)" in mixed_text
    assert "Remaining unreviewed message IDs on original page (review before ACK): om_unreviewed_2" in mixed_text
    assert "--expect-material-page page-mixed-1" in mixed_text
    assert "loopx lark-inbox ack --goal-id g1 --agent-id worker --message-id om_verified_1 --execute" in mixed_text
    assert "--message-id om_unreviewed_2" not in mixed_text

    # Case 2: Zero verified receipts on page -> readback only, no ACK command.
    monkeypatch.setattr(
        lark_inbox_mod,
        "material_review_page_existing_receipts",
        lambda **_kw: [],
    )
    continuation._record_material_review_recovery_exhausted_notice(
        _Service(), actor, session="s1", page_ref="page-empty-receipts-2"
    )
    empty_text = str(appended[-1]["text"])
    assert "--expect-material-page page-empty-receipts-2" in empty_text
    assert "--limit 20 --expect-material-page page-empty-receipts-2" in empty_text
    assert "om_verified_1, om_unreviewed_2" in empty_text
    assert "loopx lark-inbox ack" not in empty_text


def test_material_review_exhausted_notice_drain_command_replays_non_default_limit_page_verbatim(
    tmp_path,
):
    """Running the exact drain command emitted in the exhausted notice must reproduce a limit=1 page with 2 pending items."""
    import io
    import json
    import re
    import shlex
    from contextlib import redirect_stdout
    from types import SimpleNamespace

    from loopx.cli import main as cli_main
    from loopx.extensions.lark.event_inbox import ingest_lark_event_inbox
    from loopx.extensions.lark.routed_inbox import material_review_page

    proj = tmp_path / "proj"
    proj.mkdir(parents=True)
    reg = tmp_path / "registry.json"
    rt = tmp_path / "runtime"
    rt.mkdir(parents=True)
    base = ["--format", "json", "--registry", str(reg), "--runtime-root", str(rt)]

    def run_cli(*args: str):
        buf = io.StringIO()
        with redirect_stdout(buf):
            rc = cli_main([*base, *args])
        return rc, json.loads(buf.getvalue())

    assert run_cli("connect", "--goal-id", "g1", "--project", str(proj), "--objective", "Test")[0] == 0
    assert run_cli("register-agent", "--goal-id", "g1", "--agent-id", "worker", "--execute")[0] == 0
    assert run_cli("extension", "install", "--bundled", "loopx-lark", "--execute")[0] == 0

    cfg_path = proj / ".loopx" / "config" / "lark" / "event-inbox.json"
    cfg_path.parent.mkdir(parents=True, exist_ok=True)
    cfg_path.write_text(
        json.dumps({
            "schema_version": "lark_event_inbox_config_v0",
            "enabled": True,
            "inbox_dir": ".loopx/inbox/lark/limit1",
            "capture_scope": "configured_chat_all",
            "reply": {"enabled": True, "sender_profile": "bot-a", "sender_identity": "bot", "bot_display_name": "Bot", "chat_id": "oc_limit1"},
            "material_review": {"enabled": True, "drain_limit": 1},
        }),
        encoding="utf-8",
    )
    reg_doc = json.loads(reg.read_text(encoding="utf-8"))
    reg_doc["goals"][0].setdefault("control_plane", {})["lark_event_inbox"] = {
        "enabled": True,
        "config_path": ".loopx/config/lark/event-inbox.json",
    }
    reg.write_text(json.dumps(reg_doc, indent=2), encoding="utf-8")

    assert ingest_lark_event_inbox(
        project=proj,
        config_path=cfg_path,
        events=[
            {"schema_version": "lark_event_inbox_event_v0", "event_id": "evt_l1", "message_id": "om_l1", "chat_id": "oc_limit1", "create_time": "2026-08-26T00:00:00Z", "content": "First pending item."},
            {"schema_version": "lark_event_inbox_event_v0", "event_id": "evt_l2", "message_id": "om_l2", "chat_id": "oc_limit1", "create_time": "2026-08-26T00:01:00Z", "content": "Second pending item."},
        ],
        execute=True,
    )["ok"] is True

    page = material_review_page(project=proj, config_path=cfg_path, limit=1)
    page_ref = str(page["material_review_page_ref"])
    assert len(page["items"]) == 1

    appended: list[dict[str, object]] = []
    service = SimpleNamespace(
        store=SimpleNamespace(
            load_messages=lambda _sid: [],
            append_message=lambda _sid, **kw: appended.append(kw),
        ),
        controller=SimpleNamespace(registry_path=reg, coordination_runtime_root=rt),
    )
    continuation._record_material_review_recovery_exhausted_notice(
        service,
        {"goal_id": "g1", "agent_id": "worker", "session_id": "s1"},
        session="s1",
        page_ref=page_ref,
        drain_limit=1,
    )
    notice_text = str(appended[-1]["text"])
    match = re.search(r"`(loopx lark-inbox drain [^`]+)`", notice_text)
    assert match is not None, notice_text
    argv = shlex.split(match.group(1))[1:]
    assert "--limit" in argv and argv[argv.index("--limit") + 1] == "1", argv

    rc_drain, drained = run_cli(*argv)
    assert rc_drain == 0 and drained.get("ok") is True, drained
    assert [item["message_id"] for item in drained["items"]] == [page["items"][0]["message_id"]]


def test_task_lease_proof_allows_exact_generation_self_release_only_for_settled_todo(monkeypatch):
    """Post-model lease check accepts exact-generation self-release when the Todo became blocked/done, and rejects drift or open drops."""
    import pytest
    from loopx.capabilities.native_chat import steward_commands
    from loopx.capabilities.native_chat.steward_turn import StewardTurnHost

    host = object.__new__(StewardTurnHost)
    host.controller = object()
    request = {
        "actor": {"goal_id": "goal-1", "agent_id": "worker"},
        "todo_id": "todo_1",
    }
    original_lease = {
        "owner": "worker",
        "idempotency_key": "managed-session.advancement.abc",
        "lease_epoch": 3,
        "version": 3,
        "status": "active",
    }

    def _patch_native(observed_lease, todo_status):
        def _fake(_ctl, argv, **_kw):
            if argv[:2] == ["task-lease", "inspect"]:
                return {"ok": True, "lease": observed_lease}
            if argv[:2] == ["todo", "list"]:
                return {"ok": True, "todo": {"todo_id": "todo_1", "status": todo_status}}
            raise AssertionError(f"unexpected command: {argv}")
        monkeypatch.setattr(steward_commands, "native_command", _fake)

    # 1. Exact generation released after Todo transitioned to blocked or done -> accepted when flag enabled.
    released_same = {**original_lease, "status": "released"}
    for settled_status in ("blocked", "done", "deferred", "superseded"):
        _patch_native(released_same, settled_status)
        proof = host._task_lease_proof(request, original_lease, allow_settled_self_release=True)
        assert proof == {
            "task_lease_idempotency_key": "managed-session.advancement.abc",
            "task_lease_expected_version": 3,
        }

    # 2. Default pre-model / report check (allow_settled_self_release=False) still rejects released lease.
    _patch_native(released_same, "blocked")
    with pytest.raises(ValueError, match="lease changed"):
        host._task_lease_proof(request, original_lease)

    # 3. Released lease while Todo is still open -> rejected even with allow_settled_self_release=True.
    _patch_native(released_same, "open")
    with pytest.raises(ValueError, match="lease changed"):
        host._task_lease_proof(request, original_lease, allow_settled_self_release=True)

    # 4. Different owner, epoch, version, or key -> always rejected.
    for mutated in (
        {**released_same, "owner": "peer-2"},
        {**released_same, "lease_epoch": 4},
        {**released_same, "version": 4},
        {**released_same, "idempotency_key": "other-key"},
    ):
        _patch_native(mutated, "blocked")
        with pytest.raises(ValueError, match="lease changed"):
            host._task_lease_proof(request, original_lease, allow_settled_self_release=True)


def test_resolve_validated_progress_continuation_resumes_retained_todo_after_settled_replan():
    from loopx.control_plane.quota.turn_envelope import compose_turn_decision
    from loopx.control_plane.turn_driver.loop_controller import (
        resolve_validated_progress_continuation_step,
    )

    lineage = {"goal_id": "g1", "agent_id": "worker", "todo_id": "todo_1"}
    progress_exec = _qualified_progress_execution(
        turn_key="sha256:" + "1" * 64, effect_id="eff_1", result_kind="validated_progress",
    )
    settled_replan = _qualified_progress_execution(
        turn_key="sha256:" + "2" * 64, effect_id="eff_2", result_kind="replan_required",
    )
    uncommitted_replan = _qualified_progress_execution(
        turn_key="sha256:" + "3" * 64, effect_id="eff_3", result_kind="replan_required",
    )
    uncommitted_replan["status"] = "stopped"
    uncommitted_replan["receipt"]["status"] = "stopped"

    def _raw_decision(
        *,
        effective_action: str = "normal_run",
        todo_id: str = "todo_1",
        claimed_by: str = "worker",
        decision: str = "run",
        delivery_allowed: bool = True,
        turn_binding_required: bool = False,
    ) -> dict[str, object]:
        return {
            "ok": True,
            "goal_id": "g1",
            "agent_id": "worker",
            "agent_identity": {"agent_id": "worker"},
            "decision": decision,
            "should_run": decision == "run",
            "effective_action": effective_action,
            "state": "eligible",
            "recommended_action": "Advance.",
            "selected_todo": {
                "todo_id": todo_id,
                "claimed_by": claimed_by,
                "status": "open",
                "task_class": "advancement_task",
                "text": "Advance.",
            },
            "interaction_contract": {
                "schema_version": "loopx_interaction_contract_v0",
                "mode": effective_action,
                "user_channel": {"action_required": False, "notify": "DONT_NOTIFY"},
                "agent_channel": {
                    "must_attempt": True,
                    "delivery_allowed": delivery_allowed,
                    "quiet_noop_allowed": False,
                },
                "cli_channel": {
                    "spend_after_validation": True,
                    "turn_binding_required": turn_binding_required,
                },
            },
            "open_count": 0,
            "action_required": False,
        }

    def _envelope(**kw: object) -> dict[str, object]:
        return compose_turn_decision(_raw_decision(**kw))

    # Committed replan_required resumes once canonical quota confirms normal_run for the same retained Todo.
    live_raw = _raw_decision()
    live_raw.pop("agent_id")
    assert (
        resolve_validated_progress_continuation_step(
            prior_executions=[progress_exec, settled_replan],
            lineage=lineage,
            max_turns=3,
            quota_decision=live_raw,
        )
        == 2
    )
    assert (
        resolve_validated_progress_continuation_step(
            prior_executions=[settled_replan],
            lineage=lineage,
            max_turns=3,
            quota_decision=_envelope(),
        )
        == 1
    )
    # Without canonical quota confirmation, still fails closed.
    assert (
        resolve_validated_progress_continuation_step(
            prior_executions=[progress_exec, settled_replan],
            lineage=lineage,
            max_turns=3,
            quota_decision=None,
        )
        is None
    )
    # If replan is still open, fails closed.
    assert (
        resolve_validated_progress_continuation_step(
            prior_executions=[progress_exec, settled_replan],
            lineage=lineage,
            max_turns=3,
            quota_decision=_envelope(effective_action="autonomous_replan_required"),
        )
        is None
    )
    # If quota selected another Todo or another claim owner, fails closed.
    assert (
        resolve_validated_progress_continuation_step(
            prior_executions=[progress_exec, settled_replan],
            lineage=lineage,
            max_turns=3,
            quota_decision=_envelope(todo_id="todo_other"),
        )
        is None
    )
    assert (
        resolve_validated_progress_continuation_step(
            prior_executions=[progress_exec, settled_replan],
            lineage=lineage,
            max_turns=3,
            quota_decision=_envelope(claimed_by="other_agent"),
        )
        is None
    )
    # Uncommitted replan_required fails closed.
    assert (
        resolve_validated_progress_continuation_step(
            prior_executions=[progress_exec, uncommitted_replan],
            lineage=lineage,
            max_turns=3,
            quota_decision=_envelope(),
        )
        is None
    )
    # Committed replan_required without durable settlement receipts fails closed in TS qualifyExecution.
    unsettled_committed_replan = _qualified_progress_execution(
        turn_key="sha256:" + "4" * 64,
        effect_id="eff_4",
        result_kind="replan_required",
        include_settlement=False,
    )
    assert (
        resolve_validated_progress_continuation_step(
            prior_executions=[progress_exec, unsettled_committed_replan],
            lineage=lineage,
            max_turns=3,
            quota_decision=_raw_decision(),
        )
        is None
    )
    # Fresh normal_run with delivery_allowed=False or turn_binding_required=True without host prep fails closed.
    assert (
        resolve_validated_progress_continuation_step(
            prior_executions=[progress_exec, settled_replan],
            lineage=lineage,
            max_turns=3,
            quota_decision=_raw_decision(delivery_allowed=False),
            allow_host_execution_preparation=True,
        )
        is None
    )
    assert (
        resolve_validated_progress_continuation_step(
            prior_executions=[progress_exec, settled_replan],
            lineage=lineage,
            max_turns=3,
            quota_decision=_raw_decision(turn_binding_required=True),
            allow_host_execution_preparation=False,
        )
        is None
    )
    # BoundedTurnBudget cap still applies strictly across progress + settled replan turns.
    assert (
        resolve_validated_progress_continuation_step(
            prior_executions=[progress_exec, settled_replan],
            lineage=lineage,
            max_turns=2,
            quota_decision=_envelope(),
        )
        is None
    )
