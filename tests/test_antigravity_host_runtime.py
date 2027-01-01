"""Native host schemas and bounded recovery of the original input."""

from argparse import Namespace
import json
import os
from pathlib import Path
import shlex
import subprocess
import sys

import pytest

from loopx.hosts.agy import (
    build_antigravity_hooks_template,
    build_antigravity_sidecar_template,
)
from loopx.hosts.agy import host_runtime as runtime
from loopx.slash_command_install import (
    ANTIGRAVITY_HOOKS_MARKER_NAME,
    _merge_managed_hooks_json,
)


NETWORK_ERROR = "agent executor error: generating and executing: stream reading error: unexpected EOF"


def bound(tmp_path):
    return Namespace(
        cli_bin="loopx",
        registry=None,
        runtime_root=None,
        goal_id="work",
        agent_id="worker",
        conversation_id="native-chat",
        agentapi="agentapi",
        state_dir=str(tmp_path / "recovery"),
    )


def test_watchdog_resolves_bound_source_session_goal(tmp_path):
    from loopx.control_plane.projects.registry_codec import source_session_registry_transaction

    args = bound(tmp_path)
    registry = tmp_path / "registry.json"
    root = tmp_path / "runtime"
    args.registry, args.runtime_root = str(registry), str(root)
    instance = "ginst_" + "a" * 32
    with source_session_registry_transaction(registry, operation="setup_watchdog_binding", create=lambda: {
        "profile_id": "source_session_v1",
        "goals": [{"id": args.goal_id, "repo": str(tmp_path), "status": "active",
                   "goal_instance_id": instance,
                   "coordination": {"registered_agents": [args.agent_id], "thread_agent_bindings": [
                       {"host_surface": "agy", "thread_id": args.conversation_id, "agent_id": args.agent_id},
                   ]}}],
        "session_bindings": [], "session_receipts": [], "lifetime_receipts": [],
    }) as transaction:
        transaction.commit(transaction.payload_copy())

    route = runtime._watchdog_route(args)
    assert route is not None
    assert (route.registry, route.runtime_root, route.goal_instance_id) == (registry, root, instance)
    args.conversation_id = "unrelated-conversation"
    assert runtime._watchdog_route(args) is None


def event(**changes):
    return {
        "conversationId": "native-chat",
        "terminationReason": "ERROR",
        "fullyIdle": True,
        "lastUserInput": "Continue the authorized work",
        "error": NETWORK_ERROR,
        **changes,
    }


@pytest.mark.parametrize(
    "change",
    [
        {"conversationId": "another-chat"},
        {"terminationReason": "USER_CANCELED"},
        {"terminationReason": "NO_TOOL_CALL"},
        {"terminationReason": "MAX_TOKEN_BUDGET_EXCEEDED"},
    ],
)
def test_unrelated_stop_and_user_stop_never_query_quota_or_continue(
    tmp_path, monkeypatch, change
):
    def forbidden(*_, **_kwargs):
        pytest.fail("unrelated native stop must have no Core side effects")

    monkeypatch.setattr(runtime, "_admitted", forbidden)
    assert runtime.stop_hook(bound(tmp_path), event(**change)) == {}
    assert not (tmp_path / "recovery").exists()


@pytest.mark.parametrize(
    ("change", "expected_skip_reason"),
    [
        ({"fullyIdle": False}, "not_fully_idle"),
        ({"lastUserInput": ""}, "missing_last_user_input"),
        ({"error": "EOF"}, "non_retryable_error"),
        ({"error": "permission denied"}, "non_retryable_error"),
        ({"error": "quota exhausted"}, "non_retryable_error"),
    ],
)
def test_unmatched_error_stop_never_queries_quota_and_logs_private_diagnostics(
    tmp_path, monkeypatch, change, expected_skip_reason
):
    def forbidden(*_, **_kwargs):
        pytest.fail("unmatched ERROR stop must have no Core side effects")

    args = bound(tmp_path)
    monkeypatch.setattr(runtime, "_admitted", forbidden)
    assert runtime.stop_hook(args, event(**change)) == {}
    assert not runtime._state_path(args).exists()
    log_path = runtime._stop_error_log_path(args)
    assert log_path.exists()
    lines = [json.loads(line) for line in log_path.read_text(encoding="utf-8").splitlines() if line.strip()]
    assert len(lines) == 1
    assert lines[0]["skip_reason"] == expected_skip_reason
    assert lines[0]["termination_reason"] == "ERROR"
    assert "Continue the authorized work" not in log_path.read_text(encoding="utf-8")


def test_unmatched_stop_error_log_is_private_redacted_and_bounded(tmp_path):
    args = bound(tmp_path)
    bearer_fixture = " ".join(["Bearer", "fixture_tok_12345678"])
    key_fixture = "".join(["api", "_key=", "fixtureval999"])
    home_fixture = "/" + "Users/alice/private/path"
    secret_error = {
        "shortError": (
            f"failed to construct executor: {bearer_fixture} "
            f"{key_fixture} {home_fixture} " + ("x" * 400)
        ),
        "fullError": "stack trace should not be dumped",
    }
    for index in range(runtime._MAX_STOP_ERROR_LOG_ENTRIES + 5):
        payload = event(
            error={**secret_error, "shortError": f"err-{index} {secret_error['shortError']}"},
            lastUserInput=f"private user prompt {index}",
        )
        assert runtime.stop_hook(args, payload) == {}
    log_path = runtime._stop_error_log_path(args)
    if os.name == "posix":
        assert (log_path.stat().st_mode & 0o777) == 0o600
    raw = log_path.read_text(encoding="utf-8")
    assert "fixture_tok_12345678" not in raw
    assert "fixtureval999" not in raw
    assert home_fixture not in raw
    assert "private user prompt" not in raw
    assert args.conversation_id not in raw
    assert "stack trace should not be dumped" not in raw
    entries = [json.loads(line) for line in raw.splitlines() if line.strip()]
    assert len(entries) == runtime._MAX_STOP_ERROR_LOG_ENTRIES
    assert entries[-1]["error_summary"].startswith(f"err-{runtime._MAX_STOP_ERROR_LOG_ENTRIES + 4}")
    assert "[REDACTED]" in entries[-1]["error_summary"]
    assert "~/private/path" in entries[-1]["error_summary"]
    assert len(entries[-1]["error_summary"]) <= runtime._STOP_ERROR_SUMMARY_MAX_CHARS


