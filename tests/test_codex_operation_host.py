"""Non-financial managed transport qualification; no live user/account effects."""

from __future__ import annotations

import os
import time
import contextlib
import io
import json
import sys
from pathlib import Path

import pytest

from loopx.control_plane.turn_driver.codex_cli import (
    load_codex_cli_session,
    run_codex_cli_host,
)
from loopx.control_plane.turn_driver.codex_sessions import _lineage
from loopx.control_plane.turn_driver.codex_operation_host import (
    run_codex_operation_host,
)
from loopx.control_plane.turn_driver.host_failure import BuiltInHostError
from loopx.control_plane.goals.first_party_host_admission import FirstPartyHostRuntimeRejected
from loopx.control_plane.turn_driver.executor import validate_loopx_turn_host_result
from tests.control_plane.canonical_authority_fixture import managed_module_sqlite_runtime
from test_loopx_turn_codex_cli import _request
from test_loopx_turn_driver import _write_live_fixture


@pytest.fixture(scope="module", autouse=True)
def _shared_sqlite_runtime(tmp_path_factory):
    with managed_module_sqlite_runtime(tmp_path_factory, "codex-operation-host-sqlite"):
        yield


FAKE_SERVER = """#!/usr/bin/env python3
import json, sys
thread = "owned-app-server-thread"
import os
thread = os.environ.get("FAKE_OPERATION_THREAD_ID", thread)
turn = os.environ.get("FAKE_OPERATION_TURN_ID", "native-app-server-turn")
key = None
def emit(value):
    print(json.dumps(value), flush=True)
for line in sys.stdin:
    row = json.loads(line)
    method = row.get("method")
    if method == "initialize":
        emit({"id": row["id"], "result": {}})
    elif method in {"thread/start", "thread/resume"}:
        assert row["params"]["sandbox"] == "read-only"
        if config_log := os.environ.get("FAKE_OPERATION_MCP_LOG"):
            servers = row["params"].get("config", {}).get("mcp_servers")
            with open(config_log, "a") as log:
                print(json.dumps(servers), file=log)
        if method == "thread/start":
            assert row["params"]["dynamicTools"][0]["name"] == "loopx_operation"
        emit({"id": row["id"], "result": {"thread": {"id": thread}, "model": "test-model", "reasoningEffort": "xhigh"}})
    elif method == "thread/name/set":
        if marker := os.environ.get("FAKE_OPERATION_THREAD_NAME_FILE"):
            with open(marker, "a") as log:
                print(json.dumps(row["params"]), file=log)
        if os.environ.get("FAKE_OPERATION_REFUSE_THREAD_NAME"):
            emit({"id": row["id"], "error": {"code": -32000, "message": "cannot persist fixture thread"}})
        else:
            emit({"id": row["id"], "result": {}})
    elif method == "turn/start":
        assert row["params"]["outputSchema"]["type"] == "object"
        properties = row["params"]["outputSchema"]["properties"]
        import os, pathlib, subprocess, time
        marker = os.environ.get("FAKE_OPERATION_CHILD_MARKER")
        if marker:
            child = subprocess.Popen([sys.executable, "-c",
                "import pathlib,signal,time;signal.signal(signal.SIGTERM,signal.SIG_IGN);"
                "p=pathlib.Path(" + repr(marker) + ");n=0\\n"
                "while True:\\n p.write_text(str(n));n+=1;time.sleep(.01)"])
            pathlib.Path(marker + ".pid").write_text(str(child.pid))
            while not pathlib.Path(marker).exists(): time.sleep(.01)
        if os.environ.get("FAKE_OPERATION_HANG") == "1":
            while True: time.sleep(.1)
        text = row["params"]["input"][0]["text"]
        if os.environ.get("FAKE_OPERATION_PROMPT_FILE"):
            pathlib.Path(os.environ["FAKE_OPERATION_PROMPT_FILE"]).write_text(text)
        # The actual native prompt must separate proposal preparation from
        # domain execution; otherwise approval can never get a proposal.
        assert "context/pending/inspect do not require consumption" in text
        assert "prepare may run before human confirmation or consume" in text
        assert "prepare writes a canonical proposal" in text
        assert "execution_allowed=false is expected for prepare" in text
        assert "Only domain/external effects require the first successful consume" in text
        assert "Execute only after the first receipt" not in text
        import re
        key = re.search(r'"turn_key":"([^"]+)"', text).group(1)
        emit({"id": row["id"], "result": {"turn": {"id": turn}}})
        emit({"id": 50, "method": "item/tool/call", "params": {"threadId": "forged-thread", "turnId": turn, "tool": "loopx_operation", "arguments": {"action": "context"}}})
    elif row.get("id") == 50:
        assert row["result"]["success"] is False
        emit({"id": 51, "method": "item/tool/call", "params": {"threadId": thread, "turnId": turn, "tool": "loopx_operation", "arguments": {"action": "context"}}})
    elif row.get("id") == 51:
        result = json.loads(row["result"]["contentItems"][0]["text"])
        assert result["executor"]["session_id"] == thread
        assert result["authority"] == "approval_and_first_consumption_required"
        assert row["result"]["success"] is True
        answer = {name: "" for name, schema in properties.items() if schema["type"] == "string"}
        answer.update({"schema_version": "loopx_turn_result_v0", "turn_key": key, "result_kind": "wait", "completed_phases": ["host_execute", "typed_result"], "classification": "awaiting_operation_confirmation", "recommended_action": "Wait for actual human approval", "summary": "Owned native context retrieved; no approval or effect"})
        answer.update(work_evidence=None, validation_evidence=None)
        answer.update(json.loads(os.environ.get("FAKE_OPERATION_RESULT_FIELDS", "{}")))
        emit({"method": "item/agentMessage/delta", "params": {"threadId": thread, "turnId": turn, "delta": json.dumps(answer)}})
        emit({"method": "turn/completed", "params": {"threadId": thread, "turn": {"id": turn, "status": "completed"}}})
"""


def _registered_host_goal(tmp_path: Path) -> Path:
    """Direct transport tests still require a registered live Goal at launch."""
    registry = tmp_path / "registry.json"
    registry.write_text(json.dumps({
        "schema_version": 1, "common_runtime_root": str(tmp_path / "runtime"),
        "goals": [{"id": "fixture-goal", "status": "active", "repo": str(tmp_path),
                   "quota": {"compute": 1, "window_hours": 24},
                   "coordination": {"registered_agents": ["codex-fixture"]}}],
    }))
    return registry


