"""A shell scheduler observes admission; the admitted native wake owns context."""
from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import subprocess
import sys

import pytest

from scripts import external_scheduler_worker as worker
from tests.control_plane.canonical_authority_fixture import (
    managed_module_sqlite_runtime,
    run_json_cli_inprocess,
)
from tests.control_plane.test_quota_settlement_cli import (
    AGENT_ID, GOAL_ID, TODO_ID, _heartbeat_receipt_count, _spend_run_count, _write_fixture,
)


@pytest.fixture(scope="module", autouse=True)
def _module_sqlite_runtime(tmp_path_factory):
    with managed_module_sqlite_runtime(
        tmp_path_factory,
        "scheduler-context-observation-runtime",
        inprocess_settlement_cli=True,
    ):
        yield


@pytest.mark.parametrize("provider", ["file", "sqlite"])
@pytest.mark.parametrize("native_context", ["on", "off"])
@pytest.mark.skipif(os.name != "posix", reason="Exercises the POSIX shell scheduler and private native files")
def test_scheduler_observation_preserves_native_wake_context(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, provider: str, native_context: str,
) -> None:
    monkeypatch.setenv("LOOPX_CONTEXT_DELIVERY", native_context)
    monkeypatch.setenv("LOOPX_EXECUTION_MODE", "heartbeat")
    monkeypatch.setenv("CODEX_HOME", str(tmp_path / "native-home"))
    repository = Path(__file__).resolve().parents[2]
    monkeypatch.setenv("PYTHONPATH", str(repository))
    project, runtime, registry = _write_fixture(tmp_path, provider=provider)
    cli = tmp_path / "loopx-cli"
    cli.write_text(f"#!{sys.executable}\nfrom loopx.entrypoint import main\nraise SystemExit(main())\n")
    cli.chmod(0o700)
    args = argparse.Namespace(cli_bin=str(cli), registry=str(registry),
        runtime_root=str(runtime), goal_id=GOAL_ID, agent_id=AGENT_ID,
        runtime_profile="generic_cli")

    # This process has no native Turn/session. Its current decision must remain
    # directly consumable by the scheduler even when its future wake uses on.
    original_environment = dict(os.environ)
    command = worker.build_should_run_command(args)
    assert command[-1] == "--scheduler-observation"
    assert "--context-delivery" not in command
    decision = worker.run_quota_should_run(command, timeout_seconds=30)
    assert decision["ok"] and worker.parse_tick(decision).should_run
    assert decision["selected_todo"] == {"todo_id": TODO_ID}
    assert set(decision["interaction_contract"]) == {"agent_channel"}
    assert not {"goal_boundary", "replan_action_packet", "reference_file"}.intersection(decision)
    legacy = worker.run_quota_should_run(
        [*command[:-1], "--include-detail", "scheduler", "--context-delivery", "off"],
        timeout_seconds=30,
    )
    assert worker.parse_tick(decision) == worker.parse_tick(legacy)
    assert worker._admission_scope(decision, args) == worker._admission_scope(legacy, args)
    assert len(json.dumps(decision).encode()) < len(json.dumps(legacy).encode())
    assert not (runtime / "context-delivery").exists()
    assert dict(os.environ) == original_environment
    assert _spend_run_count(runtime) == 0
    for extra in (
        ("--turn-instance-id", "observer-must-not-admit"),
        ("--begin-turn",),
        ("--decision-output-root", str(tmp_path)),
    ):
        rejected = subprocess.run([*command, *extra], cwd=project,
            capture_output=True, text=True, timeout=30, check=False)
        assert rejected.returncode != 0
        failure = json.loads(rejected.stdout)
        assert failure["ok"] is False
        assert "--scheduler-observation" in failure["reason"]
    for extra in (
        ("--capture-file", str(tmp_path / "capture.json")),
        ("--initial-read",),
        ("--list",),
        ("--list", "--list-depth", "2"),
        ("--select", "/interaction_contract"),
        ("--reference-file", str(tmp_path / "reader.json")),
    ):
        rejected = subprocess.run([*command, *extra], cwd=project,
            capture_output=True, text=True, timeout=30, check=False)
        assert rejected.returncode != 0
        failure = json.loads(rejected.stdout)
        assert failure["ok"] is False
        assert "selected_todo" not in failure
    assert _heartbeat_receipt_count(runtime, "observer-must-not-admit") == 0
    assert not list(tmp_path.glob("decision-*"))

    # The native wake still captures its own exact Turn. Observation
    # must never become a global opt-out or mutate the child environment.
    turn = "native-wake-after-observation"
    command = [str(cli), "--format", "json", "--registry", str(registry),
        "--runtime-root", str(runtime), "quota", "should-run", "--goal-id", GOAL_ID,
        "--agent-id", AGENT_ID, "--runtime-profile", "generic_cli",
        "--turn-instance-id", turn, "--context-delivery", native_context]
    if native_context == "on":
        from loopx.control_plane.turn_driver.codex_context import codex_context_hook

        (tmp_path / "captures").mkdir(mode=0o700)
        (tmp_path / "context").mkdir(mode=0o700)
        codex_context_hook(str(tmp_path / "context"), {"hook_event_name": "SessionStart",
            "source": "startup", "session_id": "native-context-wake", "cwd": str(project)})
        command += ["--decision-output-root", str(tmp_path / "captures"),
            "--codex-context-dir", str(tmp_path / "context")]
    result = subprocess.run(command, cwd=project, capture_output=True, text=True,
        env=os.environ.copy(), timeout=30, check=False)
    assert result.returncode == 0, result.stderr or result.stdout
    payload = json.loads(result.stdout)
    assert payload["ok"], json.dumps({k: payload.get(k) for k in ("reason", "error_code", "state")})
    if native_context == "on":
        assert payload["schema_version"] == "context_capture_navigation_v1"
        assert Path(payload["reference_file"]).is_file()
    else:
        assert payload["selected_todo"]["todo_id"] == TODO_ID
    assert _heartbeat_receipt_count(runtime, turn) == 1
    assert _spend_run_count(runtime) == 0