def test_watchdog_skips_active_background_task_queued_wake_and_error_tail(
    tmp_path, monkeypatch
):
    from datetime import datetime, timezone
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
    from threading import Thread

    args = bound(tmp_path)
    args.registry = str(tmp_path / "registry.json")
    args.runtime_root = str(tmp_path / "runtime")
    route = runtime._WatchdogRoute(
        registry=Path(args.registry),
        runtime_root=Path(args.runtime_root),
        goal_instance_id="ginst_fixture",
    )
    steps: list[dict[str, object]] = []
    sent: list[str] = []

    class LanguageServer(BaseHTTPRequestHandler):
        def do_POST(self) -> None:
            payload = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            method = self.path.rsplit("/", 1)[-1]
            if method == "GetCascadeTrajectory":
                body = json.dumps({"numTotalSteps": len(steps), "trajectory": {"cascadeId": args.conversation_id}}).encode()
            elif method == "GetCascadeTrajectorySteps":
                start, end = payload["stepOffset"], payload["endIndex"]
                body = json.dumps({"steps": steps[start:end]}).encode()
            elif method == "SendUserCascadeMessage":
                sent.append(payload["items"][0]["text"])
                body = b"{}"
            else:
                self.send_error(404)
                return
            self.send_response(200)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *_args: object) -> None:
            pass

    now = [1_800_000_000.0]
    last_mod = now[0] - 5000.0
    monkeypatch.setattr(runtime.time, "time", lambda: now[0])
    monkeypatch.setattr(runtime, "_watchdog_route", lambda _a: route)
    monkeypatch.setattr(runtime, "_probe_pending_inbox_attention", lambda _a, _r: Namespace(status="empty", digest=None, signal_keys=()))
    monkeypatch.setattr(runtime, "_probe_cascade_summary", lambda *_: ("CASCADE_RUN_STATUS_IDLE", last_mod))
    monkeypatch.setattr(runtime, "_process_start_epoch", lambda _pid: last_mod - 100.0)
    monkeypatch.setattr(runtime, "_admitted", lambda _a: True)

    with ThreadingHTTPServer(("127.0.0.1", 0), LanguageServer) as server:
        runner = Thread(target=server.serve_forever, daemon=True)
        runner.start()
        monkeypatch.setattr(runtime, "_discover_endpoint", lambda: (f"http://127.0.0.1:{server.server_port}", "tok", 42))
        try:
            # 1. Active non-timer background task skips waking.
            steps[:] = [
                {"type": "CORTEX_STEP_TYPE_RUN_COMMAND", "status": "CORTEX_STEP_STATUS_RUNNING", "taskDetails": {"title": "pytest"}},
                {"type": "CORTEX_STEP_TYPE_PLANNER_RESPONSE", "status": "CORTEX_STEP_STATUS_DONE"},
            ]
            res = runtime.heartbeat_tick(args)
            assert res["action"] == "skipped" and res["reason"] == "active_background_task"
            assert sent == []

            # 2. Queued unexecuted LoopX wake at tail skips waking to prevent Send all (2).
            steps[:] = [
                {"type": "CORTEX_STEP_TYPE_PLANNER_RESPONSE", "status": "CORTEX_STEP_STATUS_DONE"},
                {
                    "type": "CORTEX_STEP_TYPE_USER_INPUT",
                    "status": "CORTEX_STEP_STATUS_DONE",
                    "userInput": {"userResponse": "LoopX managed heartbeat bootstrap v2\n..."},
                },
            ]
            res = runtime.heartbeat_tick(args)
            assert res["action"] == "skipped" and res["reason"] == "queued_wake_pending"
            assert sent == []

            # 3. Recent ERROR tail skips waking during cooldown.
            recent_iso = datetime.fromtimestamp(now[0] - 60, tz=timezone.utc).isoformat()
            steps[:] = [
                {
                    "type": "CORTEX_STEP_TYPE_ERROR_MESSAGE",
                    "status": "CORTEX_STEP_STATUS_DONE",
                    "metadata": {"createdAt": recent_iso},
                    "errorMessage": {"error": {"errorId": "err-tail-1", "shortError": "plan model not specified"}},
                }
            ]
            res = runtime.heartbeat_tick(args)
            assert res["action"] == "skipped" and res["reason"] == "recent_error_cooldown"
            assert sent == []

            # 4. Aged ERROR tail allows one recovery wake, then blocks repeat wake on same unrecovered anchor.
            now[0] += runtime._ERROR_TAIL_COOLDOWN_SECONDS + 30
            res = runtime.heartbeat_tick(args)
            assert res["action"] == "woken" and len(sent) == 1
            now[0] += runtime.DEFAULT_STALL_COOLDOWN_SECONDS + 30
            res = runtime.heartbeat_tick(args)
            assert res["action"] == "skipped" and res["reason"] == "error_tail_unrecovered"
            assert len(sent) == 1

            # 5. Running schedule timer must NOT block waking once conversation is healthy again.
            steps[:] = [
                {
                    "type": "CORTEX_STEP_TYPE_GENERIC",
                    "status": "CORTEX_STEP_STATUS_RUNNING",
                    "taskDetails": {"title": "2h timer", "description": "Timer: 2h, Prompt: LoopX"},
                },
                {"type": "CORTEX_STEP_TYPE_PLANNER_RESPONSE", "status": "CORTEX_STEP_STATUS_DONE"},
            ]
            res = runtime.heartbeat_tick(args)
            assert res["action"] == "woken" and len(sent) == 2

            # 6. Cleared non-user-visible error step must NOT block waking (including with new inbox signal).
            cleared_iso = datetime.fromtimestamp(now[0] - 60, tz=timezone.utc).isoformat()
            steps[:] = [
                {
                    "type": "CORTEX_STEP_TYPE_ERROR_MESSAGE",
                    "status": "CORTEX_STEP_STATUS_CLEARED",
                    "metadata": {"createdAt": cleared_iso},
                    "errorMessage": {"shouldShowUser": False, "error": {"errorId": "err-cleared-1"}},
                }
            ]
            now[0] += runtime.DEFAULT_STALL_COOLDOWN_SECONDS + 30
            res = runtime.heartbeat_tick(args)
            assert res["action"] == "woken" and len(sent) == 3
        finally:
            server.shutdown()
            runner.join(timeout=5)


