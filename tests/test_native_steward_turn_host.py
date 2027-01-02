"""Original Chat + native kernel + File/SQLite; only the model/provider are synthetic."""
import contextlib
import hashlib
import io
import json
import os
import shlex
import subprocess
import sys
from pathlib import Path

import pytest

from test_native_steward_managed_mode import original, storage
from test_native_steward_private import steward as steward_fixture, finish
from loopx.entrypoint import main
from loopx.control_plane.effect_runtime import effect_runtime_request_scope
from loopx.capabilities.native_chat.steward_turn import StewardTurnHost
from tests.control_plane.canonical_authority_fixture import managed_module_sqlite_runtime


@pytest.fixture(scope="module", autouse=True)
def _module_sqlite_runtime(tmp_path_factory):
    """Share one disposable SQLite-enabled Effect runtime across this module."""
    with managed_module_sqlite_runtime(tmp_path_factory, "native-steward-turn-host-runtime"):
        yield


# Canonical stopped activation; the retired ``status: stopped`` field is now a
# registry protocol error that only the explicit upgrade decoder may consume.
STOPPED_ACTIVATION = {"schema_version": "loopx_goal_activation_v1", "state": "stopped",
                      "updated_at": "2026-01-01T00:00:00Z", "reason": "fixture stop"}

steward = steward_fixture


@effect_runtime_request_scope()
def _prepare_actor(steward, provider):
    """Pin the fixture source only during setup. Each test still exercises fresh requests."""
    sid, managed = original(steward)
    storage(steward[1], provider)
    binding = steward[4]
    plan = managed.prepare(binding["binding_id"], session_id=sid)["plan"]
    actor = managed.prepare(binding["binding_id"], session_id=sid,
        expected_plan_id=plan["plan_id"], execute=True)["actor"]
    return sid, actor


def managed_fixture(steward, tmp_path, monkeypatch, provider="file", *, validator=True,
                    validation_argv=None, legacy_command=None, candidate=None, read_only=False):
    _, actor = _prepare_actor(steward, provider)
    store, runtime, _, _, _, capture, _ = steward
    from loopx.agent_registry import load_goal_from_registry
    from loopx.capabilities.native_chat.steward_managed_mode import ManagedSessionTurn
    goal = load_goal_from_registry(runtime.registry_path, actor["goal_id"])
    workspace = Path(goal["repo"])
    with effect_runtime_request_scope():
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
    if callable(candidate):
        candidate = candidate(added["todo_id"])
    candidate = candidate or {"result_kind": "validated_completion", "classification": "implementation",
        "summary": "The synthetic readiness source is ready.", "next_action": "Continue the original authorized work.",
        "delivery_batch_scale": "implementation", "delivery_outcome": "outcome_progress",
        "vision_unchanged_reason": "The original task remains the current route.",
        "work_evidence": ["managed-source.txt contains the original readiness signal"],
        "validation_evidence": ["The task's independent validator checks the original readiness condition"]}
    source = fake.read_text().replace('"message": "Runtime response."', '"message": ' + repr(json.dumps(candidate)))
    fake.write_text(source)
    runtime.adapters.pop(session["session_id"]).close_session()
    if read_only:
        sid = session["session_id"]
        store.handoff_managed_session(
            store.load_session(sid), {"managed_permission_mode": "read_only"}, before_publish=lambda: None,
        )
        assert store.load_session(sid)["upstream_thread_id"] == session["upstream_thread_id"]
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
@pytest.mark.parametrize("todo_check", [True], ids=["combined"])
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


@pytest.mark.parametrize("observation", [True, False], ids=["observation", "refuse-completion"])
def test_managed_task_without_declared_checks_can_investigate_in_original_session(
    steward, tmp_path, monkeypatch, observation
):
    summary = "The readiness source contains one entry."
    candidate = {"result_kind": "wait", "summary": summary, "classification": "observation",
                 "next_action": "Check the remaining source."}
    service, session, actor, todo_id, _, capture = managed_fixture(
        steward, tmp_path, monkeypatch, validator=False, read_only=True, candidate=candidate if observation else None)
    store, runtime, *_ = steward
    sid = session["session_id"]
    start = capture.stat().st_size
    accepted, created = service.submit(sid, agent_id=actor["agent_id"], operation_id="observe", todo_id=todo_id)
    assert created
    finished = finish(runtime, accepted)
    response = finished["response"]
    native = response["native_loopx"]
    assert native["status"] == "stopped" and native["result_kind"] == "wait", native
    if observation:
        assert native["task_read_only"] is True
    assert native["effects"]["host_invoked"]
    assert not native["effects"]["state_written"] and not native["effects"]["quota_spent"]
    if observation:
        assert response["message"] == summary
    calls = [json.loads(line) for line in capture.read_bytes()[start:].splitlines()]
    starts = [call["params"] for call in calls if call["method"] == "turn/start"]
    assert len(starts) == 1 and starts[0]["sandboxPolicy"] == {"type": "readOnly", "networkAccess": False}
    todo = cli(runtime, "todo", "list", "--goal-id", actor["goal_id"], "--todo-id", todo_id)["todo"]
    assert todo["status"] == "open" and not todo["done"]
    recorded = capture.read_bytes()
    replay, created = service.submit(sid, agent_id=actor["agent_id"], operation_id="observe", todo_id=todo_id)
    assert not created and replay["turn_id"] == finished["turn_id"] and recorded == capture.read_bytes()
    assert store.load_session(sid)["upstream_thread_id"] == session["upstream_thread_id"]
    other_sessions = [row for row in store.list_sessions() if row["session_id"] != sid]
    assert other_sessions
    for other in other_sessions:
        assert service.inspect(other["session_id"], operation_id="observe")["turn"] is None


