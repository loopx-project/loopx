import hashlib
from unittest.mock import Mock

import pytest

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
        ("agy-cli", "oar_runtime", "oar"),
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
    service = Mock()
    service.controller.registry_path = None
    service.store.load_session.return_value = {"continue_goal": True, "continuation_reply_route": None}
    monkeypatch.setattr(continuation, "native_agent_todos", lambda *_: [primary, {**primary, "claimed_by": "peer", "todo_id": "foreign"},
                                 {**primary, "task_class": "continuous_monitor"}, independent])
    recorded = {"managed." + advancement_turn_id(primary)}
    service.store.turn_for_client.side_effect = lambda sid, key: {} if key in recorded else None
    service.submit.return_value = ({"turn_id": "result"}, True)
    # Default guard still selects `first` (already attempted at its current revision),
    # so continuation advances independent `second` once without ever re-submitting `first`
    # or issuing an invalid `--dry-run --todo-id` guard call.
    assert continuation.advance_idle_session(service, actor) == {"turn_id": "result"}
    assert callable(seen_projectors[0])
    assert len(seen_argvs) == 1
    key = advancement_turn_id(independent)
    service.submit.assert_called_once_with("original", agent_id="worker", operation_id=key,
                                          todo_id="second", _automatic=True, _observed_activity_at=None)
    # Once `second` also has a retained attempt at its current revision, neither Todo re-runs.
    recorded.add("managed." + key)
    assert continuation.advance_idle_session(service, actor) is None
    assert service.submit.call_count == 1
    # Non-normal default guard action still blocks advancement.
    default_guard.update(effective_action="unsettled_host_turn_recovery")
    recorded.clear()
    assert continuation.advance_idle_session(service, actor) is None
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
    service = Mock()
    service.controller.registry_path = None
    service.store.load_session.return_value = {"continue_goal": True, "continuation_reply_route": None}
    # Summary lanes are bounded. These two rows are visible only in the full source.
    awaiting = {**primary, "todo_id": "fourth", "resume_when": "todo_done:first"}
    restricted = {**primary, "todo_id": "fifth", "goal_acceptance_guard": {"allowed": False}}
    monkeypatch.setattr(continuation, "native_agent_todos", lambda *_: [
        primary, summary_blocked, dep_blocked, awaiting, restricted,
    ])
    recorded = {"managed." + advancement_turn_id(primary)}
    service.store.turn_for_client.side_effect = lambda sid, key: {} if key in recorded else None

    assert continuation.advance_idle_session(service, actor) is None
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
    assert continuation.advance_idle_session(service, actor) == {"turn_id": "governance"}
    assert "todo_id" not in service.submit.call_args.kwargs
    service.store.turn_for_client.return_value = {"status": "completed"}
    assert continuation.advance_idle_session(service, actor) is None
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

    service = Mock()
    service.controller.registry_path = None
    service.store.load_session.return_value = {"continue_goal": True, "continuation_reply_route": "group_a"}
    service.store.turn_for_client.return_value = None
    monkeypatch.setattr(continuation, "native_agent_todos", lambda *_: [todo])
    service.submit.return_value = ({"turn_id": "goal-turn"}, True)

    assert continuation.advance_idle_session(service, actor) == {"turn_id": "mention-turn", "origin": "lark"}
    service.submit.assert_not_called()

    # When every enrolled-route mention was already delivered once, fall back to Goal work.
    assert continuation.advance_idle_session(service, actor) == {"turn_id": "goal-turn"}
    service.submit.assert_called_once_with(
        "original",
        agent_id="worker",
        operation_id=advancement_turn_id(todo),
        todo_id="todo_goal",
        _automatic=True,
        _observed_activity_at=None,
    )


from tests.test_native_steward_private import steward as steward  # noqa: E402, F401


