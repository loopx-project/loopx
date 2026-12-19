"""Tests for opt-in --semantic-unit-fold-json wiring on the turn-resume benchmark path."""
from __future__ import annotations

import asyncio
import hashlib
import json
import os
import runpy
import shlex
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

from benchmark.runtime.codex import (
    Execution,
    LOOPX_BENCHMARK_SEMANTIC_UNIT_FOLD_ENV,
    normalize_semantic_unit_fold_json,
    process_environment,
)
from benchmark.runtime.worker import run_once, turn_command


VALID_FOLD_JSON = json.dumps({"enabled": True, "min_net_savings_tokens": 64})


def _base_turn_env(tmp_path: Path) -> dict[str, str]:
    skills = tmp_path / "skills"
    skills.mkdir(exist_ok=True)
    task_doc = tmp_path / "task.md"
    task_doc.write_text("task\n", encoding="utf-8")
    wake_logs = tmp_path / "wakes"
    wake_logs.mkdir(exist_ok=True)
    return {
        "PATH": "/usr/bin:/bin",
        "LOOPX_CLI": "loopx",
        "LOOPX_REGISTRY": str(tmp_path / "registry.json"),
        "LOOPX_RUNTIME_ROOT": str(tmp_path / "runtime"),
        "LOOPX_GOAL_ID": "goal-fixture",
        "LOOPX_AGENT_ID": "agent-fixture",
        "LOOPX_PROJECT": str(tmp_path),
        "LOOPX_TASK_DOC": str(task_doc),
        "LOOPX_WAKE_LOG_DIR": str(wake_logs),
        "LOOPX_CODEX_HOME": str(tmp_path / "codex-home"),
        "LOOPX_SHARED_SKILLS": str(skills),
        "LOOPX_EXECUTION_MODE": "turn",
        "LOOPX_ITERATION_CONTEXT": "resume",
        "LOOPX_CONTEXT_DELIVERY": "off",
        "LOOPX_VALIDATION_COMMAND_JSON": json.dumps(["python", "validator.py"]),
        "CODEX_BIN": "codex",
        "MODEL_NAME": "fixture-model",
        "REASONING_EFFORT": "high",
        "OPENAI_BASE_URL": "http://127.0.0.1:1/v1",
        "OPENAI_API_KEY": "fixture-key",
    }


def test_execution_semantic_unit_fold_validation_and_mode_guard():
    execution = Execution(
        mode="turn",
        validation_command=("python", "validator.py"),
        semantic_unit_fold_json=VALID_FOLD_JSON,
    )
    assert execution.semantic_unit_fold_json == VALID_FOLD_JSON
    assert execution.semantic_unit_fold_receipt() == {
        "semantic_unit_fold_sha256": hashlib.sha256(VALID_FOLD_JSON.encode("utf-8")).hexdigest(),
    }

    baseline = Execution(mode="turn", validation_command=("python", "validator.py"))
    assert baseline.semantic_unit_fold_json is None
    assert baseline.semantic_unit_fold_receipt() == {}


@pytest.mark.parametrize("mode", ["plain", "native-goal", "heartbeat", "loopx-goal"])
def test_execution_rejects_semantic_unit_fold_outside_turn_mode(mode: str):
    with pytest.raises(ValueError, match="mode=turn"):
        Execution(mode=mode, semantic_unit_fold_json=VALID_FOLD_JSON)


@pytest.mark.parametrize(
    "bad_value",
    [
        "",
        "   ",
        "{not-json",
        "[]",
        '"just a string"',
        "123",
        json.dumps({"enabled": "yes"}),
        {"enabled": True},
    ],
)
def test_execution_rejects_invalid_semantic_unit_fold_json(bad_value):
    with pytest.raises(ValueError):
        Execution(
            mode="turn",
            validation_command=("python", "validator.py"),
            semantic_unit_fold_json=bad_value,
        )
    with pytest.raises(ValueError):
        normalize_semantic_unit_fold_json(bad_value)


def test_process_environment_sets_and_clears_semantic_unit_fold_env(tmp_path: Path):
    home = tmp_path / "home"
    set_env = process_environment(
        home,
        base={"PATH": "/usr/bin:/bin"},
        semantic_unit_fold_json=VALID_FOLD_JSON,
    )
    assert set_env[LOOPX_BENCHMARK_SEMANTIC_UNIT_FOLD_ENV] == VALID_FOLD_JSON

    cleared_env = process_environment(
        home,
        base={"PATH": "/usr/bin:/bin", LOOPX_BENCHMARK_SEMANTIC_UNIT_FOLD_ENV: VALID_FOLD_JSON},
        semantic_unit_fold_json=None,
    )
    assert LOOPX_BENCHMARK_SEMANTIC_UNIT_FOLD_ENV not in cleared_env


