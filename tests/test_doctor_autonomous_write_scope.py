from __future__ import annotations

import json
from pathlib import Path

from loopx.cli_runtime import main as loopx_main
from loopx.control_plane.agents.write_scope_doctor import build_autonomous_write_scope_doctor_check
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
    assert "configure-goal --goal-id goal-ro-block --write-scope '**' --execute" in str(check["detail"])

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