@pytest.mark.parametrize("provider", ["file", "sqlite"])
def test_managed_turn_reopens_on_owner_change_without_replaying(steward, tmp_path, monkeypatch, provider):
    from loopx.chat.agent import CodexChatAgentError

    service, session, actor, todo, _, capture = managed_fixture(
        steward, tmp_path, monkeypatch, provider=provider, validator=False,
        candidate={"result_kind": "wait", "classification": "observation",
                   "summary": "Recorded one observation.", "next_action": "Continue observing."})
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[1] / "packages/loopx-codex-provider-routing/src"))
    from loopx_codex_provider_routing import native

    owner = native.NativeAccounts(tmp_path / "owner")
    owner.root.mkdir(parents=True, mode=0o700)
    state = owner._load()
    state["policy"].update(enabled=True, slots=["first", "second"])
    state.update(adapter={"profile": {"home": str(session["codex_home"])}}, action="ready")
    native.atomic(owner.path, state)
    monkeypatch.setattr(native, "NativeAccounts", lambda root: owner)

    def status(_adapter, operation):
        assert operation == "status"
        if sample == "timeout":
            raise TimeoutError()
        return dict(current_login_matches=sample != "mismatch",
                    recovery_required=None if sample == "unknown" else sample == "recovery",
                    selection_revision="" if sample == "missing-revision" else slot,
                    active_slot=None if sample == "missing-slot" else slot)

    owner.transport = status
    sid = session["session_id"]
    for sample, slot, expected in (
        ("first", "first", ["thread/resume", "turn/start"]),
        ("warm", "first", ["turn/start"]),
        ("timeout", "first", []),
        ("mismatch", "first", []),
        ("recovery", "first", []),
        ("unknown", "first", []),
        ("missing-revision", "first", []),
        ("missing-slot", "first", []),
        ("pending", "first", []),
        ("interrupted", "first", []),
        ("recovered", "second", ["thread/resume", "turn/start"]),
    ):
        state["action"] = "handoff_interrupted" if sample == "interrupted" else "ready"
        state["intent"] = {"target": "second"} if sample == "pending" else None
        native.atomic(owner.path, state)
        offset = capture.stat().st_size
        args = dict(agent_id=actor["agent_id"], operation_id=sample, todo_id=todo)
        if not expected:
            with pytest.raises(CodexChatAgentError) as failure:
                service.submit(sid, **args)
            assert failure.value.error_code == "model_auth_unavailable"
            assert not steward[0].load_session(sid)["active_turn_id"]
        else:
            submitted, created = service.submit(sid, **args)
            assert created
            assert finish(steward[1], submitted)["response"]["native_loopx"]["effects"]["host_invoked"]
        calls = [json.loads(line) for line in capture.read_bytes()[offset:].splitlines()]
        assert [row["method"] for row in calls if row["method"] in ("thread/resume", "turn/start")] == expected
        assert steward[0].load_session(sid)["upstream_thread_id"] == session["upstream_thread_id"]


@pytest.fixture
def context_reads(monkeypatch):
    from loopx.capabilities import manager_context
    from loopx.capabilities.manager_context import execution, inspection
    from loopx.chat import manager_context as chat

    reads = []

    def observe(owner, name):
        original = getattr(owner, name)

        def measured(*args, **kwargs):
            if name == "build_goal_portfolio":
                reads.append("status" if kwargs.get("read_status", True) else "directory")
            else:
                reads.append(name)
            return original(*args, **kwargs)

        monkeypatch.setattr(owner, name, measured)

    observe(chat, "build_goal_portfolio")
    observe(manager_context, "authority")
    observe(execution, "catalog")
    observe(inspection, "manager_index")
    return reads


@pytest.mark.parametrize("provider", ["file", "sqlite"])
def test_managed_model_input_reaches_resumed_native_turn(steward, tmp_path, monkeypatch, provider, context_reads):
    service, session, actor, todo, _, capture = managed_fixture(
        steward, tmp_path, monkeypatch, provider=provider, validator=False,
        candidate={"result_kind": "wait", "classification": "observation",
                   "summary": "Recorded one observation.", "next_action": "Continue observing."})
    offset = capture.stat().st_size
    context_reads.clear()
    for operation in ("first-sample", "second-sample"):
        submitted, created = service.submit(session["session_id"], agent_id=actor["agent_id"],
            operation_id=operation, todo_id=todo)
        assert created
        assert finish(steward[1], submitted)["response"]["native_loopx"]["effects"]["host_invoked"]
    calls = [json.loads(line) for line in capture.read_bytes()[offset:].splitlines()]
    prompts = [row["params"]["input"][0]["text"] for row in calls if row["method"] == "turn/start"]
    assert len(prompts) == 2
    assert context_reads == []
    store, controller = steward[:2]
    sid = session["session_id"]
    history = store.events_after(sid, submitted["turn_id"], None)
    assert "manager.context" not in [e["kind"] for e in history]
    assert history[1]["payload"] == {"phase": "native_loopx_preparation"}
    reader = controller.adapters[sid].session.read_tool_handler
    # Verify the per-Turn reader still consults live scope before doing any work.
    original = store.load_session
    with monkeypatch.context() as revoked:
        revoked.setattr(store, "load_session", lambda sid: {**original(sid), "status": "closed"})
        assert reader("loopx_context_read", {"view": "sources"})["error"] == "authorization_changed"
    assert context_reads == []
    assert reader("loopx_context_read", {"view": "sources"})["rows"][0]["source_id"] == "local"
    assert not reader("loopx_context_read", {"view": "todos", "goal_id": "outside"})["ok"]
    assert not reader("loopx_context_read", {"view": "agents", "source_id": "ssh:other"})["ok"]
    assert reader("loopx_context_read", {"view": "todos", "goal_id": actor["goal_id"]})["ok"]
    assert context_reads.count("directory") == 1
    assert "Turn request:" in prompts[0]
    assert '"continuity_basis":"captured_file"' in prompts[1]
    assert '"goal_boundary":' in prompts[1]
    for prompt in prompts:
        assert '"requires_parent_approval"' not in prompt
        assert "Proceed within the admitted task by default." in prompt
        assert "branch push or PR creation/update" not in prompt
        assert "Publication still requires authorization" not in prompt
        assert "denials and revocations" in prompt
        assert "separate gates for merge, release, deployment and production" not in prompt
    assert len(prompts[1].encode()) < len(prompts[0].encode())