def test_turn_command_passes_semantic_unit_fold_json_from_execution_or_env(tmp_path: Path):
    env = _base_turn_env(tmp_path)
    execution = Execution(
        mode="turn",
        validation_command=("python", "validator.py"),
        semantic_unit_fold_json=VALID_FOLD_JSON,
    )
    cmd = turn_command(env, execution, "wake-fold")
    idx = cmd.index("--semantic-unit-fold-json")
    assert cmd[idx + 1] == VALID_FOLD_JSON

    # Falls back to environment variable when Execution omits it.
    plain_turn = Execution(mode="turn", validation_command=("python", "validator.py"))
    assert "--semantic-unit-fold-json" not in turn_command(env, plain_turn, "wake-no-fold")
    cmd_from_env = turn_command(
        env | {LOOPX_BENCHMARK_SEMANTIC_UNIT_FOLD_ENV: VALID_FOLD_JSON},
        plain_turn,
        "wake-env-fold",
    )
    env_idx = cmd_from_env.index("--semantic-unit-fold-json")
    assert cmd_from_env[env_idx + 1] == VALID_FOLD_JSON

    # Reject ambient fold env on non-turn executions instead of silently ignoring.
    with pytest.raises(ValueError, match="mode=turn"):
        turn_command(
            env | {LOOPX_BENCHMARK_SEMANTIC_UNIT_FOLD_ENV: VALID_FOLD_JSON},
            Execution(mode="heartbeat"),
            "wake-bad-mode",
        )


def test_run_once_forwards_semantic_unit_fold_json_to_turn_cli(tmp_path: Path):
    cli = tmp_path / "loopx"
    seen_argv = tmp_path / "seen-argv.json"
    cli.write_text(
        f"#!{sys.executable}\n"
        "import json, pathlib, sys\n"
        f"pathlib.Path({str(seen_argv)!r}).write_text(json.dumps(sys.argv[1:]))\n"
        'print(json.dumps({"ok": True, "status": "committed"}))\n',
        encoding="utf-8",
    )
    cli.chmod(0o755)
    env = _base_turn_env(tmp_path) | {
        "LOOPX_CLI": str(cli),
        LOOPX_BENCHMARK_SEMANTIC_UNIT_FOLD_ENV: VALID_FOLD_JSON,
    }
    receipt = run_once(env)
    assert receipt["ok"] is True
    assert receipt["semantic_unit_fold_sha256"] == hashlib.sha256(VALID_FOLD_JSON.encode("utf-8")).hexdigest()
    argv = json.loads(seen_argv.read_text(encoding="utf-8"))
    idx = argv.index("--semantic-unit-fold-json")
    assert argv[idx + 1] == VALID_FOLD_JSON


def test_harbor_benchmark_codex_stages_and_clears_semantic_unit_fold_env(tmp_path: Path):
    pytest.importorskip("harbor")
    from benchmark.runtime.harbor import BenchmarkCodex

    agent = BenchmarkCodex(
        logs_dir=tmp_path,
        model_name="openai/fixture",
        execution_mode="turn",
        validation_command=("python", "validator.py"),
        semantic_unit_fold_json=VALID_FOLD_JSON,
    )
    assert agent._worker_env(cwd="/task")[LOOPX_BENCHMARK_SEMANTIC_UNIT_FOLD_ENV] == VALID_FOLD_JSON

    omitted = BenchmarkCodex(
        logs_dir=tmp_path,
        model_name="openai/fixture",
        execution_mode="turn",
        validation_command=("python", "validator.py"),
    )
    assert LOOPX_BENCHMARK_SEMANTIC_UNIT_FOLD_ENV not in omitted._worker_env(cwd="/task")

    with pytest.raises(ValueError, match="mode=turn"):
        BenchmarkCodex(
            logs_dir=tmp_path,
            model_name="openai/fixture",
            execution_mode="heartbeat",
            semantic_unit_fold_json=VALID_FOLD_JSON,
        )