def test_watchdog_rolls_back_error_anchor_on_conclusively_unsent_long_idle_wake(
    tmp_path, monkeypatch
):
    from datetime import datetime, timezone

    args = bound(tmp_path)
    args.registry = str(tmp_path / "registry.json")
    args.runtime_root = str(tmp_path / "runtime")
    route = runtime._WatchdogRoute(
        registry=Path(args.registry),
        runtime_root=Path(args.runtime_root),
        goal_instance_id="ginst_fixture",
    )
    now = [1_800_000_000.0]
    last_mod = now[0] - 5000.0
    aged_iso = datetime.fromtimestamp(now[0] - 600, tz=timezone.utc).isoformat()
    error_step = {
        "type": "CORTEX_STEP_TYPE_ERROR_MESSAGE",
        "status": "CORTEX_STEP_STATUS_DONE",
        "metadata": {"createdAt": aged_iso},
        "errorMessage": {"error": {"errorId": "err-refused-1", "shortError": "plan model not specified"}},
    }
    monkeypatch.setattr(runtime.time, "time", lambda: now[0])
    monkeypatch.setattr(runtime, "_watchdog_route", lambda _a: route)
    monkeypatch.setattr(
        runtime,
        "_probe_pending_inbox_attention",
        lambda _a, _r: Namespace(status="empty", digest=None, signal_keys=()),
    )
    monkeypatch.setattr(runtime, "_discover_endpoint", lambda: ("http://127.0.0.1:4242", "tok", 42))
    monkeypatch.setattr(runtime, "_probe_cascade_summary", lambda *_: ("CASCADE_RUN_STATUS_IDLE", last_mod))
    monkeypatch.setattr(runtime, "_process_start_epoch", lambda _pid: last_mod - 100.0)
    monkeypatch.setattr(runtime, "_admitted", lambda _a: True)

    def fake_rpc(_url: str, _token: str, method: str, _payload: dict[str, object], **_k: object) -> dict[str, object]:
        if method == "GetCascadeTrajectory":
            return {"numTotalSteps": 1, "trajectory": {"cascadeId": args.conversation_id}}
        if method == "GetCascadeTrajectorySteps":
            return {"steps": [error_step]}
        raise AssertionError(f"unexpected rpc: {method}")

    monkeypatch.setattr(runtime, "_rpc_post", fake_rpc)

    attempts: list[str] = []

    def flaky_send(_url: str, _token: str, _cid: str, prompt: str) -> None:
        attempts.append(prompt)
        if len(attempts) == 1:
            raise ConnectionRefusedError("ls restarting")

    monkeypatch.setattr(runtime, "_send_wake_message", flaky_send)

    # First attempt fails conclusively before reaching server -> error anchor rolled back.
    first = runtime.heartbeat_tick(args)
    assert first["action"] == "send_failed" and first["reason"] == "long_idle_fallback"
    assert "last_woken_error_anchor" not in runtime._read_state(args)

    # Next attempt on healthy transport succeeds instead of hitting error_tail_unrecovered.
    second = runtime.heartbeat_tick(args)
    assert second["action"] == "woken" and second["reason"] == "long_idle_fallback"
    assert len(attempts) == 2

    # Once delivered, repeat wake on the same unrecovered error anchor stays blocked.
    now[0] += runtime.DEFAULT_STALL_COOLDOWN_SECONDS + 30
    third = runtime.heartbeat_tick(args)
    assert third["action"] == "skipped" and third["reason"] == "error_tail_unrecovered"
    assert len(attempts) == 2


def test_native_retry_requires_fresh_admission_and_is_bounded_per_input(
    tmp_path, monkeypatch
):
    args = bound(tmp_path)
    monkeypatch.setattr(runtime, "_native_input", lambda _, text, **_kwargs: (text, "RUNNING", 5))
    monkeypatch.setattr(runtime, "_admitted", lambda _, **_kwargs: False)
    assert runtime.stop_hook(args, event()) == {}
    monkeypatch.setattr(runtime, "_admitted", lambda _, **_kwargs: True)
    clock = [1000]
    monkeypatch.setattr(runtime.time, "time", lambda: clock[0])
    for attempt in range(4):
        response = runtime.stop_hook(args, event())
        assert (response.get("decision") == "continue") == (attempt < 2)
        if response:
            assert "heartbeat-prompt --thin" in response["reason"]
            assert "--agent-id worker" in response["reason"]
            assert "schedule(DurationSeconds>=180" in response["reason"]
        clock[0] += 61
    assert (
        runtime.stop_hook(args, event(lastUserInput="A new authorized request"))[
            "decision"
        ]
        == "continue"
    )


@pytest.mark.parametrize("delayed_revalidation", [False, True])
def test_stop_hook_shares_one_deadline_before_reserving_retry(tmp_path, monkeypatch, delayed_revalidation):
    monkeypatch.setenv("ANTIGRAVITY_LS_ADDRESS", "127.0.0.1:1234")
    monkeypatch.setenv("ANTIGRAVITY_CSRF_TOKEN", "synthetic-token")
    clock = [0.0]
    monkeypatch.setattr(runtime.time, "monotonic", lambda: clock[0])
    updates = []
    calls = []
    hook = build_antigravity_hooks_template(
        goal_id="work", agent_id="worker", conversation_id="native-chat",
        resolve_local_executable=False,
    )["loopx"]["Stop"][0]
    limit = hook["timeout"]
    user = {
        "type": "CORTEX_STEP_TYPE_USER_INPUT",
        "metadata": {"createdAt": "2026-01-01T00:00:00Z"},
        "userInput": {"userResponse": event()["lastUserInput"]},
    }

    def advance(label, seconds, timeout):
        before = clock[0]
        calls.append((label, before, timeout))
        clock[0] += min(seconds, timeout)
        if seconds > timeout:
            raise TimeoutError(label)

    def read(_url, _token, method, _payload, *, timeout):
        if method == "GetCascadeTrajectorySteps":
            advance("steps", 7.0 if updates and delayed_revalidation else 1.55, timeout)
            return {"steps": [user]}
        advance("metadata", 7.0 if updates and delayed_revalidation else 1.8, timeout)
        return {
            "status": "CASCADE_RUN_STATUS_IDLE",
            "numTotalSteps": 1,
            "trajectory": {"cascadeId": "native-chat"},
        }

    run = subprocess.run

    def core(argv, *, timeout, **options):
        if "--scheduler-observation" not in argv:
            return run(argv, timeout=timeout, **options)
        advance("Core admission", 8.0, timeout)
        updates.append("observed")
        return subprocess.CompletedProcess([], 0, stdout='{"should_run":true}')

    monkeypatch.setattr(runtime, "_rpc_post", read)
    monkeypatch.setattr(runtime.subprocess, "run", core)
    args = bound(tmp_path)
    result = runtime.stop_hook(args, event())
    assert updates == ["observed"]
    assert clock[0] < limit
    assert all(start + timeout < limit for _, start, timeout in calls)
    receipts = list(Path(args.state_dir).glob("*.json"))
    if delayed_revalidation:
        assert result == {}
        assert not receipts
    else:
        assert result["decision"] == "continue"
        assert len(receipts) == 1
        assert json.loads(receipts[0].read_text(encoding="utf-8"))["retries"] == 1


