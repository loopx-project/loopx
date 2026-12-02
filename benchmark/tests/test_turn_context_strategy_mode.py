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
    assert "--context-strategy-mode" not in cmd_default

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
