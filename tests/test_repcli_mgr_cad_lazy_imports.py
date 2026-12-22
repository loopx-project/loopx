from __future__ import annotations

import json
from pathlib import Path
import subprocess
import sys

REPO_ROOT = Path(__file__).resolve().parents[1]

CASES = [
    (
        "loopx.extensions.lark.periodic_report_cli",
        [
            "loopx.history",
            "loopx.paths",
            "loopx.extensions.runtime",
            "loopx.capabilities.periodic_report.cli",
            "loopx.extensions.lark.cli_resolution",
            "loopx.extensions.lark.miaoda_report",
            "loopx.extensions.lark.periodic_report_delivery",
        ],
        "handle_lark_periodic_report_command",
        15,
    ),
    (
        "loopx.capabilities.manager_context.execution",
        [
            "loopx.collaboration_mcp",
        ],
        "handoff_response",
        80,
    ),
    (
        "loopx.capabilities.periodic_report.cadence_runtime",
        [
            "loopx.agent_registry",
            "loopx.history",
            "loopx.registry",
            "loopx.control_plane.capability_hooks",
            "loopx.capabilities.periodic_report.cadence_journal",
            "loopx.capabilities.periodic_report.machine_defaults",
            "loopx.capabilities.periodic_report.runtime_hooks",
        ],
        "build_periodic_report_cadence_hooks",
        15,
    ),
]


def test_repcli_mgr_cad_modules_defer_heavy_imports() -> None:
    for module_name, forbidden, attr_name, max_mods in CASES:
        probe = f"""
import importlib, json, sys
mod = importlib.import_module({module_name!r})
print(json.dumps({{
    "callable": callable(getattr(mod, {attr_name!r})),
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
        assert data["loopx_mods"] <= max_mods, f"{module_name} loaded {data['loopx_mods']} loopx modules"


def test_repcli_mgr_cad_lazy_getattr_exports_resolve() -> None:
    from loopx.capabilities.manager_context import execution
    from loopx.capabilities.periodic_report import cadence_runtime
    from loopx.extensions.lark import periodic_report_cli

    assert callable(periodic_report_cli.deliver_periodic_report_to_miaoda)
    assert callable(execution.source_execution_bindings)
    assert callable(cadence_runtime.periodic_report_cadence_hooks)