def test_repeated_identical_native_inputs_get_distinct_retry_budgets(
    tmp_path, monkeypatch
):
    monkeypatch.setattr(runtime, "_admitted", lambda _, **_kwargs: True)
    native = ["first-input", "RUNNING", 5]
    monkeypatch.setattr(runtime, "_native_input", lambda *_, **_kwargs: tuple(native))
    clock = [1000]
    monkeypatch.setattr(runtime.time, "time", lambda: clock[0])
    for _ in range(2):
        assert runtime.stop_hook(bound(tmp_path), event())["decision"] == "continue"
        clock[0] += 61
    assert runtime.stop_hook(bound(tmp_path), event()) == {}
    native[:] = ["second-identical-input", "RUNNING", 8]
    assert runtime.stop_hook(bound(tmp_path), event())["decision"] == "continue"


def test_native_input_change_or_missing_evidence_cannot_continue(tmp_path, monkeypatch):
    monkeypatch.setattr(runtime, "_admitted", lambda _, **_kwargs: True)
    monkeypatch.setattr(runtime, "_native_input", lambda *_, **_kwargs: None)
    assert runtime.stop_hook(bound(tmp_path), event()) == {}
    snapshots = iter([("input", "RUNNING", 5), ("input", "IDLE", 5)])
    monkeypatch.setattr(runtime, "_native_input", lambda *_, **_kwargs: next(snapshots))
    assert runtime.stop_hook(bound(tmp_path), event()) == {}


def test_native_input_anchor_survives_retry_steps_and_distinguishes_identical_inputs(
    tmp_path, monkeypatch
):

    monkeypatch.setenv("ANTIGRAVITY_LS_ADDRESS", "127.0.0.1:1234")
    monkeypatch.setenv("ANTIGRAVITY_CSRF_TOKEN", "synthetic-token")
    text = "Continue"
    user = {
        "type": "CORTEX_STEP_TYPE_USER_INPUT",
        "status": "CORTEX_STEP_STATUS_DONE",
        "metadata": {"createdAt": "2026-01-01T00:00:00Z"},
        "userInput": {"userResponse": text},
    }
    steps = [user]

    def read(url, token, method, payload, **_):
        assert payload["cascadeId"] == "native-chat"
        if method == "GetCascadeTrajectorySteps":
            return {"steps": steps}
        return {
            "trajectory": {"cascadeId": "native-chat"},
            "status": "CASCADE_RUN_STATUS_RUNNING",
            "numTotalSteps": len(steps),
        }

    monkeypatch.setattr(runtime, "_rpc_post", read)
    first = runtime._native_input(bound(tmp_path), text)
    assert first is not None
    steps.append(
        {"type": "CORTEX_STEP_TYPE_ERROR_MESSAGE", "status": "CORTEX_STEP_STATUS_DONE"}
    )
    assert runtime._native_input(bound(tmp_path), text)[0] == first[0]
    steps.append({**user, "metadata": {"createdAt": "2026-01-01T00:00:05Z"}})
    assert runtime._native_input(bound(tmp_path), text)[0] != first[0]
    assert runtime._native_input(bound(tmp_path), "A changed message") is None


def test_generated_native_configs_execute_the_stdio_hook_from_another_directory(
    tmp_path, monkeypatch
):
    monkeypatch.delenv("ANTIGRAVITY_CONVERSATION_ID", raising=False)
    foreign = tmp_path / "foreign" / "loopx"
    foreign.mkdir(parents=True)
    (foreign / "__init__.py").write_text(
        'raise RuntimeError("wrong installed release")'
    )
    monkeypatch.setenv("PYTHONPATH", str(foreign.parent))
    local_package = tmp_path / "loopx"
    local_package.mkdir()
    (local_package / "__init__.py").write_text(
        'raise RuntimeError("wrong working directory")'
    )
    assert build_antigravity_hooks_template()["loopx"]["enabled"] is False
    assert "sidecar_json" in build_antigravity_sidecar_template()
    kwargs = dict(goal_id="work", agent_id="worker", conversation_id="native-chat")
    config = build_antigravity_sidecar_template(goal_id="work", agent_id="worker")[
        "sidecar_json"
    ]
    assert config["builtin"] == "schedule"
    assert config["args"][0] == "CRON_TZ=UTC */3 * * * *"
    assert config["args"][1:5] == ["agentapi", "new-conversation", "--model=pro", "--"]
    hook = build_antigravity_hooks_template(**kwargs)["loopx"]
    assert hook["enabled"] is True
    # The installed native contract consumes one event on stdin and one native
    # JSON result on stdout, not LoopX's arbitrary quota projection.
    result = subprocess.run(
        shlex.split(hook["Stop"][0]["command"]),
        input=json.dumps(event(terminationReason="USER_CANCELED")),
        cwd=tmp_path,
        text=True,
        capture_output=True,
        timeout=10,
    )
    assert result.returncode == 0, result.stderr
    assert json.loads(result.stdout) == {}


