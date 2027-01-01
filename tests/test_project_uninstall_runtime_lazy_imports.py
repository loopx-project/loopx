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


def test_importing_project_uninstall_and_runtime_defers_heavy_modules() -> None:
    result = _run_fresh(
        """
import json, sys
from pathlib import Path
from loopx import project_uninstall, runtime

forbidden = [
    "loopx.file_lock",
    "loopx.global_registry",
    "loopx.history",
    "loopx.paths",
    "loopx.registry",
    "loopx.control_plane.coordination.shadow_management",
    "loopx.control_plane.effect_runtime",
    "loopx.control_plane.projects.registry_codec",
]
print(json.dumps({
    "archive_path": str(runtime.unique_archive_path(Path("/tmp"), "demo", "20260101")),
    "uninstall_callable": callable(project_uninstall.uninstall_project),
    "loaded_forbidden": [mod for mod in forbidden if mod in sys.modules],
}))
"""
    )
    assert result["archive_path"].endswith("demo-20260101")
    assert result["uninstall_callable"] is True
    assert result["loaded_forbidden"] == []


def test_project_uninstall_and_runtime_lazy_reexports_preserve_identity() -> None:
    from loopx import history, paths, project_uninstall, registry, runtime

    assert runtime.load_registry is history.load_registry
    assert runtime.resolve_runtime_root is paths.resolve_runtime_root
    assert runtime.registry_goals is registry.registry_goals
    assert runtime.validate_goal_id_path_segment is paths.validate_goal_id_path_segment
    assert project_uninstall.resolve_runtime_root is paths.resolve_runtime_root
    assert project_uninstall.registry_goals is registry.registry_goals
    for mod in (project_uninstall, runtime):
        try:
            getattr(mod, "__nonexistent_lazy_symbol__")
        except AttributeError:
            pass
        else:
            raise AssertionError("unknown attribute must raise AttributeError")