def test_scheduler_observation_leaves_lark_sync_to_the_turn(tmp_path, monkeypatch):
    from loopx.cli_commands import lark_inbox

    project, runtime, registry = _write_fixture(tmp_path, provider="sqlite")
    calls = []

    def sync_lark(**scope):
        calls.append(scope)
        return {}

    monkeypatch.setattr(lark_inbox, "dispatch_goal_lark_turn_start_hooks", sync_lark)
    command = ("quota", "should-run", "--goal-id", GOAL_ID, "--agent-id", AGENT_ID,
               "--runtime-profile", "antigravity_app")
    route = {"registry_path": registry, "runtime_root": runtime, "cwd": project}

    status, observation = run_json_cli_inprocess(*command, "--scheduler-observation", **route)
    assert status == 0 and observation["should_run"]
    assert calls == []

    status, turn = run_json_cli_inprocess(*command, "--context-delivery", "off",
                                        "--turn-instance-id", "wake-after-observation", **route)
    assert status == 0 and turn["should_run"]
    assert calls == [{"registry_path": registry, "runtime_root_arg": str(runtime),
                      "goal_id": GOAL_ID, "agent_id": AGENT_ID}]


@pytest.fixture
def scheduler_home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    from loopx import paths

    # These tests write both routes even when run without tests/conftest.py.
    # The process may have imported paths before HOME changed.
    home = tmp_path / "scheduler-home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("USERPROFILE", str(home))
    for key in ("CODEX_HOME", "LOOPX_REGISTRY", "LOOPX_RUNTIME_ROOT"):
        monkeypatch.delenv(key, raising=False)
    monkeypatch.setattr(paths, "DEFAULT_RUNTIME_ROOT", home / ".loopx")
    monkeypatch.setattr(paths, "LEGACY_RUNTIME_ROOT", home / ".codex" / "loopx")
    assert Path.home().resolve() == home.resolve()
    return home.resolve()


