"""Original Chat + native kernel + File/SQLite; only the model/provider are synthetic."""
import contextlib
import hashlib
import io
import json
import sys
from pathlib import Path

import pytest

from test_native_steward_managed_mode import original, storage
from test_native_steward_private import steward as steward_fixture, finish
from loopx.entrypoint import main
from loopx.capabilities.native_chat.steward_turn import StewardTurnHost
from tests.control_plane.canonical_authority_fixture import isolate_sqlite_runtime


# Canonical stopped activation; the retired ``status: stopped`` field is now a
# registry protocol error that only the explicit upgrade decoder may consume.
STOPPED_ACTIVATION = {"schema_version": "loopx_goal_activation_v1", "state": "stopped",
                      "updated_at": "2026-01-01T00:00:00Z", "reason": "fixture stop"}

steward = steward_fixture


def managed_fixture(steward, tmp_path, monkeypatch, provider="file", *, validator=True,
                    validation_argv=None, legacy_command=None):
    isolate_sqlite_runtime(tmp_path, monkeypatch)
    sid, managed = original(steward)
    storage(steward[1], provider)
    binding = steward[4]
    plan = managed.prepare(binding["binding_id"], session_id=sid)["plan"]
    actor = managed.prepare(binding["binding_id"], session_id=sid,
        expected_plan_id=plan["plan_id"], execute=True)["actor"]
    store, runtime, _, _, _, capture, _ = steward
    from loopx.agent_registry import load_goal_from_registry
    from loopx.capabilities.native_chat.steward_managed_mode import ManagedSessionTurn
    goal = load_goal_from_registry(runtime.registry_path, actor["goal_id"])
    workspace = Path(goal["repo"])
    session, _ = runtime.open_session(goal_id=actor["goal_id"], agent_id="codex", work_dir=workspace,
        objective="Observe the original task", channel_id=f"goal.{actor['goal_id']}", mode="new",
        managed_agent_id=actor["agent_id"])
    turn, _ = runtime.submit_turn(session_id=session["session_id"], client_turn_id="original-question",
        message="Inspect this source and retain our original conversation.", work_dir=workspace, objective="Observe the original task")
    assert finish(runtime, turn)["status"] == "completed"
    observation = workspace / "managed-source.txt"
    observation.write_text("ready")
    declaration = validation_argv or [sys.executable, "-c", "from pathlib import Path; assert Path('managed-source.txt').read_text() == 'ready'"]
    added = cli(runtime, "todo", "add", "--goal-id", actor["goal_id"], "--role", "agent",
        "--text", "Validate the readiness source before completing this task.", "--claimed-by", actor["agent_id"],
        "--action-kind", "validate", "--continuation-policy", "same_agent_non_delivery",
        *(["--validation-command", legacy_command] if legacy_command else
          ["--validation-command-json", json.dumps(declaration)] if validator else []), "--execute")
    fake = Path(runtime.codex_bin)
    candidate = {"result_kind": "validated_completion", "classification": "implementation",
        "summary": "The synthetic readiness source is ready.", "next_action": "Continue the original authorized work.",
        "delivery_batch_scale": "implementation", "delivery_outcome": "outcome_progress",
        "vision_unchanged_reason": "The original task remains the current route.",
        "work_evidence": ["managed-source.txt contains the original readiness signal"],
        "validation_evidence": ["The task's independent validator checks the original readiness condition"]}
    source = fake.read_text().replace('"message": "Runtime response."', '"message": ' + repr(json.dumps(candidate)))
    fake.write_text(source)
    runtime.adapters.pop(session["session_id"]).close_session()
    return ManagedSessionTurn(runtime), session, actor, added["todo_id"], observation, capture


def configure_native_goal_check(runtime, actor, todo_id, observation, *, bindings=True, reject=False):
    """Use the local owner in the isolated fixture, before any output check."""
    from loopx.control_plane.goals.acceptance import (
        configure_goal_acceptance, inspect_goal_acceptance,
    )
    checker = observation.parent / "goal-check.py"
    checker.write_text(
        "from pathlib import Path\n"
        "assert Path('managed-source.txt').read_text() == 'ready'\n"
        + ("raise SystemExit(1)\n" if reject else "")
    )
    document = {"scope": {"kind": "selected_work", "todo_ids": [todo_id]},
        "objective": "Check the original readiness source", "non_goals": [],
        "criteria": [{"id": "readiness", "description": "The source is ready",
            "validation_argv": [sys.executable, "goal-check.py"],
            "validation_timeout_seconds": 5,
            "validation_files": [{"path": "goal-check.py",
                "sha256": hashlib.sha256(checker.read_bytes()).hexdigest()}]}],
        "bindings": [{"todo_id": todo_id, "criterion_ids": ["readiness"]}] if bindings else []}
    basis = inspect_goal_acceptance(registry_path=runtime.registry_path,
        runtime_root=str(runtime.coordination_runtime_root), goal_id=actor["goal_id"])
    configured = configure_goal_acceptance(registry_path=runtime.registry_path,
        runtime_root=str(runtime.coordination_runtime_root), goal_id=actor["goal_id"],
        expected_provider_revision=basis["provider_revision"], document=document, execute=True)
    assert configured["status"] == "applied", configured
    return checker, document


@pytest.mark.parametrize("provider", ["file", "sqlite"])
@pytest.mark.parametrize("todo_check", [False, True], ids=["goal-only", "combined"])
def test_native_task_consumes_owner_goal_checks(steward, tmp_path, monkeypatch, provider, todo_check):
    service, session, actor, todo_id, observation, capture = managed_fixture(
        steward, tmp_path, monkeypatch, provider, validator=todo_check)
    store, runtime, *_ = steward
    configure_native_goal_check(runtime, actor, todo_id, observation)
    before = capture.read_bytes()
    accepted, created = service.submit(session["session_id"], agent_id=actor["agent_id"],
        operation_id="owner-goal-check", todo_id=todo_id)
    assert created
    completed = finish(runtime, accepted)
    result = completed["response"]["native_loopx"]
    assert result["status"] == "committed", json.dumps(result)
    assert result["effects"]["host_invoked"] and result["effects"]["quota_spent"]
    assert result["validation"]["status"] == "passed"
    calls = [json.loads(line) for line in capture.read_bytes()[len(before):].splitlines()]
    assert len([row for row in calls if row["method"] == "turn/start"]) == 1
    assert store.load_session(session["session_id"])["upstream_thread_id"] == session["upstream_thread_id"]
    current = capture.read_bytes()
    assert not service.submit(session["session_id"], agent_id=actor["agent_id"],
        operation_id="owner-goal-check", todo_id=todo_id)[1]
    assert capture.read_bytes() == current


@pytest.mark.parametrize("provider", ["file", "sqlite"])
@pytest.mark.parametrize("approved", [True, False], ids=["accepted", "rejected"])
def test_managed_app_attempt_usage_survives_independent_validation(steward, tmp_path, monkeypatch, provider, approved):
    from loopx.capabilities.native_chat.codex_adapter import CodexAppServerAdapter

    service, session, actor, todo_id, observation, capture = managed_fixture(steward, tmp_path, monkeypatch, provider)
    _, runtime, *_ = steward
    if not approved:
        observation.write_text("The independent readiness check must fail.")
    start = CodexAppServerAdapter.start_native_task_turn
    measured = {"input_tokens": 73, "cache_tokens": 12, "output_tokens": 7, "model": "fixture"}

    def fixture_usage(adapter, message, sink, policy, *, on_usage_observed):
        result = start(adapter, message, sink, policy)
        on_usage_observed(measured)
        return result

    monkeypatch.setattr(CodexAppServerAdapter, "start_native_task_turn", fixture_usage)
    accepted, _ = service.submit(session["session_id"], agent_id=actor["agent_id"], operation_id="usage", todo_id=todo_id)
    result = finish(runtime, accepted)["response"]["native_loopx"]
    assert result["status"] == ("committed" if approved else "failed")
    assert result["effects"]["quota_spent"] is approved
    turn_key = result["resume_turn_key"]

    def inspect_usage():
        return cli(runtime, "turn", "inspect-journal", "--goal-id", actor["goal_id"],
                   "--agent-id", actor["agent_id"], "--turn-key", turn_key)["host_attempt_usage"]

    expected = {"recorded_attempts": 1, "unobserved_attempts": 0, "measurements": [{
        "attempt": 1, "usage": {**measured, "schema_version": "run_usage_v0", "measurement_kind": "absolute",
            "provider": "codex", "source_snapshot_id": f"{turn_key}:host-attempt:1"},
    }]}
    assert inspect_usage() == expected
    original_calls = capture.read_bytes()
    assert not service.submit(session["session_id"], agent_id=actor["agent_id"], operation_id="usage", todo_id=todo_id)[1]
    assert inspect_usage() == expected and capture.read_bytes() == original_calls


@pytest.mark.parametrize("fault", ["unbound", "changed-checker", "corrupt-required"])
def test_native_goal_checks_cannot_bypass_unavailable_sources(steward, tmp_path, monkeypatch, fault):
    service, session, actor, todo_id, observation, capture = managed_fixture(steward, tmp_path, monkeypatch)
    runtime = steward[1]
    checker, _ = configure_native_goal_check(runtime, actor, todo_id, observation, bindings=fault != "unbound")
    if fault == "changed-checker":
        checker.write_text("raise SystemExit(0)\n")
    elif fault == "corrupt-required":
        from loopx.control_plane.todos.completion_validation_store import completion_validation_declaration_path
        todo = cli(runtime, "todo", "list", "--goal-id", actor["goal_id"], "--todo-id", todo_id)["todo"]
        sidecar = completion_validation_declaration_path(runtime_root=runtime.coordination_runtime_root,
            goal_id=actor["goal_id"], todo_id=todo_id)
        blob = sidecar.parent / "blobs" / (todo["completion_validation_sha256"] + ".json")
        # The selected immutable source is corrupt. A valid projected/sidecar
        # declaration cannot make that selected source trustworthy again.
        blob.write_text("{}")
    before = capture.read_bytes()
    accepted, _ = service.submit(session["session_id"], agent_id=actor["agent_id"],
        operation_id="unavailable-owner-check", todo_id=todo_id)
    completed = finish(runtime, accepted)
    native = (completed.get("response") or {}).get("native_loopx")
    if native is None:
        assert fault == "unbound" and completed["status"] == "failed", json.dumps(completed)
        assert completed["error_code"] == "runtime_error", completed
    else:
        assert native["status"] in {"failed", "stopped"}, native
        assert not native["effects"]["state_written"] and not native["effects"]["quota_spent"]
    current = cli(runtime, "todo", "list", "--goal-id", actor["goal_id"], "--todo-id", todo_id)["todo"]
    assert current["status"] == "open" and not current["done"]
    calls = [json.loads(line) for line in capture.read_bytes()[len(before):].splitlines()]
    assert not [row for row in calls if row["method"] == "turn/start"]