def test_sforge_profile_and_worker_wire_semantic_unit_fold(tmp_path: Path, monkeypatch):
    pytest.importorskip("sforge")
    pytest.importorskip("harbor")
    from sforge.harness.config import SForgeConfig
    from benchmark.runtime.sforge import BenchmarkCodex, SForgeWorker, profile_execution

    execution = profile_execution(
        "turn-resume",
        validation_command=("python", "validator.py"),
        semantic_unit_fold_json=VALID_FOLD_JSON,
    )
    assert execution.semantic_unit_fold_json == VALID_FOLD_JSON

    for profile in ("official", "single", "native-goal", "heartbeat-resume", "heartbeat-explore"):
        with pytest.raises(ValueError, match="mode=turn"):
            profile_execution(profile, semantic_unit_fold_json=VALID_FOLD_JSON)

    monkeypatch.setenv("CODEX_AUTH_JSON_PATH", str(tmp_path / "unused"))

    async def fake_install(self, environment):
        pass

    monkeypatch.setattr(BenchmarkCodex, "install", fake_install)
    worker = SForgeWorker(
        SForgeConfig(agent_model="fixture", agent_effort="high"),
        profile="turn-resume",
        cwd=str(tmp_path),
        validation_command=("python", "validator.py"),
        semantic_unit_fold_json=VALID_FOLD_JSON,
    )
    worker.install_stop_hook(None, None, tmp_path, None)
    env = worker.runtime._worker_env(cwd=str(tmp_path))
    assert env[LOOPX_BENCHMARK_SEMANTIC_UNIT_FOLD_ENV] == VALID_FOLD_JSON
    profile_data = json.loads((tmp_path / "worker-profile.json").read_text(encoding="utf-8"))
    assert profile_data["semantic_unit_fold_sha256"] == hashlib.sha256(VALID_FOLD_JSON.encode("utf-8")).hexdigest()


@pytest.mark.parametrize(
    "extra_args",
    [
        ["--worker", "official", "--semantic-unit-fold-json", VALID_FOLD_JSON],
        ["--worker", "single", "--semantic-unit-fold-json", VALID_FOLD_JSON],
        ["--worker", "heartbeat-resume", "--semantic-unit-fold-json", VALID_FOLD_JSON],
        ["--worker", "turn-resume", "--validation-command-json", '["validator"]', "--semantic-unit-fold-json", "{bad"],
        ["--worker", "turn-resume", "--validation-command-json", '["validator"]', "--semantic-unit-fold-json", "[]"],
    ],
)
def test_edgebench_cli_rejects_invalid_or_non_turn_semantic_unit_fold(tmp_path: Path, extra_args: list[str]):
    pytest.importorskip("sforge")
    pytest.importorskip("harbor")
    from benchmark.edgebench.run import main

    with pytest.raises(SystemExit) as error:
        main([
            "--log-dir", str(tmp_path),
            "--task", "fixture",
            "--tasks-dir", str(tmp_path),
            "--run-id", "fixture",
            "--model", "fixture",
            "--effort", "high",
            "--judge-url", "http://example.invalid",
            *extra_args,
        ])
    assert error.value.code == 2
    assert not (tmp_path / "runs").exists()


