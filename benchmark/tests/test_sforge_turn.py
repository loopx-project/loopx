"""EdgeBench Turn arm through its shared scheduler, real CLI and isolated SQLite Goal."""
import json
import os
from pathlib import Path
import runpy
import shlex
import subprocess
import sys

import pytest

from benchmark.runtime.scheduler import worker_command


@pytest.mark.parametrize("args", [
    ["--worker", "turn-resume"],
    ["--worker", "turn-resume", "--validation-command-json", '"shell text"'],
    ["--worker", "turn-resume", "--validation-command-json", '[""]'],
    ["--worker", "single", "--validation-command-json", '["validator"]'],
    ["--worker", "turn-resume", "--validation-command-json", '["validator"]', "--turn-envelope"],
    ["--worker", "turn-resume", "--validation-command-json", '["validator"]', "--complete-turn"],
    ["--worker", "turn-resume", "--validation-command-json", '["validator"]', "--context-delivery", "on"],
])
def test_unsupported_arm_rejected_before_trial_reservation(tmp_path, args, capsys):
    pytest.importorskip("sforge")
    pytest.importorskip("harbor")
    from benchmark.edgebench.run import main

    with pytest.raises(SystemExit) as error:
        main(["--log-dir", str(tmp_path), "--task", "fixture", "--tasks-dir", str(tmp_path),
              "--run-id", "fixture", "--model", "fixture", "--effort", "high",
              "--judge-url", "http://example.invalid", *args])
    assert error.value.code == 2
    for retired in {"--complete-turn", "--turn-envelope"}.intersection(args):
        assert retired in capsys.readouterr().err
    assert not (tmp_path / "runs").exists()


@pytest.mark.parametrize("lose_reply", [False, True], ids=["reject-invalid-artifact", "recover-committed"])
def test_turn_arm_settles_only_independently_validated_original_work(tmp_path, monkeypatch, lose_reply):
    pytest.importorskip("sforge")
    pytest.importorskip("harbor")
    from sforge.harness.config import SForgeConfig
    from benchmark.runtime.sforge import BenchmarkCodex, SForgeWorker
    from tests.control_plane.canonical_authority_fixture import initialize_canonical_source_fixture

    # Use the public Turn fixture's artifact and Host. Only the model and
    # container install are substituted. No live judge or credential is used.
    src = Path(__file__).resolve().parents[2]
    fixture = runpy.run_path(str(src / "examples/loopx-turn-codex-cli-e2e-smoke.py"))
    project, runtime, _, registry = fixture["_write_fixture"](tmp_path, turn_count=2)
    goal, agent = fixture["GOAL_ID"], fixture["AGENT_ID"]
    initialize_canonical_source_fixture(runtime, goal,
        state_path=project / ".codex" / "goals" / goal / "ACTIVE_GOAL_STATE.md", provider="sqlite")
    codex = fixture["_write_fake_codex"](tmp_path)
    skills = tmp_path / "skills"
    skills.mkdir()
    workspace_marker = project / fixture["MARKER_NAME"]
    cli = tmp_path / "loopx"
    # Lose the stdout acknowledgement after the real CLI committed.
    drop = tmp_path / "drop-reply"
    cli.write_text("#!/bin/sh\n" + 'case " $* " in *" turn run-once "*)\n'
        + f'if test -f {shlex.quote(str(drop))}; then rm {shlex.quote(str(drop))}; '
        + f'{shlex.quote(sys.executable)} -m loopx.cli "$@" >/dev/null; exit 1; fi;; esac\n'
        + f'exec {shlex.quote(sys.executable)} -m loopx.cli "$@"\n')
    cli.chmod(0o755)
    if lose_reply:
        drop.touch()
    validator = fixture["_validator_command"](fixture["_marker_value"](1 if lose_reply else 2))
    monkeypatch.setenv("CODEX_AUTH_JSON_PATH", str(tmp_path / "unused"))
    async def installed(self, environment):
        pass  # The test supplies the task environment's executable paths below.
    monkeypatch.setattr(BenchmarkCodex, "install", installed)
    worker = SForgeWorker(SForgeConfig(agent_model="fixture", agent_effort="high"),
        profile="turn-resume", cwd=str(project), validation_command=validator)
    assert worker.task_entry == "loopx-planned" and worker.execution.context == "resume"
    assert worker.resume_cmd is None and worker.stop_hook is None
    worker.install_stop_hook(None, None, tmp_path, None)
    settings = worker.runtime._worker_env(cwd=str(project))
    assert settings["LOOPX_EXECUTION_MODE"] == "turn"
    assert json.loads(settings["LOOPX_VALIDATION_COMMAND_JSON"]) == validator
    profile = json.loads((tmp_path / "worker-profile.json").read_text())
    assert profile["replan_after_effective_turns"] == 6 and profile["planning_horizon_goal"] is True
    monkeypatch.setenv("HOME", str(tmp_path / "isolated-home"))
    wake_logs = tmp_path / "logs" / "wakes"
    env = dict(os.environ) | settings | {
        "HOME": str(tmp_path / "isolated-home"), "PATH": os.environ["PATH"], "PYTHONPATH": str(src),
        "LOOPX_CLI": str(cli), "LOOPX_GOAL_ID": goal, "LOOPX_AGENT_ID": agent,
        "LOOPX_REGISTRY": str(registry), "LOOPX_RUNTIME_ROOT": str(runtime),
        "LOOPX_CODEX_HOME": str(tmp_path / "codex-home"), "LOOPX_SHARED_SKILLS": str(skills),
        "LOOPX_WAKE_LOG_DIR": str(wake_logs), "LOOPX_CODEX_SANDBOX": "workspace-write",
        "OPENAI_BASE_URL": "http://127.0.0.1:1/v1", "OPENAI_API_KEY": "fixture",
        "CODEX_BIN": str(codex), "LOOPX_USAGE_PING": "0",
    }
    command = worker_command(env, python=sys.executable, source=str(src),
        state_file=str(tmp_path / "scheduler.json"), host_timeout=90) + ["--once"]
    def tick():
        subprocess.run(command, cwd=project, env=env, capture_output=True, timeout=120)
        return json.loads(sorted(wake_logs.glob("*/receipt.json"))[-1].read_text())

    first = tick()
    assert first["ok"] is False and first["validation_argv_sha256"] == profile["validation_argv_sha256"]
    assert workspace_marker.read_text() == fixture["_marker_value"](1)
    assert fixture["_quota_spend_count"](runtime) == int(lose_reply)
    pending = runtime / "benchmark-pending-turn.json"
    if not lose_reply:
        assert first["turn_execution"]["validation"]["status"] == "failed"
        assert json.loads(pending.read_text())["resume_turn_key"] == first["turn_execution"]["resume_turn_key"]
        return

    original = json.loads(pending.read_text())
    assert "resume_turn_key" not in original
    env["LOOPX_VALIDATION_COMMAND_JSON"] = json.dumps(["different-validator"])
    rejected = tick()
    assert rejected["ok"] is False and "original validation command" in rejected["error"]
    assert json.loads(pending.read_text()) == original
    env["LOOPX_VALIDATION_COMMAND_JSON"] = json.dumps(validator)
    replay = tick()
    assert replay["ok"], replay
    assert replay["turn_execution"]["status"] == "committed" and replay["turn_execution"]["replayed"] is True
    assert replay["turn_instance_id"] == first["turn_id"] != replay["turn_id"]
    assert replay["turn_execution"]["effects"]["host_invoked"] is False
    assert replay["turn_execution"]["effects"]["quota_spent"] is False
    assert not pending.exists()
    assert workspace_marker.read_text() == fixture["_marker_value"](1)
    assert fixture["_quota_spend_count"](runtime) == 1