@pytest.mark.parametrize("goal_checks", [False, True], ids=["todo-only", "combined"])
def test_native_legacy_command_keeps_argv_unavailable_boundary(steward, tmp_path, monkeypatch, goal_checks):
    service, session, actor, todo_id, observation, capture = managed_fixture(
        steward, tmp_path, monkeypatch, legacy_command="legacy-checker")
    runtime = steward[1]
    if goal_checks:
        configure_native_goal_check(runtime, actor, todo_id, observation)
    before = capture.read_bytes()
    accepted, _ = service.submit(session["session_id"], agent_id=actor["agent_id"],
        operation_id="legacy-argv-boundary", todo_id=todo_id)
    native = finish(runtime, accepted)["response"]["native_loopx"]
    assert native["status"] == "stopped", native
    assert not native["effects"]["state_written"] and not native["effects"]["quota_spent"]
    calls = [json.loads(line) for line in capture.read_bytes()[len(before):].splitlines()]
    assert not [row for row in calls if row["method"] == "turn/start"]


@pytest.mark.parametrize("provider", ["file", "sqlite"])
@pytest.mark.parametrize("fault", ["goal-failed", "definition", "checker-after", "todo-work", "goal-work", "progress"])
def test_native_check_reentry_rejects_changes_but_accepts_progress(steward, tmp_path, monkeypatch, provider, fault):
    from loopx.capabilities.native_chat.steward_managed_mode import ManagedSessionTurn
    from loopx.control_plane.goals import acceptance
    service, session, actor, todo_id, observation, capture = managed_fixture(steward, tmp_path, monkeypatch, provider)
    runtime = steward[1]
    if fault != "todo-work":
        checker, document = configure_native_goal_check(runtime, actor, todo_id, observation, reject=fault == "goal-failed")
    create = ManagedSessionTurn.validator

    def interrupted(self, *args, **kwargs):
        validate = create(self, *args, **kwargs)

        def after_model(plan, result):
            if fault == "definition":
                document["objective"] = "Owner changed the acceptance definition"
                basis = acceptance.inspect_goal_acceptance(registry_path=runtime.registry_path,
                    runtime_root=str(runtime.coordination_runtime_root), goal_id=actor["goal_id"])
                changed = acceptance.configure_goal_acceptance(registry_path=runtime.registry_path,
                    runtime_root=str(runtime.coordination_runtime_root), goal_id=actor["goal_id"],
                    expected_provider_revision=basis["provider_revision"], document=document, execute=True)
                assert changed["status"] == "applied", changed
            elif fault == "checker-after":
                checker.write_text("raise SystemExit(0)\n")
            elif fault in {"todo-work", "goal-work", "progress"}:
                cli(runtime, "todo", "update", "--goal-id", actor["goal_id"], "--todo-id", todo_id,
                    "--agent-id", actor["agent_id"], "--update-operation-id", "post-model-source",
                    "--note" if fault == "progress" else "--text",
                    "Independent progress observation" if fault == "progress" else "The owner changed the work")
                fresh = cli(runtime, "todo", "list", "--goal-id", actor["goal_id"], "--todo-id", todo_id)["todo"]
                assert fresh["note" if fault == "progress" else "text"] == (
                    "Independent progress observation" if fault == "progress" else "The owner changed the work")
            return validate(plan, result)

        return after_model

    monkeypatch.setattr(ManagedSessionTurn, "validator", interrupted)
    accepted, _ = service.submit(session["session_id"], agent_id=actor["agent_id"],
        operation_id="owner-reentry", todo_id=todo_id)
    native = finish(runtime, accepted)["response"]["native_loopx"]
    if fault == "progress":
        assert native["status"] == "committed" and native["effects"]["quota_spent"], native
    else:
        assert native["status"] == "failed", native
        assert not native["effects"]["state_written"] and not native["effects"]["quota_spent"]
        if fault == "goal-failed":
            assert native["validation"]["status"] == "failed", native


@pytest.mark.parametrize("fault", ["checker", "todo-work"])
def test_native_postcheck_source_fence_rejects_a_successful_old_check(steward, tmp_path, monkeypatch, fault):
    from loopx.capabilities.native_chat.steward_managed_mode import ManagedSessionTurn
    service, session, actor, todo_id, observation, _ = managed_fixture(steward, tmp_path, monkeypatch)
    runtime = steward[1]
    if fault == "checker":
        checker, _ = configure_native_goal_check(runtime, actor, todo_id, observation)
    create = ManagedSessionTurn.validator
    observed = []

    def interrupted(self, *args, **kwargs):
        validate = create(self, *args, **kwargs)

        def after_model(plan, result):
            checks = self.task_validator

            def changed_after_checks(plan, result):
                receipt = checks(plan, result)
                assert receipt["status"] == "passed", receipt
                if fault == "checker":
                    checker.write_text("raise SystemExit(0)\n")
                else:
                    cli(runtime, "todo", "update", "--goal-id", actor["goal_id"], "--todo-id", todo_id,
                        "--agent-id", actor["agent_id"], "--update-operation-id", "after-check-work",
                        "--text", "A different task after successful validation")
                observed.append(receipt["status"])
                return receipt

            self.task_validator = changed_after_checks
            return validate(plan, result)

        return after_model

    monkeypatch.setattr(ManagedSessionTurn, "validator", interrupted)
    accepted, _ = service.submit(session["session_id"], agent_id=actor["agent_id"],
        operation_id="post-check-fence", todo_id=todo_id)
    native = finish(runtime, accepted)["response"]["native_loopx"]
    assert observed == ["passed"]
    assert native["status"] == "failed", native
    assert not native["effects"]["state_written"] and not native["effects"]["quota_spent"]


def test_native_combined_checks_keep_raw_result_stdin_and_required_todo_failure(steward, tmp_path, monkeypatch):
    argv = [sys.executable, "-c", "import json,sys; from pathlib import Path; "
        "v=json.load(sys.stdin); assert v['classification'] == 'implementation'; "
        "Path('stdin-checked').write_text('checked'); raise SystemExit(1)"]
    service, session, actor, todo_id, observation, _ = managed_fixture(
        steward, tmp_path, monkeypatch, validation_argv=argv)
    runtime = steward[1]
    configure_native_goal_check(runtime, actor, todo_id, observation)
    accepted, _ = service.submit(session["session_id"], agent_id=actor["agent_id"],
        operation_id="required-stdin", todo_id=todo_id)
    native = finish(runtime, accepted)["response"]["native_loopx"]
    assert (observation.parent / "stdin-checked").read_text() == "checked"
    assert native["status"] == "failed" and native["validation"]["status"] == "failed", native
    assert not native["effects"]["state_written"] and not native["effects"]["quota_spent"]


@pytest.mark.parametrize("provider", ["file", "sqlite"])
def test_native_selected_goal_scope_keeps_future_work_independent_and_recovers(steward, tmp_path, monkeypatch, provider):
    service, session, actor, todo_id, observation, capture = managed_fixture(steward, tmp_path, monkeypatch, provider)
    runtime = steward[1]
    configure_native_goal_check(runtime, actor, todo_id, observation, reject=True)
    blocked, _ = service.submit(session["session_id"], agent_id=actor["agent_id"],
        operation_id="covered-failure", todo_id=todo_id)
    rejected = finish(runtime, blocked)["response"]["native_loopx"]
    assert rejected["validation"]["status"] == "failed"
    assert not rejected["effects"]["quota_spent"] and not rejected["effects"]["state_written"]
    argv = [sys.executable, "-c", "from pathlib import Path; assert Path('managed-source.txt').read_text() == 'ready'"]
    # This new Task is in the same Goal after check activation, but outside the
    # owner's selected-work scope. It must keep its own required check and work.
    later = cli(runtime, "todo", "add", "--goal-id", actor["goal_id"], "--role", "agent",
        "--text", "An independent later task", "--claimed-by", actor["agent_id"],
        "--action-kind", "validate", "--continuation-policy", "same_agent_non_delivery",
        "--validation-command-json", json.dumps(argv), "--execute")["todo_id"]
    accepted, _ = service.submit(session["session_id"], agent_id=actor["agent_id"],
        operation_id="outside-selected-scope", todo_id=later)
    independent = finish(runtime, accepted)["response"]["native_loopx"]
    assert independent["status"] == "committed" and independent["effects"]["quota_spent"], independent
    configure_native_goal_check(runtime, actor, todo_id, observation)
    recovered, _ = service.submit(session["session_id"], agent_id=actor["agent_id"],
        operation_id="owner-repaired-check", todo_id=todo_id)
    resumed = finish(runtime, recovered)["response"]["native_loopx"]
    assert resumed["status"] == "committed" and resumed["effects"]["quota_spent"], resumed
    current = capture.read_bytes()
    assert not service.submit(session["session_id"], agent_id=actor["agent_id"],
        operation_id="owner-repaired-check", todo_id=todo_id)[1]
    assert capture.read_bytes() == current


