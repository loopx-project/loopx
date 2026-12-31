from __future__ import annotations

import json
from pathlib import Path
import subprocess
import sys

REPO_ROOT = Path(__file__).resolve().parents[1]

FORBIDDEN_MODULES = [
    "loopx.bootstrap",
    "loopx.cli_runtime",
    "loopx.control_plane.effect_runtime",
    "loopx.control_plane.goals.source_session_registry_state",
    "loopx.control_plane.projects.identity",
    "loopx.control_plane.quota.turn_envelope",
    "loopx.control_plane.todos.mutation_api",
    "loopx.control_plane.turn_driver.command_validation",
    "loopx.control_plane.turn_driver.executor",
    "loopx.control_plane.turn_driver.journal_store",
    "loopx.hosts.kunluncode_goal_mode.guards",
    "loopx.paths",
    "loopx.registry",
    "loopx.cli_commands.turn",
    "loopx.cli_commands.turn_host_request",
    "loopx.cli_commands.turn_registration",
    "loopx.cli_commands.turn_rendering",
]


def test_start_goal_managed_defers_heavy_runtime_and_turn_imports() -> None:
    probe = f"""
import json, sys
from loopx.cli_commands import start_goal_managed

forbidden = {FORBIDDEN_MODULES!r}
leaked = [mod for mod in forbidden if mod in sys.modules]
loopx_mods = len([mod for mod in sys.modules if mod.startswith("loopx.")])
rendered = start_goal_managed.render_managed_start_markdown({{
    "status": "committed",
    "result_kind": "validated_completion",
    "host_evidence": {{"work_evidence": ["checked"]}},
}})
print(json.dumps({{
    "leaked": leaked,
    "loopx_mods": loopx_mods,
    "rendered": rendered,
    "exports_in_dir": all(name in dir(start_goal_managed) for name in (
        "bootstrap_project",
        "handle_turn_command",
        "legacy_derive_goal_display_name",
    )),
}}))
"""
    proc = subprocess.run(
        [sys.executable, "-c", probe],
        cwd=str(REPO_ROOT),
        capture_output=True,
        text=True,
        check=True,
    )
    data = json.loads(proc.stdout.strip().splitlines()[-1])
    assert data["leaked"] == [], f"eager imports leaked: {data['leaked']}"
    assert data["loopx_mods"] <= 10, f"expected <=10 loopx modules, got {data['loopx_mods']}"
    assert "Task completed and checked." in data["rendered"]
    assert "- checked" in data["rendered"]
    assert data["exports_in_dir"] is True


def test_start_goal_managed_lazy_getattr_and_monkeypatch_compatibility(monkeypatch) -> None:
    from loopx.cli_commands import start_goal_managed

    assert callable(start_goal_managed.bootstrap_project)
    assert callable(start_goal_managed.legacy_derive_goal_display_name)

    calls: list[str] = []

    def fake_legacy(objective: str) -> str:
        calls.append(objective)
        return "Legacy Title"

    monkeypatch.setattr(start_goal_managed, "legacy_derive_goal_display_name", fake_legacy)
    identity_fields = {"project": "/tmp/demo", "goal_id": "demo"}
    legacy_op = start_goal_managed._start_operation_id(identity_fields, "Legacy Title")
    title, op_id = start_goal_managed._resolve_first_turn_identity(
        explicit_display_name=None,
        objective="Ship a clean feature",
        registered_goal={
            "display_name": "Legacy Title",
            "creation_operation_id": legacy_op,
        },
        identity_fields=identity_fields,
    )
    assert calls == ["Ship a clean feature"]
    assert title == "Legacy Title"
    assert op_id == legacy_op
