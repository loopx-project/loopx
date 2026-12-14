from __future__ import annotations

from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
import sqlite3

import pytest

import loopx.codex_app_thread_activity as codex_activity
from loopx import doctor, paths
from loopx.cli import main
from loopx.control_plane.agents.host_delivery_diagnosis import (
    HOST_DELIVERY_CHECK_ID,
    HOST_PROMPT_DELIVERY_MISSED,
)


def _ts(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%f")[:-3] + "Z"


def _goal(
    goal_id: str = "release-work",
    *,
    agent_id: str = "operations",
    thread_id: str = "thread-lane",
    source_registry: Path | None = None,
) -> dict[str, object]:
    goal: dict[str, object] = {
        "id": goal_id,
        "coordination": {
            "thread_agent_bindings": [
                {
                    "agent_id": agent_id,
                    "host_surface": "codex-app",
                    "thread_id": thread_id,
                }
            ]
        },
    }
    if source_registry is not None:
        goal["source_registry"] = str(source_registry)
    return goal


def _seed_codex_stale_lane(
    codex_home: Path,
    *,
    goal_id: str = "release-work",
    agent_id: str = "operations",
    thread_id: str = "thread-lane",
) -> str:
    codex_activity._rollout_cache.clear()
    old_tick = _ts(datetime.now(timezone.utc) - timedelta(days=3))
    rollout = codex_home / "sessions" / f"rollout-{thread_id}.jsonl"
    rollout.parent.mkdir(parents=True, exist_ok=True)
    records = [
        {"timestamp": old_tick, "type": "session_meta", "payload": {"id": thread_id}},
        {"timestamp": old_tick, "type": "event_msg", "payload": {"type": "task_complete"}},
    ]
    rollout.write_text("".join(json.dumps(r) + "\n" for r in records), encoding="utf-8")
    with sqlite3.connect(codex_home / "state_5.sqlite") as conn:
        conn.execute("CREATE TABLE threads (id TEXT PRIMARY KEY, rollout_path TEXT, archived INTEGER)")
        conn.execute("INSERT INTO threads VALUES (?, ?, ?)", (thread_id, str(rollout), 0))
    auto_dir = codex_home / "automations" / "nightly"
    auto_dir.mkdir(parents=True, exist_ok=True)
    (auto_dir / "automation.toml").write_text(
        f'version = 1\nid = "nightly"\nkind = "heartbeat"\n'
        f'status = "ACTIVE"\nrrule = "RRULE:FREQ=MINUTELY;INTERVAL=20"\n'
        f'target_thread_id = "{thread_id}"\n'
        f'prompt = "Advance `{goal_id}` from active state. Agent: `{agent_id}`."\n',
        encoding="utf-8",
    )
    return old_tick


def _isolate_cli_doctor(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> tuple[Path, Path]:
    codex_home = tmp_path / "codex-home"
    codex_home.mkdir()
    runtime = tmp_path / "loopx-runtime"
    runtime.mkdir()
    legacy = tmp_path / "legacy-runtime"
    monkeypatch.setenv("CODEX_HOME", str(codex_home))
    monkeypatch.delenv("LOOPX_REGISTRY", raising=False)
    monkeypatch.delenv("LOOPX_RUNTIME_ROOT", raising=False)
    monkeypatch.setattr(paths, "DEFAULT_RUNTIME_ROOT", runtime)
    monkeypatch.setattr(paths, "LEGACY_RUNTIME_ROOT", legacy)
    monkeypatch.setattr(
        doctor,
        "collect_effect_runtime_readiness",
        lambda *, deep=False: {"ready": True, "status": "ready", "deep": deep},
        raising=False,
    )
    monkeypatch.setattr(
        "loopx.control_plane.effect_runtime.collect_effect_runtime_readiness",
        lambda *, deep=False: {"ready": True, "status": "ready", "deep": deep},
    )
    monkeypatch.setattr(
        doctor,
        "collect_desktop_installation",
        lambda: {"status": "not_installed", "apps": []},
        raising=False,
    )
    return codex_home, runtime


def test_default_cli_doctor_reads_global_registry_when_cwd_has_no_local_registry(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    codex_home, runtime = _isolate_cli_doctor(monkeypatch, tmp_path)
    old_tick = _seed_codex_stale_lane(codex_home)
    source_reg = tmp_path / "repo" / ".loopx" / "registry.json"
    source_reg.parent.mkdir(parents=True)
    source_reg.write_text(json.dumps({"goals": [_goal()]}), encoding="utf-8")
    global_reg = runtime / "registry.global.json"
    global_reg.write_text(
        json.dumps(
            {
                "common_runtime_root": str(runtime),
                "goals": [_goal(source_registry=source_reg)],
            }
        ),
        encoding="utf-8",
    )
    empty_cwd = tmp_path / "unrelated-cwd"
    empty_cwd.mkdir()
    monkeypatch.chdir(empty_cwd)

    main(["--format", "json", "doctor"])
    payload = json.loads(capsys.readouterr().out)

    assert payload["runtime_projection_routes"]["available"] is True
    assert payload["runtime_projection_routes"]["registry"] == str(global_reg.resolve())
    assert payload["runtime_projection_routes"]["goal_count"] == 1
    assert payload["host_prompt_delivery"]["status"] == "stale"
    assert payload["host_prompt_delivery"]["reason"] == HOST_PROMPT_DELIVERY_MISSED
    assert payload["host_prompt_delivery"]["lanes"][0]["last_observed_at"] == old_tick
    check = next(item for item in payload["checks"] if item["id"] == HOST_DELIVERY_CHECK_ID)
    assert check["ok"] is False


def test_default_cli_doctor_with_runtime_root_reads_that_runtime_global_registry(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    codex_home, _default_runtime = _isolate_cli_doctor(monkeypatch, tmp_path)
    _seed_codex_stale_lane(codex_home)
    custom_runtime = tmp_path / "custom-runtime"
    custom_runtime.mkdir()
    source_reg = tmp_path / "repo" / ".loopx" / "registry.json"
    source_reg.parent.mkdir(parents=True)
    source_reg.write_text(
        json.dumps({"common_runtime_root": str(custom_runtime), "goals": [_goal()]}),
        encoding="utf-8",
    )
    custom_global = custom_runtime / "registry.global.json"
    custom_global.write_text(
        json.dumps(
            {
                "common_runtime_root": str(custom_runtime),
                "goals": [_goal(source_registry=source_reg)],
            }
        ),
        encoding="utf-8",
    )
    cwd = tmp_path / "project-with-unrelated-local-registry"
    (cwd / ".loopx").mkdir(parents=True)
    (cwd / ".loopx" / "registry.json").write_text("{corrupt-unused-local", encoding="utf-8")
    monkeypatch.chdir(cwd)

    main(["--runtime-root", str(custom_runtime), "--format", "json", "doctor"])
    payload = json.loads(capsys.readouterr().out)

    assert payload["local_state_route"]["status"] == "configured"
    assert payload["local_state_route"]["selected_runtime_root"] == str(custom_runtime)
    assert payload["runtime_projection_routes"]["available"] is True
    assert payload["runtime_projection_routes"]["registry"] == str(custom_global.resolve())
    assert payload["runtime_projection_routes"]["goal_count"] == 1
    assert payload["host_prompt_delivery"]["status"] == "stale"


def test_default_cli_doctor_inside_project_without_common_runtime_root_still_reads_global_registry(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    _codex_home, runtime = _isolate_cli_doctor(monkeypatch, tmp_path)
    project = tmp_path / "project"
    project_reg = project / ".loopx" / "registry.json"
    project_reg.parent.mkdir(parents=True)
    project_reg.write_text(
        json.dumps({"goals": [{"id": "goal-a"}]}),
        encoding="utf-8",
    )
    other_reg = tmp_path / "other" / ".loopx" / "registry.json"
    other_reg.parent.mkdir(parents=True)
    other_reg.write_text(
        json.dumps({"goals": [{"id": "goal-b"}]}),
        encoding="utf-8",
    )
    global_reg = runtime / "registry.global.json"
    global_reg.write_text(
        json.dumps(
            {
                "goals": [
                    {"id": "goal-a", "source_registry": str(project_reg)},
                    {"id": "goal-b", "source_registry": str(other_reg)},
                ]
            }
        ),
        encoding="utf-8",
    )
    monkeypatch.chdir(project)

    main(["--format", "json", "doctor"])
    payload = json.loads(capsys.readouterr().out)

    assert payload["runtime_projection_routes"]["available"] is True
    assert payload["runtime_projection_routes"]["registry"] == str(global_reg.resolve())
    assert payload["runtime_projection_routes"]["goal_count"] == 2


def test_default_cli_doctor_honors_local_common_runtime_root_and_reads_its_global_registry(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    _codex_home, _default_runtime = _isolate_cli_doctor(monkeypatch, tmp_path)
    custom_runtime = tmp_path / "custom-runtime"
    custom_runtime.mkdir()
    project = tmp_path / "project"
    project_reg = project / ".loopx" / "registry.json"
    project_reg.parent.mkdir(parents=True)
    project_reg.write_text(
        json.dumps({"common_runtime_root": str(custom_runtime), "goals": [{"id": "goal-a"}]}),
        encoding="utf-8",
    )
    other_reg = tmp_path / "other" / ".loopx" / "registry.json"
    other_reg.parent.mkdir(parents=True)
    other_reg.write_text(
        json.dumps({"common_runtime_root": str(custom_runtime), "goals": [{"id": "goal-b"}]}),
        encoding="utf-8",
    )
    custom_global = custom_runtime / "registry.global.json"
    custom_global.write_text(
        json.dumps(
            {
                "common_runtime_root": str(custom_runtime),
                "goals": [
                    {"id": "goal-a", "source_registry": str(project_reg)},
                    {"id": "goal-b", "source_registry": str(other_reg)},
                ],
            }
        ),
        encoding="utf-8",
    )
    monkeypatch.chdir(project)

    main(["--format", "json", "doctor"])
    payload = json.loads(capsys.readouterr().out)

    assert payload["local_state_route"]["status"] == "configured"
    assert payload["local_state_route"]["selected_runtime_root"] == str(custom_runtime)
    assert payload["runtime_projection_routes"]["available"] is True
    assert payload["runtime_projection_routes"]["registry"] == str(custom_global.resolve())
    assert payload["runtime_projection_routes"]["goal_count"] == 2


def test_default_cli_doctor_fails_closed_on_corrupt_local_registry_route(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    _codex_home, runtime = _isolate_cli_doctor(monkeypatch, tmp_path)
    (runtime / "registry.global.json").write_text(
        json.dumps({"goals": [{"id": "goal-a"}]}),
        encoding="utf-8",
    )
    project = tmp_path / "broken-project"
    (project / ".loopx").mkdir(parents=True)
    (project / ".loopx" / "registry.json").write_text("{not valid json", encoding="utf-8")
    monkeypatch.chdir(project)

    exit_code = main(["--format", "json", "doctor"])
    payload = json.loads(capsys.readouterr().out)

    assert exit_code == 1
    assert payload["local_state_route"]["status"] == "invalid"
    assert payload["host_prompt_delivery"]["reason"] == "local_state_route_unresolved"
    route_check = next(item for item in payload["checks"] if item["id"] == "local_state_route_unambiguous")
    assert route_check["ok"] is False


@pytest.mark.parametrize("via_env", [False, True])
def test_explicit_registry_is_strictly_respected_without_falling_back_to_global(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    via_env: bool,
) -> None:
    codex_home, runtime = _isolate_cli_doctor(monkeypatch, tmp_path)
    _seed_codex_stale_lane(codex_home)
    (runtime / "registry.global.json").write_text(
        json.dumps({"goals": [_goal()]}),
        encoding="utf-8",
    )
    missing_explicit = tmp_path / "missing" / "registry.json"
    cwd = tmp_path / "cwd"
    cwd.mkdir()
    monkeypatch.chdir(cwd)

    if via_env:
        monkeypatch.setenv("LOOPX_REGISTRY", str(missing_explicit))
        argv = ["--format", "json", "doctor"]
    else:
        argv = ["--registry", str(missing_explicit), "--format", "json", "doctor"]

    main(argv)
    payload = json.loads(capsys.readouterr().out)

    assert payload["runtime_projection_routes"]["available"] is False
    assert payload["runtime_projection_routes"]["registry"] == str(missing_explicit.resolve())
    assert payload["host_prompt_delivery"]["reason"] == "registry_empty"
    assert payload["host_prompt_delivery"]["lane_count"] == 0


def test_explicit_moved_registry_is_measured_even_when_default_global_registry_is_absent(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    codex_home, runtime = _isolate_cli_doctor(monkeypatch, tmp_path)
    old_tick = _seed_codex_stale_lane(codex_home)
    moved_reg = tmp_path / "moved" / "registry.json"
    moved_reg.parent.mkdir(parents=True)
    moved_reg.write_text(json.dumps({"goals": [_goal()]}), encoding="utf-8")
    cwd = tmp_path / "cwd"
    cwd.mkdir()
    monkeypatch.chdir(cwd)

    main(["--registry", str(moved_reg), "--format", "json", "doctor"])
    payload = json.loads(capsys.readouterr().out)

    assert not (runtime / "registry.global.json").exists()
    assert payload["runtime_projection_routes"]["available"] is True
    assert payload["runtime_projection_routes"]["registry"] == str(moved_reg.resolve())
    assert payload["runtime_projection_routes"]["goal_count"] == 1
    assert payload["host_prompt_delivery"]["status"] == "stale"
    assert payload["host_prompt_delivery"]["lanes"][0]["last_observed_at"] == old_tick


def test_installation_only_cli_doctor_does_not_open_corrupt_local_registry(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    _codex_home, _runtime = _isolate_cli_doctor(monkeypatch, tmp_path)
    project = tmp_path / "broken-project"
    (project / ".loopx").mkdir(parents=True)
    (project / ".loopx" / "registry.json").write_text("{not valid json", encoding="utf-8")
    monkeypatch.chdir(project)

    def forbidden(*args: object, **kwargs: object) -> object:
        raise AssertionError("installation-only doctor must not inspect local registry routes")

    monkeypatch.setattr(paths, "configured_runtime_route", forbidden)
    main(["--format", "json", "doctor", "--installation-only"])
    payload = json.loads(capsys.readouterr().out)

    assert payload["scope"] == "installation_only"
