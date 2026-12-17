from __future__ import annotations

import json
import os
from pathlib import Path
import shlex

import pytest

from loopx.cli_runtime import main as loopx_main
from loopx.control_plane.agents.write_scope_doctor import build_autonomous_write_scope_doctor_check
from loopx.control_plane.goals.activation_service import set_goal_activation_state
from loopx.doctor import collect_doctor
from tests.control_plane.canonical_authority_fixture import (
    isolate_sqlite_runtime,
    promoted_create_fixture,
)


def _run_cli_json(argv: list[str]) -> dict:
    import io
    from contextlib import redirect_stdout

    buf = io.StringIO()
    with redirect_stdout(buf):
        code = loopx_main(argv)
    assert code == 0, buf.getvalue()
    return json.loads(buf.getvalue())


def test_doctor_warns_when_empty_write_scope_blocks_open_implement_todos(
    tmp_path: Path, monkeypatch
) -> None:
    monkeypatch.setenv("LOOPX_USAGE_PING", "0")
    isolate_sqlite_runtime(tmp_path, monkeypatch)
    registry_path, runtime_root, _ = promoted_create_fixture(
        tmp_path,
        provider="sqlite",
        goal_id="goal-ro-block",
        registered_agents=["worker-1"],
    )
    doc = json.loads(registry_path.read_text(encoding="utf-8"))
    doc["goals"][0]["coordination"]["write_scope"] = []
    registry_path.write_text(json.dumps(doc, indent=2), encoding="utf-8")

    added = _run_cli_json(
        [
            "--format", "json",
            "--registry", str(registry_path),
            "--runtime-root", str(runtime_root),
            "todo", "add",
            "--goal-id", "goal-ro-block",
            "--role", "agent",
            "--priority", "P0",
            "--task-class", "advancement_task",
            "--action-kind", "implement",
            "--claimed-by", "worker-1",
            "--operation-id", "op-ro-block-1",
            "--text", "Implement fix in workspace",
        ]
    )
    assert added["ok"] is True

    check = build_autonomous_write_scope_doctor_check(
        registry_path=registry_path,
        runtime_root=runtime_root,
    )
    assert check is not None
    assert check["id"] == "autonomous_write_scope_guard"
    assert check["required"] is False
    assert check["ok"] is False
    assert "goal-ro-block" in str(check["detail"])
    cmd = str(check["affected_goals"][0]["remediation_command"])
    assert cmd in str(check["detail"])
    assert "--registry" in cmd
    assert "--runtime-root" in cmd
    assert "configure-goal --goal-id goal-ro-block" in cmd
    assert "--execute" not in cmd
    assert "'**'" not in cmd

    doctor_payload = collect_doctor(
        registry_path=registry_path,
        runtime_root_override=str(runtime_root),
    )
    matching = [c for c in doctor_payload["checks"] if c.get("id") == "autonomous_write_scope_guard"]
    assert len(matching) == 1
    assert matching[0]["ok"] is False

    # Granting write_scope resolves the advisory check cleanly.
    doc["goals"][0]["coordination"]["write_scope"] = ["**"]
    registry_path.write_text(json.dumps(doc, indent=2), encoding="utf-8")
    cleared = build_autonomous_write_scope_doctor_check(
        registry_path=registry_path,
        runtime_root=runtime_root,
    )
    assert cleared is not None and cleared["ok"] is True


def test_doctor_write_scope_guard_does_not_flag_read_only_monitor_goals(
    tmp_path: Path, monkeypatch
) -> None:
    monkeypatch.setenv("LOOPX_USAGE_PING", "0")
    isolate_sqlite_runtime(tmp_path, monkeypatch)
    registry_path, runtime_root, _ = promoted_create_fixture(
        tmp_path,
        provider="sqlite",
        goal_id="goal-ro-monitor",
        registered_agents=["monitor-1"],
    )
    doc = json.loads(registry_path.read_text(encoding="utf-8"))
    doc["goals"][0]["coordination"]["write_scope"] = []
    registry_path.write_text(json.dumps(doc, indent=2), encoding="utf-8")

    added = _run_cli_json(
        [
            "--format", "json",
            "--registry", str(registry_path),
            "--runtime-root", str(runtime_root),
            "todo", "add",
            "--goal-id", "goal-ro-monitor",
            "--role", "agent",
            "--priority", "P1",
            "--task-class", "continuous_monitor",
            "--action-kind", "monitor",
            "--watch-only",
            "--claimed-by", "monitor-1",
            "--operation-id", "op-ro-monitor-1",
            "--text", "Read-only alert monitor",
        ]
    )
    assert added["ok"] is True

    check = build_autonomous_write_scope_doctor_check(
        registry_path=registry_path,
        runtime_root=runtime_root,
    )
    assert check is not None and check["ok"] is True