@pytest.mark.parametrize("provider", ["file", "sqlite"])
def test_registered_agents_have_distinct_durable_sessions_without_adopting_legacy_history(steward, tmp_path, monkeypatch, provider):
    service, first, actor, _, _, capture = managed_fixture(steward, tmp_path, monkeypatch, provider)
    store, runtime, *_ = steward
    from loopx.chat.session_open import open_chat_session
    from loopx.agent_registry import load_goal_from_registry
    cli(runtime, "configure-goal", "--goal-id", actor["goal_id"], "--registered-agent", actor["agent_id"],
        "--registered-agent", "peer", "--execute")
    workspace = Path(load_goal_from_registry(runtime.registry_path, actor["goal_id"])["repo"])
    def opened(agent=None, mode="resume_latest"):
        return open_chat_session(controller=runtime, context_kind="goal", goal_id=actor["goal_id"],
            work_dir=workspace, objective="Independent work contexts", mode=mode, managed_agent_id=agent)
    legacy, _ = opened()
    assert not service.inspect(legacy["session_id"])["available"]
    legacy_turn, _ = runtime.submit_turn(session_id=legacy["session_id"], client_turn_id="legacy-question",
        message="Keep this unmapped history intact", work_dir=workspace, objective="Legacy conversation")
    assert finish(runtime, legacy_turn)["status"] == "completed"
    old_request = service._request(legacy["session_id"], actor["agent_id"], "old-unknown")
    old = store.accept_managed_turn(legacy["session_id"], client_turn_id="managed.old-unknown",
        message="Retained pre-binding operation", origin="native_loopx", loopx_execution=True, loopx_request=old_request).turn
    old_calls = capture.read_bytes()
    assert service.inspect(legacy["session_id"], operation_id="old-unknown")["turn"]["turn_id"] == old["turn_id"]
    assert service.submit(legacy["session_id"], agent_id=actor["agent_id"], operation_id="old-unknown") == (old, False)
    assert capture.read_bytes() == old_calls  # Readback of unknown work is never a replay.
    legacy_history = store.messages(legacy["session_id"])
    fake = Path(runtime.codex_bin)
    # The base synthetic host uses one fixed id. Give newly started threads a
    # distinct id and honor the exact original id on thread/resume/read.
    fake.write_text(fake.read_text().replace('"durable-thread"',
        'request.get("params", {}).get("threadId", "new-peer-thread")'))
    peer, resumed = opened("peer")
    assert not resumed and peer["managed_agent_id"] == "peer" and peer["agent_id"] == "codex"
    assert peer["session_id"] != first["session_id"] != legacy["session_id"]
    assert peer["upstream_thread_id"] != first["upstream_thread_id"]
    assert store.messages(peer["session_id"]) == []
    # An attached source is a peer record, never the managed executor's target.
    attached = store.create_session(goal_id=actor["goal_id"], agent_id="peer", adapter_kind="codex_app_server",
        upstream_thread_id="original-attached", session_mode="attached_host", host_surface="codex_app")
    before_calls = capture.read_bytes()
    for _ in range(2):
        same, resumed = opened("peer")
        assert resumed and same["session_id"] == peer["session_id"]
        same, resumed = opened(actor["agent_id"])
        assert resumed and same["session_id"] == first["session_id"]
    resumed_calls = [json.loads(line) for line in capture.read_bytes()[len(before_calls):].splitlines()]
    assert not [row for row in resumed_calls if row["method"] in {"thread/start", "turn/start"}]
    for row in (first, peer):
        runtime.adapters.pop(row["session_id"]).close_session()
        same, resumed = opened(row["managed_agent_id"])
        assert resumed and same["session_id"] == row["session_id"]
        assert same["upstream_thread_id"] == row["upstream_thread_id"]
    assert opened()[0]["session_id"] == legacy["session_id"]
    assert store.messages(legacy["session_id"]) == legacy_history
    assert store.load_session(attached["session_id"]) == attached
    with pytest.raises(ValueError):
        service.submit(first["session_id"], agent_id="peer", operation_id="wrong-registered-agent")
    with pytest.raises(ValueError):
        store.update_session(first["session_id"], managed_agent_id="peer")
    with pytest.raises(ValueError):
        store.update_session(first["session_id"], goal_id="another-goal")
    public = store.public_session(first)
    assert public["managed_agent_id"] == actor["agent_id"] and public["executor_endpoint_id"] == "codex"


@pytest.mark.parametrize("fault", ["unregistered", "revoked", "stopped", "lifetime", "workspace", "project", "channel", "executor"])
def test_managed_identity_rejections_do_not_create_or_resume_a_host(steward, tmp_path, monkeypatch, fault):
    _, session, actor, _, _, capture = managed_fixture(steward, tmp_path, monkeypatch)
    store, runtime, *_ = steward
    from loopx.agent_registry import load_goal_from_registry
    workspace = Path(load_goal_from_registry(runtime.registry_path, actor["goal_id"])["repo"])
    args = dict(goal_id=actor["goal_id"], agent_id="codex", work_dir=workspace,
        objective="Keep original identity", mode="resume_latest", managed_agent_id=actor["agent_id"])
    if fault == "unregistered":
        args["managed_agent_id"] = "unregistered"
    elif fault in {"revoked", "stopped", "lifetime"}:
        registry = json.loads(runtime.registry_path.read_text())
        goal = next(row for row in registry["goals"] if row["id"] == actor["goal_id"])
        if fault == "revoked":
            goal["coordination"]["registered_agents"] = ["peer"]
        elif fault == "stopped":
            goal["activation"] = dict(STOPPED_ACTIVATION)
        else:
            goal["goal_instance_id"] = "replaced-lifetime"
        runtime.registry_path.write_text(json.dumps(registry))
    elif fault == "workspace":
        args["work_dir"] = tmp_path
    elif fault == "project":
        args["project_ref"] = "0" * 24
    elif fault == "channel":
        args["channel_id"] = "manager.external.other"
    elif fault == "executor":
        args["agent_id"] = "other-executor"
    before_calls, before_sessions = capture.read_bytes(), store.list_sessions()
    # A changed Goal lifetime starts a fresh registered conversation only on
    # an explicit new/resume request; the old Session cannot execute again.
    if fault == "lifetime":
        with pytest.raises(ValueError, match="identity changed"):
            runtime._ensure_adapter_locked(store.load_session(session["session_id"]), work_dir=workspace, objective="old")
    else:
        with pytest.raises(ValueError):
            runtime.open_session(**args)
    if fault in {"revoked", "stopped", "lifetime"}:
        with pytest.raises(ValueError):
            runtime.submit_turn(session_id=session["session_id"], client_turn_id="revoked-request",
                message="Must not be accepted under a stale identity", work_dir=workspace, objective="old")
        assert store.turn_for_client(session["session_id"], "revoked-request") is None
        with pytest.raises(ValueError):
            runtime.resume_session(session_id=session["session_id"], work_dir=workspace, objective="old")
    assert capture.read_bytes() == before_calls and store.list_sessions() == before_sessions


@pytest.mark.parametrize("provider", ["file", "sqlite"])
@pytest.mark.parametrize("explicit_selection", [False, True], ids=["claim", "ready"])
def test_local_managed_session_reuses_native_turn_and_declared_validation(
    steward, tmp_path, monkeypatch, provider, explicit_selection,
):
    service, session, actor, todo_id, observation, capture = managed_fixture(steward, tmp_path, monkeypatch, provider)
    import loopx.cli_commands.turn as turn_owner
    from loopx.capabilities.native_chat.steward_managed_mode import ManagedSessionTurn
    from loopx.control_plane.quota import turn_envelope

    original_plan = turn_owner.build_loopx_turn_plan
    original_validation = ManagedSessionTurn.prepare_validation
    evaluate = turn_envelope._turn_envelope_result
    prepared_sources = []
    validation_sources = []
    legacy_builds = []

    def observe_projection(operation, **kwargs):
        if operation == "build":
            legacy_builds.append(operation)
        return evaluate(operation, **kwargs)

    def checked_validation(self, request, native_request, **kwargs):
        validation_sources.append((request["turn_instance_id"], native_request))
        return original_validation(self, request, native_request, **kwargs)

    monkeypatch.setattr(turn_envelope, "_turn_envelope_result", observe_projection)
    monkeypatch.setattr(ManagedSessionTurn, "prepare_validation", checked_validation)

    def checked_plan(source, *args, **kwargs):
        preparation = source["interaction_contract"]["agent_channel"]["execution_preparation"]
        assert preparation["state"] == "ready"
        assert preparation["todo_id"] == todo_id
        assert preparation["agent_id"] == actor["agent_id"]
        prepared_sources.append(source["schema_version"])
        return original_plan(source, *args, **kwargs)
    monkeypatch.setattr(turn_owner, "build_loopx_turn_plan", checked_plan)
    store, runtime, *_ = steward
    sid = session["session_id"]
    before_sessions = store.list_sessions()
    before_calls, thread = capture.read_bytes(), session["upstream_thread_id"]
    before_history = store.messages(sid)
    assert len(before_history) == 2
    assert service.inspect(sid)["available"]
    requested_todo = todo_id if explicit_selection else None
    accepted, created = service.submit(sid, agent_id=actor["agent_id"], operation_id="local-native-1", todo_id=requested_todo)
    assert created
    completed = finish(runtime, accepted)
    assert completed["status"] == "completed", completed
    result = completed["response"]["native_loopx"]
    assert result.get("status") == "committed", json.dumps(result)
    assert result["effects"]["host_invoked"] and result["effects"]["quota_spent"]
    assert result["validation"]["status"] == "passed"
    assert prepared_sources == ["loopx_turn_envelope_v1"]
    assert legacy_builds == []
    expected_states = ["ready"] if explicit_selection else ["claim_required", "ready"]
    assert len(validation_sources) == len(expected_states)
    for (turn_id, native_request), state in zip(validation_sources, expected_states, strict=True):
        assert turn_id == accepted["loopx_request"]["turn_instance_id"]
        assert "turn_envelope" not in native_request
        source = native_request["work_contract"]
        assert source["schema_version"] == "loopx_turn_envelope_v1"
        assert source["selected_todo"]["todo_id"] == todo_id
        assert source["agent_identity"]["agent_id"] == actor["agent_id"]
        assert source["execution_preparation"]["state"] == state
        if "detail_ref" in native_request:
            assert native_request["detail_ref"]["captured_decision"]["turn_instance_id"] == turn_id
    assert observation.read_text() == "ready"
    assert store.load_session(sid)["upstream_thread_id"] == thread
    assert {row["session_id"] for row in store.list_sessions()} == {row["session_id"] for row in before_sessions}
    assert store.messages(sid)[:len(before_history)] == before_history
    calls = [json.loads(row) for row in capture.read_bytes()[len(before_calls):].splitlines()]
    assert runtime.adapters[sid].session.sandbox == "read-only"
    assert all(row.get("params", {}).get("sandbox", "read-only") == "read-only" for row in calls)
    assert not [row for row in calls if row["method"] in {"thread/start", "thread/goal/set", "thread/inject_items"}]
    after_calls = capture.read_bytes()
    replay, created = service.submit(sid, agent_id=actor["agent_id"], operation_id="local-native-1", todo_id=requested_todo)
    assert not created and replay["turn_id"] == accepted["turn_id"] and capture.read_bytes() == after_calls
    assert service.inspect(sid, operation_id="local-native-1")["turn"]["turn_id"] == accepted["turn_id"]
    with pytest.raises(ValueError, match="identity conflict"):
        service.submit(sid, agent_id=actor["agent_id"], operation_id="local-native-1", todo_id="todo_other")