def test_stop_hook_recovers_a_non_ascii_event_under_a_locale_codec(tmp_path):
    expected = "继续授权的工作"
    script = f'''
import sys
from loopx.hosts.agy import host_runtime

def native_input(args, text, **_kwargs):
    return ("frozen-input", "RUNNING", 1) if text == {expected!r} else None

host_runtime._native_input = native_input
host_runtime._admitted = lambda args, **_kwargs: True
sys.argv = [
    "host_runtime", "stop-hook",
    "--goal-id", "work", "--agent-id", "worker",
    "--conversation-id", "native-chat", "--state-dir", sys.argv[1],
]
raise SystemExit(host_runtime.main())
'''
    payload = json.dumps(event(lastUserInput=expected), ensure_ascii=False).encode("utf-8")
    environment = {
        **os.environ,
        "PYTHONIOENCODING": "gbk",
        "PYTHONUTF8": "0",
    }
    result = subprocess.run(
        [sys.executable, "-c", script, str(tmp_path / "recovery")],
        input=payload,
        cwd=Path(__file__).resolve().parents[1],
        env=environment,
        capture_output=True,
        timeout=10,
    )

    assert result.returncode == 0, result.stderr.decode("utf-8", "replace")
    assert json.loads(result.stdout.decode("utf-8"))["decision"] == "continue"
    assert result.stderr == b""


def test_admission_decodes_utf8_core_output_under_a_locale_codec(tmp_path):
    fake_cli = tmp_path / "fake_core.py"
    fake_cli.write_text(
        "import json, sys\n"
        "sys.stdout.buffer.write(json.dumps("
        "{'should_run': True, 'note': '继续授权的工作'}, ensure_ascii=False"
        ").encode('utf-8'))\n",
        encoding="utf-8",
    )
    script = '''
import argparse
import sys
from loopx.hosts.agy import host_runtime

host_runtime._core_args = lambda args, command: [sys.executable, sys.argv[1]]
assert host_runtime._admitted(argparse.Namespace()) is True
'''
    environment = {
        **os.environ,
        "PYTHONIOENCODING": "gbk",
        "PYTHONUTF8": "0",
        "PYTHONCOERCECLOCALE": "0",
        "LC_ALL": "C",
        "LANG": "C",
    }
    result = subprocess.run(
        [sys.executable, "-c", script, str(fake_cli)],
        cwd=Path(__file__).resolve().parents[1],
        env=environment,
        capture_output=True,
        timeout=10,
    )

    assert result.returncode == 0, result.stderr.decode("utf-8", "replace")
    assert result.stdout == b""


@pytest.mark.parametrize("context_delivery", ["on", "off"])
@pytest.mark.parametrize("provider", ["file", "sqlite"])
def test_native_hook_admission_uses_real_core_ready_user_gate_and_zero_quota(
    tmp_path, monkeypatch, context_delivery, provider,
):
    from examples.control_plane.quota_plan_fixtures import (
        SCOPED_AGENT_ID,
        write_cli_fixture,
    )
    from tests.control_plane.canonical_authority_fixture import isolate_sqlite_runtime

    isolate_sqlite_runtime(tmp_path, monkeypatch)
    monkeypatch.setenv("LOOPX_CONTEXT_DELIVERY", context_delivery)
    registry, runtime_root, _ = write_cli_fixture(
        tmp_path / "core", scoped_agents=True, provider=provider,
    )
    data = json.loads(registry.read_text())
    for goal in data["goals"]:
        if goal["id"] == "throttled-half":
            goal["quota"]["allowed_slots"] = 0
    registry.write_text(json.dumps(data))
    args = bound(tmp_path)
    args.cli_bin = str(Path(sys.executable).with_name("loopx"))
    args.registry, args.runtime_root, args.agent_id = (
        str(registry),
        str(runtime_root),
        SCOPED_AGENT_ID,
    )
    run = subprocess.run
    observations = []

    def observe_cli(argv, **kwargs):
        result = run(argv, **kwargs)
        if "--scheduler-observation" in argv:
            observations.append(json.loads(result.stdout))
        return result

    monkeypatch.setattr(runtime.subprocess, "run", observe_cli)
    monkeypatch.setattr(runtime, "_native_input", lambda *_, **_kwargs: ("original-input", "IDLE", 5))
    for goal, expected in (
        ("full-speed", True),
        ("needs-operator", False),
        ("throttled-half", False),
    ):
        args.goal_id = goal
        previous_count = len(observations)
        response = runtime.stop_hook(args, event())
        assert (response.get("decision") == "continue") is expected
        if expected:
            assert "heartbeat-prompt --thin" in response["reason"]
        assert len(observations) == previous_count + 1
        decision = observations[-1]
        assert decision["should_run"] is expected
        assert set(decision["interaction_contract"]) == {"agent_channel"}
        assert "work_context" not in decision["interaction_contract"]["agent_channel"]
        assert "heartbeat_receipt" not in decision
        assert os.environ["LOOPX_CONTEXT_DELIVERY"] == context_delivery
    assert not (runtime_root / "context-delivery").exists()


def test_hooks_migrate_only_an_unchanged_owned_legacy_entry(tmp_path):
    path = tmp_path / "hooks.json"
    legacy = {"event": "before_continuation", "command": "loopx"}
    unrelated = {"Stop": [{"type": "command", "command": "echo '{}'"}]}
    original = {"hooks": {"loopx": legacy}, "personal-hook": unrelated}
    path.write_text(json.dumps(original))
    args = dict(config_path=path, cli_bin="loopx", uninstall=False)
    assert (
        _merge_managed_hooks_json(**args, execute=True)
        == "skipped_user_owned_hooks_entry"
    )
    assert json.loads(path.read_text()) == original
    marker = tmp_path / ANTIGRAVITY_HOOKS_MARKER_NAME
    marker.write_text(json.dumps({"hooks": {"loopx": legacy}}))
    assert _merge_managed_hooks_json(**args, execute=False) == "would_write"
    assert json.loads(path.read_text()) == original
    assert _merge_managed_hooks_json(**args, execute=True) == "written"
    result = json.loads(path.read_text())
    assert result["personal-hook"] == unrelated
    assert "hooks" not in result
    assert result["loopx"]["enabled"] is False
    assert "Stop" in result["loopx"]
    assert _merge_managed_hooks_json(**args, execute=True) == "unchanged"
    assert (
        _merge_managed_hooks_json(
            config_path=path, cli_bin="loopx", uninstall=True, execute=True
        )
        == "retired"
    )
    assert json.loads(path.read_text()) == {"personal-hook": unrelated}