@pytest.mark.parametrize("provider", ["file", "sqlite"])
def test_doctor_write_scope_guard_skips_canonically_stopped_goals(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, provider: str
) -> None:
    monkeypatch.setenv("LOOPX_USAGE_PING", "0")
    isolate_sqlite_runtime(tmp_path, monkeypatch)
    registry_path, runtime_root, _ = promoted_create_fixture(
        tmp_path,
        provider=provider,
        goal_id=f"goal-stop-{provider}",
        registered_agents=["worker-1"],
    )
    doc = json.loads(registry_path.read_text(encoding="utf-8"))
    doc["goals"][0].pop("status", None)
    doc["goals"][0]["coordination"]["write_scope"] = []
    registry_path.write_text(json.dumps(doc, indent=2), encoding="utf-8")

    added = _run_cli_json(
        [
            "--format", "json",
            "--registry", str(registry_path),
            "--runtime-root", str(runtime_root),
            "todo", "add",
            "--goal-id", f"goal-stop-{provider}",
            "--role", "agent",
            "--priority", "P0",
            "--task-class", "advancement_task",
            "--action-kind", "implement",
            "--claimed-by", "worker-1",
            "--operation-id", f"op-stop-{provider}",
            "--text", "Implement feature",
        ]
    )
    assert added["ok"] is True

    before_stop = build_autonomous_write_scope_doctor_check(
        registry_path=registry_path,
        runtime_root=runtime_root,
    )
    assert before_stop is not None and before_stop["ok"] is False

    stopped = set_goal_activation_state(
        registry_path=registry_path,
        goal_id=f"goal-stop-{provider}",
        state="stopped",
        reason="owner pause for test",
        runtime_root_override=str(runtime_root),
        actor_kind="owner",
        execute=True,
    )
    assert stopped["ok"] is True

    after_stop = build_autonomous_write_scope_doctor_check(
        registry_path=registry_path,
        runtime_root=runtime_root,
    )
    assert after_stop is not None and after_stop["ok"] is True