@pytest.mark.parametrize("declared", [True, False])
def test_managed_task_reports_its_observed_blocker_and_next_action(steward, tmp_path, monkeypatch, declared):
    summary = "The verification input is missing."
    next_action = "Attach the signed verification input."
    candidate = {"result_kind": "user_action_required", "classification": "missing_input",
                 "summary": summary, "next_action": next_action}
    service, session, actor, todo_id, _, _ = managed_fixture(
        steward, tmp_path, monkeypatch, validator=declared, candidate=candidate)
    sid = session["session_id"]
    turn, created = service.submit(sid, agent_id=actor["agent_id"], operation_id="missing-input", todo_id=todo_id)
    assert created
    response = finish(steward[1], turn)["response"]
    native = response["native_loopx"]
    assert native["status"] == "stopped" and native["result_kind"] == "user_action_required"
    assert native["effects"]["host_invoked"] and not native["effects"]["state_written"]
    assert not native["effects"]["quota_spent"] and response["gate"] is None
    assert response["message"] == summary + "\n\n" + next_action
    replay, created = service.submit(sid, agent_id=actor["agent_id"], operation_id="missing-input", todo_id=todo_id)
    assert not created and replay["response"]["message"] == response["message"]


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


@pytest.mark.parametrize("provider", ["sqlite"])
@pytest.mark.parametrize("fault", ["goal-failed", "checker-after", "progress"])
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


def test_native_postcheck_source_fence_rejects_a_successful_old_check(steward, tmp_path, monkeypatch):
    from loopx.control_plane.turn_driver.command_validation import CanonicalTurnTaskValidation

    service, session, actor, todo_id, observation, _ = managed_fixture(steward, tmp_path, monkeypatch)
    runtime = steward[1]
    checker, _ = configure_native_goal_check(runtime, actor, todo_id, observation)
    build = CanonicalTurnTaskValidation.build_validator
    observed = []

    def interrupted(self, **kwargs):
        validate = build(self, **kwargs)

        def after_model(plan, result):
            checks = self.task_validator

            def changed_after_checks(plan, result):
                receipt = checks(plan, result)
                observed.append(receipt["status"])
                checker.write_text("raise SystemExit(0)\n")
                return receipt

            self.task_validator = changed_after_checks
            return validate(plan, result)

        return after_model

    monkeypatch.setattr(CanonicalTurnTaskValidation, "build_validator", interrupted)
    accepted, _ = service.submit(session["session_id"], agent_id=actor["agent_id"],
        operation_id="post-check-fence", todo_id=todo_id)
    native = finish(runtime, accepted)["response"]["native_loopx"]
    assert observed == ["passed"]
    assert native["status"] == "failed", native
    assert not native["effects"]["state_written"] and not native["effects"]["quota_spent"]


@pytest.mark.parametrize("provider", ["file", "sqlite"])
@pytest.mark.parametrize("fault", ["unregistered", "revoked", "stopped"])
def test_managed_identity_rejections_do_not_create_or_resume_a_host(steward, tmp_path, monkeypatch, provider, fault):
    _, session, actor, _, _, capture = managed_fixture(steward, tmp_path, monkeypatch, provider)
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
@pytest.mark.parametrize("explicit_selection", [True], ids=["ready"])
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
    [resume] = [row["params"] for row in calls if row["method"] == "thread/resume"]
    transport = resume.get("config", {}).get("shell_environment_policy", {}).get("set", {})
    assert transport.get("LOOPX_EFFECT_RUNTIME_TRANSPORT") == ("stdio" if os.name == "posix" else None)

    if os.name == "posix":
        [request] = [row["params"] for row in calls if row["method"] == "turn/start"]
        [native_text] = [entry["text"] for entry in request["input"] if entry["type"] == "text"]
        prompt = native_text.split("Turn request:\n", 1)[1]
        model_input, _ = json.JSONDecoder().raw_decode(prompt)
        details = model_input["detail_ref"]
        capture_ref = details["captured_decision"]
        private_capture = Path(capture_ref["path"])
        original_capture = private_capture.read_bytes()
        assert capture_ref["sha256"] == hashlib.sha256(original_capture).hexdigest()
        reader = [*shlex.split(details["context_read"]), "--select", "/selected_todo/todo_id"]
        assert reader[reader.index("--capture-sha256") + 1] == capture_ref["sha256"]

        def read_original():
            return subprocess.run(reader, cwd=observation.parent, text=True, capture_output=True,
                                  env={**os.environ, **transport}, check=False, timeout=30)

        readback = read_original()
        assert readback.returncode == 0, readback.stdout + readback.stderr
        page = json.loads(readback.stdout)
        assert page["sha256"] == capture_ref["sha256"]
        resumed, _ = json.JSONDecoder().raw_decode(page["content"])
        assert resumed["selections"] == [{"pointer": "/selected_todo/todo_id", "value": todo_id}]
        try:
            private_capture.write_bytes(original_capture + b" ")
            assert read_original().returncode != 0
            private_capture.unlink()
            assert read_original().returncode != 0
        finally:
            private_capture.write_bytes(original_capture)
        recovered = read_original()
        assert recovered.returncode == 0
        assert json.loads(recovered.stdout)["content"] == page["content"]
    assert not [row for row in calls if row["method"] in {"thread/start", "thread/goal/set", "thread/inject_items"}]
    after_calls = capture.read_bytes()
    replay, created = service.submit(sid, agent_id=actor["agent_id"], operation_id="local-native-1", todo_id=requested_todo)
    assert not created and replay["turn_id"] == accepted["turn_id"] and capture.read_bytes() == after_calls
    assert service.inspect(sid, operation_id="local-native-1")["turn"]["turn_id"] == accepted["turn_id"]
    with pytest.raises(ValueError, match="identity conflict"):
        service.submit(sid, agent_id=actor["agent_id"], operation_id="local-native-1", todo_id="todo_other")


