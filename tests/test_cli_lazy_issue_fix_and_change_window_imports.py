from __future__ import annotations

from pathlib import Path
import subprocess
import sys

REPO_ROOT = Path(__file__).resolve().parents[1]


def test_issue_fix_and_change_window_cli_defer_heavy_runtime_imports() -> None:
    checks = [
        (
            "loopx.capabilities.repository_change_window.cli",
            ("loopx.history", "loopx.status"),
        ),
        (
            "loopx.capabilities.issue_fix.cli",
            ("loopx.control_plane.todos.mutation_api", "loopx.history", "loopx.status"),
        ),
    ]
    for module_name, forbidden in checks:
        code = (
            "import importlib, sys\n"
            f"sys.path.insert(0, {str(REPO_ROOT)!r})\n"
            f"importlib.import_module({module_name!r})\n"
            f"loaded = [name for name in {forbidden!r} if name in sys.modules]\n"
            "assert not loaded, f'eagerly imported heavy modules: {loaded}'\n"
        )
        proc = subprocess.run(
            [sys.executable, "-I", "-c", code],
            capture_output=True,
            text=True,
            timeout=30,
        )
        assert proc.returncode == 0, proc.stderr