def test_native_input_paginates_with_step_offset_from_tail(tmp_path, monkeypatch):

    monkeypatch.setenv("ANTIGRAVITY_LS_ADDRESS", "127.0.0.1:1234")
    monkeypatch.setenv("ANTIGRAVITY_CSRF_TOKEN", "synthetic-token")
    text = "Continue tail ask"
    steps = [
        {
            "type": "CORTEX_STEP_TYPE_GENERIC",
            "status": "CORTEX_STEP_STATUS_DONE",
            "metadata": {
                "createdAt": "2026-01-01T00:00:00Z",
                **({"sourceTrajectoryStepInfo": {"stepIndex": idx}} if idx > 0 else {}),
            },
        }
        for idx in range(139)
    ]
    steps.append(
        {
            "type": "CORTEX_STEP_TYPE_USER_INPUT",
            "status": "CORTEX_STEP_STATUS_DONE",
            "metadata": {
                "createdAt": "2026-01-01T00:05:00Z",
                "sourceTrajectoryStepInfo": {"stepIndex": 139},
            },
            "userInput": {"userResponse": text},
        }
    )
    step_offsets = []

    def read(_url, _token, method, payload, **_):
        if method == "GetCascadeTrajectorySteps":
            offset = int(payload["stepOffset"])
            step_offsets.append(offset)
            return {"steps": steps[offset : offset + 60]}
        return {
            "trajectory": {"cascadeId": "native-chat"},
            "status": "CASCADE_RUN_STATUS_IDLE",
            "numTotalSteps": len(steps),
        }

    monkeypatch.setattr(runtime, "_rpc_post", read)
    result = runtime._native_input(bound(tmp_path), text)
    assert result is not None and result[1:] == ("CASCADE_RUN_STATUS_IDLE", 140)
    assert step_offsets == [12, 72, 132]


def test_native_input_uses_extended_timeout_for_large_trajectories(tmp_path, monkeypatch):

    monkeypatch.setenv("ANTIGRAVITY_LS_ADDRESS", "127.0.0.1:1234")
    monkeypatch.setenv("ANTIGRAVITY_CSRF_TOKEN", "synthetic-token")
    timeouts: list[tuple[str, object]] = []
    text = "Continue large resident session"
    steps = [
        {
            "type": "CORTEX_STEP_TYPE_USER_INPUT",
            "status": "CORTEX_STEP_STATUS_DONE",
            "metadata": {"createdAt": "2026-01-01T00:05:00Z"},
            "userInput": {"userResponse": text},
        }
    ]

    def read(_url, _token, method, _payload, **kwargs):
        timeouts.append((method, kwargs.get("timeout")))
        if method == "GetCascadeTrajectorySteps":
            return {"steps": steps}
        return {
            "trajectory": {"cascadeId": "native-chat"},
            "status": "CASCADE_RUN_STATUS_IDLE",
            "numTotalSteps": len(steps),
        }

    monkeypatch.setattr(runtime, "_rpc_post", read)
    result = runtime._native_input(bound(tmp_path), text)
    assert result is not None
    assert [m for m, _ in timeouts] == [
        "GetCascadeTrajectory",
        "GetCascadeTrajectorySteps",
        "GetCascadeTrajectory",
    ]
    assert all(isinstance(t, (int, float)) and t >= 5.0 for _, t in timeouts)


def _install_conversation_hooks(path, *, agent_id, conversation_id, execute):
    return _merge_managed_hooks_json(
        config_path=path,
        cli_bin="loopx",
        goal_id="g1",
        agent_id=agent_id,
        conversation_id=conversation_id,
        uninstall=False,
        execute=execute,
        resolve_local_executable=False,
    )


def _preview_hook_removal(path, *, conversation_id, execute):
    return _merge_managed_hooks_json(
        config_path=path,
        cli_bin="loopx",
        conversation_id=conversation_id,
        uninstall=True,
        execute=execute,
        resolve_local_executable=False,
    )


def test_hooks_multi_session_upsert_legacy_upgrade_and_per_session_uninstall(
    tmp_path, monkeypatch
):
    monkeypatch.delenv("ANTIGRAVITY_CONVERSATION_ID", raising=False)
    path = tmp_path / "hooks.json"
    personal = {"Stop": [{"type": "command", "command": "echo '{}'"}]}
    path.write_text(json.dumps({"personal-hook": personal}), encoding="utf-8")

    # 1. Bind session A, then session B -> both Stop entries coexist in hooks.json and marker.
    assert (
        _install_conversation_hooks(path, agent_id="a1", conversation_id="conv-alpha", execute=True)
        == "written"
    )
    assert (
        _install_conversation_hooks(path, agent_id="a2", conversation_id="conv-beta", execute=True)
        == "written"
    )
    hooks = json.loads(path.read_text(encoding="utf-8"))
    assert hooks["personal-hook"] == personal
    assert hooks["loopx"]["enabled"] is True
    assert len(hooks["loopx"]["Stop"]) == 2
    assert "--conversation-id conv-alpha" in hooks["loopx"]["Stop"][0]["command"]
    assert "--conversation-id conv-beta" in hooks["loopx"]["Stop"][1]["command"]

    # 2. Unbound global refresh (no conversation_id) preserves bound sessions.
    assert (
        _merge_managed_hooks_json(
            config_path=path,
            cli_bin="loopx",
            uninstall=False,
            execute=True,
            resolve_local_executable=False,
        )
        == "unchanged"
    )

    # 3. Simulated legacy loopx.agy_goal_mode entry alongside sibling loopx.hosts.agy entry
    #    and stale marker cleanly upgrades session A while keeping session B verbatim.
    sibling_cmd = hooks["loopx"]["Stop"][1]["command"]
    hooks["loopx"]["Stop"][0]["command"] = (
        "/old/0.15.9/bin/python -E -P -m loopx.agy_goal_mode.host_runtime "
        "stop-hook --cli-bin loopx --goal-id g1 --agent-id a1 --conversation-id conv-alpha"
    )
    path.write_text(json.dumps(hooks), encoding="utf-8")
    assert (
        _install_conversation_hooks(path, agent_id="a1", conversation_id="conv-alpha", execute=False)
        == "would_write"
    )
    assert (
        _install_conversation_hooks(path, agent_id="a1", conversation_id="conv-alpha", execute=True)
        == "written"
    )
    upgraded = json.loads(path.read_text(encoding="utf-8"))
    assert len(upgraded["loopx"]["Stop"]) == 2
    assert "loopx.hosts.agy.host_runtime" in upgraded["loopx"]["Stop"][0]["command"]
    assert "--conversation-id conv-alpha" in upgraded["loopx"]["Stop"][0]["command"]
    assert upgraded["loopx"]["Stop"][1]["command"] == sibling_cmd

    # 4. Per-session uninstall removes only session A, then removing B retires loopx cleanly.
    assert (
        _preview_hook_removal(path, conversation_id="conv-alpha", execute=False)
        == "would_retire"
    )
    assert (
        _preview_hook_removal(path, conversation_id="conv-alpha", execute=True)
        == "retired"
    )
    after_a = json.loads(path.read_text(encoding="utf-8"))
    assert [h["command"] for h in after_a["loopx"]["Stop"]] == [sibling_cmd]
    assert (
        _preview_hook_removal(path, conversation_id="conv-alpha", execute=True)
        == "absent"
    )
    assert (
        _preview_hook_removal(path, conversation_id="conv-beta", execute=True)
        == "retired"
    )
    assert json.loads(path.read_text(encoding="utf-8")) == {"personal-hook": personal}
    assert not (tmp_path / ANTIGRAVITY_HOOKS_MARKER_NAME).exists()

    # 5. Custom user-authored entry under `loopx` fails closed without overwriting.
    custom = {
        "loopx": {"enabled": True, "Stop": [{"type": "command", "command": "echo '{}'"}]}
    }
    path.write_text(json.dumps(custom), encoding="utf-8")
    assert (
        _install_conversation_hooks(path, agent_id="a1", conversation_id="conv-alpha", execute=True)
        == "skipped_user_owned_hooks_entry"
    )
    assert json.loads(path.read_text(encoding="utf-8")) == custom