@pytest.mark.parametrize("provider", ["file", "sqlite"])
def test_managed_goal_continuation_rejects_early_fold_before_host_dispatch(steward, tmp_path, monkeypatch, provider):
    from loopx.capabilities.native_chat import managed_goal_continuation as continuation

    service, session, owner, task, _, capture = managed_fixture(steward, tmp_path, monkeypatch, provider)
    store, runtime, *_ = steward
    sid, agent = session["session_id"], owner["agent_id"]
    registry = json.loads(runtime.registry_path.read_text())
    goal = next(row for row in registry["goals"] if row["id"] == owner["goal_id"])
    field, value = ("min_net_savings_tokens", 4095) if provider == "file" else ("cold_prefill_amortization_tokens", 0)
    goal.setdefault("policy", {})["turn_execution"] = {
        "semantic_unit_fold": {"enabled": True, "workload_class": "routine_smoke", field: value},
    }
    runtime.registry_path.write_text(json.dumps(registry))
    service.configure_continuation(sid, agent_id=agent, continue_goal=True)
    actor = service._request(sid, agent, "preview")["actor"]
    before = capture.stat().st_size
    pending = continuation.advance_idle_session(service, actor)
    assert pending
    finish(runtime, pending)
    result = next(row["payload"] for row in store.events_after(sid, pending["turn_id"], None)
                  if row["kind"] == "native_loopx.result")
    assert result["ok"] is False and field in result["error"]
    assert result["effects"]["host_invoked"] is False and result["effects"]["quota_spent"] is False
    # The adapter may reconnect to the thread before Core evaluates the policy.
    methods = [json.loads(line)["method"] for line in capture.read_bytes()[before:].splitlines()]
    assert not {"turn/start", "thread/start", "thread/inject_items", "thread/goal/set"}.intersection(methods)
    assert cli(runtime, "todo", "list", "--goal-id", owner["goal_id"], "--todo-id", task)["todo"]["status"] == "open"

    # An interactive Turn in the same session still uses the original explicit policy.
    service.configure_continuation(sid, agent_id=agent, continue_goal=False)
    turn, created = service.submit(sid, agent_id=agent, operation_id="interactive", todo_id=task)
    assert created
    receipt = finish(runtime, turn)["response"]["native_loopx"]
    assert receipt["status"] == "committed" and receipt["effects"]["quota_spent"]
    calls = [json.loads(line)["method"] for line in capture.read_bytes()[before:].splitlines()]
    assert calls.count("turn/start") == 1
    assert store.load_session(sid)["upstream_thread_id"] == session["upstream_thread_id"]


@pytest.mark.parametrize("explicit,mode,sandbox", [
    (False, "workspace_write", "workspaceWrite"), (True, "workspace_write", "workspaceWrite"),
    (False, "read_only", "readOnly"), (False, "unrestricted_explicit", "dangerFullAccess"),
])
def test_managed_native_replans_without_a_todo_validator(steward, tmp_path, monkeypatch, explicit, mode, sandbox):
    from loopx.configure_goal import configure_goal

    service, session, actor, first_todo, _, capture = managed_fixture(steward, tmp_path, monkeypatch, "sqlite")
    store, runtime, *_ = steward
    sid = session["session_id"]
    assert configure_goal(registry_path=runtime.registry_path, goal_id=actor["goal_id"],
                          execution_replan_after_turns=1, execute=True)["ok"]
    first, _ = service.submit(sid, agent_id=actor["agent_id"], operation_id="first", todo_id=first_todo)
    assert finish(runtime, first)["response"]["native_loopx"]["status"] == "committed"
    next_todo = cli(runtime, "todo", "add", "--goal-id", actor["goal_id"], "--role", "agent",
                    "--text", "Check the next source.", "--action-kind", "validate",
                    "--claimed-by", actor["agent_id"], "--execute")["todo_id"]

    # A launch can reach its first native invocation while only planning is admitted.
    from loopx.chat.attachments import persist_session_initial_input
    from loopx.chat.store import _atomic_write_json
    persist_session_initial_input(
        store._session_dir(sid), initial_input={"text": "original launch context", "attachments": []},
        atomic_write=_atomic_write_json, now_iso=session["created_at"],
    )

    if mode != "workspace_write":
        store.handoff_managed_session(store.load_session(sid), {"managed_permission_mode": mode}, before_publish=lambda: None)
    if mode == "unrestricted_explicit":
        from loopx.capabilities.native_chat import codex_adapter
        monkeypatch.setattr(codex_adapter, "host_network_sandbox_disabled", lambda: False)
        fake = Path(runtime.codex_bin)
        fake.write_text(fake.read_text().replace('    elif method == "turn/start":',
            '    elif method == "config/read":\n        result = {"config": {}}\n    elif method == "turn/start":'))
        runtime.adapters.pop(sid).close_session()

    # The model tries to complete work while only a replan is admitted.
    # Filesystem access grants no authority to complete that Todo.
    before = capture.stat().st_size
    turn, _ = service.submit(sid, agent_id=actor["agent_id"], operation_id="pending-review",
                             todo_id=next_todo if explicit else None)
    done = finish(runtime, turn)
    result = done["response"]["native_loopx"]
    if explicit:
        result = next(row["payload"] for row in store.events_after(sid, turn["turn_id"], None)
                      if row["kind"] == "native_loopx.replan_result")
    assert result["result_kind"] == "wait", result
    assert result["effects"]["host_invoked"] and not result["effects"]["quota_spent"]
    calls = [json.loads(line) for line in capture.read_bytes()[before:].splitlines()]
    invocations = [call["params"] for call in calls if call["method"] == "turn/start"]
    assert len(invocations) == 1
    assert invocations[0]["sandboxPolicy"]["type"] == sandbox
    assert store.load_session(sid)["upstream_thread_id"] == session["upstream_thread_id"]
    text = invocations[0]["input"][0]["text"]
    assert "Do not repeat a submission" in text
    assert "Steward governance replan context" in text
    assert text.count("original launch context") == 1
    assert store.load_unconsumed_initial_input(sid) is None
    assert "You are the execution agent for a confirmed LoopX Task" not in text
    assert cli(runtime, "todo", "list", "--goal-id", actor["goal_id"], "--todo-id", next_todo)["todo"]["status"] == "open"


