from __future__ import annotations

import json
from pathlib import Path
import subprocess
import sys

REPO_ROOT = Path(__file__).resolve().parents[1]

CASES = [
    (
        "loopx.cli_commands.support_control_update",
        [
            "loopx.history",
            "loopx.paths",
            "loopx.python_install_owner",
            "loopx.self_update",
            "loopx.cli_commands.support_control_registry",
        ],
        "register_update_command",
    ),
    (
        "loopx.cli_commands.reliability_diagnostics",
        [
            "loopx.capabilities.reliability_diagnostics",
            "loopx.capabilities.reliability_diagnostics.ledger",
            "loopx.history",
            "loopx.paths",
        ],
        "handle_reliability_diagnostics_command",
    ),
    (
        "loopx.cli_commands.todo_continuation",
        [
            "loopx.agent_registry",
            "loopx.history",
            "loopx.paths",
            "loopx.control_plane.effect_runtime",
        ],
        "handle_todo_continuation",
    ),
]


def test_cli_ops_modules_defer_heavy_runtime_imports() -> None:
    for module_name, forbidden, fn_name in CASES:
        probe = f"""
import argparse, importlib, json, sys
mod = importlib.import_module({module_name!r})
if {fn_name!r} == "register_update_command":
    parser = argparse.ArgumentParser(prog="loopx", add_help=False)
    getattr(mod, {fn_name!r})(parser.add_subparsers(dest="command"), lambda p: None)
print(json.dumps({{
    "callable": callable(getattr(mod, {fn_name!r})),
    "leaked": [item for item in {forbidden!r} if item in sys.modules],
    "loopx_mods": len([item for item in sys.modules if item.startswith("loopx.")]),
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
        assert data["callable"] is True
        assert data["leaked"] == [], f"{module_name} eagerly loaded {data['leaked']}"
        assert data["loopx_mods"] <= 10, f"{module_name} loaded {data['loopx_mods']} loopx modules"


def test_cli_ops_lazy_getattr_and_monkeypatch(monkeypatch) -> None:
    from loopx.cli_commands import reliability_diagnostics, support_control_update, todo_continuation

    assert callable(support_control_update.build_update_plan)
    assert callable(reliability_diagnostics.read_ledger)
    assert callable(todo_continuation.effect_runtime_result)

    sentinel = object()
    monkeypatch.setattr(support_control_update, "build_update_plan", sentinel)
    assert support_control_update._resolve("build_update_plan") is sentinel