def linked_goal_registry(source_controller, tmp_path):
    source_root, source_registry = source_controller.coordination_runtime_root, source_controller.registry_path
    source = json.loads(source_registry.read_text())
    source["common_runtime_root"] = str(source_root)
    source_registry.write_text(json.dumps(source))
    shared = tmp_path / "shared"
    shared.mkdir()
    registry = shared / "registry.global.json"
    linked = {**source, "registry_role": "global-local", "common_runtime_root": str(shared),
              "goals": [{**row, "source_registry": str(source_registry)} for row in source["goals"]]}
    registry.write_text(json.dumps(linked))
    return registry


@pytest.mark.parametrize("provider", ["file", "sqlite"])
@pytest.mark.parametrize("explicit_selection", [False, True])
def test_linked_managed_session_uses_original_goal_source(steward, tmp_path, monkeypatch, provider, explicit_selection):
    from loopx.capabilities.native_chat.steward_managed_mode import ManagedSessionTurn
    from loopx.chat_runtime import ChatRuntimeController
    from tests.control_plane.test_quota_settlement_cli import _spend_run_count

    _, session, actor, todo_id, _, capture = managed_fixture(steward, tmp_path, monkeypatch, provider)
    store, source_controller, *_ = steward
    goal_id, agent_id = actor["goal_id"], actor["agent_id"]
    source_root = source_controller.coordination_runtime_root
    registry = linked_goal_registry(source_controller, tmp_path)
    shared = registry.parent
    linked = json.loads(registry.read_text())
    controller = ChatRuntimeController(store=store, codex_bin=source_controller.codex_bin,
        registry_path=registry, project_contexts=source_controller.project_contexts)
    service = ManagedSessionTurn(controller)
    session_id = session["session_id"]
    original_calls = capture.read_bytes()
    original_spend = _spend_run_count(source_root, goal_id=goal_id)
    requested = todo_id if explicit_selection else None

    try:
        accepted, created = service.submit(session_id, agent_id=agent_id, operation_id="linked-native", todo_id=requested)
        assert created
        completed = finish(controller, accepted)
        assert completed["status"] == "completed", completed.get("error")
        result = (completed.get("response") or {}).get("native_loopx", {})
        assert result.get("status") == "committed", result
        assert result["validation"]["status"] == "passed" and result["effects"]["quota_spent"] is True
        readback = cli(source_controller, "todo", "list", "--goal-id", goal_id, "--todo-id", todo_id)
        assert readback["todo"]["status"] == "done"
        assert _spend_run_count(source_root, goal_id=goal_id) == original_spend + 1
        calls = capture.read_bytes()
        assert sum(json.loads(row)["method"] == "turn/start" for row in calls[len(original_calls):].splitlines()) == 1
        replay, created = service.submit(session_id, agent_id=agent_id, operation_id="linked-native", todo_id=requested)
        assert not created and replay["turn_id"] == completed["turn_id"]
        assert capture.read_bytes() == calls

        for row in linked["goals"]:
            row["source_registry"] = str(tmp_path / "unavailable-source.json")
        registry.write_text(json.dumps(linked))
        with pytest.raises((OSError, ValueError), match="source_registry|original managed Goal"):
            service.submit(session_id, agent_id=agent_id, operation_id="missing-source", todo_id=requested)
        assert store.turn_for_client(session_id, "managed.missing-source") is None
        assert capture.read_bytes() == calls
        assert _spend_run_count(source_root, goal_id=goal_id) == original_spend + 1
        assert not (shared / "goals" / goal_id).exists()
    finally:
        controller.close()


@pytest.mark.parametrize("provider", ["file", "sqlite"])
def test_native_preparer_declining_a_claim_keeps_the_native_refusal(steward, tmp_path, monkeypatch, provider):
    from loopx.control_plane.turn_driver import codex_execution_preparation

    service, session, actor, _, _, capture = managed_fixture(steward, tmp_path, monkeypatch, provider)
    store, runtime, *_ = steward
    original_calls = capture.read_bytes()
    preparation_states = []
    monkeypatch.setattr(
        codex_execution_preparation,
        "compact_execution_preparation_request",
        lambda decision: preparation_states.append(decision["execution_preparation"]["state"]),
    )
    sid = session["session_id"]
    accepted, _ = service.submit(sid, agent_id=actor["agent_id"], operation_id="native-declines-claim")
    finish(runtime, accepted)
    assert preparation_states == ["claim_required"]
    results = [
        event["payload"] for event in store.events_after(sid, accepted["turn_id"], None)
        if event["kind"] == "native_loopx.result"
    ]
    result, = results
    assert result["ok"] is False
    assert result["error"] == "LoopX Turn route is not host executable"
    assert "claim_command" not in result
    assert not any(result["effects"].values())
    calls = [json.loads(row) for row in capture.read_bytes()[len(original_calls):].splitlines()]
    assert not any(call["method"] == "turn/start" for call in calls)


@pytest.mark.parametrize("fault", ["busy", "queued", "attached", "foreign_goal", "stopped_goal", "private", "native_goal", "unregistered", "host_closed"])
def test_local_managed_session_denials_never_launch_or_accept(steward, tmp_path, monkeypatch, fault):
    service, session, actor, todo_id, _, capture = managed_fixture(steward, tmp_path, monkeypatch)
    store, runtime, *_ = steward
    sid = session["session_id"]
    changes = {"busy": {"active_turn_id": "f" * 32},
        "native_goal": {"upstream_mode": "goal"}}
    if fault in changes:
        store.update_session(sid, **changes[fault])
    elif fault == "queued":
        store.create_queued_turn(sid, client_turn_id="human-first", message="Keep my pending work first", origin="web")
    elif fault in {"stopped_goal", "foreign_goal"}:
        registry = json.loads(runtime.registry_path.read_text())
        if fault == "stopped_goal":
            registry["goals"][0]["activation"] = dict(STOPPED_ACTIVATION)
        else:
            registry["goals"][0]["goal_instance_id"] = "a-replaced-lifetime"
        runtime.registry_path.write_text(json.dumps(registry))
    elif fault == "attached":
        sid = store.create_session(goal_id=session["goal_id"], agent_id="codex", adapter_kind="codex_app_server",
            upstream_thread_id="existing-attached-thread", session_mode="attached_host", host_surface="codex_app")["session_id"]
    elif fault == "private":
        sid = next(row["session_id"] for row in store.list_sessions() if row.get("goal_id") == "loopx-manager")
    elif fault == "host_closed":
        runtime.close()
    before_calls, before_history = capture.read_bytes(), store.messages(sid)
    with pytest.raises(ValueError):
        service.submit(sid, agent_id="unregistered" if fault == "unregistered" else actor["agent_id"],
            operation_id="denied", todo_id=todo_id)
    assert capture.read_bytes() == before_calls and store.messages(sid) == before_history


@pytest.mark.parametrize("fault", ["missing_validator", "failed_validator", "stopped_after_model"])
def test_managed_work_never_commits_without_current_independent_postcondition(steward, tmp_path, monkeypatch, fault):
    service, session, actor, todo_id, observation, capture = managed_fixture(steward, tmp_path, monkeypatch,
        validator=fault != "missing_validator")
    store, runtime, *_ = steward
    if fault == "failed_validator":
        observation.write_text("not ready")
    if fault == "stopped_after_model":
        from loopx.capabilities.native_chat.codex_adapter import CodexAppServerAdapter
        original_start = CodexAppServerAdapter.start_native_task_turn

        def stopped(adapter, message, sink, policy, **kwargs):
            response = original_start(adapter, message, sink, policy, **kwargs)
            registry = json.loads(runtime.registry_path.read_text())
            registry["goals"][0]["activation"] = dict(STOPPED_ACTIVATION)
            runtime.registry_path.write_text(json.dumps(registry))
            return response

        monkeypatch.setattr(CodexAppServerAdapter, "start_native_task_turn", stopped)
    calls = capture.read_bytes()
    accepted, _ = service.submit(session["session_id"], agent_id=actor["agent_id"], operation_id="unqualified", todo_id=todo_id)
    completed = finish(runtime, accepted)
    native = completed["response"]["native_loopx"]
    assert native["status"] == ("stopped" if fault == "missing_validator" else "failed") and not native["effects"]["quota_spent"]
    assert not native["effects"]["state_written"]
    if fault == "missing_validator":
        assert observation.read_text() == "ready"
        assert not [json.loads(row) for row in capture.read_bytes()[len(calls):].splitlines() if json.loads(row)["method"] == "turn/start"]
    after = capture.read_bytes()
    assert not service.submit(session["session_id"], agent_id=actor["agent_id"], operation_id="unqualified", todo_id=todo_id)[1]
    assert capture.read_bytes() == after


@pytest.mark.parametrize("provider", ["file", "sqlite"])
@pytest.mark.parametrize("fault", ["valid", "historical", "missing_complete", "changed_complete", "null_complete"])
def test_managed_postcondition_checks_complete_source_before_argv(steward, tmp_path, monkeypatch, provider, fault):
    from loopx.capabilities.native_chat.steward_managed_mode import ManagedSessionTurn
    from loopx.control_plane.turn_driver import command_validation

    service, session, actor, todo_id, _, capture = managed_fixture(steward, tmp_path, monkeypatch, provider)
    runtime = steward[1]
    invoked = []
    if fault == "historical":
        from loopx.cli_commands import turn
        from loopx.control_plane.quota.turn_envelope import build_turn_envelope

        planner = turn.build_loopx_turn_plan

        def recorded_legacy(source, **kwargs):
            plan = planner(build_turn_envelope(source), **kwargs)
            assert plan["schema_version"] == "loopx_turn_plan_v0"
            return plan

        monkeypatch.setattr(turn, "build_loopx_turn_plan", recorded_legacy)
    build = command_validation.build_loopx_turn_command_validator

    def instrument(*args, **kwargs):
        validate = build(*args, **kwargs)

        def observed(plan, result):
            invoked.append(True)
            return validate(plan, result)  # Keep the real independent argv.

        return observed

    monkeypatch.setattr(command_validation, "build_loopx_turn_command_validator", instrument)
    create = ManagedSessionTurn.validator

    def interrupted(self, *args, **kwargs):
        validate = create(self, *args, **kwargs)

        def after_model(plan, result):
            # Fault only the complete source at the actual post-model boundary;
            # actor admission, native Host, validation and settlement stay real.
            assert "work_contract" in plan
            if fault == "changed_complete":
                plan["work_contract"] = {**plan["work_contract"], "reason": "changed after model work"}
            elif fault == "null_complete":
                plan["work_contract"] = None
            elif fault in {"historical", "missing_complete"}:
                plan.pop("work_contract")
            return validate(plan, result)

        return after_model

    monkeypatch.setattr(ManagedSessionTurn, "validator", interrupted)
    before = capture.read_bytes()
    accepted, _ = service.submit(session["session_id"], agent_id=actor["agent_id"],
        operation_id="complete-postcondition", todo_id=todo_id)
    completed = finish(runtime, accepted)
    calls = [json.loads(row) for row in capture.read_bytes()[len(before):].splitlines()]
    assert sum(row["method"] == "turn/start" for row in calls) == 1
    if fault in {"valid", "historical"}:
        assert invoked == [True]
        native = completed["response"]["native_loopx"]
        assert native["status"] == "committed" and native["effects"]["quota_spent"]
    else:
        assert invoked == []  # Refuse before even the independent command runs.
        native = completed["response"]["native_loopx"]
        assert native["status"] == "failed"
        assert not native["effects"]["state_written"] and not native["effects"]["quota_spent"]
    after = capture.read_bytes()
    replay, created = service.submit(session["session_id"], agent_id=actor["agent_id"],
        operation_id="complete-postcondition", todo_id=todo_id)
    assert not created and replay["turn_id"] == accepted["turn_id"]
    assert capture.read_bytes() == after