def _review_due(steward, tmp_path, monkeypatch, provider):
    from loopx.configure_goal import configure_goal

    service, row, owner, task, _, capture = managed_fixture(steward, tmp_path, monkeypatch, provider)
    store, runtime, *_ = steward
    sid = row["session_id"]
    assert configure_goal(registry_path=runtime.registry_path, goal_id=owner["goal_id"],
                          execution_replan_after_turns=1, execute=True)["ok"]
    first, _ = service.submit(sid, agent_id=owner["agent_id"], operation_id="first", todo_id=task)
    assert finish(runtime, first)["response"]["native_loopx"]["status"] == "committed"
    cli(runtime, "todo", "add", "--goal-id", owner["goal_id"], "--role", "agent",
        "--text", "Check the successor.", "--action-kind", "validate",
        "--claimed-by", owner["agent_id"], "--execute")
    service.configure_continuation(sid, agent_id=owner["agent_id"], continue_goal=True)
    actor = service._request(sid, owner["agent_id"], "preview")["actor"]
    return service, owner, capture, actor


def test_review_rechecks_member_permission_before_host_write(steward, tmp_path, monkeypatch):
    from loopx.capabilities.native_chat import managed_goal_continuation as continuation
    from loopx.capabilities.native_chat.codex_adapter import CodexAppServerAdapter

    store, runtime, *_ = steward
    service, _, capture, actor = _review_due(steward, tmp_path, monkeypatch, "sqlite")
    start = CodexAppServerAdapter.start_native_task_turn
    load = store.load_session
    observed = []

    def revoke(adapter, prompt, sink, policy, **kwargs):
        observed.append(policy["type"])

        def latest(sid, *args, **options):
            row = load(sid, *args, **options)
            return {**row, "managed_permission_mode": "read_only"} if sid == actor["session_id"] else row

        with monkeypatch.context() as patch:
            patch.setattr(store, "load_session", latest)
            return start(adapter, prompt, sink, policy, **kwargs)

    before = capture.stat().st_size
    monkeypatch.setattr(CodexAppServerAdapter, "start_native_task_turn", revoke)
    finish(runtime, continuation.advance_idle_session(service, actor))
    assert observed == ["workspaceWrite"]
    assert not any(json.loads(line)["method"] == "turn/start" for line in capture.read_bytes()[before:].splitlines())


@pytest.mark.parametrize("provider", ["file", "sqlite"])
def test_replan_starts_a_fresh_review_after_authority_loss(steward, tmp_path, monkeypatch, provider):
    from types import SimpleNamespace
    from loopx.capabilities.native_chat import managed_goal_continuation as continuation
    from loopx.capabilities.native_chat.codex_adapter import CodexAppServerAdapter
    from loopx.control_plane.goals.first_party_host_admission import FirstPartyHostRuntimeRejected
    from loopx.control_plane.runtime.time import parse_timestamp

    store, runtime, *_ = steward
    service, _, capture, actor = _review_due(steward, tmp_path, monkeypatch, provider)
    launch = CodexAppServerAdapter.start_native_task_turn

    def interrupt(adapter, prompt, sink, policy, **kwargs):
        assert policy["type"] == "workspaceWrite"
        launch(adapter, prompt, sink, policy, **kwargs)
        raise FirstPartyHostRuntimeRejected("goal_authority_unavailable")

    with monkeypatch.context() as patch:
        patch.setattr(CodexAppServerAdapter, "start_native_task_turn", interrupt)
        pending = continuation.advance_idle_session(service, actor)
        done = finish(runtime, pending)
    original = done["response"]["native_loopx"]
    assert original["error_code"] == "goal_authority_unavailable"
    assert original["journal_observation"]["recovery_decision"]["reason"] == "host_outcome_unknown"
    count = capture.stat().st_size
    end_ms = int(parse_timestamp(done["completed_at"]).timestamp() * 1000)
    now_ms = end_ms + 59_999
    monkeypatch.setattr(continuation, "time", SimpleNamespace(time_ns=lambda: now_ms * 1_000_000))
    assert continuation.advance_idle_session(service, actor) is None
    assert capture.stat().st_size == count
    now_ms += 1
    fresh = continuation.advance_idle_session(service, actor)
    assert fresh and fresh["client_turn_id"] == pending["client_turn_id"] + ".review.1"
    assert fresh["loopx_request"]["todo_id"] is None
    current = finish(runtime, fresh)["response"]["native_loopx"]
    assert current["result_kind"] == "wait" and current["quota_slot_spend_count"] == 0
    assert current["receipt"]["turn_key"] != original["resume_turn_key"]
    assert store.load_turn(actor["session_id"], done["turn_id"])["response"]["native_loopx"] == original
    assert continuation.advance_idle_session(service, actor) is None


