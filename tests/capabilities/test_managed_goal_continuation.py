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
    monkeypatch.setattr(continuation, "native_agent_todos", lambda *_: [primary, summary_blocked, dep_blocked])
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
            "refresh-state", "--goal-id", "g1", "--agent-id", "worker",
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
            "refresh-state", "--goal-id", "g1", "--agent-id", "worker-race",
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


def test_final_automatic_progress_is_distinct_from_an_empty_queue(monkeypatch):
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
    limit = continuation.DEFAULT_BOUNDED_PROGRESS_MAX_TURNS
    for choice in (False, True):
        if choice:
            rows.append({**task, "todo_id": "todo_2"})
        # The neutral choice can settle a different Todo from the one suggested by quota.
        selected = rows[-1]["todo_id"]
        success = _qualified_progress_execution(todo_id=selected)

        def previous(session, client):
            assert session == actor["session_id"]
            if choice and not client.startswith("managed.advancement.choice."):
                return None
            return {"status": "completed", "response": {"native_loopx": success}}

        service.store.turn_for_client.side_effect = previous
        assert continuation.advance_idle_session(service, actor) is None
        observed = continuation.continuation_status(service.controller, actor)
        assert observed["state"] == "turn_limit" and observed["max_turns"] == limit
        assert "todo_id" not in observed
        running = continuation.continuation_status(service.controller, {**actor, "active_turn_id": "live"})
        assert running["state"] == "running" and "max_turns" not in running
        for invalid in ({"agent_id": "foreign"}, {"goal_id": "foreign"}, {"todo_id": "other"},
                        {"include_settlement": False}, {"scheduler_completed": False}):
            success = _qualified_progress_execution(**{"todo_id": selected, **invalid})
            assert continuation.advance_idle_session(service, actor) is None
            assert continuation.continuation_status(service.controller, actor)["state"] != "turn_limit"
    service.submit.assert_not_called()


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
        lambda **kwargs: 1 if (kwargs.get("quota_decision") or {}).get("effective_action") == "normal_run" else None,
    )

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