def test_turn_arm_pauses_and_resumes_frozen_task_postcondition_failed_pending_turn(tmp_path, monkeypatch):
    pytest.importorskip("sforge")
    pytest.importorskip("harbor")
    from sforge.harness.config import SForgeConfig
    from benchmark.runtime.sforge import BenchmarkCodex, SForgeWorker
    from tests.control_plane.canonical_authority_fixture import initialize_canonical_source_fixture

    src = Path(__file__).resolve().parents[2]
    fixture = runpy.run_path(str(src / "examples/loopx-turn-codex-cli-e2e-smoke.py"))
    project, runtime, _, registry = fixture["_write_fixture"](tmp_path, turn_count=2)
    goal, agent = fixture["GOAL_ID"], fixture["AGENT_ID"]
    initialize_canonical_source_fixture(
        runtime, goal, state_path=project / ".codex" / "goals" / goal / "ACTIVE_GOAL_STATE.md",
        provider="sqlite", handoff_mode="hard_lease",
    )
    codex = fixture["_write_fake_codex"](tmp_path)
    skills = tmp_path / "skills"
    skills.mkdir()
    workspace_marker = project / fixture["MARKER_NAME"]
    cli = tmp_path / "loopx"
    cli.write_text(f"#!/bin/sh\nexec {shlex.quote(sys.executable)} -m loopx.cli \"$@\"\n")
    cli.chmod(0o755)
    validator = fixture["_validator_command"](fixture["_marker_value"](2))
    monkeypatch.setenv("CODEX_AUTH_JSON_PATH", str(tmp_path / "unused"))

    async def installed(self, environment):
        pass

    monkeypatch.setattr(BenchmarkCodex, "install", installed)
    worker = SForgeWorker(
        SForgeConfig(agent_model="fixture", agent_effort="high"),
        profile="turn-resume", cwd=str(project), validation_command=validator,
    )
    worker.install_stop_hook(None, None, tmp_path, None)
    settings = worker.runtime._worker_env(cwd=str(project))
    monkeypatch.setenv("HOME", str(tmp_path / "isolated-home"))
    wake_logs = tmp_path / "logs" / "wakes"
    env = dict(os.environ) | settings | {
        "HOME": str(tmp_path / "isolated-home"), "PATH": os.environ["PATH"], "PYTHONPATH": str(src),
        "LOOPX_CLI": str(cli), "LOOPX_GOAL_ID": goal, "LOOPX_AGENT_ID": agent,
        "LOOPX_REGISTRY": str(registry), "LOOPX_RUNTIME_ROOT": str(runtime),
        "LOOPX_CODEX_HOME": str(tmp_path / "codex-home"), "LOOPX_SHARED_SKILLS": str(skills),
        "LOOPX_WAKE_LOG_DIR": str(wake_logs), "LOOPX_CODEX_SANDBOX": "workspace-write",
        "OPENAI_BASE_URL": "http://127.0.0.1:1/v1", "OPENAI_API_KEY": "fixture",
        "CODEX_BIN": str(codex), "LOOPX_USAGE_PING": "0",
    }
    command = worker_command(
        env, python=sys.executable, source=str(src), state_file=str(tmp_path / "scheduler.json"), host_timeout=90,
    ) + ["--once"]

    def tick():
        proc = subprocess.run(command, cwd=project, env=env, capture_output=True, timeout=120)
        return proc.returncode, json.loads(sorted(wake_logs.glob("*/receipt.json"))[-1].read_text())

    pending = runtime / "benchmark-pending-turn.json"
    rc_1, first = tick()
    assert rc_1 == 1
    assert first["ok"] is False
    assert first["turn_execution"]["effects"]["host_invoked"] is True
    assert first["turn_execution"]["validation_stage"] == "task_postcondition"
    assert first["turn_execution"]["validation"]["status"] == "failed"
    assert workspace_marker.read_text() == fixture["_marker_value"](1)
    original_turn_key = first["turn_execution"]["resume_turn_key"]
    assert json.loads(pending.read_text())["resume_turn_key"] == original_turn_key

    rc_2, second = tick()
    assert rc_2 == 0
    assert second["ok"] is False
    assert not second.get("budget_exhausted")
    assert not second.get("timed_out")
    assert second["frozen_postcondition_paused"] is True
    assert second["turn_execution"]["effects"]["host_invoked"] is False
    assert second["turn_execution"]["validation_stage"] == "task_postcondition"
    assert second["turn_execution"]["validation"]["status"] == "failed"
    assert "pending_turn_retired_reason" not in second
    assert json.loads(pending.read_text())["resume_turn_key"] == original_turn_key

    workspace_marker.write_text(fixture["_marker_value"](2), encoding="utf-8")
    rc_3, third = tick()
    assert rc_3 == 0
    assert third["ok"] is True, third
    assert third["turn_execution"]["status"] == "committed"
    assert third["turn_execution"]["resume_turn_key"] == original_turn_key
    assert third["turn_execution"]["journal_ref"] == first["turn_execution"]["journal_ref"]
    assert third["turn_execution"]["effects"]["host_invoked"] is False
    assert not pending.exists()