@pytest.mark.parametrize("provider", ["file", "sqlite"])
@pytest.mark.parametrize("goal_only", [False, True], ids=["todo", "owner-goal"])
def test_managed_turn_http_correlates_readback_without_accepting_commands(steward, tmp_path, monkeypatch, provider, goal_only):
    import http.client
    import threading
    from loopx.chat_server import ChatHTTPServer, ChatRequestHandler

    service, session, actor, todo_id, observation, capture = managed_fixture(
        steward, tmp_path, monkeypatch, provider, validator=not goal_only)
    store, runtime, *_ = steward
    if goal_only:
        configure_native_goal_check(runtime, actor, todo_id, observation)
    server = ChatHTTPServer(("127.0.0.1", 0), ChatRequestHandler)
    server.runtime_controller, server.chat_store, server.verbose = runtime, store, False
    server.registry_path, server.selected_goal_id = runtime.registry_path, actor["goal_id"]
    threading.Thread(target=server.serve_forever, daemon=True).start()
    route = f"/api/chat/sessions/{session['session_id']}/native-turn"

    def request(body=None, suffix="", origin=None):
        conn = http.client.HTTPConnection(*server.server_address, timeout=20)
        try:
            conn.request("GET" if body is None else "POST", route + suffix,
                None if body is None else json.dumps(body), headers={"Content-Type": "application/json",
                    **({"Origin": origin} if origin else {})})
            result = conn.getresponse()
            return result.status, json.loads(result.read())
        finally:
            conn.close()

    try:
        before = capture.read_bytes()
        # Exercise the shipped producer, not only a hand-built Session fixture.
        conn = http.client.HTTPConnection(*server.server_address, timeout=20)
        conn.request("POST", "/api/chat/sessions", json.dumps({"goal_id": actor["goal_id"],
            "managed_agent_id": actor["agent_id"], "mode": "resume_latest"}),
            headers={"Content-Type": "application/json"})
        opened = conn.getresponse()
        opened_body = json.loads(opened.read())
        conn.close()
        assert opened.status == 200 and opened_body["session_id"] == session["session_id"], opened_body
        assert opened_body["session"]["managed_agent_id"] == actor["agent_id"]
        assert not [json.loads(line) for line in capture.read_bytes()[len(before):].splitlines()
                    if json.loads(line)["method"] in {"thread/start", "turn/start"}]
        before = capture.read_bytes()
        assert request()[1]["available"]
        body = {"agent_id": actor["agent_id"], "operation_id": "http-original", "todo_id": todo_id}
        assert request(body, origin="https://foreign.example")[0] == 403
        assert request({**body, "validation_command": ["arbitrary-command"]})[0] == 409
        assert capture.read_bytes() == before
        status, accepted = request(body)
        assert status == 202 and accepted["created"]
        completed = finish(runtime, accepted["turn"])
        assert completed["response"]["native_loopx"]["status"] == "committed"
        after = capture.read_bytes()
        observed = request(suffix="?operation_id=http-original")[1]["turn"]
        assert observed["turn_id"] == completed["turn_id"] and observed["status"] == "completed"
        assert request(body)[1]["created"] is False
        assert request({**body, "todo_id": "todo_different"})[0] == 409
        assert capture.read_bytes() == after
    finally:
        server.shutdown()
        server.server_close()


def test_native_task_validator_cannot_replace_a_cli_host(tmp_path):
    from loopx.cli import build_parser
    from loopx.cli_commands.turn import handle_turn_command
    args = build_parser().parse_args(["turn", "run-once", "--goal-id", "example", "--agent-id", "worker",
        "--host", "codex-cli", "--project", str(tmp_path), "--execute"])
    payload, calls = {}, []
    handle_turn_command(args, registry_path=tmp_path / "registry.json",
        runtime_root_arg=str(tmp_path / "runtime"), output_format=lambda *_a, **_kw: "json",
        print_payload=lambda value, *_a: payload.update(value),
        native_task_validator=lambda *_a: calls.append("called"))
    assert not payload["ok"] and "requires its original host connection" in payload["error"]
    assert calls == [] and not (tmp_path / "registry.json").exists()


def cli(runtime, *args):
    out = io.StringIO()
    with contextlib.redirect_stdout(out):
        code = main(["--registry", str(runtime.registry_path), "--runtime-root",
            str(runtime.coordination_runtime_root), "--format", "json", *args])
    result = json.loads(out.getvalue())
    assert code == 0 and result.get("ok"), json.dumps(result, ensure_ascii=False)
    return result


def prepare(steward, provider, tmp_path, monkeypatch):
    isolate_sqlite_runtime(tmp_path, monkeypatch)
    store, runtime, _, transport, binding, capture, _ = steward
    sid, managed = original(steward)
    storage(runtime, provider)
    plan = managed.prepare(binding["binding_id"], session_id=sid)["plan"]
    actor = managed.prepare(binding["binding_id"], session_id=sid,
        expected_plan_id=plan["plan_id"], execute=True)["actor"]
    added = cli(runtime, "todo", "add", "--goal-id", actor["goal_id"], "--role", "agent",
        "--text", "Inspect the synthetic monitor source and retain its evidence.",
        "--claimed-by", "steward", "--action-kind", "observe",
        "--continuation-policy", "same_agent_non_delivery", "--execute")
    return sid, actor, added


@pytest.mark.parametrize("provider", ["file", "sqlite"])
@pytest.mark.parametrize("change", ["queued_input", "binding_scope", "closed_session"])
def test_native_identity_io_leaves_input_and_binding_publication_available(steward, tmp_path, monkeypatch, provider, change):
    import threading
    from loopx.file_lock import exclusive_file_lock
    from loopx.capabilities.native_chat.steward_turn import native_steward_client_id

    sid, actor, _ = prepare(steward, provider, tmp_path, monkeypatch)
    store, runtime, identity, transport, binding, capture, _ = steward
    entered, released = threading.Event(), threading.Event()
    observe, errors = transport.bindings.observe, []
    before = capture.read_bytes()

    def blocked_observation(*args, **kwargs):
        if threading.current_thread() is worker:
            entered.set()
            assert released.wait(10), "identity fixture was not released"
        return observe(*args, **kwargs)

    def submit():
        try:
            StewardTurnHost(runtime).submit(binding["binding_id"], turn_instance_id="waiting-identity")
        except Exception as exc:
            errors.append(exc)

    worker = threading.Thread(target=submit)
    monkeypatch.setattr(transport.bindings, "observe", blocked_observation)
    worker.start()
    available = False
    try:
        assert entered.wait(5)
        available = runtime.lock.acquire(timeout=.5)
        assert available, "remote identity IO prevented ordinary input admission"
        with exclusive_file_lock(transport.bindings.path, timeout_seconds=.5):
            if change == "queued_input":
                store.create_queued_turn(sid, client_turn_id="human-first", message="Keep this input first", origin="web")
            elif change == "closed_session":
                store.update_session(sid, status="closed")
        if change == "binding_scope":
            transport.bindings.configure(transport_ref="steward-app", project_ref=binding["project_ref"],
                executor_endpoint_id="codex", context_kind="steward", goal_scope="selected")
    finally:
        if available:
            runtime.lock.release()
        else:
            identity.owner_ready = False  # The failing baseline must not start synthetic model work.
        released.set()
        worker.join(10)
    assert not worker.is_alive()
    assert len(errors) == 1 and isinstance(errors[0], ValueError), errors
    assert store.turn_for_client(sid, native_steward_client_id(actor, "waiting-identity")) is None
    assert capture.read_bytes() == before