def test_edgebench_cli_passes_semantic_unit_fold_to_sforge_worker(tmp_path: Path, monkeypatch):
    pytest.importorskip("sforge")
    pytest.importorskip("harbor")
    from sforge.harness.config import SForgeConfig
    import benchmark.edgebench.run as edgebench_run

    tasks_dir = tmp_path / "tasks"
    tasks_dir.mkdir()
    (tasks_dir / "benchmark.json").write_text(json.dumps({"name": "fixture"}), encoding="utf-8")
    (tasks_dir / "fixture.json").write_text(json.dumps({"task_id": "fixture"}), encoding="utf-8")

    monkeypatch.setenv("CODEX_AUTH_JSON_PATH", str(tmp_path / "unused"))
    monkeypatch.setenv("LOOPX_SRC_DIR", str(tmp_path))
    monkeypatch.setenv("LOOPX_EXPECTED_COMMIT", "0" * 40)
    monkeypatch.setattr(edgebench_run, "load_config", lambda: SForgeConfig())
    monkeypatch.setattr(edgebench_run, "load_benchmark", lambda d: SimpleNamespace())
    monkeypatch.setattr(
        edgebench_run,
        "make_task_spec",
        lambda path, bm: SimpleNamespace(
            task_id="fixture",
            cwd="/task",
            game_mode=False,
            internet=False,
            submit_paths=[],
            work_image_key="work",
            judge_image_key="judge",
            judge=SimpleNamespace(selection="best", score_direction="maximize"),
            work=SimpleNamespace(agent_query="Solve fixture."),
        ),
    )
    monkeypatch.setattr(edgebench_run, "source_pins", lambda *a, **kw: ("0" * 40, "0" * 40))
    monkeypatch.setattr(edgebench_run, "active_source_receipt", lambda: {"source": "fixture"})

    captured: dict[str, object] = {}

    class StubWorker:
        name = "stub-worker"
        resume_cmd = None

        def __init__(self, config, **kwargs):
            captured["kwargs"] = kwargs
            self.task_entry = "loopx-planned"
            self.replan_after_turns = 6
            self.replan_after_todos = None
            self.planning_horizon_goal = True
            self.stride_strategy = "adaptive"

    class StubBackend:
        execution_receipt = {"execution_started": True, "exit_code": 0, "timed_out": False}
        native_goal_receipt = {}

        def __init__(self, **kwargs):
            pass

        def observe_local_images(self, **kwargs):
            return {}

        def registration_options(self, fn):
            return {}

    monkeypatch.setattr(edgebench_run, "SForgeWorker", StubWorker)
    monkeypatch.setattr(edgebench_run, "RecordingDockerBackend", StubBackend)

    def fake_run_agent(**kwargs):
        started = tmp_path / "runs" / kwargs["run_id"] / kwargs["task_spec"].task_id / "started_at"
        started.parent.mkdir(parents=True, exist_ok=True)
        started.write_text("0\n", encoding="utf-8")
        return SimpleNamespace(runtime_seconds=1.0, timed_out=False, best_score=1.0, total_rounds=1)

    monkeypatch.setattr(edgebench_run, "run_agent", fake_run_agent)
    monkeypatch.setattr(edgebench_run, "_write_native_final_result", lambda *a, **kw: None)

    rc = edgebench_run.main([
        "--log-dir", str(tmp_path),
        "--task", "fixture",
        "--tasks-dir", str(tasks_dir),
        "--run-id", "run-fold",
        "--worker", "turn-resume",
        "--validation-command-json", '["validator"]',
        "--semantic-unit-fold-json", VALID_FOLD_JSON,
        "--model", "fixture",
        "--effort", "high",
        "--judge-url", "http://127.0.0.1:9999",
    ])
    assert rc == 0
    assert captured["kwargs"]["semantic_unit_fold_json"] == VALID_FOLD_JSON  # type: ignore[index]
    receipt = json.loads((tmp_path / "runs/run-fold/fixture/runtime-receipt.json").read_text(encoding="utf-8"))
    assert receipt["semantic_unit_fold_sha256"] == hashlib.sha256(VALID_FOLD_JSON.encode("utf-8")).hexdigest()


def test_run_once_turn_reports_diagnostic_error_on_non_json_cli_failure(tmp_path: Path):
    cli = tmp_path / "loopx"
    cli.write_text(
        f"#!{sys.executable}\n"
        "import sys\n"
        'sys.stderr.write("error: unrecognized arguments: --semantic-unit-fold-json\\n")\n'
        "sys.exit(2)\n",
        encoding="utf-8",
    )
    cli.chmod(0o755)
    env = _base_turn_env(tmp_path) | {
        "LOOPX_CLI": str(cli),
        LOOPX_BENCHMARK_SEMANTIC_UNIT_FOLD_ENV: VALID_FOLD_JSON,
    }
    with pytest.raises(RuntimeError, match="returncode=2") as exc_info:
        run_once(env)
    assert "unrecognized arguments: --semantic-unit-fold-json" in str(exc_info.value)
    receipt = json.loads(next((tmp_path / "wakes").glob("*/receipt.json")).read_text(encoding="utf-8"))
    assert receipt["ok"] is False
    assert receipt["return_code"] == 2
    assert receipt["error_kind"] == "RuntimeError"
    assert "unrecognized arguments: --semantic-unit-fold-json" in receipt["error"]