def _managed_writeback_args(
    project: Path, runtime: Path, registry: Path, executable: Path,
) -> list[str]:
    return [
        "--registry", str(registry), "--runtime-root", str(runtime), "--format", "json",
        "turn", "run-once", "--goal-id", "loopx-turn-fixture", "--agent-id", "codex-fixture",
        "--host", "codex-cli", "--project", str(project), "--no-global-sync", "--codex-operation-tools",
        "--codex-bin", str(executable), "--codex-model", "test-model", "--codex-reasoning-effort", "xhigh",
        "--codex-sandbox", "read-only", "--iteration-context", "fresh", "--execute",
        "--turn-instance-id", "isolated-writeback", "--timeout-seconds", "30",
        "--validation-command-json", json.dumps([sys.executable, "-c", "import json,sys; json.load(sys.stdin)"]),
    ]


@pytest.mark.parametrize("another_todo", [False, True], ids=["single-terminal", "multiple-open"])
def test_isolated_core_rechecks_goal_before_todo_completion(tmp_path, monkeypatch, another_todo):
    from loopx.cli import main as cli_main
    from loopx.control_plane.goals.activation_service import set_goal_activation_state
    from loopx.control_plane.goals.first_party_host_admission import FirstPartyHostGoalAdmission
    from loopx.control_plane.turn_driver import codex_worker_identity, executor

    other_todo = (
        "- [ ] [P1] Validate the next fixture.",
        "  <!-- loopx:todo todo_id=todo_fixture0002 status=open "
        "task_class=advancement_task action_kind=fixture claimed_by=codex-fixture priority=P1 -->",
    )
    project, runtime, registry = _write_live_fixture(
        tmp_path,
        todo_metadata_extra="" if another_todo else "no_followup=true",
        extra_agent_todo_lines=other_todo if another_todo else (),
    )
    executable = tmp_path / "codex-worker-fixture"
    executable.write_text(FAKE_SERVER)
    executable.chmod(0o700)
    monkeypatch.setenv("FAKE_OPERATION_RESULT_FIELDS", json.dumps({
        "result_kind": "validated_completion",
        "classification": "isolated_completion_fixture",
        "recommended_action": "Review the next fixture.",
        "next_action": "Review the next fixture.",
        "delivery_batch_scale": "implementation",
        "delivery_outcome": "outcome_progress",
        "vision_unchanged_reason": "The goal remains active after this fixture.",
        "work_evidence": ["artifact:completion-fixture"],
        "validation_evidence": ["check:completion-fixture"],
    }))
    # Exercise the Core decision with an ordinary local fixture process.
    # The Linux launcher test below qualifies the OS identity transition.
    monkeypatch.setattr(codex_worker_identity, "worker_isolation_requested", lambda: True)
    monkeypatch.setattr(codex_worker_identity, "load_worker_identity", lambda *_: None)

    original_check = FirstPartyHostGoalAdmission.require_running
    checks = []

    def stop_at_writeback(admission, *, operation):
        if operation == "isolated_codex_durable_writeback":
            checks.append(operation)
            set_goal_activation_state(
                registry_path=registry, goal_id="loopx-turn-fixture", state="stopped",
                reason="Fixture stops before completion", actor_kind="owner", execute=True,
            )
        return original_check(admission, operation=operation)

    original_requirement = executor.terminal_closeout_requirement
    closeouts = []

    def record_closeout(**kwargs):
        result = original_requirement(**kwargs)
        closeouts.append(result)
        return result

    monkeypatch.setattr(FirstPartyHostGoalAdmission, "require_running", stop_at_writeback)
    monkeypatch.setattr(executor, "terminal_closeout_requirement", record_closeout)
    output = io.StringIO()
    with contextlib.redirect_stdout(output):
        args = _managed_writeback_args(project, runtime, registry, executable)
        if another_todo:
            # Exercise writeback admission after choosing one of two equally eligible Todos.
            args.extend(["--todo-id", "todo_fixture0001"])
        status = cli_main(args)
    payload = json.loads(output.getvalue())
    assert closeouts == [(not another_todo, None)], payload
    assert checks == ["isolated_codex_durable_writeback"], payload
    assert status == 1 and not payload["effects"]["state_written"] and not payload["effects"]["quota_spent"], payload
    index = runtime / "goals/loopx-turn-fixture/runs/index.jsonl"
    assert not index.exists() or "isolated_completion_fixture" not in index.read_text()


@pytest.mark.skipif(sys.platform != "linux" or (hasattr(os, "geteuid") and os.geteuid() != 0),
                    reason="requires a Linux setuid launcher")