def test_turn_arm_retires_frozen_writeback_failed_pending_turn(tmp_path, monkeypatch):
    pytest.importorskip("sforge")
    pytest.importorskip("harbor")
    from sforge.harness.config import SForgeConfig
    from benchmark.runtime.sforge import BenchmarkCodex, SForgeWorker
    from benchmark.tests.test_worker_phase_budget import _write_lease_releasing_codex
    from loopx.control_plane.work_items.task_lease import acquire_task_lease
    from tests.control_plane.canonical_authority_fixture import initialize_canonical_source_fixture

    src = Path(__file__).resolve().parents[2]
    fixture = runpy.run_path(str(src / "examples/loopx-turn-codex-cli-e2e-smoke.py"))
    project, runtime, _, registry = fixture["_write_fixture"](tmp_path, turn_count=2)
    reg_payload = json.loads(registry.read_text(encoding="utf-8"))
    reg_payload["goals"][0]["coordination"]["handoff_mode"] = "hard_lease"
    registry.write_text(json.dumps(reg_payload, indent=2, sort_keys=True), encoding="utf-8")
    goal, agent, todo_id = fixture["GOAL_ID"], fixture["AGENT_ID"], fixture["TODO_ID"]
    initialize_canonical_source_fixture(
        runtime, goal, state_path=project / ".codex" / "goals" / goal / "ACTIVE_GOAL_STATE.md",
        provider="sqlite", handoff_mode="hard_lease",
    )
    acquired = acquire_task_lease(
        registry_path=registry, runtime_root=runtime, goal_id=goal, todo_id=todo_id,
        owner=agent, idempotency_key="lease-frozen-wb", write_scopes=["docs/**"], ttl_seconds=120,
    )
    assert acquired["ok"] is True
    codex = _write_lease_releasing_codex(
        tmp_path, marker_name=fixture["MARKER_NAME"], marker_prefix=fixture["MARKER_PREFIX"],
        registry=registry, runtime=runtime, goal=goal, todo_id=todo_id, agent=agent,
    )
    skills = tmp_path / "skills"
    skills.mkdir()
    workspace_marker = project / fixture["MARKER_NAME"]
    cli = tmp_path / "loopx"
    cli.write_text(f"#!/bin/sh\nexec {shlex.quote(sys.executable)} -m loopx.cli \"$@\"\n")
    cli.chmod(0o755)
    validator = [
        sys.executable, "-c",
        (
            "import json,pathlib,sys; json.load(sys.stdin); "
            f"p=pathlib.Path({fixture['MARKER_NAME']!r}); "
            f"raise SystemExit(0 if p.is_file() and p.read_text(encoding='utf-8').startswith({fixture['MARKER_PREFIX']!r}) else 9)"
        ),
    ]
    monkeypatch.setenv("CODEX_AUTH_JSON_PATH", str(tmp_path / "unused"))

    async def installed(self, environment):
        pass

    monkeypatch.setattr(BenchmarkCodex, "install", installed)
    worker = SForgeWorker(
        SForgeConfig(agent_model="fixture", agent_effort="high"),
        profile="turn-resume", cwd=str(project), validation_command=validator,
    )
    worker.install_stop_hook(None, None, tmp_path, None)
    settings = worker.runtime._worker_env(cwd=str(project))
    monkeypatch.setenv("HOME", str(tmp_path / "isolated-home"))
    wake_logs = tmp_path / "logs" / "wakes"
    env = dict(os.environ) | settings | {
        "HOME": str(tmp_path / "isolated-home"), "PATH": os.environ["PATH"], "PYTHONPATH": str(src),
        "LOOPX_CLI": str(cli), "LOOPX_GOAL_ID": goal, "LOOPX_AGENT_ID": agent,
        "LOOPX_REGISTRY": str(registry), "LOOPX_RUNTIME_ROOT": str(runtime),
        "LOOPX_CODEX_HOME": str(tmp_path / "codex-home"), "LOOPX_SHARED_SKILLS": str(skills),
        "LOOPX_WAKE_LOG_DIR": str(wake_logs), "LOOPX_CODEX_SANDBOX": "workspace-write",
        "OPENAI_BASE_URL": "http://127.0.0.1:1/v1", "OPENAI_API_KEY": "fixture",
        "CODEX_BIN": str(codex), "LOOPX_USAGE_PING": "0",
    }
    command = worker_command(
        env, python=sys.executable, source=str(src), state_file=str(tmp_path / "scheduler.json"), host_timeout=90,
    ) + ["--once"]

    def tick():
        subprocess.run(command, cwd=project, env=env, capture_output=True, timeout=120)
        return json.loads(sorted(wake_logs.glob("*/receipt.json"))[-1].read_text())

    pending = runtime / "benchmark-pending-turn.json"
    first = tick()
    assert first["ok"] is False
    assert first["turn_execution"]["error_code"] == "refresh_task_lease_unavailable"
    assert first["turn_execution"]["journal_observation"]["recorded_effects"]["host_invoked"] is True
    assert workspace_marker.read_text() == fixture["_marker_value"](1)
    assert json.loads(pending.read_text())["resume_turn_key"] == first["turn_execution"]["resume_turn_key"]

    second = tick()
    assert second["ok"] is False
    assert second["turn_execution"]["error_code"] == "refresh_task_lease_unavailable"
    assert second["turn_execution"]["journal_observation"]["recovery_decision"]["resume_from"] == "durable_writeback"
    assert second["turn_execution"]["journal_observation"]["recovery_decision"]["reinvoke_host"] is False
    assert second.get("pending_turn_retired_reason") == "frozen_writeback_failed"
    assert not pending.exists()

    third = tick()
    assert third["ok"] is True, third
    assert third["turn_execution"]["status"] == "committed"
    assert third["turn_execution"]["effects"]["host_invoked"] is True
    assert third["turn_id"] != first["turn_id"]
    assert workspace_marker.read_text() == fixture["_marker_value"](2)
    assert not pending.exists()