@pytest.mark.parametrize("defer_codex_home", [False, True])
def test_harbor_install_chowns_runtime_and_control_dirs_for_non_root(
    tmp_path: Path, monkeypatch, defer_codex_home: bool
):
    pytest.importorskip("harbor")
    from benchmark.runtime.harbor import BenchmarkCodex, CodexOffline, _PROFILE
    from benchmark.runtime.layout import _CODEX_HOME, _CONTROL, _LOOPX_RUNTIME, _SRC

    wake_root = tmp_path / "wakes"
    wake_root.mkdir()
    monkeypatch.setattr("benchmark.runtime.harbor._WAKE_LOG_DIR", str(wake_root))
    agent = BenchmarkCodex(
        logs_dir=tmp_path,
        model_name="openai/fixture",
        execution_mode="turn",
        validation_command=("python", "validator.py"),
        defer_codex_home=defer_codex_home,
    )
    commands: list[str] = []

    async def no_op(*args, **kwargs):
        return None

    async def stage(*args, **kwargs):
        agent._runner_commit = "fixture"
        return "fixture"

    async def execute(*args, **kwargs):
        commands.append(kwargs.get("command", ""))
        return SimpleNamespace(stdout='{"ok": true}', stderr="", return_code=0)

    async def task_exec(**kwargs):
        return SimpleNamespace(stdout="/usr/bin:/bin", return_code=0)

    for key in ("LOOPX_SRC_DIR", "LOOPX_PORTABLE_PYTHON", "LOOPX_NODE_DIR"):
        monkeypatch.setenv(key, str(tmp_path))
    monkeypatch.setattr(CodexOffline, "install", no_op)
    monkeypatch.setattr(agent, "_stage_source", stage)
    monkeypatch.setattr(agent, "exec_as_root", execute)
    monkeypatch.setattr(agent, "exec_as_agent", execute)
    monkeypatch.setattr(agent, "_get_env", lambda _k: None)

    asyncio.run(agent.install(SimpleNamespace(default_user="agent", upload_dir=no_op, exec=task_exec)))

    chown_cmds = [cmd for cmd in commands if "chown -R agent " in cmd]
    assert len(chown_cmds) == 1
    chown_cmd = chown_cmds[0]
    for required_dir in (_SRC, _LOOPX_RUNTIME, _CONTROL, _PROFILE):
        assert required_dir in chown_cmd
    if defer_codex_home:
        assert _CODEX_HOME not in chown_cmd
    else:
        assert _CODEX_HOME in chown_cmd