def test_real_quota_advances_independent_todo_when_selected_todo_retained(
    steward, tmp_path, monkeypatch
):
    """Real quota should-run (unmocked native_command) advances independent Todo #2 without QUOTA_VALIDATION_FAILED."""
    from loopx.capabilities.native_chat.steward_commands import native_agent_todos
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
    todos_by_id = {row["todo_id"]: row for row in native_agent_todos(runtime, employee_actor)}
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

    def recording_submit(session_id, *, agent_id, operation_id, todo_id=None, _automatic=False,
                         _observed_activity_at=None):
        assert _observed_activity_at == service.store.load_session(session_id)["last_activity_at"]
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
    first_result = continuation.advance_idle_session(service, employee_actor)
    assert first_result is not None
    assert [row["todo_id"] for row in submitted] == [todo2_id]
    assert submitted[0]["operation_id"] == advancement_turn_id(todos_by_id[todo2_id])

    # Next idle tick: both Todo #1 and Todo #2 have retained attempts and Todo #3/#4 remain
    # blocked/deferred -> returns None with zero extra submits.
    second_result = continuation.advance_idle_session(service, employee_actor)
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

    def fake_guard(
        _controller, *, goal_id, agent_id, allowed_reply_routes,
        defer_material_review_preemption=True, workspace=None, turn_host=None,
    ):
        assert turn_host == "codex-app-server"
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
    first = continuation.advance_idle_session(_Service(), actor)
    assert first == {"turn_id": "t_mat", "operation_id": expected_op}
    assert submitted == [
        {"session_id": "s1", "agent_id": "worker", "operation_id": expected_op, "_automatic": True,
         "_material_review_page_ref": page_ref}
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
    second = continuation.advance_idle_session(_Service(), actor)
    assert second is None


def test_idle_material_review_runs_when_replan_retained_and_skips_when_ineligible(monkeypatch):
    page_ref = "sha256:" + "b" * 64
    expected_op = "material-review." + hashlib.sha256(page_ref.encode()).hexdigest()[:40]
    obligation_op = "replan." + hashlib.sha256(b"ob_1").hexdigest()[:40]

    boundary = {"capabilities": {"lark_event_inbox": {"enabled": True}}}
    checks = []

    def fake_guard(
        _controller, *, goal_id, agent_id, allowed_reply_routes,
        defer_material_review_preemption=True, workspace=None, turn_host=None,
    ):
        assert turn_host == "codex-app-server"
        checks.append(defer_material_review_preemption)
        if defer_material_review_preemption:
            return {
                "goal_boundary": boundary,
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

        def turn_for_client(self, _sid, client_id, *, observe_client=None):
            return {"turn_id": "retained_replan"} if client_id == "managed." + obligation_op else None

    class _Service:
        controller = object()
        store = _Store()

        def submit(self, _sid, **kwargs):
            submitted.append(kwargs["operation_id"])
            return {"turn_id": "t_mat"}, True

    actor = {"goal_id": "g1", "agent_id": "worker", "session_id": "s1"}
    assert continuation.advance_idle_session(_Service(), actor) == {"turn_id": "t_mat"}
    assert submitted == [expected_op]
    assert checks == [True, False]

    # With the same retained obligation, a Goal without an inbox has
    # no material page to admit. Keep the retry observation intact.
    checks.clear()
    boundary.clear()
    assert continuation.advance_idle_session(_Service(), actor) is None
    assert checks == [True]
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
    assert continuation.advance_idle_session(_Service(), actor) is None
    assert guard_calls == [True]


def test_original_material_review_rejects_unrelated_or_inconsistent_verification(monkeypatch, tmp_path):
    from loopx.cli_commands import lark_inbox

    ref = "sha256:" + "a" * 64
    page = {"material_review_page_ref": ref, "items": [{}, {}]}
    captured = {"page": page, "expected": ref, "project": tmp_path, "config_path": "config.json"}
    proof = {"schema_version": "lark_material_review_page_verification_v0", "material_review_page_ref": ref,
             "ok": True, "settled_count": 2, "item_count": 2, "write_performed": False}
    for change in (
        {"material_review_page_ref": "sha256:" + "b" * 64}, {"schema_version": "other"},
        {"write_performed": True}, {"write_performed": 0}, {"settled_count": 1, "item_count": 1},
        {"settled_count": 1}, {"settled_count": True}, {"settled_count": -1}, {"settled_count": 3},
        {"item_count": "2"}, {"item_count": 2.0}, {"ok": 1},
    ):
        monkeypatch.setattr(lark_inbox, "verify_material_review_page", lambda **_: {**proof, **change})
        result = lark_inbox.verify_material_review_work_lane(captured, ref)
        assert result["status"] == "failed" and result["recovery_kind"] == "repair_required"
    monkeypatch.setattr(lark_inbox, "verify_material_review_page", lambda **_: proof)
    assert lark_inbox.verify_material_review_work_lane(captured, ref)["status"] == "passed"
    assert lark_inbox.verify_material_review_work_lane({**captured, "page": {}}, ref)["status"] == "failed"


def test_material_receipt_batch_keeps_missing_slots_and_does_not_mix_acknowledgements(monkeypatch):
    from loopx.extensions.lark import routed_inbox

    call = routed_inbox.invoke_ts_module_export
    batches = []

    def record(specifier, export, rows):
        batches.append(rows)
        return call(specifier, export, rows)

    monkeypatch.setattr(routed_inbox, "invoke_ts_module_export", record)
    monkeypatch.setattr(routed_inbox, "_load_inbox_source", lambda **_: ("collector", {
        "routes": [{"route_key": "enabled", "inbox": {"enabled": True}}],
    }))
    monkeypatch.setattr(routed_inbox, "read_material_review", lambda *_, **kw: {
        "status": "committed", "acknowledged": False,
    })
    monkeypatch.setattr(routed_inbox, "read_verified_reply_receipt", lambda _, mid, **kw: {
        "status": "sent_verified" if mid in {"om_3", "om_4"} else "pending", "acknowledged": True,
        "receipt": {"receipt_purpose": "final_answer" if mid == "om_3" else "private-purpose"},
    })
    items = [{"route_key": "absent" if i == 0 else "enabled", "message_id": f"om_{i}",
              "content": "fixture message"} for i in range(100)]
    proof = routed_inbox._material_receipts("project", "config", items)
    assert proof["verification"]["item_count"] == 100 and proof["verification"]["settled_count"] == 1
    assert proof["receipts"][0] is None
    assert proof["receipts"][1] == {"receipt_kind": "material_review", "acknowledged": False}
    assert proof["receipts"][3] == {"receipt_kind": "reply", "acknowledged": True}
    assert len(batches) == 1 and batches[0]["ack_routes_verified"] is False
    rows = batches[0]["rows"]
    assert len(rows) == 100
    assert all(len(row) == 5 and row[4] is (i == 3) and row[0] in (None, "committed") and row[1] is False
               and row[2] in (None, "pending", "sent_verified") and type(row[3]) is bool for i, row in enumerate(rows))


def test_material_review_does_not_retry_unknown_effects():
    for effects in (None, {}, {"state_written": False}, {"quota_spent": False},
                    {"state_written": False, "quota_spent": 0}, {"state_written": True, "quota_spent": False}):
        failed = {"status": "completed", "response": {"native_loopx": {"status": "failed", "effects": effects}}}
        assert not continuation._is_zero_write_material_review_failure(failed)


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


def test_material_review_recovers_journal_verified_zero_write_host_failure_when_inbox_clean():
    from datetime import datetime, timezone
    import pytest
    from loopx.control_plane.turn_driver.host_failure import build_host_failure_record

    page_ref = "sha256:" + "d" * 64
    base_op = "material-review." + hashlib.sha256(page_ref.encode()).hexdigest()[:40]
    completed_ts = datetime(2026, 12, 24, 0, 0, 0, tzinfo=timezone.utc).timestamp()

    def _make_host_failed_turn(
        host_failure: dict[str, object] | None,
        *,
        completed_at: str = "2026-12-24T00:00:00Z",
    ) -> dict[str, object]:
        native: dict[str, object] = {
            "status": "failed",
            "result_kind": "host_failure",
            "effects": {"host_invoked": True, "state_written": None, "quota_spent": False},
            "journal_observation": {
                "journal_consistent": True,
                "journal_status": "failed",
                "completed_phases": [],
                "recorded_effects": {
                    "host_invoked": None,
                    "state_written": False,
                    "quota_spent": False,
                    "scheduler_acknowledged": False,
                },
            },
        }
        if host_failure is not None:
            native["host_failure"] = host_failure
        return {
            "status": "completed",
            "completed_at": completed_at,
            "response": {"native_loopx": native},
        }

    transport_attempt_1 = _make_host_failed_turn(build_host_failure_record("transport_lost", attempt=1))
    turns: dict[str, dict[str, object]] = {"managed." + base_op: transport_attempt_1}

    class _Store:
        def turn_for_client(self, _sid, cid):
            return turns.get(cid)

    store = _Store()
    assert continuation._is_journal_verified_zero_write_host_failure(transport_attempt_1) is True
    # Without inbox readback proof, still fails closed as unknown_effects_blocked.
    with pytest.raises(continuation.MaterialReviewRecoveryExhaustedError) as no_proof:
        continuation._resolve_material_review_operation_id(store, "s1", page_ref, now=completed_ts + 30)
    assert no_proof.value.error_code == continuation.MATERIAL_REVIEW_UNKNOWN_EFFECTS_ERROR_CODE

    # When inbox readback reports unacked side effects, fails closed with zero retries.
    with pytest.raises(continuation.MaterialReviewRecoveryExhaustedError) as dirty:
        continuation._resolve_material_review_operation_id(
            store, "s1", page_ref, now=completed_ts + 30, zero_inbox_effects_fn=lambda: False,
        )
    assert dirty.value.error_code == continuation.MATERIAL_REVIEW_UNKNOWN_EFFECTS_ERROR_CODE

    # With journal zero-write proof, retryable host_failure, and clean inbox, honors backoff & remaining budget.
    probe_calls = 0

    def clean_inbox() -> bool:
        nonlocal probe_calls
        probe_calls += 1
        return True

    # Honors transport_lost attempt 1 backoff (10s).
    assert continuation._resolve_material_review_operation_id(
        store, "s1", page_ref, now=completed_ts + 5, zero_inbox_effects_fn=clean_inbox,
    ) is None
    assert continuation._resolve_material_review_operation_id(
        store, "s1", page_ref, now=completed_ts + 10, zero_inbox_effects_fn=clean_inbox,
    ) == f"{base_op}.recovery"
    assert probe_calls == 2
    # Attempt 2 honors doubled transport_lost backoff (20s) and stops at max_attempts=3.
    turns[f"managed.{base_op}.recovery"] = transport_attempt_1
    assert continuation._resolve_material_review_operation_id(
        store, "s1", page_ref, now=completed_ts + 15, zero_inbox_effects_fn=clean_inbox,
    ) is None
    assert continuation._resolve_material_review_operation_id(
        store, "s1", page_ref, now=completed_ts + 20, zero_inbox_effects_fn=clean_inbox,
    ) == f"{base_op}.recovery.2"
    turns[f"managed.{base_op}.recovery.2"] = transport_attempt_1
    with pytest.raises(continuation.MaterialReviewRecoveryExhaustedError) as exhausted:
        continuation._resolve_material_review_operation_id(
            store, "s1", page_ref, now=completed_ts + 300, zero_inbox_effects_fn=clean_inbox,
        )
    assert exhausted.value.error_code == continuation.MATERIAL_REVIEW_RECOVERY_EXHAUSTED_ERROR_CODE

    # Policy-rejected host failures (auth_failed, quota_exhausted, exhausted transport_lost, missing record)
    # never allocate a recovery operation even when inbox readback is clean.
    for kind, attempt, expected_code in (
        ("auth_failed", 1, continuation.MATERIAL_REVIEW_UNKNOWN_EFFECTS_ERROR_CODE),
        ("quota_exhausted", 1, continuation.MATERIAL_REVIEW_UNKNOWN_EFFECTS_ERROR_CODE),
        ("transport_lost", 3, continuation.MATERIAL_REVIEW_RECOVERY_EXHAUSTED_ERROR_CODE),
    ):
        rejected_turn = _make_host_failed_turn(build_host_failure_record(kind, attempt=attempt))
        assert continuation._is_journal_verified_zero_write_host_failure(rejected_turn) is False
        turns = {"managed." + base_op: rejected_turn}
        with pytest.raises(continuation.MaterialReviewRecoveryExhaustedError) as rejected_exc:
            continuation._resolve_material_review_operation_id(
                store, "s1", page_ref, now=completed_ts + 300, zero_inbox_effects_fn=lambda: True,
            )
        assert rejected_exc.value.error_code == expected_code

    missing_record_turn = _make_host_failed_turn(None)
    assert continuation._is_journal_verified_zero_write_host_failure(missing_record_turn) is False
    turns = {"managed." + base_op: missing_record_turn}
    with pytest.raises(continuation.MaterialReviewRecoveryExhaustedError) as missing_exc:
        continuation._resolve_material_review_operation_id(
            store, "s1", page_ref, now=completed_ts + 300, zero_inbox_effects_fn=lambda: True,
        )
    assert missing_exc.value.error_code == continuation.MATERIAL_REVIEW_UNKNOWN_EFFECTS_ERROR_CODE

    # Original turn already at transport_lost attempt=2 leaves exactly one retry (after 20s backoff).
    turns = {"managed." + base_op: _make_host_failed_turn(build_host_failure_record("transport_lost", attempt=2))}
    assert continuation._resolve_material_review_operation_id(
        store, "s1", page_ref, now=completed_ts + 15, zero_inbox_effects_fn=lambda: True,
    ) is None
    assert continuation._resolve_material_review_operation_id(
        store, "s1", page_ref, now=completed_ts + 20, zero_inbox_effects_fn=lambda: True,
    ) == f"{base_op}.recovery"
    turns[f"managed.{base_op}.recovery"] = transport_attempt_1
    with pytest.raises(continuation.MaterialReviewRecoveryExhaustedError) as partial_exhausted:
        continuation._resolve_material_review_operation_id(
            store, "s1", page_ref, now=completed_ts + 300, zero_inbox_effects_fn=lambda: True,
        )
    assert partial_exhausted.value.error_code == continuation.MATERIAL_REVIEW_RECOVERY_EXHAUSTED_ERROR_CODE

    # Inconsistent journal or completed phase still fails closed even if inbox readback is clean.
    bad_journal = {
        **transport_attempt_1,
        "response": {
            "native_loopx": {
                **transport_attempt_1["response"]["native_loopx"],
                "journal_observation": {
                    **transport_attempt_1["response"]["native_loopx"]["journal_observation"],
                    "completed_phases": ["host_execute"],
                },
            }
        },
    }
    assert continuation._is_journal_verified_zero_write_host_failure(bad_journal) is False
def test_acquire_steward_task_lease_renews_same_agent_active_lease_and_rejects_peer(monkeypatch, tmp_path):
    import pytest

    from loopx.capabilities.native_chat import steward_commands

    claim_key = "claim-" + "a" * 64
    exec_key = "managed-session.advancement.next"
    calls: list[list[str]] = []
    live_lease = {
        "version": 2,
        "lease_epoch": 2,
        "idempotency_key": claim_key,
        "owner": "worker",
        "status": "active",
    }

    def fake_same_owner(_controller, argv, **_kwargs):
        calls.append(list(argv))
        if argv[:2] == ["task-lease", "inspect"]:
            return {"ok": True, "active": True, "lease": dict(live_lease)}
        if argv[:2] == ["task-lease", "acquire"]:
            raise steward_commands.NativeStewardCommandError({"ok": False, "error_code": "todo_lease_conflict"})
        assert argv[:2] == ["task-lease", "transfer"]
        assert argv[argv.index("--owner") + 1] == "worker"
        assert argv[argv.index("--idempotency-key") + 1] == claim_key
        assert argv[argv.index("--new-owner") + 1] == "worker"
        assert argv[argv.index("--new-idempotency-key") + 1] == exec_key
        assert argv[argv.index("--expected-version") + 1] == "2"
        live_lease.update({"version": 3, "lease_epoch": 3, "idempotency_key": exec_key})
        return {"ok": True, "lease": dict(live_lease)}

    monkeypatch.setattr(steward_commands, "native_command", fake_same_owner)
    monkeypatch.setattr(steward_commands, "_has_active_unsettled_turn_for_claim", lambda *_a, **_kw: False)
    monkeypatch.setattr(steward_commands, "native_goal_source", lambda *_a, **_kw: (tmp_path / "reg.json", tmp_path))
    request = {
        "actor": {"goal_id": "g1", "agent_id": "worker"},
        "todo_id": "todo_1",
        "turn_instance_id": exec_key,
    }
    adopted = steward_commands.acquire_steward_task_lease(
        Mock(),
        request,
        "turn-101",
        recovery=False,
        admission_retry=False,
        claim_args=None,
    )
    assert adopted["version"] == 3
    assert adopted["lease_epoch"] == 3
    assert adopted["idempotency_key"] == exec_key
    assert [c[:2] for c in calls] == [["task-lease", "inspect"], ["task-lease", "inspect"], ["task-lease", "transfer"]]

    # A second live Turn for the same agent sees the consumed execution key and MUST fail closed
    # without mutating Turn 1's active lease version or epoch.
    calls.clear()
    with pytest.raises(steward_commands.NativeStewardCommandError):
        steward_commands.acquire_steward_task_lease(
            Mock(),
            {**request, "turn_instance_id": "managed-session.advancement.second"},
            "turn-102",
            recovery=False,
            admission_retry=False,
            claim_args=None,
        )
    assert [c[:2] for c in calls] == [["task-lease", "inspect"], ["task-lease", "acquire"]]
    assert live_lease == {
        "version": 3,
        "lease_epoch": 3,
        "idempotency_key": exec_key,
        "owner": "worker",
        "status": "active",
    }

    # Turn 1's own idempotent resume_turn_key path matches its transferred execution key cleanly.
    calls.clear()
    resumed = steward_commands.acquire_steward_task_lease(
        Mock(),
        {**request, "resume_turn_key": "sha256:" + "9" * 64},
        "turn-101",
        recovery=False,
        admission_retry=False,
        claim_args=None,
    )
    assert resumed == live_lease
    assert [c[:2] for c in calls] == [["task-lease", "inspect"]]


    # Another concurrent execution lease owned by the same agent (non-claim-* key)
    # and periodic-report work must still go through acquire fencing.
    for extra_key, extra_work_kind in (("another-execution", "native_turn"), (claim_key, "report")):
        fenced_calls: list[list[str]] = []

        def fake_fenced(_controller, argv, _k=extra_key, **_kwargs):
            fenced_calls.append(list(argv))
            if argv[:2] == ["task-lease", "inspect"]:
                return {
                    "ok": True,
                    "active": True,
                    "lease": {
                        "version": 2,
                        "lease_epoch": 2,
                        "idempotency_key": _k,
                        "owner": "worker",
                        "status": "active",
                    },
                }
            raise steward_commands.NativeStewardCommandError({"ok": False, "error_code": "todo_lease_conflict"})

        monkeypatch.setattr(steward_commands, "native_command", fake_fenced)
        with pytest.raises(steward_commands.NativeStewardCommandError):
            steward_commands.acquire_steward_task_lease(
                Mock(),
                {**request, "work_kind": extra_work_kind},
                "turn-102",
                recovery=False,
                admission_retry=False,
                claim_args=None,
            )
        assert [c[:2] for c in fenced_calls] == [["task-lease", "inspect"], ["task-lease", "acquire"]]

    # Active lease owned by another peer must still attempt acquire and fail closed.
    peer_calls: list[list[str]] = []

    def fake_peer_owner(_controller, argv, **_kwargs):
        peer_calls.append(list(argv))
        if argv[:2] == ["task-lease", "inspect"]:
            return {
                "ok": True,
                "active": True,
                "lease": {"version": 2, "idempotency_key": "claim-peer", "owner": "peer-agent", "status": "active"},
            }
        raise steward_commands.NativeStewardCommandError(
            {"ok": False, "error_code": "todo_lease_conflict", "error": "todo_lease_conflict"}
        )

    monkeypatch.setattr(steward_commands, "native_command", fake_peer_owner)
    with pytest.raises(steward_commands.NativeStewardCommandError):
        steward_commands.acquire_steward_task_lease(
            Mock(),
            request,
            "turn-102",
            recovery=False,
            admission_retry=False,
            claim_args=None,
        )
    assert [c[:2] for c in peer_calls] == [["task-lease", "inspect"], ["task-lease", "acquire"]]


def test_adopt_claim_lease_transfer_blocks_second_live_turn_and_preserves_first_proof(tmp_path, monkeypatch):
    """Both File and SQLite backends atomically consume the claim preparation lease via transfer."""
    import io
    import json
    from contextlib import redirect_stdout
    from types import SimpleNamespace
    import pytest

    from loopx.capabilities.native_chat import steward_commands
    from loopx.cli import main as cli_main

    for provider in ("file", "sqlite"):
        base_dir = tmp_path / provider
        proj = base_dir / "proj"
        proj.mkdir(parents=True)
        reg = base_dir / "registry.json"
        rt = base_dir / "runtime"
        rt.mkdir(parents=True)
        base = ["--format", "json", "--registry", str(reg), "--runtime-root", str(rt)]

        def run_cli(*args: str):
            buf = io.StringIO()
            with redirect_stdout(buf):
                rc = cli_main([*base, *args])
            return rc, json.loads(buf.getvalue())

        rc, out = run_cli("connect", "--goal-id", "g1", "--project", str(proj), "--objective", "Test")
        assert rc == 0, out
        rc, out = run_cli("register-agent", "--goal-id", "g1", "--agent-id", "worker", "--execute")
        assert rc == 0, out
        rc, out = run_cli("handoff-mode", "set", "--goal-id", "g1", "--mode", "hard_lease")
        assert rc == 0, out
        if provider == "file":
            plan_file = base_dir / "migration-plan.json"
            rc, plan = run_cli(
                "authority-archive", "plan-migration", "--goal-id", "g1",
                "--plan", str(plan_file), "--provider", "file",
            )
            assert rc == 0, plan
            rc, out = run_cli(
                "authority-archive", "migrate", "--goal-id", "g1",
                "--plan", str(plan_file), "--plan-sha256", plan["plan_sha256"], "--execute",
            )
            assert rc == 0, out
        rc, added = run_cli(
            "todo", "add", "--goal-id", "g1", "--role", "agent", "--priority", "P1",
            "--task-class", "advancement_task", "--text", "Work", "--execute",
        )
        assert rc == 0, added
        todo_id = added["todo_id"]
        rc, available = run_cli("task-lease", "inspect", "--goal-id", "g1", "--todo-id", todo_id)
        assert rc == 0 and available["active"] is False
        rc, claimed = run_cli(
            "todo", "claim", "--goal-id", "g1", "--todo-id", todo_id, "--agent-id", "worker", "--claimed-by", "worker",
        )
        assert rc == 0, claimed
        assert str(claimed.get("source_authority") or "").startswith(provider), claimed

        ctrl = SimpleNamespace(registry_path=reg, coordination_runtime_root=rt)
        req1 = {"actor": {"goal_id": "g1", "agent_id": "worker"}, "todo_id": todo_id, "turn_instance_id": "turn-exec-1"}
        lease1 = steward_commands.acquire_steward_task_lease(
            ctrl, req1, "t1", recovery=False, admission_retry=False, claim_args=None,
        )
        assert lease1["idempotency_key"] == "turn-exec-1"
        assert lease1["version"] == 2 and lease1["lease_epoch"] == 2

        req2 = {"actor": {"goal_id": "g1", "agent_id": "worker"}, "todo_id": todo_id, "turn_instance_id": "turn-exec-2"}
        with pytest.raises(steward_commands.NativeStewardCommandError):
            steward_commands.acquire_steward_task_lease(
                ctrl, req2, "t2", recovery=False, admission_retry=False, claim_args=None,
            )
        rc, inspected = run_cli("task-lease", "inspect", "--goal-id", "g1", "--todo-id", todo_id)
        assert rc == 0 and inspected["active"] is True
        assert inspected["lease"]["idempotency_key"] == "turn-exec-1"
        assert inspected["lease"]["version"] == 2 and inspected["lease"]["lease_epoch"] == 2

        # A managed claim based on the old inspection must not renew the current lease.
        command = steward_commands.native_command

        def stale_inspect(controller, argv, **kwargs):
            if argv[:2] == ["task-lease", "inspect"]:
                return available
            return command(controller, argv, **kwargs)

        with monkeypatch.context() as patch:
            patch.setattr(steward_commands, "native_command", stale_inspect)
            with pytest.raises(steward_commands.NativeStewardCommandError) as rejected:
                steward_commands.acquire_steward_task_lease(
                    ctrl, req2, "t2-auto", recovery=False, admission_retry=False,
                    claim_args=["todo", "claim", "--goal-id", "g1", "--todo-id", todo_id,
                                "--agent-id", "worker", "--claimed-by", "worker"],
                )
        assert rejected.value.payload["error_code"] == "provider_revision_mismatch"
        rc, current = run_cli("task-lease", "inspect", "--goal-id", "g1", "--todo-id", todo_id)
        assert rc == 0 and current["lease"] == lease1

        resumed = steward_commands.acquire_steward_task_lease(
            ctrl, {**req1, "resume_turn_key": "sha256:" + "1" * 64}, "t1",
            recovery=False, admission_retry=False, claim_args=None,
        )
        assert resumed["version"] == 2 and resumed["idempotency_key"] == "turn-exec-1"

        # Variant 2: Turn 1 claims natively via claim_args (preparation path) and stays open.
        # Lease must be bound to Turn 1's turn_instance_id immediately so Turn 2 cannot hijack it.
        rc, added2 = run_cli(
            "todo", "add", "--goal-id", "g1", "--role", "agent", "--priority", "P1",
            "--task-class", "advancement_task", "--text", "Native claim work", "--execute",
        )
        assert rc == 0, added2
        todo2 = added2["todo_id"]
        req_native_1 = {"actor": {"goal_id": "g1", "agent_id": "worker"}, "todo_id": todo2, "turn_instance_id": "turn-native-1"}
        claim_args = [
            "todo", "claim", "--goal-id", "g1", "--todo-id", todo2,
            "--agent-id", "worker", "--claimed-by", "worker",
        ]
        native_lease1 = steward_commands.acquire_steward_task_lease(
            ctrl, req_native_1, "tn1", recovery=False, admission_retry=False, claim_args=claim_args,
        )
        assert native_lease1["idempotency_key"] == "turn-native-1"
        assert native_lease1["version"] == 2 and native_lease1["lease_epoch"] == 2

        # Same-Turn replay with identical claim_args/turn_id returns Turn 1's bound lease idempotently.
        native_replay = steward_commands.acquire_steward_task_lease(
            ctrl, req_native_1, "tn1", recovery=False, admission_retry=False, claim_args=claim_args,
        )
        assert native_replay["idempotency_key"] == "turn-native-1"
        assert native_replay["version"] == 2 and native_replay["lease_epoch"] == 2

        # Concurrent Turn 2 for the same agent (explicit selection, no claim_args) must be rejected
        # and MUST leave Turn 1's lease proof intact on both file and sqlite backends.
        req_native_2 = {"actor": {"goal_id": "g1", "agent_id": "worker"}, "todo_id": todo2, "turn_instance_id": "turn-native-2"}
        with pytest.raises(steward_commands.NativeStewardCommandError):
            steward_commands.acquire_steward_task_lease(
                ctrl, req_native_2, "tn2", recovery=False, admission_retry=False, claim_args=None,
            )
        # Variant 2b (Dual automatic claim): Concurrent Turn 2 ALSO passes claim_args while Turn 1 is live.
        # Must be rejected BEFORE mutating Turn 1's lease version/epoch or releasing it, and Turn 1's
        # _task_lease_proof check must remain valid!
        with pytest.raises(steward_commands.NativeStewardCommandError):
            steward_commands.acquire_steward_task_lease(
                ctrl, req_native_2, "tn2-auto", recovery=False, admission_retry=False, claim_args=claim_args,
            )
        rc, inspected2 = run_cli("task-lease", "inspect", "--goal-id", "g1", "--todo-id", todo2)
        assert rc == 0 and inspected2["active"] is True
        assert inspected2["lease"]["idempotency_key"] == "turn-native-1"
        assert inspected2["lease"]["version"] == 2 and inspected2["lease"]["lease_epoch"] == 2

        # Variant 3: External CLI admits Turn 1 on a `todo claim` lease (`closeout_required=True`).
        # A subsequent managed Turn 2 (claim_args=None) must NOT transfer Turn 1's lease, and Turn 1
        # must still commit its original `refresh-state` writeback cleanly on both file and sqlite.
        rc, added3 = run_cli(
            "todo", "add", "--goal-id", "g1", "--role", "agent", "--priority", "P1",
            "--task-class", "advancement_task", "--text", "CLI admitted work", "--execute",
        )
        assert rc == 0, added3
        todo3 = added3["todo_id"]
        rc, claimed3 = run_cli(
            "todo", "claim", "--goal-id", "g1", "--todo-id", todo3,
            "--agent-id", "worker", "--claimed-by", "worker",
        )
        assert rc == 0, claimed3
        rc, insp3_init = run_cli("task-lease", "inspect", "--goal-id", "g1", "--todo-id", todo3)
        assert rc == 0 and insp3_init["active"] is True, insp3_init
        lease3 = insp3_init["lease"]
        orig_key3 = lease3["idempotency_key"]
        rc, admitted3 = run_cli(
            "quota", "should-run", "--goal-id", "g1", "--agent-id", "worker",
            "--codex-app", "--turn-instance-id", "cli-turn-1", "--todo-id", todo3,
            "--context-delivery", "off",
        )
        assert rc == 0 and admitted3["effective_action"] == "normal_run", admitted3
        hb = admitted3.get("heartbeat_receipt") or {}
        assert hb.get("status") == "committed" and hb.get("closeout_required") is True, hb

        # Managed Turn 2 tries to take over with a different turn_instance_id -> must be rejected!
        req_cli_conflict = {
            "actor": {"goal_id": "g1", "agent_id": "worker"},
            "todo_id": todo3,
            "turn_instance_id": "managed-turn-2",
        }
        with pytest.raises(steward_commands.NativeStewardCommandError):
            steward_commands.acquire_steward_task_lease(
                ctrl, req_cli_conflict, "m2", recovery=False, admission_retry=False, claim_args=None,
            )
        # Variant 3b: Managed Turn 2 re-claims the same Todo via claim_args -> MUST ALSO be rejected!
        claim_args3 = [
            "todo", "claim", "--goal-id", "g1", "--todo-id", todo3,
            "--agent-id", "worker", "--claimed-by", "worker",
        ]
        with pytest.raises(steward_commands.NativeStewardCommandError):
            steward_commands.acquire_steward_task_lease(
                ctrl,
                {**req_cli_conflict, "turn_instance_id": "managed-turn-2-reclaim"},
                "m2-reclaim",
                recovery=False,
                admission_retry=False,
                claim_args=claim_args3,
            )
        rc, inspected3 = run_cli("task-lease", "inspect", "--goal-id", "g1", "--todo-id", todo3)
        assert rc == 0 and inspected3["active"] is True
        assert inspected3["lease"]["idempotency_key"] == orig_key3
        assert inspected3["lease"]["version"] == 1 and inspected3["lease"]["lease_epoch"] == 1

        # CLI Turn 1 still executes its real `refresh-state` writeback cleanly using its original proof.
        rc, wb = run_cli(
            "refresh-state", "--delivery-workspace-path", str(proj), "--goal-id", "g1", "--agent-id", "worker",
            "--turn-instance-id", "cli-turn-1",
            "--todo-id", todo3,
            "--task-lease-expected-version", str(lease3["version"]),
            "--task-lease-idempotency-key", str(orig_key3),
            "--classification", "bounded_progress",
            "--delivery-batch-scale", "single_surface",
            "--delivery-outcome", "outcome_progress",
            "--delivery-boundary", "in_flight_continuation",
            "--next-action", "Continue next task.",
            "--progress-result-class", "advanced",
            "--progress-evidence-id", "evidence:cli-turn-1-preserved",
            "--no-global-sync",
            "--suppress-external-sinks",
        )
        assert rc == 0, wb

        # Variant 4: CLI admission interleaves AFTER outer inspect and BEFORE the locked adoption check.
        # Holding the shared rollout_event_log lock serializes admission and transfer, so the locked
        # re-check observes the newly admitted CLI Turn and refuses transfer while CLI Turn 1 commits.
        rc, out = run_cli("register-agent", "--goal-id", "g1", "--agent-id", "worker-race", "--execute")
        assert rc == 0, out
        rc, added4 = run_cli(
            "todo", "add", "--goal-id", "g1", "--role", "agent", "--priority", "P1",
            "--task-class", "advancement_task", "--text", "Interleaved CLI admission work", "--execute",
        )
        assert rc == 0, added4
        todo4 = added4["todo_id"]
        rc, claimed4 = run_cli(
            "todo", "claim", "--goal-id", "g1", "--todo-id", todo4,
            "--agent-id", "worker-race", "--claimed-by", "worker-race",
        )
        assert rc == 0, claimed4
        rc, insp4_init = run_cli("task-lease", "inspect", "--goal-id", "g1", "--todo-id", todo4)
        lease4 = insp4_init["lease"]
        orig_key4 = lease4["idempotency_key"]

        orig_try_adopt = steward_commands._try_adopt_claim_lease
        interleaved = {"done": False}

        def _interleave_cli_admission_before_lock(*args, **kwargs):
            if not interleaved["done"]:
                interleaved["done"] = True
                rc_adm, adm4 = run_cli(
                    "quota", "should-run", "--goal-id", "g1", "--agent-id", "worker-race",
                    "--codex-app", "--turn-instance-id", "cli-interleaved-1", "--todo-id", todo4,
                    "--context-delivery", "off",
                )
                assert rc_adm == 0 and (adm4.get("heartbeat_receipt") or {}).get("closeout_required") is True, adm4
            return orig_try_adopt(*args, **kwargs)

        monkeypatch.setattr(steward_commands, "_try_adopt_claim_lease", _interleave_cli_admission_before_lock)
        try:
            with pytest.raises(steward_commands.NativeStewardCommandError):
                steward_commands.acquire_steward_task_lease(
                    ctrl,
                    {"actor": {"goal_id": "g1", "agent_id": "worker-race"}, "todo_id": todo4, "turn_instance_id": "managed-race-2"},
                    "m4",
                    recovery=False,
                    admission_retry=False,
                    claim_args=None,
                )
        finally:
            monkeypatch.setattr(steward_commands, "_try_adopt_claim_lease", orig_try_adopt)

        rc, insp4_after = run_cli("task-lease", "inspect", "--goal-id", "g1", "--todo-id", todo4)
        assert rc == 0 and insp4_after["active"] is True
        assert insp4_after["lease"]["idempotency_key"] == orig_key4
        assert insp4_after["lease"]["version"] == 1 and insp4_after["lease"]["lease_epoch"] == 1
        rc, wb4 = run_cli(
            "refresh-state", "--delivery-workspace-path", str(proj), "--goal-id", "g1", "--agent-id", "worker-race",
            "--turn-instance-id", "cli-interleaved-1",
            "--todo-id", todo4,
            "--task-lease-expected-version", str(lease4["version"]),
            "--task-lease-idempotency-key", str(orig_key4),
            "--classification", "bounded_progress",
            "--delivery-batch-scale", "single_surface",
            "--delivery-outcome", "outcome_progress",
            "--delivery-boundary", "in_flight_continuation",
            "--next-action", "Continue next task.",
            "--progress-result-class", "advanced",
            "--progress-evidence-id", "evidence:cli-interleaved-1",
            "--no-global-sync",
            "--suppress-external-sinks",
        )
        assert rc == 0, wb4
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


def test_later_automatic_progress_requires_fresh_quota_and_valid_receipts(monkeypatch):
    service = Mock()
    service.controller._managed_continuation_checks = {}
    service.controller.registry_path = None
    service.store.load_session.return_value = {"continue_goal": True}
    actor = {"schema_version": "loopx_managed_session_actor_v0", "goal_id": "g1",
             "agent_id": "worker", "session_id": "original"}
    task = {"todo_id": "todo_1", "claimed_by": "worker", "task_class": "advancement_task", "status": "open"}
    rows = [task]
    monkeypatch.setattr(continuation, "native_agent_todos", lambda *_: rows)
    guard = {"should_run": True, "effective_action": "normal_run", "selected_todo": task,
             "action_portfolio": {"selection_policy": {"requires_explicit_turn_binding": True}}}
    monkeypatch.setattr(continuation, "_should_run_guard", lambda *_a, **_kw: guard)
    from loopx.capabilities.native_chat import managed_history
    calls = []
    monkeypatch.setattr(managed_history, "managed_history",
                        lambda *_: managed_history.ManagedHistory(attempt_count=12))
    monkeypatch.setattr(continuation, "_bound_continuation_decision",
                        lambda _, **kw: calls.append(kw["turn_instance_id"]))
    for choice in (False, True):
        if choice:
            rows.append({**task, "todo_id": "todo_2"})
        # The neutral choice can settle a different Todo from the one suggested by quota.
        selected = rows[-1]["todo_id"]
        config = {"todo_id": selected}

        def previous(session, client):
            assert session == actor["session_id"]
            if choice and not client.startswith("managed.advancement.choice."):
                return None
            if client.endswith(".progress.12"):
                return None
            success = _qualified_progress_execution(turn_key=client, effect_id="settled." + client, **config)
            return {"status": "completed", "response": {"native_loopx": success}}

        service.store.turn_for_client.side_effect = previous
        assert continuation.advance_idle_session(service, actor) is None
        assert len(calls) == 1 and calls.pop().endswith(".progress.12")
        running = continuation.continuation_status(service.controller, {**actor, "active_turn_id": "live"})
        assert running["state"] == "running" and "max_turns" not in running
        for invalid in ({"agent_id": "foreign"}, {"goal_id": "foreign"}, {"todo_id": "other"},
                        {"include_settlement": False}, {"scheduler_completed": False}):
            config = {"todo_id": selected, **invalid}
            assert continuation.advance_idle_session(service, actor) is None
            assert calls == []
    service.submit.assert_not_called()


@pytest.mark.parametrize("middle", ["todo_1", "todo_2"])
def test_limit_requires_the_whole_progress_history_without_another_quota_read(middle):
    actor = {"schema_version": "loopx_managed_session_actor_v0", "goal_id": "g1",
             "agent_id": "worker", "session_id": "original"}
    base = "advancement.case"
    ids = ["todo_1", middle, "todo_1"]
    turns = {}
    for step, tid in enumerate(ids):
        op = f"{base}.progress.{step}" if step else base
        result = _qualified_progress_execution(todo_id=tid, effect_id=f"effect-{step}",
            turn_key="sha256:" + str(step) * 64, replayed=step == 1)
        turns["managed." + op] = {"status": "completed", "response": {"native_loopx": result}}

    store = Mock()
    store.turn_for_client.side_effect = lambda _, client: turns.get(client)

    def check():
        limits = []
        retained = []
        assert continuation._next_advancement(
            store, actor, base=base, todo_ids=set(ids), max_turns=3, on_limit=limits.append,
            on_retained=lambda op, _, full, proof: retained.append((op, full)),
            decision_for=lambda *_: pytest.fail("A full history must never request new work"),
        ) is None
        assert retained == [(base + ".progress.2", True)] * len(limits)
        return limits

    assert check() == [3]
    # The newest receipt is intact. An older unverified settlement or a
    # different owner must prevent the claim that this was all progress.
    for change in ({"include_settlement": False}, {"agent_id": "another"}, {"scheduler_completed": False}):
        turns["managed." + base + ".progress.1"]["response"]["native_loopx"] = _qualified_progress_execution(
            todo_id=middle, **change,
        )
        assert check() == []


@pytest.mark.parametrize("middle", ["todo_1", "todo_2"])
def test_distinct_receipts_across_choices_before_quota_or_budget(middle, monkeypatch):
    from loopx.control_plane.turn_driver import loop_controller as controller

    ids = ["todo_1", middle, "todo_1"]
    actor = {"schema_version": "loopx_managed_session_actor_v0",
             "session_id": "s1", "agent_id": "worker", "goal_id": "g1"}
    base = "advancement.case"
    clients = ["managed." + base, "managed." + base + ".progress.1", "managed." + base + ".progress.2"]
    runs = [_qualified_progress_execution(todo_id=tid, turn_key=f"turn-{index}", effect_id=f"settled-{index}")
            for index, tid in enumerate(ids)]
    store = Mock()
    store.turn_for_client.side_effect = lambda _, client: (
        {"status": "completed", "response": {"native_loopx": runs[clients.index(client)]}}
        if client in clients else None
    )
    requests = []
    transport = controller.effect_runtime_projection_result

    def observe(method, params):
        if method == "turn.controller":
            requests.append(params["operation"])
        return transport(method, params)

    monkeypatch.setattr(controller, "effect_runtime_projection_result", observe)

    def check(limit):
        observed = []
        requests.clear()
        op = continuation._next_advancement(
            store, actor, base=base, todo_ids=set(ids), max_turns=limit,
            decision_for=lambda tid, _: observed.append(tid), on_limit=observed.append,
            on_wait=lambda read_only, deadline: observed.append((read_only, deadline)),
        )
        assert requests == ["progress_history"]
        return op, observed

    assert check(3) == (None, [3])
    assert check(4) == (base + ".progress.3", list(dict.fromkeys(ids)))
    for key, effect in (("turn-0", "settled-0"), ("turn-0", "settled-1"), ("turn-1", "settled-0")):
        runs[1] = _qualified_progress_execution(todo_id=middle, turn_key=key, effect_id=effect, replayed=True)
        assert check(3) == (None, [])
        assert check(4) == (None, [])
    runs[1] = _qualified_progress_execution(todo_id=middle, include_settlement=False)
    assert check(4) == (None, [])
    wait = {
        "schema_version": "loopx_turn_execution_v0", "ok": True, "execution_mode": "isolated-headless",
        "dry_run": False, "replayed": False, "status": "stopped", "result_kind": "wait", "quota_slot_spend_count": 0,
        "effects": {"host_invoked": True, "state_written": False, "quota_spent": False, "scheduler_acknowledged": False},
        "receipt": {
            "schema_version": "loopx_turn_receipt_validation_v0", "turn_key": "wait-1", "ok": True,
            "result_kind": "wait", "status": "stopped",
            "commit_eligibility": {"writeback": False, "quota_spend": False, "scheduler_ack": False},
            "lineage": {"goal_id": "g1", "agent_id": "worker", "todo_id": middle},
        },
    }
    runs[1] = wait
    assert check(3) == (None, [])
    assert check(4) == (None, [])
    runs[1], runs[2] = runs[2], wait
    assert check(3) == (None, [(False, None)])
    assert check(4) == (None, [(False, None)])


def test_progress_history_batches_receipts_and_checks_provenance_before_quota(monkeypatch):
    from loopx.control_plane.turn_driver import loop_controller as controller

    runs = [{**_qualified_progress_execution(effect_id=f"slot-{i}", turn_key=f"turn-{i}"),
             "response": "private provider output"} for i in range(3)]
    seen = []
    transport = controller.effect_runtime_projection_result

    def observe(method, params):
        if method == "turn.controller":
            seen.append(params["operation"])
            assert "private provider output" not in str(params)
        return transport(method, params)

    monkeypatch.setattr(controller, "effect_runtime_projection_result", observe)
    reads = []

    def check():
        return controller.resolve_validated_progress_continuation_step(
            prior_executions=runs, max_turns=4, lineage=runs[0]["receipt"]["lineage"],
            decision_builder=lambda: reads.append(True),
        )

    assert check() == 3
    assert seen == ["progress_history"] and reads == [True]
    runs[0]["host_failure"] = None
    assert check() is None
    assert reads == [True]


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
        lambda **kw: {"material_review_page_ref": kw["expected"],
                      "items": [{"message_id": "om_verified_1"}, {"message_id": "om_unreviewed_2"}]},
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
def test_advance_idle_session_passes_cleared_reply_routes_to_bound_continuation_after_inbox_fallthrough(
    monkeypatch,
):
    """After lark_inbox_reply_due falls through, validated_progress continuation must not re-preempt on reply_routes."""
    from loopx.capabilities.native_chat import managed_goal_continuation as mod
    from loopx.capabilities.native_chat.steward_turn_common import native_steward_client_id
    from loopx.extensions.lark import managed_inbox_steering

    actor = {
        "goal_id": "goal-1",
        "agent_id": "worker",
        "session_id": "sess-1",
        "workspace_path": "/tmp/ws",
    }
    todo = {
        "todo_id": "todo_prog_1",
        "status": "open",
        "priority": "P1",
        "task_class": "advancement_task",
        "claimed_by": "worker",
        "updated_at": "2026-12-11T00:00:00Z",
    }
    base = mod.advancement_turn_id(todo)
    base_client_id = native_steward_client_id(actor, base)
    prior_turn = {
        "status": "completed",
        "response": {
            "native_loopx": {
                "ok": True,
                "status": "committed",
                "result_kind": "validated_progress",
                "receipt": {
                    "ok": True,
                    "schema_version": "loopx_turn_receipt_validation_v0",
                    "turn_key": "sha256:" + "a" * 64,
                    "lineage": {
                        "goal_id": "goal-1",
                        "agent_id": "worker",
                        "todo_id": "todo_prog_1",
                    },
                },
            }
        },
    }

    class _Store:
        def load_session(self, _sid):
            return {
                "session_id": "sess-1",
                "continue_goal": True,
                "continuation_reply_routes": ["route-a"],
            }

        def turn_for_client(self, _sid, client_id):
            return prior_turn if client_id == base_client_id else None

    submitted: list[dict] = []

    class _Service:
        controller = object()
        store = _Store()

        def submit(self, session, **kwargs):
            submitted.append({"session": session, **kwargs})
            return {"turn_id": "turn-progress-1"}, True

    rows = [todo]
    monkeypatch.setattr(mod, "native_agent_todos", lambda *_: rows)

    guard_routes_seen: list[tuple[str, ...]] = []

    def _fake_guard(_ctl, *, goal_id, agent_id, allowed_reply_routes, **_kw):
        routes_tuple = tuple(allowed_reply_routes)
        guard_routes_seen.append(routes_tuple)
        if routes_tuple:
            return {"should_run": True, "effective_action": "lark_inbox_reply_due"}
        return {
            "should_run": True,
            "effective_action": "normal_run",
            "selected_todo": todo,
            "action_portfolio": {"selection_policy": {"requires_explicit_turn_binding": True}},
        }

    bound_routes_seen: list[tuple[str, ...]] = []

    def _fake_bound(_ctl, *, actor, todo_id, turn_instance_id, allowed_reply_routes, **_kw):
        routes_tuple = tuple(allowed_reply_routes)
        bound_routes_seen.append(routes_tuple)
        return {
            "should_run": True,
            "effective_action": "lark_inbox_reply_due" if routes_tuple else "normal_run",
            "selected_todo": todo,
        }

    monkeypatch.setattr(mod, "_should_run_guard", _fake_guard)
    monkeypatch.setattr(mod, "_bound_continuation_decision", _fake_bound)
    monkeypatch.setattr(managed_inbox_steering, "deliver_idle_mention", lambda *_a, **_kw: None)
    monkeypatch.setattr(
        mod,
        "resolve_validated_progress_continuation_step",
        lambda **kwargs: 1 if kwargs["decision_builder"]()["effective_action"] == "normal_run" else None,
    )

    from loopx.capabilities.native_chat import managed_history

    # The store double exposes one prior Turn but has no file discovery.
    monkeypatch.setattr(managed_history, "managed_history",
                        lambda *_: managed_history.ManagedHistory(attempt_count=1))
    accepted = mod.advance_idle_session(_Service(), actor)
    assert accepted == {"turn_id": "turn-progress-1"}
    assert guard_routes_seen == [("route-a",), ()]
    assert bound_routes_seen == [()]
    assert len(submitted) == 1
    assert submitted[0]["todo_id"] == "todo_prog_1"
    assert submitted[0]["operation_id"] == f"{base}.progress.1"

    # The same fallthrough must qualify a prior execution before a choice
    # between independent tasks, without pinning the observation to either.
    rows.append({**todo, "todo_id": "todo_prog_2"})
    guard_routes_seen.clear()
    bound_routes_seen.clear()
    submitted.clear()
    accepted = mod.advance_idle_session(_Service(), actor)
    assert accepted == {"turn_id": "turn-progress-1"}
    assert guard_routes_seen == [("route-a",), ()]
    assert bound_routes_seen == [()]
    assert len(submitted) == 1
    assert "todo_id" not in submitted[0]
    assert set(submitted[0]["_advancement_choices"]) == {"todo_prog_1", "todo_prog_2"}

    # A previously selected task has a Core-issued recovery operation.
    # Preserve its exact binding even if another task can also retry.
    submitted.clear()
    retries = {row["todo_id"]: mod.advancement_turn_id(row) + ".quota-retry.2" for row in rows}
    monkeypatch.setattr(mod, "_resolve_managed_advancement_operation_id",
                        lambda _store, _actor, row, **_: retries[row["todo_id"]])
    accepted = mod.advance_idle_session(_Service(), actor)
    assert accepted == {"turn_id": "turn-progress-1"}
    assert len(submitted) == 1
    assert submitted[0]["todo_id"] == todo["todo_id"]
    assert submitted[0]["operation_id"] == retries[todo["todo_id"]]
    assert "_advancement_choices" not in submitted[0]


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


def _ready_deferred_successor_guard(
    *,
    agent_id: str = "employee",
    todo_id: str = "todo_sched_001",
    provider_revision: str | None = "sqlite:fixture:7",
) -> dict:
    selected = {
        "todo_id": todo_id,
        "priority": "P0",
        "status": "deferred",
        "task_class": "advancement_task",
        "action_kind": "validate",
        "claimed_by": agent_id,
        "resume_when": "resume_at:2026-01-01T01:30:00Z",
        "resume_ready": True,
        "resume_condition": {
            "schema_version": "todo_resume_condition_v0",
            "resume_when": "resume_at:2026-01-01T01:30:00Z",
            "kind": "resume_at",
            "satisfied": True,
            "resume_receipt": {
                "idempotency_key": "resume_at_abc123",
            },
        },
    }
    guard: dict[str, object] = {
        "should_run": True,
        "effective_action": "successor_replan_required",
        "selected_todo": selected,
        "agent_scope_frontier": {
            "action": "successor_replan_required",
            "requires_replan": True,
            "deferred_resume_candidates": [selected],
        },
    }
    if provider_revision is not None:
        guard["interaction_contract"] = {
            "agent_channel": {
                "work_context": {
                    "user_todos": {
                        "authority_read": {
                            "provider_revision": provider_revision,
                        },
                    },
                },
            },
        }
    return guard


def test_ready_deferred_successor_reopen_candidate_contract():
    from loopx.control_plane.agents.agent_scope_frontier import ready_deferred_successor_reopen_candidate

    guard = _ready_deferred_successor_guard()
    assert ready_deferred_successor_reopen_candidate(guard, agent_id="employee") == {
        "todo_id": "todo_sched_001",
        "resume_when": "resume_at:2026-01-01T01:30:00Z",
        "reason": "resume_condition_satisfied:resume_at_abc123",
        "expected_provider_revision": "sqlite:fixture:7",
    }
    # Missing canonical provider_revision fails closed so reopen can never bypass atomic CAS.
    assert ready_deferred_successor_reopen_candidate(
        _ready_deferred_successor_guard(provider_revision=None), agent_id="employee"
    ) is None
    # Peer-owned deferred Todo must never be reopened by another agent.
    assert ready_deferred_successor_reopen_candidate(guard, agent_id="peer") is None
    # Unsatisfied resume_condition fails closed.
    unsatisfied = _ready_deferred_successor_guard()
    unsatisfied["selected_todo"]["resume_condition"]["satisfied"] = False
    assert ready_deferred_successor_reopen_candidate(unsatisfied, agent_id="employee") is None
    # Non-deferred frontier (dependency cycle / monitor gate) fails closed even if selected_todo looks deferred.
    cycle_guard = _ready_deferred_successor_guard()
    cycle_guard["agent_scope_frontier"] = {
        "action": "successor_replan_required",
        "dependency_cycle_candidates": [{"todo_id": "todo_sched_001"}],
    }
    assert ready_deferred_successor_reopen_candidate(cycle_guard, agent_id="employee") is None
    # Non-advancement task class fails closed.
    monitor_guard = _ready_deferred_successor_guard()
    monitor_guard["selected_todo"]["task_class"] = "continuous_monitor"
    assert ready_deferred_successor_reopen_candidate(monitor_guard, agent_id="employee") is None


def test_check_continuation_marks_ready_deferred_successor_eligible_without_mutating(monkeypatch):
    commands: list[list[str]] = []
    ready_guard = _ready_deferred_successor_guard()
    cycle_guard = {
        "should_run": True,
        "effective_action": "successor_replan_required",
        "selected_todo": None,
        "agent_scope_frontier": {"action": "successor_replan_required", "dependency_cycle_candidates": [{"todo_id": "todo_x"}]},
    }
    guards = iter([ready_guard, cycle_guard])

    def fake_native(_controller, argv, **_kwargs):
        commands.append(list(argv))
        return next(guards)

    monkeypatch.setattr(continuation, "native_command", fake_native)
    service = Mock()
    service.controller.registry_path = None
    service.controller._managed_continuation_checks = {}
    actor = {
        "schema_version": "loopx_managed_session_actor_v0",
        "goal_id": "example",
        "agent_id": "employee",
        "session_id": "sess_deferred",
    }
    continuation.check_continuation(service, actor, (), session={"continue_goal": True}, enrolling=True)
    first_status = continuation.continuation_status(service.controller, {"session_id": "sess_deferred"})
    assert first_status["state"] == "eligible"
    assert first_status["action"] == "successor_replan_required"

    continuation.check_continuation(service, actor, (), session={"continue_goal": True}, enrolling=True)
    second_status = continuation.continuation_status(service.controller, {"session_id": "sess_deferred"})
    assert second_status["state"] == "blocked"
    assert second_status["action"] == "successor_replan_required"
    # Preview must remain strictly read-only (only quota should-run calls, zero todo mutations).
    assert all(argv[:2] == ["quota", "should-run"] for argv in commands)


def test_advance_idle_session_reopens_ready_deferred_successor_and_submits_normal_run(monkeypatch):
    reopened_todo = {
        "todo_id": "todo_sched_001",
        "role": "agent",
        "priority": "P0",
        "status": "open",
        "task_class": "advancement_task",
        "action_kind": "validate",
        "claimed_by": "employee",
        "text": "Deliver scheduled milestone summary.",
        "target_key": "scheduled-summary:v1",
    }
    reopened_guard = {
        "should_run": True,
        "effective_action": "normal_run",
        "selected_todo": reopened_todo,
    }
    calls: list[list[str]] = []
    guard_state = {"reopened": False}

    def fake_native(_controller, argv, **_kwargs):
        calls.append(list(argv))
        if argv[:2] == ["quota", "should-run"]:
            return reopened_guard if guard_state["reopened"] else _ready_deferred_successor_guard()
        if argv[:2] == ["todo", "update"]:
            guard_state["reopened"] = True
            return {"ok": True, "todo": reopened_todo}
        raise AssertionError(f"unexpected native_command: {argv}")

    monkeypatch.setattr(continuation, "native_command", fake_native)
    monkeypatch.setattr(continuation, "native_agent_todos", lambda *_args, **_kwargs: [reopened_todo])
    service = Mock()
    service.controller.registry_path = None
    service.controller._managed_continuation_checks = {}
    service.store.load_session.return_value = {"continue_goal": True, "continuation_reply_route": None}
    service.store.turn_for_client.return_value = None
    service.submit.return_value = ({"turn_id": "turn_reopened"}, True)
    actor = {
        "schema_version": "loopx_managed_session_actor_v0",
        "goal_id": "example",
        "agent_id": "employee",
        "session_id": "sess_deferred",
    }

    accepted = continuation.advance_idle_session(service, actor)
    assert accepted == {"turn_id": "turn_reopened"}
    update_calls = [argv for argv in calls if argv[:2] == ["todo", "update"]]
    assert update_calls == [[
        "todo", "update",
        "--goal-id", "example",
        "--todo-id", "todo_sched_001",
        "--agent-id", "employee",
        "--status", "open",
        "--clear-resume-when",
        "--reason", "resume_condition_satisfied:resume_at_abc123",
        "--update-expected-provider-revision", "sqlite:fixture:7",
    ]]
    assert service.submit.call_count == 1
    assert service.submit.call_args.kwargs["todo_id"] == "todo_sched_001"
    assert service.submit.call_args.kwargs["_automatic"] is True


@pytest.mark.parametrize("failure_mode", ["update_rejected", "update_raises", "still_successor_replan", "cycle_only"])
def test_advance_idle_session_deferred_successor_reopen_fails_closed(monkeypatch, failure_mode):
    calls: list[list[str]] = []

    def fake_native(_controller, argv, **_kwargs):
        calls.append(list(argv))
        if argv[:2] == ["quota", "should-run"]:
            if failure_mode == "cycle_only":
                return {
                    "should_run": True,
                    "effective_action": "successor_replan_required",
                    "selected_todo": None,
                    "agent_scope_frontier": {"action": "successor_replan_required", "dependency_cycle_candidates": [{"todo_id": "todo_a"}]},
                }
            return _ready_deferred_successor_guard()
        if argv[:2] == ["todo", "update"]:
            if failure_mode == "update_raises":
                raise ValueError("active lease blocks deferred reopen")
            if failure_mode == "update_rejected":
                return {"ok": False, "error": "conflict"}
            return {"ok": True}
        raise AssertionError(f"unexpected native_command: {argv}")

    monkeypatch.setattr(continuation, "native_command", fake_native)
    service = Mock()
    service.controller.registry_path = None
    service.controller._managed_continuation_checks = {}
    service.store.load_session.return_value = {"continue_goal": True, "continuation_reply_route": None}
    actor = {
        "schema_version": "loopx_managed_session_actor_v0",
        "goal_id": "example",
        "agent_id": "employee",
        "session_id": "sess_fail_closed",
    }

    assert continuation.advance_idle_session(service, actor) is None
    service.submit.assert_not_called()
    status = continuation.continuation_status(service.controller, {"session_id": "sess_fail_closed"})
    assert status["state"] == "blocked"
    assert status["action"] == "successor_replan_required"
    update_calls = [argv for argv in calls if argv[:2] == ["todo", "update"]]
    assert len(update_calls) == (0 if failure_mode == "cycle_only" else 1)


def test_advance_idle_session_rechecks_after_stale_deferred_reopen_revision_mismatch(monkeypatch):
    from loopx.capabilities.native_chat.steward_commands import NativeStewardCommandError

    calls: list[list[str]] = []
    guards = iter([
        _ready_deferred_successor_guard(provider_revision="sqlite:fixture:7"),
        {
            "should_run": False,
            "effective_action": "terminal_no_followup",
            "selected_todo": None,
            "automation_cadence_readback": {"eligibility": {"eligible_now": True}},
        },
    ])

    def fake_native(_controller, argv, **_kwargs):
        calls.append(list(argv))
        if argv[:2] == ["quota", "should-run"]:
            return next(guards)
        if argv[:2] == ["todo", "update"]:
            raise NativeStewardCommandError({
                "ok": False,
                "code": "provider_revision_mismatch",
                "error": "Current revision changed",
            })
        raise AssertionError(f"unexpected native_command: {argv}")

    monkeypatch.setattr(continuation, "native_command", fake_native)
    monkeypatch.setattr(continuation, "_submit_idle_replan", lambda *_a, **_kw: None)
    service = Mock()
    service.controller.registry_path = None
    service.controller._managed_continuation_checks = {}
    service.store.load_session.return_value = {"continue_goal": True, "continuation_reply_route": None}
    actor = {
        "schema_version": "loopx_managed_session_actor_v0",
        "goal_id": "example",
        "agent_id": "employee",
        "session_id": "sess_stale_cas",
    }

    assert continuation.advance_idle_session(service, actor) is None
    service.submit.assert_not_called()
    status = continuation.continuation_status(service.controller, {"session_id": "sess_stale_cas"})
    assert status["state"] == "waiting"
    assert [argv[:2] for argv in calls] == [
        ["quota", "should-run"],
        ["todo", "update"],
        ["quota", "should-run"],
    ]

def test_material_review_unknown_or_nonzero_effects_escalates_without_retry():
    import pytest

    page_ref = "sha256:" + "d" * 64
    base_op = "material-review." + hashlib.sha256(page_ref.encode()).hexdigest()[:40]
    unknown_effect_turns = [
        {
            "status": "completed",
            "completed_at": "2020-01-01T00:00:00Z",
            "response": {
                "native_loopx": {
                    "status": "failed",
                    "effects": {"host_invoked": True, "state_written": None, "quota_spent": False},
                }
            },
        },
        {
            "status": "completed",
            "completed_at": "2020-01-01T00:00:00Z",
            "response": {
                "native_loopx": {
                    "status": "failed",
                    "effects": {"state_written": True, "quota_spent": False},
                }
            },
        },
        {
            "status": "completed",
            "completed_at": "2020-01-01T00:00:00Z",
            "response": {"native_loopx": {"status": "failed", "effects": {}}},
        },
        {"status": "failed", "completed_at": "2020-01-01T00:00:00Z"},
    ]
    for failed_turn in unknown_effect_turns:
        class _Store:
            def turn_for_client(self, _sid, cid, _turn=failed_turn):
                return _turn if cid == "managed." + base_op else None

        with pytest.raises(continuation.MaterialReviewRecoveryExhaustedError) as exc_info:
            continuation._resolve_material_review_operation_id(_Store(), "s1", page_ref)
        assert exc_info.value.error_code == continuation.MATERIAL_REVIEW_UNKNOWN_EFFECTS_ERROR_CODE
        assert exc_info.value.page_ref == page_ref

    # Mid-recovery crash with unknown effects stops immediately instead of launching .recovery.2.
    zero_write_turn = {
        "status": "completed",
        "completed_at": "2020-01-01T00:00:00Z",
        "response": {
            "native_loopx": {
                "status": "failed",
                "effects": {"state_written": False, "quota_spent": False},
            }
        },
    }
    turns = {
        "managed." + base_op: zero_write_turn,
        f"managed.{base_op}.recovery": unknown_effect_turns[0],
    }

    class _MidRecoveryStore:
        def turn_for_client(self, _sid, cid):
            return turns.get(cid)

    with pytest.raises(continuation.MaterialReviewRecoveryExhaustedError) as mid_exc:
        continuation._resolve_material_review_operation_id(_MidRecoveryStore(), "s1", page_ref)
    assert mid_exc.value.error_code == continuation.MATERIAL_REVIEW_UNKNOWN_EFFECTS_ERROR_CODE

    # In-flight or cleanly committed turns must still return None without raising.
    for non_failed_turn in (
        {"status": "queued"},
        {"status": "running"},
        {"status": "completed", "response": {"native_loopx": {"status": "committed"}}},
    ):
        class _OkStore:
            def turn_for_client(self, _sid, cid, _turn=non_failed_turn):
                return _turn if cid == "managed." + base_op else None

        assert continuation._resolve_material_review_operation_id(_OkStore(), "s1", page_ref) is None


def test_submit_idle_replan_surfaces_idempotent_notice_on_unknown_effects_material_review_failure(
    monkeypatch,
    tmp_path,
):
    from types import SimpleNamespace

    import pytest

    from loopx.cli_commands import lark_inbox as lark_inbox_mod

    page_ref = "sha256:" + "e" * 64
    base_op = "material-review." + hashlib.sha256(page_ref.encode()).hexdigest()[:40]
    failed_turn = {
        "status": "completed",
        "completed_at": "2020-01-01T00:00:00Z",
        "response": {
            "native_loopx": {
                "status": "failed",
                "effects": {"host_invoked": True, "state_written": None, "quota_spent": False},
            }
        },
    }
    appended: list[dict[str, object]] = []
    submitted: list[dict[str, object]] = []

    class _Store:
        def load_session(self, _sid):
            return {"session_id": "s1"}

        def turn_for_client(self, _sid, cid):
            return failed_turn if cid == "managed." + base_op else None

        def messages(self, _sid):
            return list(appended)

        def append_message(self, _sid, **kwargs):
            appended.append(kwargs)

    class _Service:
        store = _Store()
        controller = SimpleNamespace(registry_path=tmp_path / "registry.json", coordination_runtime_root=tmp_path)

        def submit(self, session_id, **kwargs):
            submitted.append({"session_id": session_id, **kwargs})
            return {"turn_id": "t-new"}, True

    monkeypatch.setattr(
        continuation,
        "_should_run_guard",
        lambda *_a, **_kw: {
            "should_run": True,
            "effective_action": "operator_inbox_material_review_due",
            "automation_cadence_readback": {"eligibility": {"eligible_now": True}},
            "work_lane_contract": {"material_review_page_ref": page_ref, "drain_limit": 12},
        },
    )
    monkeypatch.setattr(continuation, "native_goal_source", lambda *_a, **_kw: (tmp_path / "registry.json", tmp_path))
    monkeypatch.setattr(
        lark_inbox_mod,
        "capture_material_review_work_lane",
        lambda **_kw: {
            "page": {"items": [{"message_id": "om_done_1"}, {"message_id": "om_todo_2"}]},
            "unacked": [{"message_id": "om_done_1", "receipt_kind": "material_review"}],
        },
    )
    actor = {"goal_id": "g1", "agent_id": "worker", "session_id": "s1"}

    with pytest.raises(continuation.MaterialReviewRecoveryExhaustedError) as first_exc:
        continuation._submit_idle_replan(_Service(), actor)
    assert first_exc.value.error_code == continuation.MATERIAL_REVIEW_UNKNOWN_EFFECTS_ERROR_CODE
    assert first_exc.value.recovery_message_id == continuation._material_review_recovery_notice_id(page_ref)
    assert submitted == []
    assert len(appended) == 1
    notice_text = str(appended[0]["text"])
    assert continuation.MATERIAL_REVIEW_UNKNOWN_EFFECTS_ERROR_CODE in notice_text
    assert "unknown or non-zero effects" in notice_text
    assert "om_done_1 (material_review)" in notice_text
    assert "Remaining unreviewed message IDs on original page (review before ACK): om_todo_2" in notice_text
    assert f"--limit 12 --expect-material-page {page_ref}" in notice_text
    assert "loopx lark-inbox ack --goal-id g1 --agent-id worker --message-id om_done_1 --execute" in notice_text

    # Repeated idle check stays idempotent: still raises, still 0 duplicate turns, still 1 notice.
    with pytest.raises(continuation.MaterialReviewRecoveryExhaustedError) as second_exc:
        continuation._submit_idle_replan(_Service(), actor)
    assert second_exc.value.error_code == continuation.MATERIAL_REVIEW_UNKNOWN_EFFECTS_ERROR_CODE
    assert submitted == []
    assert len(appended) == 1

    # Once the operator advances the page_ref, automatic submission resumes cleanly on the new page.
    next_page_ref = "sha256:" + "f" * 64
    monkeypatch.setattr(
        continuation,
        "_should_run_guard",
        lambda *_a, **_kw: {
            "should_run": True,
            "effective_action": "operator_inbox_material_review_due",
            "automation_cadence_readback": {"eligibility": {"eligible_now": True}},
            "work_lane_contract": {"material_review_page_ref": next_page_ref, "drain_limit": 12},
        },
    )
    resumed = continuation._submit_idle_replan(_Service(), actor)
    assert resumed == {"turn_id": "t-new"}
    assert len(submitted) == 1
    assert submitted[0]["_material_review_page_ref"] == next_page_ref


def test_needs_settlement_journal_includes_zero_spend_validated_progress() -> None:
    from loopx.capabilities.native_chat.managed_retry import needs_settlement_journal

    assert needs_settlement_journal({"result_kind": "repair_required", "quota_slot_spend_count": 1}) is True
    assert needs_settlement_journal({"result_kind": "replan_required", "quota_slot_spend_count": 0}) is True
    assert needs_settlement_journal({"result_kind": "validated_progress", "quota_slot_spend_count": 0}) is True
    assert needs_settlement_journal({"result_kind": "validated_progress", "quota_slot_spend_count": 1}) is False
    assert needs_settlement_journal({"result_kind": "validated_completion", "quota_slot_spend_count": 0}) is False


def test_bound_continuation_decision_reuses_per_call_snapshot_cache_without_mutation(
    tmp_path, monkeypatch
) -> None:
    from types import SimpleNamespace
    import loopx.cli_commands.quota_context as quota_context_mod
    import loopx.control_plane.quota.live_decision as live_decision_mod
    import loopx.status as status_mod

    collect_calls = 0
    admission_calls = 0
    observed_status_ids: list[int] = []

    def fake_collect_status(**_kwargs):
        nonlocal collect_calls
        collect_calls += 1
        return {"goals": [{"id": "g1", "runs": []}]}

    def fake_live_admission_inputs(**_kwargs):
        nonlocal admission_calls
        admission_calls += 1
        return {"reuse_fresh_canonical_snapshot": False}

    def fake_build_decision(status, **kwargs):
        observed_status_ids.append(id(status))
        # Mutate the passed status dict to ensure callers get an isolated copy.
        status["goals"][0]["runs"].append(kwargs["requested_action_todo_id"])
        return {
            "should_run": True,
            "requested_action_todo_id": kwargs["requested_action_todo_id"],
            "turn_instance_id": kwargs["turn_instance_id"],
            "seen_runs": list(status["goals"][0]["runs"]),
        }

    monkeypatch.setattr(status_mod, "collect_status", fake_collect_status)
    monkeypatch.setattr(quota_context_mod, "live_admission_inputs", fake_live_admission_inputs)
    monkeypatch.setattr(live_decision_mod, "build_live_quota_should_run_decision", fake_build_decision)
    monkeypatch.setattr(
        continuation,
        "native_goal_source",
        lambda _ctrl, _goal: (tmp_path / "registry.json", tmp_path),
    )

    controller = SimpleNamespace(registry_path=tmp_path / "registry.json", coordination_runtime_root=tmp_path)
    actor = {"goal_id": "g1", "agent_id": "worker", "session_id": "s1"}
    session = {"session_id": "s1", "agent_id": "codex", "adapter_kind": "codex_app_server"}
    snapshots: continuation._BoundDecisionSnapshotCache = {}

    first = continuation._bound_continuation_decision(
        controller,
        actor=actor,
        session=session,
        todo_id="todo-1",
        turn_instance_id="managed-session.t1",
        allowed_reply_routes=(),
        snapshot_cache=snapshots,
    )
    second = continuation._bound_continuation_decision(
        controller,
        actor=actor,
        session=session,
        todo_id="todo-2",
        turn_instance_id="managed-session.t2",
        allowed_reply_routes=(),
        snapshot_cache=snapshots,
    )
    assert collect_calls == 1
    assert admission_calls == 1
    assert first is not None and first["seen_runs"] == ["todo-1"]
    assert second is not None and second["seen_runs"] == ["todo-2"]
    assert observed_status_ids[0] != observed_status_ids[1]


def test_advance_idle_session_aborts_promptly_when_cancelled(tmp_path, monkeypatch) -> None:
    from types import SimpleNamespace

    submitted: list[dict[str, object]] = []
    resolve_calls = 0

    class _Store:
        def load_session(self, _sid):
            return {"session_id": "s1", "continue_goal": True}

    class _Service:
        store = _Store()
        controller = SimpleNamespace(
            registry_path=tmp_path / "registry.json",
            coordination_runtime_root=tmp_path,
            _managed_continuation_checks={},
        )

        def submit(self, session_id, **kwargs):
            submitted.append({"session_id": session_id, **kwargs})
            return {"turn_id": "t-new"}, True

    guard = {
        "should_run": True,
        "effective_action": "normal_run",
        "automation_cadence_readback": {"eligibility": {"eligible_now": True}},
        "selected_todo": {
            "todo_id": "todo-1",
            "task_class": "advancement_task",
            "claimed_by": "worker",
        },
    }
    monkeypatch.setattr(continuation, "check_continuation", lambda *_a, **_kw: (actor, guard))
    monkeypatch.setattr(continuation, "cold_writer_busy", lambda *_a, **_kw: False)
    monkeypatch.setattr(
        continuation,
        "native_agent_todos",
        lambda *_a, **_kw: [
            {"todo_id": "todo-1", "task_class": "advancement_task", "status": "open", "claimed_by": "worker"},
        ],
    )
    monkeypatch.setattr(
        continuation,
        "_candidates",
        lambda rows, *_a, **_kw: {row["todo_id"]: row for row in rows},
    )
    monkeypatch.setattr(continuation, "recent_automatic_turns", lambda *_a, **_kw: [])
    monkeypatch.setattr(continuation, "held_choice_ids", lambda *_a, **_kw: set())
    monkeypatch.setattr(continuation, "settle_displaced_progress", lambda *_a, **_kw: False, raising=False)
    monkeypatch.setattr(
        continuation,
        "_resolve_managed_advancement_operation_id",
        lambda *_a, **_kw: (_ for _ in ()).throw(AssertionError("should not resolve after cancellation")),
    )

    import loopx.capabilities.native_chat.managed_history as mh
    import loopx.capabilities.native_chat.managed_progress as mp
    import loopx.capabilities.native_chat.managed_route as mr

    monkeypatch.setattr(mh, "managed_history", lambda *_a, **_kw: SimpleNamespace(attempt_count=0))
    monkeypatch.setattr(mp, "settle_displaced_progress", lambda *_a, **_kw: False)
    monkeypatch.setattr(mr, "persisted_revisions", lambda _s, _c, _a, revs, **_kw: dict(revs))

    actor = {"goal_id": "g1", "agent_id": "worker", "session_id": "s1"}
    result = continuation.advance_idle_session(_Service(), actor, cancelled=lambda: True)
    assert result is None
    assert submitted == []
    assert resolve_calls == 0


def test_host_failure_stop_marks_wait_and_admits_pending_delegation_replan(tmp_path, monkeypatch) -> None:
    from types import SimpleNamespace
    from loopx.chat.store import ChatSessionStore
    import loopx.capabilities.native_chat.managed_progress as mp
    import loopx.capabilities.native_chat.managed_route as mr
    import loopx.control_plane.quota.live_decision_turn_reads as ldtr

    todo_id = "todo_" + "1" * 24
    todo = {
        "todo_id": todo_id,
        "task_class": "advancement_task",
        "status": "open",
        "claimed_by": "worker",
        "priority": "P1",
        "content_revision": "crev-1",
        "action_kind": "implement",
        "text": "Investigate issue",
    }
    base_op = continuation.advancement_turn_id(todo)

    def _make_env(subdir: str, native_payload: dict[str, object]):
        store = ChatSessionStore(tmp_path / subdir)
        created = store.create_session(
            goal_id="g1",
            agent_id="codex",
            adapter_kind="codex_app_server",
            upstream_thread_id="t-1",
            executor_endpoint_id="codex",
            session_mode="managed_runtime",
            managed_agent_id="worker",
            managed_workspace_path=str(tmp_path),
            channel_id="agent.worker",
        )
        sid = created["session_id"]
        actor = {
            "schema_version": "loopx_managed_session_actor_v0",
            "goal_id": "g1",
            "agent_id": "worker",
            "session_id": sid,
        }
        accepted = store.accept_managed_turn(
            sid,
            client_turn_id=f"managed.{base_op}",
            message="advance",
            display_message="advance",
            origin="native_loopx",
            loopx_execution=True,
            loopx_request={"operation": "native_turn", "todo_id": todo_id, "actor": actor},
            automatic_continuation=True,
        )
        store.update_turn(
            sid,
            accepted.turn["turn_id"],
            status="completed",
            completed_at="2026-12-25T10:05:00Z",
            response={"native_loopx": native_payload},
        )
        store.update_session(sid, active_turn_id=None, continue_goal=True, last_activity_at="2026-12-25T10:05:00Z")
        return store, actor

    valid_host_failure = {
        "ok": False,
        "status": "failed",
        "result_kind": "host_failure",
        "error_code": "host_gate",
        "host_failure": {"kind": "executor_timeout", "retryable": True, "attempt": 1},
        "receipt": {"lineage": {"goal_id": "g1", "agent_id": "worker", "todo_id": todo_id}},
    }

    # 1. Positive unit check: lineage-verified non-quota host_failure invokes on_wait while still returning None (no replay).
    pos_store, pos_actor = _make_env("pos", valid_host_failure)
    waits: list[tuple[bool, int | None]] = []
    op = continuation._resolve_managed_advancement_operation_id(
        pos_store,
        pos_actor,
        todo,
        revision=base_op,
        on_wait=lambda ro, dl: waits.append((ro, dl)),
    )
    assert op is None
    assert waits == [(False, None)]

    # 2. Fail-closed negative controls: quota_exhausted, foreign lineage, missing receipt, and non-host_failure never call on_wait.
    for idx, bad_payload in enumerate((
        {
            **valid_host_failure,
            "error_code": "quota_exhausted",
            "host_failure": {"kind": "quota_exhausted", "retryable": False, "attempt": 1},
        },
        {
            **valid_host_failure,
            "receipt": {"lineage": {"goal_id": "g1", "agent_id": "other-agent", "todo_id": todo_id}},
        },
        {
            **valid_host_failure,
            "receipt": {"lineage": {"goal_id": "g1", "agent_id": "worker", "todo_id": "other-todo"}},
        },
        {
            **valid_host_failure,
            "receipt": None,
        },
        {
            "ok": False,
            "status": "failed",
            "result_kind": "validation_failed",
            "receipt": {"lineage": {"goal_id": "g1", "agent_id": "worker", "todo_id": todo_id}},
        },
    )):
        neg_store, neg_actor = _make_env(f"neg_{idx}", bad_payload)
        bad_waits: list[tuple[bool, int | None]] = []
        bad_op = continuation._resolve_managed_advancement_operation_id(
            neg_store,
            neg_actor,
            todo,
            revision=base_op,
            on_wait=lambda ro, dl: bad_waits.append((ro, dl)),
        )
        assert bad_op is None
        assert bad_waits == []

    # 3. End-to-end advance_idle_session: wakes on pending peer delegation after host_failure without replaying the Todo.
    controller = SimpleNamespace(_managed_continuation_checks={})
    service = SimpleNamespace(store=pos_store, controller=controller)
    guard = {
        "decision": "run",
        "should_run": True,
        "effective_action": "normal_run",
        "goal_boundary": {},
        "selected_todo": {"todo_id": todo_id, "task_class": "advancement_task", "claimed_by": "worker"},
        "automation_cadence_readback": {"eligibility": {"eligible_now": True}},
    }

    monkeypatch.setattr(mp, "settle_idle_progress", lambda *_a, **_kw: False)
    monkeypatch.setattr(mp, "settle_displaced_progress", lambda *_a, **_kw: False)
    monkeypatch.setattr(continuation, "check_continuation", lambda _svc, act, *_a, **_kw: (act, guard))
    monkeypatch.setattr(continuation, "cold_writer_busy", lambda *_a, **_kw: False)
    monkeypatch.setattr(continuation, "native_agent_todos", lambda *_a, **_kw: [dict(todo)])
    monkeypatch.setattr(continuation, "recent_automatic_turns", lambda *_a, **_kw: [])
    monkeypatch.setattr(mr, "persisted_revisions", lambda _s, _c, _a, revs, **_kw: dict(revs))
    monkeypatch.setattr(continuation, "held_choice_ids", lambda *_a, **_kw: set())
    monkeypatch.setattr(continuation, "recovery_probe", lambda *_a, **_kw: None)
    monkeypatch.setattr(continuation, "quota_recovery_probe", lambda *_a, **_kw: None)
    monkeypatch.setattr(continuation, "_bound_continuation_decision", lambda *_a, **_kw: None)
    monkeypatch.setattr(continuation, "material_review", lambda *_a, **_kw: None, raising=False)

    submitted: list[dict[str, object]] = []
    monkeypatch.setattr(
        continuation,
        "_submit_idle_replan",
        lambda _svc, _act, *, observed=None, evidence=None: submitted.append(
            {"observed": observed, "evidence": evidence}
        )
        or {"turn_id": "t_delegation_replan"},
    )

    monkeypatch.setattr(ldtr, "pending_delegation_revision", lambda *_a, **_kw: None)
    assert continuation.advance_idle_session(service, dict(pos_actor)) is None
    assert submitted == []

    monkeypatch.setattr(ldtr, "pending_delegation_revision", lambda *_a, **_kw: "req-12425:1")
    woken = continuation.advance_idle_session(service, dict(pos_actor))
    assert woken == {"turn_id": "t_delegation_replan"}
    assert len(submitted) == 1
    assert submitted[0]["observed"] == "2026-12-25T10:05:00Z"
    evidence = submitted[0]["evidence"]
    assert isinstance(evidence, dict) and evidence["frontier_revision"] == "req-12425:1"
    assert isinstance(evidence.get("held_advancement_digest"), str) and evidence["held_advancement_digest"]


def test_committed_replan_retaining_todo_unlocks_post_host_failure_advancement_slot(tmp_path, monkeypatch) -> None:
    from types import SimpleNamespace
    from loopx.chat.store import ChatSessionStore
    import loopx.capabilities.native_chat.managed_route as mr

    todo_id = "todo_" + "2" * 24
    other_todo_id = "todo_" + "3" * 24
    todo = {
        "todo_id": todo_id,
        "task_class": "advancement_task",
        "status": "open",
        "claimed_by": "worker",
        "priority": "P2",
        "content_revision": "crev-2",
        "action_kind": "implement",
        "text": "Continue tracked work",
    }
    base_op = continuation.advancement_turn_id(todo)
    store = ChatSessionStore(tmp_path / "post_replan")
    created = store.create_session(
        goal_id="g1",
        agent_id="codex",
        adapter_kind="codex_app_server",
        upstream_thread_id="t-2",
        executor_endpoint_id="codex",
        session_mode="managed_runtime",
        managed_agent_id="worker",
        managed_workspace_path=str(tmp_path),
        channel_id="agent.worker",
    )
    sid = created["session_id"]
    actor = {
        "schema_version": "loopx_managed_session_actor_v0",
        "goal_id": "g1",
        "agent_id": "worker",
        "session_id": sid,
    }
    failed0 = store.accept_managed_turn(
        sid,
        client_turn_id=f"managed.{base_op}",
        message="advance",
        display_message="advance",
        origin="native_loopx",
        loopx_execution=True,
        loopx_request={
            "operation": "native_turn",
            "actor": actor,
            "todo_id": todo_id,
            "work_kind": "native_turn",
            "turn_instance_id": f"managed-session.{base_op}",
        },
        automatic_continuation=True,
    ).turn
    store.update_turn(
        sid,
        failed0["turn_id"],
        status="completed",
        completed_at="2026-12-25T22:26:20Z",
        response={
            "native_loopx": {
                "ok": False,
                "status": "failed",
                "result_kind": "host_failure",
                "error_code": "provider_overloaded",
                "receipt": {"lineage": {"goal_id": "g1", "agent_id": "worker", "todo_id": todo_id}},
            }
        },
    )
    store.release_active_turn(sid, failed0["turn_id"], last_activity_at="2026-12-25T22:26:20Z", last_error_code=None)

    controller = SimpleNamespace(_managed_continuation_checks={})
    wake_other = {
        "decision": "run",
        "should_run": True,
        "effective_action": "normal_run",
        "selected_todo": {"todo_id": other_todo_id, "task_class": "advancement_task", "claimed_by": "worker"},
    }
    recheck_calls: list[tuple[str, str]] = []

    def _decision_for(tid: str, turn_id: str) -> dict[str, object]:
        recheck_calls.append((tid, turn_id))
        return {
            "ok": True,
            "goal_id": "g1",
            "agent_id": "worker",
            "agent_identity": {"agent_id": "worker"},
            "decision": "run",
            "should_run": True,
            "effective_action": "normal_run",
            "state": "eligible",
            "recommended_action": "Advance.",
            "normal_delivery_allowed": True,
            "open_count": 0,
            "action_required": False,
            "selected_todo": {
                "todo_id": tid,
                "task_class": "advancement_task",
                "claimed_by": "worker",
                "status": "open",
                "text": "Advance.",
            },
            "interaction_contract": {
                "schema_version": "loopx_interaction_contract_v0",
                "mode": "normal_run",
                "user_channel": {"action_required": False, "notify": "DONT_NOTIFY"},
                "agent_channel": {"must_attempt": True, "delivery_allowed": True, "quiet_noop_allowed": False},
                "cli_channel": {"spend_after_validation": True, "turn_binding_required": False},
            },
        }

    # 1. Without a post-failure committed replan: stays fail-closed (returns None, marks wait).
    monkeypatch.setattr(mr, "reviewed_after_wait", lambda *_a, **_kw: False)
    waits: list[tuple[bool, int | None]] = []
    assert continuation._resolve_managed_advancement_operation_id(
        store, actor, todo, revision=base_op,
        on_wait=lambda ro, dl: waits.append((ro, dl)),
        decision_builder=lambda turn_id: _decision_for(todo_id, turn_id),
        controller=controller, wake_decision=wake_other,
    ) is None
    assert waits == [(False, None)]
    assert recheck_calls == []

    # 2. After a committed replan retaining todo_id: rechecks todo_id and admits .progress.1.
    monkeypatch.setattr(mr, "reviewed_after_wait", lambda _s, _c, _a, _i, turn, tid, *, before_turn=None: (
        turn["turn_id"] == failed0["turn_id"] and tid == todo_id
    ))
    next_op = continuation._resolve_managed_advancement_operation_id(
        store, actor, todo, revision=base_op,
        decision_builder=lambda turn_id: _decision_for(todo_id, turn_id),
        controller=controller, wake_decision=wake_other,
    )
    assert next_op == f"{base_op}.progress.1"
    assert recheck_calls == [(todo_id, f"managed-session.{base_op}.progress.1")]

    # 3. Negative control: if decision_for declines (should_run=False), still fails closed.
    assert continuation._resolve_managed_advancement_operation_id(
        store, actor, todo, revision=base_op,
        decision_builder=lambda _turn_id: {"should_run": False, "selected_todo": {"todo_id": todo_id}},
        controller=controller, wake_decision=wake_other,
    ) is None

    # 4. If .progress.1 also fails with host_failure without a second replan: fails closed.
    failed1 = store.accept_managed_turn(
        sid,
        client_turn_id=f"managed.{base_op}.progress.1",
        message="advance",
        display_message="advance",
        origin="native_loopx",
        loopx_execution=True,
        loopx_request={
            "operation": "native_turn",
            "actor": actor,
            "todo_id": todo_id,
            "work_kind": "native_turn",
            "turn_instance_id": f"managed-session.{base_op}.progress.1",
        },
        automatic_continuation=True,
    ).turn
    store.update_turn(
        sid,
        failed1["turn_id"],
        status="completed",
        completed_at="2026-12-25T23:35:00Z",
        response={
            "native_loopx": {
                "ok": False,
                "status": "failed",
                "result_kind": "host_failure",
                "error_code": "provider_overloaded",
                "receipt": {"lineage": {"goal_id": "g1", "agent_id": "worker", "todo_id": todo_id}},
            }
        },
    )
    store.release_active_turn(sid, failed1["turn_id"], last_activity_at="2026-12-25T23:35:00Z", last_error_code=None)
    waits2: list[tuple[bool, int | None]] = []
    assert continuation._resolve_managed_advancement_operation_id(
        store, actor, todo, revision=base_op,
        on_wait=lambda ro, dl: waits2.append((ro, dl)),
        decision_builder=lambda turn_id: _decision_for(todo_id, turn_id),
        controller=controller, wake_decision=wake_other,
    ) is None
    assert waits2 == [(False, None)]

    # 5. Once .progress.1 succeeds (validated_progress), slot 0 is skipped and .progress.2 is admitted.
    store.update_turn(
        sid,
        failed1["turn_id"],
        response={
            "native_loopx": _qualified_progress_execution(
                goal_id="g1",
                agent_id="worker",
                todo_id=todo_id,
                effect_id=f"g1:worker:{todo_id}:managed-session.{base_op}.progress.1",
            )
        },
    )
    op2 = continuation._resolve_managed_advancement_operation_id(
        store, actor, todo, revision=base_op,
        decision_builder=lambda turn_id: _decision_for(todo_id, turn_id),
        controller=controller, wake_decision=wake_other,
    )
    assert op2 == f"{base_op}.progress.2"