def test_confirmed_unsent_rollback_fenced_by_unique_wake_reservation_id(tmp_path, monkeypatch):
    args = bound(tmp_path)
    args.registry = str(tmp_path / "registry.json")
    args.runtime_root = str(tmp_path / "runtime")
    route = runtime._WatchdogRoute(
        registry=Path(args.registry),
        runtime_root=Path(args.runtime_root),
        goal_instance_id="ginst_overlap",
    )
    now = [1_800_000_000.0]
    last_mod = now[0] - 5000.0
    endpoint = [("http://127.0.0.1:4242", "tok1", 101)]
    ls_start = [last_mod - 100.0]
    monkeypatch.setattr(runtime.time, "time", lambda: now[0])
    monkeypatch.setattr(runtime, "_watchdog_route", lambda _a: route)
    monkeypatch.setattr(
        runtime,
        "_probe_pending_inbox_attention",
        lambda _a, _r: Namespace(status="empty", digest=None, signal_keys=()),
    )
    monkeypatch.setattr(runtime, "_discover_endpoint", lambda: endpoint[0])
    monkeypatch.setattr(runtime, "_probe_cascade_summary", lambda *_: ("CASCADE_RUN_STATUS_IDLE", last_mod))
    monkeypatch.setattr(runtime, "_process_start_epoch", lambda _pid: ls_start[0])
    monkeypatch.setattr(runtime, "_admitted", lambda _a: True)
    monkeypatch.setattr(runtime, "_probe_wake_blockers", lambda *_a, **_k: (None, None))

    calls = {"n": 0}
    nested_result: dict[str, object] = {}

    def overlapping_send(_url: str, _token: str, _cid: str, _prompt: str) -> None:
        calls["n"] += 1
        if calls["n"] == 1:
            # While the first long_idle_fallback send is failing against the old LS,
            # a newer LS restart wake with identical prompt text succeeds.
            endpoint[0] = ("http://127.0.0.1:4343", "tok2", 202)
            ls_start[0] = last_mod + 500.0
            nested_result.update(runtime.heartbeat_tick(args))
            raise ConnectionRefusedError("old language server exited")

    monkeypatch.setattr(runtime, "_send_wake_message", overlapping_send)

    outer = runtime.heartbeat_tick(args)
    assert outer["action"] == "send_failed" and outer["reason"] == "long_idle_fallback"
    assert nested_result["action"] == "woken" and nested_result["reason"] == "ls_restarted_since_last_turn"

    saved = runtime._read_state(args)
    assert saved["last_wake_reason"] == "ls_restarted_since_last_turn"
    assert saved["last_woken_ls_pid"] == 202
    assert saved["last_woken_ls_start_epoch"] == last_mod + 500.0