@pytest.mark.parametrize("provider", ["file", "sqlite"])
@pytest.mark.parametrize("phase", ["initial", "after_report_quota"])
def test_native_submission_history_read_allows_input_and_rejects_changed_binding(steward, tmp_path, monkeypatch, provider, phase):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Event

    from loopx.capabilities.native_chat.steward_turn import native_steward_client_id

    sid, actor, _ = prepare(steward, provider, tmp_path, monkeypatch)
    store, runtime, _, transport, binding, capture, workspace = steward
    host = StewardTurnHost(runtime)
    binding_id = binding["binding_id"]
    operation = "slow-inspection"
    report = phase == "after_report_quota"
    entered, release, quota_checked = Event(), Event(), Event()
    params = {}
    if report:
        window = {"window_id": "fixture-window", "subscription_revision": 1, "goal_id": actor["goal_id"]}
        operation = "report." + window["window_id"]
        params = {"work_kind": "report", "report_window": window}
    else:
        quota_checked.set()
    client = native_steward_client_id(actor, operation)
    if report:
        original = store.accept_managed_turn(sid, client_turn_id=client, message="Retain the original report",
            origin="native_loopx", loopx_execution=True, loopx_request={
                "operation": "native_turn", "host": "codex-app-server", "actor": actor,
                "turn_instance_id": operation, "todo_id": None, "work_kind": "report", "validation_command": None,
                "report_window_id": window["window_id"], "report_subscription_revision": window["subscription_revision"],
            }).turn
        store.update_turn(sid, original["turn_id"], status="failed", error_code="fixture_failure")
        store.update_session(sid, status="ready", active_turn_id=None)
        observe_quota = host.report_quota_request

        def checked_quota(turn, *, report_window=None):
            result = observe_quota(turn, report_window=report_window)
            quota_checked.set()
            return result

        monkeypatch.setattr(host, "report_quota_request", checked_quota)
    lookup = store.turn_for_client

    def slow_history(session_id, client_turn_id):
        if session_id == sid and client_turn_id == client and quota_checked.is_set() and not entered.is_set():
            entered.set()
            assert release.wait(15), "test did not release history read"
        return lookup(session_id, client_turn_id)

    def exercise_same_session():
        queued, created = runtime.enqueue_turn(session_id=sid, client_turn_id="human-during-inspection",
            message="Keep ordinary input available", work_dir=workspace, objective="Ordinary input", origin="web")
        assert created
        if report:
            transport.bindings.configure(transport_ref="steward-app", project_ref=binding["project_ref"],
                executor_endpoint_id="codex", context_kind="steward", goal_scope="selected")
        return queued

    workers = []
    before = capture.read_bytes()
    monkeypatch.setattr(store, "turn_for_client", slow_history)
    monkeypatch.setattr(runtime, "_drain_session_queue", lambda **_: None)
    monkeypatch.setattr(runtime, "_start_accepted_turn_worker", lambda **call: workers.append(call))
    with ThreadPoolExecutor(max_workers=2) as pool:
        submission = pool.submit(host.submit, binding_id, turn_instance_id=operation, **params)
        try:
            assert entered.wait(8)
            queued = pool.submit(exercise_same_session).result(timeout=5)
            assert queued["status"] == "queued"
        finally:
            release.set()
        if report:
            with pytest.raises(ValueError, match="authorization changed during submission inspection"):
                submission.result(timeout=8)
            assert store.load_turn(sid, original["turn_id"])["status"] == "failed"
        else:
            with pytest.raises(ValueError, match="retaining its current work"):
                submission.result(timeout=8)
            assert lookup(sid, client) is None
    assert not workers and capture.read_bytes() == before


@pytest.mark.parametrize("provider", ["file", "sqlite"])
@pytest.mark.parametrize("material", [False, True])
def test_native_turn_uses_original_app_server_and_kernel_without_a_new_session(steward, tmp_path, monkeypatch, provider, material):
    sid, actor, added = prepare(steward, provider, tmp_path, monkeypatch)
    store, runtime, _, _, binding, capture, _ = steward
    todo_id = added.get("todo_id") or added.get("todo", {})["todo_id"]
    fake = tmp_path / "codex"
    candidate = {"result_kind": "wait", "classification": "synthetic_monitor_wait",
        "summary": "The synthetic source is unchanged; retain its due work.",
        "next_action": "Wait for its native deadline."}
    if material:
        candidate = {"result_kind": "validated_progress", "classification": "implementation",
            "summary": "Read the synthetic source and wrote its observation artifact.",
            "next_action": "Continue the original monitor integration.",
            "delivery_batch_scale": "implementation", "delivery_outcome": "outcome_progress",
            "vision_unchanged_reason": "The original authorized monitor remains the current route.",
            "work_evidence": ["native-observation.json records the synthetic source"],
            "validation_evidence": ["The native host fixture independently reads the artifact after completion"]}
    text = fake.read_text().replace('"message": "Runtime response."', '"message": ' + repr(json.dumps(candidate)))
    if material:
        from loopx.agent_registry import load_goal_from_registry
        from pathlib import Path
        observation = Path(load_goal_from_registry(runtime.registry_path, actor["goal_id"])["repo"]) / "native-observation.json"
        text = text.replace('        turn_count += 1',
            f'        open({str(observation)!r}, "w").write("source observed")\n        turn_count += 1')
    fake.write_text(text)
    # Original history and exact native thread are present before native work.
    before = store.messages(sid)
    before_sessions = set(store.root.rglob(store._session_path(sid).name))
    assert store._session_path(sid) in before_sessions
    thread = store.load_session(sid)["upstream_thread_id"]
    runtime.adapters.pop(sid).close_session()  # Reopen the same synthetic native thread with this response.
    calls_before_native = capture.read_bytes()
    host = StewardTurnHost(runtime)
    validator = ([sys.executable, "-c", "from pathlib import Path; assert Path('native-observation.json').read_text() == 'source observed'"] if material else None)
    accepted, created = host.submit(binding["binding_id"], turn_instance_id="native-fixture-1", todo_id=todo_id,
        validation_command=validator)
    assert created
    completed = finish(runtime, accepted)
    assert completed["status"] == "completed", completed
    result = completed["response"]["native_loopx"]
    assert result["ok"] and result["status"] == ("committed" if material else "stopped"), json.dumps(result)
    assert result["host"]["kind"] == "codex-app-server"
    assert result["effects"]["host_invoked"] and result["effects"]["quota_spent"] is material
    if material:
        assert observation.read_text() == "source observed"
    assert store.messages(sid)[:len(before)] == before
    assert store.load_session(sid)["upstream_thread_id"] == thread
    assert set(store.root.rglob(store._session_path(sid).name)) == before_sessions
    calls = capture.read_bytes()
    native_calls = [json.loads(line) for line in calls[len(calls_before_native):].decode().splitlines()]
    assert any(row["method"] == "thread/resume" for row in native_calls)
    assert not [row for row in native_calls if row["method"] in {"thread/start", "thread/inject_items", "thread/goal/set"}]
    replay, created = host.submit(binding["binding_id"], turn_instance_id="native-fixture-1", todo_id=todo_id,
        validation_command=validator)
    assert not created and replay["turn_id"] == accepted["turn_id"]
    with pytest.raises(ValueError, match="identity conflict"):
        host.submit(binding["binding_id"], turn_instance_id="native-fixture-1", todo_id="todo_other_work")
    assert capture.read_bytes() == calls


@pytest.mark.parametrize("provider", ["file", "sqlite"])
def test_managed_task_edit_after_planning_does_not_start_native_turn(steward, tmp_path, monkeypatch, provider):
    from loopx.cli_commands import turn_run_once

    service, session, actor, todo_id, _, capture = managed_fixture(steward, tmp_path, monkeypatch, provider)
    store, runtime, *_ = steward
    original_request = turn_run_once.prepare_turn_host_request
    revised = "[P1] Check the corrected readiness condition before continuing."
    edits = []

    def edit_after_planning(*args, **kwargs):
        prepared = original_request(*args, **kwargs)
        assert args[0].host == "codex-app-server"
        edits.append(cli(runtime, "todo", "update", "--goal-id", actor["goal_id"],
            "--todo-id", todo_id, "--agent-id", actor["agent_id"], "--text", revised))
        return prepared

    monkeypatch.setattr(turn_run_once, "prepare_turn_host_request", edit_after_planning)
    before = capture.read_bytes()
    accepted, created = service.submit(session["session_id"], agent_id=actor["agent_id"],
        operation_id="changed-task-before-native-launch", todo_id=todo_id)
    assert created
    completed = runtime.wait_for_turn(session_id=accepted["session_id"], turn_id=accepted["turn_id"], timeout_sec=90)
    result = completed["response"]["native_loopx"]
    assert len(edits) == 1 and edits[0]["ok"]
    assert not result["ok"] and "current_turn_work_changed" in json.dumps(result), result
    calls = [json.loads(line) for line in capture.read_bytes()[len(before):].splitlines()]
    assert all(row["method"] != "turn/start" for row in calls)
    assert store.load_session(session["session_id"])["upstream_thread_id"] == session["upstream_thread_id"]
    current = cli(runtime, "todo", "list", "--goal-id", actor["goal_id"], "--todo-id", todo_id)["todo"]
    assert current["text"] == revised and not current["done"]
    index = Path(runtime.coordination_runtime_root) / "goals" / actor["goal_id"] / "runs/index.jsonl"
    assert not index.exists() or "quota_slot_spent" not in index.read_text()


def test_unselected_or_unavailable_work_does_not_invoke_the_model(steward, tmp_path, monkeypatch):
    sid, actor, _ = prepare(steward, "sqlite", tmp_path, monkeypatch)
    store, runtime, _, _, binding, capture, _ = steward
    before = capture.read_bytes()
    accepted, _ = StewardTurnHost(runtime).submit(binding["binding_id"],
        turn_instance_id="missing-work", todo_id="todo_no_such_work")
    completed = finish(runtime, accepted)
    result = completed["response"]["native_loopx"]
    assert not result["ok"]
    # Ensuring an adapter may read/resume the existing thread; it must never
    # start model work or change the selected Todo when native admission fails.
    calls = [json.loads(line) for line in capture.read_text()[len(before.decode()):].splitlines()]
    assert not [row for row in calls if row["method"] == "turn/start"]
    assert not result.get("effects", {}).get("quota_spent")


@pytest.mark.parametrize("fault", ["busy", "queued", "revoked", "stopped_goal", "wrong_actor", "host_closed"])
def test_native_dispatch_refuses_before_model_or_kernel_when_original_context_is_unavailable(steward, tmp_path, monkeypatch, fault):
    sid, actor, _ = prepare(steward, "file", tmp_path, monkeypatch)
    store, runtime, provider, transport, binding, capture, _ = steward
    if fault == "busy":
        store.update_session(sid, active_turn_id="f" * 32)
    elif fault == "queued":
        store.create_queued_turn(sid, client_turn_id="human-followup", message="Keep the original user first", origin="web")
    elif fault == "revoked":
        provider.owner_ready = False
    elif fault == "stopped_goal":
        data = json.loads(runtime.registry_path.read_text())
        data["goals"][0]["activation"] = dict(STOPPED_ACTIVATION)
        runtime.registry_path.write_text(json.dumps(data))
    elif fault == "host_closed":
        runtime.close()
    else:
        data = transport.bindings.read()
        data["bindings"][-1]["managed_actor"]["source_ref"] = "0" * 24
        transport.bindings.path.write_text(json.dumps(data))
    before = capture.read_bytes()
    with pytest.raises((ValueError, KeyError)):
        StewardTurnHost(runtime).submit(binding["binding_id"], turn_instance_id="native-rejected")
    assert capture.read_bytes() == before


