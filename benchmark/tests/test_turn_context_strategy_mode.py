"""Tests for shared benchmark turn-resume context_strategy_mode wiring."""

from __future__ import annotations

from pathlib import Path
import pytest

from benchmark.runtime.codex import Execution, LOOPX_BENCHMARK_CONTEXT_STRATEGY_MODE_ENV
from benchmark.runtime.worker import pending_turn, turn_command


def _base_env(tmp_path: Path) -> dict[str, str]:
    return {
        "LOOPX_CLI": "/usr/local/bin/loopx",
        "LOOPX_REGISTRY": str(tmp_path / "registry.json"),
        "LOOPX_RUNTIME_ROOT": str(tmp_path / "runtime"),
        "LOOPX_PROJECT": str(tmp_path / "project"),
        "LOOPX_GOAL_ID": "bench-goal",
        "LOOPX_AGENT_ID": "bench-agent",
        "REASONING_EFFORT": "high",
        "CODEX_BIN": "/usr/local/bin/codex",
        "MODEL_NAME": "gpt-5.4",
    }


def test_execution_context_strategy_mode_defaults_off_and_guards_mode(tmp_path: Path) -> None:
    # Frozen treatments remain byte-identical with context_strategy_mode == "off".
    hb = Execution(mode="heartbeat")
    assert hb.context_strategy_mode == "off"

    plain = Execution(mode="plain")
    assert plain.context_strategy_mode == "off"

    turn_default = Execution(mode="turn", validation_command=("pytest", "-q"))
    assert turn_default.context_strategy_mode == "off"
    cmd_default = turn_command(_base_env(tmp_path), turn_default, "turn-1")
    idx_default = cmd_default.index("--context-strategy-mode")
    assert cmd_default[idx_default + 1] == "off"

    # Opt-in auto requires mode="turn".
    with pytest.raises(ValueError, match="context_strategy_mode=auto requires mode=turn"):
        Execution(mode="heartbeat", context_strategy_mode="auto")

    with pytest.raises(ValueError, match="context_strategy_mode supports only"):
        Execution(mode="turn", validation_command=("true",), context_strategy_mode="invalid")


def test_turn_worker_passes_context_strategy_mode_and_guards_pending_turn(tmp_path: Path) -> None:
    env = {**_base_env(tmp_path), LOOPX_BENCHMARK_CONTEXT_STRATEGY_MODE_ENV: "auto"}
    exec_auto = Execution(
        mode="turn",
        validation_command=("pytest", "-q"),
        context_strategy_mode=env[LOOPX_BENCHMARK_CONTEXT_STRATEGY_MODE_ENV],
    )
    cmd = turn_command(env, exec_auto, "turn-auto-1")
    idx = cmd.index("--context-strategy-mode")
    assert cmd[idx + 1] == "auto"

    pending_path = tmp_path / "pending-turn.json"
    recorded = pending_turn(pending_path, "turn-auto-1", exec_auto)
    assert recorded["context_strategy_mode"] == "auto"

    # Re-reading with same mode succeeds; switching mode mid-pending Turn fails closed.
    assert pending_turn(pending_path, "turn-auto-1", exec_auto)["turn_instance_id"] == "turn-auto-1"
    exec_off = Execution(mode="turn", validation_command=("pytest", "-q"), context_strategy_mode="off")
    with pytest.raises(ValueError, match="Pending Turn requires its original context_strategy_mode"):
        pending_turn(pending_path, "turn-auto-1", exec_off)


