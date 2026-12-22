from __future__ import annotations

import json
from pathlib import Path
import subprocess
import sys

REPO_ROOT = Path(__file__).resolve().parents[1]

CASES = [
    (
        "loopx.cli_commands.turn_controller_input",
        [
            "loopx.control_plane.effect_runtime",
            "loopx.control_plane.goals.activation_service",
            "loopx.control_plane.runtime.runtime_projection_route",
            "loopx.control_plane.runtime.status_projection_cache",
            "loopx.control_plane.turn_driver.journal_store",
            "loopx.control_plane.turn_driver.recovery",
            "loopx.cli_commands.turn_inspection",
        ],
        "handle_controller_input",
    ),
    (
        "loopx.cli_commands.agent_directory",
        [
            "loopx.agent_registry",
            "loopx.control_plane.agents.directory",
            "loopx.control_plane.coordination.local_authority",
            "loopx.control_plane.effect_runtime",
            "loopx.status",
        ],
        "register_agent_directory",
    ),
    (
        "loopx.cli_commands.authority_archive",
        [
            "loopx.control_plane.effect_runtime",
            "loopx.paths",
            "loopx.control_plane.projects.registry_codec",
            "loopx.control_plane.goals.activation_service",
        ],
        "register_authority_archive_command",
    ),
]


def test_cli_trio_modules_defer_heavy_runtime_imports() -> None:
    for module_name, forbidden, exported_fn in CASES:
        probe = f"""
import argparse, importlib, json, sys
mod = importlib.import_module({module_name!r})
forbidden = {forbidden!r}
if {exported_fn!r} in ("register_agent_directory", "register_authority_archive_command"):
    parser = argparse.ArgumentParser(prog="loopx", add_help=False)
    getattr(mod, {exported_fn!r})(parser.add_subparsers(dest="command"), lambda p: None)
print(json.dumps({{
    "leaked": [item for item in forbidden if item in sys.modules],
    "loopx_mods": len([item for item in sys.modules if item.startswith("loopx.")]),
    "callable": callable(getattr(mod, {exported_fn!r})),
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


def test_cli_trio_lazy_getattr_exports_resolve() -> None:
    from loopx.cli_commands import agent_directory, authority_archive, turn_controller_input

    assert callable(turn_controller_input.effect_runtime_result)
    assert callable(agent_directory.build_peer_agent_directory)
    assert callable(authority_archive.effect_runtime_result)