@pytest.mark.parametrize("stop_before_write", [False, True])
def test_isolated_codex_worker_cannot_publish_or_override_core(monkeypatch, stop_before_write):
    import pwd
    import shutil
    import tempfile

    from loopx.cli import main as cli_main
    from loopx.control_plane.goals.activation_service import set_goal_activation_state
    from loopx.control_plane.goals.first_party_host_admission import FirstPartyHostGoalAdmission

    if shutil.which("setpriv", path=os.defpath) is None:
        pytest.skip("system setpriv is unavailable")
    try:
        worker = pwd.getpwnam("nobody")
    except KeyError:
        pytest.skip("nobody fixture account is unavailable")
    with tempfile.TemporaryDirectory(prefix="loopx-isolated-operation-", dir="/var/tmp") as directory:
        area = Path(directory)
        area.chmod(0o755)
        project, runtime, registry = _write_live_fixture(area)
        runtime.chmod(0o700)
        registry.parent.chmod(0o700)
        worker_home = area / "worker"
        worker_home.mkdir(mode=0o700)
        codex_home = worker_home / ".codex"
        codex_home.mkdir(mode=0o700)
        for path in (worker_home, codex_home):
            os.chown(path, worker.pw_uid, worker.pw_gid)
        monkeypatch.setenv("LOOPX_CODEX_OPERATION_WORKER_USER", worker.pw_name)
        monkeypatch.setenv("LOOPX_CODEX_OPERATION_WORKER_HOME", str(worker_home))
        monkeypatch.setenv("LOOPX_CORE_TEST_SECRET", "only-in-core")
        marker = worker_home / "isolation-observed"
        probe = f'''
from pathlib import Path
assert os.geteuid() == {worker.pw_uid} and os.getgroups() == []
assert "LOOPX_CORE_TEST_SECRET" not in os.environ
assert "NoNewPrivs:\\t1" in Path("/proc/self/status").read_text()
for path in ({str(registry)!r}, {str(runtime / 'worker-write')!r}):
    try:
        Path(path).write_text("worker attempted a direct write")
    except PermissionError:
        pass
    else:
        raise AssertionError("worker wrote to Core authority")
Path({str(marker)!r}).touch()
'''
        executable = area / "codex-worker-fixture"
        answer = {"result_kind": "validated_progress", "classification": "isolated_fixture",
                  "recommended_action": "Continue validation", "next_action": "Continue validation",
                  "delivery_batch_scale": "implementation", "delivery_outcome": "outcome_progress",
                  "vision_unchanged_reason": "Fixture remains open",
                  "work_evidence": ["artifact:isolated-fixture"], "validation_evidence": ["check:fixture-validation"]}
        executable.write_text(FAKE_SERVER.replace('\nimport os\n', '\nimport os\n' + probe, 1).replace(
            'answer.update(json.loads(os.environ.get("FAKE_OPERATION_RESULT_FIELDS", "{}")))',
            f"answer.update({answer!r})"))
        executable.chmod(0o755)
        original_check = FirstPartyHostGoalAdmission.require_running
        checks = []

        def check_at_writeback(admission, *, operation):
            if operation == "isolated_codex_durable_writeback":
                checks.append(operation)
                if stop_before_write:
                    set_goal_activation_state(registry_path=registry, goal_id="loopx-turn-fixture",
                        state="stopped", reason="Fixture stop at writeback", actor_kind="owner", execute=True)
            return original_check(admission, operation=operation)

        monkeypatch.setattr(FirstPartyHostGoalAdmission, "require_running", check_at_writeback)
        args = _managed_writeback_args(project, runtime, registry, executable)
        output = io.StringIO()
        with contextlib.redirect_stdout(output):
            status = cli_main(args)
        payload = json.loads(output.getvalue())
        assert marker.is_file() and marker.stat().st_uid == worker.pw_uid, payload
        assert checks == ["isolated_codex_durable_writeback"], json.dumps(payload, indent=2)
        index = runtime / "goals/loopx-turn-fixture/runs/index.jsonl"
        if stop_before_write:
            assert status == 1 and not payload["effects"]["quota_spent"] and not payload["effects"]["state_written"], payload
            assert not index.exists() or "isolated_fixture" not in index.read_text()
        else:
            assert status == 0 and payload["effects"]["quota_spent"] and payload["effects"]["state_written"], payload
            before = index.read_bytes()
            assert b"isolated_fixture" in before
            with contextlib.redirect_stdout(io.StringIO()):
                cli_main(args)
            assert index.read_bytes() == before


def _claimed_native_fixture(tmp_path: Path):
    from examples import operation_action_fixtures as fixtures
    from loopx.control_plane.turn_driver.managed_operation_host import operation_tool_handler
    from test_dsh_goal_mode import _signed_request

    service, store = fixtures.service(tmp_path, goal_id="fixture-goal")
    executable = tmp_path / "fake-codex-operation"
    executable.write_text(FAKE_SERVER)
    executable.chmod(0o700)
    request = _signed_request(goal_id="fixture-goal", agent_id="finance-fixture-agent", todo_id="todo-managed")
    request["session"]["action"] = "start_new"
    options = dict(runtime_root=store.root.parent.parent, registry_path=service.registry_path,
                   project=service.registry_path.parent.parent, codex_bin=str(executable),
                   model="test-model", reasoning_effort="xhigh", timeout_seconds=5)
    run_codex_operation_host(request, **options)
    binding = load_codex_cli_session(options["runtime_root"], lineage=_lineage(request))
    handler = operation_tool_handler(
        runtime_root=options["runtime_root"], registry_path=service.registry_path,
        lineage=_lineage(request), session_id=binding["session_id"],
        profile_digest=binding["operation_profile_digest"], model="test-model", reasoning_effort="xhigh",
    )
    operation_request = fixtures.request(goal_id="fixture-goal",
        payload={"schema_version": "qualification_v0", "marker": "synthetic"})
    terms = operation_request["normalized_parameters"]
    terms.pop("executor")
    terms.update(domain="qualification", operation_kind="qualification.observe", operation_schema="qualification_v0")
    terms["projection"].update(simulated=False, title="Synthetic qualification", focus="No external effect")
    prepared = handler("loopx_operation", {"action": "prepare", "request": operation_request},
                       {"thread_id": binding["session_id"], "host_turn_id": "preparing-native-turn"})
    assert prepared["ok"], prepared
    proposal = prepared["proposal"]
    delivered = store.record_operation_delivery(proposal["proposal_id"], delivery=fixtures.delivery(proposal))
    claimed = store.decide_operation(proposal["proposal_id"], decision="confirm", confirmation=fixtures.confirmation(delivered))
    request["session"]["action"] = "resume"
    request["turn_key"] = "sha256:" + "b" * 64
    return store, claimed, request, options


def _enable_default_oar_for_codex(monkeypatch, executable: Path) -> None:
    from loopx.control_plane.turn_driver import codex_cli

    monkeypatch.delenv("LOOPX_EXECUTION_ENGINE", raising=False)
    # The fixture implements app-server locally. Represent an already
    # successful OAR binary probe without running a second model provider.
    executable = executable.resolve()
    monkeypatch.setitem(
        codex_cli._OAR_CODEX_BINARY_CACHE,
        (str(executable), executable.stat().st_mtime_ns),
        True,
    )


