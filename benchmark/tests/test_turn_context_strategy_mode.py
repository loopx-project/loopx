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
@pytest.mark.parametrize("explicit_env_off", [False, True])
def test_benchmark_worker_off_overrides_goal_policy_auto_in_real_core(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    provider: str,
    explicit_env_off: bool,
) -> None:
    """Benchmark `off` (explicit or default) must suppress Core strategy prompt/schema even if Goal policy is `auto`."""
    import json
    import os
    import shlex
    import sys
    from benchmark.runtime.worker import run_once
    from tests.test_loopx_turn_driver import _write_live_fixture

    case_root = tmp_path / f"{provider}-{explicit_env_off}"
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
print(json.dumps({{"type": "thread.started", "thread_id": "sess-bench-off-1"}}), flush=True)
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

    worker_env = {
        **os.environ,
        "HOME": str(case_root / "isolated-home"),
        "PYTHONPATH": str(src_root),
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
    if explicit_env_off:
        worker_env[LOOPX_BENCHMARK_CONTEXT_STRATEGY_MODE_ENV] = "off"
    else:
        worker_env.pop(LOOPX_BENCHMARK_CONTEXT_STRATEGY_MODE_ENV, None)

    receipt = run_once(worker_env)
    assert receipt["ok"] is True, receipt
    assert "context_strategy_mode" not in receipt
    captured = json.loads(captured_path.read_text(encoding="utf-8"))
    assert captured["has_strategy_prompt"] is False
    assert captured["has_proposal_schema_field"] is False