@pytest.mark.parametrize("fault", ["revoked", "retargeted", "closed_turn"])
def test_late_model_result_cannot_commit_after_the_original_source_changes(steward, tmp_path, monkeypatch, fault):
    sid, actor, added = prepare(steward, "sqlite", tmp_path, monkeypatch)
    store, runtime, provider, transport, binding, capture, _ = steward
    todo_id = added.get("todo_id") or added.get("todo", {})["todo_id"]
    from loopx.capabilities.native_chat.codex_adapter import CodexAppServerAdapter
    original_start = CodexAppServerAdapter.start_turn

    def late(adapter, message, sink, **kwargs):
        response = original_start(adapter, message, sink, **kwargs)
        if fault == "revoked":
            provider.owner_ready = False
        elif fault == "retargeted":
            current = transport.bindings.read()
            current["bindings"][-1]["managed_actor"]["source_ref"] = "0" * 24
            transport.bindings.path.write_text(json.dumps(current))
        else:
            active = store.load_session(sid)["active_turn_id"]
            store.update_turn(sid, active, status="interrupted")
        return response

    monkeypatch.setattr(CodexAppServerAdapter, "start_turn", late)
    host = StewardTurnHost(runtime)
    accepted, _ = host.submit(binding["binding_id"], turn_instance_id="late-original-source", todo_id=todo_id)
    completed = finish(runtime, accepted)
    result = completed.get("response", {}).get("native_loopx") if completed.get("response") else None
    if result:
        assert not result["ok"] and not result["effects"]["state_written"]
        assert not result["effects"]["quota_spent"]
    else:
        assert completed["status"] == "interrupted"
    before = capture.read_bytes()
    if fault == "retargeted":
        with pytest.raises(ValueError):
            host.submit(binding["binding_id"], turn_instance_id="late-original-source", todo_id=todo_id)
    else:
        assert not host.submit(binding["binding_id"], turn_instance_id="late-original-source", todo_id=todo_id)[1]
    assert capture.read_bytes() == before


def test_new_native_user_gate_wins_immediately_before_app_server_dispatch(steward, tmp_path, monkeypatch):
    sid, actor, added = prepare(steward, "sqlite", tmp_path, monkeypatch)
    store, runtime, _, _, binding, capture, _ = steward
    todo_id = added.get("todo_id") or added.get("todo", {})["todo_id"]
    from loopx.capabilities.native_chat.codex_adapter import CodexAppServerAdapter
    original_start = CodexAppServerAdapter.start_turn

    def gated(adapter, message, sink, **kwargs):
        cli(runtime, "todo", "add", "--goal-id", actor["goal_id"], "--role", "user",
            "--text", "Synthetic owner gate before model dispatch.", "--task-class", "user_gate",
            "--goal-bound", "--execute")
        return original_start(adapter, message, sink, **kwargs)

    monkeypatch.setattr(CodexAppServerAdapter, "start_turn", gated)
    before = capture.read_bytes()
    accepted, _ = StewardTurnHost(runtime).submit(binding["binding_id"],
        turn_instance_id="gate-before-native-dispatch", todo_id=todo_id)
    completed = finish(runtime, accepted)
    result = completed["response"]["native_loopx"]
    assert not result["ok"] and not result.get("effects", {}).get("quota_spent"), result
    calls = [json.loads(line) for line in capture.read_bytes()[len(before):].decode().splitlines()]
    assert not [row for row in calls if row["method"] == "turn/start"]


def test_inventory_replacement_during_context_read_never_forks_the_original_native_thread(steward, tmp_path, monkeypatch):
    sid, actor, _ = prepare(steward, "file", tmp_path, monkeypatch)
    store, runtime, _, _, binding, capture, _ = steward
    import loopx.chat.coordination as coordination
    prepare_context = coordination.prepare_turn_context

    def changed(*args, **kwargs):
        current = json.loads(runtime.registry_path.read_text())
        current["goals"][0]["creation_operation_id"] += ".replacement"
        runtime.registry_path.write_text(json.dumps(current))
        return prepare_context(*args, **kwargs)

    monkeypatch.setattr(coordination, "prepare_turn_context", changed)
    before = capture.read_bytes()
    thread = store.load_session(sid)["upstream_thread_id"]
    accepted, _ = StewardTurnHost(runtime).submit(binding["binding_id"], turn_instance_id="context-source-replaced")
    completed = finish(runtime, accepted)
    assert completed["status"] == "failed" and completed["error_code"] == "manager_authorization_unavailable"
    calls = [json.loads(line) for line in capture.read_bytes()[len(before):].decode().splitlines()]
    assert not [row for row in calls if row["method"] in {"thread/start", "turn/start", "thread/inject_items"}]
    assert store.load_session(sid)["upstream_thread_id"] == thread


@pytest.mark.parametrize("provider", ["file", "sqlite"])
def test_managed_host_does_not_borrow_another_execution_lease(steward, tmp_path, monkeypatch, provider):
    service, session, actor, todo_id, _, capture = managed_fixture(steward, tmp_path, monkeypatch, provider)
    store, runtime, *_ = steward
    original = cli(runtime, "task-lease", "acquire", "--goal-id", actor["goal_id"],
        "--todo-id", todo_id, "--owner", actor["agent_id"], "--idempotency-key", "another-execution")["lease"]
    before_calls = capture.read_bytes()
    accepted, _ = service.submit(session["session_id"], agent_id=actor["agent_id"],
        operation_id="lease-conflict", todo_id=todo_id)
    failed = finish(runtime, accepted)
    assert failed["status"] == "failed"
    calls = [json.loads(row) for row in capture.read_bytes()[len(before_calls):].splitlines()]
    assert not [row for row in calls if row["method"] == "turn/start"]
    retained = cli(runtime, "task-lease", "inspect", "--goal-id", actor["goal_id"], "--todo-id", todo_id)
    assert retained["active"] is True and retained["lease"] == original
    assert store.load_session(session["session_id"])["upstream_thread_id"] == session["upstream_thread_id"]


def test_native_steward_advancement_and_report_run_on_qualified_antigravity_fallback(steward, tmp_path, monkeypatch):
    import re
    from test_chat_manager_model_adoption import configure
    from test_native_steward_reports import configured, fake_report_model
    from loopx.capabilities.native_chat.antigravity_adapter import AntigravityAdapter
    from loopx.capabilities.native_chat.steward_monitor import pump_steward_monitors
    from loopx.chat_manager import steward_machine_defaults

    sid, actor, reports, _ = configured(steward, tmp_path, monkeypatch, "sqlite")
    store, runtime, _, transport, binding, capture, workspace = steward
    configure(runtime.coordination_runtime_root, model="gpt-6.2-sol", effort="xhigh", endpoint="codex", policy="flexible")
    defaults = steward_machine_defaults(runtime)
    added = cli(
        runtime,
        "todo",
        "add",
        "--goal-id",
        actor["goal_id"],
        "--role",
        "agent",
        "--text",
        "Advance native steward triage on Carbon fallback.",
        "--claimed-by",
        "steward",
        "--action-kind",
        "inspect",
        "--continuation-policy",
        "same_agent_non_delivery",
        "--execute",
    )
    session = store.load_session(sid)
    orig_thread = session["upstream_thread_id"]
    turn_switch, _ = store.create_turn(sid, client_turn_id="fallback-switch", message="Failover to Antigravity")
    store.update_turn(sid, turn_switch["turn_id"], status="queued")
    store.update_session(sid, status="ready", active_turn_id=turn_switch["turn_id"], agent_model_id="gpt-6.2-sol")
    session = store.load_session(sid)
    allocation = {
        "schema_version": "manager_executor_allocation_v0",
        "selection_policy": "flexible",
        "allocation_reason": "flexible_availability_fallback",
        "executor_endpoint": "antigravity",
        "executor_endpoint_source": "flexible_pool",
        "executor_endpoint_default_reason": "",
        "configured_endpoint": "codex",
        "eligible_endpoints": ["codex", "antigravity"],
        "configuration_revision": defaults["configuration_revision"],
        "available": True,
        "model": "gemini-4-carbon-high",
        "model_source": "vendor_default",
        "reasoning_effort": "high",
        "configured_model": "gpt-6.2-sol",
        "configured_reasoning_effort": "xhigh",
    }
    store.update_session(
        sid,
        status="ready",
        active_turn_id=turn_switch["turn_id"],
        expected_upstream_thread_id=orig_thread,
        agent_id="antigravity",
        executor_endpoint_id="antigravity",
        adapter_kind="antigravity_ls",
        upstream_mode="default",
        upstream_thread_id="ag-cascade-1",
        agent_model_id="gemini-4-carbon-high",
        agent_reasoning_effort="high",
        manager_executor_allocation=allocation,
        upstream_context_history=[
            *(session.get("upstream_context_history") or []),
            {
                "thread_id": orig_thread,
                "manager_context_version": session.get("manager_context_version"),
                "agent_id": "codex",
                "agent_model_id": "gpt-6.2-sol",
            },
        ],
    )
    store.update_turn(sid, turn_switch["turn_id"], status="completed")
    store.update_session(sid, active_turn_id=None)
    if sid in runtime.adapters:
        runtime.adapters.pop(sid).close_session()

    guards = []

    def fake_start(cls, *, work_dir, objective, resume_thread_id=None, history=None,
                   runtime_profile="restricted", team_plan_context=None, executor_model=None,
                   env=None, idle_timeout_sec=None, hard_timeout_sec=None):
        return cls(
            work_dir=work_dir,
            objective=objective,
            cascade_id=resume_thread_id or "ag-cascade-1",
            ls_url="http://127.0.0.1:1",
            csrf_token="tok",
            model_id=(executor_model or {}).get("model") or "gemini-4-carbon-high",
            model_placeholder="MODEL_PLACEHOLDER_M427",
            reasoning_effort="high",
            runtime_profile=runtime_profile,
        )

    def fake_turn(self, message, event_sink=None, **_kwargs):
        with (self._launch_guard() if self._launch_guard is not None else contextlib.nullcontext()):
            guards.append((type(self).__name__, self._steward_report_reader is not None))
            match = re.search(r'"editorial_request_path":\s*"([^"\n]+)"', message)
            if match:
                body = fake_report_model({"input": [{"text": message}]})
            else:
                body = json.dumps({
                    "result_kind": "validated_completion",
                    "classification": "steward_triage",
                    "summary": "Steward triage completed on Antigravity Carbon.",
                    "next_action": "Continue monitoring.",
                    "delivery_batch_scale": "single_surface",
                    "delivery_outcome": "outcome_progress",
                    "vision_unchanged_reason": "Current steward route holds.",
                    "work_evidence": ["Observed Goal state on Antigravity fallback"],
                    "validation_evidence": ["Scoped readback verified"],
                    "steward_user_actions": [{
                        "dedupe_key": "ag-fallback-digest",
                        "priority": "P1",
                        "text": "Review batched Carbon digest.",
                    }],
                }, ensure_ascii=False)
            return {"message": body}

    monkeypatch.setattr(AntigravityAdapter, "start", classmethod(fake_start))
    monkeypatch.setattr(AntigravityAdapter, "start_turn", fake_turn)

    before_codex = capture.read_bytes()
    assert transport.managed_steward.health(binding["binding_id"])["execution_available"] is True

    # 1. Native report window runs and publishes via AntigravityAdapter + _steward_report_reader.
    report_turn = pump_steward_monitors(runtime)[0]
    report_done = finish(runtime, report_turn)
    assert report_done["status"] == "completed", report_done
    assert report_done["response"]["native_loopx"].get("status") == "committed", report_done
    assert transport.steward_reports.reconcile() == 1
    assert reports.health(binding["binding_id"])["publication_verified"] is True

    # 2. Native steward advancement runs via AntigravityAdapter without CodexAppServerAdapter error.
    adv_turn, _ = StewardTurnHost(runtime).submit(
        binding["binding_id"],
        turn_instance_id="advancement-on-carbon",
        todo_id=added["todo_id"],
    )
    adv_done = finish(runtime, adv_turn)
    assert adv_done["status"] == "completed", adv_done
    assert adv_done["response"]["native_loopx"].get("status") == "committed", adv_done
    assert adv_done["response"].get("steward_user_action_receipts")
    assert guards == [("AntigravityAdapter", True), ("AntigravityAdapter", False)]
    assert capture.read_bytes() == before_codex