def test_doctor_write_scope_guard_distinguishes_unreadable_todo_store(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("LOOPX_USAGE_PING", "0")
    isolate_sqlite_runtime(tmp_path, monkeypatch)
    registry_path, runtime_root, _ = promoted_create_fixture(
        tmp_path,
        provider="sqlite",
        goal_id="goal-unreadable",
        registered_agents=["worker-1"],
    )
    doc = json.loads(registry_path.read_text(encoding="utf-8"))
    doc["goals"][0]["coordination"]["write_scope"] = []
    registry_path.write_text(json.dumps(doc, indent=2), encoding="utf-8")

    def _boom(**_kwargs: object) -> dict:
        raise RuntimeError("simulated authority read error")

    monkeypatch.setattr(
        "loopx.control_plane.agents.write_scope_doctor.read_canonical_todos_if_promoted",
        _boom,
    )
    check = build_autonomous_write_scope_doctor_check(
        registry_path=registry_path,
        runtime_root=runtime_root,
    )
    assert check is not None
    assert check["ok"] is False
    assert check["unreadable_goal_ids"] == ["goal-unreadable"]
    assert "could not read canonical Todos" in str(check["detail"])


@pytest.mark.parametrize("provider", ["file", "sqlite"])
def test_doctor_remediation_preview_binds_diagnosed_registry_and_leaves_other_project_untouched(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, provider: str
) -> None:
    """Running the suggested preview command from another project cwd must target project A, not project B."""
    monkeypatch.setenv("LOOPX_USAGE_PING", "0")
    project_a = tmp_path / "project a"
    project_b = tmp_path / "project b"
    project_a.mkdir()
    project_b.mkdir()
    isolate_sqlite_runtime(project_a, monkeypatch)

    reg_a, rt_a, _ = promoted_create_fixture(
        project_a,
        provider=provider,
        goal_id="shared-goal-id",
        registered_agents=["worker-a"],
    )
    reg_b, rt_b, _ = promoted_create_fixture(
        project_b,
        provider=provider,
        goal_id="shared-goal-id",
        registered_agents=["worker-b"],
    )

    doc_a = json.loads(reg_a.read_text(encoding="utf-8"))
    doc_a["goals"][0]["coordination"]["write_scope"] = []
    reg_a.write_text(json.dumps(doc_a, indent=2), encoding="utf-8")

    doc_b = json.loads(reg_b.read_text(encoding="utf-8"))
    doc_b["goals"][0]["coordination"]["write_scope"] = ["docs/**"]
    reg_b.write_text(json.dumps(doc_b, indent=2), encoding="utf-8")
    before_b = reg_b.read_text(encoding="utf-8")

    added = _run_cli_json(
        [
            "--format", "json",
            "--registry", str(reg_a),
            "--runtime-root", str(rt_a),
            "todo", "add",
            "--goal-id", "shared-goal-id",
            "--role", "agent",
            "--priority", "P0",
            "--task-class", "advancement_task",
            "--action-kind", "implement",
            "--claimed-by", "worker-a",
            "--operation-id", f"op-cross-project-{provider}",
            "--text", "Implement fix in project A",
        ]
    )
    assert added["ok"] is True

    monkeypatch.chdir(project_b)
    monkeypatch.setenv("LOOPX_REGISTRY", str(reg_b))
    monkeypatch.setenv("LOOPX_RUNTIME_ROOT", str(rt_b))

    doctor_payload = collect_doctor(
        registry_path=reg_a,
        runtime_root_override=str(rt_a),
    )
    matching = [c for c in doctor_payload["checks"] if c.get("id") == "autonomous_write_scope_guard"]
    assert len(matching) == 1
    check = matching[0]
    assert check["ok"] is False
    remediation = str(check["affected_goals"][0]["remediation_command"])
    assert "--execute" not in remediation

    tokens = shlex.split(remediation)
    assert tokens[0] == "loopx"
    preview_argv = ["--format", "json", *tokens[1:]]
    preview = _run_cli_json(preview_argv)
    assert preview["ok"] is True
    assert preview["dry_run"] is True
    assert preview["execute"] is False
    assert Path(str(preview["registry"])).resolve() == reg_a.resolve()
    assert reg_b.read_text(encoding="utf-8") == before_b
    assert json.loads(reg_a.read_text(encoding="utf-8"))["goals"][0]["coordination"]["write_scope"] == []


def test_write_scope_doctor_ignores_permission_error_on_unreadable_registry(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    registry_path = tmp_path / ".loopx" / "registry.json"
    runtime_root = tmp_path / "runtime"

    def _raise_permission_error(self: Path) -> bool:
        raise PermissionError(13, "Permission denied", str(self))

    monkeypatch.setattr(Path, "is_file", _raise_permission_error)
    result = build_autonomous_write_scope_doctor_check(
        registry_path=registry_path,
        runtime_root=runtime_root,
    )
    assert result is None


@pytest.mark.skipif(os.name == "nt" or os.geteuid() == 0, reason="needs POSIX permission bits")
def test_write_scope_doctor_survives_unreadable_loopx_directory(tmp_path: Path) -> None:
    loopx_dir = tmp_path / ".loopx"
    loopx_dir.mkdir(parents=True)
    registry_path = loopx_dir / "registry.json"
    registry_path.write_text('{"goals": []}', encoding="utf-8")
    runtime_root = tmp_path / "runtime"

    loopx_dir.chmod(0o000)
    try:
        result = build_autonomous_write_scope_doctor_check(
            registry_path=registry_path,
            runtime_root=runtime_root,
        )
    finally:
        loopx_dir.chmod(0o700)
    assert result is None