@pytest.mark.parametrize("provider", ["file", "sqlite"])
def test_managed_replan_rechecks_the_same_obligation_after_a_quiet_wait(steward, tmp_path, monkeypatch, provider):
    """Use the real Quota, Chat and settlement. The synthetic host returns an inadmissible delivery."""
    from types import SimpleNamespace
    from loopx.capabilities.native_chat import managed_goal_continuation as continuation
    from loopx.control_plane.runtime.time import parse_timestamp

    service, owner, capture, actor = _review_due(steward, tmp_path, monkeypatch, provider)
    store, runtime, *_ = steward
    sid = actor["session_id"]
    pending = continuation.advance_idle_session(service, actor)
    assert pending and pending["client_turn_id"].startswith("managed.replan.")
    done = finish(runtime, pending)
    receipt = done["response"]["native_loopx"]
    assert receipt["result_kind"] == "wait" and not receipt["effects"]["quota_spent"]
    count = capture.stat().st_size
    # Rechecking immediately before the deadline cannot duplicate the attempt.
    end_ms = int(parse_timestamp(done["completed_at"]).timestamp() * 1000)
    now_ms = end_ms + 59_999
    monkeypatch.setattr(continuation, "time", SimpleNamespace(time_ns=lambda: now_ms * 1_000_000))
    assert continuation.advance_idle_session(service, actor) is None
    status = continuation.continuation_status(runtime, store.load_session(sid))
    assert status["state"] == "scheduled"
    assert status["next_eligible_at_ms"] == end_ms + 60_000

    def preview():
        return service.prepare_continuation(sid, agent_id=owner["agent_id"])["continuation"]

    # An enrollment check must not replace a retained deadline with "eligible".
    assert preview() == status
    assert capture.stat().st_size == count
    _, guard = continuation.check_continuation(service, actor, (), session=store.load_session(sid))
    obligation = guard["replan_action_packet"]["obligation_id"]
    operation = pending["client_turn_id"].removeprefix("managed.")

    def recheck(*, previous=done, current=guard, result=receipt, requested=obligation, waits=1):
        turn = {**previous, "response": {"native_loopx": result}}
        return continuation.scheduled_followup(actor, current, turn, operation=operation,
                                                 obligation=requested, wait_count=waits)

    assert recheck(waits=18) == {"recheck_after_seconds": 3600}
    assert not recheck(requested="changed")
    assert not recheck(previous={**done, "_automatic_continuation": False})
    assert not recheck(previous={**done, "session_id": "another"})
    assert not recheck(result={**receipt, "replayed": True})
    assert not recheck(result={**receipt, "effects": {**receipt["effects"], "state_written": True}})
    assert not recheck(result={**receipt, "quota_slot_spend_count": 1})
    # Rewriting even one action bit on the dry-run packet must fail its signature.
    with pytest.raises(ValueError, match="content integrity mismatch"):
        recheck(current={**guard, "should_run": False})
    assert capture.stat().st_size == count
    now_ms = end_ms + 60_000
    resumed = continuation.advance_idle_session(service, actor)
    assert resumed["client_turn_id"] == pending["client_turn_id"] + ".review.1"
    assert resumed["loopx_request"]["todo_id"] is None
    second = finish(runtime, resumed)["response"]["native_loopx"]
    assert second["receipt"]["lineage"] == receipt["receipt"]["lineage"]
    assert second["receipt"]["turn_key"] != receipt["receipt"]["turn_key"]
    assert not second["effects"]["quota_spent"] and not second["effects"]["state_written"]
    from unittest.mock import patch
    from loopx.control_plane.turn_driver import loop_controller

    # Both waits must be qualified against the same current Quota snapshot.
    with patch.object(loop_controller, "_controller_result", wraps=loop_controller._controller_result) as calls:
        assert continuation.advance_idle_session(service, actor) is None
        assert sum(c.args[0] == "scheduled_followup" for c in calls.call_args_list) == 1
    status = continuation.continuation_status(runtime, store.load_session(sid))
    assert status["next_eligible_at_ms"] >= end_ms + 120_000
    now_ms = status["next_eligible_at_ms"] + 1
    assert preview()["state"] == "eligible"
    assert continuation._pending_replan(service, actor, guard, obligation) == operation + ".review.2"

    # The second wait survives a lost first Chat receipt. A cold scheduler
    # must not offer the original operation again, even past both deadlines.
    from loopx.chat.store import ChatSessionStore
    from loopx.capabilities.native_chat.steward_managed_mode import ManagedSessionTurn

    path = store._turn_path(sid, done["turn_id"])
    assert tmp_path.resolve() in path.resolve().parents
    original_bytes = path.read_bytes()
    path.unlink()
    remaining = set(path.parent.glob("*.json"))
    saved = capture.read_bytes()
    try:
        for _ in range(2):
            cold = ChatSessionStore(store.root.parent, startup_maintenance=False)
            with monkeypatch.context() as patch_store:
                patch_store.setattr(runtime, "store", cold)
                restarted = ManagedSessionTurn(runtime)
                assert continuation._pending_replan(restarted, actor, guard, obligation) is None
                assert continuation.advance_idle_session(restarted, actor) is None
                assert continuation.continuation_status(runtime, cold.load_session(sid))["state"] == "blocked"
            assert set(path.parent.glob("*.json")) == remaining
            assert capture.read_bytes() == saved
    finally:
        path.write_bytes(original_bytes)
    assert continuation._pending_replan(service, actor, guard, obligation) == operation + ".review.2"

    # A valid last wait cannot erase an earlier conflicting effect.
    changed = {**receipt, "effects": {**receipt["effects"], "state_written": True}}
    broken = {**done, "response": {"native_loopx": changed}}
    reader = store.turn_for_client
    monkeypatch.setattr(store, "turn_for_client",
                        lambda session, client, **kw: broken if client == pending["client_turn_id"] else reader(session, client, **kw))
    assert continuation._pending_replan(service, actor, guard, obligation) is None
    assert continuation.continuation_status(runtime, store.load_session(sid))["state"] == "blocked"
    assert preview()["state"] == "blocked"
    assert not store.queued_turns(sid)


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


