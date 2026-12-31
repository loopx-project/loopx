from __future__ import annotations

import json
from pathlib import Path


from loopx.cli_runtime import main as loopx_main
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


def test_doctor_does_not_treat_coordination_scope_as_a_permission_failure(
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

    doctor_payload = collect_doctor(
        registry_path=registry_path,
        runtime_root_override=str(runtime_root),
    )
    assert all(check.get("id") != "autonomous_write_scope_guard" for check in doctor_payload["checks"])
