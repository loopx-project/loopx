from __future__ import annotations

from pathlib import Path
import subprocess
import sys

REPO_ROOT = Path(__file__).resolve().parents[1]


def test_manager_inbox_and_canary_cli_defer_heavy_runtime_imports() -> None:
    checks = [
        ("loopx.cli_commands.manager_inbox", ("loopx.history", "loopx.status", "loopx.agent_registry")),
        ("loopx.cli_commands.canary", ("loopx.history", "loopx.status", "loopx.canary.runner")),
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