@pytest.mark.parametrize("provider", ["sqlite"])
@pytest.mark.parametrize("explicit_selection", [False])
def test_linked_managed_session_uses_original_goal_source(steward, tmp_path, monkeypatch, provider, explicit_selection):
    from loopx.capabilities.native_chat.steward_managed_mode import ManagedSessionTurn
    from loopx.chat.runtime import ChatRuntimeController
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


@pytest.mark.parametrize("fault", ["busy", "stopped_goal", "unregistered"])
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


@pytest.mark.parametrize("provider", ["sqlite"])
@pytest.mark.parametrize("fault", ["valid", "changed_complete"])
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


def test_managed_monitor_pins_one_runtime_revision_per_session(steward, tmp_path, monkeypatch):
    from unittest.mock import patch

    from loopx.agent_registry import load_goal_from_registry
    from loopx.capabilities.native_chat.steward_monitor_pump import pump_managed_session_monitors
    from loopx.control_plane import effect_runtime

    _, first, actor, _, _, capture = managed_fixture(steward, tmp_path, monkeypatch)
    _, runtime, *_ = steward
    goal = load_goal_from_registry(runtime.registry_path, actor["goal_id"])
    second, _ = runtime.open_session(
        goal_id=actor["goal_id"], agent_id="codex", work_dir=Path(goal["repo"]),
        objective="Observe a separate session", mode="new", managed_agent_id=actor["agent_id"],
    )
    ids = {first["session_id"], second["session_id"]}
    assert len(ids) == 2
    before = capture.read_bytes()
    with patch.object(effect_runtime, "_runtime_fingerprint", wraps=effect_runtime._runtime_fingerprint) as resolve:
        assert not pump_managed_session_monitors(runtime)
        assert all("session." + sid in runtime._steward_monitor_next_check for sid in ids)
        assert not runtime._steward_monitor_failure_state
        assert resolve.call_count == 1 + len(ids)
        # A second, throttled tick only reads session.list and must not resolve per-session revisions or start a host.
        assert not pump_managed_session_monitors(runtime)
        assert resolve.call_count == 2 + len(ids)
    assert capture.read_bytes() == before


@pytest.mark.parametrize("provider", ["sqlite"])
@pytest.mark.parametrize("goal_only", [False], ids=["todo"])
def test_managed_turn_http_correlates_readback_without_accepting_commands(steward, tmp_path, monkeypatch, provider, goal_only):
    import http.client
    import threading
    from loopx.chat.server import ChatHTTPServer, ChatRequestHandler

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
        from unittest.mock import patch
        from loopx.control_plane import effect_runtime

        # Both GETs inspect the real provider. Keep the runtime revision local to one request.
        with patch.object(effect_runtime, "_runtime_fingerprint", wraps=effect_runtime._runtime_fingerprint) as resolve:
            assert request()[1]["available"]
            assert resolve.call_count == 1
            inspection = request(suffix="?agent_id=" + actor["agent_id"])[1]
            assert resolve.call_count == 2
        preview = {"agent_id": actor["agent_id"], "prepare_continuation": True}
        assert inspection["can_prepare_continuation"] is True and inspection["continue_goal"] is False
        assert request(preview, origin="https://foreign.example")[0] == 403
        assert request({**preview, "workspace": "elsewhere"})[0] == 409
        assert request({**preview, "agent_id": "another"})[0] == 409
        status, prepared = request(preview)
        assert status == 200 and prepared["session_id"] == session["session_id"]
        assert not prepared["continuation"]["independent_worktree"]
        assert not runtime.store.load_session(session["session_id"]).get("continue_goal")
        assert capture.read_bytes() == before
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
    sid, actor = _prepare_actor(steward, provider)
    runtime = steward[1]
    added = cli(runtime, "todo", "add", "--goal-id", actor["goal_id"], "--role", "agent",
        "--text", "Inspect the synthetic monitor source and retain its evidence.",
        "--claimed-by", "steward", "--action-kind", "observe",
        "--continuation-policy", "same_agent_non_delivery", "--execute")
    return sid, actor, added