def test_report_failure_proof_lock_and_contradiction_lifecycle(tmp_path, monkeypatch):
    from datetime import datetime, timezone
    from types import SimpleNamespace
    import loopx.capabilities.native_chat.report_failure_proof as proof_module
    from pathlib import Path
    from loopx.capabilities.native_chat.report_failure_proof import (
        CONTRADICTED_REPORT_FAILURES,
        REPORT_FAILURE_PROOF,
        contradict_report_failure,
        handle_contradicted_report_observation,
        is_report_failure_contradicted,
        read_retained_report_failure,
        retain_report_failure,
    )
    from loopx.capabilities.periodic_report.cadence_journal import admit_cadence_window, cadence_journal_path
    from loopx.capabilities.periodic_report.private_generation import attempt_directory
    from loopx.file_lock import exclusive_file_lock

    subscription = {
        "enabled": True,
        "profile_preset": "portfolio-progress",
        "effective_revision": "sha256:" + "1" * 64,
        "schedule": {
            "schema_version": "periodic_report_schedule_v0",
            "schedule_id": "daily-report",
            "timezone": "UTC",
            "rrule": "FREQ=DAILY;BYHOUR=9;BYMINUTE=0",
            "start_date": "2026-01-01",
        },
    }
    window = admit_cadence_window(
        runtime_root=tmp_path,
        goal_id="goal-1",
        agent_id="agent-1",
        subscription=subscription,
        now=datetime(2026, 1, 2, 10, tzinfo=timezone.utc),
    )["window"]
    original = {
        "origin": "native_loopx",
        "loopx_execution": True,
        "status": "completed",
        "session_id": "sess-1",
        "turn_id": "chat-turn-1",
        "upstream_turn_id": "codex-turn-1",
        "loopx_request": {
            "actor": {"session_id": "sess-1", "goal_id": "goal-1", "agent_id": "agent-1"},
            "work_kind": "report",
            "report_window_id": window["window_id"],
            "report_subscription_revision": window["subscription_revision"],
            "turn_instance_id": "report." + window["window_id"],
        },
        "response": {
            "native_loopx": {
                "status": "failed",
                "result_kind": "host_failure",
                "host_failure": {"retryable": False, "kind": "unknown"},
            }
        },
    }
    store = SimpleNamespace(load_turn=lambda sid, tid: original if (sid, tid) == ("sess-1", "chat-turn-1") else None)
    folder = attempt_directory(tmp_path, window)
    folder.mkdir(parents=True)
    proof_path = folder / REPORT_FAILURE_PROOF
    valid_proof = {"thread_id": "thread-1", "turn_id": "codex-turn-1", "only_original_user_item": True}

    # Held generation.lock blocks un-locked writes; generation_locked=True writes under caller's held lock.
    with exclusive_file_lock(folder / "generation.lock", operation="busy"):
        retain_report_failure(tmp_path, store, original, window, valid_proof)
        assert not proof_path.exists()
        retain_report_failure(tmp_path, store, original, window, valid_proof, generation_locked=True)
        assert read_retained_report_failure(tmp_path, original, window) is True
        assert is_report_failure_contradicted(tmp_path, original, window) is False

    # Contradiction write failure neutralizes any prior retained positive proof before raising OSError.
    with monkeypatch.context() as broken:
        def fail_write(*_args, **_kwargs):
            raise OSError("disk full")

        broken.setattr(proof_module, "atomic_write_json", fail_write)
        with pytest.raises(OSError, match="disk full"):
            contradict_report_failure(tmp_path, store, original, window, {"contradicted": True, "turn_id": "codex-turn-1"})
        assert not proof_path.exists()
        assert read_retained_report_failure(tmp_path, original, window) is False
        assert is_report_failure_contradicted(tmp_path, original, window) is False

    # Re-retain positive proof, verify missing readback raises OSError, then succeed cleanly.
    retain_report_failure(tmp_path, store, original, window, valid_proof)
    assert read_retained_report_failure(tmp_path, original, window) is True
    with monkeypatch.context() as noop_write:
        noop_write.setattr(proof_module, "atomic_write_json", lambda *_a, **_kw: None)
        with pytest.raises(OSError, match="readback"):
            contradict_report_failure(tmp_path, store, original, window, {"contradicted": True, "turn_id": "codex-turn-1"})
        assert not proof_path.exists()
    retain_report_failure(tmp_path, store, original, window, valid_proof)

    # Non-explicit contradiction observations never persist contradiction.
    handle_contradicted_report_observation(
        tmp_path, store, original, window, ["thread-1"],
        {"contradicted": True, "thread_id": "thread-1", "turn_id": "codex-turn-1"},
    )
    assert read_retained_report_failure(tmp_path, original, window) is True
    assert is_report_failure_contradicted(tmp_path, original, window) is False

    # Contradiction fails loudly on parent ledger lock contention, invalid inputs, or changed original Turn.
    ledger_path = cadence_journal_path(tmp_path, "goal-1").parent / CONTRADICTED_REPORT_FAILURES
    with pytest.raises(ValueError):
        contradict_report_failure(tmp_path, store, original, window, {"contradicted": True, "turn_id": "other-turn"})
    with pytest.raises(RuntimeError):
        contradict_report_failure(
            tmp_path, SimpleNamespace(load_turn=lambda _s, _t: None), original, window,
            {"contradicted": True, "turn_id": "codex-turn-1"},
        )
    with exclusive_file_lock(ledger_path, operation="busy-ledger"):
        with pytest.raises(OSError):
            contradict_report_failure(tmp_path, store, original, window, {"contradicted": True, "turn_id": "codex-turn-1"})
        assert not proof_path.exists()
    retain_report_failure(tmp_path, store, original, window, valid_proof)
    assert read_retained_report_failure(tmp_path, original, window) is True

    # If attempt-level unlink raises PermissionError or generation.lock is busy, durable parent
    # contradiction still holds and blocks reading the stale user-only file.
    real_unlink = Path.unlink
    with monkeypatch.context() as deny_unlink:
        def fail_proof_unlink(self, missing_ok=False):
            if self == proof_path:
                raise PermissionError("operation not permitted")
            return real_unlink(self, missing_ok=missing_ok)

        deny_unlink.setattr(Path, "unlink", fail_proof_unlink)
        with exclusive_file_lock(folder / "generation.lock", operation="busy"):
            contradict_report_failure(tmp_path, store, original, window, {"contradicted": True, "turn_id": "codex-turn-1"})
            assert json.loads(proof_path.read_text(encoding="utf-8"))["only_original_user_item"] is True
            assert read_retained_report_failure(tmp_path, original, window) is False
            assert is_report_failure_contradicted(tmp_path, original, window) is True
        contradict_report_failure(tmp_path, store, original, window, {"contradicted": True, "turn_id": "codex-turn-1"})
        assert json.loads(proof_path.read_text(encoding="utf-8"))["only_original_user_item"] is True
        assert read_retained_report_failure(tmp_path, original, window) is False
        assert is_report_failure_contradicted(tmp_path, original, window) is True

    # Once attempt permissions recover, syncing replaces the attempt file too.
    contradict_report_failure(tmp_path, store, original, window, {"contradicted": True, "turn_id": "codex-turn-1"})
    assert read_retained_report_failure(tmp_path, original, window) is False
    assert is_report_failure_contradicted(tmp_path, original, window) is True
    assert json.loads(proof_path.read_text(encoding="utf-8"))["provider_thread_id"] == "thread-1"
    retain_report_failure(tmp_path, store, original, window, valid_proof)
    assert read_retained_report_failure(tmp_path, original, window) is False
    assert is_report_failure_contradicted(tmp_path, original, window) is True

    # Symlink proof and ledger paths are never read, unlinked, or overwritten.
    fresh_root = tmp_path / "symlink-check"
    fresh_window = admit_cadence_window(
        runtime_root=fresh_root,
        goal_id="goal-1",
        agent_id="agent-1",
        subscription=subscription,
        now=datetime(2026, 1, 2, 10, tzinfo=timezone.utc),
    )["window"]
    fresh_folder = attempt_directory(fresh_root, fresh_window)
    fresh_folder.mkdir(parents=True)
    fresh_proof_path = fresh_folder / REPORT_FAILURE_PROOF
    fresh_proof_path.symlink_to("foreign-target")
    contradict_report_failure(fresh_root, store, original, fresh_window, {"contradicted": True, "turn_id": "codex-turn-1"})
    assert fresh_proof_path.is_symlink()
    assert read_retained_report_failure(fresh_root, original, fresh_window) is False
    assert is_report_failure_contradicted(fresh_root, original, fresh_window) is True

    symlink_ledger = cadence_journal_path(fresh_root, "goal-1").parent / CONTRADICTED_REPORT_FAILURES
    symlink_ledger.unlink()
    symlink_ledger.symlink_to("foreign-ledger")
    with pytest.raises(OSError):
        contradict_report_failure(fresh_root, store, original, fresh_window, {"contradicted": True, "turn_id": "codex-turn-1"})
    assert symlink_ledger.is_symlink()
    assert read_retained_report_failure(fresh_root, original, fresh_window) is False
    assert is_report_failure_contradicted(fresh_root, original, fresh_window) is True