def test_cli_daemon_discovery_matches_owning_conversation_and_rejects_unsafe_files(tmp_path):
    cli_home = tmp_path / "agy-cli"
    daemon_dir = cli_home / "daemon"
    daemon_dir.mkdir(parents=True)

    external = tmp_path / "external.json"
    external.write_text(
        json.dumps({"pid": 3003, "httpPort": 53003, "csrfToken": "sym-tok", "subclientType": "cli"}),
        encoding="utf-8",
    )
    (daemon_dir / "cli_symlink.json").symlink_to(external)
    (daemon_dir / "cli_dead.json").write_text(
        json.dumps({"pid": 99999, "httpPort": 59999, "csrfToken": "dead-tok", "subclientType": "cli"}),
        encoding="utf-8",
    )
    (daemon_dir / "cli_non_cli.json").write_text(
        json.dumps({"pid": 3004, "httpPort": 53004, "csrfToken": "hub-tok", "subclientType": "desktop"}),
        encoding="utf-8",
    )
    (daemon_dir / "cli_shell.json").write_text(
        json.dumps({"pid": 4001, "httpPort": 54001, "csrfToken": "shell-tok", "subclientType": "cli"}),
        encoding="utf-8",
    )
    (daemon_dir / "cli_pid_zero.json").write_text(
        json.dumps({"pid": 0, "httpPort": 54000, "csrfToken": "zero-tok", "subclientType": "cli"}),
        encoding="utf-8",
    )
    tui_meta = daemon_dir / "cli_51001.json"
    tui_meta.write_text(
        json.dumps({"pid": 3001, "httpPort": 51001, "csrfToken": "tui-tok", "subclientType": "cli"}),
        encoding="utf-8",
    )
    server_meta = daemon_dir / "cli_51002.json"
    server_meta.write_text(
        json.dumps({"pid": 3002, "httpPort": 51002, "csrfToken": "srv-tok", "subclientType": "cli"}),
        encoding="utf-8",
    )
    # Give the TUI a newer mtime so we prove `server run` is still probed first.
    os.utime(server_meta, (1_700_000_000, 1_700_000_000))
    os.utime(tui_meta, (1_700_000_100, 1_700_000_100))

    ps_stdout = "\n".join([
        "0 /opt/bin/agy server run",
        "3001 agy --conversation=other-conv",
        "3002 /opt/bin/agy --log-file=/tmp/cli-server.log server run",
        "3003 /opt/bin/agy server run",
        "3004 /opt/bin/agy server run",
        "4001 /bin/zsh -c agy server run",
    ])
    probed_ports: list[str] = []

    def fake_rpc(base_url, token, method, payload, *, timeout=15.0):
        assert method == "GetAllCascadeTrajectories"
        probed_ports.append(base_url)
        if base_url.endswith(":51002"):
            assert token == "srv-tok"
            return {"trajectorySummaries": {"target-conv": {"status": "CASCADE_RUN_STATUS_IDLE"}}}
        if base_url.endswith(":51001"):
            assert token == "tui-tok"
            return {"trajectorySummaries": {"other-conv": {"status": "CASCADE_RUN_STATUS_IDLE"}}}
        raise AssertionError(f"unexpected endpoint probe: {base_url}")

    env = {"AGY_CLI_HOME": str(cli_home)}
    found = runtime.discover_antigravity_cli_endpoint(
        "target-conv",
        env=env,
        rpc_post_fn=fake_rpc,
        run_command_fn=lambda cmd, timeout: ps_stdout,
        getuid_fn=lambda: 501,
    )
    assert found == {
        "url": "http://127.0.0.1:51002",
        "csrf_token": "srv-tok",
        "pid": 3002,
        "source": "cli_daemon_discovery",
    }
    assert probed_ports == ["http://127.0.0.1:51002"]

    # Non-owning conversation must never fall back to the TUI or another daemon.
    probed_ports.clear()
    missing = runtime.discover_antigravity_cli_endpoint(
        "missing-conv",
        env=env,
        rpc_post_fn=fake_rpc,
        run_command_fn=lambda cmd, timeout: ps_stdout,
        getuid_fn=lambda: 501,
    )
    assert missing is None
    assert probed_ports == ["http://127.0.0.1:51002", "http://127.0.0.1:51001"]

    # Explicit ANTIGRAVITY_LS_URL pin, incomplete env, or non-loopback LS address fails closed.
    probed_ports.clear()
    assert runtime.discover_antigravity_cli_endpoint(
        "target-conv",
        env={**env, "ANTIGRAVITY_LS_URL": "http://127.0.0.1:1"},
        rpc_post_fn=fake_rpc,
        run_command_fn=lambda cmd, timeout: ps_stdout,
        getuid_fn=lambda: 501,
    ) is None
    assert runtime.discover_antigravity_cli_endpoint(
        "target-conv",
        env={**env, "ANTIGRAVITY_CSRF_TOKEN": "only-token"},
        rpc_post_fn=fake_rpc,
        run_command_fn=lambda cmd, timeout: ps_stdout,
        getuid_fn=lambda: 501,
    ) is None
    assert runtime.discover_antigravity_cli_endpoint(
        "target-conv",
        env={
            **env,
            "ANTIGRAVITY_LS_ADDRESS": "https://example.com:443",
            "ANTIGRAVITY_CSRF_TOKEN": "tok",
        },
        rpc_post_fn=fake_rpc,
        run_command_fn=lambda cmd, timeout: ps_stdout,
        getuid_fn=lambda: 501,
    ) is None
    assert probed_ports == []

    # Stale inherited loopback ANTIGRAVITY_LS_ADDRESS still falls back to live CLI discovery.
    stale_found = runtime.discover_antigravity_cli_endpoint(
        "target-conv",
        env={
            **env,
            "ANTIGRAVITY_LS_ADDRESS": "127.0.0.1:1",
            "ANTIGRAVITY_CSRF_TOKEN": "stale-tok",
        },
        rpc_post_fn=fake_rpc,
        run_command_fn=lambda cmd, timeout: ps_stdout,
        getuid_fn=lambda: 501,
    )
    assert stale_found == found
    assert probed_ports == ["http://127.0.0.1:51002"]


def test_heartbeat_tick_and_native_input_fall_back_to_cli_daemon_discovery(tmp_path, monkeypatch):
    args = bound(tmp_path)
    seen: list[tuple[str, float | None]] = []

    def fake_cli_discover(conversation_id: str, *, deadline: float | None = None):
        seen.append((conversation_id, deadline))
        return {
            "url": "http://127.0.0.1:65174",
            "csrf_token": "cli-tok",
            "pid": 74737,
            "source": "cli_daemon_discovery",
        }

    monkeypatch.setattr(runtime, "_discover_endpoint", lambda: None)
    monkeypatch.setattr(runtime, "discover_antigravity_language_server", lambda **_kw: None)
    monkeypatch.setattr(runtime, "discover_antigravity_cli_endpoint", fake_cli_discover)
    monkeypatch.setattr(
        runtime,
        "_probe_cascade_summary",
        lambda url, tok, cid: ("CASCADE_RUN_STATUS_RUNNING", 1_800_000_000.0)
        if (url, tok, cid) == ("http://127.0.0.1:65174", "cli-tok", "native-chat")
        else None,
    )
    # Without conversation_id, CLI fallback is not invoked (preserves Namespace() callers).
    assert runtime.heartbeat_tick(Namespace())["reason"] == "language_server_unavailable"
    assert seen == []

    tick = runtime.heartbeat_tick(args)
    assert tick == {
        "ok": True,
        "action": "skipped",
        "reason": "not_idle",
        "status": "CASCADE_RUN_STATUS_RUNNING",
    }
    assert seen == [("native-chat", None)]

    seen.clear()
    monkeypatch.delenv("ANTIGRAVITY_LS_ADDRESS", raising=False)
    monkeypatch.delenv("ANTIGRAVITY_LS_URL", raising=False)
    monkeypatch.delenv("ANTIGRAVITY_CSRF_TOKEN", raising=False)
    monkeypatch.setattr(
        runtime,
        "_rpc_post",
        lambda url, tok, method, payload, *, timeout=15.0: {
            "numTotalSteps": 0,
            "status": "CASCADE_RUN_STATUS_IDLE",
            "trajectory": {"cascadeId": "native-chat"},
        },
    )
    assert runtime._native_input(args, "hello", deadline=1234.0) is None
    assert seen == [("native-chat", 1234.0)]