@pytest.mark.parametrize("provider", ["file", "sqlite"])
@pytest.mark.parametrize("material", [True])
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
    # At the persisted preparation checkpoint, the host may spend minutes
    # restoring history. Another worker must still be able to publish its Turn.
    from concurrent.futures import ThreadPoolExecutor
    from loopx.file_lock import try_exclusive_file_lock

    session_lock = runtime._session_adapter_lock(sid)
    update, observed = store.update_turn, []

    def probe(turn_id):
        if not runtime.lock.acquire(blocking=False):
            return "controller busy"
        try:
            with try_exclusive_file_lock(host.bindings.path, preserve_holder=True) as acquired:
                return (acquired is not None, session_lock.locked(), runtime.owns_turn_worker(sid, turn_id))
        finally:
            runtime.lock.release()

    def checkpoint(*args, **kwargs):
        result = update(*args, **kwargs)
        if "native_context_preparation" in kwargs:
            with ThreadPoolExecutor(max_workers=1) as pool:
                observed.append(pool.submit(probe, args[1]).result())
        return result

    monkeypatch.setattr(store, "update_turn", checkpoint)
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
    assert observed == [(True, True, True)]
    assert capture.read_bytes() == calls


@pytest.mark.parametrize("provider", ["file", "sqlite"])
def test_steward_restore_failure_releases_the_reserved_turn(steward, tmp_path, monkeypatch, provider):
    sid, _, added = prepare(steward, provider, tmp_path, monkeypatch)
    store, runtime, _, _, binding, capture, _ = steward
    todo = added.get("todo_id") or added["todo"]["todo_id"]
    before = capture.read_bytes()
    reserved = []

    def unavailable(session, *, accepted_turn_id, **kwargs):
        assert runtime.owns_turn_worker(sid, accepted_turn_id)
        reserved.append(accepted_turn_id)
        raise ValueError("synthetic restore failure")

    monkeypatch.setattr(runtime, "_ensure_adapter_locked", unavailable)
    with pytest.raises(ValueError, match="synthetic restore failure"):
        StewardTurnHost(runtime).submit(binding["binding_id"], turn_instance_id="failed-restore", todo_id=todo)
    turn_id, = reserved
    assert store.load_turn(sid, turn_id)["status"] == "failed"
    assert not store.load_session(sid)["active_turn_id"]
    assert not runtime.owns_turn_worker(sid, turn_id)
    assert not runtime._session_adapter_lock(sid).locked()
    assert capture.read_bytes() == before


@pytest.mark.parametrize("fault", ["revoked"])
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


@pytest.mark.parametrize("provider", ["file", "sqlite"])
@pytest.mark.parametrize("explicit", [False, True])
def test_preclaimed_task_uses_its_execution_lease_at_admission(steward, tmp_path, monkeypatch, provider, explicit):
    service, session, actor, todo_id, _, capture = managed_fixture(steward, tmp_path, monkeypatch, provider)
    _, runtime, *_ = steward
    agent = actor["agent_id"]
    target = ["--goal-id", actor["goal_id"], "--todo-id", todo_id]
    cli(runtime, "handoff-mode", "set", "--goal-id", actor["goal_id"], "--mode", "hard_lease")
    cli(runtime, "todo", "claim", *target, "--agent-id", agent, "--claimed-by", agent)
    original = cli(runtime, "task-lease", "inspect", *target)["lease"]
    before = capture.read_bytes()
    accepted, created = service.submit(
        session["session_id"], agent_id=agent, operation_id="consume-claim", todo_id=todo_id if explicit else None,
    )
    assert created
    result = finish(runtime, accepted)["response"]["native_loopx"]
    assert result.get("status") == "committed", result
    assert result["receipt"]["lineage"]["todo_id"] == todo_id
    assert result["quota_slot_spend_count"] == 1
    assert result["effects"]["state_written"] and result["effects"]["quota_spent"]
    assert sum(json.loads(row)["method"] == "turn/start" for row in capture.read_bytes()[len(before):].splitlines()) == 1
    settled = cli(runtime, "task-lease", "inspect", *target)["lease"]
    from loopx.control_plane.runtime.time import parse_timestamp
    from loopx.control_plane.work_items.task_lease import DEFAULT_TASK_LEASE_TTL_SECONDS

    duration = parse_timestamp(settled["expires_at"]) - parse_timestamp(accepted["created_at"])
    assert duration.total_seconds() >= DEFAULT_TASK_LEASE_TTL_SECONDS - 1
    assert settled["lease_epoch"] == original["lease_epoch"] + 1
    assert settled["idempotency_key"] == accepted["loopx_request"]["turn_instance_id"]


@pytest.mark.parametrize("provider", ["file", "sqlite"])
@pytest.mark.parametrize("explicit", [False, True])
def test_managed_host_does_not_borrow_another_execution_lease(steward, tmp_path, monkeypatch, provider, explicit):
    service, session, actor, todo_id, _, capture = managed_fixture(steward, tmp_path, monkeypatch, provider)
    store, runtime, *_ = steward
    original = cli(runtime, "task-lease", "acquire", "--goal-id", actor["goal_id"],
        "--todo-id", todo_id, "--owner", actor["agent_id"], "--idempotency-key", "another-execution")["lease"]
    before_calls = capture.read_bytes()
    accepted, _ = service.submit(session["session_id"], agent_id=actor["agent_id"],
        operation_id="lease-conflict", todo_id=todo_id if explicit else None)
    completed = finish(runtime, accepted)
    if explicit:
        assert completed["status"] == "failed"
    else:
        # Implicit selection can return a non-executable decision to the
        # conversation. Completing that response must not execute the task.
        result = completed["response"]["native_loopx"]
        assert result["ok"] is False
        assert not result["effects"]["host_invoked"] and not result["effects"]["quota_spent"]
    calls = [json.loads(row) for row in capture.read_bytes()[len(before_calls):].splitlines()]
    assert not [row for row in calls if row["method"] == "turn/start"]
    retained = cli(runtime, "task-lease", "inspect", "--goal-id", actor["goal_id"], "--todo-id", todo_id)
    assert retained["active"] is True and retained["lease"] == original
    assert store.load_session(session["session_id"])["upstream_thread_id"] == session["upstream_thread_id"]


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