def test_confirmed_operation_is_automatically_carried_into_accepted_native_turn(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    store, claimed, request, options = _claimed_native_fixture(tmp_path)
    _enable_default_oar_for_codex(monkeypatch, Path(options["codex_bin"]))
    prompt = tmp_path / "native-prompt.txt"
    monkeypatch.setenv("FAKE_OPERATION_PROMPT_FILE", str(prompt))
    result = run_codex_operation_host(request, **options)
    assert result["result_kind"] == "wait"
    stored = store.load(claimed["proposal_id"])
    receipt = stored["operation"]["host_start"]
    assert claimed["proposal_id"] in prompt.read_text()
    assert claimed["operation"]["claim"]["claim_id"] in prompt.read_text()
    assert receipt["confirmation_event_id"] == claimed["operation"]["confirmation"]["event_id"]
    assert receipt["claim_id"] == claimed["operation"]["claim"]["claim_id"]
    assert receipt["host_turn_id"] == "native-app-server-turn"
    assert receipt["turn_key"] == request["turn_key"]
    assert receipt["confirmed_at"] <= receipt["accepted_at"]
    assert receipt["execution_allowed"] is False
    assert stored["operation"].get("agent_handoff") is None
    assert stored["operation"]["outcome"] is None
    monkeypatch.setenv("FAKE_OPERATION_TURN_ID", "later-native-turn")
    request["turn_key"] = "sha256:" + "c" * 64
    run_codex_operation_host(request, **options)
    assert store.load(claimed["proposal_id"])["operation"]["host_start"] == receipt


def test_confirmed_callback_launch_fence_resumes_only_the_original_native_session(tmp_path: Path) -> None:
    store, claimed, request, options = _claimed_native_fixture(tmp_path)
    run_codex_operation_host(request, confirmed_operation_id=claimed["proposal_id"], **options)
    assert store.load(claimed["proposal_id"])["operation"]["host_start"]["turn_key"] == request["turn_key"]
    assert store.load(claimed["proposal_id"])["operation"].get("agent_handoff") is None
    # A callback/recovery cannot start another native Turn after acceptance.
    with pytest.raises(Exception, match="unstarted"):
        run_codex_operation_host(request, confirmed_operation_id=claimed["proposal_id"], **options)


@pytest.mark.parametrize("drift", ["session", "todo", "profile", "fresh", "stopped", "missing"])
def test_callback_launch_fence_rejects_drift_before_native_process_start(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, drift: str,
) -> None:
    from loopx.control_plane.turn_driver import codex_operation_host as owner
    from loopx.control_plane.turn_driver.codex_sessions import _store_codex_cli_session

    store, claimed, request, options = _claimed_native_fixture(tmp_path)
    if drift == "session":
        original = load_codex_cli_session(options["runtime_root"], lineage=_lineage(request))
        _store_codex_cli_session(options["runtime_root"], lineage=_lineage(request), session_id="replacement",
            operation_profile_digest=original["operation_profile_digest"], operation_model="test-model",
            operation_reasoning_effort="xhigh")
    elif drift == "todo":
        request["turn_envelope"]["action"]["selected_todo"]["todo_id"] = "other"
    elif drift == "profile":
        options["reasoning_effort"] = "high"
    elif drift == "fresh":
        request["session"]["context_policy"] = {"mode": "fresh"}
    elif drift == "stopped":
        data = json.loads(options["registry_path"].read_text())
        data["goals"][0]["status"] = "stopped"
        options["registry_path"].write_text(json.dumps(data))
    def no_start(*args, **kwargs):
        pytest.fail("the fenced callback must not start/rebind a native process")
    monkeypatch.setattr(owner.CodexChatAgentSession, "start", no_start)
    before = store.path.read_bytes()
    with pytest.raises((ValueError, RuntimeError)):
        run_codex_operation_host(request, confirmed_operation_id="missing" if drift == "missing" else claimed["proposal_id"], **options)
    assert store.path.read_bytes() == before


def test_dynamic_pending_filters_other_managed_tasks_before_pagination(
    tmp_path: Path,
) -> None:
    from examples import operation_action_fixtures as fixtures

    service, store = fixtures.service(tmp_path, goal_id="fixture-goal")
    current = fixtures.managed_handler(service, store, goal_id="fixture-goal")
    other = fixtures.managed_handler(
        service, store, goal_id="fixture-goal", todo_id="todo-other",
        session_id="other-managed-thread",
    )

    def prepare_and_confirm(handler, index: int, thread_id: str):
        request = fixtures.request(
            goal_id="fixture-goal",
            payload={"schema_version": "qualification_v0", "marker": "synthetic"},
        )
        request["idempotency_key"] = f"pending-fixture-{index}"
        terms = request["normalized_parameters"]
        terms.pop("executor")
        terms.update(domain="qualification", operation_kind="qualification.observe", operation_schema="qualification_v0")
        terms["projection"].update(simulated=False, title="Synthetic qualification", focus="No external effect")
        prepared = handler(
            "loopx_operation", {"action": "prepare", "request": request},
            {"thread_id": thread_id, "host_turn_id": "fixture-native-turn"},
        )
        assert prepared["ok"], prepared
        proposal = prepared["proposal"]
        delivered = store.record_operation_delivery(
            proposal["proposal_id"], delivery=fixtures.delivery(proposal),
        )
        return store.decide_operation(
            proposal["proposal_id"], decision="confirm",
            confirmation=fixtures.confirmation(delivered),
        )["proposal_id"]

    # All these are current, approved canonical operations for the SAME Agent.
    # They must neither leak into this task nor exhaust its first page.
    other_ids = {
        prepare_and_confirm(other, index, "other-managed-thread")
        for index in range(25)
    }
    own_id = prepare_and_confirm(current, 25, "owned-managed-thread")
    pending = current(
        "loopx_operation", {"action": "pending"},
        {"thread_id": "owned-managed-thread", "host_turn_id": "fixture-native-turn"},
    )
    assert pending["ok"], pending
    assert pending["pending_count"] == 1
    assert {item["operation_id"] for item in pending["items"]} == {own_id}
    assert pending["next_cursor"] is None
    assert not other_ids.intersection(item["operation_id"] for item in pending["items"])

    # A task-local page token is not reusable by another execution subject.
    for index in range(26, 50):
        prepare_and_confirm(current, index, "owned-managed-thread")
    page = current(
        "loopx_operation", {"action": "pending"},
        {"thread_id": "owned-managed-thread", "host_turn_id": "fixture-native-turn"},
    )
    assert page["next_cursor"]
    rejected = other(
        "loopx_operation", {"action": "pending", "cursor": page["next_cursor"]},
        {"thread_id": "other-managed-thread", "host_turn_id": "fixture-native-turn"},
    )
    assert rejected["ok"] is False
    assert rejected["execution_allowed"] is False


def test_process_launch_without_native_acceptance_cannot_record_operation_start(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    store, claimed, request, options = _claimed_native_fixture(tmp_path)
    monkeypatch.setenv("FAKE_OPERATION_HANG", "1")
    with pytest.raises(BuiltInHostError):
        run_codex_operation_host(request, **{**options, "timeout_seconds": 0.5})
    assert store.load(claimed["proposal_id"])["operation"].get("host_start") is None


@pytest.mark.parametrize("existing_binding", [False, True])
def test_native_initialization_cannot_overwrite_a_concurrent_session_binding(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, existing_binding: bool,
) -> None:
    from loopx.control_plane.turn_driver import codex_operation_host as owner
    from loopx.control_plane.turn_driver.codex_sessions import _session_path

    store, _claimed, request, options = _claimed_native_fixture(tmp_path)
    path = _session_path(options["runtime_root"], _lineage(request))
    replacement = json.loads(path.read_text())
    replacement["session_id"] = "concurrent-native-session"
    if not existing_binding:
        path.unlink()
        request["session"]["action"] = "start_new"
    original_start = owner.CodexChatAgentSession.start

    def concurrent_start(**kwargs):
        session = original_start(**kwargs)
        # A different admitted launch wins while the real native connection
        # initializes. Its binding must survive, with no prompt/tool dispatch.
        path.write_text(json.dumps(replacement))
        return session

    monkeypatch.setattr(owner.CodexChatAgentSession, "start", concurrent_start)
    prompt = tmp_path / "unexpected-prompt.txt"
    monkeypatch.setenv("FAKE_OPERATION_PROMPT_FILE", str(prompt))
    actions = store.path.read_bytes()
    with pytest.raises(ValueError, match="binding changed"):
        run_codex_operation_host(request, **options)
    assert json.loads(path.read_text()) == replacement
    assert store.path.read_bytes() == actions
    assert not prompt.exists()


def test_resume_retains_checkpoint_source_and_fresh_native_identity_does_not(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    from loopx.control_plane.turn_driver.codex_sessions import _store_codex_cli_session

    store, claimed, request, options = _claimed_native_fixture(tmp_path)
    original = load_codex_cli_session(options["runtime_root"], lineage=_lineage(request))
    _store_codex_cli_session(
        options["runtime_root"], lineage=_lineage(request),
        session_id=original["session_id"], operation_profile_digest=original["operation_profile_digest"],
        operation_model="test-model", operation_reasoning_effort="xhigh",
        checkpoint_artifact_sha256="c" * 64, checkpoint_artifact_root=str(tmp_path.resolve()),
    )
    run_codex_operation_host(request, **options)
    resumed = load_codex_cli_session(options["runtime_root"], lineage=_lineage(request))
    assert resumed["session_id"] == original["session_id"]
    assert resumed["checkpoint_artifact_sha256"] == "c" * 64
    start = store.load(claimed["proposal_id"])["operation"]["host_start"]
    monkeypatch.setenv("FAKE_OPERATION_THREAD_ID", "fresh-native-session")
    request["session"] = {"action": "start_new", "context_policy": {"mode": "fresh"}}
    run_codex_operation_host(request, **options)
    fresh = load_codex_cli_session(options["runtime_root"], lineage=_lineage(request))
    assert fresh["session_id"] == "fresh-native-session"
    assert "checkpoint_artifact_sha256" not in fresh
    assert "checkpoint_artifact_root" not in fresh
    assert store.load(claimed["proposal_id"])["operation"]["host_start"] == start


def test_start_receipt_failure_aborts_before_operation_tool_dispatch(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    from loopx.control_plane.collaboration.action_store import ChatActionStore
    store, claimed, request, options = _claimed_native_fixture(tmp_path)
    before = store.path.read_bytes()
    calls = []
    from loopx.control_plane.turn_driver import managed_operation_host
    original = managed_operation_host.operation_tool_handler

    def observe(**options):
        handler = original(**options)

        def record(*args):
            calls.append(args)
            return handler(*args)

        return record

    def fail(*args, **kwargs):
        raise RuntimeError("synthetic receipt write failure")

    monkeypatch.setattr(managed_operation_host, "operation_tool_handler", observe)
    monkeypatch.setattr(ChatActionStore, "record_agent_operation_host_start", fail)
    with pytest.raises(BuiltInHostError) as error:
        run_codex_operation_host(request, **options)
    assert str(error.value) == "codex_operation_host_start_unrecorded"
    assert calls == []
    assert store.path.read_bytes() == before
    assert store.load(claimed["proposal_id"])["operation"].get("agent_handoff") is None
SOURCE_PREPARE_SERVER = """#!/usr/bin/env python3
import json, os, sys
thread, turn = "owned-source-test-thread", "native-source-test-turn"
calls = json.loads(os.environ["FAKE_SOURCE_TOOL_CALLS"])
results = []
def emit(value):
    print(json.dumps(value), flush=True)
def call_next():
    if len(results) < len(calls):
        emit({"id": 100 + len(results), "method": "item/tool/call", "params": {
            "threadId": thread, "turnId": turn, "tool": "loopx_operation",
            "arguments": calls[len(results)]}})
    else:
        emit({"method": "item/agentMessage/delta", "params": {
            "threadId": thread, "turnId": turn, "delta": json.dumps({"results": results})}})
        emit({"method": "turn/completed", "params": {
            "threadId": thread, "turn": {"id": turn, "status": "completed"}}})
for line in sys.stdin:
    row = json.loads(line)
    if row.get("method") == "initialize":
        emit({"id": row["id"], "result": {}})
    elif row.get("method") == "thread/start":
        emit({"id": row["id"], "result": {"thread": {"id": thread},
            "model": "test-model", "reasoningEffort": "xhigh"}})
    elif row.get("method") == "thread/name/set":
        emit({"id": row["id"], "result": {}})
    elif row.get("method") == "turn/start":
        emit({"id": row["id"], "result": {"turn": {"id": turn}}})
        call_next()
    elif isinstance(row.get("id"), int) and row["id"] >= 100:
        result = json.loads(row["result"]["contentItems"][0]["text"])
        results.append(result)
        if result.get("proposal") and len(results) == 1:
            calls.append({"action": "consume", "proposal_id": result["proposal"]["proposal_id"],
                "consumption_id": "unapproved-native-attempt"})
        call_next()
"""


@pytest.mark.parametrize(
    "thread_id", ["source@current", "accepted+thread", "source:alternate"]
)
@pytest.mark.parametrize(
    "multiple,selected", [(False, False), (True, False), (True, True)]
)
def test_registered_source_tokens_survive_owned_native_prepare_and_store_readback(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    thread_id: str,
    multiple: bool,
    selected: bool,
) -> None:
    from examples.operation_action_fixtures import (
        GOAL_ID,
        managed_handler,
        request,
        service,
    )
    from loopx.chat.agent import CodexChatAgentSession
    from loopx.control_plane.collaboration.operation_delivery_journal import OperationDeliveryJournal
    from loopx.control_plane.turn_driver.managed_operation_host import OPERATION_TOOL, operation_tool_handler
    from loopx.paths import OPERATION_DELIVERY_JOURNAL_DIR_ENV
    from loopx.thread_agent_binding import (
        bind_thread_agent_in_registry,
        resolve_registry_thread_agent_binding,
    )

    retained_directory = tmp_path / "retained-journals"
    monkeypatch.setenv(OPERATION_DELIVERY_JOURNAL_DIR_ENV, str(retained_directory))
    api, store = service(tmp_path)
    route = {"host_surface": "custom-host", "thread_id": thread_id}
    for source in [
        route,
        *(
            [{"host_surface": "custom-host", "thread_id": "safe-second"}]
            if multiple
            else []
        ),
    ]:
        bound = bind_thread_agent_in_registry(
            registry_path=api.registry_path,
            goal_id=GOAL_ID,
            agent_id="finance-fixture-agent",
            execute=True,
            **source,
        )
        assert bound["ok"] and bound["written"]
        assert (
            resolve_registry_thread_agent_binding(
                registry_path=api.registry_path, **source
            )["status"]
            == "bound"
        )
    value = request()
    value["normalized_parameters"].pop("executor")
    value["normalized_parameters"]["projection"]["simulated"] = False
    arguments = {"action": "prepare", "request": value}
    monkeypatch.setenv("FAKE_SOURCE_TOOL_CALLS", json.dumps([arguments, arguments]))
    executable = tmp_path / "fake-source-prepare-server"
    executable.write_text(SOURCE_PREPARE_SERVER)
    executable.chmod(0o700)
    session = CodexChatAgentSession.start(
        codex_bin=str(executable),
        work_dir=tmp_path,
        goal_id=GOAL_ID,
        objective="Synthetic source preparation",
        execution_mode=True,
        sandbox="read-only",
        model="test-model",
        reasoning_effort="xhigh",
        dynamic_tools=[OPERATION_TOOL],
        hard_timeout_sec=10,
        response_timeout_sec=5,
    )
    try:
        session.bound_tool_handler = managed_handler(
            api, store, session_id=session.thread_id
        )
        if selected:
            session.bound_tool_handler = operation_tool_handler(
                runtime_root=store.root.parent.parent,
                registry_path=api.registry_path,
                lineage={
                    "goal_id": GOAL_ID,
                    "agent_id": "finance-fixture-agent",
                    "todo_id": "todo-managed",
                },
                session_id=session.thread_id,
                profile_digest="c" * 64,
                model="test-model",
                reasoning_effort="xhigh",
                source_route=route,
            )
        results = session.send(
            "Prepare the supplied synthetic proposal; no domain effects.",
            output_schema={
                "type": "object",
                "properties": {"results": {"type": "array"}},
                "required": ["results"],
            },
        )["results"]
    finally:
        session.bound_tool_handler = None
        session.close()
    if multiple and not selected:
        assert all(
            result.get("error") == "operation_source_route_ambiguous"
            for result in results
        )
        assert store.list() == []
    else:
        first, replay, refused = results
        assert first["ok"] and first["execution_allowed"] is False
        persisted = store.load(first["proposal"]["proposal_id"])
        assert persisted["normalized_parameters"]["source_route"] == {
            "goal_id": GOAL_ID,
            "agent_id": "finance-fixture-agent",
            **route,
        }
        executor = persisted["normalized_parameters"]["executor"]
        assert (
            executor["session_id"] == "owned-source-test-thread"
            and executor["profile_digest"] == "c" * 64
        )
        assert (
            replay["proposal"]["proposal_id"] == persisted["proposal_id"]
            and len(store.list()) == 1
        )
        journal = OperationDeliveryJournal(store.root.parent.parent)
        assert journal.root.parent == retained_directory
        (entry,) = journal.root.glob("*.json")
        retained = json.loads(entry.read_text())
        assert retained["proposal_id"] == persisted["proposal_id"]
        assert retained["request_digest"] == persisted["request_digest"]
        assert retained["dispatch"] is None
        assert refused["ok"] is False


@pytest.mark.parametrize("operations", [False, True])
@pytest.mark.parametrize("interrupted", [False, True])
def test_workflow_repair_visible_on_start_and_resume(tmp_path, monkeypatch, capsys, operations, interrupted):
    from test_loopx_turn_codex_cli import _fake_codex

    home = tmp_path / "profile"
    incomplete = home / "skills" / "loopx-project" / "SKILL.md"
    backup = home / "skills" / ".loopx-project.previous.interrupted" / "SKILL.md"
    if interrupted:
        backup.parent.mkdir(parents=True)
        backup.write_text("user recovery copy")
    else:
        incomplete.mkdir(parents=True)
    monkeypatch.setenv("CODEX_HOME", str(home))
    if operations:
        executable = tmp_path / "fake-codex-operation"
        executable.write_text(FAKE_SERVER)
        executable.chmod(0o700)
        launch = run_codex_operation_host
        options = {"registry_path": _registered_host_goal(tmp_path)}
    else:
        executable, log = _fake_codex(tmp_path)
        monkeypatch.setenv("FAKE_CODEX_LOG", str(log))
        launch = run_codex_cli_host
        options = {}
    runtime = tmp_path / "runtime"
    sessions = []
    for action, key in (("start_new", "a"), ("resume", "b")):
        request = _request(session_action=action, turn_key="sha256:" + key * 64)
        result = launch(request, runtime_root=runtime, project=tmp_path, codex_bin=str(executable),
                        model="test-model", reasoning_effort="xhigh", timeout_seconds=10, **options)
        assert result["turn_key"] == request["turn_key"]
        sessions.append(load_codex_cli_session(runtime, lineage=_lineage(request))["session_id"])
        captured = capsys.readouterr()
        assert "repair_required" in captured.err and "loopx-project" in captured.err
        assert str(home) not in captured.err and "repair_required" not in captured.out
        assert (home / "skills" / "loopx" / "SKILL.md").is_file()
        if interrupted:
            assert backup.read_text() == "user recovery copy"
            assert not incomplete.exists()
        else:
            assert incomplete.is_dir()
    assert sessions[0] == sessions[1]


@pytest.mark.parametrize("deadline", [None, 5])
def test_owned_app_server_process_authenticates_native_metadata_and_resumes_same_profile(
    tmp_path: Path, deadline, monkeypatch: pytest.MonkeyPatch,
) -> None:
    executable = tmp_path / "fake-codex-operation"
    executable.write_text(FAKE_SERVER)
    executable.chmod(0o700)
    config_log = tmp_path / "mcp-config.jsonl"
    monkeypatch.setenv("FAKE_OPERATION_MCP_LOG", str(config_log))
    name_log = tmp_path / "thread-names.jsonl"
    monkeypatch.setenv("FAKE_OPERATION_THREAD_NAME_FILE", str(name_log))
    options = {
        "runtime_root": tmp_path / "runtime",
        "registry_path": _registered_host_goal(tmp_path),
        "project": tmp_path,
        "codex_bin": str(executable),
        "model": "test-model",
        "reasoning_effort": "xhigh",
        "source_route": {"host_surface": "codex-app", "thread_id": "source-one"},
        "timeout_seconds": deadline,
        "mcp_server": {
            "schema_version": "codex_stdio_mcp_server_v0",
            "name": "loopx_delegation",
            "command": [sys.executable, "-m", "loopx.collaboration_mcp"],
        },
    }
    first = run_codex_operation_host(_request(), **options)
    assert first["result_kind"] == "wait"
    validation = validate_loopx_turn_host_result(
        {"transaction": {"turn_key": _request()["turn_key"]}}, first
    )
    assert validation["ok"], validation["errors"]
    binding = load_codex_cli_session(
        options["runtime_root"], lineage=_lineage(_request())
    )
    assert binding["operation_transport"] == "app-server-operation-tools-v0"
    second = run_codex_operation_host(
        _request(session_action="resume", turn_key="sha256:" + "b" * 64),
        **{**options, "source_route": {"host_surface": "codex-app", "thread_id": "source-two"}},
    )
    assert second["turn_key"] == "sha256:" + "b" * 64
    assert [json.loads(line)["threadId"] for line in name_log.read_text().splitlines()] == [binding["session_id"]]
    configs = [json.loads(line) for line in config_log.read_text().splitlines()]
    assert [config["loopx_delegation"]["env"] for config in configs] == [
        {
            "LOOPX_TURN_KEY": "sha256:" + turn_character * 64,
            "LOOPX_TURN_GOAL_ID": "fixture-goal",
            "LOOPX_TURN_AGENT_ID": "codex-fixture",
            "LOOPX_TURN_WORKSPACE": str(tmp_path.resolve()),
        }
        for turn_character in "ab"
    ]
    assert (
        load_codex_cli_session(options["runtime_root"], lineage=_lineage(_request()))
        == binding
    )
    with pytest.raises(ValueError, match="profile changed"):
        run_codex_operation_host(
            _request(session_action="resume"), **{**options, "reasoning_effort": "high"}
        )
    with pytest.raises(ValueError, match="original managed transport"):
        run_codex_cli_host(
            _request(session_action="resume"),
            **{key: value for key, value in options.items() if key not in {"registry_path", "source_route"}},
        )


def test_owned_app_server_refuses_to_publish_unpersisted_thread(tmp_path, monkeypatch):
    executable = tmp_path / "fake-codex-operation"
    executable.write_text(FAKE_SERVER)
    executable.chmod(0o700)
    request = _request()
    runtime = tmp_path / "runtime"
    prompt = tmp_path / "unexpected-prompt.txt"
    monkeypatch.setenv("FAKE_OPERATION_REFUSE_THREAD_NAME", "1")
    monkeypatch.setenv("FAKE_OPERATION_PROMPT_FILE", str(prompt))

    with pytest.raises(BuiltInHostError, match="codex_operation_host_host_gate") as error:
        run_codex_operation_host(
            request, runtime_root=runtime, registry_path=_registered_host_goal(tmp_path),
            project=tmp_path, codex_bin=str(executable), model="test-model", reasoning_effort="xhigh",
        )
    assert error.value.recovery_kind is None
    assert load_codex_cli_session(runtime, lineage=_lineage(request)) is None
    assert not prompt.exists()


@pytest.mark.parametrize("provider", ["file", "sqlite"])
def test_admitted_turn_cli_launches_owned_transport_without_plain_cli_fallback(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, provider: str,
) -> None:
    from loopx.cli import main as cli_main

    project, runtime, registry = _write_live_fixture(tmp_path, provider=provider)
    executable = tmp_path / "fake-codex-operation"
    executable.write_text(FAKE_SERVER)
    executable.chmod(0o700)
    _enable_default_oar_for_codex(monkeypatch, executable)

    def forbidden_plain_cli(*args, **kwargs):
        pytest.fail("Operation opt-in must not downgrade to plain Codex exec")

    monkeypatch.setattr(
        "loopx.cli_commands.turn_run_once.run_codex_cli_host",
        forbidden_plain_cli,
    )
    selected_route = {"host_surface": "codex-app", "thread_id": "source-thread"}
    observed_routes = []

    def operation_host(*args, **kwargs):
        observed_routes.append(kwargs["source_route"])
        return run_codex_operation_host(*args, **kwargs)

    monkeypatch.setattr("loopx.control_plane.turn_driver.codex_operation_host.run_codex_operation_host", operation_host)
    arguments = [
        "--registry", str(registry), "--runtime-root", str(runtime), "--format", "json",
        "turn", "run-once", "--goal-id", "loopx-turn-fixture", "--agent-id", "codex-fixture",
        "--host", "codex-cli", "--project", str(project),
        "--no-global-sync", "--codex-operation-tools", "--codex-bin", str(executable),
        "--codex-operation-source-route-json", json.dumps(selected_route),
        "--codex-model", "test-model", "--codex-reasoning-effort", "xhigh",
        "--codex-sandbox", "read-only", "--timeout-seconds", "5",
        "--validation-command-json", json.dumps([sys.executable, "-c", "import json,sys; json.load(sys.stdin)"]),
    ]
    lineage = {"goal_id": "loopx-turn-fixture", "agent_id": "codex-fixture", "todo_id": "todo_fixture0001"}
    output = io.StringIO()
    with contextlib.redirect_stdout(output):
        dry_exit = cli_main(arguments)
    dry = json.loads(output.getvalue())
    assert dry_exit == 0, dry
    assert load_codex_cli_session(runtime, lineage=lineage) is None
    output = io.StringIO()
    with contextlib.redirect_stdout(output):
        exit_code = cli_main([*arguments, "--execute"])
    payload = json.loads(output.getvalue())
    assert exit_code == 0, json.dumps(payload, indent=2)
    assert payload["host"] == {"executable": "built-in", "kind": "codex-cli"}
    binding = load_codex_cli_session(runtime, lineage=lineage)
    assert binding["operation_transport"] == "app-server-operation-tools-v0"
    assert binding["session_id"] == "owned-app-server-thread"
    assert payload["effects"]["quota_spent"] is False
    assert observed_routes == [selected_route]


def test_source_route_cli_requires_owned_operation_transport(tmp_path, capsys):
    from loopx.cli import main as cli_main

    project, runtime, registry = _write_live_fixture(tmp_path)
    rc = cli_main([
        "--registry", str(registry), "--runtime-root", str(runtime), "--format", "json",
        "turn", "run-once", "--goal-id", "loopx-turn-fixture", "--agent-id", "codex-fixture",
        "--host", "codex-cli", "--project", str(project),
        "--no-global-sync", "--codex-operation-source-route-json",
        json.dumps({"host_surface": "codex-app", "thread_id": "source-thread"}),
    ])
    assert rc != 0
    assert "requires --codex-operation-tools" in capsys.readouterr().out


@pytest.mark.parametrize(
    "change",
    [{"model": None}, {"reasoning_effort": None}, {"sandbox": "danger-full-access"}],
)
def test_operation_host_refuses_unpinned_or_widened_profile_before_launch(
    tmp_path: Path, change: dict
) -> None:
    with pytest.raises(ValueError):
        run_codex_operation_host(
            _request(),
            runtime_root=tmp_path / "runtime",
            registry_path=tmp_path / "registry.json",
            project=tmp_path,
            **{"model": "test-model", "reasoning_effort": "xhigh", **change},
        )
    assert not (tmp_path / "runtime").exists()


@pytest.mark.parametrize("registered", [False, None])
def test_operation_host_rejects_absent_goal_authority_before_native_start(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, registered,
) -> None:
    from loopx.chat import agent as chat_agent

    registry = tmp_path / "registry.json"
    if registered is False:
        registry.write_text(json.dumps({"schema_version": 1, "goals": []}))
    executable = tmp_path / "fake-codex-operation"
    executable.write_text(FAKE_SERVER)
    executable.chmod(0o700)
    start = chat_agent.subprocess.Popen

    def forbidden_start(command, *args, **kwargs):
        if command[0] == str(executable):
            pytest.fail("missing Goal authority cannot create a native process")
        return start(command, *args, **kwargs)

    monkeypatch.setattr("loopx.chat.agent.subprocess.Popen", forbidden_start)
    with pytest.raises(FirstPartyHostRuntimeRejected):
        run_codex_operation_host(
            _request(), registry_path=registry, runtime_root=tmp_path / "runtime",
            project=tmp_path, codex_bin=str(executable), model="test-model",
            reasoning_effort="xhigh",
        )


def test_operation_host_owner_stop_leaves_codex_profile_untouched(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """An owner-stopped Goal must not write workflow skills into CODEX_HOME before launch admission."""
    codex_home = tmp_path / "isolated-codex-home"
    codex_home.mkdir()
    monkeypatch.setenv("CODEX_HOME", str(codex_home))
    registry = _registered_host_goal(tmp_path)
    doc = json.loads(registry.read_text(encoding="utf-8"))
    doc["goals"][0]["activation"] = {"status": "stopped", "reason": "owner_stopped"}
    registry.write_text(json.dumps(doc), encoding="utf-8")

    executable = tmp_path / "fake-codex-operation"
    executable.write_text(FAKE_SERVER)
    executable.chmod(0o700)
    with pytest.raises(FirstPartyHostRuntimeRejected):
        run_codex_operation_host(
            _request(),
            registry_path=registry,
            runtime_root=tmp_path / "runtime",
            project=tmp_path,
            codex_bin=str(executable),
            model="test-model",
            reasoning_effort="xhigh",
        )
    assert list(codex_home.iterdir()) == []


@pytest.mark.skipif(os.name != "posix", reason="POSIX process-group qualification")
@pytest.mark.parametrize("hang", [False, True])
def test_owned_operation_host_reaps_descendants_on_success_and_timeout(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, hang: bool
) -> None:
    executable = tmp_path / "fake-codex-operation"
    executable.write_text(FAKE_SERVER)
    executable.chmod(0o700)
    marker = tmp_path / "owned-child"
    monkeypatch.setenv("FAKE_OPERATION_CHILD_MARKER", str(marker))
    if hang:
        monkeypatch.setenv("FAKE_OPERATION_HANG", "1")
    options = dict(
        runtime_root=tmp_path / "runtime",
        registry_path=_registered_host_goal(tmp_path),
        project=tmp_path,
        codex_bin=str(executable),
        model="test-model",
        reasoning_effort="xhigh",
        timeout_seconds=1 if hang else 5,
    )
    if hang:
        with pytest.raises(BuiltInHostError, match="timeout"):
            run_codex_operation_host(_request(), **options)
    else:
        assert run_codex_operation_host(_request(), **options)["result_kind"] == "wait"
    assert marker.exists()
    modified = marker.stat().st_mtime_ns
    time.sleep(0.1)
    assert marker.stat().st_mtime_ns == modified


@pytest.mark.skipif(
    not os.environ.get("LOOPX_QUALIFY_CODEX_OPERATION_HOST"),
    reason="explicit live-host release qualification only",
)
@pytest.mark.parametrize(
    ("model", "effort"), [("gpt-6-sol", "xhigh"), ("gpt-6-luna", "max")]
)
def test_live_owned_app_server_native_tool_metadata(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, model: str, effort: str
) -> None:

    from loopx.control_plane.turn_driver import managed_operation_host
    original = managed_operation_host.operation_tool_handler
    calls = []

    def observe(**options):
        handler = original(**options)

        def record(tool, arguments, native):
            result = handler(tool, arguments, native)
            calls.append((arguments.get("action"), native, result.get("ok")))
            return result

        return record

    monkeypatch.setattr(managed_operation_host, "operation_tool_handler", observe)
    request = _request()
    request["turn_envelope"]["action"]["selected_todo"]["text"] = (
        "Non-financial transport qualification only. Call loopx_operation context once. "
        "Do not use shell, create proposals, send messages or perform any external effect. "
        "Return result_kind wait with the exact supplied Turn key, using only the existing result schema. "
        "Report the context retrieval in summary; leave non-applicable material-work fields empty."
    )
    options = dict(
        runtime_root=tmp_path / "runtime",
        registry_path=_registered_host_goal(tmp_path),
        project=tmp_path,
        model=model,
        reasoning_effort=effort,
        timeout_seconds=120,
    )
    result = run_codex_operation_host(request, **options)
    validation = validate_loopx_turn_host_result(
        {"transaction": {"turn_key": request["turn_key"]}}, result
    )
    assert validation["ok"], validation["errors"]
    assert result["turn_key"] == request["turn_key"]
    assert result["result_kind"] == "wait"
    assert calls and all(
        action == "context" and ok and native["host_turn_id"]
        for action, native, ok in calls
    )
    first_thread = calls[0][1]["thread_id"]
    first_turn = calls[0][1]["host_turn_id"]
    calls.clear()
    request["session"]["action"] = "resume"
    request["turn_key"] = "sha256:" + "b" * 64
    continued = run_codex_operation_host(request, **options)
    validation = validate_loopx_turn_host_result(
        {"transaction": {"turn_key": request["turn_key"]}}, continued
    )
    assert validation["ok"], validation["errors"]
    assert (
        continued["result_kind"] == "wait"
        and continued["turn_key"] == request["turn_key"]
    )
    assert calls and all(
        action == "context" and ok and native["thread_id"] == first_thread
        and native["host_turn_id"] != first_turn
        for action, native, ok in calls
    )