@pytest.mark.parametrize(
    "fold_mode",
    ["omitted", "disabled", "enabled", "long_horizon"],
)
def test_real_core_cli_turn_resume_semantic_unit_fold_omitted_disabled_enabled(
    tmp_path: Path, monkeypatch, fold_mode: str
):
    from tests.control_plane.canonical_authority_fixture import initialize_canonical_source_fixture

    src = Path(__file__).resolve().parents[2]
    fixture = runpy.run_path(str(src / "examples/loopx-turn-codex-cli-e2e-smoke.py"))
    project, runtime, _, registry = fixture["_write_fixture"](tmp_path, turn_count=2)
    goal, agent = fixture["GOAL_ID"], fixture["AGENT_ID"]
    initialize_canonical_source_fixture(
        runtime,
        goal,
        state_path=project / ".codex" / "goals" / goal / "ACTIVE_GOAL_STATE.md",
        provider="sqlite",
    )

    marker_name = fixture["MARKER_NAME"]
    marker_value = fixture["_marker_value"](1)
    codex = tmp_path / "fake-codex"
    codex.write_text(
        f"""#!{sys.executable}
import json, os, pathlib, re, sys, threading
args = sys.argv[1:]
if "--version" in args:
    print("codex-cli 0.169.1", flush=True)
    raise SystemExit(0)
if "app-server" in args and "--help" in args:
    print("Usage: codex app-server [OPTIONS]", flush=True)
    raise SystemExit(0)

def _send(payload):
    sys.stdout.write(json.dumps(payload, ensure_ascii=False) + "\\n")
    sys.stdout.flush()

def _sandbox_readback(cwd_val):
    for entry in args:
        if 'sandbox_mode="read-only"' in entry:
            return {{"type": "readOnly"}}
        if 'sandbox_mode="workspace-write"' in entry:
            return {{"type": "workspaceWrite", "writableRoots": [cwd_val]}}
        if "permissions.loopx_" in entry:
            return {{"type": "readOnly"}}
    return {{"type": "dangerFullAccess"}}

thread_id = "session-fixture-0001"
prompt = ""
turn_started = False
for raw_line in sys.stdin:
    line = raw_line.strip()
    if not line:
        continue
    msg = json.loads(line)
    method = msg.get("method")
    req_id = msg.get("id")
    params = msg.get("params") or {{}}
    if method == "initialize":
        _send({{"id": req_id, "result": {{"userAgent": "codex-cli/0.169.1"}}}})
    elif method == "initialized":
        continue
    elif method in ("thread/start", "thread/resume"):
        cwd_val = params.get("cwd") or os.getcwd()
        cfg = params.get("config") or {{}}
        effort = cfg.get("model_reasoning_effort")
        thread_id = params.get("threadId") or "session-fixture-0001"
        reply = {{
            "thread": {{"id": thread_id, "cwd": cwd_val, "turns": []}},
            "model": params.get("model") or "fixture-model",
            "approvalPolicy": "never",
            "sandbox": _sandbox_readback(cwd_val),
        }}
        if effort:
            reply["reasoningEffort"] = effort
        _send({{"id": req_id, "result": reply}})
    elif method == "thread/settings/update":
        effort = params.get("reasoningEffort") or params.get("effort")
        _send({{"id": req_id, "result": {{}}}})
        _send({{"method": "thread/settings/updated", "params": {{"threadId": thread_id, "threadSettings": {{"reasoningEffort": effort}}}}}})
    elif method == "thread/name/set":
        _send({{"id": req_id, "result": {{}}}})
    elif method == "turn/start":
        prompt = "".join(part.get("text", "") for part in (params.get("input") or []) if isinstance(part, dict))
        _send({{"id": req_id, "result": {{"turn": {{"id": "turn-1", "status": "inProgress", "items": [], "error": None}}}}}})
        _send({{"method": "turn/started", "params": {{"threadId": thread_id, "turn": {{"id": "turn-1", "status": "inProgress", "items": [], "error": None}}}}}})
        turn_started = True
        break
    elif req_id is not None:
        _send({{"id": req_id, "result": {{}}}})

if not turn_started:
    raise SystemExit(0)

interrupted = threading.Event()
def _control_reader():
    try:
        for raw in sys.stdin:
            text = raw.strip()
            if not text:
                continue
            try:
                ctrl = json.loads(text)
            except Exception:
                continue
            if ctrl.get("method") == "turn/interrupt":
                if ctrl.get("id") is not None:
                    _send({{"id": ctrl["id"], "result": {{}}}})
                interrupted.set()
                return
    finally:
        interrupted.set()

threading.Thread(target=_control_reader, daemon=True).start()

turn_key = re.search(r'"turn_key":"([^"]+)"', prompt).group(1)
marker = pathlib.Path({marker_name!r})
marker.write_text({marker_value!r}, encoding="utf-8")
result = {{
    "schema_version": "loopx_turn_result_v0",
    "turn_key": turn_key,
    "result_kind": "validated_completion",
    "completed_phases": ["host_execute", "typed_result"],
    "classification": "real_cli_e2e_step_1_completed",
    "recommended_action": "Closeout completed fixture todo.",
    "next_action": "Done.",
    "delivery_batch_scale": "single_surface",
    "delivery_outcome": "outcome_progress",
    "vision_unchanged_reason": "The fixture objective remains unchanged.",
    "summary": "The isolated public marker reached step 1.",
    "work_evidence": ["artifact:turn-e2e-marker"],
    "validation_evidence": ["check:marker-file-readback"],
}}
_send({{
    "method": "item/completed",
    "params": {{
        "threadId": thread_id,
        "turnId": "turn-1",
        "item": {{"id": "msg-1", "type": "agentMessage", "phase": "final_answer", "text": json.dumps(result, ensure_ascii=False)}},
    }},
}})
_send({{
    "method": "turn/completed",
    "params": {{
        "threadId": thread_id,
        "turn": {{"id": "turn-1", "status": "completed", "items": [], "error": None}},
    }},
}})
interrupted.wait(5)
""",
        encoding="utf-8",
    )
    codex.chmod(0o755)

    cli = tmp_path / "loopx"
    cli.write_text(
        f"#!/bin/sh\nexec {shlex.quote(sys.executable)} -m loopx.cli \"$@\"\n",
        encoding="utf-8",
    )
    cli.chmod(0o755)

    skills = tmp_path / "skills"
    skills.mkdir()
    task_doc = tmp_path / "task.md"
    task_doc.write_text("Advance marker.\n", encoding="utf-8")
    wake_logs = tmp_path / "logs" / "wakes"
    wake_logs.mkdir(parents=True)
    isolated_home = tmp_path / "isolated-home"
    isolated_home.mkdir()
    monkeypatch.setenv("HOME", str(isolated_home))

    validator = fixture["_validator_command"](marker_value)
    env = dict(os.environ) | {
        "HOME": str(isolated_home),
        "PYTHONPATH": str(src),
        "LOOPX_CLI": str(cli),
        "LOOPX_GOAL_ID": goal,
        "LOOPX_AGENT_ID": agent,
        "LOOPX_REGISTRY": str(registry),
        "LOOPX_RUNTIME_ROOT": str(runtime),
        "LOOPX_PROJECT": str(project),
        "LOOPX_TASK_DOC": str(task_doc),
        "LOOPX_CODEX_HOME": str(tmp_path / "codex-home"),
        "LOOPX_SHARED_SKILLS": str(skills),
        "LOOPX_WAKE_LOG_DIR": str(wake_logs),
        "LOOPX_EXECUTION_MODE": "turn",
        "LOOPX_ITERATION_CONTEXT": "resume",
        "LOOPX_CONTEXT_DELIVERY": "off",
        "LOOPX_CODEX_SANDBOX": "workspace-write",
        "LOOPX_VALIDATION_COMMAND_JSON": json.dumps(validator),
        "OPENAI_BASE_URL": "http://127.0.0.1:1/v1",
        "OPENAI_API_KEY": "fixture",
        "CODEX_BIN": str(codex),
        "MODEL_NAME": "fixture",
        "REASONING_EFFORT": "high",
        "LOOPX_USAGE_PING": "0",
    }
    if fold_mode == "disabled":
        env[LOOPX_BENCHMARK_SEMANTIC_UNIT_FOLD_ENV] = json.dumps({"enabled": False})
    elif fold_mode in {"enabled", "long_horizon"}:
        bloat_suffix = "verbose exploratory grep output for todo_turnreale2e01 " * 260
        env[LOOPX_BENCHMARK_SEMANTIC_UNIT_FOLD_ENV] = json.dumps({
            "enabled": True,
            "context_epoch": "epoch-real-cli-fold-1",
            "parent_prefix": {"goal_policy": "preserve parent KV prefix Q verbatim"},
            "exploratory_context": [
                {"todo_id": fixture["TODO_ID"], "step": 1, "output": bloat_suffix}
            ],
            "baseline_text": bloat_suffix,
            **({"workload_class": "long_horizon"} if fold_mode == "long_horizon" else {"min_net_savings_tokens": 64}),
        })

    monkeypatch.chdir(project)
    receipt = run_once(env)
    assert receipt["ok"] is True, receipt
    turn_exec = receipt["turn_execution"]
    assert turn_exec["ok"] is True
    assert turn_exec["status"] == "committed"
    assert (project / marker_name).read_text(encoding="utf-8").strip() == marker_value
    assert fixture["_quota_spend_count"](runtime) == 1

    fold_store_dir = runtime / "goals" / goal / "semantic_unit_fold"
    if fold_mode in {"omitted", "disabled"}:
        assert "semantic_unit_fold" not in turn_exec
        assert not fold_store_dir.exists()
    else:
        fold_outcome = turn_exec["semantic_unit_fold"]
        if fold_mode == "long_horizon":
            assert fold_outcome["operator"] == "KeepRaw"
            assert fold_outcome["fallback_reason"] == "negative_net_savings"
            assert fold_outcome["preserves_raw_state"] and fold_outcome["preserves_prefix_kv"]
            assert fold_outcome["receipt_mu"] is None and fold_outcome["reclaim_range"] is None
            assert fold_outcome["min_net_savings_tokens"] == 4096
            assert 0 < fold_outcome["amortized_net_savings_tokens"] < 4096
            return
        assert fold_outcome["operator"] == "FoldToReceipt"
        assert fold_outcome["status"] == "committed"
        assert fold_store_dir.is_dir()
        assert any(fold_store_dir.glob("*.json"))
        assert (runtime / "goals" / goal / "turn_prefetch_state.sqlite").is_file()