@pytest.mark.parametrize("mode", ["observation", "turn"])
def test_quota_uses_explicit_runtime_for_unbound_project(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, mode: str, scheduler_home: Path,
) -> None:
    from loopx import paths

    project, runtime, registry = _write_fixture(tmp_path, provider="sqlite")
    payload = json.loads(registry.read_text())
    payload.pop("common_runtime_root", None)
    registry.write_text(json.dumps(payload))

    default_registries = tuple(paths.global_registry_path(root) for root in (
        paths.DEFAULT_RUNTIME_ROOT, paths.LEGACY_RUNTIME_ROOT,
    ))
    for default in default_registries:
        assert default.resolve().is_relative_to(scheduler_home)
        default.parent.mkdir(parents=True, exist_ok=True)
        default.write_text('{"goals": []}\n', encoding="utf-8")
    assert paths.default_runtime_route()["status"] == "conflict"
    mode_args = (
        ("--scheduler-observation",) if mode == "observation" else
        ("--context-delivery", "off", "--turn-instance-id", "explicit-runtime-wake")
    )
    status, decision = run_json_cli_inprocess(
        "quota", "should-run", "--goal-id", GOAL_ID, "--agent-id", AGENT_ID,
        "--runtime-profile", "antigravity_app", *mode_args,
        registry_path=registry, runtime_root=runtime, cwd=project,
    )
    assert status == 0 and decision["should_run"], decision
    assert decision["selected_todo"]["todo_id"] == TODO_ID
    assert all(default.read_text(encoding="utf-8") == '{"goals": []}\n' for default in default_registries)


@pytest.mark.parametrize("default_root_attr", ["DEFAULT_RUNTIME_ROOT", "LEGACY_RUNTIME_ROOT"])
def test_legacy_default_global_registry_keeps_source_route_with_undeclared_runtime(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, default_root_attr: str, scheduler_home: Path,
) -> None:
    from loopx import paths
    from loopx.control_plane.runtime.runtime_projection_route import (
        _source_routes_for_registry,
        collect_runtime_projection_route_diagnostics,
        resolve_goal_source_runtime_route,
    )
    from loopx.control_plane.work_items.recommendation_source_io import load_recommendation_source_goal

    project, project_runtime, project_registry = _write_fixture(tmp_path, provider="sqlite")
    project_payload = json.loads(project_registry.read_text(encoding="utf-8"))
    project_payload["goals"][0]["title"] = "canonical-project-goal"
    project_registry.write_text(json.dumps(project_payload), encoding="utf-8")

    default_root = getattr(paths, default_root_attr)
    global_registry = paths.global_registry_path(default_root)
    assert global_registry.resolve().is_relative_to(scheduler_home)
    global_registry.parent.mkdir(parents=True, exist_ok=True)
    global_registry.write_text(
        json.dumps({
            "schema_version": 1,
            "goals": [{
                "id": GOAL_ID,
                "title": "stale-global-copy",
                "repo": str(project),
                "source_registry": str(project_registry),
            }],
        }),
        encoding="utf-8",
    )
    other_runtime = tmp_path / "other-runtime"
    other_runtime.mkdir()

    route = resolve_goal_source_runtime_route(
        registry_path=global_registry,
        goal_id=GOAL_ID,
        undeclared_runtime_root=other_runtime,
    )
    assert route["status"] == "source_registry"
    assert route["routed_to_source_registry"] is True
    assert Path(route["source_registry"]) == project_registry.resolve()
    assert Path(route["invoked_runtime_root"]) == default_root.resolve()
    assert Path(route["source_runtime_root"]) == project_runtime.resolve()

    source_registry, source_goal = load_recommendation_source_goal(
        global_registry, GOAL_ID, runtime_root=other_runtime,
    )
    assert source_registry == project_registry.resolve()
    assert source_goal is not None
    assert source_goal["title"] == "canonical-project-goal"

    source_routes = _source_routes_for_registry(
        registry_path=global_registry, runtime_root=other_runtime, goal_id=GOAL_ID,
    )
    assert source_routes == [
        (project_registry.resolve(), project_runtime.resolve(), GOAL_ID, None)
    ]
    diagnostics = collect_runtime_projection_route_diagnostics(
        registry_path=global_registry, runtime_root=other_runtime, goal_id=GOAL_ID,
    )
    assert diagnostics["goal_count"] == 1
    assert diagnostics["items"][0]["goal_id"] == GOAL_ID
