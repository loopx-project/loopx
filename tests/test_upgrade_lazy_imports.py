from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path


REPO_ROOT = Path(__file__).resolve().parents[1]


def _run_fresh(code: str) -> dict[str, object]:
    env = {
        key: value
        for key, value in os.environ.items()
        if key not in {"LOOPX_RUNTIME_ROOT", "CODEX_HOME"}
    }
    env["PYTHONPATH"] = str(REPO_ROOT)
    env["PYTHONSAFEPATH"] = "1"
    proc = subprocess.run(
        [sys.executable, "-c", code],
        cwd=str(REPO_ROOT),
        env=env,
        text=True,
        capture_output=True,
        check=True,
    )
    return json.loads(proc.stdout.strip().splitlines()[-1])


def test_importing_upgrade_defers_heavy_runtime_modules() -> None:
    result = _run_fresh(
        """
import json, sys
from loopx import upgrade

forbidden = [
    "loopx.agent_registry",
    "loopx.execution_profile",
    "loopx.history",
    "loopx.paths",
    "loopx.registry",
    "loopx.control_plane.agents.legacy_migration",
    "loopx.control_plane.heartbeat.builder",
    "loopx.control_plane.todos.contract",
    "loopx.presentation.renderers.upgrade_plan_markdown",
]
print(json.dumps({
    "default_modes": list(upgrade.DEFAULT_UPGRADE_MODES),
    "callable": callable(upgrade.build_upgrade_plan),
    "loaded_forbidden": [mod for mod in forbidden if mod in sys.modules],
}))
"""
    )
    assert result["default_modes"] == ["thin"]
    assert result["callable"] is True
    assert result["loaded_forbidden"] == []


def test_upgrade_lazy_reexports_preserve_identity() -> None:
    from loopx import history, paths, registry, upgrade
    from loopx.presentation.renderers import upgrade_plan_markdown

    assert upgrade.load_registry is history.load_registry
    assert upgrade.resolve_runtime_root is paths.resolve_runtime_root
    assert upgrade.registry_goals is registry.registry_goals
    assert (
        upgrade.render_upgrade_plan_markdown
        is upgrade_plan_markdown.render_upgrade_plan_markdown
    )
    try:
        getattr(upgrade, "__nonexistent_upgrade_symbol__")
    except AttributeError:
        pass
    else:
        raise AssertionError("unknown attribute must raise AttributeError")