def _write_retry_fixture_cli(tmp_path: Path, calls_log: Path) -> Path:
    cli = tmp_path / "loopx"
    cli.write_text(
        f"#!{sys.executable}\n"
        "import json, pathlib, sys\n"
        f"log = pathlib.Path({str(calls_log)!r})\n"
        "first = not log.exists()\n"
        'with log.open("a", encoding="utf-8") as handle:\n'
        '    handle.write(json.dumps(sys.argv[1:]) + "\\n")\n'
        'print(json.dumps({"ok": not first, "resume_turn_key": "sha256:" + "a" * 64}))\n'
        "sys.exit(1 if first else 0)\n",
        encoding="utf-8",
    )
    cli.chmod(0o755)
    return cli


def test_pending_turn_retry_refuses_omitted_to_enabled_fold_before_core(tmp_path: Path):
    calls_log = tmp_path / "calls.jsonl"
    cli = _write_retry_fixture_cli(tmp_path, calls_log)
    env = _base_turn_env(tmp_path) | {"LOOPX_CLI": str(cli)}

    first = run_once(env)
    assert first["ok"] is False
    pending_path = tmp_path / "runtime" / "benchmark-pending-turn.json"
    pending_before = json.loads(pending_path.read_text(encoding="utf-8"))
    assert pending_before["semantic_unit_fold_sha256"] is None
    assert pending_before["resume_turn_key"] == "sha256:" + "a" * 64
    assert len(calls_log.read_text(encoding="utf-8").splitlines()) == 1

    with pytest.raises(ValueError, match="original semantic_unit_fold configuration"):
        run_once(env | {LOOPX_BENCHMARK_SEMANTIC_UNIT_FOLD_ENV: json.dumps({"enabled": True})})
    assert len(calls_log.read_text(encoding="utf-8").splitlines()) == 1
    assert json.loads(pending_path.read_text(encoding="utf-8")) == pending_before