@pytest.mark.parametrize("provider", ["file", "sqlite"])
@pytest.mark.parametrize("trial_mode_choice", ["default_off", "explicit_off", "container_inherited_auto_overridden_by_off"])
def test_benchmark_worker_off_overrides_goal_policy_and_container_auto_in_real_core(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    provider: str,
    trial_mode_choice: str,
) -> None:
    """Benchmark `off` (default or explicit) must suppress Core strategy prompt/schema even if Goal policy or base container env is `auto`."""
    import json
    import os
    import shlex
    import sys
    from benchmark.runtime.worker import run_once
    from tests.test_loopx_turn_driver import _write_live_fixture

    case_root = tmp_path / f"{provider}-{trial_mode_choice}"
    project, runtime, registry = _write_live_fixture(case_root, provider=provider)
    reg_doc = json.loads(registry.read_text(encoding="utf-8"))
    for goal in reg_doc.get("goals", []):
        if goal.get("id") == "loopx-turn-fixture":
            goal.setdefault("policy", {})["context_strategy"] = {"mode": "auto"}
    registry.write_text(json.dumps(reg_doc, indent=2) + "\n", encoding="utf-8")

    src_root = Path(__file__).resolve().parents[2]
    cli_bin = case_root / "loopx-cli"
    cli_bin.write_text(
        "#!/bin/sh\n"
        f"PYTHONPATH={shlex.quote(str(src_root))} exec {shlex.quote(sys.executable)} -m loopx.cli \"$@\"\n",
        encoding="utf-8",
    )
    cli_bin.chmod(0o755)

    captured_path = case_root / "captured_codex_request.json"
    fake_codex = case_root / "fake-codex"
    fake_codex.write_text(
        f"""#!{sys.executable}
import json, os, re, sys, threading
from pathlib import Path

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

thread_id = "sess-bench-off-1"
prompt = ""
schema = {{}}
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
        thread_id = params.get("threadId") or "sess-bench-off-1"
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
        schema = params.get("outputSchema") or {{}}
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

m = re.search(r'"turn_key"\\s*:\\s*"([^"]+)"', prompt)
turn_key = m.group(1) if m else ""

Path({str(captured_path)!r}).write_text(json.dumps({{
    "has_strategy_prompt": "Autonomous context-strategy selection" in prompt,
    "has_proposal_schema_field": "context_strategy_proposal_json" in schema.get("properties", {{}}),
    "has_strategy_contract": "context_strategy_contract" in prompt,
}}), encoding="utf-8")

result = {{
    "schema_version": "loopx_turn_result_v0",
    "turn_key": turn_key,
    "result_kind": "validated_completion",
    "completed_phases": ["host_execute", "typed_result"],
    "classification": "done",
    "recommended_action": "continue",
    "next_action": "advance",
    "delivery_batch_scale": "single_surface",
    "delivery_outcome": "outcome_progress",
    "vision_unchanged_reason": "aligned",
    "path_delta_mode": "unchanged",
    "agent_vision_json": "",
    "progress_observation_json": "",
    "replan_successor_json": "",
    "summary": "completed",
    "work_evidence": ["ok"],
    "validation_evidence": ["ok"],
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
    fake_codex.chmod(0o755)

    skills_dir = case_root / "skills"
    skills_dir.mkdir(parents=True)
    wake_logs = case_root / "wakes"
    wake_logs.mkdir(parents=True)
    codex_home = case_root / "codex-home"
    monkeypatch.setenv("HOME", str(case_root / "isolated-home"))

    base_container_env = {
        **os.environ,
        "HOME": str(case_root / "isolated-home"),
        "PYTHONPATH": str(src_root),
        LOOPX_BENCHMARK_CONTEXT_STRATEGY_MODE_ENV: "auto",
    }
    guest_launch_override = {
        "LOOPX_EXECUTION_MODE": "turn",
        "LOOPX_ITERATION_CONTEXT": "resume",
        "LOOPX_CODEX_SANDBOX": "workspace-write",
        "LOOPX_VALIDATION_COMMAND_JSON": json.dumps([sys.executable, "-c", "raise SystemExit(0)"]),
        "LOOPX_CLI": str(cli_bin),
        "LOOPX_REGISTRY": str(registry),
        "LOOPX_RUNTIME_ROOT": str(runtime),
        "LOOPX_PROJECT": str(project),
        "LOOPX_GOAL_ID": "loopx-turn-fixture",
        "LOOPX_AGENT_ID": "codex-fixture",
        "LOOPX_CODEX_HOME": str(codex_home),
        "LOOPX_SHARED_SKILLS": str(skills_dir),
        "LOOPX_WAKE_LOG_DIR": str(wake_logs),
        "REASONING_EFFORT": "high",
        "CODEX_BIN": str(fake_codex),
        "MODEL_NAME": "gpt-5.4",
        "OPENAI_BASE_URL": "http://127.0.0.1:1/v1",
        "OPENAI_API_KEY": "fixture",
        "LOOPX_USAGE_PING": "0",
    }
    if trial_mode_choice == "default_off":
        worker_env = {**base_container_env, **guest_launch_override}
        worker_env.pop(LOOPX_BENCHMARK_CONTEXT_STRATEGY_MODE_ENV, None)
    elif trial_mode_choice == "explicit_off":
        worker_env = {
            **base_container_env,
            **guest_launch_override,
            LOOPX_BENCHMARK_CONTEXT_STRATEGY_MODE_ENV: "off",
        }
    else:
        trial_exec = Execution(mode="turn", validation_command=("true",))
        worker_env = {
            **base_container_env,
            **guest_launch_override,
            LOOPX_BENCHMARK_CONTEXT_STRATEGY_MODE_ENV: trial_exec.context_strategy_mode,
        }

    receipt = run_once(worker_env)
    assert receipt["ok"] is True, receipt
    assert "context_strategy_mode" not in receipt
    turn_exec = receipt.get("turn_execution") or {}
    assert "context_strategy" not in turn_exec
    assert not (runtime / "goals" / "loopx-turn-fixture" / "context-strategy").exists()
    captured = json.loads(captured_path.read_text(encoding="utf-8"))
    assert captured["has_strategy_prompt"] is False
    assert captured["has_proposal_schema_field"] is False
    assert captured["has_strategy_contract"] is False


@pytest.mark.parametrize("provider", ["file", "sqlite"])
@pytest.mark.parametrize("explicit_off", [False, True])
def test_harbor_worker_env_overrides_container_inherited_auto_in_real_core(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    provider: str,
    explicit_off: bool,
) -> None:
    """Real `BenchmarkCodex._worker_env` (default or explicit `off`) must override container-baked `auto` across `run_once` + Core."""
    import importlib
    import json
    import os
    import shlex
    import sys
    from typing import Any
    from benchmark.runtime.worker import run_once
    from tests.test_loopx_turn_driver import _write_live_fixture

    pytest.importorskip("harbor")
    BenchmarkCodex: Any = importlib.import_module("benchmark.runtime.harbor").BenchmarkCodex

    case_root = tmp_path / f"harbor-{provider}-{explicit_off}"
    project, runtime, registry = _write_live_fixture(case_root, provider=provider)
    src_root = Path(__file__).resolve().parents[2]
    cli_bin = case_root / "loopx-cli"
    cli_bin.write_text(
        "#!/bin/sh\n"
        f"PYTHONPATH={shlex.quote(str(src_root))} exec {shlex.quote(sys.executable)} -m loopx.cli \"$@\"\n",
        encoding="utf-8",
    )
    cli_bin.chmod(0o755)

    captured_path = case_root / "captured_codex_request.json"
    fake_codex = case_root / "fake-codex"
    fake_codex.write_text(
        f"""#!{sys.executable}
import json, sys
from pathlib import Path

args = sys.argv[1:]
prompt = sys.stdin.read()
schema_path = Path(args[args.index("--output-schema") + 1])
out_path = Path(args[args.index("--output-last-message") + 1])
schema = json.loads(schema_path.read_text(encoding="utf-8"))

turn_key = ""
for line in prompt.splitlines():
    if line.startswith('{{"'):
        turn_key = json.loads(line).get("turn_key") or ""
        break

Path({str(captured_path)!r}).write_text(json.dumps({{
    "has_strategy_prompt": "Autonomous context-strategy selection" in prompt,
    "has_proposal_schema_field": "context_strategy_proposal_json" in schema.get("properties", {{}}),
    "has_strategy_contract": "context_strategy_contract" in prompt,
}}), encoding="utf-8")

out_path.write_text(json.dumps({{
    "schema_version": "loopx_turn_result_v0",
    "turn_key": turn_key,
    "result_kind": "validated_completion",
    "completed_phases": ["host_execute", "typed_result"],
    "classification": "done",
    "recommended_action": "continue",
    "next_action": "advance",
    "delivery_batch_scale": "single_surface",
    "delivery_outcome": "outcome_progress",
    "vision_unchanged_reason": "aligned",
    "path_delta_mode": "unchanged",
    "agent_vision_json": "",
    "progress_observation_json": "",
    "replan_successor_json": "",
    "summary": "completed",
    "work_evidence": ["ok"],
    "validation_evidence": ["ok"],
}}), encoding="utf-8")
print(json.dumps({{"type": "thread.started", "thread_id": "sess-harbor-off-1"}}), flush=True)
""",
        encoding="utf-8",
    )
    fake_codex.chmod(0o755)

    skills_dir = case_root / "skills"
    skills_dir.mkdir(parents=True)
    wake_logs = case_root / "wakes"
    wake_logs.mkdir(parents=True)
    codex_home = case_root / "codex-home"
    monkeypatch.setenv("HOME", str(case_root / "isolated-home"))

    extra = {"context_strategy_mode": "off"} if explicit_off else {}
    agent = BenchmarkCodex(
        logs_dir=case_root / "harbor-logs",
        model_name="openai/gpt-5.4",
        execution_mode="turn",
        validation_command=(sys.executable, "-c", "raise SystemExit(0)"),
        **extra,
    )
    harbor_override = agent._worker_env(cwd=str(project))
    assert harbor_override[LOOPX_BENCHMARK_CONTEXT_STRATEGY_MODE_ENV] == "off"
    assert agent.execution.context_strategy_receipt() == {}

    # Simulate Docker exec overlaying BenchmarkCodex._worker_env onto a container image with pre-configured auto.
    container_inherited_env = {
        **os.environ,
        LOOPX_BENCHMARK_CONTEXT_STRATEGY_MODE_ENV: "auto",
    }
    local_fixture_paths = {
        "HOME": str(case_root / "isolated-home"),
        "PATH": os.environ.get("PATH", ""),
        "PYTHONPATH": str(src_root),
        "LOOPX_CLI": str(cli_bin),
        "LOOPX_REGISTRY": str(registry),
        "LOOPX_RUNTIME_ROOT": str(runtime),
        "LOOPX_PROJECT": str(project),
        "LOOPX_GOAL_ID": "loopx-turn-fixture",
        "LOOPX_AGENT_ID": "codex-fixture",
        "LOOPX_CODEX_HOME": str(codex_home),
        "LOOPX_SHARED_SKILLS": str(skills_dir),
        "LOOPX_WAKE_LOG_DIR": str(wake_logs),
        "LOOPX_CODEX_SANDBOX": "workspace-write",
        "CODEX_BIN": str(fake_codex),
        "OPENAI_BASE_URL": "http://127.0.0.1:1/v1",
        "OPENAI_API_KEY": "fixture",
        "LOOPX_USAGE_PING": "0",
    }
    effective_guest_env = container_inherited_env | harbor_override | local_fixture_paths
    receipt = run_once(effective_guest_env)
    assert receipt["ok"] is True, receipt
    assert "context_strategy_mode" not in receipt
    assert "context_strategy" not in (receipt.get("turn_execution") or {})
    assert not (runtime / "goals" / "loopx-turn-fixture" / "context-strategy").exists()
    captured = json.loads(captured_path.read_text(encoding="utf-8"))
    assert captured["has_strategy_prompt"] is False
    assert captured["has_proposal_schema_field"] is False
    assert captured["has_strategy_contract"] is False


def test_context_strategy_receipt_and_process_environment_isolation(tmp_path: Path) -> None:
    from benchmark.runtime.codex import process_environment

    off_exec = Execution(mode="turn", validation_command=("pytest", "-q"))
    assert off_exec.context_strategy_receipt() == {}

    auto_exec = Execution(mode="turn", validation_command=("pytest", "-q"), context_strategy_mode="auto")
    assert auto_exec.context_strategy_receipt() == {"context_strategy_mode": "auto"}

    home = tmp_path / "home"
    ambient = {"PATH": "/usr/bin:/bin", LOOPX_BENCHMARK_CONTEXT_STRATEGY_MODE_ENV: "auto"}
    cleared = process_environment(home, base=ambient, context_strategy_mode=None)
    assert LOOPX_BENCHMARK_CONTEXT_STRATEGY_MODE_ENV not in cleared

    explicit_auto = process_environment(home, base={"PATH": "/usr/bin:/bin"}, context_strategy_mode="auto")
    assert explicit_auto[LOOPX_BENCHMARK_CONTEXT_STRATEGY_MODE_ENV] == "auto"


def test_harbor_sforge_and_edgebench_cli_wire_context_strategy_mode(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import importlib
    import json
    from typing import Any
    from types import SimpleNamespace

    pytest.importorskip("sforge")
    pytest.importorskip("harbor")
    SForgeConfig: Any = importlib.import_module("sforge.harness.config").SForgeConfig
    edgebench_run: Any = importlib.import_module("benchmark.edgebench.run")
    BenchmarkCodex: Any = importlib.import_module("benchmark.runtime.harbor").BenchmarkCodex
    sforge_mod: Any = importlib.import_module("benchmark.runtime.sforge")
    SForgeWorker: Any = sforge_mod.SForgeWorker
    profile_execution: Any = sforge_mod.profile_execution

    # 1. Harbor BenchmarkCodex stages auto, clears ambient on off, and rejects non-turn auto.
    harbor_auto = BenchmarkCodex(
        logs_dir=tmp_path / "h-auto",
        model_name="openai/fixture",
        execution_mode="turn",
        validation_command=("python", "validator.py"),
        context_strategy_mode="auto",
    )
    assert harbor_auto._worker_env(cwd="/task")[LOOPX_BENCHMARK_CONTEXT_STRATEGY_MODE_ENV] == "auto"

    monkeypatch.setattr(
        BenchmarkCodex,
        "_profile_env",
        lambda self: {
            "HOME": "/tmp/h",
            "CODEX_HOME": "/tmp/ch",
            "PATH": "/usr/bin:/bin",
            LOOPX_BENCHMARK_CONTEXT_STRATEGY_MODE_ENV: "auto",
        },
    )
    harbor_default_off = BenchmarkCodex(
        logs_dir=tmp_path / "h-off-default",
        model_name="openai/fixture",
        execution_mode="turn",
        validation_command=("python", "validator.py"),
    )
    harbor_explicit_off = BenchmarkCodex(
        logs_dir=tmp_path / "h-off-explicit",
        model_name="openai/fixture",
        execution_mode="turn",
        validation_command=("python", "validator.py"),
        context_strategy_mode="off",
    )
    container_inherited_env = {LOOPX_BENCHMARK_CONTEXT_STRATEGY_MODE_ENV: "auto"}
    assert (container_inherited_env | harbor_default_off._worker_env(cwd="/task"))[
        LOOPX_BENCHMARK_CONTEXT_STRATEGY_MODE_ENV
    ] == "off"
    assert (container_inherited_env | harbor_explicit_off._worker_env(cwd="/task"))[
        LOOPX_BENCHMARK_CONTEXT_STRATEGY_MODE_ENV
    ] == "off"
    assert harbor_default_off.execution.context_strategy_receipt() == {}
    assert harbor_explicit_off.execution.context_strategy_receipt() == {}
    monkeypatch.undo()

    with pytest.raises(ValueError, match="context_strategy_mode=auto requires mode=turn"):
        BenchmarkCodex(
            logs_dir=tmp_path / "h-bad",
            model_name="openai/fixture",
            execution_mode="heartbeat",
            context_strategy_mode="auto",
        )

    # 2. SForge profile_execution and SForgeWorker wire auto and keep default-off receipt byte-identical.
    sforge_off = profile_execution("turn-resume", validation_command=("python", "validator.py"))
    assert sforge_off.context_strategy_mode == "off"
    assert sforge_off.context_strategy_receipt() == {}

    sforge_auto = profile_execution(
        "turn-resume",
        validation_command=("python", "validator.py"),
        context_strategy_mode="auto",
    )
    assert sforge_auto.context_strategy_mode == "auto"
    assert sforge_auto.context_strategy_receipt() == {"context_strategy_mode": "auto"}

    for non_turn_profile in ("official", "single", "native-goal", "heartbeat-resume", "heartbeat-explore"):
        with pytest.raises(ValueError, match="context_strategy_mode=auto requires mode=turn"):
            profile_execution(non_turn_profile, context_strategy_mode="auto")

    monkeypatch.setenv("CODEX_AUTH_JSON_PATH", str(tmp_path / "unused-auth"))

    async def fake_install(self: object, environment: object) -> None:
        del self, environment

    monkeypatch.setattr(BenchmarkCodex, "install", fake_install)
    auto_dir = tmp_path / "sforge-auto"
    auto_dir.mkdir()
    worker_auto = SForgeWorker(
        SForgeConfig(agent_model="fixture", agent_effort="high"),
        profile="turn-resume",
        cwd=str(auto_dir),
        validation_command=("python", "validator.py"),
        context_strategy_mode="auto",
    )
    worker_auto.install_stop_hook(None, None, auto_dir, None)
    assert worker_auto.runtime._worker_env(cwd=str(auto_dir))[LOOPX_BENCHMARK_CONTEXT_STRATEGY_MODE_ENV] == "auto"
    auto_profile = json.loads((auto_dir / "worker-profile.json").read_text(encoding="utf-8"))
    assert auto_profile["context_strategy_mode"] == "auto"

    off_dir = tmp_path / "sforge-off"
    off_dir.mkdir()
    worker_off = SForgeWorker(
        SForgeConfig(agent_model="fixture", agent_effort="high"),
        profile="turn-resume",
        cwd=str(off_dir),
        validation_command=("python", "validator.py"),
    )
    worker_off.install_stop_hook(None, None, off_dir, None)
    assert (
        {LOOPX_BENCHMARK_CONTEXT_STRATEGY_MODE_ENV: "auto"}
        | worker_off.runtime._worker_env(cwd=str(off_dir))
    )[LOOPX_BENCHMARK_CONTEXT_STRATEGY_MODE_ENV] == "off"
    off_profile = json.loads((off_dir / "worker-profile.json").read_text(encoding="utf-8"))
    assert "context_strategy_mode" not in off_profile

    # 3. EdgeBench CLI rejects invalid / non-turn usage and forwards auto vs off cleanly.
    cli_reject_dir = tmp_path / "cli-reject"
    cli_reject_dir.mkdir()
    for bad_extra in (
        ["--worker", "official", "--context-strategy-mode", "auto"],
        ["--worker", "heartbeat-explore", "--context-strategy-mode", "auto"],
        ["--worker", "turn-resume", "--validation-command-json", '["validator"]', "--context-strategy-mode", "bogus"],
    ):
        with pytest.raises(SystemExit) as err:
            edgebench_run.main([
                "--log-dir", str(cli_reject_dir),
                "--task", "fixture",
                "--tasks-dir", str(cli_reject_dir),
                "--run-id", "fixture",
                "--model", "fixture",
                "--effort", "high",
                "--judge-url", "http://127.0.0.1:9999",
                *bad_extra,
            ])
        assert err.value.code == 2
    assert not (cli_reject_dir / "runs").exists()

    tasks_dir = tmp_path / "tasks"
    tasks_dir.mkdir()
    (tasks_dir / "benchmark.json").write_text(json.dumps({"name": "fixture"}), encoding="utf-8")
    (tasks_dir / "fixture.json").write_text(json.dumps({"task_id": "fixture"}), encoding="utf-8")
    monkeypatch.setenv("LOOPX_SRC_DIR", str(tmp_path))
    monkeypatch.setenv("LOOPX_EXPECTED_COMMIT", "0" * 40)
    monkeypatch.setattr(edgebench_run, "load_config", lambda: SForgeConfig())
    monkeypatch.setattr(edgebench_run, "load_benchmark", lambda _d: SimpleNamespace())
    monkeypatch.setattr(
        edgebench_run,
        "make_task_spec",
        lambda _p, _bm: SimpleNamespace(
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

    captured_kwargs: list[dict[str, object]] = []

    class StubWorker:
        name = "stub-worker"
        resume_cmd = None

        def __init__(self, _config: object, **kwargs: object) -> None:
            captured_kwargs.append(dict(kwargs))
            self.task_entry = "loopx-planned"
            self.replan_after_turns = 6
            self.replan_after_todos = None
            self.planning_horizon_goal = True
            self.stride_strategy = "evidence_conditioned_v1"

    class StubBackend:
        execution_receipt = {"execution_started": True, "exit_code": 0, "timed_out": False}
        native_goal_receipt: dict[str, object] = {}

        def __init__(self, **_kwargs: object) -> None:
            pass

        def observe_local_images(self, **_kwargs: object) -> dict[str, object]:
            return {}

        def registration_options(self, _fn: object) -> dict[str, object]:
            return {}

    monkeypatch.setattr(edgebench_run, "SForgeWorker", StubWorker)
    monkeypatch.setattr(edgebench_run, "RecordingDockerBackend", StubBackend)
    def fake_run_agent(**kw: Any) -> Any:
        started = cli_logs / "runs" / kw["run_id"] / kw["task_spec"].task_id / "started_at"
        started.parent.mkdir(parents=True, exist_ok=True)
        started.write_text("0\n", encoding="utf-8")
        return SimpleNamespace(runtime_seconds=1.0, timed_out=False, best_score=1.0, total_rounds=1)

    monkeypatch.setattr(edgebench_run, "run_agent", fake_run_agent)
    monkeypatch.setattr(edgebench_run, "_write_native_final_result", lambda *a, **kw: None)

    cli_logs = tmp_path / "cli-logs"
    rc_auto = edgebench_run.main([
        "--log-dir", str(cli_logs),
        "--task", "fixture",
        "--tasks-dir", str(tasks_dir),
        "--run-id", "run-strategy-auto",
        "--worker", "turn-resume",
        "--validation-command-json", '["validator"]',
        "--context-strategy-mode", "auto",
        "--model", "fixture",
        "--effort", "high",
        "--judge-url", "http://127.0.0.1:9999",
    ])
    assert rc_auto == 0
    assert len(captured_kwargs) == 1
    assert captured_kwargs[0]["context_strategy_mode"] == "auto"
    receipt_auto = json.loads((cli_logs / "runs/run-strategy-auto/fixture/runtime-receipt.json").read_text(encoding="utf-8"))
    assert receipt_auto["context_strategy_mode"] == "auto"

    rc_off = edgebench_run.main([
        "--log-dir", str(cli_logs),
        "--task", "fixture",
        "--tasks-dir", str(tasks_dir),
        "--run-id", "run-strategy-off",
        "--worker", "turn-resume",
        "--validation-command-json", '["validator"]',
        "--context-strategy-mode", "off",
        "--model", "fixture",
        "--effort", "high",
        "--judge-url", "http://127.0.0.1:9999",
    ])
    assert rc_off == 0
    assert len(captured_kwargs) == 2
    assert captured_kwargs[1]["context_strategy_mode"] == "off"
    receipt_off = json.loads((cli_logs / "runs/run-strategy-off/fixture/runtime-receipt.json").read_text(encoding="utf-8"))
    assert "context_strategy_mode" not in receipt_off