def test_pending_turn_retry_refuses_threshold_change_and_allows_matching_config(tmp_path: Path):
    calls_log = tmp_path / "calls.jsonl"
    cli = _write_retry_fixture_cli(tmp_path, calls_log)
    options = {"enabled": True, "workload_class": "long_horizon", "min_net_savings_tokens": 4096}
    original = json.dumps(options)
    original_sha = hashlib.sha256(original.encode("utf-8")).hexdigest()
    env = _base_turn_env(tmp_path) | {
        "LOOPX_CLI": str(cli),
        LOOPX_BENCHMARK_SEMANTIC_UNIT_FOLD_ENV: original,
    }

    first = run_once(env)
    assert first["ok"] is False
    pending_path = tmp_path / "runtime" / "benchmark-pending-turn.json"
    pending_before = json.loads(pending_path.read_text(encoding="utf-8"))
    assert pending_before["semantic_unit_fold_sha256"] == original_sha
    assert pending_before["semantic_unit_fold_json"] == original
    assert pending_before["resume_turn_key"] == "sha256:" + "a" * 64
    assert len(calls_log.read_text(encoding="utf-8").splitlines()) == 1

    for change in ({"min_net_savings_tokens": 8192}, {"workload_class": "routine_smoke"}, {"debug_allow_early_fold": True}):
        with pytest.raises(ValueError, match="original semantic_unit_fold configuration"):
            run_once(env | {LOOPX_BENCHMARK_SEMANTIC_UNIT_FOLD_ENV: json.dumps(options | change)})
    assert len(calls_log.read_text(encoding="utf-8").splitlines()) == 1
    assert json.loads(pending_path.read_text(encoding="utf-8")) == pending_before

    retry = run_once(env)
    assert retry["ok"] is True
    assert retry["turn_instance_id"] == pending_before["turn_instance_id"]
    assert retry["semantic_unit_fold_sha256"] == original_sha
    assert not pending_path.exists()
    calls = [json.loads(line) for line in calls_log.read_text(encoding="utf-8").splitlines()]
    assert len(calls) == 2
    assert calls[1][calls[1].index("--resume-turn-key") + 1] == pending_before["resume_turn_key"]
    assert calls[1][calls[1].index("--semantic-unit-fold-json") + 1] == original


def test_historical_pending_turn_missing_fold_sha256_defaults_to_omitted(tmp_path: Path):
    calls_log = tmp_path / "calls.jsonl"
    cli = _write_retry_fixture_cli(tmp_path, calls_log)
    # Force first CLI invocation via retry directly from a historical pending record.
    cli.write_text(
        f"#!{sys.executable}\n"
        "import json, pathlib, sys\n"
        f"log = pathlib.Path({str(calls_log)!r})\n"
        'with log.open("a", encoding="utf-8") as handle:\n'
        '    handle.write(json.dumps(sys.argv[1:]) + "\\n")\n'
        'print(json.dumps({"ok": True, "resume_turn_key": "sha256:" + "b" * 64}))\n',
        encoding="utf-8",
    )
    cli.chmod(0o755)
    env = _base_turn_env(tmp_path) | {"LOOPX_CLI": str(cli)}
    execution = Execution(mode="turn", validation_command=("python", "validator.py"))
    pending_path = tmp_path / "runtime" / "benchmark-pending-turn.json"
    pending_path.parent.mkdir(parents=True, exist_ok=True)
    historical = {
        "turn_instance_id": "wake-historical-1",
        "resume_turn_key": "sha256:" + "b" * 64,
        **execution.validation_receipt(),
    }
    pending_path.write_text(json.dumps(historical), encoding="utf-8")

    with pytest.raises(ValueError, match="original semantic_unit_fold configuration"):
        run_once(env | {LOOPX_BENCHMARK_SEMANTIC_UNIT_FOLD_ENV: json.dumps({"enabled": True})})
    assert not calls_log.exists()
    assert json.loads(pending_path.read_text(encoding="utf-8")) == historical

    retry = run_once(env)
    assert retry["ok"] is True
    assert retry["turn_instance_id"] == "wake-historical-1"
    assert not pending_path.exists()
    calls = [json.loads(line) for line in calls_log.read_text(encoding="utf-8").splitlines()]
    assert len(calls) == 1
    assert calls[0][calls[0].index("--resume-turn-key") + 1] == "sha256:" + "b" * 64
    assert "--semantic-unit-fold-json" not in calls[0]
